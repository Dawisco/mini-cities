"""Headless Blender 5.3.1 multi-tile orthographic renderer + camera coordinate projector."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import traceback
from pathlib import Path

import bpy
from bpy_extras.object_utils import world_to_camera_view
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
    parser = argparse.ArgumentParser(description="Mini Cities multi-tile orthographic renderer")
    parser.add_argument("--scene", required=True)
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--raw-dir", default="")
    parser.add_argument("--depth-out", default="")
    parser.add_argument("--single-cell", default="", help="Optional tx,ty single cell coordinates")
    parser.add_argument("--cell-out", default="")
    parser.add_argument("--cell-depth-out", default="")
    parser.add_argument("--cell-cal-depth-out", default="", help="Optional uint16 calibrated metric depth PNG (street life hidden)")
    parser.add_argument("--cal-depth-res", type=int, default=256, help="Square resolution for --cell-cal-depth-out")
    parser.add_argument("--landmarks-in", default="")
    parser.add_argument("--world-span", type=float, default=2048.0)
    parser.add_argument("--grid-n", type=int, default=4)
    parser.add_argument("--tile-px", type=int, default=1024)
    parser.add_argument("--samples", type=int, default=24)
    parser.add_argument("--no-ink-trees", action="store_true", help="Exclude trees/props from Freestyle and use GPU rim/AO shading")
    parser.add_argument("--log-file", required=True)
    return parser.parse_args(argv)


def main() -> None:
    args = _parse_args()
    log_path = Path(args.log_file)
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
        built = build_full_scene(
            scene_data,
            style_mod,
            scene,
            ink_trees_override=(False if args.no_ink_trees else None),
            repo_root=repo_root,
        )
        scene.eevee.taa_render_samples = args.samples

        # Set up locked 45-deg isometric orthographic camera centered at global scene origin
        cam_data = bpy.data.cameras.new("IsoTileCam")
        cam_data.type = "ORTHO"
        cam_data.clip_start = ISO_CLIP_START_M
        cam_data.clip_end = ISO_CLIP_END_M
        cam_data.ortho_scale = args.world_span

        cam_obj = bpy.data.objects.new("IsoTileCam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj

        z_mean_rel = float(scene_data.get("z_mean_rel_m", 10.0))
        target = Vector((0.0, 0.0, z_mean_rel))
        cam_pos_center = target + Vector((-ISO_STANDOFF_XY_M, -ISO_STANDOFF_XY_M, ISO_STANDOFF_Z_M))
        cam_obj.location = cam_pos_center
        cam_obj.rotation_euler = (target - cam_pos_center).to_track_quat("-Z", "Y").to_euler()

        # Full square aspect for exact world_to_camera_view projection
        full_px = args.grid_n * args.tile_px
        scene.render.resolution_x = full_px
        scene.render.resolution_y = full_px
        scene.render.pixel_aspect_x = 1.0
        scene.render.pixel_aspect_y = 1.0
        bpy.context.view_layer.update()

        def _project_pt(x: float, y: float, z: float) -> tuple[float, float]:
            ndc = world_to_camera_view(scene, cam_obj, Vector((x, y, z)))
            return round(float(ndc.x) * full_px, 2), round((1.0 - float(ndc.y)) * full_px, 2)

        # Export exact linear projection basis (x_rel, y_rel, z_rel) -> (px, py) on full_px canvas
        p0 = _project_pt(0.0, 0.0, 0.0)
        px_u = _project_pt(100.0, 0.0, 0.0)
        py_u = _project_pt(0.0, 100.0, 0.0)
        pz_u = _project_pt(0.0, 0.0, 100.0)
        affine_basis = {
            "origin_px": [p0[0], p0[1]],
            "dx_per_m": [round((px_u[0] - p0[0]) / 100.0, 6), round((px_u[1] - p0[1]) / 100.0, 6)],
            "dy_per_m": [round((py_u[0] - p0[0]) / 100.0, 6), round((py_u[1] - p0[1]) / 100.0, 6)],
            "dz_per_m": [round((pz_u[0] - p0[0]) / 100.0, 6), round((pz_u[1] - p0[1]) / 100.0, 6)],
        }

        projected_landmarks: list[dict] = []
        if args.landmarks_in and Path(args.landmarks_in).exists():
            lm_in = json.loads(Path(args.landmarks_in).read_text(encoding="utf-8"))
            for lm in lm_in:
                px, py = _project_pt(float(lm["x_rel"]), float(lm["y_rel"]), float(lm["z_rel"]))
                projected_landmarks.append({**lm, "px": px, "py": py})

        projected_buildings: list[dict] = []
        for b in scene_data.get("named_buildings", []):
            px, py = _project_pt(float(b["x"]), float(b["y"]), float(b["z_anchor"]))
            if 0.0 <= px <= full_px and 0.0 <= py <= full_px:
                projected_buildings.append({**b, "px": px, "py": py})

        tile_span = args.world_span / args.grid_n
        cam_data.ortho_scale = tile_span

        scene.render.resolution_x = args.tile_px
        scene.render.resolution_y = args.tile_px
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "8"

        tile_files: list[dict] = []
        depth_s = None
        cal_depth_s = None
        cell_v_offset_m: float | None = None
        cell_cam_loc: list[float] | None = None
        t_tiles = time.perf_counter()

        if args.single_cell:
            tx_s, ty_s = args.single_cell.split(",")
            tx, ty = int(tx_s), int(ty_s)
            cam_obj.location = Vector(
                cell_camera_location_xyz(tx, ty, args.grid_n, args.world_span, z_mean_rel)
            )
            _, cell_v_offset_m = cell_uv_center_m(tx, ty, args.grid_n, args.world_span)
            cell_cam_loc = [round(float(c), 3) for c in cam_obj.location]
            cell_path = Path(args.cell_out).resolve()
            cell_path.parent.mkdir(parents=True, exist_ok=True)
            scene.render.filepath = str(cell_path)
            bpy.ops.render.render(write_still=True)
            tiles_s = round(time.perf_counter() - t_tiles, 2)
            tile_files.append({"tx": tx, "ty": ty, "path": str(cell_path)})

            if args.cell_depth_out:
                cd_path = Path(args.cell_depth_out).resolve()
                cd_path.parent.mkdir(parents=True, exist_ok=True)
                t_d = time.perf_counter()
                _render_depth_pass(
                    scene,
                    cam_obj,
                    full_scale=tile_span,
                    res_w=256,
                    res_h=256,
                    out_path=cd_path,
                )
                depth_s = round(time.perf_counter() - t_d, 2)

            if args.cell_cal_depth_out:
                cal_path = Path(args.cell_cal_depth_out).resolve()
                cal_path.parent.mkdir(parents=True, exist_ok=True)
                sl_coll = built.get("street_life_collection")
                hidden_objs = list(sl_coll.objects) if sl_coll is not None else []
                t_cd = time.perf_counter()
                try:
                    for obj in hidden_objs:
                        obj.hide_render = True
                    scene.eevee.taa_render_samples = 1
                    _render_depth_pass(
                        scene,
                        cam_obj,
                        full_scale=tile_span,
                        res_w=int(args.cal_depth_res),
                        res_h=int(args.cal_depth_res),
                        out_path=cal_path,
                        d_min=DEPTH_MIN_M,
                        d_max=DEPTH_MAX_M,
                    )
                finally:
                    for obj in hidden_objs:
                        obj.hide_render = False
                    scene.eevee.taa_render_samples = args.samples
                cal_depth_s = round(time.perf_counter() - t_cd, 2)
        else:
            raw_dir = Path(args.raw_dir).resolve()
            raw_dir.mkdir(parents=True, exist_ok=True)
            for ty in range(args.grid_n):
                for tx in range(args.grid_n):
                    cam_obj.location = Vector(
                        cell_camera_location_xyz(tx, ty, args.grid_n, args.world_span, z_mean_rel)
                    )
                    tile_path = raw_dir / f"tile_{tx}_{ty}.png"
                    scene.render.filepath = str(tile_path)
                    bpy.ops.render.render(write_still=True)
                    tile_files.append({"tx": tx, "ty": ty, "path": str(tile_path)})
            tiles_s = round(time.perf_counter() - t_tiles, 2)

            if args.depth_out:
                cam_data.clip_end = max(ISO_CLIP_END_M, ISO_STANDOFF_DIST_M + args.world_span)
                cam_obj.location = cam_pos_center
                t_d = time.perf_counter()
                _render_depth_pass(
                    scene,
                    cam_obj,
                    full_scale=args.world_span,
                    res_w=1024,
                    res_h=1024,
                    out_path=Path(args.depth_out).resolve(),
                )
                depth_s = round(time.perf_counter() - t_d, 2)

        payload = {
            "status": "ok",
            "blender_version": bpy.app.version_string,
            "engine": scene.render.engine,
            "style": args.style,
            "ink_trees": (not args.no_ink_trees),
            "full_px": full_px,
            "world_span_m": args.world_span,
            "grid_n": args.grid_n,
            "tile_px": args.tile_px,
            "camera_standoff_m": ISO_STANDOFF_DIST_M,
            "counts": built["counts"],
            "tile_files": tile_files,
            "depth_out": args.cell_depth_out or args.depth_out or None,
            "cal_depth_out": args.cell_cal_depth_out or None,
            "cal_depth_res": int(args.cal_depth_res) if args.cell_cal_depth_out else None,
            "cal_depth_min_m": DEPTH_MIN_M if args.cell_cal_depth_out else None,
            "cal_depth_max_m": DEPTH_MAX_M if args.cell_cal_depth_out else None,
            "camera_projection": affine_basis,
            "projected_landmarks": projected_landmarks,
            "projected_buildings": projected_buildings,
            "timings_s": {
                "total": round(time.perf_counter() - t0, 2),
                "tiles": tiles_s,
                "depth": depth_s,
                "cal_depth": cal_depth_s,
            },
        }
        if cell_v_offset_m is not None:
            payload["cell_v_offset_m"] = round(cell_v_offset_m, 4)
            payload["cell_camera_location"] = cell_cam_loc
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
