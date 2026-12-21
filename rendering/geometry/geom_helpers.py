"""Shared 2D/3D geometry, triangulation, and elevation-splitting helpers."""

from __future__ import annotations

import json
import re

import geopandas as gpd
import numpy as np
from shapely import constrained_delaunay_triangles, contains_xy, segmentize
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, substring, unary_union

from rendering.common.geo_utils import clean_str as _clean_str, densify_line as _densify_line

__all__ = [
    "_clean_ring",
    "_clean_str",
    "_col_list",
    "_densify_line",
    "_elevate_water_crossings",
    "_extend_line_end",
    "_parse_between",
    "_poly_to_3d_tris",
    "_polygon_to_dict",
    "_refine_tris_against_terrain",
    "_smoothstep_deck_lift",
    "_split_line_by_levels",
    "_subdivide_long_tris",
    "_union_elevated_lines_geom",
    "_union_lines_geom",
]


def _clean_ring(coords) -> list[list[float]]:
    """Return 2D [[x, y], ...] ring with closing duplicate removed."""
    pts = [[round(float(x), 3), round(float(y), 3)] for x, y in coords]
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts


def _col_list(gdf: gpd.GeoDataFrame, col: str, default=None) -> list:
    """Return a plain Python list for column `col` (or repeated `default`) to avoid slow iterrows."""
    if col in gdf.columns:
        return gdf[col].tolist()
    return [default] * len(gdf)


def _polygon_to_dict(poly: Polygon, z_base: float, extra: dict) -> dict | None:
    """Convert a Shapely Polygon to scene JSON dict (including roof_tris if holed)."""
    ext = _clean_ring(poly.exterior.coords)
    if len(ext) < 3:
        return None
    holes = [_clean_ring(r.coords) for r in poly.interiors]
    holes = [h for h in holes if len(h) >= 3]
    rec = {
        "exterior": ext,
        "holes": holes,
        "z_base": round(float(z_base), 3),
    }
    if holes:
        tris_geom = constrained_delaunay_triangles(poly)
        tris: list[list[list[float]]] = []
        for g in getattr(tris_geom, "geoms", [tris_geom]):
            if isinstance(g, Polygon):
                ring = _clean_ring(g.exterior.coords)
                if len(ring) == 3:
                    tris.append(ring)
        rec["roof_tris"] = tris
    rec.update(extra)
    return rec


def _subdivide_long_tris(
    tris: list[list[tuple[float, float]]],
    max_edge_m: float = 10.0,
    max_passes: int = 5,
) -> list[list[tuple[float, float]]]:
    """Split triangles with edges > max_edge_m across their longest-edge midpoint."""
    max_d2 = max_edge_m * max_edge_m
    cur = tris
    for _ in range(max_passes):
        nxt: list[list[tuple[float, float]]] = []
        changed = False
        for tri in cur:
            p0, p1, p2 = tri
            d01 = (p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2
            d12 = (p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2
            d20 = (p0[0] - p2[0]) ** 2 + (p0[1] - p2[1]) ** 2
            if max(d01, d12, d20) <= max_d2:
                nxt.append(tri)
                continue
            changed = True
            if d01 >= d12 and d01 >= d20:
                mid = ((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5)
                nxt.extend([[p0, mid, p2], [mid, p1, p2]])
            elif d12 >= d01 and d12 >= d20:
                mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
                nxt.extend([[p0, p1, mid], [p0, mid, p2]])
            else:
                mid = ((p2[0] + p0[0]) * 0.5, (p2[1] + p0[1]) * 0.5)
                nxt.extend([[p0, p1, mid], [mid, p1, p2]])
        cur = nxt
        if not changed:
            break
    return cur


def _elevate_water_crossings(
    xs: list[float] | np.ndarray,
    ys: list[float] | np.ndarray,
    zs: np.ndarray,
    water_geom,
    clearance_m: float = 3.2,
) -> np.ndarray:
    """Keep roads/walkways crossing wide water bodies elevated level above banks."""
    if water_geom is None or len(xs) == 0:
        return zs
    xs_arr = np.asarray(xs, dtype=float)
    ys_arr = np.asarray(ys, dtype=float)
    over = contains_xy(water_geom, xs_arr, ys_arr)
    if not np.any(over):
        return zs
    out_z = zs.copy()
    n = len(xs_arr)
    i = 0
    while i < n:
        if not over[i]:
            i += 1
            continue
        j = i
        while j < n and over[j]:
            j += 1
        z_start = float(zs[i - 1]) if i > 0 else float(zs[j] if j < n else zs[i])
        z_end = float(zs[j]) if j < n else z_start
        span = max(1, (j - i) + 1)
        for k in range(i, j):
            t = (k - (i - 1)) / span
            bridge_z = z_start + (z_end - z_start) * t + clearance_m
            if bridge_z > out_z[k]:
                out_z[k] = bridge_z
        i = j
    return out_z


def _parse_between(raw) -> tuple[float, float]:
    """Parse Overture linear-reference 'between' bounds (null, list, or stringified array)."""
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return 0.0, 1.0
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        a, b = float(raw[0]), float(raw[1])
    else:
        nums = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", str(raw))
        if len(nums) < 2:
            return 0.0, 1.0
        a, b = float(nums[0]), float(nums[1])
    a = max(0.0, min(1.0, a))
    b = max(0.0, min(1.0, b))
    return (a, b) if a <= b else (b, a)


def _split_line_by_levels(
    ln: LineString,
    level_rules_val,
    flags_val,
) -> list[tuple[LineString, int, bool, bool, bool]]:
    """Split a LineString by Overture level_rules & bridge/tunnel flags.

    Returns [(segment, level_int, is_tunnel, ramp_start, ramp_end), ...].
    """
    lr_str = _clean_str(level_rules_val)
    fl_str = _clean_str(flags_val)
    if not lr_str and not fl_str:
        return [(ln, 0, False, False, False)]

    try:
        l_rules = json.loads(lr_str) if (lr_str and lr_str.startswith("[")) else []
    except Exception:
        l_rules = []
    try:
        f_rules = json.loads(fl_str) if (fl_str and fl_str.startswith("[")) else []
    except Exception:
        f_rules = []

    if not l_rules and not f_rules:
        return [(ln, 0, False, False, False)]

    bps = {0.0, 1.0}
    parsed_lr: list[tuple[float, float, int]] = []
    for r in l_rules:
        if not isinstance(r, dict):
            continue
        a, b = _parse_between(r.get("between"))
        if b - a <= 1e-5:
            continue
        try:
            v = int(r.get("value") or 0)
        except Exception:
            v = 0
        parsed_lr.append((a, b, v))
        if 0.0 < a < 1.0:
            bps.add(round(a, 6))
        if 0.0 < b < 1.0:
            bps.add(round(b, 6))

    parsed_fl: list[tuple[float, float, str]] = []
    for r in f_rules:
        if not isinstance(r, dict):
            continue
        a, b = _parse_between(r.get("between"))
        if b - a <= 1e-5:
            continue
        vals_s = str(r.get("values") or "").lower()
        parsed_fl.append((a, b, vals_s))
        if 0.0 < a < 1.0:
            bps.add(round(a, 6))
        if 0.0 < b < 1.0:
            bps.add(round(b, 6))

    sorted_bps = sorted(bps)
    merged: list[list] = []
    for i in range(len(sorted_bps) - 1):
        a, b = sorted_bps[i], sorted_bps[i + 1]
        if b - a <= 1e-4:
            continue
        mid = 0.5 * (a + b)
        lvl = 0
        for ra, rb, rv in parsed_lr:
            if ra <= mid <= rb:
                lvl = rv
        is_tun = lvl < 0
        is_br = False
        for fa, fb, fvals in parsed_fl:
            if fa <= mid <= fb:
                if "is_tunnel" in fvals:
                    is_tun = True
                if "is_bridge" in fvals:
                    is_br = True
        if not is_tun and is_br and lvl == 0:
            lvl = 1
        lvl_eff = max(0, min(4, lvl)) if not is_tun else -1
        if merged and merged[-1][2] == lvl_eff and merged[-1][3] == is_tun:
            merged[-1][1] = b
        else:
            merged.append([a, b, lvl_eff, is_tun])

    out: list[tuple[LineString, int, bool, bool, bool]] = []
    for idx_m, (a, b, lvl_eff, is_tun) in enumerate(merged):
        prev_lvl = merged[idx_m - 1][2] if idx_m > 0 else lvl_eff
        next_lvl = merged[idx_m + 1][2] if idx_m + 1 < len(merged) else lvl_eff
        ramp_start = lvl_eff > 0 and 0 <= prev_lvl < lvl_eff
        ramp_end = lvl_eff > 0 and 0 <= next_lvl < lvl_eff
        sub = ln if (a <= 1e-5 and b >= 1.0 - 1e-5) else substring(ln, a, b, normalized=True)
        if isinstance(sub, LineString) and sub.length >= 0.8:
            out.append((sub, lvl_eff, is_tun, ramp_start, ramp_end))
    return out


def _smoothstep_deck_lift(
    xs: list[float] | np.ndarray,
    ys: list[float] | np.ndarray,
    lvl: int,
    trans_xy_by_lvl: dict[int, tuple[np.ndarray, np.ndarray]],
    deck_step_m: float = 4.6,
    ramp_len_m: float = 24.0,
    touchdown_sink_m: float = 0.0,
) -> np.ndarray:
    """Compute smooth vertical deck lift (m) for elevated tier lvl with ramp transitions."""
    xs_arr = np.asarray(xs, dtype=float)
    ys_arr = np.asarray(ys, dtype=float)
    if lvl <= 0 or len(xs_arr) == 0:
        return np.zeros(len(xs_arr), dtype=float)
    base_hi = float(lvl) * deck_step_m
    trans = trans_xy_by_lvl.get(lvl)
    if trans is None or len(trans[0]) == 0:
        return np.full(len(xs_arr), base_hi, dtype=float)
    tx_arr, ty_arr = trans
    dx = xs_arr[:, None] - tx_arr[None, :]
    dy = ys_arr[:, None] - ty_arr[None, :]
    d_min = np.sqrt(np.min(dx * dx + dy * dy, axis=1))
    t = np.clip(d_min / ramp_len_m, 0.0, 1.0)
    smooth = t * t * (3.0 - 2.0 * t)
    base_lo = -float(touchdown_sink_m) if lvl == 1 else float(lvl - 1) * deck_step_m
    return base_lo + (base_hi - base_lo) * smooth


def _refine_tris_against_terrain(
    tris: list[list[tuple[float, float]]],
    sample_z_rel,
    terrain_tol_m: float,
    max_passes: int = 4,
) -> list[list[tuple[float, float]]]:
    """Adaptively split surface triangles whose edges/centroid dip below the terrain grid."""
    if not tris or terrain_tol_m <= 0.0:
        return tris
    cur = tris
    min_edge2 = 1.5 * 1.5
    for _ in range(max_passes):
        p0_list = [tri[0] for tri in cur]
        p1_list = [tri[1] for tri in cur]
        p2_list = [tri[2] for tri in cur]
        n = len(cur)

        vxs = np.array(
            [p[0] for p in p0_list] + [p[0] for p in p1_list] + [p[0] for p in p2_list],
            dtype=float,
        )
        vys = np.array(
            [p[1] for p in p0_list] + [p[1] for p in p1_list] + [p[1] for p in p2_list],
            dtype=float,
        )
        vzs = sample_z_rel(vxs, vys)
        z0 = vzs[:n]
        z1 = vzs[n : 2 * n]
        z2 = vzs[2 * n :]

        m01_x = 0.5 * (vxs[:n] + vxs[n : 2 * n])
        m01_y = 0.5 * (vys[:n] + vys[n : 2 * n])
        m12_x = 0.5 * (vxs[n : 2 * n] + vxs[2 * n :])
        m12_y = 0.5 * (vys[n : 2 * n] + vys[2 * n :])
        m20_x = 0.5 * (vxs[2 * n :] + vxs[:n])
        m20_y = 0.5 * (vys[2 * n :] + vys[:n])
        cen_x = (vxs[:n] + vxs[n : 2 * n] + vxs[2 * n :]) / 3.0
        cen_y = (vys[:n] + vys[n : 2 * n] + vys[2 * n :]) / 3.0

        txs = np.concatenate([m01_x, m12_x, m20_x, cen_x])
        tys = np.concatenate([m01_y, m12_y, m20_y, cen_y])
        tzs = sample_z_rel(txs, tys)

        poke = np.maximum.reduce(
            [
                np.abs(tzs[:n] - 0.5 * (z0 + z1)),
                np.abs(tzs[n : 2 * n] - 0.5 * (z1 + z2)),
                np.abs(tzs[2 * n : 3 * n] - 0.5 * (z2 + z0)),
                np.abs(tzs[3 * n :] - (z0 + z1 + z2) / 3.0),
            ]
        )

        nxt: list[list[tuple[float, float]]] = []
        changed = False
        for i, tri in enumerate(cur):
            if poke[i] <= terrain_tol_m:
                nxt.append(tri)
                continue
            p0, p1, p2 = tri
            d01 = (p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2
            d12 = (p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2
            d20 = (p0[0] - p2[0]) ** 2 + (p0[1] - p2[1]) ** 2
            if max(d01, d12, d20) <= min_edge2:
                nxt.append(tri)
                continue
            changed = True
            if d01 >= d12 and d01 >= d20:
                mid = ((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5)
                nxt.extend([[p0, mid, p2], [mid, p1, p2]])
            elif d12 >= d01 and d12 >= d20:
                mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
                nxt.extend([[p0, p1, mid], [p0, mid, p2]])
            else:
                mid = ((p2[0] + p0[0]) * 0.5, (p2[1] + p0[1]) * 0.5)
                nxt.extend([[p0, p1, mid], [mid, p1, p2]])
        cur = nxt
        if not changed:
            break
    return cur


def _poly_to_3d_tris(
    geom,
    sample_z_rel,
    cx: float,
    cy: float,
    max_seg_m: float = 5.0,
    bridge_water_geom=None,
    clearance_m: float = 3.2,
    z_lift_fn=None,
    max_edge_m: float = 10.0,
    terrain_tol_m: float = 0.0,
) -> list[list[list[float]]]:
    """Segmentize, triangulate, and subdivide a unioned 2D surface so terrain never pokes through."""
    if geom is None or geom.is_empty:
        return []
    dense = segmentize(geom, max_segment_length=max_seg_m)
    tris_geom = constrained_delaunay_triangles(dense)
    tri_polys = [
        g for g in getattr(tris_geom, "geoms", [tris_geom]) if isinstance(g, Polygon)
    ]

    raw_tris: list[list[tuple[float, float]]] = []
    for tp in tri_polys:
        ring = [(float(x), float(y)) for x, y in tp.exterior.coords]
        if len(ring) >= 2 and ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) == 3:
            raw_tris.append(ring)

    valid_tris = _subdivide_long_tris(raw_tris, max_edge_m=max_edge_m, max_passes=5)
    if terrain_tol_m > 0.0:
        valid_tris = _refine_tris_against_terrain(valid_tris, sample_z_rel, terrain_tol_m=terrain_tol_m)
    all_pts = [pt for tri in valid_tris for pt in tri]
    if not all_pts:
        return []
    xs_arr = np.array([p[0] for p in all_pts], dtype=float)
    ys_arr = np.array([p[1] for p in all_pts], dtype=float)
    zs = sample_z_rel(xs_arr, ys_arr)
    if z_lift_fn is not None:
        zs = zs + z_lift_fn(xs_arr, ys_arr)
    if bridge_water_geom is not None:
        over = contains_xy(bridge_water_geom, xs_arr, ys_arr)
        if np.any(over):
            w_bnd = bridge_water_geom.boundary
            over_idx = np.where(over)[0]
            bx_list = []
            by_list = []
            for idx_v in over_idx:
                np_pt = nearest_points(Point(float(xs_arr[idx_v]), float(ys_arr[idx_v])), w_bnd)[1]
                bx_list.append(float(np_pt.x))
                by_list.append(float(np_pt.y))
            bank_zs = sample_z_rel(bx_list, by_list) + clearance_m
            zs[over_idx] = np.maximum(zs[over_idx], bank_zs)
    out_tris: list[list[list[float]]] = []
    for idx_tri, ring in enumerate(valid_tris):
        z_slice = zs[idx_tri * 3 : idx_tri * 3 + 3]
        out_tris.append(
            [
                [round(pt[0] - cx, 3), round(pt[1] - cy, 3), round(float(zv), 3)]
                for pt, zv in zip(ring, z_slice)
            ]
        )
    return out_tris


def _union_lines_geom(lines_with_widths: list[tuple[LineString, float]], cap_style: str = "round"):
    """Build a valid simplified 2D union polygon from buffered line segments."""
    bufs = [
        ln.buffer(hw, quad_segs=5, cap_style=cap_style, join_style="round")
        for ln, hw in lines_with_widths
        if ln.length >= 0.5
    ]
    if not bufs:
        return None
    return unary_union(bufs).buffer(0).simplify(0.20, preserve_topology=True)


def _union_elevated_lines_geom(
    lines_with_widths: list[tuple[LineString, float]],
    trans_pts: list[tuple[float, float]],
):
    """Buffer elevated decks with flat ramp touchdowns and rounded internal L1<->L1 bends."""
    bufs = [
        ln.buffer(hw, quad_segs=5, cap_style="flat", join_style="round")
        for ln, hw in lines_with_widths
        if ln.length >= 0.5
    ]
    if not bufs:
        return None

    end_info: dict[tuple[int, int], list] = {}
    for ln, hw in lines_with_widths:
        if ln.length < 0.5:
            continue
        for pt in (ln.coords[0], ln.coords[-1]):
            key = (int(round(pt[0] / 2.0)), int(round(pt[1] / 2.0)))
            if key not in end_info:
                end_info[key] = [1, float(pt[0]), float(pt[1]), float(hw)]
            else:
                end_info[key][0] += 1
                if hw > end_info[key][3]:
                    end_info[key][3] = float(hw)

    for cnt, px, py, hw in end_info.values():
        if cnt < 2:
            continue
        if any((px - tx) ** 2 + (py - ty) ** 2 <= 16.0 for tx, ty in trans_pts):
            continue
        bufs.append(Point(px, py).buffer(hw, quad_segs=5))

    return unary_union(bufs).buffer(0).simplify(0.20, preserve_topology=True)


def _extend_line_end(ln: LineString, extend_start: bool, extend_end: bool, dist_m: float = 6.0) -> LineString:
    """Extend a LineString along its start/end tangent so tunnel portals tuck cleanly under overpasses."""
    coords = list(ln.coords)
    if len(coords) < 2:
        return ln
    if extend_start:
        dx = float(coords[0][0] - coords[1][0])
        dy = float(coords[0][1] - coords[1][1])
        L = float(np.hypot(dx, dy))
        if L > 1e-4:
            coords.insert(0, (float(coords[0][0]) + (dx / L) * dist_m, float(coords[0][1]) + (dy / L) * dist_m))
    if extend_end:
        dx = float(coords[-1][0] - coords[-2][0])
        dy = float(coords[-1][1] - coords[-2][1])
        L = float(np.hypot(dx, dy))
        if L > 1e-4:
            coords.append((float(coords[-1][0]) + (dx / L) * dist_m, float(coords[-1][1]) + (dy / L) * dist_m))
    return LineString(coords)

