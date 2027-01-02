# Mini Cities — Project Roadmap

## Milestone 0 — Ingestion & Planning Foundation *(Complete)*
- [x] Recover full 20-turn planning session (`docs/import/chatgpt_full_transcript.md`).
- [x] Confirm workstation specs (`Ether`: i7-13700H, 64 GB RAM, RTX 4060 8 GB, ~910 GB free SSD).
- [x] Incorporate second-opinion upgrades (Overture Maps, browser HTML inspector, map-only focus, stylized Blender NPR + depth maps, static Cloudflare Pages/R2 viewer).
- [x] Distill vision, architecture, data sources, decisions, and roadmap into `docs/` and `AGENTS.md`.

---

## Milestone 1 — Local Setup & 4–8 Block Pilot *(Complete)*
**Goal**: Produce a small, real, inspectable geographic database (`atlanta_pilot.gpkg`) and a browser-based interactive preview (`pilot_inspector.html`) for 4–8 blocks around Centennial Olympic Park—with zero paid services, zero QGIS required, zero Blender, and zero web servers.

1. [x] **Environment Check**:
   - Verified local Python 3.13.14 (64-bit), scaffolded Stage A folders (`data/`, `engine/`, `projects/`, `output/`), metadata templates (`sources.json`, `licenses.json`), `requirements.in`, full pinned `requirements.txt`, and `.gitignore`.
   - Built an isolated project virtual environment (`Tiny World\.venv`) and verified all 11 direct packages (32 pinned packages total, including `GPKG` driver support) inside `.venv` without touching global system packages.
2. [x] **Pilot Boundary Definition**:
   - Defined `projects/downtown_atlanta/pilot.yaml` centered on Centennial Olympic Park (`[-84.3975, 33.7565, -84.3875, 33.7635]`, plus `0.0012°` buffer).
3. [x] **Config-Driven Acquisition & Processing Engine**:
   - Built reusable `engine/` pipeline (`acquisition/fetch_pilot.py`, `processing/build_gpkg.py`, `export/build_inspector.py`, `run_pipeline.py`).
   - Pulled live **Overture Maps** (`2026-11-18.0`: 250 buildings, 197 `building_part`s, 1,427 segments, 122 `land_use`, 3 `land_cover`, 20 water, 3,052 places) + **USGS 3DEP** DEM (`374×357` px, `283.03–329.06 m`); logged provenance/licenses in `data/metadata/sources.json`.
   - Generated `data/processed/atlanta_pilot.gpkg` (`8.344 MB`) and `data/processed/atlanta_pilot_dem.tif` (`0.563 MB`).
4. [x] **Browser Visual Inspection & Benchmark**:
   - Generated self-contained `output/previews/pilot_inspector.html` (`1,793.3 KB`) and `output/previews/pilot_overview.png`, plus `output/previews/pilot_benchmark.json`.
   - Measured real pilot metrics: **3.643 MB** raw downloads, **8.344 MB** GeoPackage, **36.5s** cold-run / **3.7s** cached rebuild, **82.4%** building height coverage (`206/250`, max `265.0 m`), **474** road segments, **929** explicit walkway/stair segments, and **24** rail segments.

---

## Milestone 2 — Downtown Atlanta Data Audit & Study Area Expansion *(Complete)*
**Goal**: Expand from the 4–8 block pilot to the representative Downtown Atlanta study area (Centennial Olympic Park, Mercedes-Benz Stadium, State Farm Arena, Georgia State University, Peachtree Street corridor, Five Points, Atlanta City Hall).

- [x] Defined `projects/downtown_atlanta/downtown.yaml` (`[-84.4045, 33.7465, -84.3815, 33.7665]`, ~4.73 km² core + buffer) and ran the full pipeline to produce `data/processed/atlanta.gpkg` (**21.141 MB**) and `data/processed/atlanta_dem.tif` (**3.064 MB**, `781×871` px, `282.53–331.1 m`).
- [x] Added non-destructive `effective_height_m` + `height_source` enrichment: **1,357** buildings (**80.1%** raw `source_height`, **11.0%** `derived_from_floors`, **8.9%** `estimated_default`), **409** 3D `building_parts`, **2,355** road segments, **3,016** explicit walkways/stairs, **58** rail/MARTA segments, **314** parks/plazas, **42** water features, and **6,386** places.
- [x] Audited all 7 landmark zones, missing-height footprints, and municipal portal endpoints in `docs/ATLANTA_DATA_AUDIT.md` and `output/previews/atlanta_audit.json` (plus `output/previews/atlanta_inspector.html` and `atlanta_overview.png`).
- [x] **Scaling Verdict**: **21.141 MB** GeoPackage, **2.39 s** processing time, and **459.0 MB** peak RAM fit comfortably in a single `.gpkg` on `Ether`—no PostGIS or spatial chunking needed.

---

## Milestone 3A — Pilot `normal` Isometric Render, QA & Smooth Roads *(Complete)*
- [x] Verified Microsoft Store **Blender 5.3.1** (`BLENDER_EEVEE`) and RTX 4060 GPU (`7,405 MiB` free VRAM).
- [x] Built metric scene exporter (`rendering/geometry/export_scene.py`), modular `normal` style preset (`rendering/styles/normal/preset.py`), headless renderer (`rendering/blender/render_city.py`), and `rendering/run_render.py`.
- [x] Fixed `MODULO` negative-coordinate window bug (`FRACT`), expanded palette to 10 warm/blue/brown tones, doubled tree density (`1,324` trees), turned `SkyView Atlanta` into a 3D Ferris wheel, set rail to dark gray, eliminated road/sidewalk Z-clipping with bilinear terrain + disjoint union surfaces, and built automated Overture ↔ GPKG parity & anomaly validator (`engine/validation/validate_geometry.py`).

---

## Milestone 3B — Tier-1 Visual Upgrades & Full Downtown Atlanta Tile Pyramid *(Complete)*
**Goal**: Upgrade building/roof realism using open GIS attributes (`class`/`subtype`/`roof_shape`) and render full **Downtown Atlanta (`4.73 km²`)** into a seamless `4096×4096` multi-zoom tile pyramid with projected landmark coordinates.

- [x] Added glass curtain-wall skyscraper shaders (`height >= 55 m`), concrete parking deck shaders (`class == "parking"`), pitched/domed roofs, **Georgia State Capitol gold dome**, **Mercedes-Benz Stadium** petal roof ribs/oculus, and subtle grass/asphalt texture variation.
- [x] Built `rendering/blender/render_tiles.py`, `rendering/build_city_tiles.py`, and `projects/downtown_atlanta/landmarks.json`.
- [x] Rendered seamless `4×4` orthographic grid (`4096×4096` px, `370.1 s` Blender) + `1024×1024` depth pass (`0.4 s`), sliced **341 PNG tiles** (`z = 0..4`, `27.95 MB`) into `output/tiles/atlanta/normal/`, exported `minimap.png`, `styles.json`, `city_meta.json`, and projected **21 curated landmarks + 1,123 named buildings** into `places.json`.

---

## Milestone 4 — Local `Mini Cities: Atlanta` Base Interactive Web App *(Complete)*
**Goal**: Build and verify the local multi-city interactive web map (`web/`, zero Node.js) modeled after Small SF's clean HUD before adding extra styles or garnishes.

- [x] Built `web/cities.json`, `web/index.html`, `web/style.css`, `web/app.js`, and `web/serve_local.py` (zero Node.js, pure Leaflet `CRS.Simple` + Python stdlib server).
- [x] Wired full-bleed smooth pan & zoom (`z0–z5`, `4096×4096`), URL state sync (`?at=...`, `#landmark`), `Mini Cities: Atlanta ▾` multi-city switcher (`Pensacola — Coming soon`), `Search`, `Places`, live `Style` switcher (`Illustrated` default + `Daylight` active; `Night` / `Cyber` slots), `Layers` (**Landmark Labels**, **Park Labels**, **Major Roads**, **All Named Buildings**), `Share`, `About`, Light/Dark HUD, `+`/`−`/Fullscreen/Compass, clickable `SELECTED` cards, and interactive bottom-right `minimap.png`.
- [x] Sanitized `'nan'` building placeholders (`372` genuinely named buildings) and projected `39` named Major Roads (`max_err = 0.0176 px`) via `rendering/update_city_overlays.py`.
- [x] Acquired **USDA NAIP** (4-band RGB+NIR) + **USGS 3DEP 2018+ LiDAR** (`17.26M` points via AWS Open Data EPT -> `1.5 m` DSM), built the **Pictorial Ligne-Claire (`ligne_claire`)** Blender preset (`7,488` real trees, `357` LiDAR heights, `177` LiDAR penthouses, `1,321` NAIP-colored roofs), and rebuilt the full `4096×4096` Downtown Atlanta tile pyramid (`341` PNGs, `31.21 MB`) with verified live browser rendering (`0` console errors, `0` failed requests).

---

## Milestone 5 *(Priority 1)* — Core Pipeline Speed, Multi-Level Bridges & Matching Base Styles *(Complete)*
- [x] **Visual Polish & Architectural Richness**: Option A cooler street contrast, desaturated terracotta/copper & diversified `ligne_claire` rooftops, limestone facade/glass fix (no bright green buildings), bold `2.15 / 1.25 px` ink, contact AO, brick civic plazas, wall-aligned rotated rooftop kits + solar arrays, Downtown hero silhouettes, and 5-species spatially-hashed trees.
- [x] **City-Agnostic Engine & Staged Chunked Cell Runner**: Config-driven `engine/` + `rendering/` (`heroes.json`, `detail_guides`, `render_limits`, `chunking`), O(1) single-car prototype stamping (`max_total_cars <= 1000`), and `rendering/build_city_chunks.py` (`--cells`, `--resume`, `--no-stitch`, `--stitch-only`).
- [x] **Multi-Level Bridges, Ramps & Underground Tunnel Filtering**: Split `roads`, `rail`, and `pedestrian` via Overture `level_rules` + `road_flags`/`rail_flags`, removed underground tunnels (`113` spans in Downtown), lifted `L1–L4` overpass viaducts with smoothstep ramp transitions, solidified 3D decks, and added concrete `Bridge_Piers`.
- [x] **Local Git Checkpoints**: Saved `db7f8c8` and `9ff962f` on `main`.
- [x] **1A — Parallel Cell Workers (`--workers 2`)**: Added concurrent chunk execution (default `2` workers, clamped `1–3`, with thread-safe export lock and `minimap.png` safeguard) in `rendering/build_city_chunks.py` (`5m 14s` for 16-cell `ligne_claire` vs. `8m 51s` single-worker and `~27m` v1).
- [x] **1B — Full 16-Cell `ligne_claire` ("Illustrated") Re-Bake & Cache Bump**: Baked and stitched all 16 Downtown cells (`4096×4096`, `341` PNGs, `z=0..4`, `314.1s`) with multi-level ramps, tunnel cleanup, and non-green buildings + bumped web cache (`?v=1.5`); followed by post-P1 `v4` lighter cast shadows, 7 multi-part tower anchors, 6 occluded low-rises filtered, and Overture `places` audit (`dc1c463`, `?v=1.6`).
- [x] **1C — Full 16-Cell `normal` ("Basic") Refresh**: Baked and stitched all 16 `normal` cells (`4096×4096`, `341` PNGs, `z=0..4`, `290.6s`, `e36d730`) so both active styles match (`defaultStyle: "ligne_claire"` preserved).

---

## Milestone 6 *(Priority 2)* — Living Motion Layer & Live City Feeds *(Complete)*
- [x] **2A — Living Motion Web Canvas *(Downtown First -> Scales Automatically)***: Overlay depth-occluded (`_depth/cam_depth_rg.png`) animated road traffic cars and streetcars on the Leaflet map using `traffic.json` and Blender-matched sprites (`?v=1.7`–`?v=2.5`).
  - [x] **2A.1** — 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/vehicles_sheet.png` + `vehicles_meta.json`, commit `01f2eba`).
  - [x] **2A.2** — Calibrated linear depth map (`cam_depth_rg.png`) + vector `traffic.json` (`331` lanes, `367` edges, commit `9317c46` + `0087a73`).
  - [x] **2A.3** — Wire depth-occluded animated traffic canvas into `web/` + browser QA (`web/traffic.js`, `Traffic Sim (not live)` toggle, uniform speeds & headway spacing, `0` console/HTTP errors).
- [x] **2B — Live Transit, Weather & Aircraft Overlays**:
  - Live **MARTA GTFS-RT buses / rail & Atlanta Streetcar**, live **NWS weather** (`api.weather.gov` precipitation/clouds + live solar daylight), and **live aircraft** (`adsb.lol`), served cleanly via a unified `/api/*` proxy (`web/serve_local.py` locally, Cloudflare Worker in production).
  - [x] **2B.1** — Unified `/api/*` live feed proxy (`web/live_feeds.py` + `web/serve_local.py`: MARTA GTFS-RT protobuf, `adsb.lol`, NWS weather) & shared WGS84→UTM→Isometric projector (`web/geo.js`, `?v=2.2`, commit `474219b`).
  - [x] **2B.2** — Live MARTA Transit overlay (depth-occluded buses, streetcar & full rail interpolation with Route Number callouts, `RED`/`GOLD`/`BLUE`/`GREEN` line badges, `Underground` tag, and HUD cards, `?v=2.4`–`?v=2.5`, commits `5ec39c2` / `4ed17aa`).
  - [x] **2B.3** — Live Aircraft (`adsb.lol` altitude projection & ground shadows) & NWS Weather / Daylight overlays (`web/aircraft.js`, `web/weather.js`, `?v=2.6`–`?v=2.7`, commits `af764f4` / `5b7407b`).

---

## Milestone 7 *(Complete — 56 Sectors / 3,127-Cell Solid Rectangle Live)* — Atlanta Master Grid & Expansion
**Goal**: Upgrade the tiling and GIS architecture to an immutable `64×64` (`32.77 km × 32.77 km`, `z0–z9`, `ligne_claire` only) master grid of `8×8` sectors clipped to I-285 and expanded to a solid `59×53` zero-void rectangle (`3,127` cells / `56` sectors).

- [x] **7A — ITP Master-Grid Engine, Style Cleanup & Neighborhood Labels**:
  - Lock immutable Atlanta ITP global frame (`world_span_m: 32768`, `grid_n: 64`, fixed `origin_utm` & elevation baseline) + I-285 skip-list clip mask (`projects/atlanta_itp/`).
  - Upgrade `rendering/build_city_chunks.py` to **streaming bottom-up tile pyramid slicing** (`<20 MB` RAM, sparse-sector ready) and per-sector (`8×8`) GIS / DEM / LiDAR / NAIP caching (full USGS 3DEP LiDAR + USDA NAIP everywhere for Atlanta tree canopy, true heights, penthouses, and roof colors).
  - Retire `Basic` (`normal`) style from `web/` (Illustrated `ligne_claire` only) and add zoom-adaptive **Neighborhood Labels** (`Downtown`, `Midtown`, `Georgia Tech`, `Old Fourth Ward`, etc.) + Layers toggle.
  - Back up current `4×4` Downtown tiles safely before switching.
- [x] **7B — Sector 1: Downtown + Midtown Core (`8×8` = 64 Cells, ~4.1 km × 4.1 km)**:
  - Prep full Overture + DEM + LiDAR + NAIP for Sector 1 (Downtown, Midtown, Georgia Tech, O4W West) and render locally on `Ether` in four `4×4` (16-cell, ~5 min) sub-blocks with `--resume`.
  - Add viewport-tiled depth/traffic support + expanded Midtown `landmarks.json` (Fox Theatre, Georgia Tech, Piedmont Park, Ponce City Market, Colony Square, High Museum, Bank of America Plaza) and browser QA.
- [x] **7C — Ring-by-Ring ITP Rollout & Drop-In Hero Models**:
  - Completed **46 / 46** Atlanta ITP sectors (**2,022 / 2,022** active ITP cells = **100.0% ITP**, `172,617` JPGs, `2,573.71 MB` PMTiles v3, `1,184,839` mapped buildings, `354` live landmarks w/ `20` flagships, `4,893` named buildings, `333` major roads, `24` neighborhoods, `104` highway shields, `20,619` live traffic lanes) — live at **`https://minicities.net`**.
  - Optional drop-in custom `.glb` / `heroes.json` landmark models (Fox Theatre, Bank of America spire, High Museum) remain supported anytime by re-rendering only touched cells (`--cells` + `--stitch-only`).
- [x] **7D — Rectangular Fill (Solid `59×53` / `3,127` Cells / `56` Sectors)**:
  - Replaced the approximated I-285 mask with exact 196-vertex Overture I-285 (`i285_mask.geojson`, `647.63 km²`) and added `rect_bounds_mask.geojson` (`tx=0..58 × ty=10..62 = 3,127` cells, `mask_buffer_m: 0.0`), zero-void cover `minZoom` + tight `maxBounds` (`maxBoundsViscosity: 1.0`), and `rendered_bounds_px` traffic clipping (`?v=5.2`–`?v=5.3`).
  - Phase 1 rendered `666` zero-prep cells across `25` prepped sectors (sealing real I-285); Phase 2 added `GA_Central_6_2018` LiDAR for `s_0_7`, curated `+44` landmarks (Stone Mountain, Six Flags, Sweetwater Creek State Park), and rendered `439` cells across `10` new corner sectors (`46 → 56` traffic sectors).
  - Final live build: **`3,127 / 4,096` cells** (`266,892` JPGs, `z0–z9`, `~3.91 GB` PMTiles v3), **`1,612,950` mapped buildings** (`15,524` parts), **`403` live landmarks** (`23` flagships), **`5,773` named buildings**, **`343` major roads**, **`24` neighborhoods**, **`143` highway shields**, and **`23,324` live traffic lanes**.
- [x] **7E — Cross-City Graphic Standardization & Atlanta 31-Hero Refresh (`?v=5.8`)**:
  - Standardized offline Overpass OSM tag caching (`engine/acquisition/fetch_osm_tags.py` + `run_pipeline.py`), orderly East–West procedural cemeteries, and the 3-tier landmark realism engine across all cities.
  - Added 31 Atlanta hero archetypes (`heroes.json`), Six Flags `<= 9.5 m` theme-park height clamp + grounded drop towers & carousel, Spaghetti Junction (flagship) & Millennium Gate Museum landmarks, Little Five Points neighborhood, and cemetery pin normalization (`404` landmarks, `24` flagships, `25` neighborhoods, `6,007` named buildings).
  - Rerendered 448 core + outer hero/cemetery cells, repacked PMTiles v3 (`3,915.78 MB`), and published live to R2 (`atlanta/v/4.0.1798612988-74e5ed40aa/`).

---

## Milestone 8 *(Priority 4)* — Public Cloudflare Launch *(Can run anytime after 7B)*
- [x] **8A — Production Deployment**: Live at **`https://minicities.net`** (`www` 301 redirect) via All-in-One **Cloudflare Worker + Static Assets** (`wrangler.jsonc`, `worker/index.js`, `web/` with `.assetsignore`, `_headers`, `robots.txt`), **Cloudflare R2** (`minicities-tiles` at **`https://tiles.minicities.net`**) serving **PMTiles v3** (`rendering/pack_pmtiles.py` + `rendering/publish_r2.py`), and full-ITP live `/api/*` proxy (`MARTA_API_KEY` secret + `adsb.fi` primary / `adsb.lol` fallback + NWS weather, `?v=4.8`).

---

## Milestone 9 *(Next Up — Pre-City #2)* — Viewer UX Polish, Interactive Discovery & Multi-City Foundation
**Goal**: Polish the live viewer, add high-engagement interactive exploration tools, and harden the multi-city web/Worker architecture against Atlanta so Pensacola (and every city after) inherits every feature automatically on Day 1.

### 9A — Immediate UX & Cartographic Fixes *(Complete — live at `?v=6.3`)*
- [x] **9A.1 — City-Wide Global Search Index (`search_index.json`)**: Emit a compact per-city search index (`[name, kind, px, py, sector, id, cls, h, label]`) via `rendering/update_city_overlays.py` (`--search-index-only` supported) and publish via `rendering/publish_r2.py`; lazy-load on Search open (and `#hash` fallback) so Search covers 100% of named buildings and roads across the entire city rather than only loaded viewport shards.
- [x] **9A.2 — Graceful Production `Live Aircraft` Handling**: Default `Live Aircraft` OFF (clean subtitle, zero `/api/aircraft` requests until toggled on) and add optional `AIRCRAFT_RELAY_URL` / `ADSB_API_URL` provider hooks in `worker/index.js` ahead of `adsb.fi` / `adsb.lol` / `opensky` while keeping the `120s` negative cache and `200` `unavailable: true` fallback.
- [x] **9A.3 — Overview-Zoom Label & Pin Collision Avoidance**: Add pan-invariant zoom-space bounding-box collision checks (`updateMapLabelLayout()`) prioritizing selected items, neighborhoods, landmarks, rail stations, and highway shields so overview pins never overlap neighborhood titles (verified `0` pairwise overlaps across `37` visible elements at `z5`).
- [x] **9A.4 — HUD Panel Ergonomics & Mobile Polish**: Auto-collapse `Places` when selecting/opening on compact viewports (`< 1100px`), allow long place titles to wrap cleanly, fix single-line mobile `.nav-bar`, `#status-pill`, and `#weather-pill` alignment (`flex-wrap: nowrap`, `8px` gap from minimap), and respect bottom safe-area insets.
- [x] **9A.5 — Transit Rail Stations Layer (MARTA & Multi-City)**: Project rail stations directly in the browser from `marta_routes.json` / `transit_static.json` (`rail_corridors`, all 38 MARTA stations for Atlanta) as clickable transit pills with line-color dots, underground `U` badges, live arrival cards (`getStationArrivals()`), and `700 px` name-matched landmark deduplication (`12/12` duplicate MARTA pins suppressed while ON, curated descriptions merged).
- [x] **9A.6 — Zoom-Progressive Auto Building Labels**: Add default-ON **"Building Labels"** toggle (separate from default-OFF **"Named Buildings"** footprint dots) drawing non-overlapping typographic labels (`z7 >= 95 m`, `z8 >= 45 m` & important classes `>= 18 m`, `z9 >= 22 m` & important classes `>= 12 m`) with duplicate suppression near visible pins, theme-aware halos, and click-to-select opening `Selected`.

### 9B — Interactive Exploration & Shareable Features
- [x] **9B.1 — Click-Anywhere Building Inspector & Mini Field Guide (`?v=6.4`)**: At `z8–z9`, enabled hover tooltips (`name · ft · ~stories`) and click-to-inspect on any loaded named building even when `Named Buildings` dots are OFF; decluttered `Selected` cards to show height, story estimate, formatted type, city-wide `#N tallest` rank, real descriptions only (no pixel coords, guessed neighborhoods, or Overture boilerplate), and optional Wikipedia/Wikidata links (`#selected-links`, ready for cached OSM tags). *(Complete locally — awaiting commit/push.)*
- [x] **9B.2 — Postcard / Clean Snapshot Mode (`?v=6.4`)**: Added `Hide HUD` tool button (`H` shortcut, `Esc` restore, floating `#btn-show-hud` pill) and one-click **Save Postcard PNG** (`#btn-postcard`) compositing visible map tiles (with live Dusk/Night/Weather CSS filters), overlay canvases, mood tint, and an editorial caption strip with city title, selected place, and exact `canvasToLatLon` coordinates (`web/geo.js`). *(Complete locally — awaiting commit/push.)*
- [x] **9B.3 — Prominent Live Atmosphere & Weather Controls (`?v=6.4`)**: Made `#weather-pill` visible immediately (even before NWS resolves), added `setPreviewCategory()` to `web/weather.js`, and added instant `Rain / Storm / Fog / Snow` preview chips in `#panel-style` alongside `Live / Clear` and `Day / Dusk / Night`. *(Complete locally — awaiting commit/push.)*
- [x] **9B.6 — Ambient Map Easter Eggs & About Recent Updates (`?v=6.4`)**: Built city-agnostic `rendering/export_ambient.py` (`ambient.json`, `75.0 KB`: `120` cemeteries, `160` ponds, `140` parks, `10` civic fountains, `80` deduplicated trails; coastal/riverfront auto-activation + optional YAML `signatures`) wired into `update_city_overlays.py` & `publish_r2.py`, plus `web/ambient.js` with **14 approved Ligne Claire sprites** (locked `z7–z9 = 1.00×`, `z6 = 0.78×`, 3-tier zoom gating, viewport cap `16`, weather & `prefers-reduced-motion` awareness, click-to-poof ghosts / click-to-nudge ducks, `Ambient Life` Layers toggle) and **Recent Updates** inside the About modal (`projects/cities.yaml` → `web/cities.json`). *(Complete locally — awaiting commit/push & R2 publish.)*

### 9C — Multi-City System & Pipeline Foundation
- [x] **9C.1 — Decouple Static Transit Data onto R2 & Unify City Registry**: Move static GTFS routes/shapes (`marta_routes.json`, `marta_shapes.json`, and future city feeds) out of the `worker/index.js` bundle onto R2 (`tiles.minicities.net/<city>/transit_static.json`) with Edge Cache, and generate a shared manifest so `projects/<city>/*.yaml`, `web/cities.json`, and `worker/index.js` stay in sync.
- [x] **9C.2 — Hot-Swappable City Lifecycle (`web/app.js`)**: Implement clean `teardownCity()` → `loadCity(cityId)` teardown/init (aborting polls, clearing Leaflet layers/PMTiles sources, resetting live controllers) so switching cities from the City Selector modal is instant and leak-free.
- [x] **9C.3 — Clean City URLs & Dynamic Per-City SEO / OpenGraph Cards**: Support clean city routes (`/atlanta`, `/pensacola`, `/chattanooga`), inject per-city `<title>`, `og:description`, and `og:image` via Cloudflare Worker `HTMLRewriter`, and drive `About` modal live-feed credits & loading text dynamically from `cities.json`.
- [x] **9C.4 — Lightweight `--depth-only` Stitch Mode**: Add a fast depth-stitch option in `rendering/build_city_chunks.py` / `run_night_batch.py` so calibrated sector depth PNGs (`_depth/sectors/`) re-stitch automatically after targeted hero rerenders without rebuilding traffic road graphs.
- [x] **9C.5 — Remove Random Procedural `park_fountain` Scatter**: Removed the legacy `export_networks.py` loop that dropped up to 5 white stone `park_fountain` rings per cell onto green polygons `>= 1,600 m²`; replaced with offline-cached OSM `amenity=fountain` lookup (`fetch_osm_tags.py` + `export_networks.py`, alongside configured `ring_fountain` hero fountains), paired with the cemetery overlap guard, Blender `Cemeteries` Z-offset (`0.17`), and polygon-based cell scanner (`rendering/find_cemetery_cells.py`). *(Complete — live in `?v=5.9`.)*
- [x] **9C.6 — Procedural Sports Fields, Courts & Running Tracks (Overture `source_tags`)**: Split `class='pitch'` and `class='track'` out of generic `parks_land` using existing Overture `source_tags` (`soccer`, `baseball`, `softball`, `american_football`, `tennis`, `basketball`, `beachvolleyball`) to render oriented turf markings, clay baseball infields, court surfaces, and brick-red running tracks, while excluding trees from playing surfaces. *(Complete — live on R2 in `v/4.0.1798888496-4b7ab55af0`.)*

---

## Milestone 10 — City #2 (`Mini Cities: Pensacola`), Coastal Biomes & Multi-City Showcase
**Goal**: Validate coastal/non-GA pipeline features, launch Pensacola live, and unlock the multi-city switcher experience.

- [ ] **10A — Declarative Regional Biome Presets & Coastal Pipeline Verification**:
  - Formalize coastal (2-layer sandy shorelines, shallow turquoise bay rim, palms/pines, piers, long causeway bridges) and mountain/river-gorge (Chattanooga ridge/bluff shading) styling as reusable YAML presets rather than one-off Blender overrides.
  - Verify coastal/non-GA code live on Pensacola:
    - **10A.1** — Elevated bridges over wide water crossings (`_elevate_water_crossings`, `clearance_m = 3.2`).
    - **10A.2** — `biome: "coastal"` palm prototype & 2-layer sandy shorelines / shallow bay rim shader.
    - **10A.3** — `waterfront_pier` geometry.
    - **10A.4** — Non-Georgia USGS 3DEP EPT LiDAR configs (land-only coverage over open water).
- [ ] **10B — Build & Launch `Mini Cities: Pensacola` (`docs/PENSACOLA_PLAN.md`)**: Set up `projects/pensacola/` (`64×64` virtual container at `0.25 m/px`), render Phase 1 `8×8` Downtown & Bayfront, expand west to NAS Pensacola / Fort Pickens and SE to Gulf Breeze / Pensacola Beach (`transit: null` for v1), and publish to R2.
- [ ] **10C — `"Where do you want to go?"` City Selector Modal & Cross-City Scale Comparator**: Launch the static-Atlanta-backdrop City Selector modal (live cities + Chattanooga Coming Soon, `sq mi` / `buildings` / `labeled parks` / `landmarks` stats, no thumbnails) and equal-zoom cross-city scale comparison.
- [ ] **10D — Coastal Live Marine / AIS Vessels Layer**: Real-time AIS vessel overlay for coastal/port cities (e.g., Pensacola Bay ferries, barges, tugs, and Coast Guard cutters) with isometric wake/heading sprites alongside live traffic and aircraft.
- [ ] **10E — City #3 (`Mini Cities: Chattanooga`)**: Mountain-ridge & Tennessee River gorge biome preset, Lookout Mountain / Incline Railway / Walnut Street Bridge hero landmarks.

---

## Milestone 11 — Extra Visual Styles, Atmosphere Twins & Optional Data Layers
**Goal**: Expand visual moods and optional curiosity overlays across all live cities.

- [ ] **11A — Pre-Rendered Dusk/Night Tile Twin**: Render a twilight/night `ligne_claire` tile twin on the locked camera (deep indigo shadows, glowing streetlamps, warm lit windows, illuminated SkyView & stadium) for the Time of Day switcher.
- [ ] **11B — Optional Traffic & ALPR/Flock Cameras Layer (OSM)**: Single combined Layers toggle (default OFF) displaying distinct dot colors for traffic cameras vs. ALPR/Flock cameras, plus directional viewing cones where OSM maps `camera:direction`.
- [ ] **11C — Additional Style Presets (`cyber` / `chunky`)**: Build and bake **`cyber`** and any extra style options in the Styles menu.
- [ ] **11D — Curated Guided Tours / Story Trails *(moved from 9B.4)***: Add a `Tours` tab in `Places` driven by per-city `tours.json` (3–5 curated multi-stop routes with smooth camera flights, short narrative cards, and `Prev / Next` controls — e.g., *Atlanta Skyline & Peachtree*, *BeltLine & Historic Mills*, *Palafox to Fort Pickens*).
- [ ] **11E — Isometric Distance & Scale Ruler *(moved from 9B.5)***: Interactive two-point measure tool using the exact `projector` math to display real-world distance (`ft / mi`) and estimated walk/drive time.

---

## Far-Future Horizon *(Explicitly Deferred — Not a Current Focus)*
- **5A** — Geography-based game (explicitly shelved; not a current focus or design driver).
