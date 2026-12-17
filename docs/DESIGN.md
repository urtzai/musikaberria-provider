# Musika Berria → Music Assistant: diseinu dokumentua

Egoera: zirriborroa (v0.1). Providerraren arkitektura eta hartutako erabakiak finkatzen ditu, kodea
idatzi aurretik.

## 1. Helburua

Music Assistant (aurrerantzean MA) zerbitzari batek **Musika Berria** (musikaberria.eus) plataformako
katalogoa arakatu, bilatu eta erreproduzitu ahal izatea, community provider baten bidez: erabiltzaileak
bere MAren Marketplace-tik instalatzen duen `musikaberria` providerra.

Arrakasta-irizpideak:

- Bilaketa eta arakatze osoa (artistak, diskoak, abestiak, zerrendak, podcastak) MAren UIan.
- Abestien erreprodukzioa MAren erreproduzigailu guztietan (Sonos, Chromecast, AirPlay, webgunea).
- Tokena konfiguratuta badago: erabiltzailearen gordeak eta playlistak MAren liburutegian sinkronizatuta.
- Kodeak MAren *community catalog*aren baldintzak betetzea (ikus §9).

Ez-helburuak (v1):

- Playlistak MAtik Musika Berrira idaztea (APIak badu `POST /user/playlists`, baina ez da v1eko lana).
- Dohaintzak, aldizkaria, kontzertu-agenda eta bideo bertikalak.
- Musika Berriaren konturik gabeko erabiltzaileentzako historia-sinkronizazioa (historia tokena behar du).

## 2. Iturria: APIaren egitateak

Datuak **egiaztatuak** dira (2026-12); xehetasun osoa `docs/api-notes.md` fitxategian.

- Base URL: `https://www.musikaberria.eus/api/v1`, OpenAPI 3.1 espezifikazioa
  `https://www.musikaberria.eus/api/docs/openapi.yaml`-en (76 endpoint).
- Autentikazioa: Laravel Sanctum Bearer, **aukerakoa**. Katalogoa, bilaketa, chartak, streaming eta
  tracking publikoak dira; `/auth/login` edo `/auth/magic-link` behar dira gordeak/playlistak/historia
  irakurtzeko.
- Streaming-a: `GET /streaming/{abestiak|bideoak|podcast_atalak}/{slug}`. Hiru hornitzaile daude:
  `wowza` (bere audioa, HLS AAC ABR 96/192/320 kbps, SecureToken sinatua), `bandcamp`
  (`stream_redirect`, mp3-128) eta `youtube` (`format: embed`).
- Katalogoa: ~45k abesti. Ausazko 40 abestiren lagina: **%15 wowza · %30 youtube · %27 bandcamp ·
  %27 `source_unavailable` (HTTP 422)**.
- Iragazki-tranpak: abestien artistaren iragazkia `artista_nagusia_slug` da, diskoena `taldea_slug`;
  `/abestiak`-ek **ez du** disko-iragazkirik (tracklist-a `/diskoak/{slug}`-tik dator); ezezagun den
  parametroa isilka ignoratzen da, baina `sort` balio okerrak 422 ematen du.

## 3. Identifikadoreak

MAk `item_id` (providerraren barnean bakarra) eta `ProviderMapping` behar ditu.

**Erabakia: `slug` da `item_id`.** Arrazoia: endpoint guztiek slug-a hartzen dute bidean
(`/abestiak/{slug}`, `/streaming/abestiak/{slug}`, `/diskoak/{slug}`…), baina APIak ez du UUIDz
bilatzeko iragazkirik, eta `q` soilik tituluan bilatzen du. UUIDa ez litzateke berreskuperagarria
izango item batetik abiatuta.

Ondorioak:

- `ProviderMapping.item_id` = slug; `provider_domain` = `musikaberria`.
- Artistaren eta diskoaren slug-ak mapping bereizietan gordetzen dira (`artista_nagusia.slug`,
  `diskoa.slug`), elkarrizketa leheneratzeko.
- Slug-a aldatzen bada, itema "desagertu" gisa ikusiko du MAk hurrengo sinkronizazioan. Onargarria da:
  ez dago UUIDz berreskuratzeko modurik eta APIak berak onartzen du slugs direla bideak.
- Katalogoan slug itsusiak daude (`".."` izenburua → slug `1`). Ez da inoiz slug-a bistaratze-izentzat
  erabiliko; `title` erabiliko da.

## 4. Erreprodukzioa: `get_stream_details()`

Metodo bakarra, hiru adar:

| `data.provider` | Emaitza |
|---|---|
| `wowza` | `StreamDetails(stream_type=StreamType.HTTP, path=stream_url, audio_format=AAC, expiration=<tokenaren iraungipena - 30 s>)` |
| `bandcamp` | `StreamDetails(stream_type=StreamType.HTTP, path=stream_url, audio_format=MP3)` — redirect-a ffmpeg-ek jarraitzen du |
| `youtube` | YouTube Music-era bideratu (§5); ezinezkoa bada `MediaNotFoundError` |
| 422 `source_unavailable` | `MediaNotFoundError` |

Wowza tokenaren iraungipena `stream_url`-eko `wowzatokenendtime` parametrotik ateratzen da (epoch
segundoak). MAri `expiration` emanez gero, hura gogoratuko du eta **berriz eskatuko du** erreprodukzioa
hasi aurretik iraungi bada; bestela 403 bat jasoko luke abesti erdian. `expires_at` eremua hutsa dator,
beraz URLtik atera behar da. Segurtasun-tarte gisa 30 s kenduko dira.

Audio-formatua: HLS manifestua denez, ffmpeg-ek negoziatzen du rendition-a; `AudioFormat`-en
`content_type=ContentType.AAC` eta `bit_rate` ezezaguna utziko dira.

> **Arau gogorra:** `StreamDetails.path` ez da inoiz serializatzen, ez da media item batean sartzen eta
> ez da inongo API-erantzunetan agertzen. MAren *usage policy*-ren baldintza da (§9).

## 5. Erabakia: YouTube itemak

Katalogoaren ~%30 YouTube bideoa da (`format: embed`, `embed_url`). MAk ezin du embed bat jo HTTP
stream gisa. Hartutako erabakia:

1. **Sinkronizazioan sartu** — itema liburutegian eta bilaketetan agertzen da, katalogoa osoa izan dadin.
2. **Garbi utzi ez dagoela erabilgarri** — `Track/Album` itemean `is_playable=False` eta
   `stream_details`-ek `MediaNotFoundError` argia ematen du (`"YouTube bideoa da; Music Assistant-ek
   ezin du embed bat jo. Konfiguratu YouTube Music providerra edo entzun plataforman."`).
3. **YouTube Music-era bideratu** — MAren `ytmusic` providerra instalatuta eta erabilgarri badago
   (`ytmusic` domaina), `get_stream_details`-ek bideoaren IDa erauzten du `stream_url`/`embed_url`
   tik eta hantxe bilatzen du abestia (lehenik ID hutsagatik, gero artista+titulua). Aurkitzen badu,
   hango `StreamDetails`-ak itzultzen ditu. Konfigurazio-aukerak: `youtube_via_ytmusic` (bool, lehenetsi
   `true`).

Itema **entzungarri gisa eskaintzeko baldintza biak** behar dira: `youtube_via_ytmusic` piztuta eta
serverrean `ytmusic` provider erabilgarri bat (`_ytmusic_provider()`). Bestela itema `available=False`
da — ez da bilaketan/ahots-Asistentean entzungarri gisa eskaintzen, eta `sync_library()`-k saltatzen
du. Bideratzea bera huts egiteak (providerrak abestia ez aurkitzea) `MediaNotFoundError` garbia ematen
du oraindik.

Bideratzea ez da isila: erregistratzen da (`logger.info`) eta ezarpenetan dokumentatuta dago.

Zergatik ez itema sinpetsi gabe uztea: katalogoa erdia soilik izango litzateke, eta erabiltzaileak ez
luke jakingo zergatik falta den artista baten diskorik berriena.

## 6. Ezaugarriak (`SUPPORTED_FEATURES`)

| Ezaugarria | `ProviderFeature` | Iturria |
|---|---|---|
| Bilaketa | `SEARCH` | `GET /search?content_types=…` |
| Arakatzea | `BROWSE` | `/hasiera` blokeak, `/charts`, generoak |
| Artistaren diskoak | `ARTIST_ALBUMS` | `GET /diskoak?taldea_slug=…&sort=-urtea` |
| Diskoaren pistak | `ALBUM_TRACKS` | `GET /diskoak/{slug}` (tracklist ordenatua) |
| Pista bakarra | `GET_TRACK`/`LIBRARY_TRACKS` | `GET /abestiak/{slug}` |
| Zerrendak | `PLAYLISTS` | `GET /zerrendak`, `GET /zerrendak/{slug}` |
| Podcastak | `PODCASTS` | `GET /podcastak`, `GET /podcast-atalak?podcasta_slug=…` |
| Liburutegia | `LIBRARY_TRACKS/ALBUMS/ARTISTS/PLAYLISTS` | `only_favorites=1` bilduma bakoitzean, `GET /user/playlists` |

`is_streaming_provider = True` (katalogoa erabiltzailearen liburutegia baino handiagoa da).

### Bilaketa → MAren metodoak

- `search()`: `/search` behin, `content_types=taldea,diskoa,abestia,zerrenda,podcast_atala` eta
  `per_page={limit}`. Emaitzak MAren `SearchResults`-era mapatu.
- `get_artist_albums()`: `/diskoak?taldea_slug={slug}&per_page=…` (orrialde osoa, ez walk).
- `get_album_tracks()`: `/diskoak/{slug}` → `relations.tracklist` (diskoaren ordenan).
- `get_playlist_tracks()`: `/zerrendak/{slug}` → `relations.abestiak` ordenan.
- `get_podcast_episodes()`: `/podcast-atalak?podcasta_slug={slug}&sort=date` eta `position` eremua
  argitaratze-dataren arabera ordenatu (`rank_episodes_by_date()`), ez APIaren ordenaren arabera.

## 7. Liburutegia eta konfigurazioa

Konfigurazio-sarrerak (`get_config_entries()`):

- `email` + `password` (aukerakoak): `/auth/login` → Sanctum tokena memorian. `handle_async_init()`-en
  saioa hasten da; kredentzial okerrek `LoginFailed` jaurtitzen dute (bestela MAk etengabe berriprobatuko
  luke). Tokena `mass.cache`-an gordetzen da, behin bakarrik saio hasi eta gero.
- `token` (aukerakoa, aurreratua): erabiltzaileak berak itsatsitako tokena; `email`/`password` ez
  daudenean erabilia.
- `youtube_via_ytmusic` (bool, lehenetsi `true`): §5.
- `log_level` — MAren ohiko ezarpena, ez da gehituko.

**Guest modua** lehenetsia da: kredentzialik gabe providerrak bilaketa, arakatzea eta erreprodukzioa
eskaintzen ditu. Kredentzialekin, gainera:

- `get_library_artists/albums/tracks/playlists()` → `?only_favorites=1` bilduma bakoitzean, eta
  `/user/playlists` (tokena).
- `sync_library()`: sortzaileek item bakoitza igortzen dute; `source_unavailable` edo YouTube direnak
  `report_skipped_sync_item()`-ekin markatzen dira, MAk "kenduta" gisa har ez ditzan.

## 8. Kredituak eta trakzioaren kudeaketa

MAren *rules for providers that stream*-ek eskatzen dutena:

- API-dei guztiak throttler baten bidez: `self.mass.connection.throttler` / `Throttler(limit=…)`.
  Musika Berriak per-user throttling egiten du; abesteko 10 eskaera/segundo inguruko muga jarriko dugu
  eta `429` bat jasoz gero `Retry-After` errespetatuko da.
- Errepikatzen dena cachean: `@use_cache(ttl)` (`self.mass.cache`) — bilaketak, artisten fitxak,
  diskoen tracklist-ak. Ez da audioa cacheatzen.
- **Ez katalogoa walk**: erabiltzailearen ekintza batek ez du eskaera bat artista bakoitzeko edo
  pista bakoitzeko egiten. Sinkronizazioa orrialdekako `per_page=50` erabiliz egiten da.
- `max_concurrent_streams`: Musika Berriak ez du muga argirik ematen → lehenetsia (`DEFAULT_MAX_CONCURRENT_STREAMS`).
- Erreprodukzioaren berri: `on_stream_started()`/`on_streamed()` → `POST /tracking/events` (plataformak
  30 s-ko erreprodukzio jarraitua soilik zenbatzen du, deduplikatua). Hau ez da v1erako derrigorrezkoa;
  `on_streamed` 30 s-ra deitzen denean bidaliko da.

## 9. MAren araudia: betetze-zerrenda

- [x] Iturri ofizialaren API publikoa (ez scraping, ez DRMik gainditzea).
- [x] Audioa ez da deskargatzen ez diskoan idazten; `StreamDetails.path` ez da kanpora ateratzen.
- [x] Zenbaki-kudeatzailea eta cachea (§8).
- [x] `requirements` hutsa edo wheel-ak soilik; gaur egun `httpx` soilik (MAren menpekotasuna da jada).
- [x] `support_url` eta `documentation` `https://` helbideak.
- [x] Lizentzia irekia (Apache-2.0), repo publikoa, GitHub releaseak.
- [x] Item ezezagunak `report_skipped_sync_item()`.

## 10. Probak

- `tests/test_manifest.py`: manifestuaren eremuak, `provides`, kodearen jabegoak, ikonoa.
- `tests/test_api.py`: API-bezeroko parsinga, erantzun faltsuekin (`aioresponses`/`pytest-aiohttp`
  monkeypatch); throttlinga eta cachea; 422 → `MediaNotFoundError`.
- `tests/test_provider.py`: MA server erreala test-fixturearekin (`music_assistant.testing`), providerra
  kargatzen dela, bilaketa batek emaitzak ematen dituela eta `get_stream_details()`-ek `StreamDetails`
  balioduna ematen duela (sarea mockeatuta, CIan determinista izateko).
- CI: lint (`ruff`), tipoak (`mypy`), ortografia (`codespell`), `pytest`, eta *catalog checks*
  (`check-provider.yml`).

## 11. Lanaren banaketa

Ikus GitHub-eko issueak. Mendekotasun-ordena:

1. `#1` Eskeletoa: repo, manifesta, `strings.json`, ikonoa, CI.
2. `#2` API-bezeroko oinarria: `MusicBerriaClient` (httpx async), throttler, cachea, errore-mapa.
3. `#3` Katalogoa: bilaketa, artistak, diskoak, pistak, zerrendak.
4. `#4` Streaminga: wowza/bandcamp, `expiration`, YouTube bideratzea.
5. `#5` Liburutegia: tokena, gordeak, erabiltzaile-playlistak, `sync_library`.
6. `#6` Podcastak: programak + atalak.
7. `#7` Dokumentazioa eta releases: README, `docs/api-notes.md`, argazkiak, release prozedura.

## 12. Erreferentzia

- MAren providerren dokumentazioa: <https://contributors.music-assistant.io/providers/music-provider/>
- Streaming-arauak: <https://contributors.music-assistant.io/providers/streaming-rules/>
- Usage policy: <https://github.com/music-assistant/.github/blob/main/USAGE_POLICY.md>
- Community catalog rules: <https://github.com/music-assistant/.github/blob/main/COMMUNITY_CATALOG_RULES.md>
- Musika Berriaren APIa: <https://www.musikaberria.eus/api/docs>
