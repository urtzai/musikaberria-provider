"""Tests of the HTTP client, against recorded answers of the platform."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from musikaberria.api import (
    USER_AGENT,
    AuthenticationError,
    MusikaBerriaClient,
    MusikaBerriaError,
    RateLimitedError,
    SourceUnavailableError,
    TokenExpiry,
)

if TYPE_CHECKING:
    import aiohttp

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> Any:
    """Return a recorded answer of the platform."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    """One answer of the platform, as the client reads it."""

    def __init__(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        """Hold the status, the body and the headers of the answer."""
        self.status = status
        self.headers = headers or {}
        self._payload = payload

    async def json(self, **_kwargs: Any) -> Any:
        """Return the decoded body."""
        return self._payload


class FakeRequest:
    """The context manager aiohttp returns for one request."""

    def __init__(self, response: FakeResponse) -> None:
        """Hold the answer."""
        self._response = response

    async def __aenter__(self) -> FakeResponse:
        """Hand the answer over."""
        return self._response

    async def __aexit__(self, *_exc: object) -> bool:
        """Close nothing."""
        return False


class FakeSession:
    """A session that answers from a callable and records what it was asked."""

    def __init__(self, answer: Any) -> None:
        """Hold the callable that answers each request."""
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeRequest:
        """Record the request and return the recorded answer for it."""
        self.calls.append({"method": method, "url": url, **kwargs})
        return FakeRequest(self.answer(self.calls[-1]))


def client_for(answer: Any, token: str | None = None) -> MusikaBerriaClient:
    """Return a client whose session answers from the given callable."""
    session = cast("aiohttp.ClientSession", FakeSession(answer))
    return MusikaBerriaClient(token=token, session=session)


def answering(payload: Any, status: int = 200, headers: dict[str, str] | None = None) -> Any:
    """Return an answer that always holds the same payload."""
    return lambda _call: FakeResponse(status, payload, headers)


async def test_search_sends_the_query_and_returns_the_hits() -> None:
    """A search asks for the collections asked for and returns the raw hits."""
    client = client_for(answering(fixture("songs.json")))
    hits = await client.search("belako", ["abestia"], limit=10)
    session = cast("FakeSession", client.session)
    await client.close()
    assert len(hits) == len(fixture("songs.json")["data"])
    call = session.calls[0]
    assert call["params"]["q"] == "belako"
    assert call["params"]["content_types"] == "abestia"
    assert call["params"]["per_page"] == 10
    assert call["url"].endswith("/search")


async def test_the_throttler_runs_before_every_request() -> None:
    """Each request waits for a slot of the throttler."""
    calls: list[int] = []

    async def throttler() -> None:
        calls.append(1)

    client = MusikaBerriaClient(
        throttler=throttler,
        session=cast("aiohttp.ClientSession", FakeSession(answering({"data": []}))),
    )
    await client.songs(per_page=1)
    await client.albums(per_page=1)
    await client.close()
    assert len(calls) == 2


async def test_the_token_travels_in_the_authorization_header() -> None:
    """A configured token identifies the user on every request."""
    client = client_for(answering({"data": []}), token="a-token")  # noqa: S106  # any token
    await client.user_playlists()
    session = cast("FakeSession", client.session)
    await client.close()
    assert session.calls[0]["headers"]["Authorization"] == "Bearer a-token"


async def test_every_request_names_the_provider_as_its_user_agent() -> None:
    """The platform reads the User-Agent of every request, so the client names itself on all of them."""
    client = client_for(answering({"data": []}))
    await client.charts()
    session = cast("FakeSession", client.session)
    await client.close()
    assert session.calls[0]["headers"]["User-Agent"] == USER_AGENT


def test_the_user_agent_does_not_name_music_assistant_and_the_platform_together() -> None:
    """That pair is what the platform refuses with a 403, so the agent must not carry it."""
    assert "musicassistant-musikaberria" not in USER_AGENT.lower()


async def test_a_song_without_a_source_is_reported_as_unavailable() -> None:
    """The 422 the platform answers for an entry without a source is its own error."""
    payload = {"message": "Playback source is unavailable.", "error_code": "source_unavailable"}
    client = client_for(answering(payload, 422))
    with pytest.raises(SourceUnavailableError):
        await client.stream("abestiak", "work-song")
    await client.close()


async def test_another_rejection_is_a_generic_error() -> None:
    """A 422 that is not about the source is not taken for one."""
    client = client_for(answering({"message": "Unprocessable"}, 422))
    with pytest.raises(MusikaBerriaError):
        await client.stream("abestiak", "work-song")
    await client.close()


async def test_a_missing_entry_raises_key_error() -> None:
    """A 404 is a missing entry, which the provider maps onto MediaNotFoundError."""
    client = client_for(answering({"message": "Not found"}, 404))
    with pytest.raises(KeyError):
        await client.song("never-there")
    await client.close()


async def test_a_rejected_token_is_its_own_error() -> None:
    """A 401 is reported as the token refused, so the provider stops instead of browsing."""
    client = client_for(answering({"message": "Unauthenticated."}, 401), token="stale")  # noqa: S106
    with pytest.raises(AuthenticationError):
        await client.user_playlists()
    await client.close()


async def test_signing_in_keeps_the_token_of_the_answer() -> None:
    """The sign-in answers with a TokenPayload, whose token is the access_token field."""
    client = client_for(answering(fixture("login.json"), 200))
    token = await client.login("listener@example.eus", "secret")
    session = cast("FakeSession", client.session)
    await client.close()
    assert token == fixture("login.json")["data"]["access_token"]
    assert client.token == token
    assert session.calls[0]["url"].endswith("/auth/login")
    assert session.calls[0]["json"] == {
        "email": "listener@example.eus",
        "password": "secret",
    }


async def test_credentials_the_platform_refuses_are_its_own_error() -> None:
    """A 422 to a sign-in is a rejected credential, not a generic rejection."""
    client = client_for(answering({"message": "These credentials do not match."}, 422))
    with pytest.raises(AuthenticationError):
        await client.login("listener@example.eus", "wrong")
    await client.close()


async def test_a_rate_limit_carries_the_wait_it_asks_for() -> None:
    """The wait of a 429 reaches the caller, which can honour it."""
    client = client_for(answering({"message": "Too many"}, 429, {"retry-after": "7"}))
    with pytest.raises(RateLimitedError) as error:
        await client.songs(per_page=1)
    await client.close()
    assert error.value.retry_after == 7.0


async def test_stream_returns_the_payload_of_the_platform() -> None:
    """The stream endpoint answers with the source and the URL to play it from."""
    client = client_for(answering(fixture("streams.json")["audioa"]))
    payload = await client.stream("abestiak", "4-korrika-txekor-mix")
    session = cast("FakeSession", client.session)
    await client.close()
    assert payload["provider"] == "wowza"
    assert "playlist.m3u8" in payload["stream_url"]
    assert session.calls[0]["url"].endswith("/streaming/abestiak/4-korrika-txekor-mix")


async def test_a_play_is_reported_with_the_fields_the_platform_counts() -> None:
    """A play carries the entry, the event type and the evidence of the playback."""
    client = client_for(answering({"id": "1", "counted": True}, 201))
    await client.report_play("abestia", "11111111-2222-3333-4444-555555555555", 42)
    session = cast("FakeSession", client.session)
    await client.close()
    sent = session.calls[0]["json"]
    assert sent["content_type"] == "abestia"
    assert sent["content_id"] == "11111111-2222-3333-4444-555555555555"
    assert sent["event_type"] == "play"
    assert sent["event_metadata"]["continuous_playback_ms"] == 42000
    assert len(sent["event_metadata"]["listening_id"]) == 36


async def test_favourites_ask_for_the_favourites_of_each_collection() -> None:
    """The library of an account is its favourites, one collection at a time."""
    client = client_for(answering(fixture("songs.json")))
    entries = await client.favourites("abestiak", page=2)
    session = cast("FakeSession", client.session)
    await client.close()
    assert entries
    call = session.calls[0]
    assert call["url"].endswith("/abestiak")
    assert call["params"]["only_favorites"] == 1
    assert call["params"]["page"] == 2


def test_the_expiry_of_a_signed_url_is_read_from_it() -> None:
    """A signed HLS URL tells when it stops working, with the margin a caller asks for."""
    url = fixture("streams.json")["audioa"]["stream_url"]
    expires_at = TokenExpiry.from_url(url)
    assert expires_at is not None
    assert expires_at == 4102444800 - 30
    assert TokenExpiry.from_url("https://bandcamp.com/stream_redirect?enc=mp3-128") is None
