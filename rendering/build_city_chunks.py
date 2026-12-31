"""Staged chunked cell renderer and seamless stitcher for large multi-cell cities."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import sys
import threading
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
from PIL import Image
import pyogrio
from pyproj import Transformer
import rasterio
from shapely.geometry import box

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json
from engine.sectors import (
    cell_clip_bbox_metric as _cell_clip_bbox_metric,
    cell_to_sector,
    filter_cells_by_mask,
    load_mask_polygon_metric,
    parse_sector_id,
    resolve_sector_config,
    sector_cell_coords,
    sector_id_str,
)
from rendering.build_city_tiles import (
    _build_previews_from_tiles,
    _prepare_landmarks_rel,
    _stream_leaflet_pyramid,
    _verify_png,
    seed_stitch_manifest,
)
from rendering.build_traffic_layer import stitch_sector_calibrated_depths
from rendering.common.blender_runner import run_blender_script
from rendering.common.projection import (
    DEFAULT_ATTRIBUTION,
    ISO_STANDOFF_DIST_M,
    get_chunk_frame,
    project_rel_point,
)
from rendering.geometry.export_scene import export_scene
from rendering.update_city_overlays import update_city_overlays


_FEATURE_CHECK_LAYERS = ("buildings", "roads", "rail", "water", "parks_land", "pedestrian")


def _cell_is_complete(cell_png: Path, cell_depth_png: Path, cell_log: Path) -> bool:
    """Verify rendered cell PNG, depth PNG, and status=='ok' log before --resume skips it."""
    if not (_verify_png(cell_png) and _verify_png(cell_depth_png) and cell_log.exists()):
        return False
    try:
        cdata = json.loads(cell_log.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[warn] Corrupt/unreadable cell log {cell_log}: {exc}", file=sys.stderr, flush=True)
        return False
    return cdata.get("status") == "ok"


def _assert_basis_matches(expected: dict, candidate: dict, cell_label: str, tol: float = 1e-3) -> None:
    """Ensure every rendered cell shares the exact same affine camera projection basis."""
    for key in ("origin_px", "dx_per_m", "dy_per_m", "dz_per_m"):
        a = expected.get(key)
        b = candidate.get(key)
        if not a or not b or len(a) != len(b):
            raise RuntimeError(f"Missing or malformed camera_projection.{key} in {cell_label}")
        for va, vb in zip(a, b):
            if abs(float(va) - float(vb)) > tol:
                raise RuntimeError(
                    f"camera_projection.{key} drift in {cell_label}: expected {a}, got {b} (tol={tol})"
                )


def _cell_has_features(
    gpkg_path: Path,
    clip_bbox_metric: tuple[float, float, float, float],
    crs_metric: str,
) -> bool:
    """Return True if any core vector layer in gpkg_path intersects clip_bbox_metric (R9 skip)."""
    if not gpkg_path.exists():
        raise FileNotFoundError(f"Required GeoPackage not found for cell check: {gpkg_path}")
    to_ll = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
    x0, y0, x1, y1 = clip_bbox_metric
    corners = [to_ll.transform(x, y) for x in (x0, x1) for y in (y0, y1)]
    bbox_wgs84 = (
        min(p[0] for p in corners),
        min(p[1] for p in corners),
        max(p[0] for p in corners),
        max(p[1] for p in corners),
    )
    avail = {name for name, _ in pyogrio.list_layers(gpkg_path)}
    for layer in _FEATURE_CHECK_LAYERS:
        if layer not in avail:
            continue
        df = pyogrio.read_dataframe(
            gpkg_path,
            layer=layer,
            bbox=bbox_wgs84,
            columns=[],
            read_geometry=False,
            fid_as_index=True,
            max_features=1,
        )
        if len(df) > 0:
            return True
    return False


def _parse_cell_specs(specs: list[str], grid_n: int) -> list[tuple[int, int]]:
    """Parse 'tx,ty' CLI specs strictly and validate 0 <= tx, ty < grid_n."""
    cells: list[tuple[int, int]] = []
    for raw in specs:
        parts = [p.strip() for p in str(raw).split(",")]
        if len(parts) != 2:
            raise ValueError(f"Invalid --cells spec {raw!r} (expected 'tx,ty')")
        try:
            tx, ty = int(parts[0]), int(parts[1])
        except ValueError as exc:
            raise ValueError(f"Invalid --cells spec {raw!r} (expected integer 'tx,ty')") from exc
        if not (0 <= tx < grid_n and 0 <= ty < grid_n):
            raise ValueError(
                f"Cell ({tx},{ty}) out of range for grid_n={grid_n} (expected 0..{grid_n - 1})"
            )
        cells.append((tx, ty))
    return cells


def _compute_cell_dynamic_z_and_halo(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    z_min_m: float,
    z_mean_rel: float,
    gpkg_path: Path,
    dem_path: Path,
    crs_metric: str,
    min_halo_m: float = 90.0,
    max_halo_m: float = 420.0,
    bldg_cols: list[str] | None = None,
    cfg_z_min_rel: float | None = None,
    cfg_z_max_rel: float | None = None,
) -> tuple[float, float, float]:
    """Derive per-cell halo and z-range from local buildings & DEM within search radius."""
    if not crs_metric:
        raise ValueError("crs_metric is required for _compute_cell_dynamic_z_and_halo.")
    eff_cfg_z_min = float(cfg_z_min_rel) if cfg_z_min_rel is not None else -30.0
    eff_cfg_z_max = float(cfg_z_max_rel) if cfg_z_max_rel is not None else (z_mean_rel + 280.0)
    search_z_lo = min(-80.0, eff_cfg_z_min - 50.0)
    search_z_hi = max(z_mean_rel + 360.0, eff_cfg_z_max + 80.0)
    search_bbox = _cell_clip_bbox_metric(
        tx,
        ty,
        grid_n,
        world_span_m,
        global_cx,
        global_cy,
        z_mean_rel,
        halo_m=max_halo_m,
        z_min_rel=search_z_lo,
        z_max_rel=search_z_hi,
    )
    to_ll = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
    x0, y0, x1, y1 = search_bbox
    corners = [to_ll.transform(x, y) for x in (x0, x1) for y in (y0, y1)]
    bbox_wgs84 = (
        min(p[0] for p in corners),
        min(p[1] for p in corners),
        max(p[0] for p in corners),
        max(p[1] for p in corners),
    )

    local_max_bldg_h = 0.0
    if gpkg_path.exists():
        try:
            cols = bldg_cols
            if cols is None:
                avail = {name for name, _ in pyogrio.list_layers(gpkg_path)}
                if "buildings" in avail:
                    info = pyogrio.read_info(gpkg_path, layer="buildings")
                    fields = set(info.get("fields", []))
                    cols = [c for c in ("effective_height_m", "height") if c in fields]
                else:
                    cols = []
            if cols:
                df = pyogrio.read_dataframe(
                    gpkg_path,
                    layer="buildings",
                    bbox=bbox_wgs84,
                    columns=cols,
                    read_geometry=False,
                )
                for c in cols:
                    vals = np.asarray(df[c], dtype=np.float64)
                    vals = vals[np.isfinite(vals)]
                    if vals.size:
                        local_max_bldg_h = max(local_max_bldg_h, float(vals.max()))
        except Exception as exc:
            print(
                f"[warn] Cell ({tx},{ty}) failed reading building heights from {gpkg_path}: {exc}",
                file=sys.stderr,
                flush=True,
            )

    terrain_min_rel = -5.0
    terrain_max_rel = z_mean_rel
    if dem_path.exists():
        try:
            with rasterio.open(dem_path) as dem_src:
                dem_bbox = search_bbox
                if dem_src.crs is not None and str(dem_src.crs).upper() != crs_metric.upper():
                    to_dem = Transformer.from_crs(crs_metric, dem_src.crs, always_xy=True)
                    dc = [to_dem.transform(x, y) for x in (x0, x1) for y in (y0, y1)]
                    dem_bbox = (
                        min(p[0] for p in dc),
                        min(p[1] for p in dc),
                        max(p[0] for p in dc),
                        max(p[1] for p in dc),
                    )
                full_win = rasterio.windows.Window(0, 0, dem_src.width, dem_src.height)
                win = rasterio.windows.from_bounds(*dem_bbox, transform=dem_src.transform)
                win = win.round_offsets().round_lengths().intersection(full_win)
                if win.width >= 1 and win.height >= 1:
                    arr = dem_src.read(1, window=win).astype(np.float64)
                    nd = dem_src.nodata
                    valid = np.isfinite(arr) if nd is None else (np.isfinite(arr) & (arr != nd))
                    if valid.any():
                        terrain_min_rel = float(arr[valid].min() - z_min_m)
                        terrain_max_rel = float(arr[valid].max() - z_min_m)
        except Exception as exc:
            print(
                f"[warn] Cell ({tx},{ty}) failed reading DEM window from {dem_path}: {exc}",
                file=sys.stderr,
                flush=True,
            )

    z_lo = min(eff_cfg_z_min, terrain_min_rel - 25.0)
    z_hi = max(z_mean_rel + 120.0, terrain_max_rel + local_max_bldg_h + 40.0)
    if cfg_z_max_rel is not None and z_hi > float(cfg_z_max_rel):
        print(
            f"[warn] Cell ({tx},{ty}) dynamic z_hi={z_hi:.1f}m exceeds chunking.z_max_rel_m={float(cfg_z_max_rel):.1f}m; "
            "raise chunking.z_max_rel_m and re-prep sector to avoid SW seam clipping.",
            flush=True,
        )
    dyn_halo = max(min_halo_m, min(max_halo_m, 1.35 * local_max_bldg_h + 45.0))
    return dyn_halo, z_lo, z_hi


def _stitch_cells(
    cfg: dict,
    city_id: str,
    style: str,
    world_span_m: float,
    grid_n: int,
    cell_px: int,
    global_cx: float,
    global_cy: float,
    z_min_m: float,
    z_mean_rel: float,
    force_full: bool = False,
    depth_stitch: bool = True,
    depth_res: int = 1024,
) -> None:
    """Stream rendered cells into bottom-up Leaflet z/x/y JPEG pyramid (<20 MB RAM), depth pass & previews."""
    city_tiles_root = resolve_path(f"output/tiles/{city_id}")
    cells_dir = city_tiles_root / "_cells" / style
    full_px = grid_n * cell_px

    bg_fill = (203, 191, 169) if style == "ligne_claire" else (218, 210, 194)
    depth_out_px = 1024
    depth_full = Image.new("I;16", (depth_out_px, depth_out_px), 0)

    cell_paths: dict[tuple[int, int], Path] = {}
    affine_basis = None
    buildings_owned: dict[str, dict] = {}
    buildings_fallback: dict[str, dict] = {}
    agg_counts = {"buildings": 0, "building_parts": 0}

    for ty in range(grid_n):
        for tx in range(grid_n):
            cell_png = cells_dir / f"cell_{tx}_{ty}.png"
            if _verify_png(cell_png):
                cell_paths[(tx, ty)] = cell_png

            cd_png = cells_dir / f"cell_{tx}_{ty}_depth.png"
            if _verify_png(cd_png):
                x0 = round(tx * depth_out_px / grid_n)
                x1 = round((tx + 1) * depth_out_px / grid_n)
                y0 = round(ty * depth_out_px / grid_n)
                y1 = round((ty + 1) * depth_out_px / grid_n)
                tw = max(1, x1 - x0)
                th = max(1, y1 - y0)
                with Image.open(cd_png) as d_img:
                    if d_img.size == (tw, th):
                        depth_full.paste(d_img, (x0, y0))
                    else:
                        resized_d = d_img.resize((tw, th), Image.Resampling.BILINEAR)
                        try:
                            depth_full.paste(resized_d, (x0, y0))
                        finally:
                            resized_d.close()

            log_p = cells_dir / f"cell_{tx}_{ty}_log.json"
            if log_p.exists():
                cdata = json.loads(log_p.read_text(encoding="utf-8"))
                cand_basis = cdata.get("camera_projection")
                if cand_basis:
                    if affine_basis is None:
                        affine_basis = cand_basis
                    else:
                        _assert_basis_matches(affine_basis, cand_basis, f"cell ({tx},{ty})")
                cx0, cx1 = tx * cell_px, (tx + 1) * cell_px
                cy0, cy1 = ty * cell_px, (ty + 1) * cell_px
                for b in cdata.get("projected_buildings", []):
                    bid = str(b.get("id") or f"{b.get('name')}_{b.get('px')}_{b.get('py')}")
                    bpx = float(b.get("px", -1.0))
                    bpy = float(b.get("py", -1.0))
                    if cx0 <= bpx < cx1 and cy0 <= bpy < cy1:
                        buildings_owned[bid] = b
                    else:
                        buildings_fallback.setdefault(bid, b)
                cnts = cdata.get("counts") or {}
                for k in agg_counts:
                    agg_counts[k] += int(cnts.get(k, 0))

    rendered_cells = len(cell_paths)
    if rendered_cells == 0:
        raise RuntimeError(f"No valid rendered cell PNGs found in {cells_dir}")
    if affine_basis is None:
        raise RuntimeError(f"No valid cell log with camera_projection found in {cells_dir}")

    for bid, b in buildings_fallback.items():
        buildings_owned.setdefault(bid, b)

    depth_dir = city_tiles_root / "_depth"
    depth_dir.mkdir(parents=True, exist_ok=True)
    try:
        depth_full.save(depth_dir / "depth_full.png", format="PNG")
    finally:
        depth_full.close()

    style_tiles_dir = city_tiles_root / style
    pyr = _stream_leaflet_pyramid(
        cell_paths=cell_paths,
        style_dir=style_tiles_dir,
        grid_n=grid_n,
        cell_px=cell_px,
        tile_px=256,
        tile_format="jpg",
        jpeg_quality=88,
        bg_fill=bg_fill,
        skip_empty=True,
        force_full=force_full,
    )
    total_tiles = int(pyr["total_tiles"])
    skipped_tiles = int(pyr["skipped_tiles"])
    max_zoom = int(pyr["max_zoom"])
    tile_ext = str(pyr["ext"])

    min_tx = min(tx for tx, _ in cell_paths)
    max_tx = max(tx for tx, _ in cell_paths)
    min_ty = min(ty for _, ty in cell_paths)
    max_ty = max(ty for _, ty in cell_paths)
    rendered_bounds_px = [
        min_tx * cell_px,
        min_ty * cell_px,
        (max_tx + 1) * cell_px,
        (max_ty + 1) * cell_px,
    ]
    sector_cells = int(cfg.get("chunking", {}).get("sector_cells", grid_n))
    rendered_sector_keys = sorted({cell_to_sector(tx, ty, sector_cells=sector_cells) for tx, ty in cell_paths})
    rendered_sectors = [sector_id_str(sx, sy) for sx, sy in rendered_sector_keys]
    use_sector_cache = bool(cfg.get("chunking", {}).get("sector_cache_dir"))

    previews_dir = resolve_path("output/previews")
    previews_dir.mkdir(parents=True, exist_ok=True)
    preview_full = previews_dir / f"{city_id}_{style}_full.png"
    preview_detail = previews_dir / f"{city_id}_{style}_detail.png"
    minimap_path = city_tiles_root / "minimap.png"
    write_minimap = (style == "ligne_claire") or (not minimap_path.exists())
    focus_bounds = tuple(rendered_bounds_px) if rendered_cells < grid_n * grid_n else None
    minimap_bounds_px = _build_previews_from_tiles(
        style_dir=style_tiles_dir,
        max_zoom=max_zoom,
        full_px=full_px,
        preview_full=preview_full,
        preview_detail=preview_detail,
        minimap_path=minimap_path if write_minimap else None,
        tile_px=256,
        ext=tile_ext,
        bg_fill=bg_fill,
        rendered_cells=list(cell_paths.keys()),
        cell_px=cell_px,
        focus_bounds_px=focus_bounds,
    )

    # Project curated landmarks onto stitched full_px canvas
    projected_landmarks: list[dict] = []
    cfg_dir = Path(cfg["_config_path"]).parent
    curated_in = cfg_dir / "landmarks.json"
    if curated_in.exists():
        curated_rel_path = resolve_path(f"rendering/geometry/{cfg['project_id']}_landmarks_rel.json")
        scene_stub = {
            "crs_metric": cfg["crs_metric"],
            "origin_utm": [round(global_cx, 3), round(global_cy, 3)],
            "z_min_m": round(z_min_m, 2),
            "z_mean_rel_m": round(z_mean_rel, 2),
        }
        if use_sector_cache and rendered_sector_keys:
            lm_dem_path = [
                resolve_path(resolve_sector_config(cfg, sx, sy)["outputs"]["dem"])
                for sx, sy in rendered_sector_keys
            ]
        else:
            lm_dem_path = resolve_path(cfg["outputs"]["dem"])
        _prepare_landmarks_rel(curated_in, scene_stub, lm_dem_path, curated_rel_path)
        rendered_cell_set = set(cell_paths.keys())
        for lm in json.loads(curated_rel_path.read_text(encoding="utf-8")):
            px, py = project_rel_point(float(lm["x_rel"]), float(lm["y_rel"]), float(lm["z_rel"]), affine_basis)
            if rendered_cells < grid_n * grid_n:
                cell_x = int(math.floor(px / cell_px))
                cell_y = int(math.floor(py / cell_px))
                if (cell_x, cell_y) not in rendered_cell_set:
                    continue
            projected_landmarks.append({**lm, "px": px, "py": py})

    styles_path = city_tiles_root / "styles.json"
    style_labels = {
        "ligne_claire": ("Illustrated", "Hand-inked Ligne-Claire pictorial city map"),
        "cyber": ("Cyber", "Neon circuit metropolis"),
    }
    label, desc = style_labels.get(style, (style.title(), ""))
    if styles_path.exists():
        styles_manifest = json.loads(styles_path.read_text(encoding="utf-8"))
    else:
        styles_manifest = {"defaultStyle": style, "styles": []}
    if style == "ligne_claire":
        styles_manifest["defaultStyle"] = "ligne_claire"
    styles_by_id = {s["id"]: s for s in styles_manifest.get("styles", [])}
    styles_by_id[style] = {
        "id": style,
        "label": label,
        "description": desc,
        "tilePath": f"{style}/{{z}}/{{x}}/{{y}}.jpg",
    }
    order = ["ligne_claire", "cyber"]
    styles_manifest["styles"] = sorted(
        styles_by_id.values(),
        key=lambda s: order.index(s["id"]) if s["id"] in order else 99,
    )
    atomic_write_json(styles_path, styles_manifest, indent=2)

    city_meta = {
        "city_id": city_id,
        "title": f"Mini Cities: {cfg.get('city', city_id.title())}",
        "subtitle": cfg.get("description", ""),
        "canvas_px": full_px,
        "tile_px": 256,
        "max_zoom": max_zoom,
        "min_zoom": 0,
        "grid_n": grid_n,
        "sector_cells": sector_cells,
        "cell_px": cell_px,
        "rendered_sectors": rendered_sectors,
        "rendered_bounds_px": rendered_bounds_px,
        "minimap_bounds_px": list(minimap_bounds_px),
        "tiles_version": f"4.0.{int(time.time())}",
        "world_span_m": world_span_m,
        "crs_metric": cfg["crs_metric"],
        "origin_utm": [round(global_cx, 3), round(global_cy, 3)],
        "z_min_m": round(z_min_m, 2),
        "z_mean_rel_m": round(z_mean_rel, 2),
        "ground_msl_m": round(z_min_m + z_mean_rel, 2),
        "iso_standoff_dist_m": ISO_STANDOFF_DIST_M,
        "camera_orientation": "Up on screen is northeast (45° isometric looking from southwest)",
        "camera_projection": affine_basis,
        "counts": agg_counts,
        "cells_rendered": f"{rendered_cells}/{grid_n * grid_n}",
        "attribution": str(cfg.get("attribution") or DEFAULT_ATTRIBUTION),
    }
    atomic_write_json(city_tiles_root / "city_meta.json", city_meta, indent=2)

    places_payload = {
        "landmarks": projected_landmarks,
        "buildings": list(buildings_owned.values()),
    }
    atomic_write_json(city_tiles_root / "places.json", places_payload, indent=2)
    overlay_summary = update_city_overlays(cfg, city_tiles_root, rendered_cells=list(cell_paths.keys()))

    depth_refresh_line = ""
    if depth_stitch and (city_tiles_root / "_depth" / "sectors").is_dir() and rendered_sectors:
        depth_summary = stitch_sector_calibrated_depths(
            cfg,
            city_id,
            sector_specs=rendered_sectors,
            style=style,
            depth_res=depth_res,
            only_stale=True,
            existing_only=True,
            city_tiles_root=city_tiles_root,
        )
        if depth_summary["updated"]:
            depth_refresh_line = (
                f"Depth refresh:   {len(depth_summary['updated'])} stale sector(s) re-stitched "
                f"in {depth_summary['elapsed_s']:.2f}s"
            )

    tiles_mb = int(pyr["total_bytes"]) / (1024 * 1024)
    print(f"\n=== Stitched Chunked Tile Pyramid ({city_id} / {style}) ===")
    if pyr.get("mode") == "incremental":
        print(
            f"Stitch mode:     incremental ({pyr['dirty_cells']} dirty cells -> "
            f"{pyr['tiles_written']} tiles updated, {pyr['tiles_removed']} removed)"
        )
    else:
        print(f"Stitch mode:     full ({pyr['total_tiles']} tiles written)")
    print(
        f"Cells assembled: {rendered_cells}/{grid_n * grid_n} -> {full_px}x{full_px} px "
        f"({total_tiles} {tile_ext.upper()}s, skipped={skipped_tiles}, z=0..{max_zoom}, {tiles_mb:.2f} MB)"
    )
    print(f"Overlays:        {len(projected_landmarks)} landmarks + {overlay_summary['clean_buildings']} buildings + {overlay_summary['major_roads']} roads")
    if depth_refresh_line:
        print(depth_refresh_line)


def main() -> None:
    parser = argparse.ArgumentParser(description="Chunked cell-by-cell city exporter, renderer, and stitcher")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", required=True, help="Target city folder under output/tiles/")
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--cells", nargs="*", default=[], help="Optional list of tx,ty cells (e.g. 1,1 2,1)")
    parser.add_argument(
        "--sector",
        nargs="*",
        default=[],
        help="Optional sector(s) to target (e.g. s_3_4, 3,4, or sector_1)",
    )
    parser.add_argument("--ignore-mask", action="store_true", help="Disable chunking.mask_geojson sparse filtering")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve master frame, mask, and per-sector cache paths without rendering or stitching",
    )
    parser.add_argument("--resume", action="store_true", help="Skip cells whose verified PNG, depth, and ok log exist")
    parser.add_argument("--no-stitch", action="store_true", help="Render cells only without rebuilding Leaflet tiles")
    parser.add_argument("--stitch-only", action="store_true", help="Skip rendering and stitch existing cells")
    parser.add_argument(
        "--depth-only",
        action="store_true",
        help="Skip rendering and tile stitching; re-stitch calibrated sector depth PNGs only",
    )
    parser.add_argument(
        "--only-stale",
        action="store_true",
        help="With --depth-only, skip sectors whose _depth_rg.png is already newer than all source depth PNGs",
    )
    parser.add_argument(
        "--depth-res",
        type=int,
        default=1024,
        help="Target calibrated sector depth PNG resolution for depth stitching (default: 1024)",
    )
    parser.add_argument(
        "--no-depth-stitch",
        action="store_true",
        help="Disable automatic stale calibrated sector depth re-stitching during normal stitch runs",
    )
    parser.add_argument(
        "--full-stitch",
        action="store_true",
        help="Force a full tile pyramid rebuild instead of incremental dirty-cell stitching",
    )
    parser.add_argument(
        "--seed-stitch-manifest",
        action="store_true",
        help="Seed _stitch_manifest.json for an existing stitched pyramid without re-slicing tiles",
    )
    parser.add_argument(
        "--cells-dir",
        default="",
        help="Optional override directory for cell PNG/depth/log outputs (requires --no-stitch)",
    )
    parser.add_argument("--world-span", type=float, default=0.0)
    parser.add_argument("--grid-n", type=int, default=0)
    parser.add_argument("--cell-px", type=int, default=0)
    parser.add_argument("--halo-m", type=float, default=0.0)
    parser.add_argument("--samples", type=int, default=0)
    parser.add_argument("--workers", type=int, default=3, help="Concurrent cell workers (default: 3; clamped 1-6)")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()

    t_all = time.perf_counter()
    cfg = load_config(args.config)
    chunk_cfg = cfg.get("chunking") or {}
    frame = get_chunk_frame(cfg)
    world_span_m = args.world_span or frame.world_span_m
    grid_n = args.grid_n or frame.grid_n
    sector_cells = frame.sector_cells
    cell_px = args.cell_px or frame.cell_px
    min_halo_m = args.halo_m or frame.min_cell_halo_m
    samples = args.samples or frame.samples
    workers = max(1, min(6, int(args.workers)))

    global_cx, global_cy = frame.origin_utm
    z_min_m = frame.z_min_m
    z_mean_rel = frame.z_mean_rel_m
    cfg_z_min_rel = frame.z_min_rel_m
    cfg_z_max_rel = frame.z_max_rel_m
    mask_poly = None if args.ignore_mask else load_mask_polygon_metric(cfg)

    if args.cells:
        raw_cells = _parse_cell_specs(args.cells, grid_n)
    elif args.sector:
        seen: set[tuple[int, int]] = set()
        raw_cells = []
        for spec in args.sector:
            sx, sy = parse_sector_id(spec, cfg)
            for cell in sector_cell_coords(sx, sy, sector_cells=sector_cells, grid_n=grid_n):
                if cell not in seen:
                    seen.add(cell)
                    raw_cells.append(cell)
    else:
        raw_cells = [(tx, ty) for ty in range(grid_n) for tx in range(grid_n)]

    target_cells, masked_out = filter_cells_by_mask(
        raw_cells, grid_n, world_span_m, global_cx, global_cy, mask_poly
    )

    sector_cfg_cache: dict[tuple[int, int], dict] = {}
    use_sector_cache = bool(chunk_cfg.get("sector_cache_dir"))

    def _cfg_for_cell(tx: int, ty: int) -> dict:
        if not use_sector_cache:
            return cfg
        sec_key = cell_to_sector(tx, ty, sector_cells=sector_cells)
        if sec_key not in sector_cfg_cache:
            sector_cfg_cache[sec_key] = resolve_sector_config(cfg, sec_key[0], sec_key[1])
        return sector_cfg_cache[sec_key]

    if args.depth_only:
        if args.no_stitch:
            raise ValueError("--depth-only cannot be combined with --no-stitch")
        if args.seed_stitch_manifest:
            raise ValueError("--depth-only cannot be combined with --seed-stitch-manifest")
        if args.cells_dir:
            raise ValueError("--depth-only cannot be combined with --cells-dir")
        if args.sector:
            depth_sector_specs: list[str] | None = list(args.sector)
        elif args.cells:
            cell_set = target_cells or raw_cells
            depth_sector_specs = sorted(
                {sector_id_str(*cell_to_sector(tx, ty, sector_cells=sector_cells)) for tx, ty in cell_set}
            )
        else:
            depth_sector_specs = None
        summary = stitch_sector_calibrated_depths(
            cfg,
            args.city_id,
            sector_specs=depth_sector_specs,
            style=args.style,
            depth_res=args.depth_res,
            only_stale=args.only_stale,
            dry_run=args.dry_run,
        )
        if args.dry_run:
            stale_n = sum(1 for item in summary["dry_run_plan"] if item["stale"])
            print(
                f"=== Depth-Only Dry Run ({args.city_id} / {args.style}) ===\n"
                f"Sectors planned: {len(summary['dry_run_plan'])} ({stale_n} stale), "
                f"fresh_skipped={len(summary['skipped_fresh'])}, "
                f"empty_skipped={len(summary['skipped_empty'])} ({summary['elapsed_s']:.2f}s)"
            )
            for item in summary["dry_run_plan"]:
                print(
                    f"  {item['sector_id']}: stale={item['stale']} "
                    f"primary={item['primary_cells']} fallback={item['fallback_cells']} preserved={item['preserved_cells']}"
                )
        else:
            print(
                f"=== Depth-Only Stitch Complete ({args.city_id} / {args.style}) ===\n"
                f"Updated:         {len(summary['updated'])} sector(s) "
                f"(fresh_skipped={len(summary['skipped_fresh'])}, empty_skipped={len(summary['skipped_empty'])}) "
                f"in {summary['elapsed_s']:.2f}s"
            )
        print(f"Total chunked pipeline wall time: {time.perf_counter() - t_all:.1f}s")
        return

    if args.dry_run:
        full_px = grid_n * cell_px
        max_zoom = int(math.log2(max(1, full_px // 256)))
        active_sectors = sorted({cell_to_sector(tx, ty, sector_cells=sector_cells) for tx, ty in target_cells})
        print(f"=== Dry Run: {cfg['project_id']} ({args.city_id} / {args.style}) ===")
        print(f"Master frame:    grid={grid_n}x{grid_n} ({world_span_m:.0f} m), cell_px={cell_px} -> {full_px}x{full_px} px (z0..z{max_zoom})")
        print(f"Origin / Elev:   origin_utm=({global_cx:.1f}, {global_cy:.1f}), z_min={z_min_m:.2f} m, z_mean_rel={z_mean_rel:.2f} m")
        print(f"Cells queued:    {len(target_cells)}/{len(raw_cells)} active ({len(masked_out)} masked out)")
        print(f"Active sectors:  {len(active_sectors)} ({', '.join(sector_id_str(sx, sy) for sx, sy in active_sectors[:12])}{' ...' if len(active_sectors) > 12 else ''})")
        if use_sector_cache and active_sectors:
            sample_sx, sample_sy = active_sectors[0]
            sample_cfg = resolve_sector_config(cfg, sample_sx, sample_sy)
            print(f"Sample sector:   {sector_id_str(sample_sx, sample_sy)} -> gpkg={sample_cfg['outputs']['gpkg']} | bbox={sample_cfg['bbox']}")
        return

    city_tiles_root = resolve_path(f"output/tiles/{args.city_id}")
    if args.cells_dir:
        if not args.no_stitch:
            raise ValueError("--cells-dir requires --no-stitch")
        cells_dir = resolve_path(args.cells_dir)
    else:
        cells_dir = city_tiles_root / "_cells" / args.style
    cells_dir.mkdir(parents=True, exist_ok=True)

    if args.seed_stitch_manifest:
        style_tiles_dir = city_tiles_root / args.style
        bg_fill = (203, 191, 169) if args.style == "ligne_claire" else (218, 210, 194)
        seed_cells: dict[tuple[int, int], Path] = {}
        for ty in range(grid_n):
            for tx in range(grid_n):
                cell_png = cells_dir / f"cell_{tx}_{ty}.png"
                if _verify_png(cell_png):
                    seed_cells[(tx, ty)] = cell_png
        info = seed_stitch_manifest(
            cell_paths=seed_cells,
            style_dir=style_tiles_dir,
            grid_n=grid_n,
            cell_px=cell_px,
            tile_px=256,
            tile_format="jpg",
            jpeg_quality=88,
            bg_fill=bg_fill,
            skip_empty=True,
        )
        print(
            f"Seeded _stitch_manifest.json for {info['cells']} cells "
            f"({info['total_tiles']} {str(info['ext']).upper()}s, "
            f"{int(info['total_bytes']) / (1024 * 1024):.2f} MB) in {time.perf_counter() - t_all:.1f}s"
        )
        return

    if not args.stitch_only:
        if mask_poly is not None:
            print(
                f"Sparse mask active: {len(target_cells)}/{len(raw_cells)} cells queued "
                f"({len(masked_out)} outside mask skipped).",
                flush=True,
            )

        blender_script = resolve_path("rendering/blender/render_tiles.py")
        print_lock = threading.Lock()
        bldg_cols_lock = threading.Lock()
        bldg_cols_cache: dict[Path, list[str]] = {}
        total_cells = len(target_cells)

        def _get_bldg_cols(gpkg_p: Path) -> list[str]:
            with bldg_cols_lock:
                cached = bldg_cols_cache.get(gpkg_p)
            if cached is not None:
                return cached
            cols: list[str] = []
            if gpkg_p.exists():
                try:
                    avail = {name for name, _ in pyogrio.list_layers(gpkg_p)}
                    if "buildings" in avail:
                        info = pyogrio.read_info(gpkg_p, layer="buildings")
                        fields = set(info.get("fields", []))
                        cols = [c for c in ("effective_height_m", "height") if c in fields]
                except Exception as exc:
                    print(
                        f"[warn] Failed reading building columns from {gpkg_p}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                    cols = []
            with bldg_cols_lock:
                bldg_cols_cache.setdefault(gpkg_p, cols)
                return bldg_cols_cache[gpkg_p]

        def _log(msg: str) -> None:
            with print_lock:
                print(msg, flush=True)

        def _run_single_cell(idx_c: int, tx: int, ty: int) -> None:
            cell_png = cells_dir / f"cell_{tx}_{ty}.png"
            cell_depth_png = cells_dir / f"cell_{tx}_{ty}_depth.png"
            cell_cal_depth_png = cells_dir / f"cell_{tx}_{ty}_depth_cal.png"
            cell_log = cells_dir / f"cell_{tx}_{ty}_log.json"
            if args.resume and _cell_is_complete(cell_png, cell_depth_png, cell_log):
                _log(f"[{idx_c}/{total_cells}] Cell ({tx},{ty}) cached — skipping.")
                return

            cell_cfg = _cfg_for_cell(tx, ty)
            t_cell = time.perf_counter()
            gpkg_path = resolve_path(cell_cfg["outputs"]["gpkg"])
            dem_path = resolve_path(cell_cfg["outputs"]["dem"])
            cell_halo_m, cell_z_lo, cell_z_hi = _compute_cell_dynamic_z_and_halo(
                tx,
                ty,
                grid_n,
                world_span_m,
                global_cx,
                global_cy,
                z_min_m,
                z_mean_rel,
                gpkg_path,
                dem_path,
                crs_metric=cell_cfg["crs_metric"],
                min_halo_m=min_halo_m,
                bldg_cols=_get_bldg_cols(gpkg_path),
                cfg_z_min_rel=cfg_z_min_rel,
                cfg_z_max_rel=cfg_z_max_rel,
            )
            clip_bbox = _cell_clip_bbox_metric(
                tx,
                ty,
                grid_n,
                world_span_m,
                global_cx,
                global_cy,
                z_mean_rel,
                halo_m=cell_halo_m,
                z_min_rel=cell_z_lo,
                z_max_rel=cell_z_hi,
            )
            if not _cell_has_features(gpkg_path, clip_bbox, cell_cfg["crs_metric"]):
                _log(f"[{idx_c}/{total_cells}] Cell ({tx},{ty}) has zero vector features — skipping (R9).")
                return

            tmp_scene = cells_dir / f"tmp_scene_{tx}_{ty}.json"
            try:
                t_exp = time.perf_counter()
                export_scene(
                    cell_cfg,
                    clip_bbox_metric=clip_bbox,
                    origin_override=(global_cx, global_cy),
                    z_min_override=z_min_m,
                    z_mean_override=z_mean_rel,
                    out_path_override=tmp_scene,
                )
                exp_s = time.perf_counter() - t_exp

                script_args = [
                    "--scene",
                    str(tmp_scene),
                    "--style",
                    args.style,
                    "--single-cell",
                    f"{tx},{ty}",
                    "--cell-out",
                    str(cell_png),
                    "--cell-depth-out",
                    str(cell_depth_png),
                    "--cell-cal-depth-out",
                    str(cell_cal_depth_png),
                    "--world-span",
                    str(world_span_m),
                    "--grid-n",
                    str(grid_n),
                    "--tile-px",
                    str(cell_px),
                    "--samples",
                    str(samples),
                ]
                _log(f"[{idx_c}/{total_cells}] Rendering cell ({tx},{ty}) [halo={cell_halo_m:.0f}m, export={exp_s:.1f}s]...")
                res = run_blender_script(
                    blender_script,
                    script_args,
                    cell_log,
                    timeout_s=args.timeout,
                    poll_interval_s=0.5,
                    error_label=f"Cell ({tx},{ty}) render",
                )
                if not _verify_png(cell_png):
                    raise RuntimeError(f"Missing/invalid rendered cell PNG: {cell_png}")
            finally:
                tmp_scene.unlink(missing_ok=True)

            cal_s = res["timings_s"].get("cal_depth")
            cal_str = f" | cal_depth={cal_s}s" if cal_s is not None else ""
            _log(
                f"  [CELL OK] ({tx},{ty}) -> render={res['timings_s']['tiles']}s | "
                f"depth={res['timings_s']['depth']}s{cal_str} | cell_wall={time.perf_counter() - t_cell:.1f}s"
            )

        if workers == 1 or total_cells <= 1:
            for idx_c, (tx, ty) in enumerate(target_cells, 1):
                _run_single_cell(idx_c, tx, ty)
        else:
            print(f"Running {total_cells} cells with {workers} parallel workers...", flush=True)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_run_single_cell, idx_c, tx, ty) for idx_c, (tx, ty) in enumerate(target_cells, 1)]
                for fut in as_completed(futs):
                    fut.result()

    if not args.no_stitch:
        _stitch_cells(
            cfg,
            city_id=args.city_id,
            style=args.style,
            world_span_m=world_span_m,
            grid_n=grid_n,
            cell_px=cell_px,
            global_cx=global_cx,
            global_cy=global_cy,
            z_min_m=z_min_m,
            z_mean_rel=z_mean_rel,
            force_full=args.full_stitch,
            depth_stitch=not args.no_depth_stitch,
            depth_res=args.depth_res,
        )

    print(f"Total chunked pipeline wall time: {time.perf_counter() - t_all:.1f}s")


if __name__ == "__main__":
    main()
