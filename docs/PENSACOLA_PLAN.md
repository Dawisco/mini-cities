# Mini Cities: Pensacola — Milestone 9C/9D Plan

- **Status:** **Saved / On Hold** *(paused while cross-city graphic elements are finalized first so shared `ligne_claire` and web visual upgrades apply to Pensacola from Cell #1)*
- **Last Updated:** 2026-12-29
- **Baseline:** `Dawisco/mini-cities` `main` @ `1b6ee65` (`?v=5.7` live on `https://minicities.net`)
- **Covers:** Milestone **9C** (Second City — Pensacola, FL + City Selector) and Milestone **9D** (Coastal, River/Bridge, Pier & Non-GA LiDAR Verification)

---

## 1. Locked Architecture & Scope

- **Project Folder:** `projects/pensacola/`
  - `city_id`: `"pensacola"`
  - `crs_metric`: `"EPSG:32616"` (UTM Zone 16N — same CRS as Atlanta)
  - `biome`: `"coastal"`
  - `transit`: `null` for v1 *(keep the future ECAT GTFS-RT integration hook cleanly supported in config/code so transit can be added later)*
- **Tile Spec (Identical to Atlanta):**
  - `cell_px`: `2048` (`0.25 m/px` ground sharpness)
  - `tile_format`: progressive JPEG (`q=88`)
  - Archive format: PMTiles v3 on Cloudflare R2 (`minicities-tiles`)
  - `z_min_m`: coastal sea-level baseline (to be finalized during Phase 1 DEM inspection)
- **Virtual Master Grid Container:** Immutable **`64×64`** (`world_span_m: 32768.0`, `grid_n: 64`, `sector_cells: 8`, `z0–z9`, `512 m/cell`).
  - **Important:** `64×64` is strictly an **invisible virtual coordinate container**, *not* the rendered map area.
  - Unrendered outer cells cost **`0` render time** and **`0` bytes on R2**, and tight `maxBounds` (`maxBoundsViscosity: 1.0`) + `rect_bounds_mask.geojson` lock visitors strictly to the rendered cells.
  - Locking `64×64` once up front guarantees identical zoom feel/sharpness to Atlanta and ensures Pensacola can expand west to NAS/Fort Pickens, southeast to Pensacola Beach, and north to PNS Airport/I-10 without ever re-rendering a single Downtown cell.

### Measured `EPSG:32616` Isometric Span Reference
Using approximate bay center `[-87.220, 30.380]` (`origin_utm ~ [478863, 3360914]` — exact value locked in Phase 1):

| Landmark | `sx` (m) | `sy` (m) |
| --- | ---: | ---: |
| Downtown / Palafox | `-2,393` | `-1,997` |
| Maritime Park / Blue Wahoos | `-1,890` | `-1,390` |
| Three-Mile Bridge N | `-934` | `-3,213` |
| Three-Mile Bridge S (Gulf Breeze) | `+4,830` | `-1,578` |
| Pensacola Beach / Gulf Pier | `+9,236` | `-1,111` |
| Pensacola Beach East (Portofino) | `+12,343` | `-4,721` |
| Fort Pickens | `-726` | `+6,371` |
| NAS Pensacola Lighthouse | `-3,336` | `+6,107` |
| NAS Naval Aviation Museum | `-3,270` | `+5,729` |
| NAS Sherman Field | `-4,541` | `+6,214` |
| Bayou Chico Bridge | `-3,407` | `+132` |
| Bayou Texar / 17th Ave | `-1,448` | `-3,626` |
| Pensacola Airport (PNS) | `-5,033` | `-6,785` |
| I-10 / I-110 Interchange | `-8,497` | `-5,407` |
| Perdido Key East | `-4,018` | `+11,117` |

- **NAS Sherman Field / Lighthouse / Naval Aviation Museum → Pensacola Beach Gulf Pier:** `~13.8 km` horizontal (`sx`).
- **Bayou Texar → Fort Pickens / NAS:** `~10.0 km` vertical (`sy`).
- **Including PNS Airport / I-10 or Portofino / Perdido Key:** `~18–21 km` total span (`sx`: `-8,497` to `+12,343` = `20,840 m`; `sy`: `-6,785` to `+11,117` = `17,902 m`), which justifies **`64×64` (`32.77 km`)** over `32×32` (`16.38 km`).

### Size & Cloudflare R2 Budget Estimates
- **Phase 1 — Sector 1 (Downtown & Bayfront):** `8×8` = `64` cells (`~4.1 × 4.1 km` ≈ `6.5 sq mi`), `~100 MB` on R2.
- **Future Full Pensacola (NAS + Fort Pickens + Gulf Breeze + Pensacola Beach):** `~450–800` cells (`~45–80 sq mi`), `~0.6–1.1 GB` on R2 — comfortably inside the **10 GB R2 free tier** alongside Atlanta's `~3.95 GB`.
- **NAS Pensacola Open Data Note:** Overture Maps, USDA NAIP, and USGS 3DEP are all public datasets covering NAS Pensacola. Where military building height tags are sparser than downtown, the USGS 3DEP LiDAR DSM will recover true heights for hangars, the Naval Aviation Museum, the Lighthouse, and control towers.

---

## 2. Coastal Rendering & 9D Verification Spec

### Coastal Terrain, Shorelines & Water
1. **Base Ground Fix (`rendering/blender/render_city.py`, line 171):**
   - Currently `biome == "coastal"` swaps the *entire* base terrain mesh from `mats["ground"]` to `mats["sand"]`.
   - **Fix:** Keep normal green grass ground inland; apply sand only to explicit beach polygons and shoreline collars so inland neighborhoods do not look like a desert.
2. **2-Layer Coastal Shorelines:**
   - **Layer A — Explicit Beaches:** Render Overture `sand`/`beach` polygons (`land_cover` / `land_use`) with bright Gulf-coast sand (e.g., `#F0E4CC`).
   - **Layer B — Automatic Shoreline Collar:** Generate a narrow sandy shoreline ribbon (`~3–6 m` wide) along the land side of coastal bays, inlets, and bayous (Bayou Texar, Bayou Chico, Bayou Grande, Pensacola Bay), automatically clipped away from roads, buildings, plazas, and seawalls/piers so urban bulkheads stay crisp while natural bayou/inlet edges read cleanly.
3. **Shallow-Water Rim & Open-Bay Continuity:**
   - Test a subtle lighter-turquoise shallow-water band (`~4–8 m` inset inside water polygons) next to shorelines.
   - Verify Overture `water` polygons seamlessly fill open bay and Gulf edges out to cell halos (add a sea-level water fallback if bare terrain ever peeks through open water).
4. **Water-Aware LiDAR Prep:**
   - Measure `min_dsm_coverage_pct` over **land pixels only** (masking out water polygons) so water-heavy bay/Gulf sectors do not fail validation due to missing airborne LiDAR returns over open water.

### 9D Verification Checklist
- [ ] **9D.1 — Elevated Wide Water Crossings:** Verify `_elevate_water_crossings` (`clearance_m = 3.2`) on Three-Mile Bridge, Bayou Texar / Chico bridges, and (in Phase 4) Bob Sikes Bridge.
- [ ] **9D.2 — Coastal Biome Palms & Sand:** Visually inspect the palm prototype in `rendering/blender/mesh_props.py` (lines 525–545), tune inland live-oak/pine vs. waterfront palm species ratio, and verify 2-layer sand shorelines.
- [ ] **9D.3 — `waterfront_pier` Geometry:** Verify pier deck/pilings and `pier_wood` shading on Palafox Pier, Maritime Park, and (in Phase 4) Pensacola Beach Gulf Pier.
- [ ] **9D.4 — Non-Georgia USGS 3DEP EPT LiDAR:** Verify Florida Panhandle / Escambia County EPT source configs, DSM coverage, and height extraction.

---

## 3. Phased Execution Plan

### Phase 1 — Data Discovery & `2×2` (4-Cell) 9D Vertical Slice
1. Audit available **Florida USGS 3DEP EPT LiDAR** projects, DEM, USDA NAIP, and Overture Maps coverage across Escambia County (including NAS Pensacola and Santa Rosa Island).
2. Finalize and lock `projects/pensacola/pensacola.yaml` (`origin_utm`, `z_min_m`, `z_mean_rel_m`, `rect_bounds_mask.geojson`, EPT sources).
3. Implement the coastal base-ground fix, 2-layer shorelines, shallow-water rim, and land-masked DSM coverage check.
4. Render a **`2×2` (4-cell) 9D test patch** spanning **Downtown Waterfront + Palafox Pier + Maritime Park (Blue Wahoos) + Bayfront / Bayou Texar & Three-Mile Bridge west approach**.
5. Visually inspect and tune palms, sand shorelines, shallow-water rim, bridge elevation, piers, and water continuity until signed off before committing to Sector 1.

### Phase 2 — Sector 1 (`8×8` = 64 Cells, Downtown & Bayfront)
1. Render all **64 cells** of Sector 1 on the locked `64×64` master frame (`--workers 3`).
2. Curate Downtown & Bayfront `landmarks.json` (following `docs/DECISIONS.md` multi-city rules: historic-only religious buildings, parks `>= 10 ac`, ~15–20 balanced `flagship: true` anchors as the map expands), `neighborhoods.json`, and highway shields via `engine/export/build_highway_shields.py`.
3. Build calibrated sector depth maps, traffic shards, stitched tile pyramid (`z0–z9`), and PMTiles v3 archive.
4. Complete local browser QA (`0` console/HTTP errors, verified zero-void framing and bridge/water/shoreline seams).

### Phase 3 — "Where do you want to go?" City Selector & Live Cutover
1. **City Selector Modal UX:**
   - Displayed on root `/` visits over a **lightweight static desaturated/dimmed Atlanta backdrop image** (`web/img/atlanta_backdrop.jpg`, `<150 KB`, generated from Atlanta's stitched tiles) — instant paint, **zero** Atlanta PMTiles or live API downloads when a visitor chooses Pensacola.
   - **Heading:** `"Where do you want to go?"`
   - **Compact Typographic Cards (No Thumbnails):** Keep cards lean and space-saving — no preview thumbnails. Show all live ready cities (**Atlanta**, **Pensacola**) plus **Chattanooga** (`Coming soon`, muted/non-clickable).
   - **Per-City Card Stats** (stored in `web/cities.json` and synced at stitch/publish time so all cards render in a single tiny fetch):
     - **Square miles covered**
     - **Mapped buildings**
     - **Labeled parks** *(only parks with labels — not unlabeled GIS polygons)*
     - **Curated landmarks**
   - **Deep-Link Bypass:** Automatically bypass the modal when the URL specifies `?city=`, `?at=`, or `#landmark` so shared links drop straight onto the map.
   - **Header Switcher:** Clicking the top-left `Mini Cities: <City> ▾` pill reopens this same City Selector modal.
   - **Dismissal:** Clicking outside the modal (or pressing `Esc`) dismisses it — loading **Atlanta** on initial root `/` load, or simply closing without reloading when reopened from an active city.
2. **Multi-City HUD & UI Polish:**
   - Cleanly hide Transit controls/legend when `transit: null` (keeping simulated traffic, NWS weather, and aircraft intact).
   - Verify full city-switching state reset (URL params, layers, search, minimap, weather, aircraft, highway shields, depth/traffic caches).
   - Bundle the mobile `#weather-pill` `flex-wrap: nowrap` CSS tweak inside `@media (max-width: 780px)`.
   - Bump CSS/JS `?v=` query strings together.
3. **Production Safety & Launch:**
   - Keep the City Selector gated off (e.g., only shown when ready cities `>= 2`) during Phases 1–2 so `minicities.net` remains unchanged until Pensacola Sector 1 is live.
   - Update `web/cities.json` and `worker/index.js` `CITIES`, upload Pensacola PMTiles + immutable versioned bundle to Cloudflare R2 (`minicities-tiles`), verify live `https://minicities.net` (`200`/`206`, `0` console/CSP errors), and commit/push atomically.

### Phase 4 — Outward Expansion (NAS Pensacola → Bay-to-Beach Corridor)
1. Widen `projects/pensacola/rect_bounds_mask.geojson` sector-by-sector on the same locked `64×64` frame:
   - **West:** NAS Pensacola (Sherman Field, Naval Aviation Museum, Lighthouse) & Fort Pickens.
   - **Southeast:** Full **Three-Mile Bridge → Gulf Breeze → Bob Sikes Bridge → Pensacola Beach / Gulf Pier** (and optional east/north sectors such as PNS Airport / I-10).
2. Prep, render, re-stitch, regenerate shields/landmarks/traffic, update `web/cities.json` stats, pack PMTiles v3, and publish incrementally to R2 — zero Downtown cells re-rendered.
