"""Export airfield pavement and markings (runways, taxiways, aprons) from Overture infrastructure.

Buffers Overture `infrastructure` lines (runway, taxiway, taxilane) into pavement polygons using
explicit width tags when available, merges polygon pavement features (apron, helipad, taxiway
polygons; airport property boundaries excluded), and generates continuous-runway dashed centerline
markings. Trees and the NDVI-based ground-surface fallback are excluded from airfield surfaces,
preventing grass/trees from rendering on top of concrete.
"""

from __future__ import annotations

import math
import re
from typing import Callable

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from rendering.geometry.export_sports import iter_parts, parse_overture_tags

# Fallback pavement widths in meters (tunable against real NAIP imagery and LiDAR).
# Runways are typically 30–60 m wide, taxiways 15–30 m, taxilanes 8–12 m.
DEFAULT_WIDTHS = {
    "runway": 36.0,
    "taxiway": 18.0,
    "taxilane": 10.0,
}
DEFAULT_WIDTH_M = 15.0
_MAX_WIDTH_M = 180.0
_WIDTH_RE = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(ft|feet|foot|'|m|meter|meters|metres|metre)?\s*$"
)

# Runway centerline dashes (15 m on, 5 m off, 1 m wide)
_DASH_ON_M = 15.0
_DASH_PERIOD_M = 20.0
_MARKING_WIDTH_M = 1.0
_MIN_RUNWAY_MARKING_LEN_M = 100.0

# Terrain-draped triangulation budgets (keep pavement polygons lighter than streets)
_PAVEMENT_SEG_M = 12.0
_PAVEMENT_EDGE_M = 16.0
_PAVEMENT_TERRAIN_TOL_M = 0.25
_MARKING_SEG_M = 10.0
_MARKING_EDGE_M = 12.0


def _clean_tag(val) -> str:
    if val is None:
        return ""
    try:
        if math.isnan(val):
            return ""
    except (TypeError, ValueError):
        pass
    s = str(val).strip().lower()
    return "" if s in ("nan", "none") else s


def parse_width_m(source_tags, cls: str) -> float:
    """Parse Overture ``width`` source tag (e.g. ``'150 ft'``, ``'30.48'``) to meters."""
    tags = parse_overture_tags(source_tags)
    fallback = DEFAULT_WIDTHS.get(cls, DEFAULT_WIDTH_M)
    raw = tags.get("width")
    if not raw:
        return fallback
    m = _WIDTH_RE.match(str(raw))
    if not m:
        return fallback
    try:
        val = float(m.group(1))
    except ValueError:
        return fallback
    unit = (m.group(2) or "").lower()
    if unit.startswith("f") or unit == "'":
        val *= 0.3048
    if not math.isfinite(val) or val <= 0.0:
        return fallback
    return float(min(val, _MAX_WIDTH_M))


def _is_grass_surface(row, tags: dict[str, str]) -> bool:
    surf = tags.get("surface")
    if not surf:
        surf = _clean_tag(row.get("surface"))
    return str(surf or "").strip().lower() == "grass"


def _dedupe_by_id(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Keep only the first occurrence of each 'id' field (handles inter-sector overlaps)."""
    if gdf is None or len(gdf) == 0 or "id" not in gdf.columns:
        return gdf
    return gdf.drop_duplicates(subset=["id"], keep="first").copy()


def _dash_polys_for_line(line: LineString) -> list[Polygon]:
    """Generate 15 m on / 5 m off dashes continuously along a multi-segment line."""
    half_w = _MARKING_WIDTH_M * 0.5
    period = _DASH_PERIOD_M
    on_m = _DASH_ON_M
    out: list[Polygon] = []
    coords = list(line.coords)
    cum = 0.0
    for i in range(len(coords) - 1):
        x0, y0 = float(coords[i][0]), float(coords[i][1])
        x1, y1 = float(coords[i + 1][0]), float(coords[i + 1][1])
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-6:
            continue
        dx, dy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
        px, py = -dy * half_w, dx * half_w
        s_lo = cum
        s_hi = cum + seg_len
        k = int(math.floor(s_lo / period))
        while k * period < s_hi:
            d0 = max(s_lo, k * period)
            d1 = min(s_hi, k * period + on_m)
            if d1 - d0 > 0.05:
                t0 = d0 - cum
                t1 = d1 - cum
                xa, ya = x0 + dx * t0, y0 + dy * t0
                xb, yb = x0 + dx * t1, y0 + dy * t1
                out.append(
                    Polygon(
                        [
                            (xa + px, ya + py),
                            (xb + px, yb + py),
                            (xb - px, yb - py),
                            (xa - px, ya - py),
                        ]
                    )
                )
            k += 1
        cum = s_hi
    return out


def build_airfield_layers(
    airfield_gdf: gpd.GeoDataFrame,
    active_poly: Polygon | None,
    crs_metric: str,
    subtract_geom: BaseGeometry | None,
    sample_z_rel: Callable[[np.ndarray, np.ndarray], np.ndarray],
    cx: float,
    cy: float,
    poly_to_3d_tris: Callable,
) -> dict:
    """Export airfield pavement and markings for Blender and the exclusion union.

    Returns a dict with keys:
      - ``airfield_layers``: dict mapping layer name -> list of terrain-draped triangles.
      - ``airfield_union``: unary_union of all airfield pavement for tree/NDVI exclusion.
      - ``airfield_count``: int total feature count (after ID deduplication).
      - ``airfield_by_class``: dict class -> count breakdown.

    Input ``airfield_gdf`` may be in WGS84 or already projected to ``crs_metric``; it is expected
    to be pre-filtered to ``subtype == "airport"``. Airport property boundary polygons
    (``class == "airport"``) and grass-surfaced helipads are excluded from pavement. Lines are
    buffered using ``width`` source tags when present, falling back to ``DEFAULT_WIDTHS``.
    """
    empty = {
        "airfield_layers": {},
        "airfield_union": None,
        "airfield_count": 0,
        "airfield_by_class": {},
    }
    if airfield_gdf is None or len(airfield_gdf) == 0:
        return empty

    if airfield_gdf.crs is not None and str(airfield_gdf.crs) != str(crs_metric):
        g = airfield_gdf.to_crs(crs_metric).copy()
    else:
        g = airfield_gdf.copy()
    g = _dedupe_by_id(g)
    if len(g) == 0:
        return empty

    cls_s = g["class"].fillna("").astype(str).str.lower() if "class" in g.columns else None
    by_class = cls_s.value_counts().to_dict() if cls_s is not None else {}

    # 1. Buffer lines (runway, taxiway, taxilane) and collect pavement polygons.
    #    Skip airport property boundaries and grass helipads (not paved surfaces).
    pavement_parts: list[Polygon] = []
    for _, row in g.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        cls = _clean_tag(row.get("class"))
        if cls == "airport":
            continue
        tags = parse_overture_tags(row.get("source_tags"))
        if cls == "helipad" and _is_grass_surface(row, tags):
            continue
        gt = geom.geom_type
        if gt in ("LineString", "MultiLineString"):
            width = parse_width_m(tags, cls)
            buf = geom.buffer(width / 2.0, cap_style=2, join_style=1)  # flat cap, round join
            pavement_parts.extend(p for p in iter_parts(buf) if p.area > 0.0)
        elif gt in ("Polygon", "MultiPolygon"):
            pavement_parts.extend(p for p in iter_parts(geom) if p.area > 0.0)

    if not pavement_parts:
        return empty

    # 2. Merge and clip to active cell/scene polygon
    merged = unary_union(pavement_parts)
    if active_poly is not None:
        merged = merged.intersection(active_poly)
    if merged is None or merged.is_empty:
        return empty

    # 3. Subtract buildings/water/roads if provided
    if subtract_geom is not None:
        merged = merged.difference(subtract_geom)
        if merged is None or merged.is_empty:
            return empty

    # 4. Generate terrain-draped triangles for every pavement part
    polys = [p for p in iter_parts(merged) if p.area > 1.0]
    if not polys:
        return empty

    pavement_tris = []
    for poly in polys:
        tris = poly_to_3d_tris(
            poly,
            sample_z_rel,
            cx,
            cy,
            max_seg_m=_PAVEMENT_SEG_M,
            max_edge_m=_PAVEMENT_EDGE_M,
            terrain_tol_m=_PAVEMENT_TERRAIN_TOL_M,
        )
        pavement_tris.extend(tris)

    # 5. Generate runway centerline markings (15 m dash / 5 m gap, continuous over vertices)
    marking_tris = []
    for _, row in g.iterrows():
        if _clean_tag(row.get("class")) != "runway":
            continue
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        if geom.geom_type == "MultiLineString":
            lines = list(geom.geoms)
        elif geom.geom_type == "LineString":
            lines = [geom]
        else:
            continue
        for line in lines:
            if line.length < _MIN_RUNWAY_MARKING_LEN_M:  # skip very short stubs
                continue
            if active_poly is not None and not line.intersects(active_poly):
                continue
            for dash_poly in _dash_polys_for_line(line):
                poly_d = dash_poly
                if active_poly is not None:
                    poly_d = dash_poly.intersection(active_poly)
                    if poly_d is None or poly_d.is_empty:
                        continue
                if subtract_geom is not None:
                    poly_d = poly_d.difference(subtract_geom)
                    if poly_d is None or poly_d.is_empty:
                        continue
                for part in iter_parts(poly_d):
                    if part.area < 0.01:
                        continue
                    tris = poly_to_3d_tris(
                        part,
                        sample_z_rel,
                        cx,
                        cy,
                        max_seg_m=_MARKING_SEG_M,
                        max_edge_m=_MARKING_EDGE_M,
                        terrain_tol_m=0.0,
                    )
                    marking_tris.extend(tris)

    return {
        "airfield_layers": {
            "airfield_pavement": pavement_tris,
            "airfield_markings": marking_tris,
        },
        "airfield_union": merged,
        "airfield_count": int(len(g)),
        "airfield_by_class": {str(k): int(v) for k, v in by_class.items()},
    }
