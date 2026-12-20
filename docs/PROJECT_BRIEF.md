# Mini Cities — Project Brief

## 1. Vision & Brand (`Mini Cities: <City>`)
**Mini Cities** (`Mini Cities: Atlanta`, later `Mini Cities: Pensacola`, etc.) is a local-first, multi-city illustrated map platform inspired by **Small SF** (`https://smallsf.com/`, created by Ari Dutilh — see `https://smallsf.com/about`). Small SF demonstrates an interactive, 45-degree orthographic illustrated isometric map of San Francisco featuring accurate building geometry, depth-map occlusion for vehicles moving behind buildings, real-world weather/lighting, and simulated/live transit.

Mini Cities adopts that illustrated isometric city experience while replacing Google's restricted 3D Tiles pipeline with **open-licensed GIS data** (**Overture Maps**, OpenStreetMap, Atlanta/Georgia GIS, and USGS 3DEP), **local-first processing**, and a **city-agnostic geographic engine** capable of powering multiple cities.

---

## 2. Core Guiding Principle
> **"The geographic model is the product. The illustrations are interchangeable visual skins."**

- Build the underlying geographic foundation (footprints, heights, `building_part` tiers, elevation, roads, explicit walkways) at **high accuracy**.
- Render the initial visual presentation at **medium detail** ("visual skin" approach) using a **stylized NPR/toon + ink-outline** pipeline rather than plain gray blocks.
- Never let initial visual simplifications limit or discard rich geographic attributes, and never overwrite immutable source data with manual enhancements.
- Keeping the geographic model independent of its visual skin allows us to upgrade styles later (illustrated, realistic, cartoon, watercolor, seasonal) without rebuilding the city dataset.

---

## 3. Target Rollout & Geography

1. **Pilot (Milestone 1)**:
   - **4–8 city blocks around Centennial Olympic Park** in Downtown Atlanta.
   - Purpose: Measure real-world disk size, RAM usage, processing time, missing height/walkway data, and rendering effort before scaling.

2. **City 1 — Downtown Atlanta, Georgia**:
   - Dense urban core, varied building heights, complex street grids, and pedestrian corridors.
   - Initial study area landmarks:
     - Centennial Olympic Park
     - Mercedes-Benz Stadium
     - State Farm Arena
     - Georgia State University downtown campus
     - Peachtree Street corridor
     - Five Points
     - Atlanta City Hall

3. **City 2 — Pensacola, Florida**:
   - Waterfront, downtown, historic neighborhoods, beaches, and flatter coastal terrain.
   - Built using the exact same reusable geographic engine via a separate city configuration (`projects/pensacola/`).

4. **Far-Future Horizon (Not a Current Goal)**:
   - A geography-based game was discussed early on, but **the future game is explicitly shelved for now and is NOT a current focus or design driver**.
   - **100% current focus**: Clean geographic data → charming illustrated isometric renders → smooth interactive pan/zoom web maps for Downtown Atlanta and Pensacola.

---

## 4. Visual, Scope & Distribution Strategy
- **Visual Style & User-Facing Style Switcher**: Isometric illustrated (45-degree orthographic style inspired by Small SF) as the default style, with a **user-facing Style Switcher** built into the web viewer so visitors can switch between curated map styles from a list of options (starting with Style #1: Isometric Illustrated, then adding additional styles without rebuilding the underlying map data).
- **Style Reference Collection**: Save visual style screenshots (palettes, lighting, ink/line weights, watercolor/night themes) in `docs/import/style_refs/` to directly guide each Blender style preset in Milestone 3+.
- **Initial Visual Detail**: Medium detail (accurate footprints, building heights/tiers, major roads/streets, simplified trees/parks, recognizable landmarks) over a high-accuracy geographic model.
- **Pedestrian & Street Priority**: Capture all *explicitly mapped* roads, sidewalks, plazas, trails, stairs, tunnels, and rail lines cleanly into separate layers; defer algorithmic sidewalk inference unless needed later.
- **Environments & Access**:
  - **Development**: Private and local-only on the laptop while iterating on data, geometry, and styles.
  - **Public Release (Later)**: Public static interactive web map (tiled image pyramid + clickable-building JSON overlay) hosted on **Cloudflare Pages** with cached map tiles served from **Cloudflare R2** (with full ODbL/CDLA/GIS attribution).
- **Budget Target**: **\$0** in additional hardware, software licenses, or recurring cloud/subscription costs during development.

---

## 5. Collaboration & Working Style
- **Role Split**: You own the creative direction, geographic priorities, and visual review. Antigravity writes, runs, and debugs the scripts, manages the data schemas, and keeps documentation updated.
- **No Prior Tool Mastery Needed**: You do not need to learn Python, QGIS, Blender, or GIS upfront. Antigravity handles the technical steps and generates a **browser-based HTML map inspector** (`output/previews/pilot_inspector.html`) so you can zoom, toggle layers, and click buildings in your normal web browser without installing QGIS on Day 1.
- **Pace & Verification**:
  - One step at a time—no giant checklists.
  - Plain English explanations before introducing any tool or script.
  - Verify each stage on real local output before moving to the next.
  - Keep large geographic files on disk; keep project decisions and progress documented in `docs/` so context is never lost across sessions.
