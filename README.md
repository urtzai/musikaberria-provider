# Musika Berria for Music Assistant

A community music provider for [Music Assistant](https://music-assistant.io): the catalogue of
[Musika Berria](https://musikaberria.eus), the Basque music platform of Berria, with its artists,
albums, songs, playlists and podcasts.

Musika Berria publishes a documented REST API whose catalogue, search, charts, streaming and play
tracking are open. The provider therefore works without an account, and adds the library of one
(favourites, playlists) when you sign in.

## What it offers

- Browsing: new releases, charts, editorial playlists and podcasts.
- Search across artists, albums, songs, playlists and podcasts.
- Playback of what the platform itself can play.
- A podcast and its episodes.
- With an account: your favourite artists, albums and songs, and your playlists, in the library.

## What it plays, and what it does not

The platform serves a song from one of three sources, and declares which in its API:

- **Its own audio**, as a signed HLS manifest with AAC renditions of 96, 192 and 320 kbps. The
  provider hands the manifest to Music Assistant with the expiry its token carries, so the server
  asks for a fresh URL before the old one lapses.
- **A Bandcamp track**, as a direct MP3.
- **A YouTube embed**, about a third of the catalogue. An embed is not an audio stream, so Music
  Assistant cannot play it as one. Such a song is listed and marked available only when your server
  has the **YouTube Music** provider set up, which is then the one that plays it; without that
  provider the song is marked unavailable, and asking for it stops with a clear message. You can
  turn the routing off in the settings of the provider, which marks every song of that kind
  unavailable.
- The rest of the catalogue declares **no source at all**: it is listed and marked unavailable.

Measured on a random sample of the catalogue: 15 % own audio, 27 % Bandcamp, 30 % YouTube and 27 %
with no source.

## Installation

The provider is a community provider: an administrator of a Music Assistant server enables the
community catalog in the Marketplace, installs *Musika Berria* from it and adds an instance. Adding
an instance needs no account at all.

## Settings

- **E-mail and password of your Musika Berria account** (optional): without them the catalogue is
  browsable and playable; with them, your favourites and your playlists are synced into the library.
- **Access token instead of an e-mail and a password** (optional, advanced): for storing a bearer
  token instead of the password.
- **Play the YouTube songs through YouTube Music** (default on): see above.

## Development

The repository follows the
[Music Assistant community provider template](https://github.com/music-assistant/community-provider-template);
the server is a development dependency, pinned in `pyproject.toml`.

```sh
uv sync
uv run pytest        # the server boots with this repository as its provider folder
scripts/run.sh       # a development server that loads the provider, on http://localhost:8095
```

The tests never reach the platform: `tests/fixtures/` holds recorded answers of its API.

The design, the mapping of the API onto the models and the decisions taken are in
[`docs/DESIGN.md`](docs/DESIGN.md) (in Basque, the language of the project) and
[`docs/api-notes.md`](docs/api-notes.md).

## Licence

Apache-2.0. The music belongs to the artists and to the rights holders: this provider plays what
the platform serves, it downloads nothing and stores no audio.
