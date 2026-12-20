# Mini Cities — Geographic Data Sources & Licensing Policy

## 1. Strict Licensing & Provenance Policy
- **No Google Photorealistic 3D Tiles**: Do **not** download, cache, prefetch, or redraw Google Map Tiles API / Photorealistic 3D Tiles for illustration or ML/AI pipelines (Google Maps Platform terms restrict storing, prefetching, and machine interpretation).
- **Overture Maps Dual Licensing**:
  - **CDLA Permissive 2.0**: Applies to `Places` (landmarks/POIs) and GERS IDs—permissive, no share-alike obligations.
  - **ODbL v1.0 (Open Database License)**: Applies to `Buildings`, `Transportation`, and `Base` themes (which incorporate OpenStreetMap)—safe for public maps and rendered **Produced Works** with proper attribution; keep derivative database terms in mind if redistributing raw merged vector datasets.
- **OpenStreetMap Attribution**: OSM data is licensed under **ODbL v1.0** (attribution required on public maps).
- **Verify Before Redistribution**: A dataset appearing on a public government web viewer does not automatically grant commercial or redistribution rights. Every downloaded dataset must have its exact license, attribution requirement, and redistribution status logged in `data/metadata/sources.json` and `data/metadata/licenses.json`.
- **USGS 3DEP / Federal Data**: USGS 3DEP and most federal datasets are public domain / free of use restrictions (still record exact source and retrieval date).

---

## 2. Primary Backbone: Overture Maps Foundation
- **Portal**: `https://overturemaps.org/`
- **Python CLI / Library**: `overturemaps` (`pip install overturemaps`) queries cloud-native GeoParquet releases directly by bounding box—downloading only a few megabytes for a neighborhood pilot instead of gigabytes of statewide archives.
- **Key Themes for Mini Cities**:
  - **`buildings`** (`building` + `building_part` features): Combines OSM, Microsoft Building Footprints, Google Open Buildings, and Esri community data with stronger height, floor-count, roof-shape, and multi-tier skyscraper/stadium part coverage than raw OSM alone.
  - **`transportation`**: Standardized road segments, connectors, rail, and explicitly mapped walkways/paths.
  - **`base`**: Parks, land use, water, and physical landscape features.
  - **`places`**: Business/landmark points of interest (CDLA Permissive 2.0) useful for clickable map labels and popups.
  - **`addresses` / `admins`**: Address points and neighborhood/city boundaries.

---

## 3. Data Acquisition Priority Matrix

| Geographic Information | Primary Source | Supplement / Backup Source | Milestone Priority |
| --- | --- | --- | --- |
| **Building footprints & tiers** | **Overture Maps (`buildings`)** | Atlanta GIS / OpenStreetMap | **High (Milestone 1)** |
| **Building heights & floors** | **Overture Maps (`buildings`)** | Atlanta GIS / OSM / derived estimates | **High (Milestone 1+)** |
| **Landmarks & POIs** | **Overture Maps (`places`)** | OpenStreetMap / Atlanta GIS | **High (Milestone 1+)** |
| **Street networks** | **Overture Maps (`transportation`)** | GDOT / OpenStreetMap / Atlanta GIS | **High (Milestone 1)** |
| **Explicit sidewalks & paths** | **Overture / OpenStreetMap** | Atlanta GIS / ARC | **High (Milestone 1)** |
| **Basic terrain elevation** | **USGS 3DEP (DEM)** | Georgia GIS resources | **High (Milestone 1)** |
| **Waterways & parks** | **Overture Maps (`base`)** | Atlanta GIS / USGS National Map / Georgia EPD | **Medium (Milestone 1–2)** |
| **Trails (e.g., PATH)** | ARC / OpenStreetMap | Overture / Georgia recreation datasets | Milestone 2 |
| **Bridges & tunnels** | Overture / GDOT / OpenStreetMap | City engineering data | Milestone 2 |
| **Fine LiDAR / roof detail** | USGS 3DEP LiDAR | Municipal datasets | **Deferred** (only if needed later) |
| **Aerial imagery** | Georgia imagery program / USDA NAIP | USGS | **Deferred** (avoid initially) |

> **Milestone 1 Pilot Scope**: For the initial **4–8 blocks around Centennial Olympic Park**, pull bounding-box extracts from **Overture Maps** (`buildings`, `transportation`, `base`, `places`) plus basic **USGS 3DEP** elevation (and optional OSM/Atlanta GIS cross-check). Defer high-resolution LiDAR point clouds and high-resolution aerial imagery until proven necessary.

---

## 4. Atlanta & Georgia Catalog

### Atlanta-Specific Sources
1. **City of Atlanta Department of City Planning GIS** — *High Priority Supplement*
   - Portal: `https://gis.atlantaga.gov/`
   - Coverage: Parcels, property info, zoning, land use, neighborhood boundaries, building-related layers, public spaces, pedestrian/city infrastructure, and historical/planning layers.
2. **Atlanta Regional Commission (ARC)** — *High Priority*
   - Portal: `https://atlantaregional.org/`
   - Coverage: Regional transportation, trails (e.g., PATH), land use, and planning datasets across metro Atlanta.

### Georgia State-Level Sources
3. **Georgia Geospatial Information Office (GIO)** — *High Priority*
   - Portal: `https://data-hub.gio.georgia.gov/`
   - Coverage: Transportation, boundaries, parks, hydrography, environmental layers, REVAMP road-data collaboration, and Georgia imagery program.
4. **Georgia Department of Transportation (GDOT)** — *High Priority*
   - Portal: `https://www.dot.ga.gov/GDOT/Pages/RoadTrafficData.aspx`
   - Coverage: Statewide road inventory (>125,000 centerline miles), road classification, geometry, and traffic counts. *(Note: road centerlines do not replace sidewalk geometry.)*
5. **Georgia GIS Clearinghouse** — *Check Licensing First*
   - Portal: `https://georgiagisclearinghouse.com/`
   - Coverage: Aerial photographs, parcels, road centerlines, address points, elevation contours. *(Warning: some datasets are commercial products rather than free downloads—verify cost and redistribution rights before use.)*
6. **Georgia Environmental Protection Division (EPD)** — *Contextual*
   - Portal: `https://epd.georgia.gov/geographic-information-systems-gis-databases-and-documentation`
   - Coverage: Watershed boundaries, rivers, and environmental/hydrological GIS data.
7. **Georgia Emergency Management and Homeland Security Agency (GEMA/HS)** — *Contextual*
   - Portal: `https://gema.georgia.gov/mapping-and-gis`
   - Coverage: Hazard boundaries and flood-related GIS layers.

---

## 5. Federal & Global Sources (Georgia & Florida)

| Resource | Data Available | URL | Importance |
| --- | --- | --- | --- |
| **Overture Maps Foundation** | Standardized buildings (`building` + `building_part`), transportation, base, places | `https://overturemaps.org/` | **Very High (Primary)** |
| **OpenStreetMap (OSM)** | Buildings, streets, sidewalks, paths, POIs, transit | `https://www.openstreetmap.org/` | Very High |
| **USGS 3D Elevation Program (3DEP)** | Terrain DEMs, elevation, LiDAR | `https://www.usgs.gov/3d-elevation-program` | Very High |
| **USGS The National Map** | Hydrography, structures, transportation, elevation | `https://www.usgs.gov/the-national-map-data-delivery/gis-data-download` | Very High |
| **USDA NAIP** | Aerial photography | `https://www.fsa.usda.gov/resources/programs/aerial-photography` | High (Deferred) |
| **US Census TIGER/Line** | Roads, boundaries, address ranges | `https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html` | Medium |
| **FEMA National Flood Hazard Layer** | Floodplains and flood hazard zones | `https://www.fema.gov/flood-maps/national-flood-hazard-layer` | Medium (Useful for Pensacola coast) |

---

## 6. Downtown Atlanta Study Area (Milestone 2 Audit Targets)
Before full Downtown Atlanta ingestion, audit dataset format (`GeoParquet`, `GeoJSON`, `Shapefile`, `GeoPackage`, `GeoTIFF`), completeness, building heights, explicit pedestrian coverage, and license terms across this representative 7-landmark region:
1. Centennial Olympic Park *(Milestone 1 4–8 block pilot core)*
2. Mercedes-Benz Stadium
3. State Farm Arena
4. Georgia State University downtown campus
5. Peachtree Street corridor
6. Five Points
7. Atlanta City Hall
