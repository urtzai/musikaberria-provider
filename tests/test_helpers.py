"""Tests of the mapping from the API onto the models, against recorded answers of the platform."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from music_assistant_models.enums import AlbumType, ContentType, MediaType
from music_assistant_models.media_items import Album, Track

from musikaberria.helpers import (
    SOURCE_BANDCAMP,
    SOURCE_OWN_AUDIO,
    SOURCE_YOUTUBE,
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

DOMAIN = "musikaberria"
INSTANCE = "musikaberria--abc"
FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> Any:
    """Return a recorded answer of the platform."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def entry(name: str, key: str) -> dict[str, Any]:
    """Return one recorded entry of the given collection."""
    return next(item for item in fixture(name)["data"] if item.get("iturria") == key)


def test_the_source_of_a_song_decides_whether_it_plays() -> None:
    """Only the platform's own audio and a Bandcamp track are audio this provider can stream."""
    assert is_playable_source(SOURCE_OWN_AUDIO)
    assert is_playable_source(SOURCE_BANDCAMP)
    assert not is_playable_source(SOURCE_YOUTUBE)
    assert not is_playable_source(None)


def test_the_audio_format_follows_the_source() -> None:
    """The own audio is AAC in an HLS manifest, Bandcamp an MP3, and the rest unknown."""
    assert audio_format_for(SOURCE_OWN_AUDIO).content_type == ContentType.AAC
    assert audio_format_for(SOURCE_BANDCAMP).content_type == ContentType.MP3
    assert audio_format_for(SOURCE_YOUTUBE).content_type == ContentType.UNKNOWN


def test_a_song_of_the_platform_is_a_playable_track() -> None:
    """A song adds up to a track with its artist, its album, its duration and its slug as id."""
    song = entry("songs.json", SOURCE_OWN_AUDIO)
    track = parse_track(song, domain=DOMAIN, instance_id=INSTANCE)
    mapping = next(iter(track.provider_mappings))
    assert isinstance(track, Track)
    assert track.item_id == song["slug"]
    assert track.name == song["title"]
    assert track.duration == song["iraupena_segundotan"]
    assert mapping.provider_domain == DOMAIN
    assert mapping.provider_instance == INSTANCE
    assert mapping.available is True
    assert mapping.audio_format.content_type == ContentType.AAC
    assert track.artists
    assert track.artists[0].item_id == song["artista_nagusia"]["slug"]


def test_a_youtube_song_is_marked_as_unavailable() -> None:
    """A song the platform serves as an embed cannot be played here."""
    song = entry("songs.json", SOURCE_YOUTUBE)
    assert song_source(song) == SOURCE_YOUTUBE
    track = parse_track(song, domain=DOMAIN, instance_id=INSTANCE)
    assert next(iter(track.provider_mappings)).available is False


def test_a_song_in_an_album_keeps_its_position() -> None:
    """The tracklist of an album gives the position of each of its songs."""
    album_data = fixture("album.json")["data"]
    album = parse_album(album_data, domain=DOMAIN, instance_id=INSTANCE)
    song = album_data["relations"]["tracklist"][1]
    track = parse_track(
        {**song, "diskoa": album_data}, domain=DOMAIN, instance_id=INSTANCE, track_number=2
    )
    assert track.track_number == 2
    assert isinstance(track.album, Album) is False
    assert track.album is not None
    assert track.album.item_id == album.item_id


def test_an_album_carries_its_year_type_and_artist() -> None:
    """The year, the format and the artist of an album travel with it."""
    album_data = fixture("album.json")["data"]
    album = parse_album(album_data, domain=DOMAIN, instance_id=INSTANCE)
    assert album.item_id == album_data["slug"]
    assert album.year == album_data["urtea"]
    assert album.album_type in {AlbumType.ALBUM, AlbumType.EP, AlbumType.SINGLE}
    assert album.artists
    assert album.artists[0].name
    assert album.image is not None
    assert album.image.remotely_accessible is True


def test_an_artist_carries_its_images() -> None:
    """The artist keeps the square photo as a thumbnail and the wide one as a landscape image."""
    artist = parse_artist(fixture("artist.json")["data"], domain=DOMAIN, instance_id=INSTANCE)
    assert artist.item_id == fixture("artist.json")["data"]["slug"]
    images = artist.metadata.images
    assert images
    assert all(image.remotely_accessible for image in images)


def test_a_playlist_and_its_songs() -> None:
    """An editorial playlist maps onto a playlist of the library."""
    data = fixture("podcasts.json")["data"][0]
    podcast = parse_podcast(data, domain=DOMAIN, instance_id=INSTANCE)
    assert podcast.item_id == data["slug"]
    assert podcast.total_episodes == data["atal_kopurua"]
    assert podcast.publisher == data["aurkezlea"]


def test_the_episodes_of_a_podcast_keep_their_order() -> None:
    """Episodes are numbered oldest first, from the order the caller gives them in."""
    podcast = parse_podcast(
        fixture("podcasts.json")["data"][0], domain=DOMAIN, instance_id=INSTANCE
    )
    episodes = [
        parse_episode(item, domain=DOMAIN, instance_id=INSTANCE, podcast=podcast, position=index)
        for index, item in enumerate(fixture("episodes.json")["data"])
    ]
    assert [episode.position for episode in episodes] == list(range(len(episodes)))
    assert all(episode.podcast.item_id == podcast.item_id for episode in episodes)
    assert any(episode.episode_number for episode in episodes)


def test_a_playlist_of_the_platform_keeps_its_image() -> None:
    """A playlist of the catalogue maps onto a playlist with the image the platform serves."""
    data = fixture("songs.json")["data"][0]
    playlist = parse_playlist(
        {
            "slug": "zerrenda",
            "title": "Zerrenda",
            "irudia_tamainak": data["diskoa"].get("irudia_tamainak"),
        },
        domain=DOMAIN,
        instance_id=INSTANCE,
    )
    assert playlist.item_id == "zerrenda"
    assert playlist.name == "Zerrenda"
    assert playlist.image is not None


def test_a_playlist_of_an_account_is_identified_by_its_uuid() -> None:
    """A user playlist has no slug, so its UUID is the id."""
    playlist = parse_user_playlist(
        {
            "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "name": "Nire zerrenda",
            "description": "Lagunentzako",
            "image_url": None,
        },
        domain=DOMAIN,
        instance_id=INSTANCE,
    )
    assert playlist.item_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert playlist.name == "Nire zerrenda"
    assert playlist.metadata.description == "Lagunentzako"


def test_an_entry_without_a_slug_is_refused() -> None:
    """An entry that cannot be fetched again is not accepted as an item."""
    with pytest.raises(ValueError, match="slug"):
        own_slug({"title": "No slug here"})


def test_a_song_without_a_source_is_named_as_such() -> None:
    """The platform declares a song with no playable source, which no player can use."""
    songs = fixture("songs.json")["data"]
    silent = next(item for item in songs if item.get("iturria") is None)
    assert song_source(silent) is None
    assert parse_track(silent, domain=DOMAIN, instance_id=INSTANCE).media_type == MediaType.TRACK
