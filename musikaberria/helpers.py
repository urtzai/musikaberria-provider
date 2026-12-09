"""
Map the JSON of the Musika Berria API onto the models Music Assistant works with.

Every entry of the catalogue carries a ``slug`` (the id the API takes in its paths) and a ``title``.
The slug is the item id here: the API has no lookup by UUID, so a slug is the only id an item can
be fetched by once it is known. The values returned by the platform are never trusted for shape, as
some of them come from a migration.
"""

from __future__ import annotations

from typing import Any, Final

from music_assistant_models.enums import AlbumType, ContentType, ImageType, MediaType
from music_assistant_models.media_items import (
    Album,
    Artist,
    AudioFormat,
    ItemMapping,
    MediaItemImage,
    Playlist,
    Podcast,
    PodcastEpisode,
    ProviderMapping,
    Track,
    UniqueList,
)

# values of the ``iturria`` field: the source the platform itself plays the song from
SOURCE_OWN_AUDIO: Final[str] = "audioa"
SOURCE_BANDCAMP: Final[str] = "bandcamp"
SOURCE_YOUTUBE: Final[str] = "youtube"

# the platform declares the sizes it serves as ``<width>x<height>``
SQUARE_SIZES: Final[tuple[str, ...]] = ("700x700", "400x400", "200x200")
WIDE_SIZES: Final[tuple[str, ...]] = ("1600x800", "800x450")

PLAYABLE_SOURCES: Final[frozenset[str]] = frozenset({SOURCE_OWN_AUDIO, SOURCE_BANDCAMP})


def own_slug(data: dict[str, Any]) -> str:
    """Return the slug of an entry, raising when the API served it without one."""
    slug = data.get("slug")
    if not isinstance(slug, str) or not slug:
        msg = "Musika Berria served an entry without a slug"
        raise ValueError(msg)
    return slug


def title_of(data: dict[str, Any], fallback: str = "Unknown") -> str:
    """Return the display title of an entry."""
    title = data.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return fallback


def song_source(data: dict[str, Any]) -> str | None:
    """
    Return the source the platform plays this song from.

    ``audioa`` is the platform's own audio, served as a signed HLS manifest, ``bandcamp`` a direct
    MP3 and ``youtube`` an embed, which no HTTP stream can play. ``None`` marks a song with no
    playable source at all.
    """
    source = data.get("iturria")
    return source if isinstance(source, str) else None


def is_playable_source(source: str | None) -> bool:
    """Return whether the platform serves the source as audio a player can stream."""
    return source in PLAYABLE_SOURCES


def audio_format_for(source: str | None) -> AudioFormat:
    """Return the audio format a source is served in."""
    if source == SOURCE_OWN_AUDIO:
        # HLS renditions of 96, 192 and 320 kbps; the player picks one, so no bit rate is claimed
        return AudioFormat(content_type=ContentType.AAC, codec_type=ContentType.AAC)
    if source == SOURCE_BANDCAMP:
        return AudioFormat(content_type=ContentType.MP3, codec_type=ContentType.MP3, bit_rate=128)
    return AudioFormat()


def square_image(
    sizes: dict[str, Any] | None,
    original: str | None = None,
    *,
    domain: str,
) -> MediaItemImage | None:
    """Return the largest square image the API offers, as a thumbnail."""
    url = _pick_size(sizes, SQUARE_SIZES) or original
    return _image(url, ImageType.THUMB, domain)


def wide_image(
    sizes: dict[str, Any] | None,
    original: str | None = None,
    *,
    domain: str,
) -> MediaItemImage | None:
    """Return the widest image the API offers, as a landscape image."""
    url = _pick_size(sizes, WIDE_SIZES) or original
    return _image(url, ImageType.LANDSCAPE, domain)


def parse_artist(
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
) -> Artist:
    """Return the artist of an API entry."""
    slug = own_slug(data)
    artist = Artist(
        item_id=slug,
        provider=instance_id,
        name=title_of(data),
        provider_mappings={
            ProviderMapping(
                item_id=slug,
                provider_domain=domain,
                provider_instance=instance_id,
            )
        },
    )
    for image in (
        square_image(
            data.get("irudi_karratua_tamainak"), data.get("irudi_karratua"), domain=domain
        ),
        wide_image(data.get("irudia_tamainak"), data.get("irudia"), domain=domain),
    ):
        if image is not None:
            artist.metadata.add_image(image)
    return artist


def artist_mapping(
    reference: dict[str, Any] | None,
    *,
    domain: str,
    instance_id: str,
) -> ItemMapping | None:
    """Return the artist an entry points at, as a minimal item."""
    if not reference or not reference.get("slug"):
        return None
    slug = str(reference["slug"])
    return ItemMapping(
        media_type=MediaType.ARTIST,
        item_id=slug,
        provider=instance_id,
        name=title_of(reference),
        image=square_image(
            reference.get("irudi_karratua_tamainak"),
            reference.get("irudi_karratua"),
            domain=domain,
        ),
    )


def parse_album(
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
) -> Album:
    """Return the album of an API entry."""
    slug = own_slug(data)
    album = Album(
        item_id=slug,
        provider=instance_id,
        name=title_of(data),
        provider_mappings={
            ProviderMapping(
                item_id=slug,
                provider_domain=domain,
                provider_instance=instance_id,
            )
        },
        album_type=_album_type(data.get("formatu_nagusia")),
    )
    year = data.get("urtea")
    if isinstance(year, int):
        album.year = year
    artists = UniqueList[Artist | ItemMapping]()
    for reference in [data.get("taldea"), *(data.get("lankidetzan") or [])]:
        if mapping := artist_mapping(reference, domain=domain, instance_id=instance_id):
            artists.append(mapping)
    album.artists = artists
    if image := square_image(data.get("irudia_tamainak"), data.get("irudia"), domain=domain):
        album.metadata.add_image(image)
    return album


def album_mapping(
    reference: dict[str, Any] | None,
    *,
    domain: str,
    instance_id: str,
) -> ItemMapping | None:
    """Return the album a song points at, as a minimal item."""
    if not reference or not reference.get("slug"):
        return None
    return ItemMapping(
        media_type=MediaType.ALBUM,
        item_id=str(reference["slug"]),
        provider=instance_id,
        name=title_of(reference),
        image=square_image(
            reference.get("irudia_tamainak"), reference.get("irudia"), domain=domain
        ),
    )


def parse_track(  # noqa: PLR0913  # a song carries the five things a caller may know of it
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
    album: Album | ItemMapping | None = None,
    track_number: int = 0,
    available: bool | None = None,
) -> Track:
    """
    Return a track of an API entry.

    :param data: The entry, as the API serves it.
    :param domain: Domain of this provider.
    :param instance_id: Instance of this provider.
    :param album: The album the track belongs to, when the caller knows it.
    :param track_number: Position inside the album, from the album's tracklist.
    :param available: Whether the track can be played here; computed from its source when omitted.
    """
    slug = own_slug(data)
    source = song_source(data)
    if available is None:
        available = is_playable_source(source)
    track = Track(
        item_id=slug,
        provider=instance_id,
        name=title_of(data),
        provider_mappings={
            ProviderMapping(
                item_id=slug,
                provider_domain=domain,
                provider_instance=instance_id,
                available=available,
                audio_format=audio_format_for(source),
            )
        },
        duration=float(data.get("iraupena_segundotan") or 0),
        track_number=track_number,
    )
    artists = UniqueList[Artist | ItemMapping]()
    if mapping := artist_mapping(
        data.get("artista_nagusia"), domain=domain, instance_id=instance_id
    ):
        artists.append(mapping)
    track.artists = artists
    track.album = album or album_mapping(data.get("diskoa"), domain=domain, instance_id=instance_id)
    return track


def parse_playlist(
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
) -> Playlist:
    """Return a playlist of an API entry."""
    slug = own_slug(data)
    playlist = Playlist(
        item_id=slug,
        provider=instance_id,
        name=title_of(data),
        provider_mappings={
            ProviderMapping(
                item_id=slug,
                provider_domain=domain,
                provider_instance=instance_id,
            )
        },
    )
    if image := square_image(data.get("irudia_tamainak"), data.get("irudia"), domain=domain):
        playlist.metadata.add_image(image)
    if description := data.get("deskribapena"):
        playlist.metadata.description = str(description)
    return playlist


def parse_user_playlist(
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
) -> Playlist:
    """
    Return a playlist of a signed-in account.

    A user playlist is a different shape from an editorial one: it is identified by a UUID and has
    no slug, no publication date and no title field.
    """
    playlist_id = data.get("id")
    if not isinstance(playlist_id, str) or not playlist_id:
        msg = "Musika Berria served a playlist without an id"
        raise ValueError(msg)
    playlist = Playlist(
        item_id=playlist_id,
        provider=instance_id,
        name=str(data.get("name") or "Playlist"),
        provider_mappings={
            ProviderMapping(
                item_id=playlist_id,
                provider_domain=domain,
                provider_instance=instance_id,
                is_unique=True,
            )
        },
        owner="Musika Berria",
    )
    if description := data.get("description"):
        playlist.metadata.description = str(description)
    if image := _image(data.get("image_url"), ImageType.THUMB, domain):
        playlist.metadata.add_image(image)
    return playlist


def parse_podcast(
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
) -> Podcast:
    """Return a podcast of an API entry."""
    slug = own_slug(data)
    podcast = Podcast(
        item_id=slug,
        provider=instance_id,
        name=title_of(data),
        provider_mappings={
            ProviderMapping(
                item_id=slug,
                provider_domain=domain,
                provider_instance=instance_id,
            )
        },
    )
    total = data.get("atal_kopurua")
    if isinstance(total, int):
        podcast.total_episodes = total
    if presenter := data.get("aurkezlea"):
        podcast.publisher = str(presenter)
    if image := square_image(data.get("irudia_tamainak"), data.get("irudia"), domain=domain):
        podcast.metadata.add_image(image)
    return podcast


def parse_episode(
    data: dict[str, Any],
    *,
    domain: str,
    instance_id: str,
    podcast: Podcast | None = None,
    position: int = 0,
) -> PodcastEpisode:
    """
    Return a podcast episode of an API entry.

    :param data: The episode, as the API serves it.
    :param domain: Domain of this provider.
    :param instance_id: Instance of this provider.
    :param podcast: The podcast the episode belongs to, when the caller knows it.
    :param position: Sort position, oldest first.
    """
    slug = own_slug(data)
    podcast_item = podcast or parse_podcast(
        data.get("podcasta") or {"slug": slug, "title": title_of(data)},
        domain=domain,
        instance_id=instance_id,
    )
    episode = PodcastEpisode(
        item_id=slug,
        provider=instance_id,
        name=title_of(data),
        provider_mappings={
            ProviderMapping(
                item_id=slug,
                provider_domain=domain,
                provider_instance=instance_id,
            )
        },
        podcast=podcast_item,
        position=position,
        duration=float(data.get("iraupena_segundotan") or 0),
    )
    number = data.get("atal_zenbakia")
    if isinstance(number, int):
        episode.episode_number = number
    return episode


def _album_type(formatu: Any) -> AlbumType:
    """Return the album type of the platform's main format."""
    if not isinstance(formatu, str):
        return AlbumType.UNKNOWN
    return {
        "Album": AlbumType.ALBUM,
        "EP": AlbumType.EP,
        "single": AlbumType.SINGLE,
    }.get(formatu, AlbumType.UNKNOWN)


def _pick_size(sizes: dict[str, Any] | None, order: tuple[str, ...]) -> str | None:
    """Return the first available size of an image, in the order the caller prefers."""
    for size in order:
        url = (sizes or {}).get(size)
        if isinstance(url, str) and url:
            return url
    return None


def _image(url: str | None, image_type: ImageType, domain: str) -> MediaItemImage | None:
    """Return an image model, or nothing when the entry has no image."""
    if not url:
        return None
    return MediaItemImage(
        path=url,
        provider=domain,
        type=image_type,
        remotely_accessible=True,
    )
