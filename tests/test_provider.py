"""Tests of the provider, loaded by a real server, with the answers of the platform recorded."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
from music_assistant_models.enums import MediaType, ProviderTier, StreamType
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import Track

from music_assistant.mass import MusicAssistant
from music_assistant.models.music_provider import MusicProvider
from musikaberria import CONF_EMAIL, CONF_PASSWORD
from musikaberria.helpers import SOURCE_OWN_AUDIO, SOURCE_YOUTUBE
from tests import DOMAIN

if TYPE_CHECKING:
    from musikaberria import MusikaBerriaProvider

FIXTURES = Path(__file__).parent / "fixtures"
PODCAST = "murmur"


def fixture(name: str) -> Any:
    """Return a recorded answer of the platform."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def song(source: str | None) -> dict[str, Any]:
    """Return a recorded song of the given source."""
    return next(item for item in fixture("songs.json")["data"] if item.get("iturria") == source)


class Recorded:
    """The answers of the platform, so the tests run without the network."""

    def __init__(self) -> None:
        """Load the recorded answers."""
        self.streams = fixture("streams.json")
        self.songs = fixture("songs.json")["data"]
        self.podcast = next(
            item for item in fixture("podcasts.json")["data"] if item["slug"] == PODCAST
        )
        self.requested: list[str] = []

    def slug_of(self, source: str) -> str:
        """Return the slug of the recorded song of a source."""
        return str(song(source)["slug"])

    async def request(self, path: str, **_kwargs: Any) -> dict[str, Any]:
        """Answer one request of the client."""
        self.requested.append(path)
        if path == "auth/login":
            login: dict[str, Any] = fixture("login.json")
            return login
        if path.startswith("search"):
            return {"data": [{"content_type": "abestia", "entry": self.songs[0]}]}
        if path.startswith("streaming/abestiak/"):
            slug = path.rsplit("/", 1)[-1]
            for source, payload in self.streams.items():
                if self.slug_of(source) == slug:
                    answer: dict[str, Any] = payload
                    return answer
            msg = f"no recorded answer for {slug}"
            raise KeyError(msg)
        if path == f"podcastak/{PODCAST}":
            podcast_answer: dict[str, Any] = {"data": self.podcast}
            return podcast_answer
        if path == "podcast-atalak":
            return {"data": fixture("episodes.json")["data"]}
        if path.startswith("abestiak/"):
            return {"data": self.songs[0]}
        msg = f"unrecorded request: {path}"
        raise KeyError(msg)


async def provider_of(mass: MusicAssistant) -> MusikaBerriaProvider:
    """Return the provider of this repository, set up on the running server."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    # the server loads the folder as its own module, so the class is compared by domain, not here
    assert isinstance(provider, MusicProvider)
    assert provider.domain == DOMAIN
    return cast("MusikaBerriaProvider", provider)


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_search_returns_the_songs_of_the_platform(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search finds the songs the platform answers with."""
    provider = await provider_of(mass)
    recorded = Recorded()
    monkeypatch.setattr(provider.client, "request", recorded.request)
    result = await provider.search("belako", [MediaType.TRACK])
    assert result.tracks
    assert isinstance(result.tracks[0], Track)
    assert result.tracks[0].name == recorded.songs[0]["title"]


async def test_a_song_of_the_platform_streams_from_its_hls_manifest(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The own audio of the platform is an HTTP stream the server plays as it comes."""
    provider = await provider_of(mass)
    recorded = Recorded()
    monkeypatch.setattr(provider.client, "request", recorded.request)
    details = await provider.get_stream_details(recorded.slug_of(SOURCE_OWN_AUDIO), MediaType.TRACK)
    assert details.stream_type == StreamType.HTTP
    assert details.path is not None
    assert "playlist.m3u8" in str(details.path)
    # the signed token lapses, so the server is told to ask for the URL again before it does
    assert details.expiration > 0
    assert details.media_type == MediaType.TRACK


async def test_a_youtube_song_is_refused_without_youtube_music(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A YouTube song is refused as unavailable when no provider here can play an embed."""
    provider = await provider_of(mass)
    recorded = Recorded()
    monkeypatch.setattr(provider.client, "request", recorded.request)
    with pytest.raises(MediaNotFoundError, match="YouTube"):
        await provider.get_stream_details(recorded.slug_of(SOURCE_YOUTUBE), MediaType.TRACK)


async def test_a_song_with_no_source_is_listed_as_unavailable(mass: MusicAssistant) -> None:
    """An entry with no playable source is not offered as playable."""
    provider = await provider_of(mass)
    silent = song(None)
    track = provider._parse_track(silent)  # noqa: SLF001
    mapping = next(iter(track.provider_mappings))
    assert mapping.available is False


async def test_a_youtube_song_is_listed_as_unavailable_without_youtube_music(
    mass: MusicAssistant,
) -> None:
    """A YouTube song is not offered as playable when no provider here can play an embed."""
    provider = await provider_of(mass)
    assert provider._ytmusic_provider() is None  # noqa: SLF001
    track = provider._parse_track(song(SOURCE_YOUTUBE))  # noqa: SLF001
    mapping = next(iter(track.provider_mappings))
    assert mapping.available is False


async def test_a_youtube_song_is_listed_as_available_with_youtube_music(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A YouTube song is offered as playable when the server has YouTube Music set up."""
    provider = await provider_of(mass)
    youtube_music = MagicMock(spec=MusicProvider, domain="ytmusic", available=True)
    monkeypatch.setitem(mass._providers, "ytmusic--test", youtube_music)  # noqa: SLF001
    assert provider._ytmusic_provider() is youtube_music  # noqa: SLF001
    track = provider._parse_track(song(SOURCE_YOUTUBE))  # noqa: SLF001
    mapping = next(iter(track.provider_mappings))
    assert mapping.available is True


async def test_the_episodes_of_a_podcast_come_oldest_first(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The episodes of a podcast are numbered from the oldest, as Music Assistant sorts on it."""
    provider = await provider_of(mass)
    recorded = Recorded()
    monkeypatch.setattr(provider.client, "request", recorded.request)
    episodes = [episode async for episode in provider.get_podcast_episodes(PODCAST)]
    assert len(episodes) == len(fixture("episodes.json")["data"])
    assert [episode.position for episode in episodes] == list(range(len(episodes)))
    assert all(episode.podcast.item_id == PODCAST for episode in episodes)


async def test_a_guest_has_an_empty_library(mass: MusicAssistant) -> None:
    """Without an account the provider offers nothing as a library, so nothing is ever removed."""
    provider = await provider_of(mass)
    assert [track async for track in provider.get_library_tracks()] == []
    assert [playlist async for playlist in provider.get_library_playlists()] == []


async def test_the_credentials_of_the_config_are_signed_in(
    mass: MusicAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The e-mail and password of the config become a session instead of a refusal."""
    provider = await provider_of(mass)
    recorded = Recorded()
    monkeypatch.setattr(provider.client, "request", recorded.request)
    provider.config.values[CONF_EMAIL].value = "listener@example.eus"
    provider.config.values[CONF_PASSWORD].value = "secret"
    await provider.handle_async_init()
    assert provider.client.token == fixture("login.json")["data"]["access_token"]
    assert "auth/login" in recorded.requested
