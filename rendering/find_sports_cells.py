"""Scan sector GeoPackages for grid cells needing the 9C.6 sports + park fountain rerender.

Selects:
1. Every active cell whose ground footprint intersects any valid procedural sports field,
   court, or running track (``leisure=pitch`` / ``leisure=track`` classified by Overture
   ``source_tags``). All such cells are queued regardless of mtime because sports rendering
   is new.
2. Every cell intersecting a non-cemetery manicured park polygon >= 1600 m2 whose rendered cell
   PNG is missing or older than the pre-``fb0063f`` park-fountain cutoff (default
   ``2026-12-30T18:23:52Z``), so stale park fountains are cleared in the same rerender pass.

Writes grouped per-sector rerender jobs to ``night_queue.json`` while preserving existing
top-level queue keys (``workers``, ``timeout_s``, ``batch_size``, etc.).
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Commit fb0063f removed scattered park fountains; cells older than this need a park refresh.
_DEFAULT_FOUNTAIN_CUTOFF = "2026-12-30T18:23:52Z"
_PARK_MIN_AREA_M2 = 1600.0
# Pre-fb0063f park_fountain scatter loop iterated park_polys_raw (manicured parks + preserves +
# cemeteries) on polygons >= 1600 m2. Cemeteries were refreshed by find_cemetery_cells.py;
# plazas/pedestrian are exported separately and never received fountains.
_SKIP_PARK_SUBTYPES = {"cemetery", "pedestrian"}
_SKIP_PARK_CLASSES = {"cemetery", "grave_yard", "plaza", "pedestrian"}


def _parse_since_ts(since_raw: str | None, older_than_hours: float | None) -> float | None:
    if since_raw:
        text = since_raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.timestamp()
    if older_than_hours is not None:
        return time.time() - float(older_than_hours) * 3600.0
    return None


def _is_retired_park_row(sub: str, cls: str) -> bool:
    return (sub in _SKIP_PARK_SUBTYPES) or (cls in _SKIP_PARK_CLASSES)


def _discover_sector_cell_layers(
    gpkg_path: Path,
    crs_metric: str,
    sector_cells: list[tuple[int, int]],
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    halo_m: float,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], int, int]:
    """Return (sports_cells, park_cells, n_sports_features, n_park_features) for one sector."""
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    from engine.sectors import cell_ground_polygon_metric
    from rendering.geometry.export_sports import iter_valid_sports

    if not gpkg_path.is_file():
        return [], [], 0, 0
    avail = {r[0] for r in pyogrio.list_layers(gpkg_path)}
    if "parks_land" not in avail:
        return [], [], 0, 0
    gdf = gpd.read_file(gpkg_path, layer="parks_land")
    if len(gdf) == 0:
        return [], [], 0, 0
    if gdf.crs is not None and str(gdf.crs) != str(crs_metric):
        gdf = gdf.to_crs(crs_metric)

    cls_s = gdf["class"].fillna("").astype(str).str.lower() if "class" in gdf.columns else None
    sub_s = gdf["subtype"].fillna("").astype(str).str.lower() if "subtype" in gdf.columns else None

    # --- 1) Sports polygons (valid pitch/track parts) ---
    sports_geoms: list[Polygon] = []
    n_sports = 0
    if cls_s is not None:
        sports_gdf = gdf[cls_s.isin(["pitch", "track"])]
        for _idx, _cls, _tags, part, _kind, _opts in iter_valid_sports(sports_gdf):
            sports_geoms.append(part)
            n_sports += 1
    sports_cells: list[tuple[int, int]] = []
    if sports_geoms:
        s_union = unary_union(sports_geoms)
        if halo_m > 0.0:
            s_union = s_union.buffer(halo_m)
        for tx, ty in sector_cells:
            cpoly = cell_ground_polygon_metric(tx, ty, grid_n, world_span_m, global_cx, global_cy)
            if s_union.intersects(cpoly):
                sports_cells.append((tx, ty))

    # --- 2) Non-cemetery, non-plaza park polygons >= 1600 m2 (pre-fb0063f park fountains) ---
    park_geoms: list[Polygon] = []
    n_parks = 0
    for idx, row in gdf.iterrows():
        geom = row.get("geometry")
        if geom is None or geom.is_empty:
            continue
        cls_v = str(cls_s.loc[idx]) if cls_s is not None else ""
        sub_v = str(sub_s.loc[idx]) if sub_s is not None else ""
        if _is_retired_park_row(sub_v, cls_v):
            continue
        parts = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
        for p in parts:
            if not isinstance(p, Polygon) or p.area < _PARK_MIN_AREA_M2:
                continue
            park_geoms.append(p)
            n_parks += 1
    park_cells: list[tuple[int, int]] = []
    if park_geoms:
        p_union = unary_union(park_geoms)
        if halo_m > 0.0:
            p_union = p_union.buffer(halo_m)
        for tx, ty in sector_cells:
            cpoly = cell_ground_polygon_metric(tx, ty, grid_n, world_span_m, global_cx, global_cy)
            if p_union.intersects(cpoly):
                park_cells.append((tx, ty))

    return sorted(sports_cells), sorted(park_cells), n_sports, n_parks


def _write_night_queue(
    queue_path: Path,
    *,
    config_rel: str,
    city_id: str,
    style: str,
    stale_by_sector: dict[str, list[tuple[int, int]]],
    job_prefix: str = "sports_fix",
    job_desc: str = "9C.6 sports + park fountain refresh",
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

    sids = [sid for sid, cells in sorted(stale_by_sector.items()) if cells]
    jobs: list[dict[str, Any]] = []
    for idx, sid in enumerate(sids):
        cells = stale_by_sector[sid]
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
        description="Find grid cells intersecting procedural sports fields and stale park fountain cells."
    )
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", default="atlanta", help="Web city ID under output/tiles/ (default: atlanta)")
    parser.add_argument("--style", default="ligne_claire", help="Style folder under _cells/ (default: ligne_claire)")
    parser.add_argument(
        "--since",
        default=_DEFAULT_FOUNTAIN_CUTOFF,
        help="ISO timestamp cutoff for stale non-cemetery park fountain cells (default: pre-fb0063f)",
    )
    parser.add_argument("--older-than-hours", type=float, default=None, help="Alternative mtime cutoff (hours)")
    parser.add_argument("--all-parks", action="store_true", help="Queue every park cell regardless of PNG mtime")
    parser.add_argument("--halo-m", type=float, default=15.0, help="Buffer in meters around polygons (default: 15.0)")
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
    cells_dir = resolve_path(f"output/tiles/{args.city_id}/_cells/{args.style}")
    cutoff_ts = None if args.all_parks else _parse_since_ts(args.since, args.older_than_hours)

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

    sports_by_sector: dict[str, list[tuple[int, int]]] = {}
    park_by_sector: dict[str, list[tuple[int, int]]] = {}
    stale_by_sector: dict[str, list[tuple[int, int]]] = {}
    total_sports_cells = 0
    total_park_cells = 0
    total_stale_park = 0
    total_sports_features = 0
    total_park_features = 0

    for sid, gpkg_path, scells in sector_jobs:
        s_cells, p_cells, n_sports, n_parks = _discover_sector_cell_layers(
            gpkg_path,
            frame.crs_metric,
            scells,
            frame.grid_n,
            frame.world_span_m,
            frame.origin_utm[0],
            frame.origin_utm[1],
            float(args.halo_m),
        )
        if not s_cells and not p_cells:
            continue
        total_sports_features += n_sports
        total_park_features += n_parks
        if s_cells:
            sports_by_sector[sid] = s_cells
            total_sports_cells += len(s_cells)
        if p_cells:
            park_by_sector[sid] = p_cells
            total_park_cells += len(p_cells)
            stale_parks: list[tuple[int, int]] = []
            for tx, ty in p_cells:
                if args.all_parks:
                    stale_parks.append((tx, ty))
                    continue
                cell_png = cells_dir / f"cell_{tx}_{ty}.png"
                if not cell_png.is_file():
                    stale_parks.append((tx, ty))
                elif cutoff_ts is not None and cell_png.stat().st_mtime < cutoff_ts:
                    stale_parks.append((tx, ty))
            total_stale_park += len(stale_parks)
        else:
            stale_parks = []
        combined = sorted(set(s_cells) | set(stale_parks))
        if combined:
            stale_by_sector[sid] = combined

    print(f"Sports + stale park scan ({args.city_id} / {args.style}, halo={args.halo_m:.1f} m):")
    print(f"  Valid sports polygons        : {total_sports_features}")
    print(f"  Sports cells (all queued)    : {total_sports_cells} ({len(sports_by_sector)} sectors)")
    print(f"  Park polygons >= {int(_PARK_MIN_AREA_M2)} m2  : {total_park_features}")
    print(f"  Stale park fountain cells    : {total_stale_park} (of {total_park_cells} park cells)")
    print(f"  Combined unique queued cells : {sum(len(v) for v in stale_by_sector.values())} ({len(stale_by_sector)} sectors)")

    print("\nSector  | Sports | StalePark | Combined")
    print("-" * 46)
    for sid in sorted(set(sports_by_sector) | set(stale_by_sector)):
        print(f"{sid:7s} | {len(sports_by_sector.get(sid, [])):6d} | {len(stale_by_sector.get(sid, [])):9d} | {len(stale_by_sector.get(sid, [])):8d}")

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
            stale_by_sector=stale_by_sector,
        )
        print(f"\nWrote {len(q['jobs'])} rerender job(s) to {queue_path} (final job auto_stitch=true).")


if __name__ == "__main__":
    main()
