"""Export a centered, terrain-draped metric 3D scene JSON from GeoPackage + DEM."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
from pyproj import Transformer
import rasterio
from rasterio.windows import Window, from_bounds as window_from_bounds
from shapely import constrained_delaunay_triangles, contains_xy, dwithin, points, segmentize
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import nearest_points, substring, unary_union

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import compute_bboxes, load_config, resolve_path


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


def _clean_str(val) -> str | None:
    """Return stripped string or None when value is null/NaN/placeholder."""
    if val is None:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "n/a", "<na>"):
        return None
    return s


def _densify_line(line: LineString, step_m: float = 15.0) -> list[tuple[float, float]]:
    """Sample vertices along a LineString at most step_m apart so ribbons hug terrain."""
    length = line.length
    if length <= step_m or length == 0:
        return [(float(x), float(y)) for x, y in line.coords]
    n_steps = max(2, int(np.ceil(length / step_m)) + 1)
    dists = np.linspace(0.0, length, n_steps)
    return [(float(pt.x), float(pt.y)) for pt in (line.interpolate(d) for d in dists)]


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


def _metric_bbox_to_crs_bounds(
    bbox_metric: tuple[float, float, float, float],
    crs_metric: str,
    target_crs: str,
) -> tuple[float, float, float, float]:
    """Project all 4 corners of a metric bbox into `target_crs` and return outer envelope."""
    if str(target_crs) == str(crs_metric):
        return (
            float(bbox_metric[0]),
            float(bbox_metric[1]),
            float(bbox_metric[2]),
            float(bbox_metric[3]),
        )
    xf = Transformer.from_crs(crs_metric, str(target_crs), always_xy=True)
    pts = [
        xf.transform(x, y)
        for x in (bbox_metric[0], bbox_metric[2])
        for y in (bbox_metric[1], bbox_metric[3])
    ]
    return (
        min(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[0] for p in pts),
        max(p[1] for p in pts),
    )


def _read_raster_window(
    src: rasterio.DatasetReader,
    bbox_metric: tuple[float, float, float, float],
    crs_metric: str,
    indexes: int | list[int],
    *,
    pad_px: int = 4,
    min_size: int = 1,
):
    """Read a padded, clamped raster window covering `bbox_metric` plus its transform."""
    rminx, rminy, rmaxx, rmaxy = _metric_bbox_to_crs_bounds(bbox_metric, crs_metric, str(src.crs))
    win = window_from_bounds(rminx, rminy, rmaxx, rmaxy, transform=src.transform)
    col_off = max(0, int(np.floor(win.col_off)) - pad_px)
    row_off = max(0, int(np.floor(win.row_off)) - pad_px)
    col_end = min(src.width, int(np.ceil(win.col_off + win.width)) + pad_px)
    row_end = min(src.height, int(np.ceil(win.row_off + win.height)) + pad_px)
    if (col_end - col_off) < min_size or (row_end - row_off) < min_size:
        return None, None
    clamped = Window(col_off, row_off, col_end - col_off, row_end - row_off)
    return src.read(indexes, window=clamped), src.window_transform(clamped)


def export_scene(
    cfg: dict,
    clip_bbox_metric: tuple[float, float, float, float] | None = None,
    origin_override: tuple[float, float] | None = None,
    z_min_override: float | None = None,
    z_mean_override: float | None = None,
    out_path_override: Path | None = None,
    layers: set[str] | list[str] | tuple[str, ...] | None = None,
) -> Path:
    """Build centered metric scene JSON for headless Blender rendering (full or chunked cell)."""
    t_exp_start = time.perf_counter()
    layer_set = set(layers) if layers is not None else None
    traffic_only = layer_set is not None and layer_set.issubset({"roads", "local_roads", "tram_lines", "water"})
    project_id = cfg["project_id"]
    gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
    dem_path = resolve_path(cfg["outputs"]["dem"])
    crs_metric = cfg["crs_metric"]

    core_bbox, buffered_bbox = compute_bboxes(cfg)
    core_poly = gpd.GeoSeries([box(*core_bbox)], crs="EPSG:4326").to_crs(crs_metric).iloc[0]
    buf_poly = gpd.GeoSeries([box(*buffered_bbox)], crs="EPSG:4326").to_crs(crs_metric).iloc[0]

    minx, miny, maxx, maxy = core_poly.bounds
    cx = float(origin_override[0]) if origin_override is not None else (minx + maxx) / 2.0
    cy = float(origin_override[1]) if origin_override is not None else (miny + maxy) / 2.0
    core_w = maxx - minx
    core_h = maxy - miny

    if clip_bbox_metric is not None:
        bminx, bminy, bmaxx, bmaxy = (float(v) for v in clip_bbox_metric)
        active_poly = box(bminx, bminy, bmaxx, bmaxy)
    else:
        bminx, bminy, bmaxx, bmaxy = buf_poly.bounds
        active_poly = buf_poly

    grid_pad_m = 160.0 if clip_bbox_metric is not None else 750.0
    if clip_bbox_metric is not None:
        # Snap terrain grid to a global 12 m lattice so adjacent cells share identical vertices across seams
        grid_step_m = 12.0
        gx_min = math.floor((bminx - grid_pad_m) / grid_step_m) * grid_step_m
        gx_max = math.ceil((bmaxx + grid_pad_m) / grid_step_m) * grid_step_m
        gy_min = math.floor((bminy - grid_pad_m) / grid_step_m) * grid_step_m
        gy_max = math.ceil((bmaxy + grid_pad_m) / grid_step_m) * grid_step_m
        gx_world = np.arange(gx_min, gx_max + 0.5 * grid_step_m, grid_step_m, dtype=float)
        gy_world = np.arange(gy_min, gy_max + 0.5 * grid_step_m, grid_step_m, dtype=float)
    else:
        grid_n_full = 140
        gx_world = np.linspace(bminx - grid_pad_m, bmaxx + grid_pad_m, grid_n_full)
        gy_world = np.linspace(bminy - grid_pad_m, bmaxy + grid_pad_m, grid_n_full)
    nx_g = len(gx_world)
    ny_g = len(gy_world)

    # Open DEM, lightly smooth pixel micro-noise, and build exact bilinear terrain grid
    with rasterio.open(dem_path) as dem_src:
        dem_nodata = dem_src.nodata
        if clip_bbox_metric is not None and z_min_override is not None and z_mean_override is not None:
            dem_query_bbox = (float(gx_world[0]), float(gy_world[0]), float(gx_world[-1]), float(gy_world[-1]))
            win_arr, win_tf = _read_raster_window(
                dem_src, dem_query_bbox, crs_metric, 1, pad_px=6, min_size=2
            )
            if win_arr is not None:
                dem_arr = win_arr.astype(np.float64)
                dem_transform = win_tf
            else:
                dem_arr = dem_src.read(1).astype(np.float64)
                dem_transform = dem_src.transform
            z_min_m = float(z_min_override)
            z_mean_rel = float(z_mean_override)
            valid_mask = np.isfinite(dem_arr) if dem_nodata is None else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
        else:
            dem_arr = dem_src.read(1).astype(np.float64)
            dem_transform = dem_src.transform
            valid_mask = np.isfinite(dem_arr) if dem_nodata is None else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
            dem_z_min = float(dem_arr[valid_mask].min()) if valid_mask.any() else 0.0
            dem_z_mean_rel = float(dem_arr[valid_mask].mean() - dem_z_min) if valid_mask.any() else 10.0
            z_min_m = float(z_min_override) if z_min_override is not None else dem_z_min
            z_mean_rel = float(z_mean_override) if z_mean_override is not None else dem_z_mean_rel

        dem_clean = np.where(valid_mask, dem_arr - z_min_m, z_mean_rel)
        for _ in range(2):
            p = np.pad(dem_clean, 1, mode="edge")
            dem_clean = (
                p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
                + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
                + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
            ) / 9.0
        dem_crs = str(dem_src.crs)
        dem_inv = ~dem_transform
        dem_h, dem_w = dem_clean.shape

    to_dem = Transformer.from_crs(crs_metric, dem_crs, always_xy=True)

    def _sample_dem_bilinear(world_xs: np.ndarray, world_ys: np.ndarray) -> np.ndarray:
        dxs, dys = to_dem.transform(world_xs, world_ys)
        cols, rows = dem_inv * (np.asarray(dxs), np.asarray(dys))
        c0 = np.clip(np.floor(cols).astype(int), 0, dem_w - 2)
        r0 = np.clip(np.floor(rows).astype(int), 0, dem_h - 2)
        fc = np.clip(cols - c0, 0.0, 1.0)
        fr = np.clip(rows - r0, 0.0, 1.0)
        v00 = dem_clean[r0, c0]
        v10 = dem_clean[r0, c0 + 1]
        v01 = dem_clean[r0 + 1, c0]
        v11 = dem_clean[r0 + 1, c0 + 1]
        return (1 - fr) * ((1 - fc) * v00 + fc * v10) + fr * ((1 - fc) * v01 + fc * v11)

    available_layers = {row[0] for row in pyogrio.list_layers(gpkg_path)}
    bbox_by_crs: dict[str, tuple[float, float, float, float]] = {}

    def _read(name: str, clip_geoms: bool = False) -> gpd.GeoDataFrame:
        if name not in available_layers:
            return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs_metric)
        if clip_bbox_metric is not None:
            info = pyogrio.read_info(gpkg_path, layer=name)
            layer_crs = str(info.get("crs") or "EPSG:4326")
            layer_bbox = bbox_by_crs.get(layer_crs)
            if layer_bbox is None:
                layer_bbox = _metric_bbox_to_crs_bounds(clip_bbox_metric, crs_metric, layer_crs)
                bbox_by_crs[layer_crs] = layer_bbox
            gdf = gpd.read_file(gpkg_path, layer=name, bbox=layer_bbox, engine="pyogrio")
        else:
            gdf = gpd.read_file(gpkg_path, layer=name, engine="pyogrio")
        if len(gdf) == 0:
            return gdf.set_crs(crs_metric, allow_override=True)
        gdf = gdf.to_crs(crs_metric)
        if clip_bbox_metric is not None:
            gdf = gdf.cx[bminx:bmaxx, bminy:bmaxy].copy()
            if clip_geoms and len(gdf) > 0:
                gdf["geometry"] = gdf.geometry.intersection(active_poly)
                gdf = gdf[~gdf.geometry.is_empty].copy()
        return gdf

    # 1. Terrain mesh grid (snapped to global 12 m lattice for cells so seams match verbatim)
    gxx, gyy = np.meshgrid(gx_world, gy_world)
    gz = _sample_dem_bilinear(gxx.ravel(), gyy.ravel()).reshape(ny_g, nx_g)
    terrain_grid = {
        "nx": nx_g,
        "ny": ny_g,
        "x_coords": [round(float(x - cx), 3) for x in gx_world],
        "y_coords": [round(float(y - cy), 3) for y in gy_world],
        "z_rows": [[round(float(v), 3) for v in row] for row in gz],
    }

    # All layers sample bilinearly from the exact exported terrain_grid surface
    gx0, gx1 = gx_world[0], gx_world[-1]
    gy0, gy1 = gy_world[0], gy_world[-1]
    dx_g = (gx1 - gx0) / max(1, nx_g - 1)
    dy_g = (gy1 - gy0) / max(1, ny_g - 1)

    def sample_z_rel(world_xs: list[float] | np.ndarray, world_ys: list[float] | np.ndarray) -> np.ndarray:
        if len(world_xs) == 0:
            return np.array([], dtype=float)
        fx = np.clip((np.asarray(world_xs, dtype=float) - gx0) / dx_g, 0.0, nx_g - 1.000001)
        fy = np.clip((np.asarray(world_ys, dtype=float) - gy0) / dy_g, 0.0, ny_g - 1.000001)
        ix = np.floor(fx).astype(int)
        iy = np.floor(fy).astype(int)
        tx = fx - ix
        ty = fy - iy
        z00 = gz[iy, ix]
        z10 = gz[iy, ix + 1]
        z01 = gz[iy + 1, ix]
        z11 = gz[iy + 1, ix + 1]
        return np.where(
            tx >= ty,
            z00 + tx * (z10 - z00) + ty * (z11 - z10),
            z00 + tx * (z11 - z01) + ty * (z01 - z00),
        )

    # Optional public-domain detail guides configured in city.yaml
    dg = cfg.get("detail_guides", {})
    naip_rel = dg.get("naip_path")
    dsm_rel = dg.get("dsm_path")
    naip_path = resolve_path(naip_rel) if naip_rel else None
    dsm_path = resolve_path(dsm_rel) if dsm_rel else None

    guide_query_bbox = (
        (bminx - 32.0, bminy - 32.0, bmaxx + 32.0, bmaxy + 32.0)
        if clip_bbox_metric is not None
        else None
    )

    def _box_blur_2d(arr: np.ndarray, radius: int = 4) -> np.ndarray:
        w = 2 * radius + 1
        p = np.pad(arr, ((0, 0), (radius, radius)), mode="edge")
        cs = np.cumsum(np.pad(p, ((0, 0), (1, 0)), mode="constant"), axis=1)
        h = (cs[:, w:] - cs[:, :-w]) / w
        p2 = np.pad(h, ((radius, radius), (0, 0)), mode="edge")
        cs2 = np.cumsum(np.pad(p2, ((1, 0), (0, 0)), mode="constant"), axis=0)
        return (cs2[w:, :] - cs2[:-w, :]) / w

    naip_query_bbox = (
        (float(gx_world[0]), float(gy_world[0]), float(gx_world[-1]), float(gy_world[-1]))
        if clip_bbox_metric is not None
        else None
    )

    naip_bands = None
    naip_inv = None
    naip_w = naip_h = 0
    to_naip = None
    if not traffic_only and naip_path is not None and naip_path.exists():
        with rasterio.open(naip_path) as n_src:
            if n_src.count >= 4:
                if naip_query_bbox is not None:
                    win_bands, win_tf = _read_raster_window(
                        n_src, naip_query_bbox, crs_metric, [1, 2, 3, 4], pad_px=16, min_size=1
                    )
                    if win_bands is not None:
                        naip_bands = win_bands.astype(np.float32)
                        naip_inv = ~win_tf
                        naip_h, naip_w = naip_bands.shape[1], naip_bands.shape[2]
                        to_naip = Transformer.from_crs(crs_metric, str(n_src.crs), always_xy=True)
                else:
                    naip_bands = n_src.read([1, 2, 3, 4]).astype(np.float32)
                    naip_inv = ~n_src.transform
                    naip_h, naip_w = n_src.height, n_src.width
                    to_naip = Transformer.from_crs(crs_metric, str(n_src.crs), always_xy=True)

    # Derive grass-default imperviousness mask (0 = grass/yard/wooded, 1 = concrete/urban apron) from smoothed NAIP NDVI
    if naip_bands is not None and to_naip is not None:
        ndvi_grid = (naip_bands[3] - naip_bands[0]) / (naip_bands[3] + naip_bands[0] + 1e-5)
        veg_smooth = _box_blur_2d(_box_blur_2d(np.clip(ndvi_grid, 0.0, 0.50), radius=4), radius=4)
        nxs_g, nys_g = to_naip.transform(gxx.ravel(), gyy.ravel())
        cols_g, rows_g = naip_inv * (np.asarray(nxs_g), np.asarray(nys_g))
        c0_g = np.clip(np.floor(cols_g).astype(int), 0, max(0, naip_w - 2))
        r0_g = np.clip(np.floor(rows_g).astype(int), 0, max(0, naip_h - 2))
        fc_g = np.clip(cols_g - c0_g, 0.0, 1.0)
        fr_g = np.clip(rows_g - r0_g, 0.0, 1.0)
        c1_g = np.minimum(c0_g + 1, naip_w - 1)
        r1_g = np.minimum(r0_g + 1, naip_h - 1)
        veg_vals = (
            (1.0 - fr_g) * ((1.0 - fc_g) * veg_smooth[r0_g, c0_g] + fc_g * veg_smooth[r0_g, c1_g])
            + fr_g * ((1.0 - fc_g) * veg_smooth[r1_g, c0_g] + fc_g * veg_smooth[r1_g, c1_g])
        )
        imp_grid = np.clip((0.085 - veg_vals) / (0.085 - 0.035), 0.0, 1.0).reshape(ny_g, nx_g)
        terrain_grid["impervious_rows"] = [[round(float(v), 2) for v in row] for row in imp_grid]

    dsm_arr = None
    dsm_nodata = -9999.0
    dsm_inv = None
    dsm_w = dsm_h = 0
    to_dsm = None
    if not traffic_only and dsm_path is not None and dsm_path.exists():
        with rasterio.open(dsm_path) as ds_src:
            dsm_nodata = ds_src.nodata if ds_src.nodata is not None else -9999.0
            if guide_query_bbox is not None:
                win_dsm, win_tf = _read_raster_window(
                    ds_src, guide_query_bbox, crs_metric, 1, pad_px=4, min_size=1
                )
                if win_dsm is not None:
                    dsm_arr = win_dsm.astype(np.float64)
                    dsm_inv = ~win_tf
                    dsm_h, dsm_w = dsm_arr.shape
                    to_dsm = Transformer.from_crs(crs_metric, str(ds_src.crs), always_xy=True)
            else:
                dsm_arr = ds_src.read(1).astype(np.float64)
                dsm_inv = ~ds_src.transform
                dsm_h, dsm_w = ds_src.height, ds_src.width
                to_dsm = Transformer.from_crs(crs_metric, str(ds_src.crs), always_xy=True)

    def _sample_naip_rgbnir(world_xs: np.ndarray, world_ys: np.ndarray):
        if naip_bands is None or len(world_xs) == 0:
            return None
        nxs, nys = to_naip.transform(world_xs, world_ys)
        cols, rows = naip_inv * (np.asarray(nxs), np.asarray(nys))
        ci = np.clip(np.round(cols).astype(int), 0, naip_w - 1)
        ri = np.clip(np.round(rows).astype(int), 0, naip_h - 1)
        return (
            naip_bands[0, ri, ci],
            naip_bands[1, ri, ci],
            naip_bands[2, ri, ci],
            naip_bands[3, ri, ci],
        )

    def _sample_dsm_abs(world_xs: np.ndarray, world_ys: np.ndarray):
        if dsm_arr is None or len(world_xs) == 0:
            return None, None
        dxs, dys = to_dsm.transform(world_xs, world_ys)
        cols, rows = dsm_inv * (np.asarray(dxs), np.asarray(dys))
        ci = np.clip(np.round(cols).astype(int), 0, dsm_w - 1)
        ri = np.clip(np.round(rows).astype(int), 0, dsm_h - 1)
        vals = dsm_arr[ri, ci]
        ok = np.isfinite(vals) & (vals != dsm_nodata)
        return vals, ok

    def _sample_poly_grid(poly: Polygon, erode_m: float = 1.5) -> tuple[np.ndarray, np.ndarray]:
        inner = poly.buffer(-erode_m)
        if inner.is_empty:
            inner = poly
        pminx, pminy, pmaxx, pmaxy = inner.bounds
        step_x = max(2.5, (pmaxx - pminx) / 18.0)
        step_y = max(2.5, (pmaxy - pminy) / 18.0)
        if (pmaxx - pminx) < 2.0 or (pmaxy - pminy) < 2.0:
            c = poly.centroid
            return np.array([c.x], dtype=float), np.array([c.y], dtype=float)
        xs = np.arange(pminx + step_x * 0.35, pmaxx, step_x)
        ys = np.arange(pminy + step_y * 0.35, pmaxy, step_y)
        if len(xs) == 0 or len(ys) == 0:
            c = poly.centroid
            return np.array([c.x], dtype=float), np.array([c.y], dtype=float)
        gxx, gyy = np.meshgrid(xs, ys)
        fx, fy = gxx.ravel(), gyy.ravel()
        mask = contains_xy(inner, fx, fy)
        if not np.any(mask):
            c = poly.centroid
            return np.array([c.x], dtype=float), np.array([c.y], dtype=float)
        return fx[mask], fy[mask]

    def _classify_naip_roof(r: float, g: float, b: float, nir: float) -> str:
        ndvi = (nir - r) / (nir + r + 1e-5)
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if ndvi >= 0.22 and g > r + 6.0:
            return "green"
        if r > b + 22.0 and r > g + 8.0 and lum >= 85.0:
            return "terracotta"
        if lum >= 165.0:
            return "cream"
        if 115.0 <= lum < 165.0 and r >= b - 5.0:
            return "concrete"
        if 85.0 <= lum < 165.0 and b > r + 5.0:
            return "slate"
        return "charcoal"

    # 2. Buildings & 3D building parts
    if traffic_only:
        buildings_out: list[dict] = []
        parts_out: list[dict] = []
        special_landmarks: list[dict] = []
        named_buildings_out: list[dict] = []
        building_polys_for_trees: list = []
        lidar_height_upgraded = 0
        lidar_penthouse_count = 0
        roof_prop_total = 0
        roof_style_counts: dict[str, int] = {}
        roof_prop_kinds: dict[str, int] = {}
        hero_tag_counts: dict[str, int] = {}
        buildings_gdf = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs_metric)
        parts_gdf = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs_metric)
    else:
        buildings_gdf = _read("buildings")
        parts_gdf = _read("building_parts")

    # Pre-index child building_parts by parent building_id so hero towers get exact top anchors
    part_parent_indices: set = set()
    hero_top_by_bid: dict[str, dict] = {}
    if len(buildings_gdf) > 0 and len(parts_gdf) > 0:
        p_pts = parts_gdf[["geometry"]].copy()
        p_pts["geometry"] = p_pts.geometry.representative_point()
        joined = gpd.sjoin(p_pts, buildings_gdf[["geometry"]], how="inner", predicate="within")
        part_parent_indices = set(joined["index_right"].unique().tolist())

        if "building_id" in parts_gdf.columns:
            for p_geom, bid_raw, raw_ph in zip(
                parts_gdf.geometry.tolist(),
                _col_list(parts_gdf, "building_id"),
                _col_list(parts_gdf, "height"),
            ):
                bid_p = _clean_str(bid_raw)
                if not bid_p or p_geom is None or p_geom.is_empty:
                    continue
                if raw_ph is None or not np.isfinite(raw_ph) or float(raw_ph) <= 0.0:
                    continue
                ph_val = float(raw_ph)
                prev = hero_top_by_bid.get(bid_p)
                if prev is None or ph_val > prev["h"]:
                    pc = p_geom.centroid
                    hero_top_by_bid[bid_p] = {
                        "wx": float(pc.x),
                        "wy": float(pc.y),
                        "h": ph_val,
                        "r": float(np.sqrt(max(12.0, p_geom.area) / np.pi)),
                    }

    # Load per-city hero building archetypes & point landmarks from config
    heroes_cfg = {}
    heroes_rel = cfg.get("heroes_file")
    if heroes_rel:
        hp = resolve_path(heroes_rel)
        if hp.exists():
            heroes_cfg = json.loads(hp.read_text(encoding="utf-8"))
    building_hero_rules = heroes_cfg.get("building_heroes", [])
    point_landmark_defs = heroes_cfg.get("point_landmarks", [])

    def _palette_idx(key: str) -> int:
        digest = hashlib.md5(key.encode("utf-8")).digest()
        return int(digest[0])

    buildings_out: list[dict] = []
    special_landmarks: list[dict] = []
    named_buildings_out: list[dict] = []
    seen_named_ids: set[str] = set()
    suppress_part_bldg_ids: set[str] = set()
    hero_tag_counts: dict[str, int] = {}
    building_polys_for_trees: list = []
    lidar_height_upgraded = 0
    lidar_penthouse_count = 0
    roof_style_counts: dict[str, int] = {}
    roof_prop_kinds: dict[str, int] = {}
    roof_prop_total = 0

    prop_rng = np.random.default_rng(1042)

    for (
        idx,
        b_geom,
        b_eff_h,
        b_h,
        b_id_raw,
        b_name_raw,
        b_cls_raw,
        b_sub_raw,
        b_roof_raw,
        b_h_src_raw,
    ) in zip(
        buildings_gdf.index.tolist(),
        buildings_gdf.geometry.tolist(),
        _col_list(buildings_gdf, "effective_height_m"),
        _col_list(buildings_gdf, "height"),
        _col_list(buildings_gdf, "id"),
        _col_list(buildings_gdf, "primary_name"),
        _col_list(buildings_gdf, "class"),
        _col_list(buildings_gdf, "subtype"),
        _col_list(buildings_gdf, "roof_shape"),
        _col_list(buildings_gdf, "height_source"),
    ):
        geom = b_geom.simplify(0.35, preserve_topology=True)
        polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else [])
        eff_h = float(b_eff_h or b_h or 7.0)
        b_id = str(b_id_raw or f"b_{idx}")
        b_name = _clean_str(b_name_raw)
        b_cls = (_clean_str(b_cls_raw) or "").lower()
        b_sub = (_clean_str(b_sub_raw) or "").lower()
        b_roof = (_clean_str(b_roof_raw) or "").lower()
        h_src = str(b_h_src_raw or "")
        has_parts = idx in part_parent_indices
        pal_i = _palette_idx(b_id)

        lname = (b_name or "").lower()
        matched_rule: dict | None = None
        if lname and building_hero_rules:
            for rule in building_hero_rules:
                inc = rule.get("name_contains") or []
                exc = rule.get("exclude_contains") or []
                if any(k in lname for k in inc) and not any(ex in lname for ex in exc):
                    matched_rule = rule
                    break

        landmark_tag = str(matched_rule["archetype"]) if matched_rule else ""
        if matched_rule and matched_rule.get("suppress_parts"):
            suppress_part_bldg_ids.add(b_id)

        if landmark_tag:
            hero_tag_counts[landmark_tag] = hero_tag_counts.get(landmark_tag, 0) + 1

        # Render Ferris wheels / footprint-replacing hero structures as 3D models
        if matched_rule and matched_rule.get("replace_footprint") and polys:
            p0 = max(polys, key=lambda g: g.area)
            sample_pts = list(p0.exterior.coords) + [(p0.centroid.x, p0.centroid.y)]
            zs = sample_z_rel([pt[0] for pt in sample_pts], [pt[1] for pt in sample_pts])
            z_base = float(zs.min()) if len(zs) else z_mean_rel
            mrr = p0.minimum_rotated_rectangle
            mrr_pts = list(mrr.exterior.coords)
            e0 = (mrr_pts[1][0] - mrr_pts[0][0], mrr_pts[1][1] - mrr_pts[0][1])
            e1 = (mrr_pts[2][0] - mrr_pts[1][0], mrr_pts[2][1] - mrr_pts[1][1])
            long_e = e0 if np.hypot(*e0) >= np.hypot(*e1) else e1
            angle_rad = float(np.arctan2(long_e[1], long_e[0]))
            c_pt = p0.centroid
            special_landmarks.append(
                {
                    "type": landmark_tag,
                    "name": b_name,
                    "x": round(float(c_pt.x - cx), 3),
                    "y": round(float(c_pt.y - cy), 3),
                    "z_base": round(z_base, 3),
                    "height_m": round(eff_h, 2),
                    "angle_rad": round(angle_rad, 4),
                }
            )
            building_polys_for_trees.append(p0)
            continue

        for p in polys:
            # Skip tiny wall slivers that would extrude into thin vertical blades
            if p.area < 14.0 or (p.area < 28.0 and eff_h > 15.0):
                continue
            building_polys_for_trees.append(p)
            p_eff_h = eff_h
            roof_style = None
            lidar_penthouse = None

            if dsm_arr is not None or naip_bands is not None:
                sxs, sys_pts = _sample_poly_grid(p, erode_m=1.5)
                if dsm_arr is not None and len(sxs) > 0:
                    dsm_vals, dsm_ok = _sample_dsm_abs(sxs, sys_pts)
                    dem_abs = sample_z_rel(sxs, sys_pts) + z_min_m
                    ndsm = dsm_vals - dem_abs
                    v_mask = dsm_ok & (ndsm >= 2.0) & (ndsm <= 340.0)
                    if int(v_mask.sum()) >= 3:
                        v_ndsm = ndsm[v_mask]
                        v_xs, v_ys = sxs[v_mask], sys_pts[v_mask]
                        p80 = float(np.percentile(v_ndsm, 80))
                        if (h_src != "source_height" or p_eff_h <= 7.5) and p80 >= 5.0:
                            p_eff_h = round(p80, 2)
                            lidar_height_upgraded += 1

                        if p.area > 350.0 and not landmark_tag and b_roof in ("", "flat"):
                            p55 = float(np.percentile(v_ndsm, 55))
                            p95 = float(np.percentile(v_ndsm, 95))
                            hi = v_ndsm >= (p55 + 2.8)
                            if (p95 - p55) >= 3.2 and int(hi.sum()) >= 4:
                                hi_xs, hi_ys = v_xs[hi], v_ys[hi]
                                ph_x = float((hi_xs.min() + hi_xs.max()) * 0.5)
                                ph_y = float((hi_ys.min() + hi_ys.max()) * 0.5)
                                safe_poly = p.buffer(-1.0)
                                if not safe_poly.is_empty:
                                    ph_w = float(np.clip(hi_xs.max() - hi_xs.min() + 1.5, 3.0, 24.0))
                                    ph_d = float(np.clip(hi_ys.max() - hi_ys.min() + 1.5, 3.0, 24.0))
                                    for scale_try in (1.0, 0.78, 0.58):
                                        tw = ph_w * scale_try
                                        td = ph_d * scale_try
                                        if tw < 2.5 or td < 2.5:
                                            continue
                                        ph_box = box(ph_x - tw * 0.5, ph_y - td * 0.5, ph_x + tw * 0.5, ph_y + td * 0.5)
                                        if safe_poly.contains(ph_box):
                                            lidar_penthouse = {
                                                "cx": round(ph_x - cx, 2),
                                                "cy": round(ph_y - cy, 2),
                                                "w": round(tw, 2),
                                                "d": round(td, 2),
                                                "h": round(float(np.clip(p95 - p55, 2.5, 14.0)), 2),
                                            }
                                            lidar_penthouse_count += 1
                                            break

                if naip_bands is not None and len(sxs) > 0:
                    r_b, g_b, b_b, nir_b = _sample_naip_rgbnir(sxs, sys_pts)
                    roof_style = _classify_naip_roof(
                        float(np.median(r_b)),
                        float(np.median(g_b)),
                        float(np.median(b_b)),
                        float(np.median(nir_b)),
                    )
                    roof_style_counts[roof_style] = roof_style_counts.get(roof_style, 0) + 1

            # Global residential pitched-roof rule for small residential homes outside commercial districts
            p_roof_shape = b_roof
            if (
                not landmark_tag
                and not p_roof_shape
                and b_cls in {"house", "detached", "residential", "semidetached_house", "terrace", "bungalow"}
                and p.area < 260.0
                and p_eff_h <= 10.5
            ):
                p_roof_shape = "gabled"

            # Deterministic, building-aligned & quarter-turn rotated rooftop architectural kits
            roof_props: list[dict] = []
            if not landmark_tag and p_roof_shape in ("", "flat") and p.area >= 140.0:
                safe_roof_poly = p.buffer(-2.2)
                if not safe_roof_poly.is_empty:
                    b_rng = np.random.default_rng(int(hashlib.md5(b_id.encode("utf-8")).hexdigest()[:8], 16))
                    mrr = p.minimum_rotated_rectangle
                    mrr_pts = list(mrr.exterior.coords)
                    e0 = (mrr_pts[1][0] - mrr_pts[0][0], mrr_pts[1][1] - mrr_pts[0][1])
                    e1 = (mrr_pts[2][0] - mrr_pts[1][0], mrr_pts[2][1] - mrr_pts[1][1])
                    long_e = e0 if np.hypot(*e0) >= np.hypot(*e1) else e1
                    bldg_ang = float(np.arctan2(long_e[1], long_e[0]))

                    if p.area < 450.0:
                        target_props = int(b_rng.integers(1, 3))
                    elif p.area < 1500.0:
                        target_props = int(b_rng.integers(2, 5))
                    elif p.area < 3500.0:
                        target_props = int(b_rng.integers(4, 7))
                    else:
                        target_props = int(b_rng.integers(7, 11))
                    if b_cls == "parking":
                        target_props = min(3, max(1, target_props // 2))

                    if b_cls == "parking":
                        roof_archetype = "parking_mech"
                    elif b_cls in {"industrial", "warehouse", "transportation", "stadium"}:
                        roof_archetype = "solar_industrial" if (p.area >= 900.0 and b_rng.random() < 0.22) else "industrial"
                    elif b_cls in {"apartments", "residential", "hotel", "dormitory"} and p.area >= 300.0 and b_rng.random() < 0.35:
                        roof_archetype = "terrace"
                    elif p.area >= 900.0 and p_eff_h <= 58.0 and b_rng.random() < 0.18:
                        roof_archetype = "solar_commercial"
                    elif 12.0 <= p_eff_h <= 65.0 and 300.0 <= p.area <= 2400.0 and b_rng.random() < 0.12:
                        roof_archetype = "terrace"
                    elif p.area >= 1200.0 and b_rng.random() < 0.28:
                        roof_archetype = "atrium"
                    elif p_eff_h < 42.0 and p.area >= 240.0 and b_rng.random() < 0.12:
                        roof_archetype = "historic_mech"
                    else:
                        roof_archetype = "office_mech"

                    c_rxs, c_rys = _sample_poly_grid(p, erode_m=2.4)
                    if len(c_rxs) == 0:
                        c_pt_r = p.centroid
                        c_rxs = np.array([c_pt_r.x], dtype=float)
                        c_rys = np.array([c_pt_r.y], dtype=float)

                    if p.area > 1200.0 and len(c_rxs) >= 8 and b_rng.random() < 0.65:
                        n_anc = 1 if p.area < 3000.0 else 2
                        anc_idxs = b_rng.choice(len(c_rxs), size=min(n_anc, len(c_rxs)), replace=False)
                        scores = np.full(len(c_rxs), np.inf, dtype=float)
                        for ai in np.atleast_1d(anc_idxs):
                            dists = np.hypot(c_rxs - c_rxs[int(ai)], c_rys - c_rys[int(ai)])
                            scores = np.minimum(scores, dists)
                        scores = scores + b_rng.uniform(0.0, 18.0, size=len(c_rxs))
                        cand_order = np.argsort(scores)
                    else:
                        cand_order = b_rng.permutation(len(c_rxs))

                    if p.area > 3500.0:
                        min_prop_sep = max(11.0, min(20.0, float(np.sqrt(p.area)) * 0.16))
                    else:
                        min_prop_sep = max(6.5, min(14.0, float(np.sqrt(p.area)) * 0.18))
                    min_prop_sep2 = min_prop_sep * min_prop_sep

                    ph_pad_box = None
                    if lidar_penthouse:
                        ph_wx = lidar_penthouse["cx"] + cx
                        ph_wy = lidar_penthouse["cy"] + cy
                        ph_pad_box = box(
                            ph_wx - lidar_penthouse["w"] * 0.5 - 2.4,
                            ph_wy - lidar_penthouse["d"] * 0.5 - 2.4,
                            ph_wx + lidar_penthouse["w"] * 0.5 + 2.4,
                            ph_wy + lidar_penthouse["d"] * 0.5 + 2.4,
                        )

                    if p.area > 3500.0:
                        prop_dims = {
                            "hvac_bank": (9.2, 6.4, 2.4),
                            "skylight": (12.5, 6.8, 2.0),
                            "bulkhead": (8.2, 6.2, 3.6),
                            "garden": (9.0, 7.0, 0.7),
                            "water_tower": (4.8, 4.8, 4.6),
                            "solar_array": (11.5, 6.2, 0.9),
                        }
                    else:
                        prop_dims = {
                            "hvac_bank": (4.2, 3.0, 1.4),
                            "skylight": (5.6, 3.4, 1.3),
                            "bulkhead": (4.4, 3.4, 2.6),
                            "garden": (5.5, 4.5, 0.6),
                            "water_tower": (3.6, 3.6, 4.2),
                            "solar_array": (6.4, 4.0, 0.8),
                        }
                    placed_world_pts: list[tuple[float, float]] = []
                    solar_q = int(b_rng.integers(0, 4))
                    has_garden = False
                    has_tower = False
                    solar_placed = 0

                    for ci_idx in cand_order:
                        if len(roof_props) >= target_props:
                            break
                        ax = float(c_rxs[int(ci_idx)] + b_rng.uniform(-0.85, 0.85))
                        ay = float(c_rys[int(ci_idx)] + b_rng.uniform(-0.85, 0.85))
                        if ph_pad_box is not None and ph_pad_box.contains(Point(ax, ay)):
                            continue
                        if any((ax - ox) ** 2 + (ay - oy) ** 2 < min_prop_sep2 for ox, oy in placed_world_pts):
                            continue

                        slot_k = len(roof_props)
                        if roof_archetype == "parking_mech":
                            p_kind = "bulkhead" if slot_k % 2 == 0 else "hvac_bank"
                        elif roof_archetype in ("solar_industrial", "solar_commercial"):
                            if solar_placed < 3 and (slot_k == 0 or b_rng.random() < 0.55):
                                p_kind = "solar_array"
                            else:
                                p_kind = "hvac_bank" if slot_k % 2 == 0 else "bulkhead"
                        elif roof_archetype == "industrial":
                            p_kind = "hvac_bank" if b_rng.random() < 0.65 else "bulkhead"
                        elif roof_archetype == "terrace":
                            if not has_garden and slot_k == 0:
                                p_kind = "garden"
                            else:
                                p_kind = "hvac_bank" if slot_k % 2 == 1 else "bulkhead"
                        elif roof_archetype == "atrium":
                            if slot_k % 3 == 0 or (slot_k == 1 and b_rng.random() < 0.5):
                                p_kind = "skylight"
                            else:
                                p_kind = "hvac_bank" if slot_k % 2 == 0 else "bulkhead"
                        elif roof_archetype == "historic_mech":
                            if not has_tower and slot_k == 0:
                                p_kind = "water_tower"
                            else:
                                p_kind = "bulkhead" if slot_k % 2 == 1 else "hvac_bank"
                        else:
                            r_pick = float(b_rng.random())
                            if r_pick < 0.18:
                                p_kind = "skylight"
                            elif r_pick < 0.58:
                                p_kind = "hvac_bank"
                            else:
                                p_kind = "bulkhead"

                        q_turn = solar_q if p_kind == "solar_array" else int(b_rng.integers(0, 4))
                        prop_ang = bldg_ang + q_turn * (np.pi * 0.5)
                        ca_p, sa_p = float(np.cos(prop_ang)), float(np.sin(prop_ang))
                        sw = float(b_rng.uniform(0.82, 1.20))
                        sd = sw if p_kind == "water_tower" else float(b_rng.uniform(0.82, 1.20))
                        bw, bd, bh = prop_dims[p_kind]

                        for s_try in (1.0, 0.74):
                            tw = bw * sw * s_try
                            td = bd * sd * s_try
                            hw, hd = tw * 0.5, td * 0.5
                            corners = [
                                (ax + lx * ca_p - ly * sa_p, ay + lx * sa_p + ly * ca_p)
                                for lx, ly in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd))
                            ]
                            p_box = Polygon(corners)
                            if safe_roof_poly.contains(p_box) and (ph_pad_box is None or not ph_pad_box.intersects(p_box)):
                                placed_world_pts.append((ax, ay))
                                if p_kind == "garden":
                                    has_garden = True
                                elif p_kind == "water_tower":
                                    has_tower = True
                                elif p_kind == "solar_array":
                                    solar_placed += 1
                                roof_prop_kinds[p_kind] = roof_prop_kinds.get(p_kind, 0) + 1
                                roof_props.append(
                                    {
                                        "cx": round(ax - cx, 2),
                                        "cy": round(ay - cy, 2),
                                        "w": round(tw, 2),
                                        "d": round(td, 2),
                                        "h": round(bh, 2),
                                        "angle": round(prop_ang, 4),
                                        "kind": p_kind,
                                        "color_idx": int((pal_i + slot_k) % 4),
                                    }
                                )
                                roof_prop_total += 1
                                break

            # Sample minimum terrain height under footprint corners/centroid so walls stay grounded on slopes
            c_pt = p.centroid
            sample_pts = list(p.exterior.coords) + [(c_pt.x, c_pt.y)]
            zs = sample_z_rel([pt[0] for pt in sample_pts], [pt[1] for pt in sample_pts])
            z_base = float(zs.min()) if len(zs) else z_mean_rel
            c_rel = [round(float(c_pt.x - cx), 3), round(float(c_pt.y - cy), 3)]
            p_shifted = Polygon(
                [(x - cx, y - cy) for x, y in p.exterior.coords],
                [[(x - cx, y - cy) for x, y in r.coords] for r in p.interiors],
            )
            extra = {
                "id": b_id,
                "name": b_name,
                "bldg_class": b_cls,
                "bldg_subtype": b_sub,
                "roof_shape": p_roof_shape,
                "landmark_tag": landmark_tag,
                "centroid_xy": c_rel,
                "height_m": round(p_eff_h, 2),
                "area_m2": round(float(p.area), 1),
                "palette_idx": pal_i,
                "has_parts": has_parts,
            }
            if roof_style:
                extra["roof_style"] = roof_style
            if lidar_penthouse:
                extra["lidar_penthouse"] = lidar_penthouse
            if roof_props:
                extra["roof_props"] = roof_props
            if matched_rule and matched_rule.get("anchor_tallest_part") and p.area >= 400.0:
                ht = hero_top_by_bid.get(b_id)
                if ht is not None:
                    extra["hero_top"] = {
                        "cx": round(ht["wx"] - cx, 2),
                        "cy": round(ht["wy"] - cy, 2),
                        "h": round(ht["h"], 2),
                        "r": round(ht["r"], 2),
                    }
                else:
                    extra["hero_top"] = {
                        "cx": c_rel[0],
                        "cy": c_rel[1],
                        "h": round(p_eff_h, 2),
                        "r": round(float(np.sqrt(p.area / np.pi)), 2),
                    }

            rec = _polygon_to_dict(p_shifted, z_base, extra)
            if rec:
                buildings_out.append(rec)
                if b_name and b_id not in seen_named_ids:
                    seen_named_ids.add(b_id)
                    ht_lbl = hero_top_by_bid.get(b_id)
                    if ht_lbl is not None and float(ht_lbl["h"]) > p_eff_h:
                        disp_h = float(ht_lbl["h"])
                        lx = round(float(ht_lbl["wx"] - cx), 3)
                        ly = round(float(ht_lbl["wy"] - cy), 3)
                        z_anc = round(z_base + min(disp_h, max(4.0, disp_h * 0.72)), 2)
                    else:
                        disp_h = p_eff_h
                        lx, ly = c_rel[0], c_rel[1]
                        z_anc = round(z_base + min(p_eff_h, max(4.0, p_eff_h * 0.55)), 2)
                    named_buildings_out.append(
                        {
                            "id": b_id,
                            "name": b_name,
                            "class": b_cls or b_sub or "building",
                            "height_m": round(disp_h, 1),
                            "x": lx,
                            "y": ly,
                            "z_anchor": z_anc,
                        }
                    )

    parts_out: list[dict] = []
    for idx, p_geom, p_bid, p_id_raw, raw_h, raw_min_h, p_roof_raw in zip(
        parts_gdf.index.tolist(),
        parts_gdf.geometry.tolist(),
        _col_list(parts_gdf, "building_id"),
        _col_list(parts_gdf, "id"),
        _col_list(parts_gdf, "height"),
        _col_list(parts_gdf, "min_height"),
        _col_list(parts_gdf, "roof_shape"),
    ):
        p_id = str(p_bid or p_id_raw or f"bp_{idx}")
        if p_id in suppress_part_bldg_ids:
            continue
        geom = p_geom.simplify(0.35, preserve_topology=True)
        polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else [])
        part_h = float(raw_h) if (raw_h is not None and np.isfinite(raw_h) and float(raw_h) > 0) else 10.0
        min_h = float(raw_min_h) if (raw_min_h is not None and np.isfinite(raw_min_h) and float(raw_min_h) >= 0) else 0.0
        if part_h <= min_h:
            part_h = min_h + 4.0
        p_roof = (_clean_str(p_roof_raw) or "").lower()
        pal_i = _palette_idx(p_id)
        for p in polys:
            if p.area < 12.0 or (p.area < 28.0 and (part_h - min_h) > 15.0):
                continue
            sample_pts = list(p.exterior.coords) + [(p.centroid.x, p.centroid.y)]
            zs = sample_z_rel([pt[0] for pt in sample_pts], [pt[1] for pt in sample_pts])
            z_base = float(zs.min()) if len(zs) else z_mean_rel
            p_shifted = Polygon(
                [(x - cx, y - cy) for x, y in p.exterior.coords],
                [[(x - cx, y - cy) for x, y in r.coords] for r in p.interiors],
            )
            rec = _polygon_to_dict(
                p_shifted,
                z_base,
                {
                    "id": p_id,
                    "roof_shape": p_roof,
                    "min_height_m": round(min_h, 2),
                    "height_m": round(part_h, 2),
                    "area_m2": round(float(p.area), 1),
                    "palette_idx": pal_i,
                },
            )
            if rec:
                parts_out.append(rec)

    # 3. Water first (so wide-water bridges stay elevated); parks/plazas export after roads so roads cut cleanly
    def _export_flat_polys(
        gdf: gpd.GeoDataFrame,
        subtract_geom=None,
        terrain_tol_m: float = 0.0,
    ) -> tuple[list[dict], list]:
        items: list[dict] = []
        raw_polys: list = []
        for row_geom, row_name in zip(gdf.geometry.tolist(), _col_list(gdf, "primary_name")):
            geom = row_geom.simplify(0.5, preserve_topology=True)
            if subtract_geom is not None and geom is not None and not geom.is_empty:
                geom = geom.difference(subtract_geom).buffer(0)
            if geom is None or geom.is_empty:
                continue
            polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else [])
            for p in polys:
                if p.area < 12.0:
                    continue
                raw_polys.append(p)
                c = p.centroid
                zb = float(sample_z_rel([c.x], [c.y])[0])
                p_shifted = Polygon(
                    [(x - cx, y - cy) for x, y in p.exterior.coords],
                    [[(x - cx, y - cy) for x, y in r.coords] for r in p.interiors],
                )
                rec = _polygon_to_dict(p_shifted, zb, {"name": _clean_str(row_name) or ""})
                pminx_s, pminy_s, pmaxx_s, pmaxy_s = p_shifted.bounds
                if rec and (len(p_shifted.interiors) > 0 or max(pmaxx_s - pminx_s, pmaxy_s - pminy_s) > 12.0):
                    tris_geom = constrained_delaunay_triangles(segmentize(p_shifted, max_segment_length=10.0))
                    raw_t = []
                    for g in getattr(tris_geom, "geoms", [tris_geom]):
                        if isinstance(g, Polygon):
                            ring = _clean_ring(g.exterior.coords)
                            if len(ring) == 3:
                                raw_t.append([(float(q[0]), float(q[1])) for q in ring])
                    if raw_t:
                        sub_t = _subdivide_long_tris(raw_t, max_edge_m=12.0, max_passes=7)
                        if terrain_tol_m > 0.0:
                            sub_t = _refine_tris_against_terrain(
                                sub_t,
                                lambda xs, ys: sample_z_rel(np.asarray(xs, dtype=float) + cx, np.asarray(ys, dtype=float) + cy),
                                terrain_tol_m=terrain_tol_m,
                            )
                        rec["roof_tris"] = [[[round(pt[0], 3), round(pt[1], 3)] for pt in tri] for tri in sub_t]
                if rec:
                    items.append(rec)
        return items, raw_polys

    water_out: list[dict] = []
    water_polys_raw: list = []
    water_union = None
    water_union_large = None
    if layer_set is None or "water" in layer_set:
        water_gdf = _read("water", clip_geoms=True)
        water_out, water_polys_raw = _export_flat_polys(water_gdf, terrain_tol_m=0.25)
        water_union = unary_union(water_polys_raw).buffer(1.5) if water_polys_raw else None
        large_water_polys = [wp for wp in water_polys_raw if wp.area >= 400.0]
        water_union_large = unary_union(large_water_polys) if large_water_polys else None

    # 4. Line ribbons: roads, pedestrian, rail (with elevated bridge decks over wide water crossings)
    def _export_lines(gdf: gpd.GeoDataFrame, group_col: str | None = None) -> list[dict]:
        items: list[dict] = []
        grp_vals = _col_list(gdf, group_col, "") if group_col else [""] * len(gdf)
        cls_vals = _col_list(gdf, "class")
        for geom, grp_raw, cls_raw in zip(gdf.geometry.tolist(), grp_vals, cls_vals):
            lines = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
            grp = str(grp_raw or "") if group_col else ""
            r_cls = (_clean_str(cls_raw) or "").lower()
            for ln in lines:
                if not isinstance(ln, LineString) or ln.length < 1.0:
                    continue
                pts = _densify_line(ln, step_m=6.0)
                pxs = [p[0] for p in pts]
                pys = [p[1] for p in pts]
                zs = sample_z_rel(pxs, pys)
                zs = _elevate_water_crossings(pxs, pys, zs, water_union_large, clearance_m=3.2)
                coords_3d = [
                    [round(p[0] - cx, 3), round(p[1] - cy, 3), round(float(z), 3)]
                    for p, z in zip(pts, zs)
                ]
                items.append({"coords": coords_3d, "group": grp, "road_class": r_cls})
        return items

    roads_gdf = _read("roads", clip_geoms=False)
    ped_gdf = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs_metric) if traffic_only else _read("pedestrian", clip_geoms=False)
    rail_gdf = _read("rail", clip_geoms=False) if (layer_set is None or "tram_lines" in layer_set or "rail" in layer_set) else gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs_metric)

    tunnels_skipped = {"roads": 0, "rail": 0, "pedestrian": 0}
    deck_step_m = 4.6

    def _clip_line_parts(geom) -> list[LineString]:
        clipped = geom.intersection(active_poly) if clip_bbox_metric is not None else geom
        if clipped is None or clipped.is_empty:
            return []
        return [g for g in getattr(clipped, "geoms", [clipped]) if isinstance(g, LineString) and g.length >= 0.8]

    # Split roads, pedestrian paths, and rail by Overture linear-referenced level_rules + bridge/tunnel flags
    width_map_road = {"road_major": 5.4, "road_local": 3.6, "access": 2.2}
    width_map_sidewalk = {"road_major": 7.5, "road_local": 5.0, "access": 3.0}
    road_end_cells_by_lvl: dict[int, set[tuple[int, int]]] = {}
    tunnel_portal_cells: set[tuple[int, int]] = set()
    road_raw_splits: list[tuple[LineString, LineString, int, bool, bool, str, str, str]] = []
    elev_road_lw: dict[int, list[tuple[LineString, float]]] = {}
    surface_road_lw: list[tuple[LineString, float]] = []
    surface_road_portal_caps: list[Polygon] = []
    surface_road_major_lw: list[tuple[LineString, float]] = []
    surface_sidewalk_road_lw: list[tuple[LineString, float]] = []
    surface_non_access_lw: list[tuple[LineString, float]] = []
    surface_parking_aisle_lines: list[LineString] = []
    surface_road_geoms: list[LineString] = []
    surface_major_lines: list[tuple[LineString, str, str, int]] = []
    elev_major_lines: list[tuple[LineString, str, str, int]] = []
    surface_local_lines: list[tuple[LineString, str, str, int]] = []
    elev_local_lines: list[tuple[LineString, str, str, int]] = []
    visible_motorway_spines: list[tuple[LineString, int]] = []
    trans_pts_raw: dict[int, list[tuple[float, float]]] = {}

    for geom, grp_raw, cls_raw, sub_raw, lr_val, rf_val in zip(
        roads_gdf.geometry.tolist(),
        _col_list(roads_gdf, "network_group"),
        _col_list(roads_gdf, "class"),
        _col_list(roads_gdf, "subclass"),
        _col_list(roads_gdf, "level_rules"),
        _col_list(roads_gdf, "road_flags"),
    ):
        grp = str(grp_raw or "")
        r_cls = (_clean_str(cls_raw) or "").lower()
        r_sub = (_clean_str(sub_raw) or "").lower()
        for ln in (list(geom.geoms) if hasattr(geom, "geoms") else [geom]):
            if not isinstance(ln, LineString) or ln.length < 0.8:
                continue
            for sub_raw, lvl, is_tun, r_start, r_end in _split_line_by_levels(ln, lr_val, rf_val):
                if is_tun:
                    tunnels_skipped["roads"] += 1
                    tc0, tc1 = sub_raw.coords[0], sub_raw.coords[-1]
                    tunnel_portal_cells.add((int(round(tc0[0] / 2.0)), int(round(tc0[1] / 2.0))))
                    tunnel_portal_cells.add((int(round(tc1[0] / 2.0)), int(round(tc1[1] / 2.0))))
                    continue
                c0, c1 = sub_raw.coords[0], sub_raw.coords[-1]
                cells = road_end_cells_by_lvl.setdefault(lvl, set())
                cells.add((int(round(c0[0] / 2.0)), int(round(c0[1] / 2.0))))
                cells.add((int(round(c1[0] / 2.0)), int(round(c1[1] / 2.0))))
                if lvl > 0:
                    if r_start:
                        trans_pts_raw.setdefault(lvl, []).append((float(c0[0]), float(c0[1])))
                    if r_end:
                        trans_pts_raw.setdefault(lvl, []).append((float(c1[0]), float(c1[1])))
                for seg in _clip_line_parts(sub_raw):
                    road_raw_splits.append((seg, sub_raw, lvl, r_start, r_end, grp, r_cls, r_sub))

    def _touches_lower_level(pt_xy: tuple[float, float], lower_lvl: int) -> bool:
        cells = road_end_cells_by_lvl.get(lower_lvl)
        if not cells:
            return False
        gx, gy = int(round(pt_xy[0] / 2.0)), int(round(pt_xy[1] / 2.0))
        return any((gx + dx, gy + dy) in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1))

    def _touches_tunnel_portal(pt_xy: tuple[float, float]) -> bool:
        if not tunnel_portal_cells:
            return False
        gx, gy = int(round(pt_xy[0] / 2.0)), int(round(pt_xy[1] / 2.0))
        return any((gx + dx, gy + dy) in tunnel_portal_cells for dx in (-1, 0, 1) for dy in (-1, 0, 1))

    for seg, sub_raw, lvl, _, _, grp, r_cls, r_sub in road_raw_splits:
        hw = width_map_road.get(grp, 3.0)
        is_mway = r_cls == "motorway"
        is_aisle = r_sub == "parking_aisle"
        if lvl == 0:
            sc0, sc1 = seg.coords[0], seg.coords[-1]
            rc0, rc1 = sub_raw.coords[0], sub_raw.coords[-1]
            p_start = (abs(sc0[0] - rc0[0]) + abs(sc0[1] - rc0[1]) < 0.5) and _touches_tunnel_portal(rc0)
            p_end = (abs(sc1[0] - rc1[0]) + abs(sc1[1] - rc1[1]) < 0.5) and _touches_tunnel_portal(rc1)
            if p_start or p_end:
                ext_seg = _extend_line_end(seg, p_start, p_end, dist_m=6.0) if (is_mway or grp == "road_major") else seg
                surface_road_portal_caps.append(ext_seg.buffer(hw, quad_segs=5, cap_style="flat", join_style="round"))
                if not p_start:
                    surface_road_portal_caps.append(Point(sc0[0], sc0[1]).buffer(hw, quad_segs=5))
                if not p_end:
                    surface_road_portal_caps.append(Point(sc1[0], sc1[1]).buffer(hw, quad_segs=5))
            else:
                surface_road_lw.append((seg, hw))
            surface_road_geoms.append(seg)
            if grp == "road_major":
                surface_road_major_lw.append((seg, 5.4))
                surface_major_lines.append((seg, grp, r_cls, 0))
            elif grp == "road_local":
                surface_local_lines.append((seg, grp, r_cls, 0))
            if grp in ("road_major", "road_local"):
                surface_non_access_lw.append((seg, 5.4 if grp == "road_major" else 3.6))
            if not is_mway and not is_aisle:
                surface_sidewalk_road_lw.append((seg, width_map_sidewalk.get(grp, 4.5)))
            if is_aisle and seg.length >= 9.0:
                surface_parking_aisle_lines.append(seg)
        else:
            elev_road_lw.setdefault(lvl, []).append((seg, hw))
            c0, c1 = sub_raw.coords[0], sub_raw.coords[-1]
            if _touches_lower_level(c0, lvl - 1):
                trans_pts_raw.setdefault(lvl, []).append((float(c0[0]), float(c0[1])))
            if _touches_lower_level(c1, lvl - 1):
                trans_pts_raw.setdefault(lvl, []).append((float(c1[0]), float(c1[1])))
            if grp == "road_major":
                elev_major_lines.append((seg, grp, r_cls, lvl))
            elif grp == "road_local":
                elev_local_lines.append((seg, grp, r_cls, lvl))
        if is_mway and r_sub != "link" and seg.length >= 45.0:
            visible_motorway_spines.append((seg, lvl))

    ped_lw: list[tuple[LineString, float]] = []
    surface_ped_geoms: list[LineString] = []
    for geom, lr_val, rf_val in zip(
        ped_gdf.geometry.tolist(),
        _col_list(ped_gdf, "level_rules"),
        _col_list(ped_gdf, "road_flags"),
    ):
        for ln in (list(geom.geoms) if hasattr(geom, "geoms") else [geom]):
            if not isinstance(ln, LineString) or ln.length < 0.8:
                continue
            for sub_raw, lvl, is_tun, _, _ in _split_line_by_levels(ln, lr_val, rf_val):
                if is_tun:
                    tunnels_skipped["pedestrian"] += 1
                    continue
                if lvl == 0:
                    for seg in _clip_line_parts(sub_raw):
                        ped_lw.append((seg, 1.45))
                        surface_ped_geoms.append(seg)

    surface_rail_lw: list[tuple[LineString, float]] = []
    elev_rail_lw: dict[int, list[tuple[LineString, float]]] = {}
    tram_split_lines: list[tuple[LineString, int]] = []
    rail_end_cells_by_lvl: dict[int, set[tuple[int, int]]] = {}
    rail_raw_splits: list[tuple[LineString, LineString, int, bool, bool, str]] = []
    for geom, cls_raw, lr_val, rl_val in zip(
        rail_gdf.geometry.tolist(),
        _col_list(rail_gdf, "class"),
        _col_list(rail_gdf, "level_rules"),
        _col_list(rail_gdf, "rail_flags"),
    ):
        r_cls = (_clean_str(cls_raw) or "").lower()
        for ln in (list(geom.geoms) if hasattr(geom, "geoms") else [geom]):
            if not isinstance(ln, LineString) or ln.length < 0.8:
                continue
            for sub_raw, lvl, is_tun, r_start, r_end in _split_line_by_levels(ln, lr_val, rl_val):
                if is_tun:
                    tunnels_skipped["rail"] += 1
                    continue
                c0, c1 = sub_raw.coords[0], sub_raw.coords[-1]
                r_cells = rail_end_cells_by_lvl.setdefault(lvl, set())
                r_cells.add((int(round(c0[0] / 2.0)), int(round(c0[1] / 2.0))))
                r_cells.add((int(round(c1[0] / 2.0)), int(round(c1[1] / 2.0))))
                for seg in _clip_line_parts(sub_raw):
                    rail_raw_splits.append((seg, sub_raw, lvl, r_start, r_end, r_cls))

    def _touched_rail_level(pt_xy: tuple[float, float], lvl: int) -> int | None:
        gx, gy = int(round(pt_xy[0] / 2.0)), int(round(pt_xy[1] / 2.0))
        for cand_lvl in range(0, lvl):
            cells = rail_end_cells_by_lvl.get(cand_lvl)
            if not cells:
                continue
            if any((gx + dx, gy + dy) in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                return cand_lvl
        return None

    rail_trench_aprons: list[tuple[float, float, float, float, float, float, float, float]] = []
    rail_lift_cache: dict[tuple[int, int], tuple[object, list[tuple[float, float]]]] = {}

    def _get_rail_lift_fn(sub_raw: LineString, lvl: int, r_start: bool, r_end: bool):
        key = (id(sub_raw), lvl)
        cached = rail_lift_cache.get(key)
        if cached is not None:
            return cached
        c0, c1 = sub_raw.coords[0], sub_raw.coords[-1]
        target_start = _touched_rail_level(c0, lvl)
        if target_start is None and r_start:
            target_start = lvl - 1
        target_end = _touched_rail_level(c1, lvl)
        if target_end is None and r_end:
            target_end = lvl - 1

        own_pts: list[tuple[float, float]] = []
        endpoint_targets: list[tuple[float, float, int]] = []
        if target_start is not None:
            own_pts.append((float(c0[0]), float(c0[1])))
            endpoint_targets.append((float(c0[0]), float(c0[1]), int(target_start)))
        if target_end is not None:
            own_pts.append((float(c1[0]), float(c1[1])))
            endpoint_targets.append((float(c1[0]), float(c1[1]), int(target_end)))

        # Detect genuine trench/valley bridges (e.g., mainline rails over sunken highways)
        if lvl == 1 and target_start == 0 and target_end == 0 and 2.0 <= sub_raw.length <= 320.0:
            x0, y0 = float(c0[0]), float(c0[1])
            x1, y1 = float(c1[0]), float(c1[1])
            clen = math.hypot(x1 - x0, y1 - y0)
            if clen >= 2.0:
                ux, uy = (x1 - x0) / clen, (y1 - y0) / clen
                z_c0 = float(sample_z_rel([x0], [y0])[0])
                z_c1 = float(sample_z_rel([x1], [y1])[0])
                ex0, ey0 = x0 - 14.0 * ux, y0 - 14.0 * uy
                ex1, ey1 = x1 + 14.0 * ux, y1 + 14.0 * uy
                z_e0 = float(sample_z_rel([ex0], [ey0])[0])
                z_e1 = float(sample_z_rel([ex1], [ey1])[0])
                ext0 = z_e0 > z_c0 + 0.8
                ext1 = z_e1 > z_c1 + 0.8
                ax0, ay0, za0 = (ex0, ey0, z_e0) if ext0 else (x0, y0, z_c0)
                ax1, ay1, za1 = (ex1, ey1, z_e1) if ext1 else (x1, y1, z_c1)
                avx, avy = ax1 - ax0, ay1 - ay0
                acl2 = avx * avx + avy * avy
                if acl2 >= 4.0:
                    fracs = np.linspace(0.1, 0.9, 9)
                    mpts = [sub_raw.interpolate(float(f), normalized=True) for f in fracs]
                    mxs = np.array([p.x for p in mpts], dtype=float)
                    mys = np.array([p.y for p in mpts], dtype=float)
                    z_terr_mid = sample_z_rel(mxs, mys)
                    u_mid = np.clip(((mxs - ax0) * avx + (mys - ay0) * avy) / acl2, 0.0, 1.0)
                    z_lin_mid = za0 + (za1 - za0) * u_mid
                    if float(np.max(z_lin_mid - z_terr_mid)) >= 3.2:
                        if ext0 or ext1:
                            rail_trench_aprons.append((ax0, ay0, avx, avy, acl2, za0, za1, 1.85))

                        def _chord_lift(xs, ys, _ax0=ax0, _ay0=ay0, _avx=avx, _avy=avy, _acl2=acl2, _za0=za0, _za1=za1):
                            xs_a = np.asarray(xs, dtype=float)
                            ys_a = np.asarray(ys, dtype=float)
                            if len(xs_a) == 0:
                                return np.zeros(0, dtype=float)
                            z_terr = sample_z_rel(xs_a, ys_a)
                            u = np.clip(((xs_a - _ax0) * _avx + (ys_a - _ay0) * _avy) / _acl2, 0.0, 1.0)
                            z_lin = _za0 + (_za1 - _za0) * u
                            return np.maximum(0.0, z_lin - z_terr)

                        rail_lift_cache[key] = (_chord_lift, own_pts)
                        return _chord_lift, own_pts

        def _own_smooth_lift(xs, ys, _lvl=lvl, _ep_targets=endpoint_targets):
            xs_a = np.asarray(xs, dtype=float)
            ys_a = np.asarray(ys, dtype=float)
            if len(xs_a) == 0:
                return np.zeros(0, dtype=float)
            base_hi = float(_lvl) * deck_step_m
            out = np.full(len(xs_a), base_hi, dtype=float)
            for tx_e, ty_e, tgt_lvl in _ep_targets:
                base_lo = float(tgt_lvl) * deck_step_m
                ramp_len = max(28.0, 22.0 * max(1, _lvl - tgt_lvl))
                d = np.hypot(xs_a - tx_e, ys_a - ty_e)
                t = np.clip(d / ramp_len, 0.0, 1.0)
                cand = base_lo + (base_hi - base_lo) * (t * t * (3.0 - 2.0 * t))
                out = np.minimum(out, cand)
            return out

        rail_lift_cache[key] = (_own_smooth_lift, own_pts)
        return _own_smooth_lift, own_pts

    def _rail_apron_lift(xs, ys) -> np.ndarray:
        xs_a = np.asarray(xs, dtype=float)
        ys_a = np.asarray(ys, dtype=float)
        if not rail_trench_aprons or len(xs_a) == 0:
            return np.zeros(len(xs_a), dtype=float)
        z_terr = sample_z_rel(xs_a, ys_a)
        best_z = z_terr.copy()
        for ax0, ay0, avx, avy, acl2, za0, za1, lat_tol in rail_trench_aprons:
            chord_len = math.sqrt(acl2)
            dx = xs_a - ax0
            dy = ys_a - ay0
            u_raw = (dx * avx + dy * avy) / acl2
            perp = np.abs(dx * avy - dy * avx) / chord_len
            in_apron = (u_raw >= 0.0) & (u_raw <= 1.0) & (perp <= lat_tol)
            if np.any(in_apron):
                cand_z = za0 + (za1 - za0) * u_raw[in_apron]
                best_z[in_apron] = np.maximum(best_z[in_apron], cand_z)
        return np.maximum(0.0, best_z - z_terr)

    rail_trans_pts: dict[int, list[tuple[float, float]]] = {}
    elev_rail_entries: list[tuple[LineString, float, int, object, list[tuple[float, float]]]] = []
    rail_track_specs: list[tuple[LineString, LineString, int, str, object | None]] = []
    for seg, sub_raw, lvl, r_start, r_end, r_cls in rail_raw_splits:
        is_tram = r_cls == "tram"
        lift_fn = None
        if lvl == 0:
            if not is_tram:
                surface_rail_lw.append((seg, 1.35))
        else:
            hw_r = 1.35 if is_tram else 1.45
            lift_fn, own_pts = _get_rail_lift_fn(sub_raw, lvl, r_start, r_end)
            elev_rail_lw.setdefault(lvl, []).append((seg, hw_r))
            elev_rail_entries.append((seg, hw_r, lvl, lift_fn, own_pts))
            if own_pts:
                rail_trans_pts.setdefault(lvl, []).extend(own_pts)
        if is_tram:
            tram_split_lines.append((seg, lvl))
            rail_track_specs.append((seg, sub_raw, lvl, "tram", lift_fn))
        else:
            rail_track_specs.append((seg, sub_raw, lvl, "rail", lift_fn))

    trans_xy_by_lvl: dict[int, tuple[np.ndarray, np.ndarray]] = {
        lvl_k: (np.array([p[0] for p in pts_k], dtype=float), np.array([p[1] for p in pts_k], dtype=float))
        for lvl_k, pts_k in trans_pts_raw.items()
        if pts_k
    }
    rail_trans_xy: dict[int, tuple[np.ndarray, np.ndarray]] = {
        lvl_k: (np.array([p[0] for p in pts_k], dtype=float), np.array([p[1] for p in pts_k], dtype=float))
        for lvl_k, pts_k in rail_trans_pts.items()
        if pts_k
    }

    def _export_split_lines(line_specs: list[tuple[LineString, str, str, int]], t_map) -> list[dict]:
        items: list[dict] = []
        for ln, grp, r_cls, lvl in line_specs:
            if ln.length < 1.0:
                continue
            pts = _densify_line(ln, step_m=6.0)
            pxs = [p[0] for p in pts]
            pys = [p[1] for p in pts]
            zs = sample_z_rel(pxs, pys)
            if lvl > 0:
                zs = zs + _smoothstep_deck_lift(pxs, pys, lvl, t_map, deck_step_m=deck_step_m)
            zs = _elevate_water_crossings(pxs, pys, zs, water_union_large, clearance_m=3.2)
            coords_3d = [
                [round(p[0] - cx, 3), round(p[1] - cy, 3), round(float(z), 3)]
                for p, z in zip(pts, zs)
            ]
            items.append({"coords": coords_3d, "group": grp, "road_class": r_cls, "level": lvl})
        return items

    def _export_rail_track_lines() -> list[dict]:
        items: list[dict] = []
        for seg, sub_raw, lvl, kind, lift_fn in rail_track_specs:
            if seg.length < 1.0:
                continue
            pts = _densify_line(seg, step_m=3.0)
            pxs = [p[0] for p in pts]
            pys = [p[1] for p in pts]
            zs = sample_z_rel(pxs, pys)
            if lvl > 0 and lift_fn is not None:
                zs = zs + lift_fn(pxs, pys)
            elif lvl == 0 and kind == "rail":
                zs = zs + _rail_apron_lift(pxs, pys)
            zs = _elevate_water_crossings(pxs, pys, zs, water_union_large, clearance_m=3.2)
            s_offset = float(sub_raw.project(Point(seg.coords[0])))
            coords_3d = [
                [round(p[0] - cx, 3), round(p[1] - cy, 3), round(float(z), 3)]
                for p, z in zip(pts, zs)
            ]
            items.append({"coords": coords_3d, "kind": kind, "level": lvl, "s_offset": round(s_offset, 3)})
        return items

    net_seg_m = 5.0
    roads_out = _export_split_lines(surface_major_lines + elev_major_lines, trans_xy_by_lvl) if (layer_set is None or "roads" in layer_set) else []
    local_roads_out = _export_split_lines(surface_local_lines + elev_local_lines, trans_xy_by_lvl) if (layer_set is None or "local_roads" in layer_set) else []
    tram_lines_out = _export_split_lines([(ln, "", "tram", lvl) for ln, lvl in tram_split_lines], rail_trans_xy) if (layer_set is None or "tram_lines" in layer_set) else []
    rail_lines_out = [] if traffic_only else _export_rail_track_lines()

    if traffic_only:
        render_limits = cfg.get("render_limits", {})
        scene_data = {
            "project_id": project_id,
            "city": cfg.get("city", ""),
            "description": cfg.get("description", ""),
            "biome": cfg.get("biome", "temperate"),
            "max_total_cars": int(render_limits.get("max_total_cars", 1000)),
            "crs_metric": crs_metric,
            "origin_utm": [round(cx, 3), round(cy, 3)],
            "core_size_m": [round(core_w, 2), round(core_h, 2)],
            "buffered_size_m": [round(bmaxx - bminx, 2), round(bmaxy - bminy, 2)],
            "z_min_m": round(z_min_m, 2),
            "z_mean_rel_m": round(z_mean_rel, 2),
            "terrain_grid": terrain_grid,
            "buildings": [],
            "building_parts": [],
            "special_landmarks": [],
            "named_buildings": [],
            "roads": roads_out,
            "local_roads": local_roads_out,
            "tram_lines": tram_lines_out,
            "roads_tris": [],
            "roads_major_tris": [],
            "elevated_roads_by_level": {},
            "sidewalks_tris": [],
            "rail_tris": [],
            "elevated_rail_tris": [],
            "rail_lines": [],
            "bridge_piers": [],
            "parks": [],
            "plazas": [],
            "plaza_props": [],
            "parking_lots_tris": [],
            "parked_cars": [],
            "water": water_out,
            "trees": [],
        }
        out_path = out_path_override or resolve_path(f"rendering/geometry/{project_id}_scene.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(scene_data, separators=(",", ":")), encoding="utf-8")
        print(
            f"Exported traffic-only scene JSON -> {out_path.name} ({round(out_path.stat().st_size / (1024 * 1024), 2)} MB) "
            f"in {time.perf_counter() - t_exp_start:.1f}s: "
            f"{len(roads_out)} major roads, {len(local_roads_out)} local roads, {len(tram_lines_out)} tram lines"
        )
        return out_path

    roads_round_bufs = [
        ln.buffer(hw, quad_segs=5, cap_style="round", join_style="round")
        for ln, hw in surface_road_lw
        if ln.length >= 0.5
    ] + surface_road_portal_caps
    roads_poly = unary_union(roads_round_bufs).buffer(0).simplify(0.20, preserve_topology=True) if roads_round_bufs else None
    roads_major_poly = _union_lines_geom(surface_road_major_lw)
    roads_non_access_poly = _union_lines_geom(surface_non_access_lw)
    sidewalks_raw = _union_lines_geom(surface_sidewalk_road_lw + ped_lw)
    # Subtract surface road asphalt with positive clearance so sidewalks never overlap under asphalt
    if sidewalks_raw is not None and roads_poly is not None:
        sidewalks_poly = sidewalks_raw.difference(roads_poly.buffer(0.15, quad_segs=2)).buffer(0)
    else:
        sidewalks_poly = sidewalks_raw
    rail_poly = _union_lines_geom(surface_rail_lw)

    sidewalks_tris = _poly_to_3d_tris(
        sidewalks_poly,
        sample_z_rel,
        cx,
        cy,
        max_seg_m=3.5,
        bridge_water_geom=water_union_large,
        max_edge_m=5.0,
        terrain_tol_m=0.15,
    )
    roads_tris = _poly_to_3d_tris(
        roads_poly,
        sample_z_rel,
        cx,
        cy,
        max_seg_m=3.5,
        bridge_water_geom=water_union_large,
        max_edge_m=5.0,
        terrain_tol_m=0.15,
    )
    roads_major_tris = _poly_to_3d_tris(roads_major_poly, sample_z_rel, cx, cy, max_seg_m=net_seg_m, bridge_water_geom=water_union_large)
    rail_tris = _poly_to_3d_tris(
        rail_poly,
        sample_z_rel,
        cx,
        cy,
        max_seg_m=3.5,
        bridge_water_geom=water_union_large,
        z_lift_fn=_rail_apron_lift,
        max_edge_m=6.0,
        terrain_tol_m=0.18,
    )

    elevated_roads_by_level: dict[str, list] = {}
    for lvl_e in sorted(elev_road_lw.keys()):
        epoly = _union_elevated_lines_geom(elev_road_lw[lvl_e], trans_pts_raw.get(lvl_e, []))
        if epoly is None or epoly.is_empty:
            continue
        etris = _poly_to_3d_tris(
            epoly,
            sample_z_rel,
            cx,
            cy,
            max_seg_m=net_seg_m,
            bridge_water_geom=water_union_large,
            z_lift_fn=lambda xs_a, ys_a, l_cur=lvl_e: _smoothstep_deck_lift(xs_a, ys_a, l_cur, trans_xy_by_lvl, deck_step_m=deck_step_m, touchdown_sink_m=0.18),
        )
        if etris:
            elevated_roads_by_level[str(lvl_e)] = etris

    elevated_rail_tris: list = []
    for seg_re, hw_re, _lvl_re, lift_fn_re, own_pts_re in elev_rail_entries:
        erpoly = _union_elevated_lines_geom([(seg_re, hw_re)], own_pts_re)
        if erpoly is None or erpoly.is_empty:
            continue
        ertris = _poly_to_3d_tris(
            erpoly,
            sample_z_rel,
            cx,
            cy,
            max_seg_m=3.5,
            bridge_water_geom=water_union_large,
            z_lift_fn=lift_fn_re,
        )
        elevated_rail_tris.extend(ertris)

    # Export parks & plazas after roads/sidewalks so paved networks cut cleanly out of green park meshes
    parks_land_gdf = _read("parks_land", clip_geoms=True)
    if len(parks_land_gdf) > 0:
        pl_sub = parks_land_gdf["subtype"].astype(str).str.lower() if "subtype" in parks_land_gdf.columns else ""
        pl_cls = parks_land_gdf["class"].astype(str).str.lower() if "class" in parks_land_gdf.columns else ""
        is_plaza_mask = (pl_sub == "pedestrian") | (pl_cls.isin(["plaza", "pedestrian"]))
        plazas_gdf = parks_land_gdf[is_plaza_mask]
        green_parks_gdf = parks_land_gdf[~is_plaza_mask]
    else:
        plazas_gdf = parks_land_gdf
        green_parks_gdf = parks_land_gdf

    plaza_sub_parts = []
    if water_polys_raw:
        plaza_sub_parts.append(unary_union(water_polys_raw).buffer(0.20))
    if roads_poly is not None:
        plaza_sub_parts.append(roads_poly.buffer(0.20, quad_segs=2))
    plaza_subtract = unary_union(plaza_sub_parts) if plaza_sub_parts else None
    plazas_out, plaza_polys_raw = _export_flat_polys(plazas_gdf, subtract_geom=plaza_subtract, terrain_tol_m=0.25)

    sub_parts = []
    if plaza_polys_raw:
        sub_parts.append(unary_union(plaza_polys_raw).buffer(0.25))
    if water_polys_raw:
        sub_parts.append(unary_union(water_polys_raw).buffer(0.20))
    if roads_poly is not None:
        sub_parts.append(roads_poly.buffer(0.20, quad_segs=2))
    if sidewalks_poly is not None:
        sub_parts.append(sidewalks_poly.buffer(0.15, quad_segs=2))
    if rail_poly is not None:
        sub_parts.append(rail_poly.buffer(0.15, quad_segs=2))
    park_subtract = unary_union(sub_parts) if sub_parts else None
    parks_out, park_polys_raw = _export_flat_polys(green_parks_gdf, subtract_geom=park_subtract, terrain_tol_m=0.25)

    all_visible_road_geoms = surface_road_geoms + [ln for lns in elev_road_lw.values() for ln, _ in lns]
    bldg_base_union = unary_union(building_polys_for_trees) if building_polys_for_trees else None
    bldg_union = bldg_base_union.buffer(3.5, quad_segs=3) if bldg_base_union is not None else None
    bldg_union_tight = bldg_base_union.buffer(0.5, quad_segs=2) if bldg_base_union is not None else None
    bldg_union_car = bldg_base_union.buffer(1.8, quad_segs=2) if bldg_base_union is not None else None
    road_union = unary_union(all_visible_road_geoms).buffer(5.5, quad_segs=3) if all_visible_road_geoms else None
    ped_union = unary_union(surface_ped_geoms).buffer(1.8, quad_segs=3) if surface_ped_geoms else None
    park_union = unary_union(park_polys_raw) if park_polys_raw else None
    plaza_union = unary_union(plaza_polys_raw) if plaza_polys_raw else None

    # Concrete bridge piers under elevated highway decks & rail viaducts (clear of surface streets & water)
    bridge_piers_out: list[list[float]] = []
    pier_cands: list[tuple[float, float, int, float, dict | None, object | None]] = []
    for lvl_p, lw_list in elev_road_lw.items():
        for ln, hw_p in lw_list:
            if ln.length < 28.0:
                continue
            for dist in np.arange(14.0, ln.length - 12.0, 26.0):
                pt_p = ln.interpolate(dist)
                pier_cands.append((float(pt_p.x), float(pt_p.y), lvl_p, float(hw_p), trans_xy_by_lvl, None))
    for ln, hw_p, lvl_p, lift_fn_p, _own_pts_p in elev_rail_entries:
        if ln.length < 28.0:
            continue
        for dist in np.arange(14.0, ln.length - 12.0, 26.0):
            pt_p = ln.interpolate(dist)
            pier_cands.append((float(pt_p.x), float(pt_p.y), lvl_p, max(2.2, float(hw_p) * 1.8), None, lift_fn_p))

    if pier_cands:
        pxs_p = np.array([c[0] for c in pier_cands], dtype=float)
        pys_p = np.array([c[1] for c in pier_cands], dtype=float)
        ok_p = contains_xy(active_poly, pxs_p, pys_p)
        if roads_poly is not None:
            ok_p &= ~contains_xy(roads_poly, pxs_p, pys_p)
        if water_union is not None:
            ok_p &= ~contains_xy(water_union, pxs_p, pys_p)
        kept_piers: list[tuple[float, float]] = []
        valid_cands = [c for c, flag in zip(pier_cands, ok_p) if flag]
        if valid_cands:
            vxs = [c[0] for c in valid_cands]
            vys = [c[1] for c in valid_cands]
            zgs = sample_z_rel(vxs, vys)
            for (wx, wy, lvl_p, hw_p, t_map, lift_fn_p), zg in zip(valid_cands, zgs):
                if lift_fn_p is not None:
                    lift = float(lift_fn_p([wx], [wy])[0])
                else:
                    lift = float(_smoothstep_deck_lift([wx], [wy], lvl_p, t_map, deck_step_m=deck_step_m)[0])
                if lift < 3.2:
                    continue
                if any((wx - ox) ** 2 + (wy - oy) ** 2 < (14.0 * 14.0) for ox, oy in kept_piers):
                    continue
                kept_piers.append((wx, wy))
                bridge_piers_out.append([
                    round(wx - cx, 3),
                    round(wy - cy, 3),
                    round(float(zg), 3),
                    round(float(zg) + lift, 3),
                    round(min(5.0, hw_p), 2),
                ])

    # 4b. Surface parking lot pads & vectorized parked cars (capped at <= max_parked_cars)
    rng = np.random.default_rng(42)
    render_limits = cfg.get("render_limits", {})
    cfg_max_total_cars = int(render_limits.get("max_total_cars", 1000))
    cfg_max_parked = int(render_limits.get("max_parked_cars", 850))
    active_area_ratio = min(1.0, ((bmaxx - bminx) * (bmaxy - bminy)) / max(1.0, core_w * core_h))
    eff_max_parked = max(120, int(round(cfg_max_parked * active_area_ratio))) if clip_bbox_metric is not None else cfg_max_parked

    parking_lots_tris: list[list[list[float]]] = []
    parked_cars_out: list[list] = []
    if surface_parking_aisle_lines:
        aisle_lw = [(ln, 6.8) for ln in surface_parking_aisle_lines]
        lots_poly = _union_lines_geom(aisle_lw)
        if lots_poly is not None:
            for blocker in (bldg_union_tight, park_union, plaza_union, water_union):
                if blocker is not None:
                    lots_poly = lots_poly.difference(blocker)
            if roads_non_access_poly is not None:
                lots_poly = lots_poly.difference(roads_non_access_poly.buffer(0.2))
            lots_poly = lots_poly.buffer(0)
            if not lots_poly.is_empty:
                parking_lots_tris = _poly_to_3d_tris(lots_poly, sample_z_rel, cx, cy, max_seg_m=net_seg_m)
                lots_safe = lots_poly.buffer(-1.1)
                if lots_safe.is_empty:
                    lots_safe = lots_poly

                raw_px_list: list[float] = []
                raw_py_list: list[float] = []
                raw_ang_list: list[float] = []

                for ln in surface_parking_aisle_lines:
                    for dist in np.arange(4.0, ln.length - 3.5, 4.4):
                            p0 = ln.interpolate(dist)
                            p1 = ln.interpolate(min(ln.length, dist + 0.8))
                            dx, dy = p1.x - p0.x, p1.y - p0.y
                            seg_l = float(np.hypot(dx, dy))
                            if seg_l < 1e-4:
                                continue
                            line_ang = float(np.arctan2(dy, dx))
                            nx, ny = -dy / seg_l, dx / seg_l
                            for side in (-1.0, 1.0):
                                if rng.random() >= 0.38:
                                    continue
                                raw_px_list.append(float(p0.x + side * nx * 4.0))
                                raw_py_list.append(float(p0.y + side * ny * 4.0))
                                raw_ang_list.append(line_ang + (np.pi * 0.5))

                if raw_px_list:
                    rpx = np.asarray(raw_px_list, dtype=float)
                    rpy = np.asarray(raw_py_list, dtype=float)
                    rang = np.asarray(raw_ang_list, dtype=float)
                    ok = contains_xy(lots_safe, rpx, rpy)
                    if roads_poly is not None:
                        ok &= ~contains_xy(roads_poly, rpx, rpy)
                    if bldg_union_car is not None:
                        ok &= ~contains_xy(bldg_union_car, rpx, rpy)
                    rpx, rpy, rang = rpx[ok], rpy[ok], rang[ok]

                    car_cells: dict[tuple[int, int], list[tuple[float, float]]] = {}
                    car_cand_list: list[tuple[float, float, float, int]] = []
                    car_idx_counter = 0
                    for px_v, py_v, c_ang in zip(rpx, rpy, rang):
                        px, py = float(px_v), float(py_v)
                        cell = (int(px // 3.6), int(py // 3.6))
                        too_close = False
                        for dxc in (-1, 0, 1):
                            for dyc in (-1, 0, 1):
                                for ox, oy in car_cells.get((cell[0] + dxc, cell[1] + dyc), ()):
                                    if (px - ox) ** 2 + (py - oy) ** 2 < (3.6 * 3.6):
                                        too_close = True
                                        break
                                if too_close:
                                    break
                            if too_close:
                                break
                        if not too_close:
                            car_cells.setdefault(cell, []).append((px, py))
                            car_cand_list.append((px, py, float(c_ang), car_idx_counter % 6))
                            car_idx_counter += 1

                    if len(car_cand_list) > eff_max_parked:
                        keep_idxs = np.sort(rng.choice(len(car_cand_list), size=eff_max_parked, replace=False))
                        car_cand_list = [car_cand_list[int(i)] for i in keep_idxs]

                    if car_cand_list:
                        czs = sample_z_rel([c[0] for c in car_cand_list], [c[1] for c in car_cand_list])
                        for (px, py, c_ang, col_i), cz in zip(car_cand_list, czs):
                            parked_cars_out.append([
                                round(px - cx, 3),
                                round(py - cy, 3),
                                round(float(cz), 3),
                                round(float(c_ang), 3),
                                col_i,
                            ])

    # 4c. Civic plaza furniture anchors (patios & benches)
    plaza_props_out: list[dict] = []
    plaza_raw_cands: list[tuple[float, float, str, float, int]] = []
    for p_idx_pl, p in enumerate(plaza_polys_raw):
        if p.area < 100.0:
            continue
        safe_pl = p.buffer(-2.5)
        if safe_pl.is_empty:
            continue
        pxs, pys = _sample_poly_grid(p, erode_m=2.8)
        if len(pxs) == 0:
            continue
        ok_pl = contains_xy(safe_pl, pxs, pys)
        if bldg_union_tight is not None:
            ok_pl &= ~contains_xy(bldg_union_tight, pxs, pys)
        if roads_poly is not None:
            ok_pl &= ~dwithin(roads_poly, points(pxs, pys), 1.0)
        if water_union is not None:
            ok_pl &= ~contains_xy(water_union, pxs, pys)
        pxs, pys = pxs[ok_pl], pys[ok_pl]
        if len(pxs) == 0:
            continue
        pl_seed = int(hashlib.md5(f"{round(p.centroid.x, 1)}_{round(p.centroid.y, 1)}".encode("utf-8")).hexdigest()[:8], 16)
        pl_rng = np.random.default_rng(pl_seed)
        target_pl = min(4, max(1, int(p.area // 260.0) + 1))
        order_pl = pl_rng.permutation(len(pxs))
        placed_pl: list[tuple[float, float]] = []
        for idx_pl in order_pl:
            if len(placed_pl) >= target_pl:
                break
            ax, ay = float(pxs[idx_pl]), float(pys[idx_pl])
            if any((ax - ox) ** 2 + (ay - oy) ** 2 < 64.0 for ox, oy in placed_pl):
                continue
            placed_pl.append((ax, ay))
            k_pl = "patio" if (len(placed_pl) % 2 == 1) else "bench"
            ang_pl = round(float(pl_rng.uniform(0.0, np.pi)), 3)
            plaza_raw_cands.append((ax, ay, k_pl, ang_pl, (p_idx_pl + len(placed_pl)) % 4))

    if plaza_raw_cands:
        pzs = sample_z_rel([q[0] for q in plaza_raw_cands], [q[1] for q in plaza_raw_cands])
        for (ax, ay, k_pl, ang_pl, col_pl), pz in zip(plaza_raw_cands, pzs):
            plaza_props_out.append(
                {
                    "kind": k_pl,
                    "x": round(ax - cx, 3),
                    "y": round(ay - cy, 3),
                    "z": round(float(pz), 3),
                    "ang": ang_pl,
                    "color_idx": col_pl,
                }
            )

    # 4d. Micro-district landmarks (configured point_landmarks + highway gantries + park fountains)
    to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    ring_fountain_world_pts: list[tuple[float, float]] = []

    for pl_def in point_landmark_defs:
        px_l, py_l = to_metric.transform(float(pl_def["lon"]), float(pl_def["lat"]))
        if active_poly.contains(Point(px_l, py_l)):
            pz_l = float(sample_z_rel([px_l], [py_l])[0])
            entry = {
                "type": str(pl_def["type"]),
                "name": str(pl_def.get("name") or ""),
                "x": round(float(px_l - cx), 3),
                "y": round(float(py_l - cy), 3),
                "z_base": round(pz_l, 3),
            }
            if "angle_rad" in pl_def:
                entry["angle_rad"] = float(pl_def["angle_rad"])
            if "length_m" in pl_def:
                entry["length_m"] = float(pl_def["length_m"])
            special_landmarks.append(entry)
            if pl_def.get("type") == "ring_fountain":
                ring_fountain_world_pts.append((float(px_l), float(py_l)))

    # Overhead highway signage gantries along main non-tunnel motorway spines
    if visible_motorway_spines:
        gantry_pts: list[tuple[float, float]] = []
        for ln, lvl_m in visible_motorway_spines:
            d_start = min(55.0, ln.length * 0.5)
            for dist in np.arange(d_start, ln.length - 15.0, 180.0):
                gp0 = ln.interpolate(dist)
                gp1 = ln.interpolate(min(ln.length, dist + 1.0))
                gx, gy = float(gp0.x), float(gp0.y)
                if not active_poly.contains(Point(gx, gy)):
                    continue
                if any((gx - ox) ** 2 + (gy - oy) ** 2 < (110.0 * 110.0) for ox, oy in gantry_pts):
                    continue
                gantry_pts.append((gx, gy))
                g_ang = float(np.arctan2(gp1.y - gp0.y, gp1.x - gp0.x))
                gz_gantry = float(sample_z_rel([gx], [gy])[0])
                if lvl_m > 0:
                    gz_gantry += float(_smoothstep_deck_lift([gx], [gy], lvl_m, trans_xy_by_lvl, deck_step_m=deck_step_m)[0])
                special_landmarks.append(
                    {
                        "type": "highway_gantry",
                        "x": round(gx - cx, 3),
                        "y": round(gy - cy, 3),
                        "z_base": round(gz_gantry, 3),
                        "angle_rad": round(g_ang, 4),
                        "width_m": 15.0,
                    }
                )

    # Decorative park water fountains in larger parks away from any ring fountain
    park_fountain_pts: list[tuple[float, float]] = list(ring_fountain_world_pts)
    pf_added = 0
    for pk_p in sorted(park_polys_raw, key=lambda g: g.area, reverse=True):
        if pf_added >= 5 or pk_p.area < 1600.0:
            break
        safe_pf = pk_p.buffer(-5.0)
        if safe_pf.is_empty:
            continue
        cand_pt = pk_p.centroid if safe_pf.contains(pk_p.centroid) else safe_pf.representative_point()
        px_f, py_f = float(cand_pt.x), float(cand_pt.y)
        pt_f = Point(px_f, py_f)
        if bldg_union_tight is not None and bldg_union_tight.contains(pt_f):
            continue
        if roads_poly is not None and dwithin(roads_poly, pt_f, 3.0):
            continue
        if water_union is not None and water_union.contains(pt_f):
            continue
        if any((px_f - ox) ** 2 + (py_f - oy) ** 2 < (70.0 * 70.0) for ox, oy in park_fountain_pts):
            continue
        park_fountain_pts.append((px_f, py_f))
        pfz = float(sample_z_rel([px_f], [py_f])[0])
        special_landmarks.append(
            {
                "type": "park_fountain",
                "x": round(px_f - cx, 3),
                "y": round(py_f - cy, 3),
                "z_base": round(pfz, 3),
            }
        )
        pf_added += 1

    # 5. Deterministic Low-Poly Trees (parks + major road boulevards, cleared from buildings/roads/water)

    def _is_clear(pt: Point) -> bool:
        if bldg_union is not None and bldg_union.contains(pt):
            return False
        if road_union is not None and road_union.contains(pt):
            return False
        if ped_union is not None and ped_union.contains(pt):
            return False
        if water_union is not None and water_union.contains(pt):
            return False
        return True

    trees_out: list[list[float]] = []
    tree_mode = "synthetic_grid"

    if naip_bands is not None and dsm_arr is not None:
        tree_mode = "naip_ndvi_lidar_chm"
        gx0 = math.floor(bminx / 3.0) * 3.0 + 1.5
        gy0 = math.floor(bminy / 3.0) * 3.0 + 1.5
        gx_t = np.arange(gx0, bmaxx, 3.0)
        gy_t = np.arange(gy0, bmaxy, 3.0)
        gx_t = gx_t[gx_t >= bminx]
        gy_t = gy_t[gy_t >= bminy]
        txx, tyy = np.meshgrid(gx_t, gy_t)
        cxs, cys = txx.ravel(), tyy.ravel()

        r_v, g_v, _, nir_v = _sample_naip_rgbnir(cxs, cys)
        ndvi_v = (nir_v - r_v) / (nir_v + r_v + 1e-5)
        dsm_v, dsm_ok = _sample_dsm_abs(cxs, cys)
        dem_v = _sample_dem_bilinear(cxs, cys) + z_min_m
        chm_v = dsm_v - dem_v

        veg_mask = dsm_ok & (ndvi_v >= 0.18) & (g_v >= r_v * 0.92) & (chm_v >= 2.2) & (chm_v <= 30.0)
        cxs, cys, chm_v = cxs[veg_mask], cys[veg_mask], chm_v[veg_mask]

        if len(cxs) > 0:
            clear_mask = np.ones(len(cxs), dtype=bool)
            for blocker in (bldg_union, road_union, ped_union, water_union):
                if blocker is not None:
                    clear_mask &= ~contains_xy(blocker, cxs, cys)
            cxs, cys, chm_v = cxs[clear_mask], cys[clear_mask], chm_v[clear_mask]

        if len(cxs) > 0:
            in_park = contains_xy(park_union, cxs, cys) if park_union is not None else np.zeros(len(cxs), dtype=bool)
            # Process park canopies first, taller canopies first, with world-coord tie-breaking
            order = np.lexsort((cxs, cys, -chm_v, ~in_park))
            kept_pts: list[tuple[float, float, float, bool]] = []
            occ_cells: dict[tuple[int, int], list[tuple[float, float]]] = {}
            cell_sz = 6.5

            for idx_k in order:
                tx = float(cxs[idx_k])
                ty = float(cys[idx_k])
                chm = float(chm_v[idx_k])
                is_pk = bool(in_park[idx_k])
                min_dist = 6.5 if is_pk else 8.5
                min_d2 = min_dist * min_dist
                cell = (int(tx // cell_sz), int(ty // cell_sz))
                too_close = False
                for dx_c in (-2, -1, 0, 1, 2):
                    for dy_c in (-2, -1, 0, 1, 2):
                        for ox, oy in occ_cells.get((cell[0] + dx_c, cell[1] + dy_c), ()):
                            if (tx - ox) ** 2 + (ty - oy) ** 2 < min_d2:
                                too_close = True
                                break
                        if too_close:
                            break
                    if too_close:
                        break
                if not too_close:
                    occ_cells.setdefault(cell, []).append((tx, ty))
                    kept_pts.append((tx, ty, chm, is_pk))

            if kept_pts:
                tzs = sample_z_rel([p[0] for p in kept_pts], [p[1] for p in kept_pts])
                for ((tx, ty, chm, _), tz) in zip(kept_pts, tzs):
                    scale = round(float(np.clip(chm / 9.0, 0.72, 1.55)), 2)
                    t_hash = int(hashlib.md5(f"{round(tx, 1)}_{round(ty, 1)}".encode("utf-8")).hexdigest()[:8], 16)
                    variant = int(t_hash % 60)
                    trees_out.append([round(tx - cx, 3), round(ty - cy, 3), round(float(tz), 3), scale, variant])
    else:
        tree_candidates: list[tuple[float, float]] = []
        occupied_cells: set[tuple[int, int]] = set()
        min_tree_cell_m = 7.5

        def _try_add_tree(tx: float, ty: float, pt: Point) -> None:
            cell = (int(tx // min_tree_cell_m), int(ty // min_tree_cell_m))
            for dx_c in (-1, 0, 1):
                for dy_c in (-1, 0, 1):
                    if (cell[0] + dx_c, cell[1] + dy_c) in occupied_cells:
                        if dx_c == 0 and dy_c == 0:
                            return
            if _is_clear(pt):
                occupied_cells.add(cell)
                tree_candidates.append((tx, ty))

        # Park trees (denser jittered global 10m grid)
        if park_union is not None:
            pminx, pminy, pmaxx, pmaxy = park_union.bounds
            px_lo, px_hi = max(pminx, bminx), min(pmaxx, bmaxx)
            py_lo, py_hi = max(pminy, bminy), min(pmaxy, bmaxy)
            xs = np.arange(math.floor(px_lo / 10.0) * 10.0, px_hi, 10.0)
            ys = np.arange(math.floor(py_lo / 10.0) * 10.0, py_hi, 10.0)
            xs = xs[xs >= px_lo]
            ys = ys[ys >= py_lo]
            for gx_pt in xs:
                for gy_pt in ys:
                    h_bytes = hashlib.md5(f"{gx_pt:.1f}_{gy_pt:.1f}".encode("utf-8")).digest()
                    ux = int.from_bytes(h_bytes[0:4], "big") / 4294967295.0
                    uy = int.from_bytes(h_bytes[4:8], "big") / 4294967295.0
                    jx = float(gx_pt + (ux * 6.4 - 3.2))
                    jy = float(gy_pt + (uy * 6.4 - 3.2))
                    pt = Point(jx, jy)
                    if park_union.contains(pt):
                        _try_add_tree(jx, jy, pt)

        # Street trees along major avenues (~18m spacing) & local streets (~24m spacing)
        if len(roads_gdf) > 0:
            for grp_name, spacing_m, offset_m in (("road_major", 18.0, 7.2), ("road_local", 24.0, 5.2)):
                sub_roads = roads_gdf[roads_gdf["network_group"] == grp_name]
                for geom in sub_roads.geometry.tolist():
                    lines = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
                    for ln in lines:
                        if not isinstance(ln, LineString) or ln.length < 18.0:
                            continue
                        for dist in np.arange(10.0, ln.length - 6.0, spacing_m):
                            p0 = ln.interpolate(dist)
                            p1 = ln.interpolate(min(ln.length, dist + 1.0))
                            dx, dy = p1.x - p0.x, p1.y - p0.y
                            norm = float(np.hypot(dx, dy))
                            if norm < 1e-6:
                                continue
                            nx, ny = -dy / norm, dx / norm
                            for side in (-1.0, 1.0):
                                tx = float(p0.x + side * nx * offset_m)
                                ty = float(p0.y + side * ny * offset_m)
                                pt = Point(tx, ty)
                                if active_poly.contains(pt):
                                    _try_add_tree(tx, ty, pt)

        if tree_candidates:
            tzs = sample_z_rel([p[0] for p in tree_candidates], [p[1] for p in tree_candidates])
            for ((tx, ty), tz) in zip(tree_candidates, tzs):
                t_bytes = hashlib.md5(f"{round(tx, 1)}_{round(ty, 1)}".encode("utf-8")).digest()
                t_hash = int.from_bytes(t_bytes[0:4], "big")
                u_sc = int.from_bytes(t_bytes[4:8], "big") / 4294967295.0
                scale = round(float(0.78 + u_sc * 0.50), 2)
                variant = int(t_hash % 60)
                trees_out.append([round(tx - cx, 3), round(ty - cy, 3), round(float(tz), 3), scale, variant])

    scene_data = {
        "project_id": project_id,
        "city": cfg.get("city", ""),
        "description": cfg.get("description", ""),
        "biome": cfg.get("biome", "temperate"),
        "max_total_cars": cfg_max_total_cars,
        "crs_metric": crs_metric,
        "origin_utm": [round(cx, 3), round(cy, 3)],
        "core_size_m": [round(core_w, 2), round(core_h, 2)],
        "buffered_size_m": [round(bmaxx - bminx, 2), round(bmaxy - bminy, 2)],
        "z_min_m": round(z_min_m, 2),
        "z_mean_rel_m": round(z_mean_rel, 2),
        "terrain_grid": terrain_grid,
        "buildings": buildings_out,
        "building_parts": parts_out,
        "special_landmarks": special_landmarks,
        "named_buildings": named_buildings_out,
        "roads": roads_out,
        "local_roads": local_roads_out,
        "tram_lines": tram_lines_out,
        "roads_tris": roads_tris,
        "roads_major_tris": roads_major_tris,
        "elevated_roads_by_level": elevated_roads_by_level,
        "sidewalks_tris": sidewalks_tris,
        "rail_tris": rail_tris,
        "elevated_rail_tris": elevated_rail_tris,
        "rail_lines": rail_lines_out,
        "bridge_piers": bridge_piers_out,
        "parks": parks_out,
        "plazas": plazas_out,
        "plaza_props": plaza_props_out,
        "parking_lots_tris": parking_lots_tris,
        "parked_cars": parked_cars_out,
        "water": water_out,
        "trees": trees_out,
    }

    out_path = out_path_override or resolve_path(f"rendering/geometry/{project_id}_scene.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(scene_data, separators=(",", ":")), encoding="utf-8")
    print(
        f"Exported scene JSON -> {out_path.name} ({round(out_path.stat().st_size / (1024 * 1024), 2)} MB) "
        f"in {time.perf_counter() - t_exp_start:.1f}s: "
        f"{len(buildings_out)} buildings, {len(parts_out)} parts, "
        f"{len(roads_tris)} road tris, {len(sidewalks_tris)} sidewalk tris, "
        f"{len(parking_lots_tris)} lot tris, {len(parked_cars_out)} parked cars, "
        f"{len(plazas_out)} plazas ({len(plaza_props_out)} props), "
        f"{roof_prop_total} roof props, {len(trees_out)} trees ({tree_mode})"
    )
    print(
        f"Detail pass metrics -> lidar_height_upgraded={lidar_height_upgraded}, "
        f"lidar_penthouses={lidar_penthouse_count}, roof_styles={roof_style_counts}, "
        f"roof_prop_kinds={roof_prop_kinds}"
    )
    print(
        f"Hero & micro-district metrics -> hero_tags={hero_tag_counts}, "
        f"special_landmarks={len(special_landmarks)}, tram_lines={len(tram_lines_out)}"
    )
    elev_tri_counts = {k: len(v) for k, v in elevated_roads_by_level.items()}
    print(
        f"Multi-level & tunnels -> tunnels_skipped={tunnels_skipped}, "
        f"elevated_road_tris={elev_tri_counts}, elevated_rail_tris={len(elevated_rail_tris)}, "
        f"bridge_piers={len(bridge_piers_out)}"
    )
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Export Mini Cities metric 3D scene JSON")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    args = parser.parse_args()
    export_scene(load_config(args.config))


if __name__ == "__main__":
    main()
