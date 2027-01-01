"""Deterministic low-poly tree export (NAIP NDVI + LiDAR CHM with synthetic fallback)."""

from __future__ import annotations

import hashlib
import math
from typing import Callable

import geopandas as gpd
import numpy as np
from shapely import contains_xy, dwithin, points
from shapely.geometry import LineString, Point


def export_trees(
    *,
    bminx: float,
    bminy: float,
    bmaxx: float,
    bmaxy: float,
    cx: float,
    cy: float,
    z_min_m: float,
    active_poly,
    naip_available: bool,
    dsm_available: bool,
    sample_naip_rgbnir: Callable,
    sample_dsm_abs: Callable,
    sample_dem_bilinear: Callable,
    sample_z_rel: Callable,
    bldg_union,
    road_union,
    ped_union,
    water_union,
    park_union,
    roads_gdf: gpd.GeoDataFrame,
    playing_surface_union=None,
    airfield_union=None,
) -> tuple[list[list[float]], str]:
    """Export deterministic tree instances [x, y, z, scale, variant] and return mode name."""
    naip_bands = True if naip_available else None
    dsm_arr = True if dsm_available else None
    _sample_naip_rgbnir = sample_naip_rgbnir
    _sample_dsm_abs = sample_dsm_abs
    _sample_dem_bilinear = sample_dem_bilinear

    def _is_clear(pt: Point) -> bool:
        if bldg_union is not None and bldg_union.contains(pt):
            return False
        if road_union is not None and road_union.contains(pt):
            return False
        if ped_union is not None and ped_union.contains(pt):
            return False
        if water_union is not None and water_union.contains(pt):
            return False
        if playing_surface_union is not None and playing_surface_union.contains(pt):
            return False
        if airfield_union is not None and airfield_union.contains(pt):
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
            for blocker in (bldg_union, road_union, ped_union, water_union, playing_surface_union, airfield_union):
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


    return trees_out, tree_mode
