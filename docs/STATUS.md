# Tiny World — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-13
- **Active Priority:** Priority 2 (Milestone 6)
- **Active Item:** `4A` — Living Motion Web Canvas (Clean Slate — Ready to Start)
- **Last Clean Commit:** `b91b598` (`AGENTS.md` Blender 5.3.1 quirks) / `8b2f784` (crash-recovery rules) / `dc1c463` (last code & render checkpoint)

---

## 1. Current State
- Priority 1 (`1A–1C`) and post-P1 `v4` (`dc1c463`) are complete and verified.
- All uncommitted `4A` WIP from the earlier crashed session was rolled back so `4A` starts cleanly in a fresh thread with zero leftover partial code.

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `dc1c463` | `2026-12-13 12:56 PM` |
| `output/tiles/atlanta/normal/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `e36d730` | `2026-12-13 12:24 PM` |
| `output/tiles/atlanta/_depth/depth_full.png` | Stitched base depth pass | `dc1c463` | `2026-12-13 12:56 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |

---

## 3. Next 3 Concrete Steps (Fresh `4A` Thread)
1. `[4A.1]` Render 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/vehicles_sheet.png` + `vehicles_meta.json`), verify preview, update `docs/STATUS.md`, and commit.
2. `[4A.2]` Run a 2-second Blender 5.3.1 linear-depth API probe (`view_transform = "Raw"` / `look = "None"`), then build & verify calibrated depth (`cam_depth_rg.png`) + `traffic.json`, update `docs/STATUS.md`, and commit.
3. `[4A.3]` Wire depth-occluded animated traffic canvas into `web/` (`app.js`, `index.html`, `style.css`), bump cache (`?v=1.7`), verify in browser, check off `4A` in `docs/ROADMAP.md`, update `docs/STATUS.md`, and commit.

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
| `b91b598` | 2026-12-13 | Docs | Document Blender 5.3.1 API quirks in `AGENTS.md` |
| `8b2f784` | 2026-12-13 | Docs | Crash-recovery rules (`GEMINI.md`, `AGENTS.md`), `docs/STATUS.md`, ignore `.gemini/` |
| `dc1c463` | 2026-12-13 | Post-P1 `v4` | Lighter Ligne-Claire cast shadows, 7 multi-part tower label anchors, 6 occluded low-rises filtered, Overture `places` audit (`?v=1.6`) |
| `e36d730` | 2026-12-13 | Priority 1 (`1A–1C`) | 2-worker parallel chunk runner; refreshed Downtown `ligne_claire` and `normal` tile pyramids (`?v=1.5`) |
| `9ff962f` | 2026-12-13 | Milestone 5 | Multi-level bridges/ramps, underground tunnel filtering, bridge piers, and non-green building palette |
| `db7f8c8` | 2026-12-13 | Milestones 3A–5 | City-agnostic Blender engine, `ligne_claire` v2 Downtown, chunked runner, and interactive web viewer |
| `50d25f1` | 2026-12-12 | Milestone 2 | Planning docs, Stage A GIS engine, and Downtown Atlanta data audit (`atlanta.gpkg`) |
