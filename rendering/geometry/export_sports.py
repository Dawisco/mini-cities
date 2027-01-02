"""Procedural sports fields, courts, and running tracks exported from Overture parks_land polygons (9C.6).

Splits ``leisure=pitch``/``leisure=track`` features out of generic parks_land using Overture
``source_tags`` (soccer, american_football, baseball, softball, tennis, basketball,
beachvolleyball, athletics/running) and renders oriented, terrain-draped turf, clay, court,
sand, and track surfaces with simplified chalk markings legible at ~z9 isometric scale.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from typing import Callable

from shapely.affinity import affine_transform
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

_TAG_PAIR_RE = re.compile(r"['\"]([^'\"]+)['\"]\s+['\"]([^'\"]+)['\"]")


def parse_overture_tags(raw) -> dict[str, str]:
    """Parse Overture ``source_tags`` (JSON list of numpy-style pair strings, dict, or None/nan)."""
    if raw is None:
        return {}
    if isinstance(raw, float):
        return {} if math.isnan(raw) else {}
    if isinstance(raw, dict):
        return {str(k).strip().lower(): str(v).strip().lower() for k, v in raw.items()}
    if isinstance(raw, (list, tuple)):
        out: dict[str, str] = {}
        for item in raw:
            if isinstance(item, str):
                m = _TAG_PAIR_RE.search(item)
                if m:
                    out[m.group(1).strip().lower()] = m.group(2).strip().lower()
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                out[str(item[0]).strip().lower()] = str(item[1]).strip().lower()
            elif isinstance(item, dict):
                out.update(parse_overture_tags(item))
        return out
    s = str(raw).strip()
    if not s or s.lower() in ("none", "nan", "[]", "{}", "null"):
        return {}
    if s[0] in "[{":
        try:
            return parse_overture_tags(json.loads(s))
        except Exception:
            pass
    out = {}
    for m in _TAG_PAIR_RE.finditer(s):
        out[m.group(1).strip().lower()] = m.group(2).strip().lower()
    return out


def _parse_sport_tokens(tags: dict[str, str]) -> list[str]:
    raw = str(tags.get("sport") or "").lower()
    return [tok.strip() for tok in re.split(r"[;,/|]", raw) if tok.strip()]


def _poly_part(geom: BaseGeometry) -> Polygon | None:
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, Polygon):
        return geom if geom.area > 0 else None
    if isinstance(geom, MultiPolygon):
        parts = [g for g in geom.geoms if isinstance(g, Polygon) and g.area > 0]
        return max(parts, key=lambda g: g.area) if parts else None
    return None


def iter_parts(geom: BaseGeometry) -> list[Polygon]:
    """Return all valid polygonal parts from Polygon / MultiPolygon / GeometryCollection."""
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area > 0 else []
    if hasattr(geom, "geoms"):
        out: list[Polygon] = []
        for g in geom.geoms:
            if isinstance(g, Polygon) and g.area > 0:
                out.append(g)
            elif hasattr(g, "geoms"):
                out.extend(iter_parts(g))
        return out
    return []


def mrr_dims(poly: Polygon) -> tuple[float, float]:
    """Return (long_side_m, short_side_m) of a polygon's minimum rotated rectangle."""
    try:
        mrr = poly.minimum_rotated_rectangle
    except Exception:
        return 0.0, 0.0
    if mrr is None or mrr.geom_type != "Polygon" or len(mrr.exterior.coords) < 5:
        minx, miny, maxx, maxy = poly.bounds
        w, h = maxx - minx, maxy - miny
        return max(w, h), min(w, h)
    pts = list(mrr.exterior.coords)[:4]
    e1 = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
    e2 = math.hypot(pts[2][0] - pts[1][0], pts[2][1] - pts[1][1])
    return max(e1, e2), min(e1, e2)


def compute_obb(poly: Polygon) -> tuple[float, float, float, float, float]:
    """Deterministic canonical OBB in world metric coords: (ox, oy, L, W, theta_rad).

    Uses the polygon's minimum rotated rectangle; long axis is oriented to theta in (-pi/2, pi/2].
    Computed on full world geometry so adjacent cells get identical oriented fields.
    """
    mrr = poly.minimum_rotated_rectangle
    if mrr is None or mrr.geom_type != "Polygon" or len(mrr.exterior.coords) < 5:
        minx, miny, maxx, maxy = poly.bounds
        ox, oy = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
        L, W = maxx - minx, maxy - miny
        if W > L:
            return ox, oy, W, L, math.pi / 2.0
        return ox, oy, L, W, 0.0
    pts = list(mrr.exterior.coords)[:4]
    vx0, vy0 = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]
    vx1, vy1 = pts[2][0] - pts[1][0], pts[2][1] - pts[1][1]
    l0 = math.hypot(vx0, vy0)
    l1 = math.hypot(vx1, vy1)
    if l0 >= l1:
        vx, vy, L, W = vx0, vy0, l0, l1
    else:
        vx, vy, L, W = vx1, vy1, l1, l0
    ox = sum(p[0] for p in pts) / 4.0
    oy = sum(p[1] for p in pts) / 4.0
    theta = math.atan2(vy, vx)
    # Normalize angle into (-pi/2, pi/2] and flip any tiny negative zero deterministically
    while theta <= -math.pi / 2.0 - 1e-12:
        theta += math.pi
    while theta > math.pi / 2.0 + 1e-12:
        theta -= math.pi
    if abs(theta) < 1e-9:
        theta = 0.0
    if abs(abs(theta) - math.pi / 2.0) < 1e-9:
        theta = math.pi / 2.0
    # Quantize tiny floating jitter to 1e-6 rad
    theta = round(theta, 6)
    return float(ox), float(oy), float(L), float(W), float(theta)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

# Minimum viable polygon thresholds (metric, EPSG:32616) grounded on Atlanta Overture stats
_MIN_AREA_BY_KIND = {
    "tennis": 80.0,
    "pickleball": 45.0,
    "basketball": 110.0,
    "soccer": 450.0,
    "american_football": 1400.0,
    "baseball": 1100.0,
    "beachvolleyball": 80.0,
    "track": 900.0,
}


def classify_sport(cls: str, tags: dict[str, str], poly: Polygon) -> tuple[str, dict] | None:
    """Classify a parks_land pitch/track polygon into a procedural sport kind + options.

    Returns (kind, opts) where kind in
    {'soccer','american_football','baseball','tennis','basketball','beachvolleyball','track'},
    or None if the feature is not a supported sport or is too small / malformed.
    """
    if poly is None or poly.is_empty or poly.area <= 0:
        return None
    if not poly.is_valid:
        poly = poly.buffer(0)
        if poly.is_empty or poly.area <= 0:
            return None
    cls_l = str(cls or "").strip().lower()
    if cls_l not in ("pitch", "track"):
        return None
    area = float(poly.area)
    L, W = mrr_dims(poly)
    if W < 2.0 or L < 4.0:
        return None
    ar = L / max(W, 1e-6)
    toks = set(_parse_sport_tokens(tags))
    surface = str(tags.get("surface") or "").strip().lower()

    # Track: class=track, or pitch tagged running/track/athletics
    if cls_l == "track" or "track" in toks or "running" in toks or ("athletics" in toks and "soccer" not in toks):
        if area >= _MIN_AREA_BY_KIND["track"] and W >= 14.0 and L >= 40.0 and ar <= 5.0:
            return "track", {"softball": False, "surface": surface}
        return None

    if not toks:
        # Untagged Overture pitch: only treat large rectangular/green field shapes as soccer
        if area >= 2200.0 and ar >= 1.25 and W >= 28.0 and ar <= 2.7:
            return "soccer", {"softball": False, "surface": surface}
        return None

    # Beach volleyball / volleyball
    if "beachvolleyball" in toks or "volleyball" in toks:
        if area >= _MIN_AREA_BY_KIND["beachvolleyball"] and 1.1 <= ar <= 3.0:
            return "beachvolleyball", {"softball": False, "surface": surface}
        return None

    # Combined american_football + soccer: infer from aspect ratio and width
    if "american_football" in toks and "soccer" in toks:
        if area >= 1600.0 and ar >= 1.78 and W <= 64.0 and L >= 82.0:
            return "american_football", {"softball": False, "surface": surface}
        if area >= _MIN_AREA_BY_KIND["soccer"] and 1.1 <= ar <= 2.6 and W >= 20.0:
            return "soccer", {"softball": False, "surface": surface}
        return None

    if "american_football" in toks:
        if area >= _MIN_AREA_BY_KIND["american_football"] and 1.3 <= ar <= 3.4 and W >= 20.0:
            return "american_football", {"softball": False, "surface": surface}
        return None

    # Soccer (also covers lacrosse/ultimate multi-use turf)
    if "soccer" in toks or "lacrosse" in toks or "ultimate" in toks:
        if area >= _MIN_AREA_BY_KIND["soccer"] and 1.15 <= ar <= 2.8 and W >= 20.0:
            return "soccer", {"softball": False, "surface": surface}
        return None

    # Baseball / softball
    if "baseball" in toks or "softball" in toks:
        if area >= _MIN_AREA_BY_KIND["baseball"] and 0.72 <= ar <= 1.85 and W >= 28.0:
            is_softball = ("softball" in toks) and ("baseball" not in toks)
            if "baseball" in toks and "softball" in toks:
                is_softball = area < 6200.0 and L < 92.0
            return "baseball", {"softball": is_softball, "surface": surface}
        return None

    # Tennis / pickleball / racquet / multi-use court or field
    if "tennis" in toks or "pickleball" in toks or "racquet" in toks:
        if "pickleball" in toks and "tennis" not in toks:
            if area >= _MIN_AREA_BY_KIND["pickleball"] and 1.1 <= ar <= 3.2 and W >= 4.5:
                return "pickleball", {"softball": False, "surface": surface}
            return None
        if area >= _MIN_AREA_BY_KIND["tennis"] and 1.1 <= ar <= 4.5 and W >= 5.0:
            return "tennis", {"softball": False, "surface": surface}
        return None

    if "multi" in toks:
        if area >= 2400.0 and W >= 35.0 and (surface in ("grass", "turf", "artificial_turf", "ground", "") or "soccer" in toks):
            if 1.15 <= ar <= 2.8:
                return "soccer", {"softball": False, "surface": surface}
        if area >= 2200.0 and W >= 24.0 and surface in ("acrylic", "paved", "concrete", "asphalt", "hard", "hard_court"):
            # Large paved multi-court complex -> green hard courts
            return "tennis", {"softball": False, "surface": "multi", "court_color": "green"}
        if 80.0 <= area <= 2200.0 and 1.1 <= ar <= 2.5 and W >= 5.0:
            return ("basketball", {"softball": False, "surface": surface}) if W <= 22.0 and ar <= 2.35 else (
                "tennis", {"softball": False, "surface": "multi", "court_color": "green"}
            )
        return None

    if "basketball" in toks:
        if area >= _MIN_AREA_BY_KIND["basketball"] and 1.05 <= ar <= 3.6 and W >= 6.0:
            return "basketball", {"softball": False, "surface": surface}
        return None

    return None


def iter_valid_sports(gdf, crs_metric: str | None = None):
    """Yield (row_index, cls, tags, poly, kind, opts) for each valid sports polygon part.

    Expects geometries already in ``crs_metric`` (reproject via ``to_crs`` before calling).
    """
    if gdf is None or len(gdf) == 0:
        return
    if crs_metric is not None and str(gdf.crs) != str(crs_metric) and gdf.crs is not None:
        gdf = gdf.to_crs(crs_metric)
    cols = set(gdf.columns)
    for idx, row in gdf.iterrows():
        raw_cls = row.get("class") if "class" in cols else None
        if raw_cls is None or (isinstance(raw_cls, float) and math.isnan(raw_cls)):
            cls_val = ""
        else:
            cls_val = str(raw_cls).strip().lower()
        if cls_val not in ("pitch", "track"):
            continue
        geom = row.get("geometry")
        if geom is None or geom.is_empty:
            continue
        tags = parse_overture_tags(row.get("source_tags") if "source_tags" in cols else None)
        parts = iter_parts(geom)
        # Largest part first; only multi-part pieces large enough to count independently
        parts.sort(key=lambda p: p.area, reverse=True)
        for p_idx, part in enumerate(parts):
            if p_idx > 0 and part.area < 900.0:
                continue
            res = classify_sport(cls_val, tags, part)
            if res is None:
                continue
            kind, opts = res
            yield idx, cls_val, tags, part, kind, opts


# ---------------------------------------------------------------------------
# Local-space geometry helpers (long axis X, origin center)
# ---------------------------------------------------------------------------

def _stadium_poly(L: float, W: float, n: int = 36) -> Polygon:
    r = W / 2.0
    sx = max(0.0, L / 2.0 - r)
    pts: list[tuple[float, float]] = []
    for i in range(n + 1):
        a = -math.pi / 2 + math.pi * i / n
        pts.append((sx + r * math.cos(a), r * math.sin(a)))
    for i in range(n + 1):
        a = math.pi / 2 + math.pi * i / n
        pts.append((-sx + r * math.cos(a), r * math.sin(a)))
    return Polygon(pts)


def _stroke(p0: tuple[float, float], p1: tuple[float, float], w: float) -> Polygon:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    ln = math.hypot(dx, dy)
    if ln < 1e-6:
        return Polygon()
    nx, ny = -dy / ln * w * 0.5, dx / ln * w * 0.5
    return Polygon([
        (p0[0] + nx, p0[1] + ny),
        (p1[0] + nx, p1[1] + ny),
        (p1[0] - nx, p1[1] - ny),
        (p0[0] - nx, p0[1] - ny),
    ])


def _rect_line(x0: float, y0: float, x1: float, y1: float, w: float) -> Polygon:
    outer = box(min(x0, x1) - w / 2.0, min(y0, y1) - w / 2.0, max(x0, x1) + w / 2.0, max(y0, y1) + w / 2.0)
    inner = box(min(x0, x1) + w / 2.0, min(y0, y1) + w / 2.0, max(x0, x1) - w / 2.0, max(y0, y1) - w / 2.0)
    if inner.is_empty or inner.area <= 0:
        return outer
    return outer.difference(inner)


def _circle_ring(cx: float, cy: float, r: float, w: float, n: int = 24) -> Polygon:
    return Point(cx, cy).buffer(r + w * 0.5, resolution=n).difference(
        Point(cx, cy).buffer(max(0.01, r - w * 0.5), resolution=n)
    )


def _circle_arc(cx: float, cy: float, r: float, a0_deg: float, a1_deg: float, w: float, n: int = 18) -> Polygon:
    po, pi_ = [], []
    for i in range(n + 1):
        a = math.radians(a0_deg + (a1_deg - a0_deg) * i / n)
        po.append((cx + (r + w * 0.5) * math.cos(a), cy + (r + w * 0.5) * math.sin(a)))
        pi_.append((cx + (r - w * 0.5) * math.cos(a), cy + (r - w * 0.5) * math.sin(a)))
    return Polygon(po + list(reversed(pi_)))


def _line_w(scale: float) -> float:
    return max(0.34, min(0.60, 0.50 * scale))


def _ray_depth_in_poly(poly: Polygon, ox: float, oy: float, theta: float, max_dist: float = 200.0) -> float:
    """Measure distance from (ox, oy) along heading theta until exiting poly."""
    ray = LineString([(ox, oy), (ox + math.cos(theta) * max_dist, oy + math.sin(theta) * max_dist)])
    clipped = poly.intersection(ray)
    if clipped.is_empty:
        return 0.0
    origin_pt = Point(ox, oy)
    if clipped.geom_type == "LineString":
        return float(clipped.length)
    parts = [g for g in getattr(clipped, "geoms", []) if g.geom_type == "LineString" and g.length > 0.1]
    if not parts:
        return 0.0
    # Prefer the segment touching or closest to origin
    best = min(parts, key=lambda g: g.distance(origin_pt))
    return float(best.length) if best.distance(origin_pt) <= 8.0 else 0.0


def _line_intersection_2d(
    p1: tuple[float, float],
    d1: tuple[float, float],
    p2: tuple[float, float],
    d2: tuple[float, float],
) -> tuple[float, float] | None:
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-6:
        return None
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    t = (dx * d2[1] - dy * d2[0]) / det
    return (p1[0] + d1[0] * t, p1[1] + d1[1] * t)


def compute_baseball_frame(poly: Polygon) -> tuple[float, float, float, float, float, float]:
    """Detect real home-plate corner & centerfield heading for a baseball/softball polygon.

    Returns ``(hx, hy, theta_cf_rad, cf_depth_m, lf_len_m, rf_len_m)`` where ``(hx, hy)`` is
    the home-plate corner and ``theta_cf_rad`` points along the interior bisector into centerfield.
    Handles both sharp ~90° corners and short chamfered backstops (<= 16 m).
    """
    simp = poly.simplify(2.8, preserve_topology=True)
    if simp.geom_type != "Polygon" or len(simp.exterior.coords) - 1 < 4:
        simp = poly.simplify(1.5, preserve_topology=True)
    verts = list(simp.exterior.coords)[:-1] if simp.geom_type == "Polygon" else []
    n = len(verts)

    best_score = -1.0
    best_frame: tuple[float, float, float] | None = None

    def _consider_candidate(
        vx: float,
        vy: float,
        u1: tuple[float, float],
        l1: float,
        u2: tuple[float, float],
        l2: float,
    ) -> None:
        nonlocal best_score, best_frame
        if l1 < 12.0 or l2 < 12.0:
            return
        dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
        ang_deg = math.degrees(math.acos(dot))
        if not (50.0 <= ang_deg <= 130.0):
            return
        bx, by = u1[0] + u2[0], u1[1] + u2[1]
        bl = math.hypot(bx, by)
        if bl < 1e-6:
            return
        bx, by = bx / bl, by / bl
        if not poly.buffer(1.0).contains(Point(vx + bx * 6.0, vy + by * 6.0)):
            return
        angle_w = math.exp(-(((ang_deg - 90.0) / 24.0) ** 2))
        score = min(l1, l2) * (l1 + l2) * angle_w
        if score > best_score:
            best_score = score
            best_frame = (float(vx), float(vy), math.atan2(by, bx))

    if n >= 5:
        edges: list[tuple[tuple[float, float], tuple[float, float], float, tuple[float, float]]] = []
        for i in range(n):
            p0 = verts[i]
            p1 = verts[(i + 1) % n]
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            ln = math.hypot(dx, dy)
            unit = (dx / ln, dy / ln) if ln > 1e-6 else (1.0, 0.0)
            edges.append((p0, p1, ln, unit))

        # 1) Direct vertex corners (edge i ends at v_{i+1}, edge i+1 starts at v_{i+1})
        for i in range(n):
            e_prev = edges[i]
            e_next = edges[(i + 1) % n]
            vx, vy = e_prev[1]
            u1 = (-e_prev[3][0], -e_prev[3][1])
            u2 = e_next[3]
            _consider_candidate(vx, vy, u1, e_prev[2], u2, e_next[2])

        # 2) Short chamfered backstop between two long straight foul lines (<= 16 m)
        for i in range(n):
            e_prev = edges[i]
            e_cham = edges[(i + 1) % n]
            e_next = edges[(i + 2) % n]
            if e_cham[2] > 16.0 or e_prev[2] < 20.0 or e_next[2] < 20.0:
                continue
            u1 = (-e_prev[3][0], -e_prev[3][1])
            u2 = e_next[3]
            apex = _line_intersection_2d(e_prev[1], u1, e_next[0], u2)
            if apex is None:
                continue
            # Ensure virtual apex is close to the backstop chamfer (not a distant crossing)
            cham_mid = (0.5 * (e_cham[0][0] + e_cham[1][0]), 0.5 * (e_cham[0][1] + e_cham[1][1]))
            if math.hypot(apex[0] - cham_mid[0], apex[1] - cham_mid[1]) > 14.0:
                continue
            # Anchor at midpoint of the chamfer edge inside the real field so home plate stays inside poly
            _consider_candidate(cham_mid[0], cham_mid[1], u1, e_prev[2], u2, e_next[2])

    if best_frame is not None:
        hx, hy, theta_cf = best_frame
        cf_depth = _ray_depth_in_poly(poly, hx, hy, theta_cf, max_dist=180.0)
        lf_len = _ray_depth_in_poly(poly, hx, hy, theta_cf + math.pi / 4.0, max_dist=180.0)
        rf_len = _ray_depth_in_poly(poly, hx, hy, theta_cf - math.pi / 4.0, max_dist=180.0)
        if cf_depth >= 30.0:
            lf_out = lf_len if lf_len >= 22.0 else cf_depth * 0.82
            rf_out = rf_len if rf_len >= 22.0 else cf_depth * 0.82
            return (hx, hy, round(theta_cf, 6), float(cf_depth), float(lf_out), float(rf_out))

    # Fallback for rectangular / low-vertex polygons
    ox, oy, L, W, theta = compute_obb(poly)
    hx = ox - math.cos(theta) * (L * 0.5)
    hy = oy - math.sin(theta) * (L * 0.5)
    side = min(L, W) * 0.85
    return (float(hx), float(hy), float(theta), float(L), float(side), float(side))


def _gen_soccer(L: float, W: float) -> dict[str, list]:
    base = box(-L / 2, -W / 2, L / 2, W / 2)
    # Cap painted markings to FIFA regulation 105 × 68 m centered inside the turf apron
    margin_l = min(4.0, max(1.8, L * 0.04))
    margin_w = min(4.0, max(1.6, W * 0.05))
    fl = min(105.0, max(24.0, L - 2.0 * margin_l))
    fw = min(68.0, max(16.0, W - 2.0 * margin_w))
    # Maintain realistic soccer aspect ratio (1.35 – 1.72) when clamping smaller youth fields
    if fl / max(fw, 1e-6) > 1.72:
        fl = fw * 1.72
    elif fl / max(fw, 1e-6) < 1.35:
        fw = fl / 1.35
    hl, hw = fl / 2.0, fw / 2.0
    lw = _line_w(min(fl / 105.0, fw / 68.0))
    lines = [
        _rect_line(-hl, -hw, hl, hw, lw),
        _stroke((0, -hw), (0, hw), lw),
    ]
    sc = min(fl / 105.0, fw / 68.0)
    r_c = min(9.15 * sc, hw * 0.55)
    lines.append(_circle_ring(0, 0, r_c, lw, 28))
    lines.append(Point(0, 0).buffer(max(0.35, min(0.55, lw * 1.1)), resolution=8))
    pb_d = min(16.5 * (fl / 105.0), hl * 0.34)
    pb_w = min(20.16 * (fw / 68.0), hw * 0.62)
    gb_d = min(5.5 * (fl / 105.0), pb_d * 0.42)
    gb_w = min(9.16 * (fw / 68.0), pb_w * 0.46)
    spot_d = min(11.0 * (fl / 105.0), pb_d * 0.68)
    for s in (-1.0, 1.0):
        x0, x1 = s * hl, s * (hl - pb_d)
        lines.extend([
            _stroke((x0, -pb_w), (x1, -pb_w), lw),
            _stroke((x0, pb_w), (x1, pb_w), lw),
            _stroke((x1, -pb_w), (x1, pb_w), lw),
        ])
        gx1 = s * (hl - gb_d)
        lines.extend([
            _stroke((x0, -gb_w), (gx1, -gb_w), lw),
            _stroke((x0, gb_w), (gx1, gb_w), lw),
            _stroke((gx1, -gb_w), (gx1, gb_w), lw),
        ])
        sx = s * (hl - spot_d)
        if abs(sx) < hl - 0.5:
            lines.append(Point(sx, 0.0).buffer(max(0.35, min(0.5, lw)), resolution=8))
            arc = _circle_arc(sx, 0.0, r_c, -52.0 if s < 0 else 128.0, 52.0 if s < 0 else 232.0, lw, 14)
            lines.append(arc.difference(box(min(x0, x1), -99.0, max(x0, x1), 99.0)))
        lines.append(_stroke((x0, -min(3.66 * (fw / 68.0), gb_w)), (x0, min(3.66 * (fw / 68.0), gb_w)), lw * 1.5))
    return {"sports_turf": [base], "sports_line": [unary_union([l for l in lines if not l.is_empty])]}


def _gen_football(L: float, W: float) -> dict[str, list]:
    base = box(-L / 2, -W / 2, L / 2, W / 2)
    # Exact regulation American football field: 109.73 m (120 yd) × 48.77 m (53.33 yd)
    std_l, std_w = 109.73, 48.77
    fit_s = min(1.0, (L - min(2.0, L * 0.04)) / std_l, (W - min(2.0, W * 0.06)) / std_w)
    fl = std_l * max(0.35, fit_s)
    fw = std_w * max(0.35, fit_s)
    ez = 9.144 * max(0.35, fit_s)
    hl, hw = fl / 2.0, fw / 2.0
    lw = _line_w(min(fl / std_l, fw / std_w))
    hl_bound = hl - ez
    endzones = [box(-hl, -hw, -hl_bound, hw), box(hl_bound, -hw, hl, hw)]
    lines = [
        _rect_line(-hl, -hw, hl, hw, lw),
        _stroke((-hl_bound, -hw), (-hl_bound, hw), lw * 1.25),
        _stroke((hl_bound, -hw), (hl_bound, hw), lw * 1.25),
    ]
    span = max(2.0 * hl_bound, 1.0)
    n_yards = 20  # 5-yard stripes across 100 yards
    for i in range(1, n_yards):
        x = -hl_bound + span * i / n_yards
        lines.append(_stroke((x, -hw), (x, hw), lw * 0.9))
    hash_off = fw / 6.0
    hash_half = min(0.55, fw * 0.012)
    step = span / (n_yards * 2)
    x = -hl_bound + step
    while x < hl_bound - 0.2:
        lines.append(_stroke((x, -hash_off - hash_half), (x, -hash_off + hash_half), lw * 0.85))
        lines.append(_stroke((x, hash_off - hash_half), (x, hash_off + hash_half), lw * 0.85))
        x += step
    return {
        "sports_turf": [base],
        "sports_turf_dark": endzones,
        "sports_line": [unary_union([l for l in lines if not l.is_empty])],
    }


def _gen_baseball_oriented(
    cf_depth: float,
    lf_len: float,
    rf_len: float,
    softball: bool = False,
) -> dict[str, list]:
    """Generate baseball/softball diamond anchored with home-plate corner at (0, 0), +X toward CF."""
    home_x = min(3.5, max(1.8, cf_depth * 0.04))
    std_base = 18.29 if softball else 27.43
    std_mound = 13.10 if softball else 18.44
    std_fan_r = 18.30 if softball else 28.96
    max_side = min(lf_len, rf_len)
    max_base = min(max_side * 0.62, max(12.0, cf_depth - home_x - 8.0) * 0.56)
    base_dist = max(10.0, min(std_base, max_base))
    sc = base_dist / std_base

    d = base_dist / math.sqrt(2.0)
    mound_x = home_x + std_mound * sc
    fan_r = min(std_fan_r * sc, max_side * 0.74, cf_depth * 0.62)
    fan_r = max(fan_r, base_dist * 1.15)

    # Smooth infield dirt fan centered on pitcher's mound (classic MLB/Little League shape)
    n = 30
    fan_pts = [(home_x, 0.0)]
    for i in range(n + 1):
        a = math.radians(-48.0 + 96.0 * i / n)
        fx = home_x + math.cos(a) * (fan_r + 1.0)
        fy = math.sin(a) * (fan_r + 1.0)
        fan_pts.append((fx, fy))
    fan = Polygon(fan_pts)
    # Round the outfield edge around mound center
    dirt_arc = Point(mound_x, 0.0).buffer(max(fan_r * 0.86, base_dist * 0.86), resolution=24)
    home_halo = Point(home_x + 1.0, 0.0).buffer(min(5.2, max(3.0, 4.6 * sc)), resolution=14)
    wedge_clip = Polygon([
        (home_x - 4.0, 0.0),
        (home_x + (fan_r + 14.0) * math.cos(math.radians(-47.0)), (fan_r + 14.0) * math.sin(math.radians(-47.0))),
        (home_x + fan_r + 18.0, 0.0),
        (home_x + (fan_r + 14.0) * math.cos(math.radians(47.0)), (fan_r + 14.0) * math.sin(math.radians(47.0))),
    ])
    clay_area = unary_union([fan.intersection(dirt_arc), home_halo]).intersection(wedge_clip)
    mound = Point(mound_x, 0.0).buffer(min(2.8 if not softball else 2.3, max(1.6, 2.74 * sc)), resolution=14).intersection(clay_area)

    lw = _line_w(sc)
    b_pts = [(home_x, 0.0), (home_x + d, -d), (home_x + 2.0 * d, 0.0), (home_x + d, d), (home_x, 0.0)]
    lines = [_stroke(b_pts[i], b_pts[i + 1], lw) for i in range(4)]
    bs = max(0.45, min(0.68, lw * 1.35))
    for bx, by in b_pts[:4]:
        lines.append(box(bx - bs, by - bs, bx + bs, by + bs))

    return {
        "sports_clay": [clay_area],
        "sports_clay_dark": [mound],
        "sports_line": [unary_union([l for l in lines if not l.is_empty])],
    }


def _gen_baseball(L: float, W: float, softball: bool = False) -> dict[str, list]:
    base = box(-L / 2, -W / 2, L / 2, W / 2)
    oriented = _gen_baseball_oriented(L, min(L, W) * 0.85, min(L, W) * 0.85, softball=softball)
    shift_x = -L / 2.0
    out: dict[str, list] = {"sports_turf": [base]}
    for k, plist in oriented.items():
        out[k] = [affine_transform(g, [1, 0, 0, 1, shift_x, 0.0]).intersection(base) for g in plist]
    return out


def _gen_tennis_court(L: float, W: float, lw: float, pickleball: bool = False) -> tuple[list, Polygon]:
    hx, hy = L / 2.0, W / 2.0
    if pickleball:
        svc_x = hx * (2.13 / 6.705)
        lines = [
            _rect_line(-hx, -hy, hx, hy, lw),
            _stroke((0, -hy), (0, hy), lw),
            _stroke((-svc_x, -hy), (-svc_x, hy), lw),
            _stroke((svc_x, -hy), (svc_x, hy), lw),
            _stroke((-svc_x, 0), (svc_x, 0), lw),
        ]
        return lines, _stroke((0, -hy - 0.35), (0, hy + 0.35), max(0.36, W * 0.03))
    singles_y = hy * (8.23 / 10.97)
    svc_x = hx * (6.40 / 11.885)
    lines = [
        _rect_line(-hx, -hy, hx, hy, lw),
        _stroke((-hx, -singles_y), (hx, -singles_y), lw),
        _stroke((-hx, singles_y), (hx, singles_y), lw),
        _stroke((-svc_x, -singles_y), (-svc_x, singles_y), lw),
        _stroke((svc_x, -singles_y), (svc_x, singles_y), lw),
        _stroke((-svc_x, 0), (svc_x, 0), lw),
        _stroke((-hx, 0), (-hx + min(0.35, L * 0.02), 0), lw),
        _stroke((hx - min(0.35, L * 0.02), 0), (hx, 0), lw),
    ]
    net = _stroke((0, -hy - 0.35), (0, hy + 0.35), max(0.40, min(0.55, W * 0.045)))
    return lines, net


def _gen_tennis(L: float, W: float, surface: str = "blue", court_color: str = "", pickleball: bool = False) -> dict[str, list]:
    base = box(-L / 2, -W / 2, L / 2, W / 2)
    mat = "sports_court_blue"
    if court_color == "green" or surface in ("multi", "grass", "green"):
        mat = "sports_court_green"
    elif surface in ("clay", "red"):
        mat = "sports_court_red"
    elif pickleball:
        mat = "sports_court_green"

    # Regulation dimensions: lines NEVER stretch past regulation size
    court_l = 13.41 if pickleball else 23.77
    court_w = 6.10 if pickleball else 10.97
    pitch_l = court_l + 6.0  # Baseline run-out spacing between tiled rows
    pitch_w = court_w + 3.0  # Sideline spacing between tiled courts

    nx = max(1, min(5, int((L + 2.0) // pitch_l)))
    ny = max(1, min(4, int((W + 1.4) // pitch_w)))
    if L < court_l * 1.45 and W < court_w * 1.55:
        nx, ny = 1, 1

    if nx == 1 and ny == 1:
        draw_l = min(court_l, max(4.0, L - min(0.8, L * 0.05)))
        draw_w = min(court_w, max(2.0, W - min(0.6, W * 0.06)))
        lw = max(0.28, min(0.42, draw_l * 0.015, draw_w * 0.032))
        lines, net = _gen_tennis_court(draw_l, draw_w, lw, pickleball=pickleball)
        return {mat: [base], "sports_line": [unary_union(lines)], "sports_net": [net]}

    bay_l = L / nx
    bay_w = W / ny
    draw_l = min(court_l, max(4.0, bay_l - min(2.4, bay_l * 0.12)))
    draw_w = min(court_w, max(2.0, bay_w - min(1.8, bay_w * 0.12)))
    lw = max(0.28, min(0.40, draw_l * 0.015, draw_w * 0.032))
    line_parts = []
    net_parts = []
    for ix in range(nx):
        for iy in range(ny):
            cx_i = -L / 2.0 + (ix + 0.5) * bay_l
            cy_i = -W / 2.0 + (iy + 0.5) * bay_w
            pl, net = _gen_tennis_court(draw_l, draw_w, lw, pickleball=pickleball)
            for ln in pl:
                if not ln.is_empty:
                    line_parts.append(affine_transform(ln, [1, 0, 0, 1, cx_i, cy_i]))
            if not net.is_empty:
                net_parts.append(affine_transform(net, [1, 0, 0, 1, cx_i, cy_i]))
    return {
        mat: [base],
        "sports_line": [unary_union(line_parts)] if line_parts else [],
        "sports_net": [unary_union(net_parts)] if net_parts else [],
    }


def _gen_single_basketball(cl: float, cw: float) -> list:
    hx, hy = cl / 2.0, cw / 2.0
    sc = min(cl / 28.65, cw / 15.24)
    lw = _line_w(sc)
    key_d = min(5.79 * sc, hx * 0.44)
    key_w = min(4.88 * sc, hy * 0.58)
    ft_r = min(1.80 * sc, cw * 0.16)
    arc_r = min(6.75 * sc, cw * 0.47)
    lines = [
        _rect_line(-hx, -hy, hx, hy, lw),
        _stroke((0, -hy), (0, hy), lw),
        _circle_ring(0, 0, min(1.80 * sc, cw * 0.16), lw, 24),
    ]
    hoop_x = min(1.575 * sc, hx * 0.14)
    for s in (-1.0, 1.0):
        x0, x1 = s * hx, s * (hx - key_d)
        lines.extend([
            _stroke((x0, -key_w / 2), (x1, -key_w / 2), lw),
            _stroke((x0, key_w / 2), (x1, key_w / 2), lw),
            _stroke((x1, -key_w / 2), (x1, key_w / 2), lw),
            _circle_ring(x1, 0.0, ft_r, lw, 24),
        ])
        cx_arc = s * (hx - hoop_x)
        a0, a1 = (-78.0, 78.0) if s < 0 else (102.0, 258.0)
        arc = _circle_arc(cx_arc, 0.0, arc_r, a0, a1, lw, 24).intersection(box(-hx, -hy, hx, hy))
        lines.append(arc)
        lines.append(Point(cx_arc, 0.0).buffer(max(0.30, lw * 0.85), resolution=8))
    return lines


def _gen_basketball(L: float, W: float) -> dict[str, list]:
    base = box(-L / 2, -W / 2, L / 2, W / 2)
    # Regulation NBA/high-school basketball court: 28.65 × 15.24 m
    std_l, std_w = 28.65, 15.24
    nx = 1
    ny = 1
    if L >= 62.0:
        nx = min(3, int((L + 2.0) // (std_l + 3.5)))
    if W >= 33.5:
        ny = min(3, int((W + 2.0) // (std_w + 3.0)))

    bay_l = L / nx
    bay_w = W / ny
    draw_l = min(std_l, max(8.0, bay_l - min(1.2, bay_l * 0.05)))
    draw_w = min(std_w, max(4.5, bay_w - min(1.0, bay_w * 0.06)))
    # Preserve realistic aspect ratio (1.65 – 2.0) on smaller/irregular courts
    if draw_l / max(draw_w, 1e-6) > 2.0:
        draw_l = draw_w * 2.0
    elif draw_l / max(draw_w, 1e-6) < 1.65:
        draw_w = draw_l / 1.65

    line_parts = []
    for ix in range(nx):
        for iy in range(ny):
            cx_i = -L / 2.0 + (ix + 0.5) * bay_l
            cy_i = -W / 2.0 + (iy + 0.5) * bay_w
            for ln in _gen_single_basketball(draw_l, draw_w):
                if not ln.is_empty:
                    line_parts.append(affine_transform(ln, [1, 0, 0, 1, cx_i, cy_i]))
    return {
        "sports_court_red": [base],
        "sports_line": [unary_union(line_parts)] if line_parts else [],
    }


def _gen_beachvolleyball(L: float, W: float) -> dict[str, list]:
    base = box(-L / 2, -W / 2, L / 2, W / 2)
    # Exact regulation beach volleyball court: 16.0 × 8.0 m
    std_l, std_w = 16.0, 8.0
    ny = max(1, min(4, int((W + 1.0) // (std_w + 3.0)))) if W >= 19.0 else 1
    nx = max(1, min(3, int((L + 1.0) // (std_l + 3.5)))) if L >= 36.0 else 1
    bay_l = L / nx
    bay_w = W / ny
    draw_l = min(std_l, max(6.0, bay_l - min(1.6, bay_l * 0.08)))
    draw_w = min(std_w, max(3.5, bay_w - min(1.2, bay_w * 0.10)))
    lw = _line_w(min(draw_l / std_l, draw_w / std_w))
    cx, cy = draw_l / 2.0, draw_w / 2.0

    line_parts = []
    net_parts = []
    for ix in range(nx):
        for iy in range(ny):
            ox_i = -L / 2.0 + (ix + 0.5) * bay_l
            oy_i = -W / 2.0 + (iy + 0.5) * bay_w
            for ln in (_rect_line(-cx, -cy, cx, cy, lw), _stroke((0, -cy), (0, cy), lw)):
                line_parts.append(affine_transform(ln, [1, 0, 0, 1, ox_i, oy_i]))
            net = _stroke((0, -cy - 0.4), (0, cy + 0.4), max(0.42, min(0.55, draw_w * 0.06)))
            net_parts.append(affine_transform(net, [1, 0, 0, 1, ox_i, oy_i]))
    return {
        "sports_sand": [base],
        "sports_line": [unary_union(line_parts)],
        "sports_net": [unary_union(net_parts)],
    }


def _gen_track(L: float, W: float) -> dict[str, list]:
    outer = _stadium_poly(L, W)
    track_w = min(9.5, W * 0.22, L * 0.14)
    inner_L = max(2.0, L - 2.0 * track_w)
    inner_W = max(2.0, W - 2.0 * track_w)
    if W < 26.0 or inner_L < 12.0 or inner_W < 6.0:
        # Thin / non-stadium track polygon: render clean brick-red track only (no lane lines)
        return {"sports_track": [outer]}
    inner = _stadium_poly(inner_L, inner_W)
    track_surf = outer.difference(inner)
    return {"sports_track": [track_surf], "sports_turf": [inner]}


def generate_sport_layers(kind: str, opts: dict, L: float, W: float) -> dict[str, list[Polygon]]:
    """Generate local-frame polygons (long axis X, origin center) keyed by material name."""
    if kind == "soccer":
        return _gen_soccer(L, W)
    if kind == "american_football":
        return _gen_football(L, W)
    if kind == "baseball":
        return _gen_baseball(L, W, softball=bool(opts.get("softball")))
    if kind == "tennis":
        return _gen_tennis(L, W, surface=str(opts.get("surface") or ""), court_color=str(opts.get("court_color") or ""), pickleball=False)
    if kind == "pickleball":
        return _gen_tennis(L, W, surface=str(opts.get("surface") or ""), court_color="green", pickleball=True)
    if kind == "basketball":
        return _gen_basketball(L, W)
    if kind == "beachvolleyball":
        return _gen_beachvolleyball(L, W)
    if kind == "track":
        return _gen_track(L, W)
    return {}


# ---------------------------------------------------------------------------
# World-space assembly + tessellation
# ---------------------------------------------------------------------------

def _to_world(local_geom: BaseGeometry, ox: float, oy: float, theta: float) -> BaseGeometry:
    c, s = math.cos(theta), math.sin(theta)
    return affine_transform(local_geom, [c, -s, s, c, ox, oy])


def _clean_union(geoms: list) -> BaseGeometry | None:
    if not geoms:
        return None
    non_empty = [g for g in geoms if g is not None and not g.is_empty]
    if not non_empty:
        return None
    u = unary_union(non_empty)
    if u.is_empty:
        return None
    if not u.is_valid:
        u = u.buffer(0)
    return u if not u.is_empty else None


def build_sports_layers(
    sports_gdf,
    *,
    crs_metric: str,
    active_poly: BaseGeometry | None,
    subtract_geom: BaseGeometry | None,
    sample_z_rel: Callable,
    cx: float,
    cy: float,
    poly_to_3d_tris: Callable,
    min_area_override: float | None = None,
) -> dict:
    """Build oriented sports layer triangles + playing-surface union for tree exclusion.

    ``sports_gdf`` must contain full world geometries (not clipped to a single cell) so OBB
    orientation and procedural markings are identical across cell seams.
    """
    if sports_gdf is None or len(sports_gdf) == 0:
        return {
            "sports_layers": {},
            "playing_surface_union": None,
            "sports_count": 0,
            "sports_by_kind": {},
        }

    # Ensure metric CRS
    if sports_gdf.crs is not None and str(sports_gdf.crs) != str(crs_metric):
        sports_gdf = sports_gdf.to_crs(crs_metric)

    layer_geoms: dict[str, list[BaseGeometry]] = {}
    play_footprints: list[Polygon] = []
    kind_counts: Counter[str] = Counter()
    sports_count = 0

    valid_sports = list(iter_valid_sports(sports_gdf))
    tennis_polys = [part for _idx, _cls, _tags, part, kind, _opts in valid_sports if kind == "tennis"]
    tennis_union = unary_union(tennis_polys).buffer(0) if tennis_polys else None

    for _idx, cls_val, tags, part, kind, opts in valid_sports:
        if min_area_override is not None and part.area < min_area_override:
            continue
        # Seam optimization: skip polygons whose full OBB misses active cell completely
        try:
            ox, oy, L, W, theta = compute_obb(part)
        except Exception:
            continue
        if L < 2.0 or W < 2.0:
            continue
        # Track uses filled outer hull so ring-only Overture polygons still get a green infield
        base_clip = Polygon(part.exterior) if kind == "track" else part
        if not base_clip.is_valid:
            base_clip = base_clip.buffer(0)
            if base_clip.is_empty:
                continue

        # Skip if polygon is far outside active cell (keep preservation halo margin)
        if active_poly is not None:
            if not base_clip.intersects(active_poly.buffer(2.0)):
                # Still contribute to tree exclusion only if it could touch the cell? No; tree check is point-in-cell.
                continue

        sports_count += 1
        kind_counts[kind] += 1
        # Exclude trees on the whole playing surface (track outer hull includes infield)
        play_footprints.append(base_clip.buffer(1.2, quad_segs=2))

        if kind == "baseball":
            # Detect real home-plate corner & centerfield axis directly from wedge/chamfer geometry
            hx, hy, theta_cf, cf_depth, lf_len, rf_len = compute_baseball_frame(base_clip)
            bb_layers = _gen_baseball_oriented(cf_depth, lf_len, rf_len, softball=bool(opts.get("softball")))
            overlay_clip = base_clip.buffer(-0.4)
            if overlay_clip.is_empty:
                overlay_clip = base_clip
            turf_wg = base_clip.intersection(active_poly) if active_poly is not None else base_clip
            if not turf_wg.is_empty:
                layer_geoms.setdefault("sports_turf", []).append(turf_wg)
            for mat_key, plist in bb_layers.items():
                for g in plist:
                    if g is None or g.is_empty:
                        continue
                    wg = _to_world(g, hx, hy, theta_cf).intersection(overlay_clip)
                    if wg is None or wg.is_empty:
                        continue
                    if active_poly is not None:
                        wg = wg.intersection(active_poly)
                    if wg is None or wg.is_empty:
                        continue
                    layer_geoms.setdefault(mat_key, []).append(wg)
            continue

        local_layers = generate_sport_layers(kind, opts, L, W)
        if not local_layers:
            continue

        # Dual-lined tennis/pickleball pad: skip green fill when overlapping a blue tennis court
        skip_green_fill = (
            kind == "pickleball"
            and tennis_union is not None
            and base_clip.area > 0.0
            and base_clip.intersection(tennis_union).area >= 0.40 * base_clip.area
        )

        base_keys = {"sports_turf", "sports_sand", "sports_track", "sports_court_blue", "sports_court_green", "sports_court_red"}
        for mat_key, plist in local_layers.items():
            if skip_green_fill and mat_key == "sports_court_green":
                continue
            for g in plist:
                if g is None or g.is_empty:
                    continue
                if kind == "track":
                    # Track ring + green infield both come from local stadium geometry
                    wg = _to_world(g, ox, oy, theta).intersection(base_clip)
                elif mat_key in base_keys:
                    # Base surface uses the full Overture footprint
                    wg = base_clip
                else:
                    # Internal markings/clay/turf overlays oriented inside the footprint
                    wg = _to_world(g, ox, oy, theta).intersection(base_clip)
                if wg is None or wg.is_empty:
                    continue
                if active_poly is not None:
                    wg = wg.intersection(active_poly)
                if wg is None or wg.is_empty:
                    continue
                layer_geoms.setdefault(mat_key, []).append(wg)

    # Tessellate per material layer
    sports_layers: dict[str, list] = {}
    fill_keys = {
        "sports_turf", "sports_turf_dark", "sports_clay", "sports_clay_dark",
        "sports_track", "sports_court_blue", "sports_court_green",
        "sports_court_red", "sports_sand",
    }
    for mat_key, glist in layer_geoms.items():
        u = _clean_union(glist)
        if u is None:
            continue
        if active_poly is not None:
            u = u.intersection(active_poly)
            if u.is_empty:
                continue
        if mat_key in fill_keys:
            tris = poly_to_3d_tris(
                u, sample_z_rel, cx, cy,
                max_seg_m=5.0, max_edge_m=7.0, terrain_tol_m=0.06,
            )
        else:
            tris = poly_to_3d_tris(
                u, sample_z_rel, cx, cy,
                max_seg_m=3.5, max_edge_m=5.5, terrain_tol_m=0.05,
            )
        if tris:
            sports_layers[mat_key] = tris

    playing_surface_union = unary_union(play_footprints).buffer(0) if play_footprints else None
    return {
        "sports_layers": sports_layers,
        "playing_surface_union": playing_surface_union,
        "sports_count": sports_count,
        "sports_by_kind": dict(kind_counts),
    }
