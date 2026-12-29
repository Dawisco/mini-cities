"""Master-grid sector layout, sparse clip masks, and per-sector cache routing."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

from pyproj import Transformer
from shapely.geometry import Polygon, shape
from shapely.ops import unary_union

from engine import resolve_path


def sector_id_str(sx: int, sy: int) -> str:
    """Canonical sector identifier (e.g. 's_3_4')."""
    return f"s_{int(sx)}_{int(sy)}"


def parse_sector_id(spec: str, cfg: dict | None = None) -> tuple[int, int]:
    """Parse a sector spec ('s_3_4', '3,4', or named alias in cfg['sectors']) into (sx, sy)."""
    raw = str(spec).strip()
    if cfg:
        sectors_map = cfg.get("sectors") or {}
        if raw in sectors_map:
            entry = sectors_map[raw]
            return int(entry["sx"]), int(entry["sy"])
        for entry in sectors_map.values():
            if isinstance(entry, dict) and entry.get("id") == raw:
                return int(entry["sx"]), int(entry["sy"])

    m = re.fullmatch(r"s_(\d+)_(\d+)", raw)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.fullmatch(r"(\d+)\s*,\s*(\d+)", raw)
    if m:
        return int(m.group(1)), int(m.group(2))
    raise ValueError(f"Unrecognized sector specifier '{spec}' (expected 's_X_Y', 'X,Y', or a named sector in config)")


def cell_to_sector(tx: int, ty: int, sector_cells: int = 8) -> tuple[int, int]:
    """Return (sx, sy) sector index owning cell (tx, ty)."""
    return int(tx) // int(sector_cells), int(ty) // int(sector_cells)


def sector_cell_coords(sx: int, sy: int, sector_cells: int = 8, grid_n: int = 64) -> list[tuple[int, int]]:
    """Return ordered list of (tx, ty) cells inside sector (sx, sy)."""
    x0 = int(sx) * int(sector_cells)
    y0 = int(sy) * int(sector_cells)
    x1 = min(int(grid_n), x0 + int(sector_cells))
    y1 = min(int(grid_n), y0 + int(sector_cells))
    return [(tx, ty) for ty in range(y0, y1) for tx in range(x0, x1)]


def cell_ground_polygon_metric(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
) -> Polygon:
    """Return the rotated 45-deg ground-plane footprint of cell (tx, ty) in crs_metric."""
    inv_sqrt2 = 1.0 / math.sqrt(2.0)
    u0 = (tx / grid_n - 0.5) * world_span_m
    u1 = ((tx + 1) / grid_n - 0.5) * world_span_m
    v1 = (0.5 - ty / grid_n) * world_span_m
    v0 = (0.5 - (ty + 1) / grid_n) * world_span_m
    corners = [
        (global_cx + u * inv_sqrt2 + v, global_cy - u * inv_sqrt2 + v)
        for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
    ]
    return Polygon(corners)


def cell_clip_bbox_metric(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    z_mean_rel: float,
    halo_m: float = 220.0,
    z_min_rel: float = -30.0,
    z_max_rel: float | None = None,
) -> tuple[float, float, float, float]:
    """Compute rotated 45-deg ortho cell footprint in world metric CRS, padded by halo_m."""
    tile_span = world_span_m / grid_n
    dx_norm = (tx + 0.5) / grid_n - 0.5
    dy_norm = 0.5 - (ty + 0.5) / grid_n
    u_center = dx_norm * world_span_m
    v_center = dy_norm * world_span_m
    half = tile_span * 0.5
    inv_sqrt2 = 1.0 / math.sqrt(2.0)
    z_hi = float(z_max_rel) if z_max_rel is not None else (z_mean_rel + 280.0)
    z_lo = float(z_min_rel)

    xs: list[float] = []
    ys: list[float] = []
    for u in (u_center - half, u_center + half):
        for v in (v_center - half, v_center + half):
            for z in (z_lo, z_hi):
                z_shift = (z_mean_rel - z) * inv_sqrt2
                xs.append(global_cx + u * inv_sqrt2 + v + z_shift)
                ys.append(global_cy - u * inv_sqrt2 + v + z_shift)

    return (
        min(xs) - halo_m,
        min(ys) - halo_m,
        max(xs) + halo_m,
        max(ys) + halo_m,
    )


def metric_to_cell_coords(
    x_m: float,
    y_m: float,
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
) -> tuple[float, float]:
    """Convert metric (E, N) coordinates at z=z_mean_rel into continuous (tx, ty) cell coordinates."""
    inv_sqrt2 = 1.0 / math.sqrt(2.0)
    dx = x_m - global_cx
    dy = y_m - global_cy
    v = 0.5 * (dx + dy)
    u = (dx - dy) * inv_sqrt2
    tx = (u / world_span_m + 0.5) * grid_n
    ty = (0.5 - v / world_span_m) * grid_n
    return tx, ty


def load_mask_polygon_metric(cfg: dict):
    """Load chunking.mask_geojson, project to crs_metric, and buffer by chunking.mask_buffer_m."""
    chunk_cfg = cfg.get("chunking") or {}
    mask_rel = chunk_cfg.get("mask_geojson")
    if not mask_rel:
        return None
    mask_path = resolve_path(mask_rel)
    if not mask_path.exists():
        raise FileNotFoundError(f"Configured chunking.mask_geojson not found: {mask_path}")

    raw = json.loads(mask_path.read_text(encoding="utf-8"))
    features = raw.get("features") if raw.get("type") == "FeatureCollection" else [raw]
    to_m = Transformer.from_crs("EPSG:4326", cfg["crs_metric"], always_xy=True)

    geoms_m = []
    for feat in features:
        geom_obj = feat.get("geometry", feat)
        geom = shape(geom_obj)
        if geom.is_empty:
            continue
        if geom.geom_type == "Polygon":
            ext = [to_m.transform(x, y) for x, y in geom.exterior.coords]
            holes = [[to_m.transform(x, y) for x, y in r.coords] for r in geom.interiors]
            geoms_m.append(Polygon(ext, holes))
        elif geom.geom_type == "MultiPolygon":
            for poly in geom.geoms:
                ext = [to_m.transform(x, y) for x, y in poly.exterior.coords]
                holes = [[to_m.transform(x, y) for x, y in r.coords] for r in poly.interiors]
                geoms_m.append(Polygon(ext, holes))
    if not geoms_m:
        return None

    merged = unary_union(geoms_m)
    buf_m = float(chunk_cfg.get("mask_buffer_m", 0.0))
    return merged.buffer(buf_m) if buf_m > 0.0 else merged


def filter_cells_by_mask(
    cells: list[tuple[int, int]],
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    mask_poly,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Split cells into (active_cells, skipped_cells) using ground-plane intersection with mask_poly."""
    if mask_poly is None:
        return list(cells), []
    active: list[tuple[int, int]] = []
    skipped: list[tuple[int, int]] = []
    for tx, ty in cells:
        poly = cell_ground_polygon_metric(tx, ty, grid_n, world_span_m, global_cx, global_cy)
        if mask_poly.intersects(poly):
            active.append((tx, ty))
        else:
            skipped.append((tx, ty))
    return active, skipped


def get_chunk_z_bounds(cfg: dict) -> tuple[float, float, float]:
    """Return (z_mean_rel_m, z_min_rel_m, z_max_rel_m) from config without city-specific defaults."""
    chunk_cfg = cfg.get("chunking") or {}
    if chunk_cfg.get("z_mean_rel_m") is None:
        raise ValueError("chunking.z_mean_rel_m must be set in config.")
    z_mean_rel = float(chunk_cfg["z_mean_rel_m"])
    z_min_rel = float(chunk_cfg.get("z_min_rel_m", -30.0))
    z_max_rel = (
        float(chunk_cfg["z_max_rel_m"])
        if chunk_cfg.get("z_max_rel_m") is not None
        else z_mean_rel + 280.0
    )
    return z_mean_rel, z_min_rel, z_max_rel


def sector_bbox_wgs84(
    cfg: dict,
    sx: int,
    sy: int,
    halo_m: float | None = None,
    z_min_rel: float | None = None,
    z_max_rel: float | None = None,
) -> tuple[float, float, float, float]:
    """Compute exact WGS84 (west, south, east, north) bbox covering all cells in sector (sx, sy)."""
    chunk_cfg = cfg.get("chunking") or {}
    world_span_m = float(chunk_cfg.get("world_span_m", 32768.0))
    grid_n = int(chunk_cfg.get("grid_n", 64))
    sector_cells = int(chunk_cfg.get("sector_cells", 8))
    origin = chunk_cfg.get("origin_utm")
    if not origin or len(origin) != 2:
        raise ValueError("chunking.origin_utm must be set in config to compute sector bounding boxes.")
    global_cx, global_cy = float(origin[0]), float(origin[1])
    z_mean_rel, cfg_z_min, cfg_z_max = get_chunk_z_bounds(cfg)
    eff_z_min = cfg_z_min if z_min_rel is None else float(z_min_rel)
    eff_z_max = cfg_z_max if z_max_rel is None else float(z_max_rel)
    eff_halo = float(chunk_cfg.get("cell_halo_m", 220.0)) if halo_m is None else float(halo_m)

    cells = sector_cell_coords(sx, sy, sector_cells=sector_cells, grid_n=grid_n)
    minx = miny = float("inf")
    maxx = maxy = float("-inf")
    for tx, ty in cells:
        bx0, by0, bx1, by1 = cell_clip_bbox_metric(
            tx,
            ty,
            grid_n,
            world_span_m,
            global_cx,
            global_cy,
            z_mean_rel,
            halo_m=eff_halo,
            z_min_rel=eff_z_min,
            z_max_rel=eff_z_max,
        )
        minx = min(minx, bx0)
        miny = min(miny, by0)
        maxx = max(maxx, bx1)
        maxy = max(maxy, by1)

    to_ll = Transformer.from_crs(cfg["crs_metric"], "EPSG:4326", always_xy=True)
    corners_ll = [
        to_ll.transform(x, y)
        for x in (minx, maxx)
        for y in (miny, maxy)
    ]
    lons = [p[0] for p in corners_ll]
    lats = [p[1] for p in corners_ll]
    return (
        round(min(lons), 6),
        round(min(lats), 6),
        round(max(lons), 6),
        round(max(lats), 6),
    )


def resolve_sector_config(cfg: dict, sx: int, sy: int) -> dict:
    """Return a sector-scoped copy of cfg with isolated GIS/DEM/LiDAR/NAIP/provenance paths."""
    chunk_cfg = cfg.get("chunking") or {}
    cache_root = chunk_cfg.get("sector_cache_dir")
    if not cache_root:
        return cfg

    sid = sector_id_str(sx, sy)
    base_pid = cfg["project_id"]
    sec_dir = f"{str(cache_root).rstrip('/')}/{sid}"
    west, south, east, north = sector_bbox_wgs84(cfg, sx, sy)

    sec_cfg = copy.deepcopy(cfg)
    sec_cfg["project_id"] = f"{base_pid}_{sid}"
    sec_cfg["base_project_id"] = base_pid
    sec_cfg["bbox"] = {
        "west": west,
        "south": south,
        "east": east,
        "north": north,
        "buffer_m": 250.0,
    }
    sec_cfg["metadata_path"] = f"{sec_dir}/sources.json"
    sec_cfg["outputs"] = {
        **sec_cfg.get("outputs", {}),
        "gpkg": f"{sec_dir}/sector.gpkg",
        "dem": f"{sec_dir}/sector_dem.tif",
        "inspector_html": f"{sec_dir}/inspector.html",
        "preview_png": f"{sec_dir}/overview.png",
        "report_json": f"{sec_dir}/benchmark.json",
        "audit_json": f"{sec_dir}/audit.json",
    }
    dg = dict(sec_cfg.get("detail_guides") or {})
    dg["naip_path"] = f"{sec_dir}/sector_naip.tif"
    dg["dsm_path"] = f"{sec_dir}/sector_dsm.tif"
    sec_cfg["detail_guides"] = dg
    sec_cfg["_sector"] = {"id": sid, "sx": int(sx), "sy": int(sy)}
    return sec_cfg
