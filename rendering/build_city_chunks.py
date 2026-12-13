"""Staged chunked cell renderer and seamless stitcher for large multi-cell cities."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import subprocess
import sys
import threading
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
from PIL import Image
from pyproj import Transformer
import rasterio
from shapely.geometry import box

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import compute_bboxes, load_config, resolve_path
from rendering.build_city_tiles import _prepare_landmarks_rel, _slice_leaflet_pyramid, _verify_png
from rendering.geometry.export_scene import export_scene
from rendering.update_city_overlays import update_city_overlays


def _compute_global_frame(cfg: dict) -> tuple[float, float, float, float]:
    """Compute exact global metric origin (cx, cy) and DEM elevation baseline (z_min, z_mean)."""
    core_bbox, _ = compute_bboxes(cfg)
    core_poly = gpd.GeoSeries([box(*core_bbox)], crs="EPSG:4326").to_crs(cfg["crs_metric"]).iloc[0]
    minx, miny, maxx, maxy = core_poly.bounds
    global_cx = (minx + maxx) / 2.0
    global_cy = (miny + maxy) / 2.0

    dem_path = resolve_path(cfg["outputs"]["dem"])
    with rasterio.open(dem_path) as dem_src:
        dem_arr = dem_src.read(1).astype(np.float64)
        nd = dem_src.nodata
        valid = np.isfinite(dem_arr) if nd is None else (np.isfinite(dem_arr) & (dem_arr != nd))
        z_min_m = float(dem_arr[valid].min()) if valid.any() else 0.0
        z_mean_rel = float(dem_arr[valid].mean() - z_min_m) if valid.any() else 10.0

    return global_cx, global_cy, z_min_m, z_mean_rel


def _cell_clip_bbox_metric(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    global_cx: float,
    global_cy: float,
    z_mean_rel: float,
    halo_m: float = 220.0,
) -> tuple[float, float, float, float]:
    """Compute rotated 45-deg ortho cell footprint in world metric CRS, padded by halo_m."""
    tile_span = world_span_m / grid_n
    dx_norm = (tx + 0.5) / grid_n - 0.5
    dy_norm = 0.5 - (ty + 0.5) / grid_n
    u_center = dx_norm * world_span_m
    v_center = dy_norm * world_span_m
    half = tile_span * 0.5
    inv_sqrt2 = 1.0 / math.sqrt(2.0)

    xs: list[float] = []
    ys: list[float] = []
    for u in (u_center - half, u_center + half):
        for v in (v_center - half, v_center + half):
            for z in (-30.0, z_mean_rel + 280.0):
                z_shift = (z_mean_rel - z) * inv_sqrt2
                xs.append(global_cx + u * inv_sqrt2 + v + z_shift)
                ys.append(global_cy - u * inv_sqrt2 + v + z_shift)

    return (
        min(xs) - halo_m,
        min(ys) - halo_m,
        max(xs) + halo_m,
        max(ys) + halo_m,
    )


def _project_from_basis(basis: dict, x_rel: float, y_rel: float, z_rel: float) -> tuple[float, float]:
    ox, oy = basis["origin_px"]
    dx_x, dx_y = basis["dx_per_m"]
    dy_x, dy_y = basis["dy_per_m"]
    dz_x, dz_y = basis["dz_per_m"]
    px = ox + dx_x * x_rel + dy_x * y_rel + dz_x * z_rel
    py = oy + dx_y * x_rel + dy_y * y_rel + dz_y * z_rel
    return round(px, 2), round(py, 2)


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
) -> None:
    """Assemble rendered cells into seamless master PNG, depth pass, and Leaflet z/x/y pyramid."""
    city_tiles_root = resolve_path(f"output/tiles/{city_id}")
    cells_dir = city_tiles_root / "_cells" / style
    full_px = grid_n * cell_px

    bg_fill = (203, 191, 169) if style == "ligne_claire" else (218, 210, 194)
    master = Image.new("RGB", (full_px, full_px), bg_fill)
    depth_master = Image.new("I;16", (grid_n * 256, grid_n * 256), 0)

    rendered_cells = 0
    affine_basis = None
    buildings_by_id: dict[str, dict] = {}
    agg_counts = {"buildings": 0, "building_parts": 0, "trees": 0}

    for ty in range(grid_n):
        for tx in range(grid_n):
            cell_png = cells_dir / f"cell_{tx}_{ty}.png"
            if _verify_png(cell_png):
                with Image.open(cell_png) as c_img:
                    master.paste(c_img.convert("RGB"), (tx * cell_px, ty * cell_px))
                rendered_cells += 1

            cd_png = cells_dir / f"cell_{tx}_{ty}_depth.png"
            if _verify_png(cd_png):
                with Image.open(cd_png) as d_img:
                    depth_master.paste(d_img, (tx * 256, ty * 256))

            log_p = cells_dir / f"cell_{tx}_{ty}_log.json"
            if log_p.exists():
                cdata = json.loads(log_p.read_text(encoding="utf-8"))
                if affine_basis is None and cdata.get("camera_projection"):
                    affine_basis = cdata["camera_projection"]
                for b in cdata.get("projected_buildings", []):
                    bid = str(b.get("id") or f"{b.get('name')}_{b.get('px')}_{b.get('py')}")
                    buildings_by_id.setdefault(bid, b)
                cnts = cdata.get("counts") or {}
                for k in agg_counts:
                    agg_counts[k] += int(cnts.get(k, 0))

    if rendered_cells == 0:
        raise RuntimeError(f"No valid rendered cell PNGs found in {cells_dir}")
    if affine_basis is None:
        raise RuntimeError(f"No valid cell log with camera_projection found in {cells_dir}")

    depth_dir = city_tiles_root / "_depth"
    depth_dir.mkdir(parents=True, exist_ok=True)
    depth_master.resize((1024, 1024), Image.Resampling.BILINEAR).save(depth_dir / "depth_full.png", format="PNG")

    previews_dir = resolve_path("output/previews")
    previews_dir.mkdir(parents=True, exist_ok=True)
    preview_full = previews_dir / f"{city_id}_{style}_full.png"
    master.resize((1536, 1536), Image.Resampling.LANCZOS).save(preview_full, format="PNG")

    cx_p = full_px // 2
    cy_p = full_px // 2
    detail_crop = master.crop((cx_p - 550, cy_p - 650, cx_p + 650, cy_p + 250))
    preview_detail = previews_dir / f"{city_id}_{style}_detail.png"
    detail_crop.save(preview_detail, format="PNG")

    minimap_path = city_tiles_root / "minimap.png"
    if style == "ligne_claire" or not minimap_path.exists():
        master.resize((512, 512), Image.Resampling.LANCZOS).save(minimap_path, format="PNG", optimize=True)

    max_zoom = int(math.log2(max(1, full_px // 256)))
    style_tiles_dir = city_tiles_root / style
    total_tiles = _slice_leaflet_pyramid(master, style_tiles_dir, max_zoom=max_zoom, tile_px=256)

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
        _prepare_landmarks_rel(curated_in, scene_stub, resolve_path(cfg["outputs"]["dem"]), curated_rel_path)
        for lm in json.loads(curated_rel_path.read_text(encoding="utf-8")):
            px, py = _project_from_basis(affine_basis, float(lm["x_rel"]), float(lm["y_rel"]), float(lm["z_rel"]))
            projected_landmarks.append({**lm, "px": px, "py": py})

    styles_path = city_tiles_root / "styles.json"
    style_labels = {
        "ligne_claire": ("Illustrated", "Hand-inked Ligne-Claire pictorial city map"),
        "cyber": ("Cyber", "Neon circuit metropolis"),
        "normal": ("Basic", "Plain architectural map without visual enhancements"),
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
        "tilePath": f"{style}/{{z}}/{{x}}/{{y}}.png",
    }
    order = ["ligne_claire", "cyber", "normal"]
    styles_manifest["styles"] = sorted(
        styles_by_id.values(),
        key=lambda s: order.index(s["id"]) if s["id"] in order else 99,
    )
    styles_path.write_text(json.dumps(styles_manifest, indent=2), encoding="utf-8")

    city_meta = {
        "city_id": city_id,
        "title": f"Tiny World: {cfg.get('city', city_id.title())}",
        "subtitle": cfg.get("description", ""),
        "canvas_px": full_px,
        "tile_px": 256,
        "max_zoom": max_zoom,
        "min_zoom": 0,
        "world_span_m": world_span_m,
        "crs_metric": cfg["crs_metric"],
        "origin_utm": [round(global_cx, 3), round(global_cy, 3)],
        "camera_orientation": "Up on screen is northeast (45° isometric looking from southwest)",
        "camera_projection": affine_basis,
        "counts": agg_counts,
        "cells_rendered": f"{rendered_cells}/{grid_n * grid_n}",
        "attribution": "Overture Maps (ODbL / CDLA Permissive 2.0) · USGS 3DEP (Public Domain)",
    }
    (city_tiles_root / "city_meta.json").write_text(json.dumps(city_meta, indent=2), encoding="utf-8")

    places_payload = {
        "landmarks": projected_landmarks,
        "buildings": list(buildings_by_id.values()),
    }
    (city_tiles_root / "places.json").write_text(json.dumps(places_payload, indent=2), encoding="utf-8")
    overlay_summary = update_city_overlays(cfg, city_tiles_root)

    print(f"\n=== Stitched Chunked Tile Pyramid ({city_id} / {style}) ===")
    print(f"Cells assembled: {rendered_cells}/{grid_n * grid_n} -> {full_px}x{full_px} px ({total_tiles} PNGs, z=0..{max_zoom})")
    print(f"Overlays:        {len(projected_landmarks)} landmarks + {overlay_summary['clean_buildings']} buildings + {overlay_summary['major_roads']} roads")


def main() -> None:
    parser = argparse.ArgumentParser(description="Chunked cell-by-cell city exporter, renderer, and stitcher")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", required=True, help="Target city folder under output/tiles/")
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--cells", nargs="*", default=[], help="Optional list of tx,ty cells (e.g. 1,1 2,1)")
    parser.add_argument("--resume", action="store_true", help="Skip cells whose verified PNG already exists")
    parser.add_argument("--no-stitch", action="store_true", help="Render cells only without rebuilding Leaflet tiles")
    parser.add_argument("--stitch-only", action="store_true", help="Skip rendering and stitch existing cells")
    parser.add_argument("--world-span", type=float, default=0.0)
    parser.add_argument("--grid-n", type=int, default=0)
    parser.add_argument("--cell-px", type=int, default=0)
    parser.add_argument("--halo-m", type=float, default=0.0)
    parser.add_argument("--samples", type=int, default=0)
    parser.add_argument("--workers", type=int, default=2, help="Concurrent cell workers (default: 2; clamped 1-3)")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()

    t_all = time.perf_counter()
    cfg = load_config(args.config)
    chunk_cfg = cfg.get("chunking", {})
    world_span_m = args.world_span or float(chunk_cfg.get("world_span_m", 2048.0))
    grid_n = args.grid_n or int(chunk_cfg.get("grid_n", 4))
    cell_px = args.cell_px or int(chunk_cfg.get("cell_px", 1024))
    halo_m = args.halo_m or float(chunk_cfg.get("cell_halo_m", 220.0))
    samples = args.samples or int(chunk_cfg.get("samples", 24))
    workers = max(1, min(3, int(args.workers)))

    global_cx, global_cy, z_min_m, z_mean_rel = _compute_global_frame(cfg)
    city_tiles_root = resolve_path(f"output/tiles/{args.city_id}")
    cells_dir = city_tiles_root / "_cells" / args.style
    cells_dir.mkdir(parents=True, exist_ok=True)

    if not args.stitch_only:
        if args.cells:
            target_cells = [(int(c.split(",")[0]), int(c.split(",")[1])) for c in args.cells]
        else:
            target_cells = [(tx, ty) for ty in range(grid_n) for tx in range(grid_n)]

        blender_script = resolve_path("rendering/blender/render_tiles.py")
        export_lock = threading.Lock()
        print_lock = threading.Lock()
        total_cells = len(target_cells)

        def _log(msg: str) -> None:
            with print_lock:
                print(msg, flush=True)

        def _run_single_cell(idx_c: int, tx: int, ty: int) -> None:
            cell_png = cells_dir / f"cell_{tx}_{ty}.png"
            cell_depth_png = cells_dir / f"cell_{tx}_{ty}_depth.png"
            cell_log = cells_dir / f"cell_{tx}_{ty}_log.json"
            if args.resume and _verify_png(cell_png) and cell_log.exists():
                _log(f"[{idx_c}/{total_cells}] Cell ({tx},{ty}) cached — skipping.")
                return

            t_cell = time.perf_counter()
            clip_bbox = _cell_clip_bbox_metric(
                tx, ty, grid_n, world_span_m, global_cx, global_cy, z_mean_rel, halo_m=halo_m
            )
            tmp_scene = cells_dir / f"tmp_scene_{tx}_{ty}.json"
            with export_lock:
                t_exp = time.perf_counter()
                export_scene(
                    cfg,
                    clip_bbox_metric=clip_bbox,
                    origin_override=(global_cx, global_cy),
                    z_min_override=z_min_m,
                    z_mean_override=z_mean_rel,
                    out_path_override=tmp_scene,
                )
                exp_s = time.perf_counter() - t_exp

            if cell_log.exists():
                cell_log.unlink()
            cmd = [
                "blender-launcher.exe",
                "--background",
                "--python",
                str(blender_script),
                "--",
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
                "--world-span",
                str(world_span_m),
                "--grid-n",
                str(grid_n),
                "--tile-px",
                str(cell_px),
                "--samples",
                str(samples),
                "--log-file",
                str(cell_log),
            ]
            _log(f"[{idx_c}/{total_cells}] Rendering cell ({tx},{ty}) [export={exp_s:.1f}s]...")
            subprocess.run(cmd, check=True)
            deadline = time.perf_counter() + args.timeout
            while not cell_log.exists():
                if time.perf_counter() > deadline:
                    raise TimeoutError(f"Timed out waiting for cell ({tx},{ty}) log: {cell_log}")
                time.sleep(0.5)

            res = json.loads(cell_log.read_text(encoding="utf-8"))
            if res.get("status") != "ok":
                raise RuntimeError(f"Cell ({tx},{ty}) render failed:\n{res.get('traceback') or res.get('error')}")
            if not _verify_png(cell_png):
                raise RuntimeError(f"Missing/invalid rendered cell PNG: {cell_png}")

            if tmp_scene.exists():
                tmp_scene.unlink()

            _log(
                f"  [CELL OK] ({tx},{ty}) -> render={res['timings_s']['tiles']}s | "
                f"depth={res['timings_s']['depth']}s | cell_wall={time.perf_counter() - t_cell:.1f}s"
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
        )

    print(f"Total chunked pipeline wall time: {time.perf_counter() - t_all:.1f}s")


if __name__ == "__main__":
    main()
