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

## Milestone 5 — Additional Style Presets (`night`, `cyber`), Hero Landmarks, & City Expansion *(In Progress)*
- **Visual Polish & Architectural Richness (Pilot)**: Golden-afternoon `ligne_claire` contrast, brick civic plazas, filled parking lots (muted pastel vehicles), scaled rooftop mechanical/skylight/garden clusters, architectural step-back crowns, Downtown hero silhouettes (Westin cylinder, 191 Peachtree lanterns, Truist crown, Hyatt Polaris dome, Georgia Aquarium, World of Coca-Cola, The Tabernacle, State Farm Arena), and micro-district details (Fountain of Rings, Atlanta Streetcars, MARTA canopies, overhead highway gantries, park fountains).
- **City-Agnostic Pipeline, Speedups & Staged Chunked Cell Runner**:
  - Removed city-specific hardcoding from `engine/` and `rendering/` into per-city YAML configs + optional `heroes.json` overrides (`projects/downtown_atlanta/`).
  - Implemented O(1) single-car prototype stamping (`_build_car_proto`) with `max_total_cars <= 1000` (`max_parked_cars <= 850`) and excluded vehicles/plaza furniture from Freestyle contour tracing for faster renders.
  - Added staged cell exporter/renderer/stitcher (`rendering/build_city_chunks.py`) supporting `--cells`, `--resume`, `--no-stitch`, and `--stitch-only` with shared world camera/elevation framing.
- **Implemented — Needs Testing on Next Cities (Pensacola / Chattanooga)**:
  - Elevated bridge decks over water crossings (`_elevate_water_crossings`, `clearance_m = 3.2`).
  - Coastal palm tree prototype and sandy terrain shader (`biome: "coastal"`).
  - Waterfront pier geometry (`waterfront_pier`).
  - Non-Georgia USGS 3DEP EPT LiDAR configs (`detail_guides` in city YAML).
- **Future Add #3 — Pre-Rendered Dusk/Night Tile Pyramid**: Render a matching twilight/night `ligne_claire` tile twin on the exact same locked Downtown Atlanta camera for the **Day / Night / Live** switcher (deep indigo shadows, glowing streetlamps, warm lit windows, illuminated SkyView & stadium).
- Render **`cyber`** tile pyramid and expand coverage north toward Midtown/Atlanta proper using our cached NAIP + 3DEP LiDAR pipeline.

---

## Milestone 6 — Live Motion Layer, `Tiny World: Pensacola`, & Public Cloudflare Launch
- **Future Add #4 — Living Motion Web Canvas**: Overlay lightweight animated traffic dots and real-time **MARTA GTFS-RT buses / Atlanta Streetcar** (plus optional **NWS weather** via `api.weather.gov` and **live aircraft** via `adsb.lol`) in Leaflet using our existing `_depth/` pass for true building occlusion.
- Add **`Tiny World: Pensacola`** (`projects/pensacola/`) on the exact same engine and web viewer.
- Deploy static `web/` to **Cloudflare Pages** and cached multi-style tiles to **Cloudflare R2** (\$0/month free tier).

---

## Far-Future Horizon *(Explicitly Deferred — Not a Current Focus)*
- Geography-based game (explicitly shelved; not a current focus or design driver).
