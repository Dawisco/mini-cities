# Mini Cities — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-20
- **Active Priority:** Priority 3 (Milestone 7 — Atlanta ITP Master Grid & Expansion)
- **Active Item:** Milestone `7C`: `?v=4.5` sector-aware tile fallback live (zero border `404`s); Option B railways (`72` rail cells in `s_3_4+s_4_4`) + Ring 1 **`s_2_4` West Midtown** (`64` cells) + Ring 1 **`s_3_3` NE Intown** (`64` cells) + Ring 2 **`s_4_3` Decatur + Emory** (`64` cells) queued in `MiniCities_NightBatch` (`11:00 PM – 10:00 AM`).
- **Last Clean Commit:** `c03e1c8` (`?v=4.5` sector-aware tile fallback; `s_4_3` prep & queue next)

---

## 1. Current State
- **Pre-`7A` Hardening Complete (`3004d64` → `5907183`, `?v=3.6`):**
  - **Web & API (`W1–W5`, `W7–W10`):** Zero-alloc `traffic.js` loop, no canvas layout thrash/pan double-draws/idle rAF, shared `traffic.json`/depth/sprite loader, dynamic `city_meta`/`cities.json` bounds & zooms, unified `?v=3.6`, sanitized `/api/*` errors, and per-key single-flight cache.
  - **Engine & GIS (`E1–E9`):** Atomic JSON writes & streaming downloads, retrying HTTP session, cache collision fixes + metric `buffer_m` + pinned Overture `2026-11-18.0` + `.cache.json` manifests, metric square-pixel DEM/NAIP + EPT cache + chunked LAZ + sampled DSM checks.
  - **Rendering & Traffic (`R1–R2`, `R5–R8`, `R10`):** Per-cell ortho camera standoff + `cell_local` depth math, Blender timeout orphan cleanup, windowed raster + bbox GPKG reads + lock-free parallel exports, and 2D spatial grid + `deque` road-merge/lane-graph optimization (`119×` faster lane graph, exact match).
- **Milestone 6 Complete (`2A` + `2B`, `?v=3.0`):**
  - **`[2B.4]` (MARTA Live Rail & GTFS Enhancements, `?v=3.0`):** Added `engine/acquisition/sync_marta_gtfs.py` (`86` routes, `7,033` stops, `86` route shapes + ~4.5 m precision rail polylines, full-metro `RED`/`GOLD`/`BLUE`/`GREEN` corridors), GTFS-RT `tripupdates.pb` next-stop ETAs, live MARTA Rail track-circuit GPS + `DELAY` (`On time`/`+X min late`) with non-realtime ghost-row filtering and monotonic forward arc-length animation (zero rewind), gitignored `.env` `MARTA_API_KEY` loader, and map-clipped route highlighting.
  - **`[2B.3]` (`af764f4`, `5b7407b`):** Live Aircraft (`adsb.lol`, altitude projection + ground shadows, user-verified live flyover) & NWS Weather/Daylight (`web/weather.js`, `Live` first in Atmosphere tabs, bottom-left `#weather-pill`, `Traffic Sim (not live)` label).
  - **`[2B.2]` (`5ec39c2`, `4ed17aa`):** Live MARTA buses/streetcar/rail (`web/transit.js`, Route Number pills, line badges, `Underground` tag).
  - **`[2B.1]` (`474219b`):** Unified `/api/*` proxy (`web/live_feeds.py`, `serve_local.py`) & `web/geo.js` (`0.0067 px` error).
  - **`[2A]` (`01f2eba`, `9317c46`, `0087a73`, `ca7a54f`):** 16-angle vehicle sprites, calibrated RG16 depth, `331`-lane road graph, `web/traffic.js`.
- **Milestone 7 Decisions Locked:**
  - `ligne_claire` ("Illustrated") only — `Basic` (`normal`) & `chunky` presets retired & deleted (`7A.1`, `64d0e30`).
  - **`2048 px/cell` (`0.25 m/px`) + progressive JPEG (`q=88`) tiles + `maxZoom = maxZ`** (no digital over-zoom): `4×` sharper close-ups, `~15 KB/tile` avg (`19.94 MB` for `8192×8192` Downtown; `~2.0–2.7 GB` estimated for full ITP on R2).
  - Immutable `64×64` (`32.77 km`, `z0–z9` at `2048 px/cell`, `origin_utm: [745300, 3740800]`, `z_min: 220 m`, `z_mean_rel: 80 m`) master grid (`projects/atlanta_itp/`) clipped to I-285 (+500 m buffer: `2,022 / 4,096` active cells across `46` sectors; Sector 1 `s_3_4` aligns Downtown + Midtown + Georgia Tech + Piedmont Park) + per-sector (`8×8`) GIS/DEM/LiDAR/NAIP cache (`7A.3`).
  - Full USGS 3DEP LiDAR + USDA NAIP on every `8×8` sector; render locally on `Ether` in `4×4` sub-blocks (`--workers 3` default); original `4×4` `1024 px` Downtown backup saved at `output/tiles/atlanta_4x4_backup/`.
  - Streaming bottom-up 2×2 progressive JPEG tile pyramid (`<20 MB` RAM, skips unrendered/background tiles) + Windows-safe atomic directory swap (`R3 + R4`), tile-based previews/minimap, `1024px` streaming depth buffer, and cell-owned building anchor filter (`7A.4` — `7A` complete).
  - Zoom-adaptive **Neighborhood Labels** (`9` Downtown + `15` ITP anchors ready) + Layers toggle complete (`7A.2`, `9abd203`).

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `data/sectors/atlanta_itp/s_4_3/` | `sector.gpkg` (`82.49 MB`, `42,227` bldgs, `70.1%` h, `167` rail), `sector_dem.tif` (`2874²`, `100%`), `sector_naip.tif` (`3832×3833` 4-band, `100%`), `sector_dsm.tif` (`5457×5749` `p95`, `99.87%` raw / `100%` fill, `231.5M` pts from `B2+B3`) | `7C` prep | `2026-12-20 6:44 PM` (`8` Decatur/Emory landmarks verified in `s_4_3`, `64/64` active cells) |
| `data/sectors/atlanta_itp/s_3_3/` | `sector.gpkg` (`103.51 MB`, `33,460` bldgs, `79.8%` h, `105` rail), `sector_dem.tif` (`2873²`, `100%`), `sector_naip.tif` (`3830²` 4-band, `100%`), `sector_dsm.tif` (`5457×5746` `p95`, `99.06%` raw / `100%` fill, `231.2M` pts from `B2+B3`) | `7C` prep | `2026-12-20 5:45 PM` (`8` NE Intown landmarks verified in `s_3_3`, `64/64` active cells) |
| `data/sectors/atlanta_itp/s_2_4/` | `sector.gpkg` (`90.47 MB`, `27,465` bldgs, `80.1%` h, `406` rail), `sector_dem.tif` (`2869²`, `100%`), `sector_naip.tif` (`3825²` 4-band, `100%`), `sector_dsm.tif` (`5458×5738` `p95`, `99.39%` raw / `100%` fill, `233.8M` pts from `B2+B3`) | `7C` prep | `2026-12-20 4:47 PM` (`8` West Midtown landmarks verified in `s_2_4`, `64/64` active cells) |
| `data/sectors/atlanta_itp/s_4_4/` | `sector.gpkg` (`116.38 MB`, `44,029` bldgs, `79.7%` h), `sector_dem.tif` (`2872²`, `100%`), `sector_naip.tif` (`3829²` 4-band, `100%`), `sector_dsm.tif` (`5457×5744` `p95`, `99.88%` raw / `100%` fill, `216.3M` pts from `B2+B3`) | `7C` prep | `2026-12-20 8:22 AM` (`8` East Intown landmarks verified in `s_4_4`) |
| `data/sectors/atlanta_itp/s_3_4/` | `sector.gpkg` (`140.69 MB`, `39,969` bldgs), `sector_dem.tif` (`2870²`), `sector_naip.tif` (`3827²` 4-band), `sector_dsm.tif` (`5458×5741` `p95`, `100%` cov, `176.6M` pts) | `7B` prep (`?v=4.0`) | `2026-12-19 10:53 PM` (all 7 Midtown landmarks verified in `s_3_4`) |
| `output/tiles/atlanta/_cells/ligne_claire/` | Re-rendered `128/128` cells (`s_3_4+s_4_4`, `384` PNGs + `128` `ok` logs, `0` leftover temps, `2048²` color + preview depth + `I;16` `_depth_cal.png`) | `0b850d7` / `3f7fd1e` | `2026-12-20` (`8078.5s` / `2h 14m 58s`, `render` min `16.04s` / med `96.81s` / mean `133.61s` / max `589.56s`) |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`131072×131072` `64×64` master, `128/4096` cells `s_3_4+s_4_4`, `10,927` JPGs, `z=0..9`, `188.94 MB`) | `3f7fd1e` (`?v=4.1`) | `2026-12-20 3:29 PM` (`224.9s` stitch, `tiles_version: 4.0.1797798572`, browser QA passed) |
| `output/tiles/atlanta/_depth/sectors/` & `traffic/` | Calibrated RG16 depth (`1024²` ×2) + `s_3_4` (`1,063` lanes, `11.2s`) & `s_4_4` (`974` lanes, `9.3s`), `0` dead-ends/orphans, `128/128` single-pass depth reused (`64/64` each) + `traffic_manifest.json` | `3f7fd1e` (`?v=4.1`) | `2026-12-20 3:30 PM` (`2,037` live lanes, `2,800` vehicles in UI) |
| `output/tiles/atlanta/places/` | Sharded overlays: `s_3_4.json` (`1,082` bldgs, `62` roads) + `s_4_4.json` (`443` bldgs, `26` roads) + `places.json` index (`36` landmarks, `17` nbhds) | `3f7fd1e` (`?v=4.1`) | `2026-12-20 3:29 PM` (`max_err=0.0049 px`, `1,525` sharded bldgs) |
| `output/tiles/atlanta_4x4_backup/` | Safety backup of original `4096×4096` PNG tiles (`ligne_claire` + `normal`) | `7A.1` (`64d0e30`) | `2026-12-19 8:31 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |
| `data/original/marta_gtfs/google_transit.zip` & `.env` | Static GTFS cache + active `MARTA_API_KEY` (gitignored) | `ec4f378` | `2026-12-14` (`rail_status: active`, `~28` live trains) |

---

## 3. Next Concrete Steps
1. **Overnight Queue (`MiniCities_NightBatch`, daily `23:00`, cutoff `10:00`, `12h` task limit):** Runs `rendering/run_night_batch.py` (`--workers 3 --batch-size 6`, AC-only + keep-awake lock, state in `.gemini/night_batch_state.json`, log in `.gemini/night_batch.log`).
   - Job #1 `option_b_rail_s34_s44`: **`72` visible above-ground rail cells** (`42` `s_3_4` + `30` `s_4_4`, `auto_stitch: true`, `rebuild_traffic: false`).
   - Job #2 `ring1_s24_west_midtown`: **`64/64` active `s_2_4` cells** (`mode: "resume"`, `auto_stitch: true`, `rebuild_traffic: true`, `traffic_sectors: ["s_2_4"]`).
   - Job #3 `ring1_s33_ne_intown`: **`64/64` active `s_3_3` cells** (`mode: "resume"`, `auto_stitch: true`, `rebuild_traffic: true`, `traffic_sectors: ["s_3_3"]`).
   - Job #4 `ring2_s43_decatur_emory`: **`64/64` active `s_4_3` cells** (`mode: "resume"`, `auto_stitch: true`, `rebuild_traffic: true`, `traffic_sectors: ["s_4_3"]`).
   - Inspect morning results in browser QA (Option B rail bridges/MARTA/Streetcar + `s_2_4`/`s_3_3`/`s_4_3` seams, landmarks & traffic).
2. **`[7C]` Continue Ring 1 / Ring 2 Rollout:** Next sectors after overnight batch QA (`s_4_3` / `s_2_3` border `404` fallback already fixed in `?v=4.5`).
3. **Hardening Backlog:** Pre-`8A` web polling/security items tracked in `docs/HARDENING_BACKLOG.md`; **Protomaps (`PMTiles`)** bookmarked for `8A` R2 deploy in `docs/ROADMAP.md`.

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
| *(this)* | 2026-12-20 | `7C` `s_4_3` Prep & Queued | Prepped Ring 2 **`s_4_3` Decatur + Emory** (`42,227` bldgs, `70.1%` h, `167` rail, `2874²` DEM, `3832×3833` NAIP, `5457×5749` `p95` DSM `99.87%` raw / `100%` fill, `231.5M` pts from `B2+B3`), added `8` verified landmarks (`60` total), appended `ring2_s43_decatur_emory` (`64/64` cells + stitch + traffic) as Job #4 in `night_queue.json` (`--dry-run` PASS) |
| `c03e1c8` | 2026-12-20 | Sector Tile Fallback (`?v=4.5`) | Added `getRenderedTileBoxes()` + custom `SectorAwareTileLayer` guard and transparent `errorTileUrl` fallback in `web/app.js` (prevents `404` requests for unrendered border sectors like `s_4_3` and future L/T-shaped corners); bumped `?v=4.5` in `web/index.html`; browser QA around Pullman Yards & `s_4_3` (`z6–z9`) passed (`0` tile `404`/`>=400` in browser & server logs, `0` console/CSP errors) |
| `42f1c2e` | 2026-12-20 | `7C` `s_3_3` Prep & Queued | Prepped Ring 1 **`s_3_3` NE Intown** (`33,460` bldgs, `79.8%` h, `105` rail, `2873²` DEM, `3830²` NAIP, `5457×5746` `p95` DSM `99.06%` raw / `100%` fill, `231.2M` pts from `B2+B3`), added `8` verified landmarks (`52` total), appended `ring1_s33_ne_intown` (`64/64` cells + stitch + traffic) as Job #3 in `night_queue.json` (`--dry-run` PASS) |
| `090c0e6` | 2026-12-20 | Tier 3 UX Hardening (`?v=4.4`) | All Medium hardening items complete: debounced `history.replaceState` (`300 ms`, `try/catch`) & search input (`120 ms`), delegated search clicks, name-priority ranking (`"Zoo Atlanta"` #1), safe `localStorage`, malformed `#hash` & empty-config guards, `?at=` clamped to `[0, canvas_px]` (`web/app.js`, `?v=4.4` in `web/index.html`); browser QA passed (`0` console/CSP/SRI errors, `"Zoo Atlanta"` #1 ahead of `"Grant Park"`, delegated click + `z7→z8` URL sync verified) |
| `fe2756f` | 2026-12-20 | Tier 2 Security Hardening (`?v=4.3`) | Disabled dir listing (`403`) + mirrored CSP/security/explicit CORS headers in `web/serve_local.py`; added `web/_headers` for Cloudflare Pages; whitelisted transit `scope=bbox` & bounded LRU `_CACHE` (`64`) / `_KEY_LOCKS` (`128`) in `web/live_feeds.py` + `projectedShapesCache` (`64`) / `railTrackCache` (`16`) in `web/transit.js`; added verified Leaflet `1.9.4` SHA-256 SRI & bumped `?v=4.3` in `web/index.html`; security assertions + browser QA passed (`0` console/CSP/SRI/HTTP `>=400` errors) |
| `1ea7c23` | 2026-12-20 | Tier 1 Web Hardening (`?v=4.2`) | Replaced per-building `L.circleMarker`s with viewport-culled `.tw-buildings-canvas` + diffed landmark/neighborhood markers via `Map` in `web/app.js`; added `8s` timeout, `inFlight` guard, exponential backoff, hidden-tab timer pause & `"stale · Xs ago"` UI in `web/transit.js` + `web/aircraft.js`; bumped `?v=4.2` in `web/index.html`; browser QA passed (`0` console/HTTP `>=400` errors, `0` `path.leaflet-interactive`, click hit verified on `Camden Vantage Apartments`, live transit/aircraft polls `200`) |
| `be52a90` | 2026-12-20 | `7C` `s_2_4` Prep & Queued | Prepped Ring 1 **`s_2_4` West Midtown** (`27,465` bldgs, `80.1%` h, `406` rail, `2869²` DEM, `3825²` NAIP, `5458×5738` `p95` DSM `99.39%` raw / `100%` fill, `233.8M` pts from `B2+B3`), added `8` verified landmarks (`44` total), appended `ring1_s24_west_midtown` (`64/64` cells + stitch + traffic) as Job #2 in `night_queue.json` (`--dry-run` PASS) |
| `59601ca` | 2026-12-20 | `7C` Option B Rail & Night Batch | Added Option B gravel ballast/timber ties/twin steel rails (`preset.py`, `export_scene.py`, `render_city.py`), fixed `L2/L3→L0` bridge cliffs + `14 m` embankment aprons (`25/26` junctions `0.000 m`, `(32,38)` verified), built `rendering/run_night_batch.py` + `register_night_task.ps1` (`MiniCities_NightBatch`, `23:00–06:30`), queued `72` visible-rail cells (`42` `s_3_4` + `30` `s_4_4`, `auto_stitch: true`) |
| `730f3b1` | 2026-12-20 | `7C` Re-render Live | Re-rendered `128/128` `s_3_4+s_4_4` cells (`8078.5s`, `0b850d7` grass/road-cut-parks/`12m`-snapped seams + green-only trees), stitched `10,927` JPGs (`188.94 MB`, `224.9s`, `max_err=0.0049 px`), rebuilt traffic (`s_3_4`: `1,063` lanes, `s_4_4`: `974` lanes, `2,037` total, `128/128` single-pass depth reused, `0` dead-ends/orphans), live browser QA passed (`Mini Cities: Atlanta`, `0` console/HTTP errors, Ansley Park + Downtown + Capitol seam verified) |
| `3f7fd1e` | 2026-12-20 | GitHub Connected | Connected `origin` (`Dawisco/mini-cities`), kept remote `README.md`, pushed `main` (`ce11239` `Mini Cities` rebrand, `?v=4.1`) |
| `0b850d7` | 2026-12-20 | `7C` Ground & Park Fix | Reversed default terrain to grass green with NAIP smoothed-NDVI concrete layering (`TerrainCover` vertex attr), subtracted `roads`+`sidewalks` from `parks_land` with symmetric terrain refinement (`12 m` / `0.25 m` tol), snapped terrain grid to global `12 m` lattice (verified on Ansley Park `25,33`/`26,33` seam) |
| `f439ffd` | 2026-12-20 | `7C` `s_4_4` Complete | Rendered `64/64` `s_4_4` cells (`--workers 3`, `6.40 GB` peak VRAM, `0` samples `>6.5 GB`), stitched `128/4096` (`10,927` JPGs, `190.75 MB`), built `s_4_4` traffic shard (`1,045` lanes, `0` dead-ends/orphans, `64/64` cal depth reused in `11s`), fixed multi-sector DEM sampling (`pullman-yards` `7.2m` & `zoo-atlanta` `1.2m`) & sharded `buildings_total`, browser QA passed (`36` landmarks, `17` nbhds, Capitol seam + `2,006` live lanes) |
| `6f0b2bc` | 2026-12-20 | `7C` `s_4_4` Prep | Added multi-EPT LiDAR mosaicking (`GA_Statewide_B2/B3 + GA_Central_5 2018` = `100%` I-285), prepped `s_4_4` (`44,029` bldgs, `2872²` DEM, `3829²` NAIP, `5457×5744` `p95` DSM `99.88%` raw / `100%` fill, `216.3M` pts), added `8` verified East Intown landmarks (`36` total) |
| `90d2796` | 2026-12-20 | Pre-`7C` Speedup | Locked Variant A GPU rim/AO trees (`ink_trees_and_props: False`), replaced pink `lc_tree_5` with `#356B45`, single-pass `uint16` cal depth (`0.25s`, reused by `build_traffic_layer.py`), per-cell dynamic halo (`min 90m`, `--workers 1–6`), `100.0%` world-coord deterministic tree seeding (`_sample_dem_bilinear` CHM), minimap `alt` fix, `PMTiles` bookmarked for `8A` (`(24,32)`: `298.8s → 84.3s`, `3.54×` faster; audit JSON gitignored in `c499dc6`) |
| `6140df3` | 2026-12-20 | `7B` Sector 1 Complete | Prep (`39,969` bldgs, `2870²` DEM, `3827²` NAIP, `5458×5741` `p95` LiDAR DSM), tiled ArcGIS fetches, `R11+W6` chunked depth/traffic (`0.5s` `layers=` fast path) + sharded `places/s_3_4.json`, `7` Midtown landmarks, rendered `64/64` cells (`71m 4s`), stitched `5,464` JPGs (`z0–z9`, `94.83 MB`), built `961`-lane shard (`0` dead-ends/orphans), browser QA passed (`?v=4.0`) |
| `c7fba43` | 2026-12-19 | Pre-`7B` Hardening | LiDAR DSM `p95` streaming accumulator, withheld/overlap filter, DEM void-fill, configurable coverage & single vertical-unit detection (+ fixed stray manifest call in `fetch_usgs_naip`); one-time DEM warp + vectorized heights in `build_gpkg.py`; removed all `iterrows` in `export_scene.py` & added dynamic cell halo/z-range |
| `575a397` | 2026-12-19 | `7A.4` Streaming Pyramid | Upgraded `build_city_tiles.py` & `build_city_chunks.py` to streaming bottom-up 2×2 progressive JPEG pyramid (`<20 MB` RAM, skips empty tiles), atomic dir swap (`R3+R4`), tile-based previews/minimap, `1024px` streaming depth & building-anchor ownership filter (verified on `4×4` `8192px` Downtown, `1,365` JPGs, `19.91 MB`) |
| `51c9cab` | 2026-12-19 | `7A.3` ITP Master Grid | Added `projects/atlanta_itp/` (`64×64`, `2048px`, `z0–z9`), `engine/sectors.py`, I-285 sparse mask + zero-feature skip (`R9`, `2,022/4,096` active cells, Sector 1 `s_3_4`), per-sector cache routing, atomic GPKG/DEM writes, absolute park cap & stricter `--resume` |
| `ddc0c0f` | 2026-12-19 | Render Workers | Increased default chunk render workers to `--workers 3` (clamped `1–4`) |
| `51d5fa2` | 2026-12-19 | `2048px` Sharp Tiles | Rebuilt `16/16` Downtown cells at `2048px` (`8192×8192`, `1,365` JPGs `q=88`, `19.94 MB`), capped `maxZoom=maxZ`, dynamic center/zoom (`?v=3.9`) |
| `9abd203` | 2026-12-19 | `7A.2` Neighborhoods | Added `24` curated Atlanta neighborhood anchors (`9` in Downtown), projection in `update_city_overlays.py`, zoom-adaptive labels & Layers toggle (`?v=3.8`) |
| `64d0e30` | 2026-12-19 | `7A.1` Style Cleanup | Backed up `4×4` Downtown tiles, retired `Basic` (`normal`) style, deleted `normal`/`chunky` presets (`-800` lines, `?v=3.7`) |
| `95b6216` | 2026-12-19 | Docs | Added `docs/HARDENING_BACKLOG.md` & linked from `STATUS.md` |
| `5907183` | 2026-12-19 | Pre-`7A` `R10` | Spatial grid + `deque` for road merging (`9–38×` faster) and lane-graph build/prune (`119×` faster, bit-for-bit exact match) |
| `c2ecdb8` | 2026-12-15 | Pre-`7A` `E5–E7` | Metric square-pixel DEM/NAIP requests, EPT cache, chunked LAZ & sampled DSM checks |
| `ed8552f` | 2026-12-15 | Pre-`7A` `R6–R8` | Windowed raster reads, spatial-index GPKG reads & lock-free parallel cell exports |
| `7932405` | 2026-12-15 | Pre-`7A` `E1–E4`, `E9` | Cache collision fixes, metric `buffer_m`, pinned Overture `2026-11-18.0`, `.cache.json` manifests & retrying HTTP session (`47382a1`) |
| `cf00532` | 2026-12-15 | Pre-`7A` `R1–R2` | Per-cell ortho camera standoff/clipping & synced `cell_local` depth math (`?v=3.6`) |
| `b54644a` | 2026-12-15 | Pre-`7A` `W1–W10`, `E8`, `R5` | Dynamic `city_meta`/`cities.json` sizing (`?v=3.5`), shared traffic/depth/sprite loader (`?v=3.4`), zero-alloc traffic loop (`?v=3.3`), canvas/rAF fixes (`?v=3.2`), single-flight cache & quick hardening (`3004d64`, `?v=3.1`) |
| `ec4f378` | 2026-12-14 | `2B.4` MARTA Live Rail | Live MARTA rail track-circuit GPS, ghost-row filter, monotonic arc-length glide, `tripupdates.pb` ETAs, full-ITP GTFS shapes/corridors & `.env` key (`?v=3.0`) |
| `5b7407b` | 2026-12-13 | `2B.3` Polish | Moved Atmosphere `Live` tab first, labeled `Traffic Sim (not live)` (`?v=2.7`) |
| `af764f4` | 2026-12-13 | `2B.3` | Live Aircraft (`adsb.lol` + ground shadows) & NWS Weather / Daylight overlays (`?v=2.6`) |
| `4ed17aa` | 2026-12-13 | `2B.2` Polish | Renamed `Live Traffic` → `Traffic Sim`, removed simulated/static road buses so only live MARTA buses show (`?v=2.5`) |
| `5ec39c2` | 2026-12-13 | `2B.2` | Live MARTA buses/streetcar/rail overlay with Route Number pills, line badges & `Underground` tag (`?v=2.4`) |
| `797e953` | 2026-12-13 | Road Geometry | Flat bridge caps, `-0.18 m` ramp touchdown sink, terrain triangle sync/refinement, flat tunnel portals (`16/16` `ligne_claire` re-bake, `?v=2.3`) |
| `474219b` | 2026-12-13 | `2B.1` | Unified `/api/*` live feeds proxy (`web/live_feeds.py`, `serve_local.py`) & `web/geo.js` (`0.0067 px` error) |
| `ca7a54f` | 2026-12-13 | `2A.3` | Uniform tier speeds (`24 / 16 / 11.5 m/s`) & same-lane headway spacing (`?v=2.1`) |
| `0087a73` | 2026-12-13 | `2A.3` | 3D road-graph transitions (`331` lanes, `367` edges) & hidden-only spawn/despawn (`?v=2.0`) |
| `b60e2a5` | 2026-12-13 | `2A.3` | Added local downtown streets (`local_roads`) & ~2.2× speed (`?v=1.9`) |
| `890bb43` | 2026-12-13 | `2A.3` | Boosted Living Motion traffic density (`950` vehicles) & sprite scale (`?v=1.8`) |
| `70998f7` | 2026-12-13 | `2A.3` | Depth-occluded Living Motion web traffic canvas + `Live Traffic` layer (`?v=1.7`) |
| `5600eaf` | 2026-12-13 | Docs | Renumbered roadmap priorities sequentially (`1A–1C`, `2A–2D`, `3A`, `4A–4D`, `5A`) |
| `9317c46` | 2026-12-13 | `2A.2` | Calibrated linear depth pass (`cam_depth_rg.png`) and vector `traffic.json` (`292` lanes) |
| `01f2eba` | 2026-12-13 | `2A.1` | 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/`) |
| `dc1c463` | 2026-12-13 | Post-P1 `v4` (`1B`) | Lighter cast shadows, 7 tower anchors, 6 occluded low-rises filtered, `places` audit (`?v=1.6`) |
