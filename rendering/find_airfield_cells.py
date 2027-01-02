"""Scan sector GeoPackages for grid cells intersecting airfield pavement (runways, taxiways, aprons).

Selects every active cell whose ground footprint intersects paved airfield geometry from the
``airfield`` layer (excluding ``class == "airport"`` property boundaries and grass helipads),
buffered by ``--halo-m`` (default 15.0 m).

Prints a per-sector summary and optionally writes grouped per-sector rerender jobs to
``night_queue.json`` when ``--write-queue`` is passed, preserving top-level queue settings.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _discover_sector_airfield_cells(
    gpkg_path: Path,
    crs_metric: str,
    sector_cells: list[tuple[int, int]],
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    halo_m: float,
) -> tuple[list[tuple[int, int]], dict[str, int]]:
    """Return (airfield_cells, class_counts) for one sector."""
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    from engine.sectors import cell_ground_polygon_metric
    from rendering.geometry.export_airfield import (
        _clean_tag,
        _is_grass_surface,
        parse_width_m,
    )
    from rendering.geometry.export_sports import iter_parts, parse_overture_tags

    if not gpkg_path.is_file():
        return [], {}
    avail = {r[0] for r in pyogrio.list_layers(gpkg_path)}
    if "airfield" not in avail:
        return [], {}

    gdf = gpd.read_file(gpkg_path, layer="airfield")
    if len(gdf) == 0:
        return [], {}
    if gdf.crs is not None and str(gdf.crs) != str(crs_metric):
        gdf = gdf.to_crs(crs_metric)

    pavement_parts: list[Polygon] = []
    class_counts: dict[str, int] = {}
    for _, row in gdf.iterrows():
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
        added = False
        if gt in ("LineString", "MultiLineString"):
            width = parse_width_m(tags, cls)
            buf = geom.buffer(width / 2.0, cap_style=2, join_style=1)
            parts = [p for p in iter_parts(buf) if p.area > 0.0]
            if parts:
                pavement_parts.extend(parts)
                added = True
        elif gt in ("Polygon", "MultiPolygon"):
            parts = [p for p in iter_parts(geom) if p.area > 0.0]
            if parts:
                pavement_parts.extend(parts)
                added = True
        if added:
            key = cls or "other"
            class_counts[key] = class_counts.get(key, 0) + 1

    if not pavement_parts:
        return [], {}

    a_union = unary_union(pavement_parts)
    if halo_m > 0.0:
        a_union = a_union.buffer(halo_m)

    cells: list[tuple[int, int]] = []
    for tx, ty in sector_cells:
        cpoly = cell_ground_polygon_metric(tx, ty, grid_n, world_span_m, global_cx, global_cy)
        if a_union.intersects(cpoly):
            cells.append((tx, ty))

    return sorted(cells), class_counts


def _write_night_queue(
    queue_path: Path,
    *,
    config_rel: str,
    city_id: str,
    style: str,
    cells_by_sector: dict[str, list[tuple[int, int]]],
    job_prefix: str = "airfield",
    job_desc: str = "Airfield geometry refresh",
) -> dict[str, Any]:
    from engine.io_utils import atomic_write_json

    if queue_path.is_file():
        queue_data = json.loads(queue_path.read_text(encoding="utf-8"))
    else:
        queue_data = {}

    queue_data.setdefault("config", config_rel)
    queue_data.setdefault("city_id", city_id)
    queue_data.setdefault("style", style)
    queue_data.setdefault("workers", 3)
    queue_data.setdefault("timeout_s", 900)
    queue_data.setdefault("batch_size", 6)
    queue_data.setdefault("default_cutoff", "06:30")
    queue_data.setdefault("require_ac_power", True)

    sids = [sid for sid, cells in sorted(cells_by_sector.items()) if cells]
    jobs: list[dict[str, Any]] = []
    for idx, sid in enumerate(sids):
        cells = cells_by_sector[sid]
        is_last = idx == len(sids) - 1
        jobs.append(
            {
                "id": f"{job_prefix}_{sid}",
                "description": f"{job_desc}: {sid} ({len(cells)} cells)",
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
        description="Find grid cells intersecting airfield pavement (runways, taxiways, aprons)."
    )
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", default="atlanta", help="Web city ID under output/tiles/ (default: atlanta)")
    parser.add_argument("--style", default="ligne_claire", help="Style folder under _cells/ (default: ligne_claire)")
    parser.add_argument("--halo-m", type=float, default=15.0, help="Buffer in meters around pavement (default: 15.0)")
    parser.add_argument(
        "--sectors",
        default="",
        help="Optional comma-separated sector IDs to filter (e.g. s_2_2,s_5_6,s_1_5,s_1_6)",
    )
    parser.add_argument(
        "--write-queue",
        nargs="?",
        const="AUTO",
        default=None,
        help="Write grouped rerender jobs to night_queue.json (optional explicit path)",
    )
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
    sector_filter = {s.strip() for s in args.sectors.split(",") if s.strip()} if args.sectors else None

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
        if sector_filter is not None:
            sids = [sid for sid in sids if sid in sector_filter]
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

    cells_by_sector: dict[str, list[tuple[int, int]]] = {}
    counts_by_sector: dict[str, dict[str, int]] = {}
    for sid, gpkg_path, scells in sector_jobs:
        a_cells, cls_counts = _discover_sector_airfield_cells(
            gpkg_path,
            frame.crs_metric,
            scells,
            frame.grid_n,
            frame.world_span_m,
            frame.origin_utm[0],
            frame.origin_utm[1],
            float(args.halo_m),
        )
        if a_cells:
            cells_by_sector[sid] = a_cells
            counts_by_sector[sid] = cls_counts

    total_cells = sum(len(v) for v in cells_by_sector.values())
    print(f"Airfield cell scan ({args.city_id} / {args.style}, halo={args.halo_m:.1f} m):")
    print(f"  Sectors with airfield cells : {len(cells_by_sector)}")
    print(f"  Total unique queued cells   : {total_cells}")

    if cells_by_sector:
        print("\nSector  | Cells | Breakdown")
        print("-" * 60)
        for sid in sorted(cells_by_sector):
            b_str = ", ".join(f"{k}={v}" for k, v in sorted(counts_by_sector[sid].items()))
            print(f"{sid:7s} | {len(cells_by_sector[sid]):5d} | {b_str}")

    if args.write_queue:
        if args.write_queue == "AUTO":
            queue_path = Path(args.config).resolve().parent / "night_queue.json"
        else:
            queue_path = Path(args.write_queue).resolve()
        config_rel = str(Path(args.config).as_posix())
        q = _write_night_queue(
            queue_path,
            config_rel=config_rel,
            city_id=args.city_id,
            style=args.style,
            cells_by_sector=cells_by_sector,
        )
        print(f"\nWrote {len(q['jobs'])} rerender job(s) to {queue_path} (final job auto_stitch=true).")


if __name__ == "__main__":
    main()
