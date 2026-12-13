"""Export scene, render 4x4 Blender ortho tiles, stitch 4096px master, and slice z=0..4 Leaflet pyramid."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image
from pyproj import Transformer
import rasterio

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from rendering.geometry.export_scene import export_scene
from rendering.update_city_overlays import update_city_overlays

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _verify_png(path: Path) -> bool:
    if not path.exists():
        return False
    with path.open("rb") as fh:
        return fh.read(8) == PNG_MAGIC


def _prepare_landmarks_rel(
    landmarks_path: Path,
    scene_data: dict,
    dem_path: Path,
    out_path: Path,
) -> None:
    """Convert curated lon/lat landmarks to centered relative (x_rel, y_rel, z_rel)."""
    raw_lms = json.loads(landmarks_path.read_text(encoding="utf-8"))
    crs_metric = scene_data["crs_metric"]
    cx, cy = scene_data["origin_utm"]
    z_min_m = scene_data["z_min_m"]
    z_mean_rel = scene_data["z_mean_rel_m"]

    to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    with rasterio.open(dem_path) as dem_src:
        dem_arr = dem_src.read(1)
        dem_nodata = dem_src.nodata
        to_dem = Transformer.from_crs("EPSG:4326", str(dem_src.crs), always_xy=True)
        dem_inv = ~dem_src.transform
        h, w = dem_arr.shape

        prepared = []
        for lm in raw_lms:
            mx, my = to_metric.transform(lm["lon"], lm["lat"])
            dx, dy = to_dem.transform(lm["lon"], lm["lat"])
            col, row = dem_inv * (dx, dy)
            ci = min(w - 1, max(0, int(round(col))))
            ri = min(h - 1, max(0, int(round(row))))
            val = float(dem_arr[ri, ci])
            if dem_nodata is not None and val == dem_nodata:
                z_ground = z_mean_rel
            else:
                z_ground = val - z_min_m
            prepared.append(
                {
                    **lm,
                    "x_rel": round(float(mx - cx), 3),
                    "y_rel": round(float(my - cy), 3),
                    "z_rel": round(float(z_ground + float(lm.get("z_offset_m", 10.0))), 3),
                }
            )
    out_path.write_text(json.dumps(prepared, indent=2), encoding="utf-8")


def _slice_leaflet_pyramid(master: Image.Image, style_dir: Path, max_zoom: int = 4, tile_px: int = 256) -> int:
    """Slice a 4096x4096 square master PNG into standard Leaflet CRS.Simple z/x/y tiles."""
    if style_dir.exists():
        shutil.rmtree(style_dir)
    total_tiles = 0
    for z in range(max_zoom + 1):
        n = 2**z
        level_size = n * tile_px
        level_img = master if level_size == master.width else master.resize((level_size, level_size), Image.Resampling.LANCZOS)
        for x in range(n):
            x_dir = style_dir / str(z) / str(x)
            x_dir.mkdir(parents=True, exist_ok=True)
            for y in range(n):
                crop = level_img.crop((x * tile_px, y * tile_px, (x + 1) * tile_px, (y + 1) * tile_px))
                crop.save(x_dir / f"{y}.png", format="PNG", optimize=True)
                total_tiles += 1
    return total_tiles


def main() -> None:
    parser = argparse.ArgumentParser(description="Build multi-zoom isometric city tile pyramid")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", required=True, help="Web city identifier under output/tiles/")
    parser.add_argument("--style", default="normal")
    parser.add_argument("--world-span", type=float, default=2048.0)
    parser.add_argument("--grid-n", type=int, default=4)
    parser.add_argument("--tile-px", type=int, default=1024)
    parser.add_argument("--samples", type=int, default=24)
    parser.add_argument("--skip-export", action="store_true")
    parser.add_argument("--stitch-only", action="store_true")
    parser.add_argument("--timeout", type=int, default=2400)
    args = parser.parse_args()

    t_start = time.perf_counter()
    cfg = load_config(args.config)
    project_id = cfg["project_id"]
    scene_path = resolve_path(f"rendering/geometry/{project_id}_scene.json")

    if not args.stitch_only and (not args.skip_export or not scene_path.exists()):
        scene_path = export_scene(cfg)

    scene_data = json.loads(scene_path.read_text(encoding="utf-8"))

    # Prepare curated landmarks if present next to config
    cfg_dir = Path(cfg["_config_path"]).parent
    curated_in = cfg_dir / "landmarks.json"
    curated_rel_path = resolve_path(f"rendering/geometry/{project_id}_landmarks_rel.json")
    if not args.stitch_only and curated_in.exists():
        _prepare_landmarks_rel(curated_in, scene_data, resolve_path(cfg["outputs"]["dem"]), curated_rel_path)

    city_tiles_root = resolve_path(f"output/tiles/{args.city_id}")
    raw_dir = city_tiles_root / f"_raw_{args.style}"
    depth_dir = city_tiles_root / "_depth"
    depth_dir.mkdir(parents=True, exist_ok=True)
    depth_out = depth_dir / "depth_full.png"
    log_path = city_tiles_root / f"_{args.style}_tiles_log.json"
    if not args.stitch_only:
        if log_path.exists():
            log_path.unlink()

        blender_script = resolve_path("rendering/blender/render_tiles.py")
        cmd = [
            "blender-launcher.exe",
            "--background",
            "--python",
            str(blender_script),
            "--",
            "--scene",
            str(scene_path),
            "--style",
            args.style,
            "--raw-dir",
            str(raw_dir),
            "--depth-out",
            str(depth_out),
            "--world-span",
            str(args.world_span),
            "--grid-n",
            str(args.grid_n),
            "--tile-px",
            str(args.tile_px),
            "--samples",
            str(args.samples),
            "--log-file",
            str(log_path),
        ]
        if curated_rel_path.exists():
            cmd.extend(["--landmarks-in", str(curated_rel_path)])

        print(f"Launching Blender 5.3.1 4x4 tile render for '{args.city_id}' ({args.style})...")
        subprocess.run(cmd, check=True)
    else:
        print(f"Waiting to stitch existing Blender render for '{args.city_id}' ({args.style})...")

    deadline = time.perf_counter() + args.timeout
    while not log_path.exists():
        if time.perf_counter() > deadline:
            raise TimeoutError(f"Timed out waiting for Blender log: {log_path}")
        time.sleep(1.0)

    res = json.loads(log_path.read_text(encoding="utf-8"))
    if res.get("status") != "ok":
        raise RuntimeError(f"Blender tile render failed:\n{res.get('traceback') or res.get('error')}")

    # Stitch 4x4 1024x1024 tiles into 4096x4096 master canvas
    full_px = int(res["full_px"])
    master = Image.new("RGB", (full_px, full_px))
    for tf in res["tile_files"]:
        tp = Path(tf["path"])
        if not _verify_png(tp):
            raise RuntimeError(f"Missing/invalid rendered tile: {tp}")
        with Image.open(tp) as tile_img:
            master.paste(tile_img.convert("RGB"), (tf["tx"] * args.tile_px, tf["ty"] * args.tile_px))

    # Save previews & minimap
    previews_dir = resolve_path("output/previews")
    previews_dir.mkdir(parents=True, exist_ok=True)
    preview_full = previews_dir / f"{args.city_id}_{args.style}_full.png"
    master.resize((1536, 1536), Image.Resampling.LANCZOS).save(preview_full, format="PNG")

    # 1:1 native detail crop centered around map midpoint
    cx_p = full_px // 2
    cy_p = full_px // 2
    detail_crop = master.crop((cx_p - 550, cy_p - 650, cx_p + 650, cy_p + 250))
    preview_detail = previews_dir / f"{args.city_id}_{args.style}_detail.png"
    detail_crop.save(preview_detail, format="PNG")

    minimap_path = city_tiles_root / "minimap.png"
    master.resize((512, 512), Image.Resampling.LANCZOS).save(minimap_path, format="PNG", optimize=True)

    # Slice into z=0..4 (256x256) Leaflet CRS.Simple tile pyramid
    style_tiles_dir = city_tiles_root / args.style
    total_tiles = _slice_leaflet_pyramid(master, style_tiles_dir, max_zoom=4, tile_px=256)

    # Clean up intermediate raw tiles
    if raw_dir.exists():
        shutil.rmtree(raw_dir)

    # Write styles.json (preserve existing styles if updating)
    styles_path = city_tiles_root / "styles.json"
    style_labels = {
        "ligne_claire": ("Illustrated", "Hand-inked Ligne-Claire pictorial city map"),
        "cyber": ("Cyber", "Neon circuit metropolis"),
        "normal": ("Basic", "Plain architectural map without visual enhancements"),
    }
    label, desc = style_labels.get(args.style, (args.style.title(), ""))
    if styles_path.exists():
        styles_manifest = json.loads(styles_path.read_text(encoding="utf-8"))
    else:
        styles_manifest = {"defaultStyle": args.style, "styles": []}
    if args.style == "ligne_claire":
        styles_manifest["defaultStyle"] = "ligne_claire"
    styles_by_id = {s["id"]: s for s in styles_manifest.get("styles", [])}
    styles_by_id[args.style] = {
        "id": args.style,
        "label": label,
        "description": desc,
        "tilePath": f"{args.style}/{{z}}/{{x}}/{{y}}.png",
    }
    order = ["ligne_claire", "cyber", "normal"]
    styles_manifest["styles"] = sorted(
        styles_by_id.values(),
        key=lambda s: order.index(s["id"]) if s["id"] in order else 99,
    )
    styles_path.write_text(json.dumps(styles_manifest, indent=2), encoding="utf-8")

    # Write city_meta.json & places.json
    city_meta = {
        "city_id": args.city_id,
        "title": f"Tiny World: {args.city_id.title()}",
        "subtitle": cfg.get("description", ""),
        "canvas_px": full_px,
        "tile_px": 256,
        "max_zoom": 4,
        "min_zoom": 0,
        "world_span_m": args.world_span,
        "crs_metric": scene_data["crs_metric"],
        "origin_utm": scene_data["origin_utm"],
        "camera_orientation": "Up on screen is northeast (45° isometric looking from southwest)",
        "camera_projection": res["camera_projection"],
        "counts": res["counts"],
        "attribution": "Overture Maps (ODbL / CDLA Permissive 2.0) · USGS 3DEP (Public Domain)",
    }
    (city_tiles_root / "city_meta.json").write_text(json.dumps(city_meta, indent=2), encoding="utf-8")

    places_payload = {
        "landmarks": res["projected_landmarks"],
        "buildings": res["projected_buildings"],
    }
    (city_tiles_root / "places.json").write_text(json.dumps(places_payload, indent=2), encoding="utf-8")
    overlay_summary = update_city_overlays(cfg, city_tiles_root)

    tiles_bytes = sum(p.stat().st_size for p in style_tiles_dir.rglob("*.png"))
    print(f"\n=== City Tile Pyramid Built ({args.city_id} / {args.style}) ===")
    print(f"Tiles sliced:  {total_tiles} PNGs (z=0..4, {round(tiles_bytes / (1024 * 1024), 2)} MB)")
    print(
        f"Landmarks:     {len(res['projected_landmarks'])} curated + "
        f"{overlay_summary['clean_buildings']} named buildings + "
        f"{overlay_summary['major_roads']} major roads"
    )
    print(f"Timings:       blender_tiles={res['timings_s']['tiles']}s | depth={res['timings_s']['depth']}s | wall={time.perf_counter() - t_start:.1f}s")
    print(f"Preview full:  {preview_full}")
    print(f"Preview 1:1:   {preview_detail}")


if __name__ == "__main__":
    main()
