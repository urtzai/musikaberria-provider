"""
Music provider for Musika Berria, the Basque music platform of Berria (musikaberria.eus).

The platform publishes a documented REST API whose catalogue, search, charts, streaming and play
tracking are open: a bearer token only adds the favourites, the playlists and the history of an
account. This provider therefore works as a guest, and offers the library of an account when the
user signs in.

A song is played from one of three sources, which the platform decides on and declares in the
``iturria`` field of every entry: its own audio (a signed HLS manifest), a Bandcamp MP3, or a
YouTube embed. An embed cannot be streamed, so a song of that kind is offered as unavailable here
and its playback is routed to the YouTube Music provider when the server has one set up (see
``get_stream_details``).
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Sequence
from typing import TYPE_CHECKING, Any, TypeVar, cast

from music_assistant_models.enums import MediaType, ProviderFeature, StreamType
from music_assistant_models.errors import (
    LoginFailed,
    MediaNotFoundError,
    ResourceTemporarilyUnavailable,
)
from music_assistant_models.media_items import (
    Album,
    Artist,
    BrowseFolder,
    ItemMapping,
    MediaItemType,
    Playlist,
    Podcast,
    PodcastEpisode,
    SearchResults,
    Track,
)
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.controllers.cache import use_cache
from music_assistant.helpers.throttle_retry import Throttler
from music_assistant.models.music_provider import MusicProvider

from .api import (
    AuthenticationError,
    MusikaBerriaClient,
    MusikaBerriaError,
    RateLimitedError,
    SourceUnavailableError,
    TokenExpiry,
)
from .helpers import (
    SOURCE_BANDCAMP,
    SOURCE_OWN_AUDIO,
    SOURCE_YOUTUBE,
    album_mapping,
    audio_format_for,
    is_playable_source,
    own_slug,
    parse_album,
    parse_artist,
    parse_episode,
    parse_playlist,
    parse_podcast,
    parse_track,
    parse_user_playlist,
    song_source,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.config_entries import ConfigEntry, ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

_Parsed = TypeVar("_Parsed")

CONF_EMAIL = "email"
CONF_PASSWORD = "***"  # noqa: S105  # the key of a config entry, not a password
CONF_TOKEN = "token"  # noqa: S105  # the key of a config entry, not a token
CONF_YOUTUBE_VIA_YTMUSIC = "youtube_via_ytmusic"

# the domain of the provider that can play a YouTube video
YTMUSIC_DOMAIN = "ytmusic"
# the API pages at 50 entries at most and throttles per user
PAGE_SIZE = 50
# requests per second against the platform, well under what it serves its own web client
RATE_LIMIT = 8
# how long an entry of the catalogue is reused before it is fetched again
CACHE_TTL = 3600 * 6
# seconds of playback the platform counts as a play
PLAY_THRESHOLD = 30
# the UUIDs of the entries seen, which the play tracking needs and no listing carries
MAX_TRACKED_UUIDS = 5000

BROWSE_FOLDERS = {
    "berrienak": "Berrienak (new releases)",
    "charts": "Charts",
    "zerrendak": "Playlists",
    "podcastak": "Podcasts",
}


def _has_account(config: ProviderConfig) -> bool:
    """Return whether the configuration carries something to sign in with."""
    token = config.get_value(CONF_TOKEN)
    if isinstance(token, str) and token:
        return True
    return bool(config.get_value(CONF_EMAIL) and config.get_value(CONF_PASSWORD))


def _supported_features(config: ProviderConfig) -> set[ProviderFeature]:
    """Return what this instance offers; the library of an account needs a sign-in."""
    features = {
        ProviderFeature.BROWSE,
        ProviderFeature.SEARCH,
        ProviderFeature.ARTIST_ALBUMS,
    }
    if _has_account(config):
        features |= {
            ProviderFeature.LIBRARY_ARTISTS,
            ProviderFeature.LIBRARY_ALBUMS,
            ProviderFeature.LIBRARY_TRACKS,
            ProviderFeature.LIBRARY_PLAYLISTS,
        }
    return features


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return MusikaBerriaProvider(mass, manifest, config, _supported_features(config))


class MusikaBerriaProvider(MusicProvider):
    """Provider for the Musika Berria platform."""

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature],
    ) -> None:
        """Set up the provider and its HTTP client."""
        super().__init__(mass, manifest, config, supported_features)
        self._throttler = Throttler(rate_limit=RATE_LIMIT, period=1.0)
        self.client = MusikaBerriaClient(throttler=self._throttler.acquire)
        # slug -> UUID of the entries seen, which the play tracking needs
        self._uuids: dict[str, str] = {}

    @property
    def is_streaming_provider(self) -> bool:
        """Return True: the catalogue of the platform is larger than the user's library."""
        return True

    async def handle_async_init(self) -> None:
        """Sign in when the configuration carries credentials."""
        token = self.config.get_value(CONF_TOKEN)
        email = self.config.get_value(CONF_EMAIL)
        password = self.config.get_value(CONF_PASSWORD)
        if not _has_account(self.config):
            self.logger.info("Browsing Musika Berria as a guest, without an account")
            return
        if email and password:
            try:
                self.client.token = await self.client.login(str(email), str(password))
            except AuthenticationError as err:
                msg = "Musika Berria rejected the credentials"
                raise LoginFailed(msg) from err
            except MusikaBerriaError as err:
                msg = f"Could not sign in to Musika Berria: {err}"
                raise LoginFailed(msg) from err
            self.logger.info("Signed in to Musika Berria as %s", email)
        elif isinstance(token, str):
            self.client.token = token

    async def unload(self, is_removed: bool = False) -> None:  # noqa: FBT001, FBT002
        """Close the HTTP connection pool."""
        await self.client.close()

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of this provider instance."""
        from music_assistant_models.config_entries import ConfigEntry  # noqa: PLC0415
        from music_assistant_models.enums import ConfigEntryType  # noqa: PLC0415

        return (
            ConfigEntry(
                key=CONF_EMAIL,
                type=ConfigEntryType.STRING,
                required=False,
                label="E-mail of your Musika Berria account",
                description=(
                    "Optional. Without an account the catalogue is browsable and playable; with "
                    "one, your favourites and your playlists are synced into the library."
                ),
            ),
            ConfigEntry(
                key=CONF_PASSWORD,
                type=ConfigEntryType.SECURE_STRING,
                required=False,
                label="Password of your Musika Berria account",
            ),
            ConfigEntry(
                key=CONF_TOKEN,
                type=ConfigEntryType.SECURE_STRING,
                required=False,
                label="Access token instead of an e-mail and a password",
                description=(
                    "Optional and advanced: the bearer token the platform issues, when you would "
                    "rather not store the password of the account."
                ),
                category="advanced",
            ),
            ConfigEntry(
                key=CONF_YOUTUBE_VIA_YTMUSIC,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                label="Play the YouTube songs through YouTube Music",
                description=(
                    "Part of the catalogue is a YouTube embed, which cannot be streamed. With "
                    "this on and a YouTube Music provider set up in the server, such a song is "
                    "played through it; otherwise it is listed as unavailable."
                ),
            ),
        )

    # --- search and browse ------------------------------------------------

    async def search(
        self,
        search_query: str,
        media_types: list[MediaType],
        limit: int = 5,
    ) -> SearchResults:
        """Search the catalogue of the platform."""
        content_types = _content_types_for(media_types)
        if not content_types:
            return SearchResults()
        try:
            hits = await self.client.search(search_query, content_types, limit=limit)
        except MusikaBerriaError as err:
            self.logger.warning("Search on Musika Berria failed: %s", err)
            return SearchResults()
        return self._hits_to_results(hits, media_types, limit)

    def _hits_to_results(
        self,
        hits: list[dict[str, Any]],
        media_types: list[MediaType],
        limit: int,
    ) -> SearchResults:
        """Group the hits of a search into the media types Music Assistant asked for."""
        results = SearchResults()
        artists: list[Artist | ItemMapping] = []
        albums: list[Album | ItemMapping] = []
        tracks: list[Track | ItemMapping] = []
        playlists: list[Playlist | ItemMapping] = []
        podcasts: list[Podcast | ItemMapping] = []
        for hit in hits:
            entry = hit.get("entry") if isinstance(hit.get("entry"), dict) else hit
            if not isinstance(entry, dict):
                continue
            content_type = hit.get("content_type") or entry.get("collection")
            try:
                if content_type == "taldea" and MediaType.ARTIST in media_types:
                    artists.append(self._parse(parse_artist, entry))
                elif content_type == "diskoa" and MediaType.ALBUM in media_types:
                    albums.append(self._parse(parse_album, entry))
                elif content_type == "abestia" and MediaType.TRACK in media_types:
                    tracks.append(self._parse_track(entry))
                elif content_type == "zerrenda" and MediaType.PLAYLIST in media_types:
                    playlists.append(self._parse(parse_playlist, entry))
                elif content_type == "podcasta" and MediaType.PODCAST in media_types:
                    podcasts.append(self._parse(parse_podcast, entry))
            except (KeyError, ValueError) as err:
                self.logger.debug("Skipping a search hit of Musika Berria: %s", err)
        results.artists = artists[:limit]
        results.albums = albums[:limit]
        results.tracks = tracks[:limit]
        results.playlists = playlists[:limit]
        results.podcasts = podcasts[:limit]
        return results

    async def browse(self, path: str) -> Sequence[MediaItemType | ItemMapping | BrowseFolder]:
        """Browse the catalogue of the platform."""
        sub_path = path.split("://", 1)[-1].strip("/")
        if not sub_path:
            return [
                BrowseFolder(
                    item_id=key,
                    provider=self.instance_id,
                    name=name,
                    path=f"{self.instance_id}://{key}",
                )
                for key, name in BROWSE_FOLDERS.items()
            ]
        try:
            if sub_path == "berrienak":
                entries = await self.client.songs(per_page=25, sort="-date")
                return [self._parse_track(entry) for entry in entries]
            if sub_path == "charts":
                return await self._browse_charts()
            if sub_path == "zerrendak":
                entries = await self.client.playlists(per_page=25, mota="editoriala")
                return [self._parse(parse_playlist, entry) for entry in entries]
            if sub_path == "podcastak":
                entries = await self.client.podcasts(per_page=25)
                return [self._parse(parse_podcast, entry) for entry in entries]
        except (MusikaBerriaError, KeyError, ValueError) as err:
            self.logger.warning("Browsing %s on Musika Berria failed: %s", sub_path, err)
        return []

    async def _browse_charts(self) -> list[Track]:
        """Return the songs of the platform-wide charts."""
        payload = await self.client.charts()
        entries: Any = payload.get("data") or payload.get("abestiak") or []
        if isinstance(entries, dict):
            entries = entries.get("data") or []
        return [self._parse_track(entry) for entry in entries if isinstance(entry, dict)]

    # --- catalogue --------------------------------------------------------

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def get_artist(self, prov_artist_id: str) -> Artist:
        """Return one artist of the catalogue."""
        return self._parse(parse_artist, await self._get(self.client.artist, prov_artist_id))

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def get_artist_albums(self, prov_artist_id: str) -> list[Album]:
        """Return the discography of an artist, newest first."""
        entries = await self.client.albums(
            taldea_slug=prov_artist_id, sort="-urtea", per_page=PAGE_SIZE
        )
        return [self._parse(parse_album, entry) for entry in entries]

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def get_album(self, prov_album_id: str) -> Album:
        """Return one album of the catalogue."""
        return self._parse(parse_album, await self._get(self.client.album, prov_album_id))

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def get_album_tracks(self, prov_album_id: str) -> list[Track]:
        """Return the tracklist of an album, in the order of the album."""
        album_data = await self._get(self.client.album, prov_album_id)
        album = self._parse(parse_album, album_data)
        relations = album_data.get("relations") or {}
        tracks: list[Track] = []
        for position, entry in enumerate(relations.get("tracklist") or [], start=1):
            if not isinstance(entry, dict):
                continue
            tracks.append(
                self._parse_track(
                    {**entry, "diskoa": album_data}, album=album, track_number=position
                )
            )
        return tracks

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def get_track(self, prov_track_id: str) -> Track:
        """Return one song of the catalogue."""
        return self._parse_track(await self._get(self.client.song, prov_track_id))

    async def get_playlist(self, prov_playlist_id: str) -> Playlist:
        """Return one playlist of the platform."""
        return self._parse(parse_playlist, await self._get(self.client.playlist, prov_playlist_id))

    async def get_playlist_tracks(
        self,
        prov_playlist_id: str,
        page: int = 0,
    ) -> Sequence[Track]:
        """Return the songs of a playlist, in the order of the playlist."""
        if page:
            # the API serves the whole playlist at once
            return []
        playlist_data = await self._get(self.client.playlist, prov_playlist_id)
        relations = playlist_data.get("relations") or {}
        return [
            self._parse_track(entry)
            for entry in relations.get("abestiak") or []
            if isinstance(entry, dict)
        ]

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def get_podcast(self, prov_podcast_id: str) -> Podcast:
        """Return one podcast of the platform."""
        return self._parse(parse_podcast, await self._get(self.client.podcast, prov_podcast_id))

    async def get_podcast_episodes(
        self,
        prov_podcast_id: str,
    ) -> AsyncGenerator[PodcastEpisode]:
        """Yield the episodes of a podcast, oldest first."""
        podcast = await self.get_podcast(prov_podcast_id)
        entries = await self._podcast_episodes(prov_podcast_id)
        for position, entry in enumerate(entries):
            yield self._parse_episode(entry, podcast=podcast, position=position)

    @use_cache(CACHE_TTL, allow_expired_cache=True)
    async def _podcast_episodes(self, prov_podcast_id: str) -> list[dict[str, Any]]:
        """Return the episodes of a podcast, oldest first, as the platform serves them."""
        return await self.client.episodes(
            podcasta_slug=prov_podcast_id, sort="date", per_page=PAGE_SIZE
        )

    # --- playback ---------------------------------------------------------

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """
        Return the stream details of an entry.

        The platform resolves the source itself, and its answer decides what happens here: its own
        audio and a Bandcamp track are streamed, while a YouTube embed is played through the
        YouTube Music provider when one is set up, and refused otherwise.
        """
        if media_type == MediaType.PODCAST_EPISODE:
            return await self._episode_stream_details(item_id)
        try:
            payload = await self.client.stream("abestiak", item_id)
        except SourceUnavailableError as err:
            msg = f"Musika Berria has no playable source for '{item_id}'"
            raise MediaNotFoundError(msg) from err
        except (MusikaBerriaError, KeyError) as err:
            msg = f"Could not resolve the playback of '{item_id}' on Musika Berria: {err}"
            raise ResourceTemporarilyUnavailable(msg) from err
        stream_url = payload.get("stream_url")
        if not isinstance(stream_url, str) or not stream_url:
            msg = f"Musika Berria returned no stream for '{item_id}'"
            raise MediaNotFoundError(msg)
        if payload.get("provider") == SOURCE_YOUTUBE:
            delegated = await self._stream_from_ytmusic(payload, item_id)
            if delegated is not None:
                return delegated
            msg = (
                f"'{item_id}' is a YouTube video on Musika Berria, which cannot be streamed here; "
                "set up the YouTube Music provider to play it"
            )
            raise MediaNotFoundError(msg)
        return self._stream_details(item_id, stream_url, payload.get("provider"))

    async def _episode_stream_details(self, item_id: str) -> StreamDetails:
        """Return the stream details of a podcast episode, which is always external audio."""
        try:
            payload = await self.client.stream("podcast_atalak", item_id)
        except SourceUnavailableError as err:
            msg = f"Musika Berria has no playable source for the episode '{item_id}'"
            raise MediaNotFoundError(msg) from err
        except (MusikaBerriaError, KeyError) as err:
            msg = f"Could not resolve the playback of the episode '{item_id}': {err}"
            raise ResourceTemporarilyUnavailable(msg) from err
        stream_url = payload.get("stream_url")
        if not isinstance(stream_url, str) or not stream_url:
            msg = f"Musika Berria returned no stream for the episode '{item_id}'"
            raise MediaNotFoundError(msg)
        return self._stream_details(
            item_id, stream_url, payload.get("provider"), media_type=MediaType.PODCAST_EPISODE
        )

    def _stream_details(
        self,
        item_id: str,
        stream_url: str,
        provider: Any,
        media_type: MediaType = MediaType.TRACK,
    ) -> StreamDetails:
        """Build the stream details of a source the platform serves as audio."""
        return StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            audio_format=audio_format_for(
                SOURCE_BANDCAMP if provider == SOURCE_BANDCAMP else SOURCE_OWN_AUDIO
            ),
            stream_type=StreamType.HTTP,
            path=stream_url,
            media_type=media_type,
            expiration=_expiration_of(stream_url),
            allow_seek=True,
            can_seek=True,
        )

    async def _stream_from_ytmusic(
        self, payload: dict[str, Any], item_id: str
    ) -> StreamDetails | None:
        """
        Ask the YouTube Music provider to play a song of Musika Berria that is a YouTube video.

        A YouTube song cannot be streamed, and this provider does not decode one: the stream comes
        from the YouTube Music provider, when the server has it set up and knows the video.
        """
        provider = self._ytmusic_provider()
        if provider is None:
            return None
        query = _video_id(payload) or str(payload.get("title") or item_id)
        try:
            result = await provider.search(query, [MediaType.TRACK], limit=1)
            if not result.tracks:
                self.logger.debug("YouTube Music did not find '%s' (%s)", query, item_id)
                return None
            found = result.tracks[0]
            details: StreamDetails = await provider.get_stream_details(
                found.item_id, MediaType.TRACK
            )
        except Exception as err:  # noqa: BLE001  # another provider's failure is not ours
            self.logger.debug("YouTube Music could not play '%s': %s", query, err)
            return None
        self.logger.info("Playing '%s' of Musika Berria through YouTube Music", item_id)
        return details

    async def on_streamed(self, streamdetails: StreamDetails) -> None:
        """Report a qualified play to the platform, which counts 30 seconds of playback."""
        if streamdetails.media_type not in (MediaType.TRACK, MediaType.PODCAST_EPISODE):
            return
        seconds = int(getattr(streamdetails, "seconds_streamed", 0) or 0)
        if seconds < PLAY_THRESHOLD:
            return
        uuid = self._uuids.get(streamdetails.item_id)
        if uuid is None:
            return
        content_type = "abestia" if streamdetails.media_type == MediaType.TRACK else "podcast_atala"
        try:
            await self.client.report_play(content_type, uuid, seconds)
        except (MusikaBerriaError, KeyError) as err:
            self.logger.debug("Could not report playback to Musika Berria: %s", err)

    # --- library ----------------------------------------------------------

    async def get_library_artists(self) -> AsyncGenerator[Artist]:
        """Yield the artists the signed-in account follows."""
        async for entry in self._favourites("taldeak"):
            try:
                yield self._parse(parse_artist, entry)
            except (KeyError, ValueError) as err:
                self.report_skipped_sync_item(MediaType.ARTIST, entry.get("slug"), err)

    async def get_library_albums(self) -> AsyncGenerator[Album]:
        """Yield the albums the signed-in account saved."""
        async for entry in self._favourites("diskoak"):
            try:
                yield self._parse(parse_album, entry)
            except (KeyError, ValueError) as err:
                self.report_skipped_sync_item(MediaType.ALBUM, entry.get("slug"), err)

    async def get_library_tracks(self) -> AsyncGenerator[Track]:
        """Yield the songs the signed-in account saved."""
        async for entry in self._favourites("abestiak"):
            slug = entry.get("slug")
            if not self._is_available(song_source(entry)):
                self.report_skipped_sync_item(
                    MediaType.TRACK,
                    slug if isinstance(slug, str) else None,
                    MediaNotFoundError("Musika Berria serves this song as an unplayable embed"),
                )
                continue
            try:
                yield self._parse_track(entry)
            except (KeyError, ValueError) as err:
                self.report_skipped_sync_item(MediaType.TRACK, slug, err)

    async def get_library_playlists(self) -> AsyncGenerator[Playlist]:
        """Yield the playlists of the signed-in account."""
        if not self.client.token:
            return
        try:
            entries = await self.client.user_playlists()
        except (MusikaBerriaError, KeyError) as err:
            self.logger.warning("Could not read the playlists of the account: %s", err)
            return
        for entry in entries:
            try:
                yield parse_user_playlist(entry, domain=self.domain, instance_id=self.instance_id)
            except (KeyError, ValueError) as err:
                self.report_skipped_sync_item(MediaType.PLAYLIST, entry.get("slug"), err)

    async def _favourites(self, collection: str) -> AsyncGenerator[dict[str, Any]]:
        """Yield the favourites of the signed-in account, one page at a time."""
        if not self.client.token:
            return
        page = 1
        while True:
            try:
                entries = await self.client.favourites(collection, page=page, per_page=PAGE_SIZE)
            except (MusikaBerriaError, KeyError) as err:
                self.logger.warning("Could not read the favourites of the account: %s", err)
                return
            for entry in entries:
                yield entry
            if len(entries) < PAGE_SIZE:
                return
            page += 1

    # --- parsing helpers --------------------------------------------------

    async def _get(self, fetch: Any, slug: str) -> dict[str, Any]:
        """Fetch one entry, mapping the errors of the platform onto the ones of Music Assistant."""
        try:
            data = await fetch(slug)
        except KeyError as err:
            msg = f"Musika Berria has no entry '{slug}'"
            raise MediaNotFoundError(msg) from err
        except RateLimitedError as err:
            msg = f"Musika Berria asked to wait {err.retry_after} seconds"
            raise ResourceTemporarilyUnavailable(msg) from err
        except MusikaBerriaError as err:
            msg = f"Musika Berria could not serve '{slug}': {err}"
            raise ResourceTemporarilyUnavailable(msg) from err
        if not data:
            msg = f"Musika Berria served an empty entry for '{slug}'"
            raise MediaNotFoundError(msg)
        return cast("dict[str, Any]", data)

    def _parse(self, parser: Callable[..., _Parsed], data: dict[str, Any]) -> _Parsed:
        """Run one of the parsers of the helpers module against an entry."""
        own_slug(data)
        return parser(data, domain=self.domain, instance_id=self.instance_id)

    def _parse_track(
        self,
        data: dict[str, Any],
        album: Album | ItemMapping | None = None,
        track_number: int = 0,
    ) -> Track:
        """Return a song of the catalogue, with its availability decided here."""
        slug = own_slug(data)
        uuid = data.get("id")
        if isinstance(uuid, str):
            self._remember_uuid(slug, uuid)
        return parse_track(
            data,
            domain=self.domain,
            instance_id=self.instance_id,
            album=album
            or album_mapping(data.get("diskoa"), domain=self.domain, instance_id=self.instance_id),
            track_number=track_number,
            available=self._is_available(song_source(data)),
        )

    def _ytmusic_provider(self) -> MusicProvider | None:
        """
        Return the YouTube Music provider of the server, when one can play a YouTube video.

        Both the option of this provider and a YouTube Music provider set up in the server are
        needed: this provider does not decode a YouTube video itself, so a song of that kind cannot
        be played at all without one, and is offered as unavailable.
        """
        if not self.config.get_value(CONF_YOUTUBE_VIA_YTMUSIC):
            return None
        for provider in self.mass.providers:
            if (
                isinstance(provider, MusicProvider)
                and provider.domain == YTMUSIC_DOMAIN
                and provider.available
            ):
                return provider
        return None

    def _is_available(self, source: str | None) -> bool:
        """Return whether a song of the given source can be played from this provider."""
        if is_playable_source(source):
            return True
        return source == SOURCE_YOUTUBE and self._ytmusic_provider() is not None

    def _remember_uuid(self, slug: str, uuid: str) -> None:
        """Keep the UUID of an entry, for the play tracking that runs later."""
        if len(self._uuids) > MAX_TRACKED_UUIDS:
            # the entries seen first are the ones least likely to be played next
            for stale in list(self._uuids)[: MAX_TRACKED_UUIDS // 2]:
                del self._uuids[stale]
        self._uuids[slug] = uuid

    def _parse_episode(
        self,
        data: dict[str, Any],
        *,
        podcast: Podcast | None = None,
        position: int = 0,
    ) -> PodcastEpisode:
        """Return an episode of a podcast."""
        slug = own_slug(data)
        uuid = data.get("id")
        if isinstance(uuid, str):
            self._remember_uuid(slug, uuid)
        return parse_episode(
            data,
            domain=self.domain,
            instance_id=self.instance_id,
            podcast=podcast,
            position=position,
        )


def _content_types_for(media_types: list[MediaType]) -> list[str]:
    """Return the collections of the platform that hold the media types asked for."""
    mapping = {
        MediaType.ARTIST: "taldea",
        MediaType.ALBUM: "diskoa",
        MediaType.TRACK: "abestia",
        MediaType.PLAYLIST: "zerrenda",
        MediaType.PODCAST: "podcasta",
    }
    return [value for key, value in mapping.items() if key in media_types]


def _expiration_of(stream_url: str) -> int:
    """Return the seconds a stream URL stays valid, so the server refreshes it in time."""
    expires_at = TokenExpiry.from_url(stream_url)
    if expires_at is None:
        # a Bandcamp redirect and any unsigned URL are not expected to lapse
        return 3600
    return max(int(expires_at - time.time()), 30)


def _video_id(payload: dict[str, Any]) -> str | None:
    """Return the YouTube video id of an embed the platform resolved."""
    for key in ("embed_url", "stream_url"):
        value = payload.get(key)
        if not isinstance(value, str):
            continue
        for marker in ("/embed/", "watch?v=", "youtu.be/"):
            if marker in value:
                return value.split(marker, 1)[1].split("&", 1)[0].split("?", 1)[0]
    return None
