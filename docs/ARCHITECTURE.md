# Mini Cities — System & Hardware Architecture

## 1. Five-Layer Separation of Concerns
The platform separates data acquisition, spatial truth, 3D geometry, and visual styling into five independent layers so visual skins can be swapped or upgraded without touching the geographic foundation:

| Layer | Responsibility | Formats / Tools | Status |
| --- | --- | --- | --- |
| **Layer 1 — Geographic Source Data** | Immutable raw downloads from **Overture Maps** (GeoParquet bounding-box extracts), OpenStreetMap, Atlanta/Georgia GIS, and USGS 3DEP, paired with provenance and license records. | GeoPackage, GeoParquet, GeoJSON, GeoTIFF, JSON | Stage A (Now) |
| **Layer 2 — Geographic Processing** | Query, clean, validate, merge, and enrich geometry (without overwriting Layer 1 originals). | Python 3.13 (`overturemaps`, optional `duckdb`, `geopandas`, `shapely`, `pyogrio`, `rasterio`, `pyproj`, `requests`, `pandas`) | Stage A (Now) |
| **Layer 3 — Master Geographic Model** | Authoritative, style-independent city model containing buildings (including `building_part` tiers), movement networks, terrain, landmarks (`places`), and browser inspection previews. | Single GeoPackage (`atlanta.gpkg`) + GeoTIFF terrain + HTML inspector | Stage A (Now) |
| **Layer 4 — 3D Geometry** | Convert validated 2D/elevation features into reusable 3D building, street, walkway, and terrain scenes (headless Python-to-Blender script vs. Blosm/BlenderGIS). | Python geometry builders + Blender 4.x | Stage B (After GIS QA) |
| **Layer 5 — Rendering & Visual Skins** | Interchangeable visual style presets (`rendering/styles/<style_id>/`) rendered from an **identical locked 45° orthographic camera** (stylized NPR/toon + ink outlines + procedural roof/window detail) plus a shared **automatic depth-map pass**. | Blender Eevee initially (Cycles optional later) | Stage B+ |

### Reusable Multi-City Engine Pattern
Scripts are built as a city-agnostic engine (`engine/`) driven by per-city project configuration (`projects/downtown_atlanta/`, `projects/pensacola/`) rather than hardcoding Atlanta-specific logic.

---

## 2. Confirmed Hardware Profile & Resource Budgets
Hardware verified for workstation **`Ether`**:

| Component | Confirmed Spec | Role & Operating Budget |
| --- | --- | --- |
| **CPU** | 13th Gen Intel Core i7-13700H (2.40 GHz) | Geographic processing; cap parallel workers at **4–6** initially to keep laptop responsive. |
| **RAM** | 64.0 GB (63.7 GB usable) | Geographic workloads; budget **16–24 GB** per processing job, leaving headroom for Windows and Blender. |
| **Primary GPU** | NVIDIA GeForce RTX 4060 Laptop GPU (8 GB VRAM) | Reserved for Stage B 3D rendering in Blender; target **≤ 6 GB VRAM** per scene. |
| **Integrated GPU** | Intel Iris Xe Graphics (128 MB) | Keep as default Windows desktop display adapter to conserve power and VRAM. |
| **Storage** | 1.86 TB SSD (~950 GB used, ~910 GB free) | Initial project storage budget **100–150 GB**; always preserve **250–300 GB+ free** SSD reserve. |

---

## 3. Staged Software Stack

### Stage A — Geographic Foundation (Current Focus)
1. **Python 3.13** (Microsoft Store installation powering an isolated project virtual environment at `Tiny World\.venv`):
   - Direct dependencies are declared in `requirements.in` (`overturemaps`, `geopandas`, `shapely`, `pyogrio`, `rasterio`, `pyproj`, `requests`, `pandas`, `pillow`, `matplotlib`, `PyYAML`, plus `duckdb` later if direct Parquet querying is needed), and exact pinned `.venv` versions are locked in `requirements.txt`.
   - *Windows note*: Run `.venv\Scripts\python.exe` with `BypassSandbox: true`. No Node.js/npm/npx is installed or used.
2. **GeoPackage (`.gpkg` / SQLite)**:
   - Portable, single-file local spatial database. Start with a single GeoPackage for the small pilot/downtown boundary; introduce spatial tiling only when measurements prove it is needed.
3. **Browser HTML Map Inspector (Replaces Day-1 QGIS)**:
   - Our Python pipeline exports a self-contained interactive HTML map (`output/previews/pilot_inspector.html`) plus quick PNG previews so you can zoom, toggle buildings/roads/sidewalks/rail, and click any feature to inspect its height and source directly in your normal web browser.
   - **QGIS** remains **optional/later**—only install it if you eventually want to draw or edit missing geometry manually.

### Stage B — 3D & Isometric Rendering (After Stage A Validation)
4. **Blender 4.x (Eevee)**:
   - Configured to render on the RTX 4060 (≤ 6 GB VRAM) while Intel Iris Xe handles normal Windows display.
   - **Locked-Camera Style Presets (`rendering/styles/<style_id>/`)**: Every visual style (`normal`, `night`, `cyber` — specified in `docs/STYLE_GUIDE.md` and guided by `docs/import/style_refs/`) renders from the **exact same 45° orthographic camera rig** into its own tile folder (`output/tiles/<style_id>/{z}/{x}/{y}.png` or `.jpg`).
   - **Stylized NPR/Toon Pipeline**: Use toon/cel shaders, warm sunlit shadows, Freestyle / Grease Pencil ink outlines, and procedural roof/window detail so buildings read as warm architectural illustrations rather than flat gray blocks.
   - **Shared Depth-Map Export**: Export a matching depth pass per city from the Blender compositor alongside color renders at virtually zero extra render cost, enabling future Small SF–style vehicle/label occlusion behind tall buildings across all styles.
   - **Import Automation**: Prefer a repeatable headless Python-to-Blender script reading our GeoPackage directly (evaluating **Blosm** / **BlenderGIS** only as optional helpers, strictly avoiding Google 3D Tiles modes).

### Stage C — Public Web Viewer (Future Distribution)
- **Zero-Node.js Static Tiled Image Viewer + Style Switcher**: Plain HTML/CSS/JS using **Leaflet (`CRS.Simple`)** or **OpenSeadragon** via CDN to pan/zoom rendered isometric tile pyramids (`output/tiles/<style_id>/{z}/{x}/{y}`), paired with a lightweight clickable-buildings/places JSON overlay.
- **Live Style Switching (`styles.json`)**: The viewer reads a `styles.json` manifest listing available styles and swaps the active tile layer in place—preserving the user's exact zoom level, pan position, and clickable overlays seamlessly.
- Runs locally for private review and deploys for **\$0/month** on **Cloudflare Pages** (static app) + **Cloudflare R2** (10 GB free storage, \$0 egress for cached multi-style tiles).

---

## 4. Geographic Data Model & Provenance Rules

### Immutable Source vs. Enhanced Model
- **Source data (`data/original/`)** is never modified after download.
- All merges, derived building heights, and cleaned geometries live in **processed/master output (`data/processed/`)**.
- Every dataset entry records source URL, download date, coverage, format, and license in `data/metadata/sources.json` and `data/metadata/licenses.json`.
- Every spatial feature retains: permanent ID (preserving Overture GERS IDs / OSM IDs where present), original source, attribution, collection/update timestamp, and confidence level.

### Movement Networks (Explicit Capture First)
Preserve movement categories in clean separate layers rather than flattening everything into "roads":
1. **Motor vehicles**: Streets, roads, highways (directionality, classification)
2. **Pedestrian**: Explicitly mapped sidewalks, walkways, plazas
3. **Recreational**: Trails, greenways, multi-use paths (e.g., PATH trails)
4. **Access routes**: Alleys, service roads, driveways
5. **Vertical access**: Stairs, ramps, pedestrian bridges
6. **Underground**: Tunnels and underground passages
7. **Rail**: MARTA, freight, and transit rail

**Scope Rule on Sidewalks**: Capture all *explicitly mapped* sidewalks/walkways (`source_confirmed`) cleanly from Overture, OSM, and Atlanta GIS. Defer algorithmic sidewalk inference (`inferred`) and walkable-graph stitching unless later visual styling or future routing specifically requires it.

---

## 5. Target Project Directory Layout
Planned workspace layout (data, engine, rendering, and project directories will be created incrementally starting in Milestone 1):

```text
Tiny World/
├── AGENTS.md
├── docs/
│   ├── PROJECT_BRIEF.md
│   ├── ARCHITECTURE.md
│   ├── DATA_SOURCES.md
│   ├── DECISIONS.md
│   ├── ROADMAP.md
│   ├── STYLE_GUIDE.md
│   └── import/
│       ├── prevChat.txt
│       ├── chatgpt_full_transcript.md
│       └── style_refs/           # Optional visual style inspiration images
├── data/
│   ├── original/
│   │   ├── overture/
│   │   ├── buildings/
│   │   ├── roads/
│   │   ├── pedestrian/
│   │   └── elevation/
│   ├── processed/
│   │   └── atlanta.gpkg
│   └── metadata/
│       ├── sources.json
│       └── licenses.json
├── engine/
│   ├── acquisition/
│   ├── processing/
│   ├── validation/
│   └── export/
├── rendering/
│   ├── blender/
│   ├── geometry/
│   └── styles/
│       └── <style_id>/           # normal/, night/, cyber/ (per docs/STYLE_GUIDE.md)
├── output/
│   ├── previews/                 # pilot_inspector.html & PNG previews
│   └── tiles/
│       ├── styles.json           # Style Switcher manifest for web viewer
│       ├── _depth/               # Shared per-city depth tiles
│       └── <style_id>/           # Per-style {z}/{x}/{y} image tiles
└── projects/
    ├── downtown_atlanta/
    └── pensacola/
```
