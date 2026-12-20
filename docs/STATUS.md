# Tiny World — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-19
- **Active Priority:** Priority 3 (Milestone 7 — Atlanta ITP Master Grid & Expansion)
- **Active Item:** `7A` — ITP `64×64` Master Frame, Streaming Tile Pyramid, Retire `Basic` Style & Neighborhood Labels (Next)
- **Last Clean Commit:** `5907183` / Pre-`7A` Hardening Complete (`?v=3.6`)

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
  - `ligne_claire` ("Illustrated") only — retire `Basic` (`normal`) style.
  - Immutable `64×64` (`32.77 km`) master grid clipped to I-285 (+500 m buffer; outer cells fillable later without re-rendering).
  - Full USGS 3DEP LiDAR + USDA NAIP on every `8×8` sector; render locally on `Ether` in `4×4` (`~5 min`) sub-blocks; back up current `4×4` Downtown tiles first.
  - Add zoom-adaptive **Neighborhood Labels** (`Downtown`, `Midtown`, `Georgia Tech`, etc.) + Layers toggle.

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | Road Polish (`?v=2.3`) | `2026-12-13 7:31 PM` (`16/16` cells) |
| `output/tiles/atlanta/normal/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `e36d730` | `2026-12-13 12:24 PM` |
| `output/tiles/atlanta/_depth/depth_full.png` | Stitched base depth pass | Road Polish (`?v=2.3`) | `2026-12-13 7:31 PM` |
| `output/tiles/atlanta/_depth/cam_depth_rg.png` & `traffic.json` | Calibrated RG16 depth (`1024×1024`) + `331` graph lanes (`367` edges) | `2A.3` | `2026-12-13 6:24 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |
| `data/original/marta_gtfs/google_transit.zip` & `.env` | Static GTFS cache + active `MARTA_API_KEY` (gitignored) | `ec4f378` | `2026-12-14` (`rail_status: active`, `~28` live trains) |

---

## 3. Next Concrete Steps
1. **`[7A]`** Lock `64×64` Atlanta ITP master frame + I-285 mask (`R9`), upgrade `build_city_chunks.py` to streaming tile pyramid (`R3+R4`) + per-sector cache, retire `Basic` style, add Neighborhood Labels, back up `4×4` Downtown tiles.
2. **`[7B]`** Prep & render Sector 1 (`Downtown + Midtown`, `8×8` in four `4×4` sub-blocks locally on `Ether`) + chunked depth/traffic (`R11+W6`), expanded Midtown landmarks & browser QA.
3. **Hardening Backlog:** Remaining Medium/Low review items staged for pre-`7B` and pre-`8A` are tracked in `docs/HARDENING_BACKLOG.md`.

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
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
