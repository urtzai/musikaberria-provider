# Musika Berriaren APIa: egiaztatutako oharrak

Providerraren kodea idazteko APIaren portaera neurtu eta egiaztatu zen (2026-12). Hemen dauden datuak
ez dira dokumentaziotik soilik hartuak: deiez egiaztatuak daude.

## Sarbidea

- Base URL: `https://www.musikaberria.eus/api/v1` (`musikaberria.eus` → `www`-ra 301).
- Espezifikazioa: `https://www.musikaberria.eus/api/docs/openapi.yaml` (OpenAPI 3.1, ~370 KB, 76 endpoint). Swagger UI: `/api/docs`. Gunearen gida laburra: `/llms.txt`.
- Autentikazioa: Laravel Sanctum Bearer (`/auth/login`, `/auth/refresh`, `/auth/magic-link`). **Aukerakoa**:
  katalogoa, bilaketa, chartak, streaming eta tracking publikoak dira. Tokenak erabiltzailearen gordeak,
  playlistak eta historia irekitzen ditu. Token oker batek `401` ematen du (client-ak freskatu dezan);
  tokenik ez badago, guest gisa zerbitzatzen du.
- `/auth/login` eta `/auth/refresh` erantzunak `TokenPayload` bat dira (`data` pean):
  `access_token`, `token_type`, `expires_at`, `abilities`, `user`. Eremuaren izena **`access_token`**
  da (`token` ez). Kredentzial okerrek **`422`** ematen dute, ez `401`.
- `Access-Control-Allow-Origin: *`. Dokumentazioak per-user throttling aipatzen du (`/streaming/*`,
  `/tracking/events`, `/search`), baina ez da `429`-ik ikusi probeetan.

## Endpoint erabilgarriak

| Erabilera | Endpointa |
|---|---|
| Artistak | `GET /taldeak` (`q`, `generoak`, `herria`, `sort`) |
| Diskoak | `GET /diskoak` (`taldea_slug`, `urtea`, `formatu_nagusia`, `sort`) |
| Abestiak | `GET /abestiak` (`artista_nagusia_slug`, `generoak`, `nobedadea`, `date_from`, `sort`) |
| Bilaketa | `GET /search?q=&content_types=taldea,diskoa,abestia,zerrenda,podcasta&per_page=≤50` |
| Zerrendak | `GET /zerrendak` (`mota=editoriala`, `artista_slug`), `GET /zerrendak/{slug}` |
| Podcastak | `GET /podcastak`, `GET /podcast-atalak?podcasta_slug=…&sort=date` |
| Chartak | `GET /charts` |
| Streaming | `GET /streaming/{abestiak\|bideoak\|podcast_atalak}/{slug}?source=auto&format=hls` |
| Erreprodukzio-kontagailua | `POST /tracking/events` |
| Kontua | `GET /user/playlists`, `POST /auth/login`; gordeak bilduma bakoitzeko `?only_favorites=1` |

## Iragazki-tranpak (espezifikazioak berak azpimarratuta)

- Abestien artistaren iragazkia **`artista_nagusia_slug`** da; diskoena **`taldea_slug`**. Izen okerra
  duen parametroa isilka ignoratzen da (ez da `422`): emaitza osoa itzuliko luke.
- `/abestiak`-ek **ez du disko-iragazkirik**: disko baten pista-zerrenda `GET /diskoak/{slug}` →
  `relations.tracklist`-etik dator, albumaren ordenan.
- Artistaren diskografia `/diskoak?taldea_slug=…&sort=-urtea` bidez eskatzen da; `/taldeak/{slug}`-k
  ez du diskografiarik ematen.
- Gordeak ez du zerrenda-endpointik: bilduma bakoitzak berea du `only_favorites=1` eta
  `sort=-favorited_at` erabiliz (`POST /user/favorites` bat markatzeko da).
- `sort` balio ezezagunak `422` ematen du (ez da isilka ignoratzen).

## Erantzunaren forma

- Zerrendak: `{"data": [...], "links": ..., "meta": ...}`; fitxak: `{"data": {...}}`.
- Eremuen izenak **datu-hiztegiaren** araberakoak dira eta bildumaz aldatzen dira: abestian `artista_nagusia`
  eta `diskoa`; diskoan `taldea`, `urtea`, `formatu_nagusia` (`Album`/`single`/`EP`), `lankidetzan`.
- Abestia: `iraupena_segundotan`, `date`, `generoak`, `iturria`.
- **`iturria`** da gakoa: `audioa` (bere audioa) · `bandcamp` · `youtube` · `null` (iturri erabilgarririk ez).
  Plataformak berak dio `youtube` abestiak ez direla ilarara gehitzen, eta `null` direnak ilunduta
  erakusten direla.
- Artistaren irudiak: `irudia` (zabala, `1600x800`/`800x450`) eta `irudi_karratua` (karratua,
  `400x400`/`200x200`). Tamainak `irudia_tamainak` / `irudi_karratua_tamainak` mapetan.

## Streaming-a

`GET /streaming/abestiak/{slug}` erantzuna: `provider` ∈ `wowza | youtube | bandcamp | external`,
`stream_url`, `format`, `presentation`, `renditions_kbps`, `expires_at`.

- **`wowza`**: HLS AAC ABR **96/192/320 kbps**, Wowza SecureToken sinatua. `ffprobe`-rekin egiaztatua
  (`format_name=hls`, `codec_name=aac`, 44.1 kHz estereo, abesti osoaren iraupena). Tokena **~150 s**-koa
  da: `stream_url`-eko `wowzatokenendtime` parametroak ematen du iraungipena (`expires_at` eremua `null`
  dator). Serverrari `expiration` eman behar zaio, bestela 403 bat jasoko litzateke abesti erdian.
- **`bandcamp`**: `https://bandcamp.com/stream_redirect?enc=mp3-128…`, mp3 zuzena (redirect-a jarraitu
  behar da; ffmpeg-ek egiten du).
- **`youtube`**: `format: embed`, `stream_url` = `youtu.be/…`, `embed_url` = `/embed/{id}`. **Ez da
  erreproduzigarri** HTTP stream gisa.
- **`422 source_unavailable`**: `{"error_code": "source_unavailable"}`; abestiak ez du iturri erabilgarririk.

Ausazko 40 abestiren lagina (katalogoaren erditik): **%15 wowza · %30 youtube · %27 bandcamp ·
%27 `source_unavailable`**. Hau da providerraren diseinua baldintzatzen duen datua.

## Erabiltzailearen ekarpena

`POST /tracking/events` gorputza: `content_type` (`abestia`/`podcast_atala`), `content_id` (**UUIDa**, ez
slug-a), `event_type: "play"` eta `event_metadata` (`listening_id` UUIDa, `continuous_playback_ms`).
30 s-ko erreprodukzio jarraitua behar da kontatzeko; deduplikazioa `listening_id`-ren araberakoa da.

## Beste ohar batzuk

- Katalogoan slug eta izenburu itsusiak daude (`".."` izenburua → slug `1`, BADOK-etik migratutako
  sarrerak): ez da inoiz slug-a bistaratze-izen gisa erabili behar.
- Podcast atalak **beti** kanpoko iturritik jotzen dira (`/streaming/podcast_atalak/{slug}`), ez Wowza
  manifestutik.
- Audioaren eskubideak musikariena dira; BERRIAren eduki propioak CC BY-SA. Providerrak ez du ezer
  deskargatzen: plataformak ematen duena jotzen du.
