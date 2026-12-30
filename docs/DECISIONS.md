# Mini Cities — Architectural & Scope Decisions

This file tracks all settled choices (incorporating the Antigravity second-opinion review), items explicitly deferred to keep cost and complexity at zero, and approaches explicitly rejected.

---

## 1. Settled Decisions

| Topic | Decision | Rationale |
| --- | --- | --- |
| **Core Architecture** | **Geography-first, interchangeable visual skins** | The geographic database is the long-term asset; visual styles (illustrated, realistic, watercolor) sit on top as replaceable layers. |
| **Current Scope Focus** | **100% Illustrated Interactive Maps (Atlanta → Pensacola)** | Future geography-based game is explicitly **shelved / not a current goal**, avoiding game-mesh streaming or walkable-graph complexity. |
| **Primary Open Backbone** | **Overture Maps (`overturemaps` Python CLI/GeoParquet)** + OSM + Atlanta GIS + USGS 3DEP | Provides cleaner heights, `building_part` tiers, and `places` POIs via tiny bounding-box downloads—avoiding gigabyte statewide dumps. |
| **Initial Geography** | **4–8 block pilot around Centennial Olympic Park** → **Downtown Atlanta** | Small enough to measure real file sizes, runtimes, and missing attributes before scaling. |
| **Second City** | **Pensacola, Florida** | Validates coastal geometry, beaches, waterfront, and flatter terrain using the same engine. |
| **Engine Design** | **City-agnostic engine (`engine/`) + per-city configs (`projects/`)** | Avoids Atlanta-only scripts so Pensacola and future areas plug in cleanly. |
| **Movement Networks** | **Capture all *explicitly mapped* layers cleanly (roads, sidewalks, trails, stairs, tunnels, rail)** | Keeps rich data without burning time on custom sidewalk-inference algorithms before visual rendering is proven. |
| **Visual QA (Stage A)** | **Auto-generated browser HTML map inspector (`pilot_inspector.html`)** | Replaces Day-1 QGIS so you can zoom, toggle layers, and click buildings in your normal browser with zero extra software setup. |
| **Storage Format** | **Single GeoPackage (`.gpkg`) + GeoTIFF** | Portable SQLite spatial database with zero server setup; preserves immutable originals separately from enhanced models. |
| **Processing Environment** | **100% local on Windows laptop (`Ether`)** | 64 GB RAM + i7-13700H + RTX 4060 (8 GB) + ~910 GB free SSD handles Stage A/B with \$0 cloud spend. |
| **Rendering Pipeline (Stage B)** | **Blender 4.x Eevee with stylized NPR/toon + ink outlines + locked-camera style presets + depth-map export** | Prevents flat "gray LEGO blocks" at \$0 cost; locked 45° camera + `rendering/styles/<style_id>/` presets (guided by `docs/import/style_refs/`) let multiple styles align 1:1 while sharing a free depth pass. |
| **User-Facing Style Switcher (Stage C)** | **Built-in viewer Style Switcher (`styles.json` + `output/tiles/<style_id>/`)** | Lets visitors pick from a list of drawn map styles without changing pan/zoom or breaking clickable overlays; build Style #1 first, then add Styles #2+ seamlessly. |
| **Web Viewer & Hosting (Stage C)** | **Zero-Node.js static tiled viewer (Leaflet `CRS.Simple` / OpenSeadragon) on Cloudflare Pages + R2** | Serves pre-rendered `z/x/y` tile pyramids + lightweight clickable JSON overlay with \$0/month hosting (10 GB R2 free tier, \$0 egress) and zero Node.js build step. |
| **Budget** | **\$0 initial target** | No hardware upgrades, paid GIS datasets, or cloud/AI subscriptions during foundation stages. |
| **Working Style** | **Guided, plain-English, one step at a time** | Antigravity writes/runs scripts and explains concepts in plain language; verify every milestone before advancing. |

---

## 2. Explicitly Deferred ("Do Not Build Yet")

| Deferred Item | Why Deferred | Revisit Trigger |
| --- | --- | --- |
| **Geography-based game engine & game features** | Explicitly far down the line; not a focus or goal right now. | Only after Atlanta and Pensacola maps are complete and if/when you decide to pursue a game. |
| **QGIS desktop installation** | Browser HTML map inspector covers Stage A QA without a 1.5 GB GUI install or learning curve. | Only if you later want to hand-draw or edit missing sidewalks/polygons visually. |
| **Algorithmic sidewalk inference & routing graphs** | Sidewalk gaps are a notorious GIS time sink; explicit capture is enough for map rendering. | Only if a future feature requires continuous pedestrian pathfinding. |
| **PostgreSQL / PostGIS & Docker** | Unnecessary server/ops overhead for bounded city datasets. | Only if GeoPackage performance or multi-user writes become a bottleneck. |
| **Complex GIS tile-processing pipeline** | Premature optimization for a 4–8 block pilot. | Only after Downtown Atlanta expansion shows single-file processing limits. |
| **High-resolution LiDAR (LAS/LAZ) & NAIP aerials** | Huge downloads not needed while Overture + USGS DEM cover geometry/terrain. | Milestone 2+ if critical skyscrapers or shorelines lack height/detail. |
| **AI image-generation stack (local or paid API)** | GPU/cost-heavy and wastes effort before stylized Blender geometry works. | After stylized Blender Eevee NPR rendering is tested (or as an optional paint-over pass). |
| **Blender Cycles / full-city 3D rendering** | Start fast with Eevee NPR on a small pilot area. | After pilot isometric style and RTX 4060 VRAM budgets (≤ 6 GB) are verified. |
| **FastAPI backend / WebSockets / live traffic & transit** | Live 511/ADS-B/AIS/traffic simulation adds major scope. | Only after the static illustrated map tiles and web viewer are shipped. |

---

## 3. Rejected Approaches

- **Using Google Photorealistic 3D Tiles as AI redraw input (or Blosm's Google 3D Tiles mode)**: Rejected due to Google Maps Platform terms prohibiting storing, prefetching, and machine interpretation/image analysis.
- **Letting AI invent missing geography**: Rejected because AI hallucination corrupts real-world streets, footprints, and coordinates.
- **Overwriting raw source datasets**: Rejected so upstream Overture, OSM, Atlanta GIS, or USGS updates can be re-ingested cleanly without erasing local enhancements.

---

## 4. Multi-City Landmark, Shield & HUD Standards

All future cities (Pensacola, Chattanooga, etc.) inherit these curation and UI rules automatically:

- **Religious buildings:** Include only if historically significant (NRHP-listed, 19th-century / landmark historic architecture, or official historical marker); skip ordinary modern neighborhood churches/temples. *(Adaptive-reuse event venues like The Tabernacle remain landmarks.)*
- **Major parks:** Include all major public parks (`>= 10 acres`) plus notable civic, waterfront, and historic parks.
- **Flagship overview pins:** Mark ~15–20 spatially balanced anchors with `"flagship": true` in each city's `landmarks.json` (and optional `flagshipIds` in `web/cities.json`). Never hardcode city IDs in `web/app.js`; cities with no explicit flags automatically fall back to their first 12 landmarks.
- **Permanent highway shields:** Generate city shields with `engine/export/build_highway_shields.py --config <yaml> --city-id <id> --out web/data/<id>_highways.json` (supports both sectored and single-GPKG projects; `web/app.js` clips shields strictly to rendered bounds).
- **HUD stats:** Display the real mapped building count prominently (`status-bldg-badge` in the bottom-left pill + `Mapped Buildings` row in the About modal). Never display synthetic tree counts.
- **Places panel:** Always include category tabs, inline text filter, match counter readout, and a `Random` jump button.
- **About modal copy:** Set per-city `aboutDescription` in `web/cities.json` rather than hardcoding city copy in `web/index.html`.
- **Rectangular map bounds & zero-void framing:** All cities define an axis-aligned screen-space rectangular cell mask (no irregular oval cutouts) with tight `maxBounds` (`maxBoundsViscosity: 1.0`), dynamic viewport cover `minZoom`, and `rendered_bounds_px` traffic clipping so the map always fills 100% of the browser window edge-to-edge with zero void corners or floating edge vehicles.
- **Offline OSM architectural enrichment:** Stage A city/sector prep (`engine/run_pipeline.py` → `engine/acquisition/fetch_osm_tags.py`) automatically caches OSM building/POI tags (`name`, `building:colour`, `building:material`, `roof:shape`, `roof:colour`, `roof:material`, `wikidata`) per sector under `data/original/osm/<project_id>/`. Scene export reads **only** local caches (100% offline during renders) with strict precedence: `heroes.json` > OSM tags > NAIP/Overture defaults.
- **Orderly East–West procedural cemeteries & pin category:** `cemetery`/`grave_yard` polygons render on a dedicated `cemetery_lawn` layer (`#6F8E6E`/`#7E9C7B`) with global `origin_utm`-anchored East–West headstone rows (`5.5 m × 8.5 m`, O(1) prototype stamping outside `Ink_Outline`), subtraction of roads/paths/water/buildings/trees, and `mausoleum_stone` styling for mapped cemetery buildings. Large/historic cemeteries are always curated under `"category": "landmark"` (never `"park"`) so they do not inflate City Selector "Labeled Parks" counts.
- **3-tier landmark realism engine:** Tier 1 (`make_custom_facade_mat` custom facade materials + muted `white_membrane` `#C6CBD1`/`#B8BFC6` to prevent blown-out sunlight roofs), Tier 2 (reusable parametric archetypes via `heroes.json` `lon`/`lat` + `name` matching with child `building_part` propagation: `lattice_spire_tower`, `historic_brick_mill`, `modernist_museum`, `beaux_arts_courthouse`, `atrium_mall`, etc.), and Tier 3 (native cel-shaded `.glb` drop-ins via `_build_glb_landmarks` + `convert_imported_materials_to_cel`).
