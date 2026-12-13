# Tiny World — Live Status & Crash-Recovery Checkpoint
<!-- Keep strictly under 120 lines; overwrite stale details instead of appending. -->

- **Last Updated:** 2026-12-13
- **Active Priority:** Priority 2 (Milestone 6)
- **Active Item:** `2A.3` — Living Motion Web Canvas Overlay (Next)
- **Last Clean Commit:** `9317c46` (formerly labeled `4A.2`, now `2A.2` after sequential renumbering)

---

## 1. Current State
- **`[2A.1]` Complete (`01f2eba`):** Rendered & verified 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/vehicles_sheet.png`, `768×384` RGBA PNG, `8×16` cells) + `vehicles_meta.json`.
- **`[2A.2]` Complete (`9317c46`):** Fixed Blender 5.3.1 linear 16-bit depth (`view_transform = "Raw"`, `look = "None"`), rendered `cam_depth_rg.png` (`1024×1024` RG16), and generated `traffic.json` (`292` lanes: `154` motorway, `136` arterial, `2` tram; `77.2%` visible / `22.8%` occluded, median depth diff `-0.721 m`).

---

## 2. Gitignored Asset Ledger
| Asset / Path | Status on Disk | Matches Commit | Verified Timestamp / Details |
| --- | --- | --- | --- |
| `output/tiles/atlanta/ligne_claire/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `dc1c463` | `2026-12-13 12:56 PM` |
| `output/tiles/atlanta/normal/` | Baked & stitched (`4096×4096`, `341` PNGs, `z=0..4`) | `e36d730` | `2026-12-13 12:24 PM` |
| `output/tiles/atlanta/_depth/depth_full.png` | Stitched base depth pass | `dc1c463` | `2026-12-13 12:56 PM` |
| `output/tiles/atlanta/_depth/cam_depth_rg.png` & `traffic.json` | Calibrated RG16 depth (`1024×1024`) + `292` lanes | `9317c46` | `2026-12-13 2:29 PM` |
| `data/processed/atlanta.gpkg` & `atlanta_dem.tif` | Built & audited (`21.141 MB` / `3.064 MB`) | `50d25f1` | Milestone 2 complete |

---

## 3. Next Concrete Steps
1. **`[2A.3]`** Wire the depth-occluded animated traffic canvas overlay into `web/app.js`, `web/index.html`, and `web/style.css` (using `traffic.json`, `cam_depth_rg.png`, and `web/sprites/vehicles_sheet.png`), bump cache (`?v=1.7`), verify in browser, check off `2A.3` / `2A` in `docs/ROADMAP.md`, update `docs/STATUS.md`, and commit.

---

## 4. Milestone Checkpoint Log
| Commit | Date | Milestone / Sub-Item | Summary |
| --- | --- | --- | --- |
| `9317c46` | 2026-12-13 | `2A.2` *(was `4A.2`)* | Calibrated linear depth pass (`cam_depth_rg.png`) and vector `traffic.json` (`292` lanes) |
| `01f2eba` | 2026-12-13 | `2A.1` *(was `4A.1`)* | 16-angle Ligne-Claire vehicle sprite sheet (`web/sprites/`) |
| `2e77851` | 2026-12-13 | Docs | Reset WIP to clean slate and initialized `docs/STATUS.md` |
| `b91b598` | 2026-12-13 | Docs | Documented Blender 5.3.1 API quirks in `AGENTS.md` |
| `8b2f784` | 2026-12-13 | Docs | Crash-recovery rules (`GEMINI.md`, `AGENTS.md`), `docs/STATUS.md`, ignore `.gemini/` |
| `dc1c463` | 2026-12-13 | Post-P1 `v4` (`1B`) | Lighter Ligne-Claire cast shadows, 7 tower anchors, 6 occluded low-rises filtered, `places` audit (`?v=1.6`) |
| `e36d730` | 2026-12-13 | Priority 1 (`1A–1C`) | 2-worker chunk runner; refreshed Downtown `ligne_claire` and `normal` tile pyramids (`?v=1.5`) |
