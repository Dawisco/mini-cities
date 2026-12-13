# Tiny World — Project Rules & Context

## 1. Authoritative Project Docs
Always read these before designing or editing code in `Tiny World`:
- `docs/PROJECT_BRIEF.md` — Vision (Small SF-inspired Atlanta & Pensacola maps), core principles, and collaboration style.
- `docs/ARCHITECTURE.md` — 5-layer separation, hardware budgets, staged software stack, movement network classes, and folder layout.
- `docs/DATA_SOURCES.md` — Overture Maps primary backbone, licensing rules (CDLA Permissive 2.0 & ODbL), acquisition matrix, and Georgia/Atlanta/Federal GIS portals.
- `docs/DECISIONS.md` — Settled choices, explicitly deferred tech ("do not build yet"), and rejected approaches.
- `docs/ROADMAP.md` — Milestone 0 through Milestone 5 plan.
- `docs/STYLE_GUIDE.md` — Concrete Blender Eevee preset specs (`normal`, `night`, `cyber`) and `styles.json` manifest.

## 2. Core Principles & Guardrails
- **Map-Only Current Focus**: Focus 100% on illustrated interactive maps (Downtown Atlanta → Pensacola). The far-future game idea is explicitly shelved and must NOT drive current architecture, geometry, or sidewalk-graph complexity.
- **Geography-First ("Model = Product, Visuals = Skin")**: Preserve high-accuracy footprints, heights, `building_part` tiers, terrain, and explicitly mapped road/walkway/rail layers even when rendering at medium visual detail.
- **Overture-First, Immutable Sources**: Prefer bounding-box queries from **Overture Maps** (`overturemaps`) + USGS 3DEP + Atlanta GIS before heavy statewide downloads. Never overwrite raw downloads in `data/original/`; write processed outputs to `data/processed/` and log URL, date, and license in `data/metadata/`.
- **Explicit Walkways First**: Capture all explicitly mapped sidewalks/paths/trails/stairs/rail cleanly (`source_confirmed`). Defer algorithmic sidewalk inference.
- **Browser QA Before QGIS**: Generate an interactive local HTML map inspector (`output/previews/pilot_inspector.html`) for Milestone 1 visual review instead of requiring QGIS upfront.
- **City-Agnostic Engine**: Put reusable acquisition/processing/validation/export logic in `engine/` and city-specific boundaries/configs in `projects/<city>/` (`downtown_atlanta`, `pensacola`).
- **Stylized Blender + Locked-Camera Styles + Depth Pass (Stage B)**: When building Milestone 3 Blender scenes, follow `docs/STYLE_GUIDE.md` (`normal`, `night`, `cyber`) using stylized NPR/toon + ink outlines (avoid plain gray blocks), keep every style preset (`rendering/styles/<style_id>/`, guided by `docs/import/style_refs/`) locked to the **exact same 45° orthographic camera**, render into `output/tiles/<style_id>/`, and export a shared depth-map pass (`output/tiles/_depth/`).
- **No Unlicensed Scraping / AI Hallucination**: Never pull Google Photorealistic 3D Tiles (including via Blosm's Google 3D mode) and never let AI invent missing streets or buildings.
- **Respect Deferred Scope**: Do NOT introduce PostgreSQL/PostGIS, Docker, FastAPI, complex GIS tile servers, high-res LiDAR/aerials, AI image-gen stacks, or game-engine plumbing before the current milestone is verified.

## 3. Workstation & Environment Constraints (`Ether`)
- **OS & Shell**: Windows; no `node`, `npm`, or `npx` installed. Use PowerShell/curl for shell/HTTP tasks and execute all Tiny World Python code using the isolated project venv (`Tiny World\.venv\Scripts\python.exe` with `BypassSandbox: true`). Keep `requirements.in` (direct dependencies) and `requirements.txt` (pinned `.venv` `pip freeze`) in sync whenever adding packages.
- **Hardware Budgets**:
  - CPU (i7-13700H): Limit parallel GIS workers to **4–6**.
  - RAM (64 GB): Target **16–24 GB** max per processing job.
  - GPU (RTX 4060 Laptop 8 GB): Reserve for Stage B Blender Eevee rendering (target **≤ 6 GB VRAM**); keep Intel Iris Xe as desktop display adapter.
  - Storage (~910 GB free SSD): Keep project data under **100–150 GB** initially and preserve **250–300 GB+ free**.
- **Hosting & Assets (Stage C)**: Public hosting runs exclusively on **Cloudflare Pages** (zero-Node.js static Leaflet/OpenSeadragon viewer with a `styles.json`-driven **Style Switcher**) + **Cloudflare R2** (cached per-style `output/tiles/<style_id>/{z}/{x}/{y}` tiles). Exported raster images must be genuine `.png` or `.jpg` (never disguised WebP).

## 4. User Collaboration Protocol
- **Guided, Plain-English Workflow**: Work one step at a time, explain what each tool/script does in plain English before running it, write and debug all scripts for the user, use browser HTML previews for easy visual inspection, verify each stage before advancing, and update `docs/` after major milestones.
