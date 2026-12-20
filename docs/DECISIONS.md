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
