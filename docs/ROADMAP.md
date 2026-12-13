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

## Milestone 3 — Stylized Isometric Rendering Prototype & Style Presets (Stage B)
**Goal**: Verify that the validated GeoPackage renders cleanly as a warm, medium-detail 45-degree isometric illustration on the RTX 4060 at \$0 software cost (avoiding flat gray blocks), with a locked-camera preset structure ready for multiple visual styles.

- Reference visual targets in `docs/STYLE_GUIDE.md` and `docs/import/style_refs/` (`normal`, `night`, `cyber`).
- Install **Blender 4.x** and configure GPU rendering on the RTX 4060 (target ≤ 6 GB VRAM) while leaving Intel Iris Xe as the desktop display adapter.
- Build a repeatable Python-to-Blender pipeline (`rendering/`) with a **locked 45° orthographic camera rig**—evaluating a headless Python GeoPackage loader alongside Blosm/BlenderGIS helpers (strictly without Google 3D Tiles).
- Build **Style #1 (`normal`)** under `rendering/styles/normal/` per `docs/STYLE_GUIDE.md` using **stylized NPR/toon + ink-outline** shading (Eevee cel/toon shaders, warm shadows, Freestyle/Line Art outlines, procedural window/roof details, low-poly trees) and export **color + shared depth-map PNGs** to `output/previews/` and `output/tiles/normal/`.
- Structure presets modularly under `rendering/styles/<style_id>/` so rendering Styles #2–#3 (`night` and `cyber`) uses the exact same geometry and camera alignment.

---

## Milestone 4 — Pensacola, FL Configuration & Coastal Pipeline Test
**Goal**: Prove the engine is truly multi-city by adding Pensacola without rewriting core pipeline code.

- Create `projects/pensacola/` configuration (waterfront, downtown, historic neighborhoods, beaches, and flatter coastal terrain).
- Pull Overture Maps + Florida/Escambia/Pensacola GIS + USGS/FEMA coastal elevation/water sources and run the exact same acquisition, processing, and stylized rendering pipeline.

---

## Milestone 5 — Private Web Viewer, Style Switcher & Public Cloudflare Launch (Stage C)
**Goal**: Turn rendered isometric color + depth tiles into a fast, interactive Small SF–style pan/zoom browser map with a **user-facing Style Switcher**.

- Build a zero-Node.js static viewer (`Leaflet CRS.Simple` or `OpenSeadragon` via CDN) loading `output/tiles/<style_id>/{z}/{x}/{y}` image pyramids plus a lightweight clickable-buildings/places JSON overlay.
- Implement the **Style Switcher** UI backed by `output/tiles/styles.json` (per `docs/STYLE_GUIDE.md`) so visitors can switch seamlessly between `normal`, `night`, and `cyber` without losing zoom/pan position or clickable overlays.
- Test privately on your laptop first; add search, neighborhood jumps, layer toggles, and required ODbL/CDLA/GIS attribution.
- Deploy the static site to **Cloudflare Pages** and serve cached multi-style map tiles from **Cloudflare R2** (\$0/month free tier: 10 GB storage, \$0 egress).

---

## Far-Future Horizon *(Explicitly Deferred — Not a Current Focus)*
- Additional style presets (seasonal themes or optional AI-assisted paint-over pass).
- Live/simulated dynamic layers (MARTA/traffic overlays using the exported depth maps for building occlusion, real-time weather/lighting).
- Geography-based game (only if/when revisited after the map platform is shipped).
