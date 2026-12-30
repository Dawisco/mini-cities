"""Export a centered, terrain-draped metric 3D scene JSON from GeoPackage + DEM."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
from pyproj import Transformer
import rasterio
from shapely import contains_xy
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import linemerge, unary_union

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import compute_bboxes, load_config, resolve_path
from engine.acquisition.fetch_osm_tags import load_cached_osm_rides_for_bbox
from rendering.common.dem import load_dem_sampler, metric_bbox_to_crs_bounds, read_raster_window
from rendering.geometry.export_buildings import export_buildings
from rendering.geometry.export_networks import export_networks
from rendering.geometry.export_trees import export_trees


def _pick_coaster_color(name: str, tags: dict, idx: int) -> str:
    nl = (name or "").lower()
    mat = str(tags.get("material") or "").lower()
    if "goliath" in nl:
        return "orange"
    if "superman" in nl or "dare devil" in nl:
        return "red" if "superman" in nl else "gold"
    if "batman" in nl or "blue hawk" in nl:
        return "blue"
    if "mind bender" in nl or "riddler" in nl or "georgia scorcher" in nl:
        return "teal" if "riddler" in nl or "mind bender" in nl else "gold"
    if "scream machine" in nl or "wood" in mat:
        return "white_wood"
    if "twisted cyclone" in nl:
        return "blue"
    palette = ("orange", "red", "blue", "teal", "gold", "white_wood")
    return palette[idx % len(palette)]


def _smooth_series(vals: list[float], passes: int = 3, closed: bool = False) -> list[float]:
    arr = list(vals)
    n = len(arr)
    if n < 3:
        return arr
    for _ in range(passes):
        nxt = list(arr)
        if closed:
            for i in range(n):
                nxt[i] = 0.25 * arr[(i - 1) % n] + 0.50 * arr[i] + 0.25 * arr[(i + 1) % n]
        else:
            for i in range(1, n - 1):
                nxt[i] = 0.25 * arr[i - 1] + 0.50 * arr[i] + 0.25 * arr[i + 1]
        arr = nxt
    return arr


def _build_coaster_tracks_from_rides(
    rides: list[dict],
    *,
    crs_metric: str,
    active_poly,
    cx: float,
    cy: float,
    sample_z_rel,
    bldg_base_union=None,
) -> tuple[list[dict], list[dict]]:
    """Convert cached OSM amusement-park rides into clean, smoothed 3D coaster tracks & landmarks."""
    if not rides:
        return [], []
    tf_m = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    tracks: list[dict] = []
    extra_lms: list[dict] = []
    clip_zone = active_poly.buffer(60.0) if active_poly is not None else None
    bldg_clear = bldg_base_union.buffer(2.5) if (bldg_base_union is not None and not bldg_base_union.is_empty) else None

    # Group fragmented roller coaster ways by name and merge connected segments
    rc_buckets: dict[str, tuple[str, dict, list[LineString]]] = {}
    for rd in rides:
        kind = str(rd.get("kind") or "")
        name = str(rd.get("name") or "").strip()
        tags = rd.get("tags") or {}
        if kind == "roller_coaster" and isinstance(rd.get("coords"), list) and len(rd["coords"]) >= 4:
            if not name and len(rd["coords"]) < 20:
                continue
            lons = [float(c[0]) for c in rd["coords"]]
            lats = [float(c[1]) for c in rd["coords"]]
            xs, ys = tf_m.transform(lons, lats)
            ln = LineString(list(zip(xs, ys)))
            if ln.length < 4.0:
                continue
            b_key = name.lower() if name else f"__unnamed_{rd.get('id')}"
            if b_key not in rc_buckets:
                rc_buckets[b_key] = (name, tags, [])
            rc_buckets[b_key][2].append(ln)
        elif kind in ("drop_tower", "carousel") and rd.get("lon") is not None and rd.get("lat") is not None:
            wx, wy = tf_m.transform(float(rd["lon"]), float(rd["lat"]))
            if active_poly is not None and not active_poly.contains(Point(wx, wy)):
                continue
            zg = float(sample_z_rel([wx], [wy])[0])
            extra_lms.append(
                {
                    "type": "drop_tower" if kind == "drop_tower" else "carousel_pavilion",
                    "name": name,
                    "x": round(float(wx - cx), 3),
                    "y": round(float(wy - cy), 3),
                    "z_base": round(zg, 3),
                    "height_m": 52.0 if kind == "drop_tower" else 9.0,
                }
            )

    rc_idx = 0
    for b_key in sorted(rc_buckets.keys()):
        name, tags, raw_lines = rc_buckets[b_key]
        merged = linemerge(raw_lines)
        if isinstance(merged, LineString):
            comps = [merged]
        else:
            comps = [g for g in getattr(merged, "geoms", []) if isinstance(g, LineString)]
        # Keep top 1-2 longest clean continuous loops per coaster name
        comps = [c for c in comps if c.length >= 120.0]
        comps.sort(key=lambda g: g.length, reverse=True)
        comps = comps[:2]
        if not comps:
            continue
        color_key = _pick_coaster_color(name, tags, rc_idx)
        rc_idx += 1

        for ln_raw in comps:
            ln = ln_raw.simplify(1.2, preserve_topology=False)
            if ln.length < 120.0:
                continue
            if clip_zone is not None and not ln.intersects(clip_zone):
                continue
            n_pts = max(14, min(110, int(round(ln.length / 8.0)) + 1))
            dists = np.linspace(0.0, ln.length, n_pts)
            pts_w = [ln.interpolate(float(d)) for d in dists]
            pxs_r = [float(p.x) for p in pts_w]
            pys_r = [float(p.y) for p in pts_w]
            is_closed = math.hypot(pxs_r[0] - pxs_r[-1], pys_r[0] - pys_r[-1]) < 25.0

            # Smooth sweeping XY curves (3 passes)
            pxs = _smooth_series(pxs_r, passes=3, closed=is_closed)
            pys = _smooth_series(pys_r, passes=3, closed=is_closed)
            z_grounds = sample_z_rel(pxs, pys)

            # Restrained gentle 2-hill elevation profile (no tangled vertical spikes)
            peak_h = min(28.0, max(16.0, ln.length * 0.032))
            lifts: list[float] = []
            for i_p in range(n_pts):
                t = i_p / max(1, n_pts - 1)
                hill1 = math.exp(-((t - 0.25) / 0.16) ** 2)
                hill2 = 0.62 * math.exp(-((t - 0.65) / 0.18) ** 2)
                h_rel = 9.0 + (peak_h - 9.0) * min(1.0, max(hill1, hill2))
                lifts.append(h_rel)
            lifts = _smooth_series(lifts, passes=4, closed=is_closed)

            # Enforce clearance over any <=9.5 m theme-park buildings so zero tracks pass through roofs
            if bldg_clear is not None:
                hits = contains_xy(bldg_clear, np.asarray(pxs, dtype=float), np.asarray(pys, dtype=float))
                if bool(np.any(hits)):
                    for i_p, h_flag in enumerate(hits):
                        if h_flag and lifts[i_p] < 13.5:
                            lifts[i_p] = 13.5
                    lifts = _smooth_series(lifts, passes=3, closed=is_closed)
                    for i_p, h_flag in enumerate(hits):
                        if h_flag and lifts[i_p] < 13.0:
                            lifts[i_p] = 13.0

            pts_out = [
                [
                    round(float(px - cx), 2),
                    round(float(py - cy), 2),
                    round(float(zg), 2),
                    round(float(zg + lf), 2),
                ]
                for px, py, zg, lf in zip(pxs, pys, z_grounds, lifts)
            ]
            tracks.append({"name": name, "color": color_key, "pts": pts_out})
    return tracks, extra_lms


def _generate_cemetery_features(
    *,
    cemetery_polys_raw: list[Polygon],
    roads_poly,
    ped_union,
    water_union,
    bldg_base_union,
    active_poly,
    trees_out: list[list[float]],
    cx: float,
    cy: float,
    grid_origin: tuple[float, float],
    sample_z_rel,
) -> tuple[list[list[float]], list[list[float]]]:
    """Generate orderly East-West global-grid headstone rows and procedural mausoleums."""
    import hashlib

    if not cemetery_polys_raw:
        return [], []

    cem_union = unary_union(cemetery_polys_raw).buffer(0)
    if cem_union.is_empty:
        return [], []

    # Pull back inward from cemetery perimeter edges so stones stay inside the lawn
    safe_cem = cem_union.buffer(-2.5)
    if safe_cem.is_empty:
        return [], []

    sub_parts = []
    if roads_poly is not None and not roads_poly.is_empty:
        sub_parts.append(roads_poly.buffer(1.8))
    if ped_union is not None and not ped_union.is_empty:
        sub_parts.append(ped_union.buffer(1.4))
    if water_union is not None and not water_union.is_empty:
        sub_parts.append(water_union.buffer(2.0))
    if bldg_base_union is not None and not bldg_base_union.is_empty:
        sub_parts.append(bldg_base_union.buffer(2.5))
    if sub_parts:
        safe_cem = safe_cem.difference(unary_union(sub_parts))
    if safe_cem.is_empty:
        return [], []

    # Clip to active cell bbox so we don't emit halo markers outside the cell twice
    if active_poly is not None:
        safe_cem = safe_cem.intersection(active_poly)
    if safe_cem.is_empty:
        return [], []

    # Fast 4 m spatial index of tree trunk centers so headstones stay clear of trunks
    tree_grid: dict[tuple[int, int], list[tuple[float, float]]] = {}
    t_cell = 4.0
    for tr in trees_out:
        twx = float(tr[0]) + cx
        twy = float(tr[1]) + cy
        key = (int(math.floor(twx / t_cell)), int(math.floor(twy / t_cell)))
        tree_grid.setdefault(key, []).append((twx, twy))

    def _near_tree(wx: float, wy: float, min_r2: float = 2.2 * 2.2) -> bool:
        gkx = int(math.floor(wx / t_cell))
        gky = int(math.floor(wy / t_cell))
        for dx_k in (-1, 0, 1):
            for dy_k in (-1, 0, 1):
                for ox, oy in tree_grid.get((gkx + dx_k, gky + dy_k), ()):
                    if (wx - ox) ** 2 + (wy - oy) ** 2 < min_r2:
                        return True
        return False

    # Global UTM East-West grid (zero random jitter; seamless across 512 m cell borders)
    ox_g, oy_g = float(grid_origin[0]), float(grid_origin[1])
    col_dx = 5.5
    row_dy = 8.5

    parts = list(safe_cem.geoms) if hasattr(safe_cem, "geoms") else [safe_cem]
    poly_parts = [g for g in parts if isinstance(g, Polygon) and g.area >= 40.0]

    # Procedural gabled limestone mausoleums in large bare sections (>= 2,500 m2 with no building within 35 m)
    maus_world: list[tuple[float, float, float, float, float]] = []
    for pp in sorted(poly_parts, key=lambda g: g.area, reverse=True):
        if pp.area < 2500.0:
            continue
        rep = pp.representative_point()
        if bldg_base_union is not None and not bldg_base_union.is_empty:
            if float(bldg_base_union.distance(rep)) < 35.0:
                continue
        ix_m = round((float(rep.x) - ox_g) / col_dx)
        iy_m = round((float(rep.y) - oy_g) / row_dy)
        mx = ox_g + ix_m * col_dx
        my = oy_g + iy_m * row_dy
        if not pp.contains(box(mx - 2.6, my - 3.3, mx + 2.6, my + 3.3)):
            continue
        if _near_tree(mx, my, 3.6 * 3.6):
            continue
        if any((mx - pm[0]) ** 2 + (my - pm[1]) ** 2 < 45.0 * 45.0 for pm in maus_world):
            continue
        maus_world.append((mx, my, 4.6, 6.0, 3.4))

    cand_pts: list[tuple[float, float, int, int]] = []
    for pp in poly_parts:
        pminx, pminy, pmaxx, pmaxy = pp.bounds
        ix0 = math.ceil((pminx - ox_g) / col_dx)
        ix1 = math.floor((pmaxx - ox_g) / col_dx)
        iy0 = math.ceil((pminy - oy_g) / row_dy)
        iy1 = math.floor((pmaxy - oy_g) / row_dy)
        if ix1 < ix0 or iy1 < iy0:
            continue
        xs_row = ox_g + np.arange(ix0, ix1 + 1, dtype=float) * col_dx
        ys_col = oy_g + np.arange(iy0, iy1 + 1, dtype=float) * row_dy
        gxx, gyy = np.meshgrid(xs_row, ys_col)
        fx, fy = gxx.ravel(), gyy.ravel()
        inside = contains_xy(pp, fx, fy)
        if not np.any(inside):
            continue
        for wx, wy in zip(fx[inside].tolist(), fy[inside].tolist()):
            if _near_tree(wx, wy):
                continue
            if any((wx - pm[0]) ** 2 + (wy - pm[1]) ** 2 < 4.2 * 4.2 for pm in maus_world):
                continue
            ix_h = int(round((wx - ox_g) / col_dx))
            iy_h = int(round((wy - oy_g) / row_dy))
            dg = hashlib.md5(f"{ix_h}_{iy_h}".encode("utf-8")).digest()
            r_kind = dg[0]
            if r_kind < 204:  # 80% upright slab
                kind = 0
            elif r_kind < 242:  # 15% wider family monument
                kind = 1
            else:  # 5% obelisk
                kind = 2
            tone = int(dg[1] % 3)
            cand_pts.append((wx, wy, kind, tone))

    markers_out: list[list[float]] = []
    if cand_pts:
        zs_m = sample_z_rel([p[0] for p in cand_pts], [p[1] for p in cand_pts])
        for (wx, wy, kind, tone), zv in zip(cand_pts, zs_m):
            markers_out.append([round(wx - cx, 3), round(wy - cy, 3), round(float(zv), 3), kind, tone])

    maus_out: list[list[float]] = []
    if maus_world:
        zs_ms = sample_z_rel([p[0] for p in maus_world], [p[1] for p in maus_world])
        for (mx, my, mw, md, mh), zv in zip(maus_world, zs_ms):
            maus_out.append([round(mx - cx, 3), round(my - cy, 3), round(float(zv), 3), mw, md, mh])

    return markers_out, maus_out

_metric_bbox_to_crs_bounds = metric_bbox_to_crs_bounds
_read_raster_window = read_raster_window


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
    dem_query_bbox = (
        (float(gx_world[0]), float(gy_world[0]), float(gx_world[-1]), float(gy_world[-1]))
        if clip_bbox_metric is not None
        else None
    )
    _sample_dem_bilinear = load_dem_sampler(
        dem_path,
        crs_metric,
        z_min_override=z_min_override,
        z_mean_override=z_mean_override,
        window_bbox_metric=dem_query_bbox,
        window_pad_px=6,
        smooth_passes=2,
    )
    z_min_m = _sample_dem_bilinear.z_min_m
    z_mean_rel = _sample_dem_bilinear.z_mean_rel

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
        (
            min(bminx, float(gx_world[0])) - 32.0,
            min(bminy, float(gy_world[0])) - 32.0,
            max(bmaxx, float(gx_world[-1])) + 32.0,
            max(bmaxy, float(gy_world[-1])) + 32.0,
        )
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
                        n_src, naip_query_bbox, crs_metric, [1, 2, 3, 4], pad_px=20, min_size=1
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
                    ds_src, guide_query_bbox, crs_metric, 1, pad_px=20, min_size=1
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

    # Derive multi-zone TerrainCover channels (R = impervious apron, G = woodland understory, B = warm earth/gravel)
    if naip_bands is not None and to_naip is not None:
        ndvi_grid = (naip_bands[3] - naip_bands[0]) / (naip_bands[3] + naip_bands[0] + 1e-5)
        veg_smooth = _box_blur_2d(_box_blur_2d(np.clip(ndvi_grid, -0.12, 0.45), radius=3), radius=3)
        rg_smooth = _box_blur_2d(naip_bands[0] - naip_bands[1], radius=3)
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
        rg_vals = (
            (1.0 - fr_g) * ((1.0 - fc_g) * rg_smooth[r0_g, c0_g] + fc_g * rg_smooth[r0_g, c1_g])
            + fr_g * ((1.0 - fc_g) * rg_smooth[r1_g, c0_g] + fc_g * rg_smooth[r1_g, c1_g])
        )
        imp_flat = np.clip((0.145 - veg_vals) / (0.145 - 0.055), 0.0, 1.0)
        veg_hi = np.clip((veg_vals - 0.20) / (0.34 - 0.20), 0.0, 1.0)

        if dsm_arr is not None and to_dsm is not None:
            dsm_ok_mask = np.isfinite(dsm_arr) & (dsm_arr != dsm_nodata)
            fill_val = float(np.median(dsm_arr[dsm_ok_mask])) if np.any(dsm_ok_mask) else 0.0
            dsm_clean = np.where(dsm_ok_mask, dsm_arr, fill_val)
            dsm_smooth = _box_blur_2d(_box_blur_2d(dsm_clean, radius=3), radius=3)
            dxs_g, dys_g = to_dsm.transform(gxx.ravel(), gyy.ravel())
            dc_g, dr_g = dsm_inv * (np.asarray(dxs_g), np.asarray(dys_g))
            dc0 = np.clip(np.floor(dc_g).astype(int), 0, max(0, dsm_w - 2))
            dr0 = np.clip(np.floor(dr_g).astype(int), 0, max(0, dsm_h - 2))
            dfc = np.clip(dc_g - dc0, 0.0, 1.0)
            dfr = np.clip(dr_g - dr0, 0.0, 1.0)
            dc1 = np.minimum(dc0 + 1, dsm_w - 1)
            dr1 = np.minimum(dr0 + 1, dsm_h - 1)
            dsm_sampled = (
                (1.0 - dfr) * ((1.0 - dfc) * dsm_smooth[dr0, dc0] + dfc * dsm_smooth[dr0, dc1])
                + dfr * ((1.0 - dfc) * dsm_smooth[dr1, dc0] + dfc * dsm_smooth[dr1, dc1])
            )
            dsm_valid = (
                dsm_ok_mask[dr0, dc0]
                & dsm_ok_mask[dr0, dc1]
                & dsm_ok_mask[dr1, dc0]
                & dsm_ok_mask[dr1, dc1]
            )
            chm_vals = np.clip(dsm_sampled - (gz.ravel() + z_min_m), 0.0, 35.0)
            canopy_hi = np.where(dsm_valid, np.clip((chm_vals - 3.5) / (10.5 - 3.5), 0.0, 1.0), veg_hi)
            wood_flat = np.clip(0.50 * veg_hi + 0.50 * canopy_hi, 0.0, 1.0) * (1.0 - imp_flat)
        else:
            wood_flat = veg_hi * (1.0 - imp_flat)

        earth_flat = (
            np.clip((rg_vals - 4.0) / 22.0, 0.0, 1.0)
            * np.clip((0.16 - veg_vals) / 0.10, 0.0, 1.0)
            * (1.0 - imp_flat)
        )
        imp_grid = imp_flat.reshape(ny_g, nx_g)
        wood_grid = wood_flat.reshape(ny_g, nx_g)
        earth_grid = earth_flat.reshape(ny_g, nx_g)
        terrain_grid["impervious_rows"] = [[round(float(v), 2) for v in row] for row in imp_grid]
        terrain_grid["woodland_rows"] = [[round(float(v), 2) for v in row] for row in wood_grid]
        terrain_grid["warm_earth_rows"] = [[round(float(v), 2) for v in row] for row in earth_grid]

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


    # Build theme_park_union from parks_land (theme_park/amusement_park) + heroes.json theme_park_zones
    theme_park_geoms: list = []
    try:
        parks_tp_gdf = _read("parks_land", clip_geoms=True)
        if len(parks_tp_gdf) > 0:
            cls_s = parks_tp_gdf["class"].astype(str).str.lower() if "class" in parks_tp_gdf.columns else None
            sub_s = parks_tp_gdf["subtype"].astype(str).str.lower() if "subtype" in parks_tp_gdf.columns else None
            m_tp = None
            if cls_s is not None:
                m_tp = cls_s.isin(["theme_park", "amusement_park"])
            if sub_s is not None:
                ms = sub_s.isin(["theme_park", "amusement_park"])
                m_tp = ms if m_tp is None else (m_tp | ms)
            if m_tp is not None and bool(m_tp.any()):
                theme_park_geoms.extend(parks_tp_gdf[m_tp].geometry.tolist())
    except Exception:
        pass
    heroes_rel_tp = cfg.get("heroes_file")
    if heroes_rel_tp:
        hp_tp = resolve_path(heroes_rel_tp)
        if hp_tp.exists():
            h_tp_cfg = json.loads(hp_tp.read_text(encoding="utf-8"))
            tp_zones = h_tp_cfg.get("theme_park_zones") or []
            if tp_zones:
                tf_tp = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
                for tz in tp_zones:
                    zx, zy = tf_tp.transform(float(tz["lon"]), float(tz["lat"]))
                    theme_park_geoms.append(Point(zx, zy).buffer(float(tz.get("radius_m", 420.0))))
    theme_park_union = unary_union(theme_park_geoms) if theme_park_geoms else None

    bldg_res = export_buildings(
        cfg=cfg,
        crs_metric=crs_metric,
        cx=cx,
        cy=cy,
        z_min_m=z_min_m,
        z_mean_rel=z_mean_rel,
        traffic_only=traffic_only,
        read_layer=_read,
        sample_z_rel=sample_z_rel,
        sample_dsm_abs=_sample_dsm_abs,
        sample_naip_rgbnir=_sample_naip_rgbnir,
        sample_poly_grid=_sample_poly_grid,
        classify_naip_roof=_classify_naip_roof,
        dsm_available=dsm_arr is not None,
        naip_available=naip_bands is not None,
        clip_bounds_metric=(bminx, bminy, bmaxx, bmaxy),
        theme_park_union=theme_park_union,
    )

    net_res = export_networks(
        cfg=cfg,
        project_id=project_id,
        crs_metric=crs_metric,
        cx=cx,
        cy=cy,
        core_w=core_w,
        core_h=core_h,
        bminx=bminx,
        bminy=bminy,
        bmaxx=bmaxx,
        bmaxy=bmaxy,
        z_min_m=z_min_m,
        z_mean_rel=z_mean_rel,
        terrain_grid=terrain_grid,
        clip_bbox_metric=clip_bbox_metric,
        active_poly=active_poly,
        layer_set=layer_set,
        traffic_only=traffic_only,
        read_layer=_read,
        sample_z_rel=sample_z_rel,
        sample_poly_grid=_sample_poly_grid,
        building_polys_for_trees=bldg_res["building_polys_for_trees"],
        point_landmark_defs=bldg_res["point_landmark_defs"],
        special_landmarks=bldg_res["special_landmarks"],
    )

    if net_res["traffic_only_scene"] is not None:
        scene_data = net_res["traffic_only_scene"]
        out_path = out_path_override or resolve_path(f"rendering/geometry/{project_id}_scene.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(scene_data, separators=(",", ":")), encoding="utf-8")
        print(
            f"Exported traffic-only scene JSON -> {out_path.name} ({round(out_path.stat().st_size / (1024 * 1024), 2)} MB) "
            f"in {time.perf_counter() - t_exp_start:.1f}s: "
            f"{len(scene_data['roads'])} major roads, {len(scene_data['local_roads'])} local roads, {len(scene_data['tram_lines'])} tram lines"
        )
        return out_path

    trees_out, tree_mode = export_trees(
        bminx=bminx,
        bminy=bminy,
        bmaxx=bmaxx,
        bmaxy=bmaxy,
        cx=cx,
        cy=cy,
        z_min_m=z_min_m,
        active_poly=active_poly,
        naip_available=naip_bands is not None,
        dsm_available=dsm_arr is not None,
        sample_naip_rgbnir=_sample_naip_rgbnir,
        sample_dsm_abs=_sample_dsm_abs,
        sample_dem_bilinear=_sample_dem_bilinear,
        sample_z_rel=sample_z_rel,
        bldg_union=net_res["bldg_union"],
        road_union=net_res["road_union"],
        ped_union=net_res["ped_union"],
        water_union=net_res["water_union"],
        park_union=net_res["park_union"],
        roads_gdf=net_res["roads_gdf"],
    )

    buildings_out = bldg_res["buildings"]
    parts_out = bldg_res["building_parts"]
    special_landmarks = bldg_res["special_landmarks"]
    named_buildings_out = bldg_res["named_buildings"]
    lidar_height_upgraded = bldg_res["lidar_height_upgraded"]
    lidar_penthouse_count = bldg_res["lidar_penthouse_count"]
    roof_prop_total = bldg_res["roof_prop_total"]
    roof_style_counts = bldg_res["roof_style_counts"]
    roof_prop_kinds = bldg_res["roof_prop_kinds"]
    hero_tag_counts = bldg_res["hero_tag_counts"]
    osm_stats = bldg_res.get("osm_stats") or {}

    # Load cached OSM amusement-park roller coasters / drop towers / carousels (offline-only)
    base_pid_rides = str(cfg.get("base_project_id") or cfg.get("project_id") or "")
    tf_r_ll = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
    rc_corners = [tf_r_ll.transform(x, y) for x in (bminx, bmaxx) for y in (bminy, bmaxy)]
    rides_bbox_ll = (
        min(c[0] for c in rc_corners),
        min(c[1] for c in rc_corners),
        max(c[0] for c in rc_corners),
        max(c[1] for c in rc_corners),
    )
    cached_rides = load_cached_osm_rides_for_bbox(base_pid_rides, rides_bbox_ll) if base_pid_rides else []
    coaster_tracks_out, ride_lms_out = _build_coaster_tracks_from_rides(
        cached_rides,
        crs_metric=crs_metric,
        active_poly=active_poly,
        cx=cx,
        cy=cy,
        sample_z_rel=sample_z_rel,
        bldg_base_union=net_res.get("bldg_base_union"),
    )
    if ride_lms_out:
        special_landmarks.extend(ride_lms_out)

    # Style real mapped buildings inside cemeteries as classical stone mausoleums (unless hero/OSM overrode them)
    cemetery_union = net_res.get("cemetery_union")
    cemetery_bldg_styled = 0
    maus_bldg_ids: set[str] = set()
    if cemetery_union is not None and not cemetery_union.is_empty:
        for rec in buildings_out:
            if rec.get("landmark_tag") or rec.get("facade_style") or rec.get("wall_color"):
                continue
            cxy = rec.get("centroid_xy")
            if not cxy or len(cxy) != 2:
                continue
            if cemetery_union.contains(Point(float(cxy[0]) + cx, float(cxy[1]) + cy)):
                rec["facade_style"] = "mausoleum_stone"
                rec["wall_color"] = "#D5D0C5"
                if not rec.get("roof_shape") and float(rec.get("area_m2") or 0.0) < 650.0:
                    rec["roof_shape"] = "hipped"
                    rec["hero_roof_pitched"] = True
                if not rec.get("explicit_roof_style"):
                    rec["roof_style"] = "concrete"
                    rec["explicit_roof_style"] = True
                maus_bldg_ids.add(str(rec.get("id") or ""))
                cemetery_bldg_styled += 1
        if maus_bldg_ids:
            for prec in parts_out:
                if str(prec.get("id") or "") in maus_bldg_ids and not prec.get("facade_style"):
                    prec["facade_style"] = "mausoleum_stone"
                    prec["wall_color"] = "#D5D0C5"

    # Generate orderly East-West global-grid headstones & procedural mausoleums
    chunk_cfg = cfg.get("chunking") if isinstance(cfg, dict) else None
    grid_origin = (
        (float(chunk_cfg["origin_utm"][0]), float(chunk_cfg["origin_utm"][1]))
        if isinstance(chunk_cfg, dict) and isinstance(chunk_cfg.get("origin_utm"), (list, tuple)) and len(chunk_cfg["origin_utm"]) == 2
        else (cx, cy)
    )
    cemetery_markers_out, cemetery_mausoleums_out = _generate_cemetery_features(
        cemetery_polys_raw=net_res.get("cemetery_polys_raw") or [],
        roads_poly=net_res.get("roads_poly"),
        ped_union=net_res.get("ped_union"),
        water_union=net_res.get("water_union"),
        bldg_base_union=net_res.get("bldg_base_union"),
        active_poly=active_poly,
        trees_out=trees_out,
        cx=cx,
        cy=cy,
        grid_origin=grid_origin,
        sample_z_rel=sample_z_rel,
    )

    cfg_max_total_cars = net_res["cfg_max_total_cars"]
    roads_out = net_res["roads"]
    local_roads_out = net_res["local_roads"]
    tram_lines_out = net_res["tram_lines"]
    roads_tris = net_res["roads_tris"]
    roads_major_tris = net_res["roads_major_tris"]
    elevated_roads_by_level = net_res["elevated_roads_by_level"]
    sidewalks_tris = net_res["sidewalks_tris"]
    rail_tris = net_res["rail_tris"]
    elevated_rail_tris = net_res["elevated_rail_tris"]
    rail_lines_out = net_res["rail_lines"]
    bridge_piers_out = net_res["bridge_piers"]
    parks_out = net_res["parks"]
    preserves_out = net_res["preserves"]
    cemeteries_out = net_res.get("cemeteries") or []
    plazas_out = net_res["plazas"]
    plaza_props_out = net_res["plaza_props"]
    parking_lots_tris = net_res["parking_lots_tris"]
    parked_cars_out = net_res["parked_cars"]
    water_out = net_res["water"]
    tunnels_skipped = net_res["tunnels_skipped"]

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
        "preserves": preserves_out,
        "cemeteries": cemeteries_out,
        "cemetery_markers": cemetery_markers_out,
        "cemetery_mausoleums": cemetery_mausoleums_out,
        "coaster_tracks": coaster_tracks_out,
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
        f"special_landmarks={len(special_landmarks)}, tram_lines={len(tram_lines_out)}, "
        f"osm={osm_stats}"
    )
    if cemeteries_out or cemetery_markers_out or cemetery_mausoleums_out:
        print(
            f"Cemetery features -> polys={len(cemeteries_out)}, "
            f"markers={len(cemetery_markers_out)}, "
            f"proc_mausoleums={len(cemetery_mausoleums_out)}, "
            f"styled_bldgs={cemetery_bldg_styled}"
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
