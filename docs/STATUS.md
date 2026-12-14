# Tiny World — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-13
- **Active Priority:** Priority 2 (Milestone 6)
- **Active Item:** `2C` — Expand `Tiny World: Atlanta` to Midtown (`8×8` cells, ~4 km × 4 km) (Next)
- **Last Clean Commit:** `2B.3` (`?v=2.6`) — Live Aircraft & NWS Weather / Daylight Overlays

---

## 1. Current State
- **`[2B.3]` Complete (`?v=2.6`):**
  - Built `web/aircraft.js`: polls `/api/aircraft` (`adsb.lol`, `8 nm`, `10 s`), projects ground shadows at `z=0` and compressed isometric visual altitude with dashed nadir tether, jet/light/helicopter Ligne-Claire silhouettes, callsign+altitude pills, and click-to-inspect `SELECTED` card.
  - Built `web/weather.js`: polls `/api/weather` (NWS, `5 min`), adds **Time of Day** (`Day` / `Dusk` / `Night` / `Live` solar elevation) and **Weather** (`Clear` / `Live` animated cloud shadows, fog veil, wind-angled rain/storm + subtle lightning, snow) + `?weather=` / `?time=` preview params.
  - Wired `Live Aircraft` toggle, `#panel-style` Atmosphere controls, bottom-left live `#weather-pill`, and fixed `#panel-places .seg-tab` scoping in `web/app.js` (`0` console/HTTP errors verified live: `33` aircraft within `8 nm`, NWS `KFTY` `54°F` `Fog/Mist`).
- **`[2B.2]` Complete (`5ec39c2`, `4ed17aa`):**
  - Built static MARTA GTFS lookup (`engine/export/build_marta_lookup.py` → `web/data/marta_routes.json`, `86` routes, `12` rail corridor anchors).
  - Upgraded `web/live_feeds.py` with public Route Number translation (`route_short_name`) and heavy-rail corridor interpolation (`trains[]`, plus opt-in `?demo_rail=1`).
  - Built `web/transit.js` + `Live Transit` toggle & `SELECTED` card wiring (`web/index.html`, `style.css`, `app.js`): depth-occluded MARTA buses/streetcar with Route Number pills, and `RED`/`GOLD`/`BLUE`/`GREEN` rail trains with `Underground` tunnel tag.
- **`[2B.1]` Complete (`474219b`):**
  - Built stdlib-only `/api/*` proxy (`web/live_feeds.py` + `web/serve_local.py`) with pure-Python GTFS-RT protobuf decoding, TTL caching + stale-on-error fallback (`/api/health`, `/api/transit`, `/api/aircraft`, `/api/weather`).
  - Verified live responses from Python & browser (`0` console/HTTP errors): MARTA (`159–161` metro, `9–13` Downtown), `adsb.lol` (`40–42` aircraft), NWS `KFTY` (`54.0 °F`, `Chance Rain Showers`).
  - Built shared WGS84→UTM→Isometric projector (`web/geo.js`, `?v=2.2`, max error `0.0067 px` across all `21` landmarks).
- **`[2A]` Complete (`2A.1`–`2A.3`):**
  - `2A.1` (`01f2eba`): Rendered 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/vehicles_sheet.png` + `vehicles_meta.json`).
  - `2A.2` (`9317c46` + road graph): Built calibrated linear RG16 depth (`cam_depth_rg.png`) + connected 3D vector `traffic.json` (`331` continuous lanes: `68` motorway, `48` arterial, `214` local, `1` tram loop; `367` transitions; `0` interior open-view dead-ends/orphans).
  - `2A.3` (`0087a73` + `?v=2.1`): Wired `web/traffic.js` road-graph traversal, hidden-only spawn/despawn, uniform tier speeds (`24 / 16 / 11.5 m/s`), and same-lane headway spacing (`15 / 22 m`) + **Live Traffic** toggle; optional follow-up: strip static on-road Blender cars from `_build_street_life` on next tile bake (keep parking-lot cars).

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | Road Polish (`?v=2.3`) | `2026-12-13 7:31 PM` (`16/16` cells) |
| `output/tiles/atlanta/normal/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `e36d730` | `2026-12-13 12:24 PM` |
| `output/tiles/atlanta/_depth/depth_full.png` | Stitched base depth pass | Road Polish (`?v=2.3`) | `2026-12-13 7:31 PM` |
| `output/tiles/atlanta/_depth/cam_depth_rg.png` & `traffic.json` | Calibrated RG16 depth (`1024×1024`) + `331` graph lanes (`367` edges) | `2A.3` | `2026-12-13 6:24 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |

---

## 3. Next Concrete Steps
1. **`[2C]`** Expand `Tiny World: Atlanta` north to Midtown (`8×8` cells, ~4 km × 4 km).
2. **`[2D]`** Drop-in custom hero landmark models (Fox Theatre, Bank of America spire, High Museum).

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
| `2B.3` (`v2.6`) | 2026-12-13 | `2B.3` | Live Aircraft (`adsb.lol` + ground shadows) & NWS Weather / Daylight overlays (`?v=2.6`) |
| `4ed17aa` | 2026-12-13 | `2B.2` Polish | Renamed `Live Traffic` → `Traffic Sim`, removed simulated/static road buses so only live MARTA buses show (`?v=2.5`) |
| `5ec39c2` | 2026-12-13 | `2B.2` | Live MARTA buses/streetcar/rail overlay with Route Number pills, line badges & `Underground` tag (`?v=2.4`) |
| `797e953` | 2026-12-13 | Road Geometry | Flat bridge caps, `-0.18 m` ramp touchdown sink, terrain triangle sync/refinement, flat tunnel portals (`16/16` `ligne_claire` re-bake, `?v=2.3`) |
| `474219b` | 2026-12-13 | `2B.1` | Unified `/api/*` live feeds proxy (`web/live_feeds.py`, `serve_local.py`) & `web/geo.js` (`0.0067 px` error) |
| `ca7a54f` | 2026-12-13 | `2A.3` | Uniform tier speeds (`24 / 16 / 11.5 m/s`) & same-lane headway spacing (`?v=2.1`) |
| `0087a73` | 2026-12-13 | `2A.3` | 3D road-graph transitions (`331` lanes, `367` edges) & hidden-only spawn/despawn (`?v=2.0`) |
| `b60e2a5` | 2026-12-13 | `2A.3` | Added local downtown streets (`local_roads`) & ~2.2× speed (`?v=1.9`) |
| `890bb43` | 2026-12-13 | `2A.3` | Boosted Living Motion traffic density (`950` vehicles) & sprite scale (`?v=1.8`) |
| `70998f7` | 2026-12-13 | `2A.3` | Depth-occluded Living Motion web traffic canvas + `Live Traffic` layer (`?v=1.7`) |
| `5600eaf` | 2026-12-13 | Docs | Renumbered roadmap priorities sequentially (`1A–1C`, `2A–2D`, `3A`, `4A–4D`, `5A`) |
| `9317c46` | 2026-12-13 | `2A.2` | Calibrated linear depth pass (`cam_depth_rg.png`) and vector `traffic.json` (`292` lanes) |
| `01f2eba` | 2026-12-13 | `2A.1` | 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/`) |
| `dc1c463` | 2026-12-13 | Post-P1 `v4` (`1B`) | Lighter cast shadows, 7 tower anchors, 6 occluded low-rises filtered, `places` audit (`?v=1.6`) |
