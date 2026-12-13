# Downtown Atlanta — Geographic Data Audit

- **Project ID:** `atlanta_downtown`
- **Core Bounding Box:** `[-84.4045, 33.7465, -84.3815, 33.7665]`
- **Buffered Acquisition Box:** `[-84.40599999999999, 33.745, -84.38000000000001, 33.768]`
- **Primary Backbone:** Overture Maps (`buildings`, `building_part`, `segment`, `land_use`, `land_cover`, `water`, `place`) + USGS 3DEP DEM

---

## 1. Study Area Coverage & Enrichment Summary

| Metric | Measured Value |
| --- | --- |
| **Buildings** | **1357** (1087 / **80.1%** raw source heights; max **265.0 m**) |
| **3D Building Parts** | **409** |
| **Roads** | **2355** segments |
| **Explicit Walkways & Stairs** | **3016** segments |
| **Rail / MARTA** | **58** segments |
| **Parks & Plazas** | **314** polygons |
| **Water Features** | **42** features |
| **Places (POIs)** | **6386** points |
| **Elevation DEM** | **282.53–331.1 m** (927.0–1086.3 ft), `781×871` px |

### Height Provenance Breakdown (Non-Destructive `effective_height_m`)

| Height Source | Count | Share |
| --- | --- | --- |
| `source_height` | 1087 | 80.1% |
| `derived_from_floors` | 149 | 11.0% |
| `estimated_default` | 121 | 8.9% |

---

## 2. Seven-Landmark Zone Audit (180 m Radius Each)

| Landmark | Buildings | Raw Height % | 3D Parts | Roads | Explicit Walkways | Rail | Places |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Centennial Olympic Park** | 18 | 100.0% (18) | 4 | 30 | 141 | 1 | 37 |
| **Mercedes-Benz Stadium** | 6 | 66.7% (4) | 0 | 13 | 54 | 4 | 23 |
| **State Farm Arena** | 11 | 54.5% (6) | 1 | 25 | 60 | 11 | 70 |
| **Georgia State University** | 34 | 61.8% (21) | 0 | 28 | 109 | 0 | 166 |
| **Peachtree Street Corridor** | 43 | 83.7% (36) | 9 | 43 | 100 | 3 | 1020 |
| **Five Points** | 47 | 89.4% (42) | 4 | 45 | 159 | 8 | 386 |
| **Atlanta City Hall** | 25 | 100.0% (25) | 5 | 29 | 83 | 0 | 238 |

---

## 3. Largest Footprints Still Using Default Estimated Height

These largest-area footprints lacked raw `height`, `building_part` height, and `num_floors` in Overture and received conservative class defaults:

| Name (if present) | Class | Footprint Area (m²) | Default Height (m) |
| --- | --- | --- | --- |
| Nest on Four | `unknown` | 6,628.1 | 8.0 |
| *(unnamed)* | `unknown` | 5,842.6 | 7.0 |
| Student Recreation Center | `university` | 5,745.0 | 8.0 |
| *(unnamed)* | `unknown` | 4,891.7 | 7.0 |
| Student Center East | `university` | 4,739.5 | 8.0 |
| *(unnamed)* | `unknown` | 4,523.7 | 7.0 |
| Sports Arena | `university` | 4,007.7 | 8.0 |
| Natural Science Center | `university` | 3,501.6 | 8.0 |
| Student Center West | `university` | 2,699.2 | 8.0 |
| *(unnamed)* | `unknown` | 2,646.3 | 7.0 |

---

## 4. Municipal & Regional GIS Portal Audit (Atlanta / ARC)

### City of Atlanta Department of City Planning GIS (`https://gis.atlantaga.gov/`)
- **API Status:** `unreachable_or_changed`
- **Notes/Warnings:** building: 404 Client Error: Not Found for url: https://gis.atlantaga.gov/api/search/v1/collections/dataset/items?q=building&limit=5; sidewalk: 404 Client Error: Not Found for url: https://gis.atlantaga.gov/api/search/v1/collections/dataset/items?q=sidewalk&limit=5; trail: 404 Client Error: Not Found for url: https://gis.atlantaga.gov/api/search/v1/collections/dataset/items?q=trail&limit=5

### Atlanta Regional Commission (ARC) Open Data Hub (`https://opendata.atlantaregional.com/`)
- **API Status:** `unreachable_or_changed`
- **Notes/Warnings:** building: 400 Client Error: Bad Request for url: https://opendata.atlantaregional.com/api/search/v1/collections/dataset/items?q=building&limit=5; sidewalk: 400 Client Error: Bad Request for url: https://opendata.atlantaregional.com/api/search/v1/collections/dataset/items?q=sidewalk&limit=5; trail: 400 Client Error: Bad Request for url: https://opendata.atlantaregional.com/api/search/v1/collections/dataset/items?q=trail&limit=5

---

## 5. Single-GeoPackage Scaling Verdict (`Ether` Laptop)

- **Raw Downloads:** `8.035 MB`
- **Master GeoPackage (`atlanta.gpkg`):** `21.141 MB`
- **DEM GeoTIFF:** `3.064 MB`
- **Processing Time:** `2.39 s`
- **Peak Working Set RAM:** `459.0 MB` (budget: `16,384–24,576 MB`)
- **Verdict:** **SINGLE_GPKG_OPTIMAL — 21.141 MB GeoPackage and 2.39s build fit effortlessly inside Ether's 64 GB RAM and 100–150 GB project storage budget. No PostGIS or spatial chunking needed.**
