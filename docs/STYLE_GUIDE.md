# Mini Cities — Visual Style Guide (Blender Eevee Presets)

## 1. Reference Policy & Originality
- The three images in `docs/import/style_refs/` (`normal-1.webp`, `night-1.webp`, `cyber-1.webp`) are **private visual inspiration only**. They are watermarked stock references and must **never** be published, traced, or redistributed.
- All Mini Cities map tiles are **100% original procedural renders** generated in Blender Eevee on our own open-licensed GIS geometry (Overture Maps, OpenStreetMap, Atlanta GIS, USGS 3DEP).

---

## 2. Shared Locked-Camera & Geometry Contract
Every style renders the **exact same 3D city scene** from the **exact same locked 45° orthographic camera rig** so switching styles in the web viewer keeps zoom, pan, building outlines, and clickable overlays locked 1:1.

- **Shared Geometry**: Building footprints, `building_part` tower tiers, roof parapets & rooftop mechanical boxes, road hierarchies, sidewalks/plazas, parks/trees, and water bodies.
- **Shared Depth Pass**: Export one matching depth-map pyramid (`output/tiles/_depth/{z}/{x}/{y}.png`) per city/camera rig via the Blender compositor.
- **GIS Attributes Required from Stage A**:
  - **Road hierarchy/class** (arterial/major avenue vs. local street vs. pedestrian walkway/plaza) — drives lane dashes in `normal`, streetlamp spacing in `night`, and pink avenues vs. cyan circuit traces in `cyber`.
  - **Building height / floor count / `building_part`** — drives window-grid row counts and stepped skyscraper tiers.
  - **Parks & greenery** — drives low-poly faceted trees and plaza greenery.
  - **Water bodies** — drives matte/stylized water in `normal` and dark reflective water in `night`/`cyber` (critical for Pensacola).

---

## 3. Initial Style Presets (`rendering/styles/<style_id>/`)

### Style 1 — `normal` *(Day / Warm Architectural Isometric — Default, Build First in Milestone 3)*
- **Inspiration**: `docs/import/style_refs/normal-1.webp`
- **Mood & Lighting**: Bright, warm daytime isometric illustration; crisp directional sunlight casting clean soft-edged shadows; subtle Freestyle / Line Art ink outlines on building edges and roof parapets so geometry reads as crisp editorial artwork rather than flat gray blocks.
- **Building Palette & Shaders**:
  - Warm pastel/terracotta/ochre/sand/cream/muted-brick facade palette assigned by building footprint or parcel ID, paired with light-gray/cream flat rooftops and contrasting dark-trim cornices/parapets.
  - Procedural window grids (dark-tinted recessed glass + mullions scaled to floor height), plus simple rooftop HVAC/penthouse boxes.
- **Ground, Roads & Parks**:
  - Light concrete sidewalks and crosswalk zebra stripes.
  - Medium-gray asphalt roadways with crisp white dashed lane markings.
  - Low-poly faceted green trees (varied warm-olive and bright-leaf greens) scattered cleanly in parks and along streetscapes.

---

### Style 2 — `night` *(Warm-Lit Midnight City)*
- **Inspiration**: `docs/import/style_refs/night-1.webp`
- **Mood & Lighting**: Deep midnight navy/indigo ambient world lighting with warm golden street-level illumination and gentle Eevee Bloom/Glare.
- **Building Palette & Shaders**:
  - Dark slate, charcoal, and deep indigo-violet facades with subtle cool sky rim light.
  - Procedural emissive window grids mixing **warm golden/amber** residential/retail floors and **cool cyan/white** office floors (randomized per window bay for organic life).
  - Subtle **coral, warm-orange, cyan, and magenta** rooftop/spire/crown accent glows on tall Downtown Atlanta towers.
- **Ground, Roads & Water**:
  - Warm **amber/golden streetlamp glow** (`Point` / `Area` lights or emissive road-edge strips) pooling warmly across streets, intersections, and sidewalks.
  - **Reflective dark navy water** mirroring tower lights and bridges (especially impactful for Pensacola's waterfront and bay).

---

### Style 3 — `cyber` *(Neon Circuit Metropolis)*
- **Inspiration**: `docs/import/style_refs/cyber-1.webp`
- **Mood & Lighting**: High-contrast dark sci-fi isometric grid with obsidian surfaces, electric neon edge highlights, and strong Eevee Bloom/Glare.
- **Building Palette & Shaders**:
  - Matte obsidian / dark midnight-navy facades and rooftops.
  - **Electric cyan and hot magenta rim-lit building edges** (procedural bevel/ambient-occlusion edge mask or glowing Line Art strokes).
  - Procedural **dotted emissive window matrices** (cyan, ice-white, and coral/pink accents) plus glowing rooftop antennas, beacons, and data-grid trims.
- **Ground, Roads & Sidewalks**:
  - **Hot magenta/pink glowing arterial & major avenues** radiating soft neon bounce light onto lower building facades.
  - **Electric cyan and pink circuit-board traces** procedurally mapped along local streets, alleys, and sidewalk corridors.

---

## 4. Web Viewer Manifest (`output/tiles/styles.json`)
The Stage C static web viewer reads `output/tiles/styles.json` to populate the **Style Switcher** UI and swap tile layers seamlessly in place:

```json
{
  "defaultStyle": "normal",
  "styles": [
    {
      "id": "normal",
      "label": "Daylight",
      "description": "Warm architectural isometric illustration",
      "tilePath": "normal/{z}/{x}/{y}.png"
    },
    {
      "id": "night",
      "label": "Night",
      "description": "Warm streetlamps and illuminated skyline",
      "tilePath": "night/{z}/{x}/{y}.png"
    },
    {
      "id": "cyber",
      "label": "Cyber",
      "description": "Neon circuit metropolis",
      "tilePath": "cyber/{z}/{x}/{y}.png"
    }
  ]
}
```
