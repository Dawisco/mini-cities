"""Headless Blender 5.3.1 isometric scene builder and renderer."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import shutil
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

from mesh_airfield import build_airfield_surfaces
from mesh_buildings import _build_buildings
from mesh_props import (
    _build_cemetery_features,
    _build_special_landmarks,
    _build_street_life,
    _build_trees,
)
from mesh_sports import build_sports_surfaces
from mesh_terrain import _build_batched_polys, _build_networks, _build_terrain, _build_tris_mesh
from rendering.common.camera import (
    DEPTH_MAX_M,
    DEPTH_MIN_M,
    ISO_CLIP_END_M,
    ISO_CLIP_START_M,
    ISO_STANDOFF_XY_M,
)


def _parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Mini Cities Blender isometric renderer")
    parser.add_argument("--scene", required=True)
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--res", default="1920x1440")
    parser.add_argument("--closeup-res", default="1600x1200")
    parser.add_argument("--closeup-scale", type=float, default=380.0)
    parser.add_argument("--save-blend", default="")
    parser.add_argument("--export-depth", action="store_true")
    parser.add_argument("--depth-dir", default="")
    parser.add_argument("--log-file", required=True)
    return parser.parse_args(argv)


def _load_style_module(repo_root: Path, style_id: str):
    preset_path = repo_root / "rendering" / "styles" / style_id / "preset.py"
    if not preset_path.exists():
        raise FileNotFoundError(f"Style preset not found: {preset_path}")
    spec = importlib.util.spec_from_file_location(f"minicities_style_{style_id}", preset_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)




def _setup_locked_ortho_camera(scene: bpy.types.Scene, scene_data: dict) -> tuple[bpy.types.Object, float]:
    """Create the locked 45-degree isometric orthographic camera."""
    cam_data = bpy.data.cameras.new(name="IsoCamera")
    cam_data.type = "ORTHO"
    core_w, core_h = scene_data["core_size_m"]
    full_scale = max(core_w, core_h) * 0.96
    standoff_xy = ISO_STANDOFF_XY_M if full_scale <= 4000.0 else max(ISO_STANDOFF_XY_M, full_scale * 0.75)
    cam_data.clip_start = ISO_CLIP_START_M
    cam_data.clip_end = max(ISO_CLIP_END_M, standoff_xy * 2.0 + full_scale * 1.5)
    cam_data.ortho_scale = full_scale

    cam_obj = bpy.data.objects.new("IsoCamera", cam_data)
    scene.collection.objects.link(cam_obj)
    scene.camera = cam_obj

    target = Vector((0.0, 0.0, float(scene_data.get("z_mean_rel_m", 10.0))))
    # Southwest -> Northeast 45 deg azimuth, 45 deg elevation
    cam_pos = target + Vector((-standoff_xy, -standoff_xy, math.hypot(standoff_xy, standoff_xy)))
    cam_obj.location = cam_pos
    cam_obj.rotation_euler = (target - cam_pos).to_track_quat("-Z", "Y").to_euler()
    return cam_obj, full_scale



def _render_depth_pass(
    scene: bpy.types.Scene,
    cam_obj: bpy.types.Object,
    full_scale: float,
    res_w: int,
    res_h: int,
    out_path: Path,
    d_min: float | None = None,
    d_max: float | None = None,
) -> None:
    """Export a 16-bit depth pass (normalized or fixed metric range) via Blender 5.3.1 compositor."""
    cam_obj.data.ortho_scale = full_scale
    scene.render.resolution_x = res_w
    scene.render.resolution_y = res_h
    scene.render.use_freestyle = False
    scene.view_settings.exposure = 0.0

    vl = bpy.context.view_layer
    vl.use_pass_z = True

    scene.use_nodes = True
    if d_min is not None and d_max is not None:
        # Keep display_device as sRGB (Blender 5.3.1 removed "None"); Raw/None writes strictly linear 16-bit depth.
        scene.view_settings.view_transform = "Raw"
        scene.view_settings.look = "None"
        ng_name = f"DepthCompCal_{int(d_min)}_{int(d_max)}"
        ng = bpy.data.node_groups.get(ng_name)
        if ng is None:
            ng = bpy.data.node_groups.new(ng_name, "CompositorNodeTree")
            ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
            rl = ng.nodes.new("CompositorNodeRLayers")
            mr = ng.nodes.new("ShaderNodeMapRange")
            mr.clamp = True
            mr.interpolation_type = "LINEAR"
            mr.data_type = "FLOAT"
            mr.inputs["From Min"].default_value = float(d_min)
            mr.inputs["From Max"].default_value = float(d_max)
            mr.inputs["To Min"].default_value = 0.0
            mr.inputs["To Max"].default_value = 1.0
            out = ng.nodes.new("NodeGroupOutput")
            ng.links.new(rl.outputs["Depth"], mr.inputs["Value"])
            ng.links.new(mr.outputs["Result"], out.inputs["Image"])
    else:
        scene.view_settings.view_transform = "Standard"
        ng = bpy.data.node_groups.get("DepthComp")
        if ng is None:
            ng = bpy.data.node_groups.new("DepthComp", "CompositorNodeTree")
            ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
            rl = ng.nodes.new("CompositorNodeRLayers")
            norm = ng.nodes.new("CompositorNodeNormalize")
            out = ng.nodes.new("NodeGroupOutput")
            ng.links.new(rl.outputs["Depth"], norm.inputs["Value"])
            ng.links.new(norm.outputs["Value"], out.inputs["Image"])
    scene.compositing_node_group = ng

    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "BW"
    scene.render.image_settings.color_depth = "16"
    scene.render.filepath = str(out_path)
    bpy.ops.render.render(write_still=True)


def _build_glb_landmarks(
    special_landmarks: list[dict],
    style_mod,
    repo_root: Path,
    ink_collection: bpy.types.Collection | None = None,
) -> int:
    """Import Tier 3 drop-in .glb landmark models, apply cel shading, and tag with ink outlines."""
    glb_items = [lm for lm in special_landmarks if lm.get("type") == "glb_model" and lm.get("model_file")]
    if not glb_items:
        return 0
    convert_fn = getattr(style_mod, "convert_imported_materials_to_cel", None)
    target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
    loaded = 0
    for lm in glb_items:
        rel_path = Path(str(lm["model_file"]))
        glb_path = rel_path if rel_path.is_absolute() else (repo_root / rel_path)
        if not glb_path.exists():
            print(f"[warn] Missing GLB landmark model: {glb_path}", flush=True)
            continue
        before = set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=str(glb_path))
        new_objs = [o for o in bpy.data.objects if o not in before]
        if not new_objs:
            continue
        if callable(convert_fn):
            convert_fn(new_objs)
        x = float(lm.get("x", 0.0))
        y = float(lm.get("y", 0.0))
        z = float(lm.get("z_base", 0.0)) + float(lm.get("z_offset_m", 0.0))
        rot_z = math.radians(float(lm.get("rotation_deg", 0.0)))
        sc = float(lm.get("scale", 1.0))
        roots = [o for o in new_objs if o.parent not in new_objs]
        for r_obj in roots:
            r_obj.location = (x, y, z)
            r_obj.rotation_euler = (0.0, 0.0, rot_z)
            r_obj.scale = (sc, sc, sc)
        for o in new_objs:
            if o.type == "MESH":
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                target_coll.objects.link(o)
        loaded += 1
    return loaded


def build_full_scene(
    scene_data: dict,
    style_mod,
    scene: bpy.types.Scene,
    include_street_life: bool = True,
    ink_trees_override: bool | None = None,
    repo_root: Path | None = None,
) -> dict:
    """Populate a clean Blender scene with terrain, networks, buildings, landmarks, and trees."""
    opts = getattr(style_mod, "STYLE_OPTIONS", {})
    ink_trees = bool(opts.get("ink_trees_and_props")) if ink_trees_override is None else bool(ink_trees_override)
    mats = style_mod.create_materials(tree_rim_ink=not ink_trees)
    ink_coll = bpy.data.collections.new("Ink_Outline")
    scene.collection.children.link(ink_coll)
    style_mod.setup_lighting_and_render(scene, ink_collection=ink_coll)

    ground_mat = mats.get("sand", mats["ground"]) if scene_data.get("biome") == "coastal" else mats["ground"]
    _build_terrain(scene_data["terrain_grid"], ground_mat)
    _build_batched_polys("Parks", scene_data.get("parks", []), scene_data["terrain_grid"], 0.16, mats["park"])
    _build_batched_polys("Preserves", scene_data.get("preserves", []), scene_data["terrain_grid"], 0.15, mats.get("preserve", mats["park"]))
    _build_batched_polys("Cemeteries", scene_data.get("cemeteries", []), scene_data["terrain_grid"], 0.17, mats.get("cemetery_lawn", mats.get("preserve", mats["park"])))
    sports_tri_cnt = build_sports_surfaces(scene_data, mats)
    _build_batched_polys("Plazas", scene_data.get("plazas", []), scene_data["terrain_grid"], 0.40, mats.get("plaza", mats["sidewalk"]))
    _build_batched_polys("Water", scene_data.get("water", []), scene_data["terrain_grid"], 0.45, mats["water"])
    airfield_tri_cnt = build_airfield_surfaces(scene_data, mats)
    _build_tris_mesh("Parking_Lots", scene_data.get("parking_lots_tris", []), 0.50, mats.get("parking_lot", mats["road_local"]))
    _build_networks(scene_data, mats, ink_collection=ink_coll)
    b_cnt, bp_cnt = _build_buildings(
        scene_data,
        mats,
        ink_collection=ink_coll,
        add_rooftop_life=bool(opts.get("add_rooftop_life", False)),
        bevel_buildings=float(opts.get("bevel_buildings", 0.0)),
        add_pictorial_trim=bool(opts.get("add_pictorial_trim", False)),
        diversify_roofs=bool(opts.get("diversify_roofs", False)),
        style_mod=style_mod,
    )
    _build_special_landmarks(scene_data.get("special_landmarks", []), mats, ink_collection=ink_coll)
    _build_glb_landmarks(
        scene_data.get("special_landmarks", []),
        style_mod,
        repo_root or REPO_ROOT,
        ink_collection=ink_coll,
    )
    _build_cemetery_features(
        scene_data.get("cemetery_markers", []),
        scene_data.get("cemetery_mausoleums", []),
        mats,
        ink_collection=ink_coll,
    )

    prop_ink_coll = ink_coll if ink_trees else None
    street_life_coll = bpy.data.collections.new("Street_Life")
    scene.collection.children.link(street_life_coll)
    if include_street_life and opts.get("add_street_life"):
        _build_street_life(
            scene_data,
            mats,
            ink_collection=prop_ink_coll,
            street_life_collection=street_life_coll,
            include_baked_street_vehicles=bool(opts.get("add_baked_street_vehicles", False)),
        )

    tree_cnt = _build_trees(
        scene_data.get("trees", []),
        mats,
        tree_style=str(opts.get("tree_style", "icosphere")),
        ink_collection=prop_ink_coll,
        biome=str(scene_data.get("biome", "temperate")),
    )
    return {
        "ink_collection": ink_coll,
        "street_life_collection": street_life_coll,
        "counts": {"buildings": b_cnt, "building_parts": bp_cnt, "trees": tree_cnt, "sports_tris": sports_tri_cnt, "airfield_tris": airfield_tri_cnt},
    }


def main() -> None:
    args = _parse_args()
    log_path = Path(args.log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_log = log_path.with_suffix(".tmp")

    t0 = time.perf_counter()
    try:
        scene_path = Path(args.scene).resolve()
        repo_root = scene_path.parent.parent.parent
        out_dir = Path(args.out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)

        scene_data = json.loads(scene_path.read_text(encoding="utf-8"))
        _clear_scene()
        scene = bpy.context.scene

        style_mod = _load_style_module(repo_root, args.style)
        built = build_full_scene(scene_data, style_mod, scene, repo_root=repo_root)
        b_cnt = built["counts"]["buildings"]
        bp_cnt = built["counts"]["building_parts"]
        tree_cnt = built["counts"]["trees"]
        sports_tri_cnt = built["counts"]["sports_tris"]
        airfield_tri_cnt = built["counts"]["airfield_tris"]
        cam_obj, full_scale = _setup_locked_ortho_camera(scene, scene_data)

        if args.save_blend:
            blend_path = Path(args.save_blend).resolve()
            blend_path.parent.mkdir(parents=True, exist_ok=True)
            bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

        res_w, res_h = (int(x) for x in args.res.lower().split("x"))
        c_w, c_h = (int(x) for x in args.closeup_res.lower().split("x"))

        # 1. Full pilot render
        full_png = out_dir / f"{args.prefix}_{args.style}.png"
        scene.render.resolution_x = res_w
        scene.render.resolution_y = res_h
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "8"
        scene.render.filepath = str(full_png)
        t_r1 = time.perf_counter()
        bpy.ops.render.render(write_still=True)
        r1_s = round(time.perf_counter() - t_r1, 2)

        # 2. Architectural closeup render (same locked angle, zoomed onto central city block)
        closeup_png = out_dir / f"{args.prefix}_{args.style}_closeup.png"
        cam_obj.data.ortho_scale = args.closeup_scale
        scene.render.resolution_x = c_w
        scene.render.resolution_y = c_h
        scene.render.filepath = str(closeup_png)
        t_r2 = time.perf_counter()
        bpy.ops.render.render(write_still=True)
        r2_s = round(time.perf_counter() - t_r2, 2)

        # 3. Optional shared depth passes (full + closeup)
        depth_png = None
        closeup_depth_png = None
        depth_tile_copy = None
        r_depth_s = None
        if args.export_depth:
            depth_png = out_dir / f"{args.prefix}_depth.png"
            closeup_depth_png = out_dir / f"{args.prefix}_closeup_depth.png"
            t_rd = time.perf_counter()
            _render_depth_pass(scene, cam_obj, full_scale, res_w, res_h, depth_png)
            _render_depth_pass(scene, cam_obj, args.closeup_scale, c_w, c_h, closeup_depth_png)
            r_depth_s = round(time.perf_counter() - t_rd, 2)
            if args.depth_dir:
                d_dir = Path(args.depth_dir).resolve()
                d_dir.mkdir(parents=True, exist_ok=True)
                depth_tile_copy = d_dir / f"{args.prefix}_depth.png"
                shutil.copy2(depth_png, depth_tile_copy)

        payload = {
            "status": "ok",
            "blender_version": bpy.app.version_string,
            "engine": scene.render.engine,
            "style": args.style,
            "counts": {"buildings": b_cnt, "building_parts": bp_cnt, "trees": tree_cnt, "sports_tris": sports_tri_cnt, "airfield_tris": airfield_tri_cnt},
            "camera": {
                "type": "ORTHO",
                "full_ortho_scale": round(full_scale, 2),
                "closeup_ortho_scale": round(args.closeup_scale, 2),
                "location": [round(float(v), 2) for v in cam_obj.location],
            },
            "outputs": {
                "full_png": str(full_png),
                "closeup_png": str(closeup_png),
                "depth_png": str(depth_png) if depth_png else None,
                "closeup_depth_png": str(closeup_depth_png) if closeup_depth_png else None,
                "depth_tile_copy": str(depth_tile_copy) if depth_tile_copy else None,
            },
            "timings_s": {
                "total": round(time.perf_counter() - t0, 2),
                "render_full": r1_s,
                "render_closeup": r2_s,
                "render_depth": r_depth_s,
            },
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
