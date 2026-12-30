"""Scan sector GeoPackages for all grid cells intersecting cemetery polygons.

Finds every (tx, ty) cell whose ground footprint intersects any cemetery or
grave_yard polygon (including multi-cell and unpinned cemeteries), compares
against rendered cell PNG timestamps, and optionally writes grouped per-sector
rerender jobs to night_queue.json.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _cell_ground_corners_metric(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
) -> list[tuple[float, float]]:
    """Return the 4 rotated 45-deg ground-plane corners of cell (tx, ty) in crs_metric."""
    inv_sqrt2 = 1.0 / math.sqrt(2.0)
    u0 = (tx / grid_n - 0.5) * world_span_m
    u1 = ((tx + 1) / grid_n - 0.5) * world_span_m
    v1 = (0.5 - ty / grid_n) * world_span_m
    v0 = (0.5 - (ty + 1) / grid_n) * world_span_m
    return [
        (global_cx + u * inv_sqrt2 + v, global_cy - u * inv_sqrt2 + v)
        for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
    ]


def _segments_intersect(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
    d: tuple[float, float],
) -> bool:
    def _orient(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def _on_seg(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> bool:
        return min(p[0], r[0]) - 1e-9 <= q[0] <= max(p[0], r[0]) + 1e-9 and min(p[1], r[1]) - 1e-9 <= q[1] <= max(p[1], r[1]) + 1e-9

    o1 = _orient(a, b, c)
    o2 = _orient(a, b, d)
    o3 = _orient(c, d, a)
    o4 = _orient(c, d, b)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    if abs(o1) <= 1e-9 and _on_seg(a, c, b):
        return True
    if abs(o2) <= 1e-9 and _on_seg(a, d, b):
        return True
    if abs(o3) <= 1e-9 and _on_seg(c, a, d):
        return True
    if abs(o4) <= 1e-9 and _on_seg(c, b, d):
        return True
    return False


def _point_in_ring(pt: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    x, y = pt
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y):
            x_int = (xj - xi) * (y - yi) / ((yj - yi) or 1e-18) + xi
            if x < x_int:
                inside = not inside
        j = i
    return inside


def _rings_intersect(ring_a: list[tuple[float, float]], ring_b: list[tuple[float, float]]) -> bool:
    """Return True if two closed/open simple 2D polygon rings overlap or touch."""
    if len(ring_a) < 3 or len(ring_b) < 3:
        return False
    ax0 = min(p[0] for p in ring_a)
    ax1 = max(p[0] for p in ring_a)
    ay0 = min(p[1] for p in ring_a)
    ay1 = max(p[1] for p in ring_a)
    bx0 = min(p[0] for p in ring_b)
    bx1 = max(p[0] for p in ring_b)
    by0 = min(p[1] for p in ring_b)
    by1 = max(p[1] for p in ring_b)
    if ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0:
        return False
    if _point_in_ring(ring_a[0], ring_b) or _point_in_ring(ring_b[0], ring_a):
        return True
    na = len(ring_a)
    nb = len(ring_b)
    for i in range(na):
        a0, a1 = ring_a[i], ring_a[(i + 1) % na]
        for j in range(nb):
            if _segments_intersect(a0, a1, ring_b[j], ring_b[(j + 1) % nb]):
                return True
    return False


def find_cells_intersecting_rings(
    rings_metric: list[list[tuple[float, float]]],
    *,
    active_cells: list[tuple[int, int]],
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    halo_m: float = 15.0,
) -> list[tuple[int, int]]:
    """Stdlib-only helper: return sorted active (tx, ty) cells intersecting any metric polygon ring."""
    if not rings_metric or not active_cells:
        return []
    padded_boxes: list[tuple[float, float, float, float, list[tuple[float, float]]]] = []
    for ring in rings_metric:
        if len(ring) < 3:
            continue
        xs = [p[0] for p in ring]
        ys = [p[1] for p in ring]
        padded_boxes.append((min(xs) - halo_m, min(ys) - halo_m, max(xs) + halo_m, max(ys) + halo_m, ring))
    if not padded_boxes:
        return []

    hits: list[tuple[int, int]] = []
    for tx, ty in active_cells:
        corners = _cell_ground_corners_metric(tx, ty, grid_n, world_span_m, global_cx, global_cy)
        cx0 = min(p[0] for p in corners) - halo_m
        cx1 = max(p[0] for p in corners) + halo_m
        cy0 = min(p[1] for p in corners) - halo_m
        cy1 = max(p[1] for p in corners) + halo_m
        for rx0, ry0, rx1, ry1, ring in padded_boxes:
            if cx1 < rx0 or rx1 < cx0 or cy1 < ry0 or ry1 < cy0:
                continue
            if _rings_intersect(corners, ring):
                hits.append((tx, ty))
                break
    return sorted(hits)


def _parse_since_ts(since_raw: str | None, older_than_hours: float | None) -> float | None:
    if since_raw:
        text = since_raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            # Interpret naive timestamps in local timezone to match file mtimes from the host
            dt = dt.astimezone()
        return dt.timestamp()
    if older_than_hours is not None:
        return time.time() - float(older_than_hours) * 3600.0
    return None


def _discover_cemetery_cells_for_sector(
    gpkg_path: Path,
    crs_metric: str,
    sector_cells: list[tuple[int, int]],
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    halo_m: float,
) -> list[tuple[int, int]]:
    import geopandas as gpd
    import pyogrio
    from shapely.ops import unary_union

    from engine.sectors import cell_ground_polygon_metric

    if not gpkg_path.is_file():
        return []
    avail = {r[0] for r in pyogrio.list_layers(gpkg_path)}
    if "parks_land" not in avail:
        return []
    gdf = gpd.read_file(gpkg_path, layer="parks_land")
    if len(gdf) == 0:
        return []

    sub_s = gdf["subtype"].fillna("").astype(str).str.lower() if "subtype" in gdf.columns else ""
    cls_s = gdf["class"].fillna("").astype(str).str.lower() if "class" in gdf.columns else ""
    if isinstance(sub_s, str) and isinstance(cls_s, str):
        return []
    is_cem = (sub_s == "cemetery") | (cls_s.isin(["cemetery", "grave_yard"]))
    cem_gdf = gdf[is_cem]
    if len(cem_gdf) == 0:
        return []

    cem_gdf = cem_gdf.to_crs(crs_metric)
    cem_geom = unary_union([g for g in cem_gdf.geometry if g is not None and not g.is_empty])
    if cem_geom.is_empty:
        return []
    if halo_m > 0.0:
        cem_geom = cem_geom.buffer(halo_m)

    hits: list[tuple[int, int]] = []
    for tx, ty in sector_cells:
        cpoly = cell_ground_polygon_metric(tx, ty, grid_n, world_span_m, global_cx, global_cy)
        if cem_geom.intersects(cpoly):
            hits.append((tx, ty))
    return sorted(hits)


def _write_night_queue(
    queue_path: Path,
    *,
    config_rel: str,
    stale_by_sector: dict[str, list[tuple[int, int]]],
) -> dict[str, Any]:
    from engine.io_utils import atomic_write_json

    if queue_path.is_file():
        queue_data = json.loads(queue_path.read_text(encoding="utf-8"))
    else:
        queue_data = {
            "config": config_rel,
            "style": "ligne_claire",
            "workers": 3,
            "batch_size": 6,
            "default_cutoff": "06:30",
            "require_ac_power": True,
            "jobs": [],
        }

    sids = [sid for sid, cells in sorted(stale_by_sector.items()) if cells]
    jobs: list[dict[str, Any]] = []
    for idx, sid in enumerate(sids):
        cells = stale_by_sector[sid]
        is_last = idx == len(sids) - 1
        jobs.append(
            {
                "id": f"cem_fix_{sid}",
                "description": f"Cemetery/fountain refresh: {sid} ({len(cells)} cells)",
                "mode": "rerender",
                "sectors": [sid],
                "cells": [f"{tx},{ty}" for tx, ty in cells],
                "auto_stitch": is_last,
                "rebuild_traffic": False,
            }
        )
    queue_data["jobs"] = jobs
    atomic_write_json(queue_path, queue_data, indent=2)
    return queue_data


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Find every grid cell intersecting cemetery/grave_yard polygons."
    )
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", default="atlanta", help="Web city ID under output/tiles/ (default: atlanta)")
    parser.add_argument("--style", default="ligne_claire", help="Style folder under _cells/ (default: ligne_claire)")
    parser.add_argument("--since", default=None, help="ISO timestamp cutoff; cells missing or older than this are marked stale")
    parser.add_argument("--older-than-hours", type=float, default=None, help="Mark cells older than N hours as stale")
    parser.add_argument("--all", action="store_true", help="Treat every cemetery cell as requiring rerender")
    parser.add_argument("--halo-m", type=float, default=15.0, help="Buffer in meters around cemetery polygons (default: 15.0)")
    parser.add_argument("--write-queue", nargs="?", const="AUTO", default=None, help="Write stale cell jobs to night_queue.json (optional explicit path)")
    args = parser.parse_args()

    from engine import load_config, resolve_path
    from engine.sectors import (
        cell_to_sector,
        filter_cells_by_mask,
        load_mask_polygon_metric,
        parse_sector_id,
        resolve_sector_config,
        sector_cell_coords,
        sector_id_str,
    )
    from rendering.common.projection import get_chunk_frame

    cfg = load_config(args.config)
    frame = get_chunk_frame(cfg)
    mask_poly = load_mask_polygon_metric(cfg)
    cells_dir = resolve_path(f"output/tiles/{args.city_id}/_cells/{args.style}")
    cutoff_ts = _parse_since_ts(args.since, args.older_than_hours)

    use_sectors = bool((cfg.get("chunking") or {}).get("sector_cache_dir"))
    all_cells = [(tx, ty) for ty in range(frame.grid_n) for tx in range(frame.grid_n)]
    active_cells, _ = filter_cells_by_mask(
        all_cells,
        frame.grid_n,
        frame.world_span_m,
        frame.origin_utm[0],
        frame.origin_utm[1],
        mask_poly,
    )
    active_set = set(active_cells)

    if use_sectors:
        sids = sorted({sector_id_str(*cell_to_sector(tx, ty, frame.sector_cells)) for tx, ty in active_cells})
        sector_jobs = []
        for sid in sids:
            sx, sy = parse_sector_id(sid, cfg)
            scfg = resolve_sector_config(cfg, sx, sy)
            gpkg_path = resolve_path(scfg["outputs"]["gpkg"])
            scells = [c for c in sector_cell_coords(sx, sy, frame.sector_cells, frame.grid_n) if c in active_set]
            sector_jobs.append((sid, gpkg_path, scells))
    else:
        gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
        sector_jobs = [("city", gpkg_path, active_cells)]

    cem_by_sector: dict[str, list[tuple[int, int]]] = {}
    stale_by_sector: dict[str, list[tuple[int, int]]] = {}
    total_cem = 0
    total_stale = 0

    for sid, gpkg_path, scells in sector_jobs:
        hits = _discover_cemetery_cells_for_sector(
            gpkg_path,
            frame.crs_metric,
            scells,
            frame.grid_n,
            frame.world_span_m,
            frame.origin_utm[0],
            frame.origin_utm[1],
            float(args.halo_m),
        )
        if not hits:
            continue
        cem_by_sector[sid] = hits
        total_cem += len(hits)
        stale: list[tuple[int, int]] = []
        for tx, ty in hits:
            if args.all:
                stale.append((tx, ty))
                continue
            cell_png = cells_dir / f"cell_{tx}_{ty}.png"
            if not cell_png.is_file():
                stale.append((tx, ty))
            elif cutoff_ts is not None and cell_png.stat().st_mtime < cutoff_ts:
                stale.append((tx, ty))
        if stale:
            stale_by_sector[sid] = stale
            total_stale += len(stale)

    print(f"Cemetery polygon scan ({args.city_id} / {args.style}, halo={args.halo_m:.1f} m):")
    print(f"  Sectors with cemeteries : {len(cem_by_sector)}")
    print(f"  Total cemetery cells    : {total_cem}")
    if args.all or cutoff_ts is not None:
        print(f"  Stale / missing cells   : {total_stale}")
    else:
        print("  (No --since / --older-than-hours / --all provided; showing all cemetery cells.)")

    print("\nSector  | Cem | Stale | Cells / Command")
    print("-" * 80)
    for sid, hits in sorted(cem_by_sector.items()):
        target = stale_by_sector.get(sid, [] if (args.all or cutoff_ts is not None) else hits)
        cell_arg = " ".join(f"{tx},{ty}" for tx, ty in target)
        print(f"{sid:7s} | {len(hits):3d} | {len(target):5d} | {cell_arg or '(up to date)'}")

    if args.write_queue:
        target_sectors = stale_by_sector if (args.all or cutoff_ts is not None) else cem_by_sector
        if args.write_queue == "AUTO":
            queue_path = Path(args.config).resolve().parent / "night_queue.json"
        else:
            queue_path = Path(args.write_queue).resolve()
        config_rel = str(Path(args.config).as_posix())
        q = _write_night_queue(queue_path, config_rel=config_rel, stale_by_sector=target_sectors)
        print(f"\nWrote {len(q['jobs'])} rerender job(s) to {queue_path} (final job auto_stitch=true).")
    elif any(stale_by_sector.values()) or (not args.all and cutoff_ts is None and cem_by_sector):
        print("\nReady-to-run commands:")
        target_sectors = stale_by_sector if (args.all or cutoff_ts is not None) else cem_by_sector
        for sid, cells in sorted(target_sectors.items()):
            cell_arg = " ".join(f"{tx},{ty}" for tx, ty in cells)
            if use_sectors:
                print(
                    f"  python rendering/build_city_chunks.py --config {args.config} "
                    f"--city-id {args.city_id} --style {args.style} --sector {sid} --cells {cell_arg} --no-stitch"
                )
            else:
                print(
                    f"  python rendering/build_city_chunks.py --config {args.config} "
                    f"--city-id {args.city_id} --style {args.style} --cells {cell_arg} --no-stitch"
                )
        print(
            f"  python rendering/build_city_chunks.py --config {args.config} "
            f"--city-id {args.city_id} --style {args.style} --stitch-only"
        )


if __name__ == "__main__":
    main()
