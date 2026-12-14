# Tiny World — Project Roadmap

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

## Milestone 4 — Local `Tiny World: Atlanta` Base Interactive Web App *(Complete)*
**Goal**: Build and verify the local multi-city interactive web map (`web/`, zero Node.js) modeled after Small SF's clean HUD before adding extra styles or garnishes.

- [x] Built `web/cities.json`, `web/index.html`, `web/style.css`, `web/app.js`, and `web/serve_local.py` (zero Node.js, pure Leaflet `CRS.Simple` + Python stdlib server).
- [x] Wired full-bleed smooth pan & zoom (`z0–z5`, `4096×4096`), URL state sync (`?at=...`, `#landmark`), `Tiny World: Atlanta ▾` multi-city switcher (`Pensacola — Coming soon`), `Search`, `Places`, live `Style` switcher (`Illustrated` default + `Daylight` active; `Night` / `Cyber` slots), `Layers` (**Landmark Labels**, **Park Labels**, **Major Roads**, **All Named Buildings**), `Share`, `About`, Light/Dark HUD, `+`/`−`/Fullscreen/Compass, clickable `SELECTED` cards, and interactive bottom-right `minimap.png`.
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

## Milestone 6 *(Priority 2)* — Living Motion Layer & Atlanta Midtown Expansion *(Active)*
- [x] **2A — Living Motion Web Canvas *(Downtown First -> Scales Automatically)***: Overlay depth-occluded (`_depth/cam_depth_rg.png`) animated road traffic cars, buses, and streetcars on the Leaflet map using `traffic.json` and Blender-matched sprites (`?v=1.7`).
  - [x] **2A.1** — 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/vehicles_sheet.png` + `vehicles_meta.json`, commit `01f2eba`).
  - [x] **2A.2** — Calibrated linear depth map (`cam_depth_rg.png`) + vector `traffic.json` (`292` lanes, commit `9317c46`).
  - [x] **2A.3** — Wire depth-occluded animated traffic canvas into `web/` + browser QA (`web/traffic.js`, `Live Traffic` toggle, `240 vehicles · 292 lanes`, `0` console/HTTP errors).
- [x] **2B — Live Transit, Weather & Aircraft Overlays**:
  - Live **MARTA GTFS-RT buses / rail & Atlanta Streetcar** rendered with Blender-matched isometric vehicle sprites.
  - Optional live **NWS weather** (`api.weather.gov` precipitation/clouds + live daylight sync) and **live aircraft** (`adsb.lol`), served cleanly via a unified `/api/*` proxy (`web/serve_local.py` locally, Cloudflare Worker in production).
  - [x] **2B.1** — Unified `/api/*` live feed proxy (`web/live_feeds.py` + `web/serve_local.py`: MARTA GTFS-RT protobuf, `adsb.lol`, NWS weather) & shared WGS84→UTM→Isometric projector (`web/geo.js`, `?v=2.2`).
  - [x] **2B.2** — Live MARTA Transit overlay (depth-occluded buses, streetcar & full rail interpolation with Route Number callouts, `RED`/`GOLD`/`BLUE`/`GREEN` line badges, `Underground` tag, and HUD cards, `?v=2.4`).
  - [x] **2B.3** — Live Aircraft (`adsb.lol` altitude projection & ground shadows) & NWS Weather / Daylight overlays (`web/aircraft.js`, `web/weather.js`, `?v=2.6`).
- [ ] **2C — Expand `Tiny World: Atlanta` to Midtown (`8×8` Cells, ~4 km × 4 km)**: Expand north from Downtown (`8192×8192` px, `z0–z5`) covering Georgia Tech, Fox Theatre, Colony Square, Piedmont Park, and Old Fourth Ward / BeltLine, with expanded `landmarks.json` and `heroes.json`.
- [ ] **2D — Drop-In Custom Hero Landmark Models**: Sculpt/import signature buildings (e.g. Fox Theatre, Bank of America spire, High Museum) from photo references via `heroes.json` / `.glb` assets and re-render only the 1–2 touched cells (`--cells` + `--stitch-only`).

---

## Milestone 7 *(Priority 3)* — Public Cloudflare Launch
- [ ] **3A — Production Deployment**: Push repo to GitHub, deploy static `web/` to **Cloudflare Pages**, upload baked tile pyramids to **Cloudflare R2** (\$0/month free tier), connect custom domain, and deploy a lightweight Cloudflare Pages Function / Worker proxy for live `/api/*` feeds.

---

## Milestone 8 *(Priority 4 — Secondary)* — Extra Styles & Second City
- [ ] **4A — Pre-Rendered Dusk/Night Tile Twin *(Future Add #3)***: Render a twilight/night `ligne_claire` tile twin on the locked camera (deep indigo shadows, glowing streetlamps, warm lit windows, illuminated SkyView & stadium) for the Day / Night switcher.
- [ ] **4B — Additional Style Presets (`cyber` / `chunky`)**: Build and bake **`cyber`** and any extra style options in the Styles menu.
- [ ] **4C — Second City (`Tiny World: Pensacola` / `Chattanooga`)**: Set up `projects/pensacola/` (or Chattanooga) and activate it in `web/cities.json`.
- [ ] **4D — Live Feature Verification for Coastal/River/Non-GA Code *(already implemented, untested on a coastal/non-GA city)***:
  - **4D.1** — Elevated bridges over wide water crossings (`_elevate_water_crossings`, `clearance_m = 3.2`).
  - **4D.2** — `biome: "coastal"` palm prototype & sandy ground shader.
  - **4D.3** — `waterfront_pier` geometry.
  - **4D.4** — Non-Georgia USGS 3DEP EPT LiDAR configs.

---

## Far-Future Horizon *(Explicitly Deferred — Not a Current Focus)*
- **5A** — Geography-based game (explicitly shelved; not a current focus or design driver).
