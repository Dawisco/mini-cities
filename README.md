# Mini Cities

minicities.net

**Mini Cities** is a city-agnostic geospatial and rendering pipeline which uses open GIS data, USGS 3DEP LiDAR, and USDA NAIP imagery into interactive, high-resolution illustrated isometric city maps with depth-occluded animated traffic, live transit, aircraft overlays, and real-time weather/daylight atmosphere.

Currently focused on building out the **Atlanta (Inside the Perimeter / I-285) Metro** with a modular config-driven architecture built to scale to additional cities.

---

## Key Features

- **Open Data & LiDAR Pipeline (`engine/`)**
  - Ingests **Overture Maps** and **USDA NAIP** 4-band RGB+NIR imagery.
  - Per-sector (`8×8`) caching, metric GeoPackage assembly, non-destructive building height enrichment, and automated geometry validation.
- **Headless Blender Illustrated Renderer (`rendering/`)**
  - Parallel chunked orthographic isometric rendering (`2048 px/cell`) in Blender with a custom 'clear line' stylized preset.
  - Multi-level bridges and ramps, underground tunnels, NAIP-driven roof coloring and grass ground cover, deterministic LiDAR canopy tree placement, and seam-snapped terrain grids.
  - Streaming bottom-up progressive JPEG tile pyramid builder with sharded landmark/building/road overlays.
- **Depth-Occluded Traffic & Live City Feeds (`web/`)**
  - Single-pass `uint16` calibrated depth maps paired with sharded road-graph lanes (`Traffic Sim`) and 16-angle illustrated vehicle sprites that properly pass behind buildings and bridges.
  - Live **MARTA** buses, streetcar, and rail, live aircraft with altitude-projected ground shadows, and live **NWS** weather/daylight atmosphere.
- **Zero-Build Static Web Viewer**
  - Pure HTML/CSS/JS + Leaflet with search, curated landmarks, zoom-adaptive neighborhood labels, layer toggles, shareable camera URLs, and interactive minimap.

---

## Local Setup

### Requirements
- **Python 3.13** (64-bit)
- **Blender 5.x** (headless CLI for rendering new tiles)
- No Node.js / npm required

### Install Dependencies
```bash
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### Optional Environment Variables
Create a local `.env` file (gitignored) for live MARTA Rail telemetry:
```env
MARTA_API_KEY=your_marta_api_key_here
```

### Run the Local Viewer
```bash
python web/serve_local.py
```
Then open `http://localhost:8000` in your browser.

---

## Backup Scope (Tracked vs. Ignored)

This repository tracks all source code, Blender presets, city configurations, curated landmark/neighborhood metadata, web app code, and documentation.

Heavy regenerable assets and local secrets are intentionally excluded via `.gitignore`:
- `data/original/`, `data/processed/*.gpkg`, `data/processed/*.tif`, `data/sectors/`
- `output/tiles/`, `output/previews/`
- `.venv/`, `.env`, `.gemini/`

---

## Data & Service Attribution

- **Map & Building Footprints:** Overture Maps Foundation
- **Elevation & LiDAR:** USGS 3D Elevation Program (3DEP)
- **Aerial Imagery:** USDA National Agriculture Imagery Program (NAIP)
- **Transit Feeds:** MARTA GTFS & Real-Time APIs
- **Aircraft & Weather:** adsb.lol & National Weather Service (NWS)
