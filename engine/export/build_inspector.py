"""Export a self-contained browser HTML map inspector and genuine PNG overview."""

from __future__ import annotations

import html
import json
from pathlib import Path

import geopandas as gpd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
import numpy as np
import pyogrio

from engine import compute_bboxes, load_config, resolve_path

DISPLAY_FIELDS = [
    "id",
    "primary_name",
    "primary_category",
    "subtype",
    "class",
    "network_group",
    "height",
    "effective_height_m",
    "height_source",
    "num_floors",
    "roof_shape",
    "source_dataset",
    "boundary_type",
    "_source",
    "_license",
]


def _read_gpkg_layers(gpkg_path: Path) -> dict[str, gpd.GeoDataFrame]:
    """Read all non-empty layers present in the GeoPackage."""
    available = [row[0] for row in pyogrio.list_layers(gpkg_path)]
    layers: dict[str, gpd.GeoDataFrame] = {}
    for name in available:
        gdf = gpd.read_file(gpkg_path, layer=name)
        if len(gdf) > 0:
            layers[name] = gdf
    return layers


def _gdf_to_compact_geojson(gdf: gpd.GeoDataFrame) -> dict:
    """Serialize a GeoDataFrame to compact GeoJSON keeping only essential inspection fields."""
    if gdf is None or len(gdf) == 0:
        return {"type": "FeatureCollection", "features": []}

    keep = [c for c in DISPLAY_FIELDS if c in gdf.columns]
    sub = gdf[keep + [gdf.geometry.name]].copy()
    raw = json.loads(sub.to_json(drop_id=True))
    # Strip null properties to keep embedded HTML payload small
    for feat in raw.get("features", []):
        props = feat.get("properties") or {}
        feat["properties"] = {k: v for k, v in props.items() if v is not None and v != ""}
    return raw


def export_png_overview(cfg: dict, layers: dict[str, gpd.GeoDataFrame], benchmark: dict) -> Path:
    """Render an undistorted metric (UTM) PNG overview of all pilot layers."""
    out_png = resolve_path(cfg["outputs"]["preview_png"])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    crs_metric = cfg["crs_metric"]

    def _proj(name: str) -> gpd.GeoDataFrame | None:
        gdf = layers.get(name)
        return gdf.to_crs(crs_metric) if (gdf is not None and len(gdf) > 0) else None

    fig, ax = plt.subplots(figsize=(12, 9.5), dpi=200)
    fig.patch.set_facecolor("#f7f5f0")
    ax.set_facecolor("#f3efe6")

    parks = _proj("parks_land")
    if parks is not None:
        parks.plot(ax=ax, facecolor="#cfe5c4", edgecolor="#9bc28c", linewidth=0.6, zorder=1)

    water = _proj("water")
    if water is not None:
        water.plot(ax=ax, facecolor="#aad3df", edgecolor="#77b3c4", linewidth=0.7, zorder=2)

    roads = _proj("roads")
    if roads is not None:
        major = roads[roads["network_group"] == "road_major"]
        other = roads[roads["network_group"] != "road_major"]
        if len(other) > 0:
            other.plot(ax=ax, color="#b8b4aa", linewidth=1.2, zorder=3)
        if len(major) > 0:
            major.plot(ax=ax, color="#5f6368", linewidth=2.6, zorder=4)

    ped = _proj("pedestrian")
    if ped is not None:
        ped.plot(ax=ax, color="#1b9e77", linewidth=0.9, linestyle="--", alpha=0.85, zorder=5)

    rail = _proj("rail")
    if rail is not None:
        rail.plot(ax=ax, color="#d95f02", linewidth=1.8, zorder=6)

    bldg = _proj("buildings")
    if bldg is not None:
        h = bldg["height"] if "height" in bldg.columns else None
        has_h = h.notna() if h is not None else np.zeros(len(bldg), dtype=bool)
        no_h = bldg[~has_h]
        low = bldg[has_h & (h < 25)]
        mid = bldg[has_h & (h >= 25) & (h < 60)]
        tall = bldg[has_h & (h >= 60)]
        if len(no_h) > 0:
            no_h.plot(ax=ax, facecolor="#9aa5b1", edgecolor="#52606d", linewidth=0.5, zorder=7)
        if len(low) > 0:
            low.plot(ax=ax, facecolor="#e5b887", edgecolor="#8c5a2b", linewidth=0.55, zorder=8)
        if len(mid) > 0:
            mid.plot(ax=ax, facecolor="#e67e22", edgecolor="#7e3f09", linewidth=0.6, zorder=9)
        if len(tall) > 0:
            tall.plot(ax=ax, facecolor="#c0392b", edgecolor="#641e16", linewidth=0.7, zorder=10)

    boundary = _proj("pilot_boundary")
    if boundary is not None:
        core_b = boundary[boundary["boundary_type"] == "core_pilot"]
        if len(core_b) > 0:
            core_b.boundary.plot(ax=ax, color="#1f3a93", linewidth=1.6, linestyle="--", zorder=11)
            minx, miny, maxx, maxy = core_b.total_bounds
            span_m = max(maxx - minx, maxy - miny)
            pad = 120 if span_m > 1500 else 75
            ax.set_xlim(minx - pad, maxx + pad)
            ax.set_ylim(miny - pad, maxy + pad)

    ax.set_aspect("equal")
    ax.set_axis_off()

    bc = benchmark["buildings_coverage"]
    dem = benchmark["dem"]
    subtitle = cfg.get("description") or cfg["project_id"]
    rail_label = cfg.get("rail_label", "Rail / Transit")
    ax.set_title(
        f"Mini Cities — {cfg.get('city', 'City Study Area')} ({subtitle})\n"
        f"{bc['total']} buildings ({bc['with_height_pct']}% w/ height) · "
        f"{benchmark['layers'].get('roads', 0)} road segs · "
        f"{benchmark['layers'].get('pedestrian', 0)} walkways · "
        f"Elev {dem['min_m']}–{dem['max_m']} m",
        fontsize=12,
        fontweight="bold",
        color="#222222",
        pad=12,
    )

    legend_handles = [
        Patch(facecolor="#c0392b", edgecolor="#641e16", label="Tall buildings (≥60m)"),
        Patch(facecolor="#e67e22", edgecolor="#7e3f09", label="Mid-rise (25–60m)"),
        Patch(facecolor="#e5b887", edgecolor="#8c5a2b", label="Low-rise (<25m)"),
        Patch(facecolor="#9aa5b1", edgecolor="#52606d", label="Building (height missing)"),
        Patch(facecolor="#cfe5c4", edgecolor="#9bc28c", label="Parks & plazas"),
        Line2D([0], [0], color="#5f6368", lw=2.5, label="Major roads"),
        Line2D([0], [0], color="#b8b4aa", lw=1.3, label="Local & access roads"),
        Line2D([0], [0], color="#1b9e77", lw=1.1, ls="--", label="Explicit walkways & stairs"),
        Line2D([0], [0], color="#d95f02", lw=2.0, label=rail_label),
        Line2D([0], [0], color="#1f3a93", lw=1.6, ls="--", label="Core pilot boundary"),
    ]
    leg = ax.legend(
        handles=legend_handles,
        loc="lower left",
        frameon=True,
        facecolor="white",
        framealpha=0.94,
        fontsize=8.5,
        ncol=2,
    )
    leg.set_zorder(100)
    fig.text(
        0.99,
        0.01,
        "Sources: Overture Maps (ODbL / CDLA Permissive 2.0), USGS 3DEP (Public Domain)",
        ha="right",
        fontsize=7.5,
        color="#555555",
    )
    fig.tight_layout()
    fig.savefig(out_png, format="png", dpi=200)
    plt.close(fig)
    print(f"Exported PNG overview -> {out_png.name}")
    return out_png


def export_html_inspector(cfg: dict, layers: dict[str, gpd.GeoDataFrame], benchmark: dict) -> Path:
    """Export a self-contained Leaflet HTML inspector opening cleanly via file://."""
    out_html = resolve_path(cfg["outputs"]["inspector_html"])
    out_html.parent.mkdir(parents=True, exist_ok=True)
    core_bbox, _ = compute_bboxes(cfg)
    center_lat = (core_bbox[1] + core_bbox[3]) / 2.0
    center_lon = (core_bbox[0] + core_bbox[2]) / 2.0

    layer_names = [
        "pilot_boundary",
        "parks_land",
        "water",
        "roads",
        "pedestrian",
        "rail",
        "buildings",
        "building_parts",
        "places",
    ]
    geojson_bundle = {
        name: _gdf_to_compact_geojson(layers.get(name))
        for name in layer_names
    }

    bc = benchmark["buildings_coverage"]
    dem = benchmark["dem"]
    sizes = benchmark["disk_sizes_mb"]
    title = html.escape(f"Mini Cities Inspector — {cfg.get('city', cfg['project_id'])}")
    rail_label_html = html.escape(cfg.get("rail_label", "Rail / Transit"))
    rail_label_js = json.dumps(cfg.get("rail_label", "Rail / Transit"))

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title}</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css" />
  <style>
    * {{ box-sizing: border-box; }}
    html, body, #map {{ margin: 0; padding: 0; width: 100%; height: 100%; background: #f3efe6; font-family: system-ui, -apple-system, Segoe UI, sans-serif; }}
    .info-panel {{
      position: fixed; top: 12px; left: 12px; z-index: 1000;
      width: 310px; max-height: calc(100vh - 24px); overflow-y: auto;
      background: rgba(255, 255, 255, 0.95); border-radius: 10px;
      padding: 12px 14px; box-shadow: 0 4px 18px rgba(0,0,0,0.18);
      font-size: 12.5px; color: #1f2933; line-height: 1.45;
    }}
    .info-panel h2 {{ margin: 0 0 4px 0; font-size: 15px; }}
    .info-panel .sub {{ color: #52606d; font-size: 11.5px; margin-bottom: 8px; }}
    .stat-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 6px; margin: 8px 0; }}
    .stat {{ background: #f4f6f8; border-radius: 6px; padding: 6px 8px; }}
    .stat strong {{ display: block; font-size: 13.5px; color: #102a43; }}
    .legend-item {{ display: flex; align-items: center; gap: 7px; margin: 3px 0; font-size: 11.5px; }}
    .swatch {{ width: 13px; height: 13px; border-radius: 3px; flex-shrink: 0; border: 1px solid rgba(0,0,0,0.25); }}
    .line-swatch {{ width: 16px; height: 3px; flex-shrink: 0; }}
    .attr-note {{ margin-top: 8px; padding-top: 6px; border-top: 1px solid #e4e7eb; font-size: 10.5px; color: #616e7c; }}
    .leaflet-popup-content {{ font-size: 12px; line-height: 1.45; max-width: 280px; }}
    .popup-title {{ font-weight: 700; font-size: 13px; margin-bottom: 4px; color: #102a43; }}
    .popup-table {{ width: 100%; border-collapse: collapse; }}
    .popup-table td {{ padding: 2px 4px; border-bottom: 1px solid #f0f4f8; vertical-align: top; }}
    .popup-table td:first-child {{ color: #616e7c; white-space: nowrap; }}
  </style>
</head>
<body>
  <div id="map"></div>
  <div class="info-panel">
    <h2>Mini Cities — Map Inspector</h2>
    <div class="sub">{html.escape(cfg.get('city', ''))}: {html.escape(cfg.get('description', cfg['project_id']))}</div>
    <div class="stat-grid">
      <div class="stat"><strong>{bc['total']}</strong>Buildings ({bc['with_height_pct']}% w/ height)</div>
      <div class="stat"><strong>{benchmark['layers'].get('building_parts', 0)}</strong>Building Parts (3D tiers)</div>
      <div class="stat"><strong>{benchmark['layers'].get('roads', 0)}</strong>Road Segments</div>
      <div class="stat"><strong>{benchmark['layers'].get('pedestrian', 0)}</strong>Walkways &amp; Stairs</div>
      <div class="stat"><strong>{dem['min_m']}–{dem['max_m']} m</strong>Elevation ({dem['min_ft']}–{dem['max_ft']} ft)</div>
      <div class="stat"><strong>{sizes['gpkg_mb']} MB</strong>GeoPackage ({sizes['original_downloads_mb']} MB raw)</div>
    </div>
    <div><strong>Building Height Key</strong></div>
    <div class="legend-item"><span class="swatch" style="background:#c0392b;"></span> Tall (&ge;60 m / &ge;200 ft)</div>
    <div class="legend-item"><span class="swatch" style="background:#e67e22;"></span> Mid-rise (25–60 m)</div>
    <div class="legend-item"><span class="swatch" style="background:#e5b887;"></span> Low-rise (&lt;25 m)</div>
    <div class="legend-item"><span class="swatch" style="background:#7f8fa6;"></span> Height missing in Overture</div>
    <div style="margin-top:6px;"><strong>Networks &amp; Land</strong></div>
    <div class="legend-item"><span class="line-swatch" style="background:#2f3640;"></span> Major roads</div>
    <div class="legend-item"><span class="line-swatch" style="background:#95a5a6;"></span> Local / service streets</div>
    <div class="legend-item"><span class="line-swatch" style="background:#16a085;"></span> Explicit sidewalks, paths, stairs</div>
    <div class="legend-item"><span class="line-swatch" style="background:#e65100;"></span> {rail_label_html}</div>
    <div class="legend-item"><span class="swatch" style="background:#a3d977;"></span> Parks &amp; plazas</div>
    <div class="attr-note">
      Click any building, street, walkway, or landmark for details. Toggle layers in the top-right menu.<br/>
      Data: Overture Maps (ODbL / CDLA Permissive 2.0), USGS 3DEP (Public Domain).
    </div>
  </div>

  <script src="https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js"></script>
  <script>
    const DATA = {json.dumps(geojson_bundle, separators=(",", ":"))};
    const map = L.map("map", {{ zoomControl: false }}).setView([{center_lat}, {center_lon}], 16);
    L.control.zoom({{ position: "bottomright" }}).addTo(map);

    const lightCanvas = L.layerGroup().addTo(map);
    const darkCanvas = L.layerGroup();
    const usgsTopo = L.tileLayer("https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{{z}}/{{y}}/{{x}}", {{
      attribution: "USGS The National Map (Public Domain)", maxZoom: 16
    }});

    map.on("baselayerchange", e => {{
      const el = document.getElementById("map");
      if (e.name === "Clean Dark Canvas") {{
        el.style.background = "#0e1526";
      }} else {{
        el.style.background = "#f3efe6";
      }}
    }});

    function esc(v) {{
      return String(v).replace(/[&<>"']/g, s => ({{ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }}[s]));
    }}

    function bindPopup(title, feature, layer) {{
      const p = feature.properties || {{}};
      let rows = "";
      if (p.height !== undefined) {{
        const ft = (Number(p.height) * 3.28084).toFixed(0);
        rows += `<tr><td>height</td><td>${{Number(p.height).toFixed(1)}} m (${{ft}} ft)</td></tr>`;
      }}
      for (const [k, v] of Object.entries(p)) {{
        if (k === "height" || k === "primary_name") continue;
        rows += `<tr><td>${{esc(k)}}</td><td>${{esc(v)}}</td></tr>`;
      }}
      const heading = p.primary_name ? esc(p.primary_name) : esc(title);
      layer.bindPopup(`<div class="popup-title">${{heading}}</div><table class="popup-table">${{rows}}</table>`);
    }}

    function buildingColor(h) {{
      if (h === undefined || h === null || h === "") return "#7f8fa6";
      const n = Number(h);
      if (n >= 60) return "#c0392b";
      if (n >= 25) return "#e67e22";
      return "#e5b887";
    }}

    const parksLayer = L.geoJSON(DATA.parks_land, {{
      style: {{ color: "#588157", weight: 1, fillColor: "#a3d977", fillOpacity: 0.45 }},
      onEachFeature: (f, l) => bindPopup("Park / Green Space", f, l)
    }}).addTo(map);

    const waterLayer = L.geoJSON(DATA.water, {{
      style: {{ color: "#2980b9", weight: 1, fillColor: "#74b9ff", fillOpacity: 0.55 }},
      onEachFeature: (f, l) => bindPopup("Water", f, l)
    }}).addTo(map);

    const roadsLayer = L.geoJSON(DATA.roads, {{
      style: f => {{
        const ng = (f.properties || {{}}).network_group;
        if (ng === "road_major") return {{ color: "#2f3640", weight: 4.0, opacity: 0.9 }};
        if (ng === "access") return {{ color: "#b2bec3", weight: 1.5, opacity: 0.85 }};
        return {{ color: "#636e72", weight: 2.3, opacity: 0.85 }};
      }},
      onEachFeature: (f, l) => bindPopup("Road Segment", f, l)
    }}).addTo(map);

    const pedLayer = L.geoJSON(DATA.pedestrian, {{
      style: {{ color: "#16a085", weight: 1.8, dashArray: "4 3", opacity: 0.9 }},
      onEachFeature: (f, l) => bindPopup("Walkway / Pedestrian", f, l)
    }}).addTo(map);

    const RAIL_LABEL = {rail_label_js};
    const railLayer = L.geoJSON(DATA.rail, {{
      style: {{ color: "#e65100", weight: 3.0, opacity: 0.95 }},
      onEachFeature: (f, l) => bindPopup(RAIL_LABEL, f, l)
    }}).addTo(map);

    const buildingsLayer = L.geoJSON(DATA.buildings, {{
      style: f => ({{
        color: "#2d3436",
        weight: 1.0,
        fillColor: buildingColor((f.properties || {{}}).height),
        fillOpacity: 0.78
      }}),
      onEachFeature: (f, l) => bindPopup("Building", f, l)
    }}).addTo(map);

    const partsLayer = L.geoJSON(DATA.building_parts, {{
      style: f => ({{
        color: "#8e44ad",
        weight: 0.9,
        fillColor: buildingColor((f.properties || {{}}).height),
        fillOpacity: 0.45
      }}),
      onEachFeature: (f, l) => bindPopup("Building Part (3D Tier)", f, l)
    }});

    const placesLayer = L.geoJSON(DATA.places, {{
      pointToLayer: (f, latlng) => L.circleMarker(latlng, {{
        radius: 4.5, color: "#1e3799", weight: 1.2, fillColor: "#4a69bd", fillOpacity: 0.85
      }}),
      onEachFeature: (f, l) => bindPopup("Place / Landmark", f, l)
    }});

    const boundaryLayer = L.geoJSON(DATA.pilot_boundary, {{
      style: f => ({{
        color: (f.properties || {{}}).boundary_type === "core_pilot" ? "#1f3a93" : "#7f8c8d",
        weight: 2,
        dashArray: "6 5",
        fill: false
      }}),
      interactive: false
    }}).addTo(map);

    L.control.layers(
      {{
        "Clean Light Canvas": lightCanvas,
        "Clean Dark Canvas": darkCanvas,
        "USGS Topo (No API Key)": usgsTopo
      }},
      {{
        "Buildings": buildingsLayer,
        "Building Parts (3D Tiers)": partsLayer,
        "Roads": roadsLayer,
        "Walkways & Stairs": pedLayer,
        [RAIL_LABEL]: railLayer,
        "Parks & Plazas": parksLayer,
        "Water": waterLayer,
        "Places / Landmarks": placesLayer,
        "Pilot Boundary": boundaryLayer
      }},
      {{ collapsed: false, position: "topright" }}
    ).addTo(map);
  </script>
</body>
</html>
"""
    out_html.write_text(html_doc, encoding="utf-8")
    print(f"Exported HTML inspector -> {out_html.name} ({round(out_html.stat().st_size / 1024, 1)} KB)")
    return out_html


def run_export(cfg: dict, benchmark: dict | None = None) -> tuple[Path, Path]:
    """Generate both the interactive HTML inspector and PNG overview."""
    gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
    if benchmark is None:
        report_path = resolve_path(cfg["outputs"]["report_json"])
        benchmark = json.loads(report_path.read_text(encoding="utf-8"))
    layers = _read_gpkg_layers(gpkg_path)
    out_html = export_html_inspector(cfg, layers, benchmark)
    out_png = export_png_overview(cfg, layers, benchmark)
    return out_html, out_png


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Export HTML inspector & PNG overview")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    args = parser.parse_args()
    run_export(load_config(args.config))
