# Tiny World — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-13
- **Active Priority:** Priority 2 (Milestone 6)
- **Active Item:** `4A` — Living Motion Web Canvas
- **Last Clean Commit:** `dc1c463` (`Lighter Ligne-Claire cast shadows, multi-part tower label anchors, occlusion filter, and Overture places audit`)

---

## 1. Where We Stopped (Exact State)
- **Completed & Committed:**
  - Priority 1 (`e36d730`): 2-worker parallel chunk runner (`--workers 2`), multi-level bridges/ramps, tunnel cleanup, and refreshed 16-cell `4096×4096` Downtown Atlanta tile pyramids for both `ligne_claire` and `normal`.
  - Post-P1 `v4` (`dc1c463`): lifted `ligne_claire` cast shadows and sky fill, re-anchored 7 multi-part towers to their tallest `building_part`, filtered 6 occluded low-rise labels, ran the Overture `places` second-source audit (`76` tall buildings corroborated, `max_err = 0.0048 px`), and bumped web cache to `?v=1.6`.
- **In-Progress / Uncommitted `4A` Files:**
  - Modified: `rendering/blender/render_city.py` (added `DEPTH_MIN_M` / `DEPTH_MAX_M`, fixed-range `ShaderNodeMapRange` branch in `_render_depth_pass`, and `include_street_life` flag in `build_full_scene`).
  - Untracked: `rendering/blender/render_depth_calibrated.py`, `rendering/blender/render_vehicle_sprites.py`, `rendering/build_traffic_layer.py`, `rendering/build_vehicle_sprites.py`, `web/sprites/`.
- **Current Blocker:**
  - Running `rendering/build_traffic_layer.py` failed inside Blender 5.3.1 at `rendering/blender/render_city.py:2307`:
    `scene.display_settings.display_device = "None"` raised `TypeError: bpy_struct: item.attr = val: enum "None" not found in ('sRGB', 'Display P3', 'Rec.1886', 'Rec.2020', 'Rec.2100-PQ', 'Rec.2100-HLG')` (logged in `output/tiles/atlanta/_depth/depth_cal_log.json`).
  - Because of this failure, `output/tiles/atlanta/_depth/cam_depth_rg.png` and `output/tiles/atlanta/traffic.json` have not been generated yet, and `output/tiles/atlanta/_depth/tmp_traffic_scene_atlanta.json` remains on disk.

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `dc1c463` | `2026-12-13 12:56 PM` |
| `output/tiles/atlanta/normal/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `e36d730` | `2026-12-13 12:24 PM` |
| `web/sprites/vehicles_sheet.png` & `vehicles_meta.json` | Rendered (`8×16` cells, `48×48` px/cell: 6 cars, bus, streetcar) | Untracked (`4A.1`) | `2026-12-13 1:19 PM` |
| `output/tiles/atlanta/_depth/cam_depth_rg.png` & `traffic.json` | **Missing** (blocked by Blender depth OETF bug) | Pending (`4A.2`) | Failed at `2026-12-13 1:23 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |

---

## 3. Next 3 Concrete Steps
1. Fix linear 16-bit depth color management in `rendering/blender/render_city.py` (`_render_depth_pass`) to use Blender 5.3.1's valid linear settings (`view_transform = "Raw"` / `look = "None"` or linear color-space override).
2. Run `rendering/build_traffic_layer.py` for Downtown Atlanta to generate `output/tiles/atlanta/_depth/cam_depth_rg.png` and `output/tiles/atlanta/traffic.json`, and ensure leftover `output/tiles/atlanta/_depth/tmp_traffic_scene_atlanta.json` is cleaned up.
3. Wire the depth-occluded animated traffic canvas into `web/app.js`, `web/index.html`, and `web/style.css`, bump the web cache (`?v=1.7`), visually verify in the browser, update `docs/STATUS.md` + `docs/ROADMAP.md`, and commit `[4A]`.

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
| `dc1c463` | 2026-12-13 | Post-P1 `v4` | Lighter Ligne-Claire cast shadows, 7 multi-part tower label anchors, 6 occluded low-rises filtered, Overture `places` audit (`?v=1.6`) |
| `e36d730` | 2026-12-13 | Priority 1 (`1A–1C`) | 2-worker parallel chunk runner; refreshed Downtown `ligne_claire` and `normal` tile pyramids (`?v=1.5`) |
| `9ff962f` | 2026-12-13 | Milestone 5 | Multi-level bridges/ramps, underground tunnel filtering, bridge piers, and non-green building palette |
| `db7f8c8` | 2026-12-13 | Milestones 3A–5 | City-agnostic Blender engine, `ligne_claire` v2 Downtown, chunked runner, and interactive web viewer |
| `50d25f1` | 2026-12-12 | Milestone 2 | Planning docs, Stage A GIS engine, and Downtown Atlanta data audit (`atlanta.gpkg`) |
