"""Water, roads, elevated bridges, rail, parks, plazas, parking lots, and props export."""

from __future__ import annotations

import hashlib
import math
from typing import Any, Callable

import geopandas as gpd
import numpy as np
from pyproj import Transformer
from shapely import constrained_delaunay_triangles, contains_xy, dwithin, points, segmentize
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import nearest_points, unary_union

from rendering.geometry.export_airfield import build_airfield_layers
from rendering.geometry.export_sports import build_sports_layers
from rendering.geometry.geom_helpers import (
    _clean_ring,
    _clean_str,
    _col_list,
    _densify_line,
    _elevate_water_crossings,
    _extend_line_end,
    _poly_to_3d_tris,
    _polygon_to_dict,
    _refine_tris_against_terrain,
    _smoothstep_deck_lift,
    _split_line_by_levels,
    _subdivide_long_tris,
    _union_elevated_lines_geom,
    _union_lines_geom,
)


def export_networks(
    *,
    cfg: dict,
    project_id: str,
    crs_metric: str,
    cx: float,
    cy: float,
    core_w: float,
    core_h: float,
    bminx: float,
    bminy: float,
    bmaxx: float,
    bmaxy: float,
    z_min_m: float,
    z_mean_rel: float,
    terrain_grid: dict,
    clip_bbox_metric: tuple[float, float, float, float] | None,
    active_poly,
    layer_set: set[str] | None,
    traffic_only: bool,
    read_layer: Callable[..., gpd.GeoDataFrame],
    sample_z_rel: Callable,
    sample_poly_grid: Callable,
    building_polys_for_trees: list,
    point_landmark_defs: list[dict],
    special_landmarks: list[dict],
) -> dict[str, Any]:
    """Export water, roads, rail, bridges, parks, plazas, parking lots, and street props."""
    _read = read_layer
    _sample_poly_grid = sample_poly_grid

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
            "sports_layers": {},
            "sports_count": 0,
            "airfield_layers": {},
            "airfield_count": 0,
        }
        return {"traffic_only_scene": scene_data}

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
    parks_land_raw = _read("parks_land", clip_geoms=False)
    parks_land_gdf = parks_land_raw.copy()
    if len(parks_land_gdf) > 0 and active_poly is not None:
        parks_land_gdf["geometry"] = parks_land_gdf.geometry.intersection(active_poly)
        parks_land_gdf = parks_land_gdf[~parks_land_gdf.geometry.is_empty].copy()
    if len(parks_land_gdf) > 0:
        pl_sub = parks_land_gdf["subtype"].astype(str).str.lower() if "subtype" in parks_land_gdf.columns else ""
        pl_cls = parks_land_gdf["class"].astype(str).str.lower() if "class" in parks_land_gdf.columns else ""
        is_plaza_mask = (pl_sub == "pedestrian") | (pl_cls.isin(["plaza", "pedestrian"]))
        is_sports_mask = pl_cls.isin(["pitch", "track"])
        plazas_gdf = parks_land_gdf[is_plaza_mask & (~is_sports_mask)]
        green_parks_gdf = parks_land_gdf[~is_plaza_mask & (~is_sports_mask)]
        gp_sub = green_parks_gdf["subtype"].astype(str).str.lower() if "subtype" in green_parks_gdf.columns else ""
        gp_cls = green_parks_gdf["class"].astype(str).str.lower() if "class" in green_parks_gdf.columns else ""
        is_cemetery_mask = (gp_sub == "cemetery") | (gp_cls.isin(["cemetery", "grave_yard"]))
        cemeteries_gdf = green_parks_gdf[is_cemetery_mask]
        is_preserve_mask = (~is_cemetery_mask) & (
            gp_sub.isin(["forest", "protected", "shrub"])
            | gp_cls.isin(["forest", "national_park", "wood", "nature_reserve"])
        )
        preserves_gdf = green_parks_gdf[is_preserve_mask]
        manicured_parks_gdf = green_parks_gdf[(~is_cemetery_mask) & (~is_preserve_mask)]
    else:
        plazas_gdf = parks_land_gdf
        green_parks_gdf = parks_land_gdf
        cemeteries_gdf = parks_land_gdf
        preserves_gdf = parks_land_gdf
        manicured_parks_gdf = parks_land_gdf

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
    cemeteries_out, cemetery_polys_raw = _export_flat_polys(cemeteries_gdf, subtract_geom=park_subtract, terrain_tol_m=0.25)
    cemetery_union = unary_union(cemetery_polys_raw) if cemetery_polys_raw else None
    if cemetery_union is not None and not cemetery_union.is_empty:
        non_cem_sub_parts = list(sub_parts) + [cemetery_union.buffer(0.10)]
        non_cem_subtract = unary_union(non_cem_sub_parts)
    else:
        non_cem_subtract = park_subtract
    parks_out, manicured_polys_raw = _export_flat_polys(manicured_parks_gdf, subtract_geom=non_cem_subtract, terrain_tol_m=0.25)
    preserves_out, preserve_polys_raw = _export_flat_polys(preserves_gdf, subtract_geom=non_cem_subtract, terrain_tol_m=0.25)
    park_polys_raw = manicured_polys_raw + preserve_polys_raw + cemetery_polys_raw

    all_visible_road_geoms = surface_road_geoms + [ln for lns in elev_road_lw.values() for ln, _ in lns]
    bldg_base_union = unary_union(building_polys_for_trees) if building_polys_for_trees else None
    bldg_union = bldg_base_union.buffer(3.5, quad_segs=3) if bldg_base_union is not None else None
    bldg_union_tight = bldg_base_union.buffer(0.5, quad_segs=2) if bldg_base_union is not None else None
    bldg_union_car = bldg_base_union.buffer(1.8, quad_segs=2) if bldg_base_union is not None else None
    road_union = unary_union(all_visible_road_geoms).buffer(5.5, quad_segs=3) if all_visible_road_geoms else None
    ped_union = unary_union(surface_ped_geoms).buffer(1.8, quad_segs=3) if surface_ped_geoms else None
    park_union = unary_union(park_polys_raw) if park_polys_raw else None
    plaza_union = unary_union(plaza_polys_raw) if plaza_polys_raw else None

    # 9C.6 Procedural sports fields, courts, tracks (read unclipped so OBBs match across cells)
    sports_sub_parts: list = []
    if non_cem_subtract is not None and not non_cem_subtract.is_empty:
        sports_sub_parts.append(non_cem_subtract)
    if bldg_base_union is not None and not bldg_base_union.is_empty:
        sports_sub_parts.append(bldg_base_union.buffer(0.15, quad_segs=2))
    sports_subtract = unary_union(sports_sub_parts) if sports_sub_parts else None
    if len(parks_land_raw) > 0 and "class" in parks_land_raw.columns:
        sports_gdf = parks_land_raw[
            parks_land_raw["class"].astype(str).str.lower().isin(["pitch", "track"])
        ].copy()
    else:
        sports_gdf = parks_land_raw.iloc[0:0].copy()
    sports_res = build_sports_layers(
        sports_gdf,
        crs_metric=crs_metric,
        active_poly=active_poly,
        subtract_geom=sports_subtract,
        sample_z_rel=sample_z_rel,
        cx=cx,
        cy=cy,
        poly_to_3d_tris=_poly_to_3d_tris,
    )
    sports_layers = sports_res["sports_layers"]
    playing_surface_union = sports_res["playing_surface_union"]
    sports_count = sports_res["sports_count"]
    sports_by_kind = sports_res["sports_by_kind"]

    # Airfield pavement & runway markings from Overture infrastructure (runway/taxiway/apron)
    airfield_gdf = _read("airfield", clip_geoms=False)
    airfield_sub_parts: list = []
    if bldg_base_union is not None and not bldg_base_union.is_empty:
        airfield_sub_parts.append(bldg_base_union.buffer(0.15, quad_segs=2))
    if water_union is not None and not water_union.is_empty:
        airfield_sub_parts.append(water_union)
    if roads_poly is not None and not roads_poly.is_empty:
        airfield_sub_parts.append(roads_poly)
    airfield_subtract = unary_union(airfield_sub_parts) if airfield_sub_parts else None
    airfield_res = build_airfield_layers(
        airfield_gdf,
        active_poly=active_poly,
        crs_metric=crs_metric,
        subtract_geom=airfield_subtract,
        sample_z_rel=sample_z_rel,
        cx=cx,
        cy=cy,
        poly_to_3d_tris=_poly_to_3d_tris,
    )
    airfield_layers = airfield_res["airfield_layers"]
    airfield_union = airfield_res["airfield_union"]
    airfield_count = airfield_res["airfield_count"]
    airfield_by_class = airfield_res["airfield_by_class"]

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

    # Mapped park fountains strictly from offline-cached OSM amenity=fountain records (9C.5)
    park_fountain_pts: list[tuple[float, float]] = list(ring_fountain_world_pts)
    osm_fountain_bbox = clip_bbox_metric if clip_bbox_metric is not None else (bminx, bminy, bmaxx, bmaxy)
    if osm_fountain_bbox is not None and len(osm_fountain_bbox) == 4:
        try:
            from engine.acquisition.fetch_osm_tags import load_cached_osm_for_bbox

            base_pid = str(cfg.get("base_project_id") or project_id)
            tf_to_ll = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
            fx0, fy0, fx1, fy1 = (float(v) for v in osm_fountain_bbox)
            corners_ll = [tf_to_ll.transform(x, y) for x in (fx0, fx1) for y in (fy0, fy1)]
            lons_f = [c[0] for c in corners_ll]
            lats_f = [c[1] for c in corners_ll]
            osm_recs = load_cached_osm_for_bbox(base_pid, (min(lons_f), min(lats_f), max(lons_f), max(lats_f)))
        except Exception:
            osm_recs = []

        for rec in osm_recs:
            tags = rec.get("tags") or {}
            if str(tags.get("amenity") or "").strip().lower() != "fountain":
                continue
            lat_f, lon_f = rec.get("lat"), rec.get("lon")
            if lat_f is None or lon_f is None:
                continue
            px_f, py_f = to_metric.transform(float(lon_f), float(lat_f))
            pt_f = Point(float(px_f), float(py_f))
            if active_poly is not None and not active_poly.contains(pt_f):
                continue
            if bldg_union_tight is not None and bldg_union_tight.contains(pt_f):
                continue
            if roads_poly is not None and dwithin(roads_poly, pt_f, 3.0):
                continue
            if any((float(px_f) - ox) ** 2 + (float(py_f) - oy) ** 2 < (45.0 * 45.0) for ox, oy in park_fountain_pts):
                continue
            park_fountain_pts.append((float(px_f), float(py_f)))
            pfz = float(sample_z_rel([float(px_f)], [float(py_f)])[0])
            special_landmarks.append(
                {
                    "type": "park_fountain",
                    "x": round(float(px_f) - cx, 3),
                    "y": round(float(py_f) - cy, 3),
                    "z_base": round(pfz, 3),
                }
            )


    return {
        "traffic_only_scene": None,
        "cfg_max_total_cars": cfg_max_total_cars,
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
        "preserves": preserves_out,
        "cemeteries": cemeteries_out,
        "cemetery_polys_raw": cemetery_polys_raw,
        "cemetery_union": cemetery_union,
        "plazas": plazas_out,
        "plaza_props": plaza_props_out,
        "parking_lots_tris": parking_lots_tris,
        "parked_cars": parked_cars_out,
        "water": water_out,
        "tunnels_skipped": tunnels_skipped,
        "bldg_union": bldg_union,
        "bldg_base_union": bldg_base_union,
        "road_union": road_union,
        "roads_poly": roads_poly,
        "ped_union": ped_union,
        "water_union": water_union,
        "park_union": park_union,
        "roads_gdf": roads_gdf,
        "sports_layers": sports_layers,
        "playing_surface_union": playing_surface_union,
        "sports_count": sports_count,
        "sports_by_kind": sports_by_kind,
        "airfield_layers": airfield_layers,
        "airfield_union": airfield_union,
        "airfield_count": airfield_count,
        "airfield_by_class": airfield_by_class,
    }
