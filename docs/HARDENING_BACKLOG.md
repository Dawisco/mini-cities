# Mini Cities — Hardening & Code-Review Backlog

Tracks all remaining items from the pre-7A codebase audit (all standalone High-severity fixes `E1–E9`, `R1–R2`, `R5–R8`, `R10`, `W1–W5`, `W7–W10` are complete through `5907183`). Check off `[x]` as each item is completed and committed.

---

## 1. Remaining High-Severity Items *(Built Into Milestone 7A / 7B)*

- [x] **R3 + R4 — Streaming tile pyramid & atomic tile swap** *(Completed in `7A.4` — `rendering/build_city_chunks.py`, `rendering/build_city_tiles.py`)*
  - Replaced full-canvas `Image.new` (~12.9 GB at `65,536²`) with bottom-up 2×2 streaming (`<20 MB` RAM).
  - Writes to a sibling temporary directory before Windows-safe atomic swap with rollback, and skips unrendered/empty background tiles.
- [x] **R9 — Sparse I-285 cell mask** *(Completed in `7A.3` — `engine/sectors.py`, `rendering/build_city_chunks.py`)*
  - Skip cells outside I-285 (+500 m buffer) or with zero vector features instead of queuing all `64×64 = 4,096` cells (`2,022` active).
- [x] **R11 + W6 — Chunked / viewport-tiled depth maps & traffic lanes** *(Completed in `7B` — `rendering/build_traffic_layer.py`, `rendering/geometry/export_scene.py`, `web/app.js`, `web/traffic.js`, `web/transit.js`)*
  - Per-sector calibrated RG16 depth (`_depth/sectors/<sid>_depth_rg.png`) and lane shards (`traffic/<sid>.json`) indexed by `traffic_manifest.json`, with viewport LRU load/unload (`max 6`).
  - Added `layers=` filter to `export_scene` (`traffic_only` skips buildings/trees/NAIP/DSM, `4.1s` for full `8×8` sector).

---

## 2. Medium-Severity Items *(Staged Before 7B Renders & Before 8A Launch)*

### Before Heavy Multi-Sector Renders (`7B–7C`)
- [x] **Render pipeline (`build_city_chunks.py`, `render_tiles.py`, `export_scene.py`, `update_city_overlays.py`):** *(All sub-items completed across `7A.3–7B`)*
  - ~~`--resume` checks `status == "ok"` in cell log and verifies `_depth.png`.~~ *(done in `7A.3`)*
  - ~~Compute cell halo & z-range dynamically from max building height / terrain relief;~~ *(done in pre-`7B`)* ~~assert `affine_basis` matches across cells~~ *(done in `7A.3`)*.
  - ~~Emit each building label only from the cell owning its anchor pixel; build previews/minimap from low-zoom tiles; shard `places.json` per sector at `64×64` scale *(done in `7B` with viewport LRU loaders)*.~~
  - ~~Speedups: replace `iterrows` with `itertuples`/vectorized ops, clip water/plaza polygons before `shapely.union_all`, drop `indent=2` on temp scene JSONs.~~ *(done in pre-`7B`)*
- [x] **Data engine (`fetch_detail_guides.py`, `build_gpkg.py`, `build_inspector.py`, `fetch_pilot.py`):** *(Completed in pre-`7B`)*
  - LiDAR DSM: drop withheld/overlap points + streaming `p95` instead of raw max (fewer spikes), fill remaining DSM voids from DEM, configurable coverage threshold (`min_dsm_coverage_pct`), determine vertical unit once per EPT dataset (+ removed stray duplicate `write_cache_manifest` bug in `fetch_usgs_naip`).
  - `build_gpkg.py`: absolute park cap + atomic GPKG write + per-sector provenance (`7A.3`); warp DEM to `crs_metric` once during processing & vectorized building height enrichment (pre-`7B`).

### Before Public Cloudflare Launch (`8A`)
- [x] **Web polling resilience (`web/transit.js`, `web/aircraft.js`):** *(Completed in `?v=4.2`)*
  - ~~Add `AbortSignal.timeout(8000)`, an `inFlight` guard against overlapping polls, exponential backoff on errors, and clear timer while the tab is hidden.~~ *(done in `?v=4.2`)*
  - ~~Display `"stale · Xs ago"` when `payload.stale` is true.~~ *(done in `?v=4.2`)*
- [x] **Browser stability & UI speed (`web/app.js`):** *(Completed in `?v=4.4`)*
  - ~~Debounce `history.replaceState` on `moveend` (~300 ms, avoids Safari throttling errors).~~ *(done in `?v=4.4`, with `try/catch`)*
  - ~~Debounce search input (~120 ms) + use event delegation.~~ *(done in `?v=4.4`, + name-priority ranking for `"Zoo Atlanta"`)*
  - ~~Diff landmark markers on `zoomend` instead of recreating DOM nodes.~~ *(done in `?v=4.2`, including neighborhood markers)*
  - ~~Guard `localStorage` in private mode, malformed `#hash`, and empty cities/styles.~~ *(done in `?v=4.4`)*
  - ~~Replace per-building `L.circleMarker`s with a culled canvas layer for `64×64` scale.~~ *(done in `?v=4.2`)*
- [x] **Security & proxy hygiene (`web/serve_local.py`, `web/live_feeds.py`, `web/index.html`, `web/_headers`):** *(Completed in `?v=4.3`)*
  - ~~Disable `/tiles/` directory listing (`list_directory` → `403`).~~ *(done in `?v=4.3`)*
  - ~~Whitelist scope (`bbox` only for public).~~ *(done in `?v=4.3`, opt-in env `MINICITIES_ALLOW_ALL_SCOPE=1`)*
  - ~~Bound `_CACHE`, `projectedShapesCache`, and `railTrackCache`.~~ *(done in `?v=4.3`, LRU `64` / `128` locks / `64` / `16`)*
  - ~~Add SRI integrity hash for Leaflet (or self-host) + Cloudflare Pages `_headers` CSP and explicit CORS origin.~~ *(done in `?v=4.3`)*

---

## 3. Low-Severity / Cleanup Items *(Whenever Convenient)*

- [x] Delete retired `rendering/styles/normal/` and `chunky/` presets *(done in `7A.1` when retiring `Basic`)*.
- [x] Deduplicate shared helpers (`_clean_str`, `_densify_line`, 3× DEM samplers, magic camera constants) and split monoliths (`render_city.py`, `export_scene.py`). *(Done: `rendering/common/geo_utils.py`, `rendering/common/dem.py`, `camera.py` constants; `export_scene.py` split into 5 modules — uncovered & fixed latent `gx0`/`gy0` closure bug shifting tree terrain Z by 5.81 m avg; `render_city.py` split into 4 modules.)*
- [x] ~~Clamp `?at=` URL coords to `[0, canvas_px]`;~~ *(done in `?v=4.4`)* hide debug globals (`window.__miniCities*`) behind a flag. *(Done in `?v=4.6`: `MiniCitiesGeo.isDebugEnabled()` checks `?debug=1`/`true` or `localStorage.minicities_debug=1`.)*
- [x] Add `immutable, max-age=31536000` tile cache headers once deployed; record `ETag`/`Last-Modified`/package version in provenance; declare `numpy`/`pyarrow` directly in `requirements.in`. *(Done: non-overlapping `web/_headers` + `web/serve_local.py` immutable headers for versioned tile assets, `get_provenance_versions()` + `stream_download`/`download_arcgis_image_tiled` `meta_out` in `engine/io_utils.py` & acquisition scripts, `numpy>=2.0` + `pyarrow>=18.0` in `requirements.in`.)*
