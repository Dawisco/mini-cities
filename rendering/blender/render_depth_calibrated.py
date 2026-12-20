"""Headless Blender 5.3.1 calibrated metric depth-pass renderer (street vehicles excluded)."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import traceback
from pathlib import Path

import bpy
from mathutils import Vector

RENDERER_DIR = Path(__file__).resolve().parent
REPO_ROOT = RENDERER_DIR.parent.parent
for _p in (RENDERER_DIR, REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from render_city import (
    DEPTH_MAX_M,
    DEPTH_MIN_M,
    _clear_scene,
    _load_style_module,
    _render_depth_pass,
    build_full_scene,
)
from rendering.common.camera import (
    ISO_CLIP_END_M,
    ISO_CLIP_START_M,
    ISO_STANDOFF_DIST_M,
    ISO_STANDOFF_XY_M,
    ISO_STANDOFF_Z_M,
    cell_camera_location_xyz,
    cell_uv_center_m,
)


def _parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Mini Cities calibrated metric depth renderer")
    parser.add_argument("--scene", required=True)
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--out", required=True, help="Output 16-bit calibrated depth PNG path")
    parser.add_argument("--world-span", type=float, default=2048.0)
    parser.add_argument("--grid-n", type=int, default=4)
    parser.add_argument("--single-cell", default="", help="Optional tx,ty single cell coordinates")
    parser.add_argument("--res", type=int, default=1024, help="Square depth resolution in pixels")
    parser.add_argument("--d-min", type=float, default=DEPTH_MIN_M)
    parser.add_argument("--d-max", type=float, default=DEPTH_MAX_M)
    parser.add_argument("--log-file", required=True)
    return parser.parse_args(argv)


def main() -> None:
    args = _parse_args()
    log_path = Path(args.log_file).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_log = log_path.with_suffix(".tmp")

    t0 = time.perf_counter()
    try:
        scene_path = Path(args.scene).resolve()
        repo_root = RENDERER_DIR.parent.parent
        scene_data = json.loads(scene_path.read_text(encoding="utf-8"))

        _clear_scene()
        scene = bpy.context.scene
        style_mod = _load_style_module(repo_root, args.style)
        built = build_full_scene(scene_data, style_mod, scene, include_street_life=False)
        scene.eevee.taa_render_samples = 1

        cam_data = bpy.data.cameras.new("IsoDepthCam")
        cam_data.type = "ORTHO"
        cam_data.clip_start = ISO_CLIP_START_M
        cam_data.clip_end = ISO_CLIP_END_M
        cam_data.ortho_scale = float(args.world_span)

        cam_obj = bpy.data.objects.new("IsoDepthCam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj

        z_mean_rel = float(scene_data.get("z_mean_rel_m", 10.0))
        target = Vector((0.0, 0.0, z_mean_rel))
        cam_pos_center = target + Vector((-ISO_STANDOFF_XY_M, -ISO_STANDOFF_XY_M, ISO_STANDOFF_Z_M))
        cam_obj.location = cam_pos_center
        cam_obj.rotation_euler = (target - cam_pos_center).to_track_quat("-Z", "Y").to_euler()

        scene.render.pixel_aspect_x = 1.0
        scene.render.pixel_aspect_y = 1.0
        bpy.context.view_layer.update()

        render_span = float(args.world_span)
        depth_mode = "global"
        cell_v_offset_m = 0.0
        if args.single_cell:
            tx_s, ty_s = args.single_cell.split(",")
            tx, ty = int(tx_s), int(ty_s)
            cam_obj.location = Vector(
                cell_camera_location_xyz(tx, ty, args.grid_n, args.world_span, z_mean_rel)
            )
            render_span = args.world_span / args.grid_n
            depth_mode = "cell_local"
            _, cell_v_offset_m = cell_uv_center_m(tx, ty, args.grid_n, args.world_span)
        else:
            cam_data.clip_end = max(ISO_CLIP_END_M, ISO_STANDOFF_DIST_M + float(args.world_span))

        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        t_ren = time.perf_counter()
        _render_depth_pass(
            scene,
            cam_obj,
            full_scale=render_span,
            res_w=int(args.res),
            res_h=int(args.res),
            out_path=out_path,
            d_min=float(args.d_min),
            d_max=float(args.d_max),
        )
        ren_s = round(time.perf_counter() - t_ren, 2)

        payload = {
            "status": "ok",
            "out": str(out_path),
            "res": int(args.res),
            "d_min_m": float(args.d_min),
            "d_max_m": float(args.d_max),
            "render_span_m": float(render_span),
            "depth_mode": depth_mode,
            "camera_standoff_m": ISO_STANDOFF_DIST_M,
            "cell_v_offset_m": round(cell_v_offset_m, 4),
            "cell_camera_location": [round(float(c), 3) for c in cam_obj.location],
            "counts": built["counts"],
            "timings_s": {"render_depth": ren_s, "total": round(time.perf_counter() - t0, 2)},
        }
        tmp_log.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp_log.replace(log_path)
    except Exception as exc:
        err_payload = {
            "status": "error",
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
        tmp_log.write_text(json.dumps(err_payload, indent=2), encoding="utf-8")
        tmp_log.replace(log_path)
        raise


if __name__ == "__main__":
    main()
