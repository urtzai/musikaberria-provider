"""
A thin asynchronous client for the public Musika Berria REST API.

The platform (https://musikaberria.eus) serves its catalogue, its search and its audio without a
token: an optional Laravel Sanctum bearer token identifies the user, which is what the favourites,
the playlists and the history of an account need.

The client knows nothing about Music Assistant. It maps HTTP onto plain dictionaries and errors, and
leaves throttling to a callable the provider passes in, so it can be tested on its own. It speaks
aiohttp, which every Music Assistant server already has, so the provider ships no requirement.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import aiohttp

LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.musikaberria.eus/api/v1"
DEFAULT_TIMEOUT = 20
# the API pages at 50 entries at most on most collections
MAX_PER_PAGE = 50
# The platform refuses with a plain 403 a User-Agent that names Music Assistant and the platform
# together; this one identifies the provider without that pair.
USER_AGENT = "musikaberria-provider/0.1 (Music Assistant)"


class MusikaBerriaError(Exception):
    """Base error of the client."""


class AuthenticationError(MusikaBerriaError):
    """The token, or the credentials, were rejected."""


class SourceUnavailableError(MusikaBerriaError):
    """The entry exists but the platform has no playable source for it (HTTP 422)."""


class RateLimitedError(MusikaBerriaError):
    """The platform asked the client to wait."""

    def __init__(self, message: str, retry_after: float) -> None:
        """Hold the wait the platform asked for, in seconds."""
        super().__init__(message)
        self.retry_after = retry_after


class MusikaBerriaClient:
    """HTTP client for one Musika Berria installation."""

    def __init__(
        self,
        base_url: str = BASE_URL,
        token: str | None = None,
        throttler: Callable[..., Awaitable[Any]] | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Set up the client; nothing is sent until a method is called."""
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._throttler = throttler
        self._session = session
        self._owns_session = session is None

    async def close(self) -> None:
        """Close the HTTP connection pool this client opened."""
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        """Return the connection pool, creating it on first use."""
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT),
            )
        return self._session

    async def request(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        method: str = "GET",
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Send one request and return the decoded body.

        :param path: Path under the API root, without a leading slash.
        :param params: Query parameters; ``None`` values are dropped.
        :param method: HTTP method.
        :param json: Request body, for the few endpoints that take one.
        """
        if self._throttler is not None:
            await self._throttler()
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        query = {key: value for key, value in (params or {}).items() if value is not None}
        url = f"{self.base_url}/{path.lstrip('/')}"
        async with self.session.request(
            method, url, params=query, headers=headers, json=json
        ) as response:
            if response.status == 401:
                raise AuthenticationError("Musika Berria rejected the token")
            if response.status == 429:
                retry_after = _retry_after(response.headers)
                raise RateLimitedError("Musika Berria asked the client to slow down", retry_after)
            if response.status == 404:
                raise KeyError(f"Not found: {path}")
            if response.status == 422:
                payload = await _json_or_empty(response)
                if payload.get("error_code") == "source_unavailable":
                    raise SourceUnavailableError(
                        str(payload.get("message", "Playback source is unavailable"))
                    )
                if path.startswith("auth/"):
                    # the platform answers a rejected credential or token with a validation error
                    raise AuthenticationError("Musika Berria rejected the credentials")
                raise MusikaBerriaError(
                    f"Musika Berria rejected the request: {payload.get('message')}"
                )
            if response.status >= 400:
                raise MusikaBerriaError(f"HTTP {response.status} on {path}")
            return await _json_or_empty(response)

    # --- authentication ---------------------------------------------------

    async def login(self, email: str, password: str) -> str:
        """Sign in and return the bearer token."""
        payload = await self.request(
            "auth/login", method="POST", json={"email": email, "password": password}
        )
        return self._store_token(payload)

    async def refresh(self) -> str:
        """Renew the current token; the API rotates it."""
        payload = await self.request("auth/refresh", method="POST")
        return self._store_token(payload)

    def _store_token(self, payload: dict[str, Any]) -> str:
        """
        Keep the token of an answer, refusing an answer that carries none.

        Both the sign-in and the rotation answer with a ``TokenPayload``, whose field the
        specification names ``access_token``.
        """
        raw = _data_of(payload).get("access_token")
        if not isinstance(raw, str) or not raw:
            raise AuthenticationError("Musika Berria did not return a token")
        self.token = raw
        return raw

    # --- catalogue --------------------------------------------------------

    async def search(
        self,
        query: str,
        content_types: list[str] | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """
        Search the catalogue and return the raw hits.

        :param query: Free text; the API matches titles.
        :param content_types: Restrict to these content types, such as ``abestia``.
        :param limit: Maximum number of hits.
        """
        payload = await self.request(
            "search",
            params={
                "q": query,
                "content_types": ",".join(content_types) if content_types else None,
                "per_page": min(limit, MAX_PER_PAGE),
            },
        )
        return _entries_of(payload)

    async def songs(self, **filters: Any) -> list[dict[str, Any]]:
        """List songs, with the filters the API declares (``artista_nagusia_slug``, ``generoak``)."""
        return await self._listing("abestiak", filters)

    async def albums(self, **filters: Any) -> list[dict[str, Any]]:
        """List albums, with the filters the API declares (``taldea_slug``, ``urtea``)."""
        return await self._listing("diskoak", filters)

    async def artists(self, **filters: Any) -> list[dict[str, Any]]:
        """List artists, with the filters the API declares (``generoak``, ``herria``)."""
        return await self._listing("taldeak", filters)

    async def playlists(self, **filters: Any) -> list[dict[str, Any]]:
        """List playlists, with the filters the API declares (``mota``, ``artista_slug``)."""
        return await self._listing("zerrendak", filters)

    async def podcasts(self, **filters: Any) -> list[dict[str, Any]]:
        """List podcasts."""
        return await self._listing("podcastak", filters)

    async def episodes(self, **filters: Any) -> list[dict[str, Any]]:
        """List podcast episodes, ``podcasta_slug`` for the episodes of one podcast."""
        return await self._listing("podcast-atalak", filters)

    async def _listing(self, collection: str, filters: dict[str, Any]) -> list[dict[str, Any]]:
        """Return one page of a collection."""
        return _entries_of(await self.request(collection, params=filters))

    async def song(self, slug: str) -> dict[str, Any]:
        """Return one song by slug."""
        return _data_of(await self.request(f"abestiak/{slug}"))

    async def album(self, slug: str) -> dict[str, Any]:
        """Return one album by slug, with its tracklist under ``relations``."""
        return _data_of(await self.request(f"diskoak/{slug}"))

    async def artist(self, slug: str) -> dict[str, Any]:
        """Return one artist by slug."""
        return _data_of(await self.request(f"taldeak/{slug}"))

    async def playlist(self, slug: str) -> dict[str, Any]:
        """Return one playlist by slug, with its songs under ``relations``."""
        return _data_of(await self.request(f"zerrendak/{slug}"))

    async def podcast(self, slug: str) -> dict[str, Any]:
        """Return one podcast by slug."""
        return _data_of(await self.request(f"podcastak/{slug}"))

    async def favourites(
        self,
        collection: str,
        page: int = 1,
        per_page: int = MAX_PER_PAGE,
    ) -> list[dict[str, Any]]:
        """
        Return one page of the favourites of the signed-in account.

        The platform has no listing endpoint for favourites: each collection serves its own with
        ``only_favorites=1``, which is how the website builds the library of an account.

        :param collection: ``taldeak``, ``diskoak``, ``abestiak`` or ``zerrendak``.
        :param page: One-based page index.
        :param per_page: Entries per page, at most 50.
        """
        payload = await self.request(
            collection,
            params={
                "only_favorites": 1,
                "sort": "-favorited_at",
                "page": page,
                "per_page": min(per_page, MAX_PER_PAGE),
            },
        )
        return _entries_of(payload)

    async def user_playlists(self, per_page: int = 100) -> list[dict[str, Any]]:
        """Return the playlists of the signed-in account."""
        return _entries_of(await self.request("user/playlists", params={"per_page": per_page}))

    async def charts(self) -> dict[str, Any]:
        """Return the platform-wide charts."""
        return await self.request("charts")

    # --- playback ---------------------------------------------------------

    async def stream(
        self,
        collection: str,
        slug: str,
        source: str = "auto",
        episode: int | None = None,
    ) -> dict[str, Any]:
        """
        Resolve a playback URL for one entry.

        :param collection: ``abestiak``, ``bideoak`` or ``podcast_atalak``.
        :param slug: Slug of the entry.
        :param source: Force a source: ``auto``, ``wowza``, ``bandcamp``, ``youtube``, ``external``.
        :param episode: Zero-based episode index, for podcast collections.
        """
        payload = await self.request(
            f"streaming/{collection}/{slug}",
            params={"source": source, "episode": episode},
        )
        return _data_of(payload)

    async def report_play(self, content_type: str, content_id: str, seconds: int) -> None:
        """
        Report a qualified play to the platform.

        The platform counts a play after 30 seconds of continuous playback, once per entry and day,
        so an earlier report is harmless but pointless. It identifies a listening session by a
        UUID of the client's choosing and deduplicates on it.

        :param content_type: Collection of the entry: ``abestia`` or ``podcast_atala``.
        :param content_id: UUID of the entry, not its slug.
        :param seconds: Seconds of continuous playback.
        """
        await self.request(
            "tracking/events",
            method="POST",
            json={
                "content_type": content_type,
                "content_id": content_id,
                "event_type": "play",
                "event_metadata": {
                    "listening_id": str(uuid.uuid4()),
                    "continuous_playback_ms": seconds * 1000,
                },
            },
        )


class TokenExpiry:
    """Read the expiry of a signed Wowza playback URL."""

    @staticmethod
    def from_url(url: str, safety_margin: int = 30) -> int | None:
        """
        Return the Unix time the URL stops working, or ``None`` when it carries no token.

        The platform hands out HLS manifests signed with a SecureToken whose end time travels in the
        ``wowzatokenendtime`` query parameter. Music Assistant needs it to fetch a fresh URL before
        the one it holds lapses.
        """
        marker = "wowzatokenendtime="
        start = url.find(marker)
        if start == -1:
            return None
        value = url[start + len(marker) :].split("&", 1)[0]
        try:
            end_time = int(value)
        except ValueError:
            return None
        return max(end_time - safety_margin, int(time.time()) + 5)


def _data_of(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the ``data`` object of an answer, or the answer itself when it has none."""
    entry = payload.get("data")
    return entry if isinstance(entry, dict) else payload


def _entries_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the entries of a listing."""
    entries = payload.get("data")
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


async def _json_or_empty(response: aiohttp.ClientResponse) -> dict[str, Any]:
    """Decode a JSON body, tolerating an empty or non-JSON one."""
    try:
        payload = await response.json(content_type=None)
    except ValueError, aiohttp.ContentTypeError:
        return {}
    return payload if isinstance(payload, dict) else {"data": payload}


def _retry_after(headers: Mapping[str, str]) -> float:
    """Return the wait a 429 asks for, in seconds."""
    header = headers.get("retry-after")
    if header is None:
        return 5.0
    try:
        return max(float(header), 1.0)
    except ValueError:
        return 5.0


async def sleep_for(seconds: float) -> None:
    """Wait without blocking the event loop."""
    await asyncio.sleep(seconds)
