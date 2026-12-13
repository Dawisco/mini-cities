# Tiny World — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-13
- **Active Priority:** Priority 2 (Milestone 6)
- **Active Item:** `4A.2` — Calibrated Linear Depth Pass & Vector `traffic.json` (Next)
- **Last Clean Commit:** `4A.1` (pending commit below)

---

## 1. Current State
- **`[4A.1]` Complete:** Rendered and verified the 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/vehicles_sheet.png`, `768×384` RGBA PNG, `8×16` cells of `48×48` px, `min_opaque_px=66`, `border_alpha_max=0`) and `web/sprites/vehicles_meta.json` (`18.24s` in Blender 5.3.1; visual preview verified on `#B8B3A6`).
- Priority 1 (`1A–1C`) and post-P1 `v4` (`dc1c463`) remain complete and verified.

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `dc1c463` | `2026-12-13 12:56 PM` |
| `output/tiles/atlanta/normal/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `e36d730` | `2026-12-13 12:24 PM` |
| `output/tiles/atlanta/_depth/depth_full.png` | Stitched base depth pass | `dc1c463` | `2026-12-13 12:56 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |

---

## 3. Next Concrete Steps
1. **`[4A.2]`** Run a 2-second Blender 5.3.1 linear-depth API probe (`view_transform = "Raw"` / `look = "None"`), then build & verify calibrated depth (`output/tiles/atlanta/_depth/cam_depth_rg.png`) + `output/tiles/atlanta/traffic.json`, update `docs/STATUS.md`, and commit.
2. **`[4A.3]`** Wire depth-occluded animated traffic canvas into `web/` (`app.js`, `index.html`, `style.css`), bump cache (`?v=1.7`), verify in browser, check off `4A` in `docs/ROADMAP.md`, update `docs/STATUS.md`, and commit.

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
| `2e77851` | 2026-12-13 | Docs | Reset `4A` WIP to clean slate and updated `docs/STATUS.md` |
| `b91b598` | 2026-12-13 | Docs | Documented Blender 5.3.1 API quirks in `AGENTS.md` |
| `8b2f784` | 2026-12-13 | Docs | Crash-recovery rules (`GEMINI.md`, `AGENTS.md`), `docs/STATUS.md`, ignore `.gemini/` |
| `dc1c463` | 2026-12-13 | Post-P1 `v4` | Lighter Ligne-Claire cast shadows, 7 tower anchors, 6 occluded low-rises filtered, `places` audit (`?v=1.6`) |
| `e36d730` | 2026-12-13 | Priority 1 (`1A–1C`) | 2-worker chunk runner; refreshed Downtown `ligne_claire` and `normal` tile pyramids (`?v=1.5`) |
