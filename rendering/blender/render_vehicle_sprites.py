"""Headless Blender 5.3.1 renderer for 16-angle Ligne-Claire vehicle sprite cells."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import traceback
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector

RENDERER_DIR = Path(__file__).resolve().parent
REPO_ROOT = RENDERER_DIR.parent.parent
for _p in (RENDERER_DIR, REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from render_city import _clear_scene, _load_style_module
from rendering.common.camera import (
    ISO_CLIP_END_M,
    ISO_CLIP_START_M,
    ISO_STANDOFF_XY_M,
    ISO_STANDOFF_Z_M,
)


def _parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Render 16-angle vehicle sprites in Ligne-Claire style")
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--frames-dir", required=True)
    parser.add_argument("--cell-px", type=int, default=48)
    parser.add_argument("--angles", type=int, default=16)
    parser.add_argument("--ortho-scale", type=float, default=17.5)
    parser.add_argument("--samples", type=int, default=16)
    parser.add_argument("--log-file", required=True)
    return parser.parse_args(argv)


def _make_shadow_mat() -> bpy.types.Material:
    mat = bpy.data.materials.new("Vehicle_SoftShadow")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    mix = nt.nodes.new("ShaderNodeMixShader")
    mix.inputs["Fac"].default_value = 0.28
    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    dark = nt.nodes.new("ShaderNodeBsdfPrincipled")
    dark.inputs["Base Color"].default_value = (0.04, 0.045, 0.075, 1.0)
    dark.inputs["Roughness"].default_value = 1.0
    nt.links.new(transp.outputs["BSDF"], mix.inputs[1])
    nt.links.new(dark.outputs["BSDF"], mix.inputs[2])
    nt.links.new(mix.outputs["Shader"], out.inputs["Surface"])
    return mat


def _make_flat_mat(name: str, rgba: tuple[float, float, float, float]) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = 0.35
    return mat


def _add_box(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    z_bot: float,
    w: float,
    d: float,
    h: float,
    mat_idx: int,
) -> None:
    m = Matrix.Translation((cx, cy, z_bot + h * 0.5)) @ Matrix.Diagonal((w, d, h, 1.0))
    res = bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    for f in {f for v in res["verts"] for f in v.link_faces}:
        f.material_index = mat_idx


def _make_shadow_oval(
    name: str,
    rx: float,
    ry: float,
    shadow_mat: bpy.types.Material,
    scene: bpy.types.Scene,
) -> bpy.types.Object:
    bm = bmesh.new()
    m = Matrix.Translation((0.0, 0.0, 0.02)) @ Matrix.Diagonal((rx, ry, 1.0, 1.0))
    bmesh.ops.create_circle(bm, cap_ends=True, cap_tris=False, segments=20, radius=1.0, matrix=m)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(shadow_mat)
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    if hasattr(obj, "visible_shadow"):
        obj.visible_shadow = False
    return obj


def _build_car_object(
    name: str,
    body_mat: bpy.types.Material,
    cabin_mat: bpy.types.Material,
    wheel_mat: bpy.types.Material,
    ink_coll: bpy.types.Collection,
) -> bpy.types.Object:
    bm = bmesh.new()
    # Slightly offset cabin back so +X reads clearly as the front hood
    _add_box(bm, 0.0, 0.0, 0.16, 4.2, 2.0, 0.98, mat_idx=0)
    _add_box(bm, -0.22, 0.0, 1.14, 2.15, 1.72, 0.72, mat_idx=1)
    for wx in (-1.28, 1.28):
        for wy in (-0.96, 0.96):
            _add_box(bm, wx, wy, 0.0, 0.72, 0.18, 0.48, mat_idx=2)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(body_mat)
    mesh.materials.append(cabin_mat)
    mesh.materials.append(wheel_mat)
    obj = bpy.data.objects.new(name, mesh)
    ink_coll.objects.link(obj)
    return obj


def _build_bus_object(
    name: str,
    body_mat: bpy.types.Material,
    stripe_mat: bpy.types.Material,
    glass_mat: bpy.types.Material,
    ink_coll: bpy.types.Collection,
) -> bpy.types.Object:
    bm = bmesh.new()
    _add_box(bm, 0.0, 0.0, 0.18, 10.2, 2.5, 2.55, mat_idx=0)
    _add_box(bm, 0.0, 0.0, 2.73, 8.8, 1.85, 0.18, mat_idx=1)
    # Front windshield (+X end) and side window band
    _add_box(bm, 5.06, 0.0, 1.25, 0.14, 2.18, 1.05, mat_idx=2)
    _add_box(bm, 0.0, 0.0, 1.55, 8.6, 2.56, 0.72, mat_idx=2)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(body_mat)
    mesh.materials.append(stripe_mat)
    mesh.materials.append(glass_mat)
    obj = bpy.data.objects.new(name, mesh)
    ink_coll.objects.link(obj)
    return obj


def _build_streetcar_object(
    name: str,
    lower_mat: bpy.types.Material,
    upper_mat: bpy.types.Material,
    roof_mat: bpy.types.Material,
    glass_mat: bpy.types.Material,
    ink_coll: bpy.types.Collection,
) -> bpy.types.Object:
    bm = bmesh.new()
    _add_box(bm, 0.0, 0.0, 0.18, 13.8, 2.55, 1.45, mat_idx=0)
    _add_box(bm, 0.0, 0.0, 1.63, 13.3, 2.40, 0.92, mat_idx=1)
    _add_box(bm, 0.0, 0.0, 2.55, 5.6, 1.35, 0.34, mat_idx=2)
    _add_box(bm, 0.0, 0.0, 1.72, 12.0, 2.46, 0.62, mat_idx=3)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(lower_mat)
    mesh.materials.append(upper_mat)
    mesh.materials.append(roof_mat)
    mesh.materials.append(glass_mat)
    obj = bpy.data.objects.new(name, mesh)
    ink_coll.objects.link(obj)
    return obj


def main() -> None:
    args = _parse_args()
    log_path = Path(args.log_file).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_log = log_path.with_suffix(".tmp")

    t0 = time.perf_counter()
    try:
        repo_root = RENDERER_DIR.parent.parent
        frames_dir = Path(args.frames_dir).resolve()
        frames_dir.mkdir(parents=True, exist_ok=True)

        _clear_scene()
        scene = bpy.context.scene
        style_mod = _load_style_module(repo_root, args.style)
        mats = style_mod.create_materials()
        ink_coll = bpy.data.collections.new("Ink_Outline")
        scene.collection.children.link(ink_coll)
        style_mod.setup_lighting_and_render(scene, ink_collection=ink_coll)

        scene.render.film_transparent = True
        scene.eevee.taa_render_samples = int(args.samples)
        scene.render.resolution_x = int(args.cell_px)
        scene.render.resolution_y = int(args.cell_px)
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        scene.render.image_settings.color_depth = "8"

        fs = bpy.context.view_layer.freestyle_settings
        for ls in fs.linesets:
            if ls.name == "lc_silhouette":
                ls.linestyle.thickness = 1.05
                for mod in ls.linestyle.thickness_modifiers:
                    if hasattr(mod, "thickness_min"):
                        mod.thickness_min = 0.85
                    if hasattr(mod, "thickness_max"):
                        mod.thickness_max = 1.15
                for mod in ls.linestyle.geometry_modifiers:
                    if hasattr(mod, "amplitude"):
                        mod.amplitude = 0.0
            elif ls.name == "lc_creases":
                ls.linestyle.thickness = 0.72
                for mod in ls.linestyle.geometry_modifiers:
                    if hasattr(mod, "amplitude"):
                        mod.amplitude = 0.0

        cam_data = bpy.data.cameras.new("SpriteIsoCam")
        cam_data.type = "ORTHO"
        cam_data.clip_start = ISO_CLIP_START_M
        cam_data.clip_end = ISO_CLIP_END_M
        cam_data.ortho_scale = float(args.ortho_scale)
        cam_obj = bpy.data.objects.new("SpriteIsoCam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj

        target = Vector((0.0, 0.0, 1.0))
        cam_pos = target + Vector((-ISO_STANDOFF_XY_M, -ISO_STANDOFF_XY_M, ISO_STANDOFF_Z_M))
        cam_obj.location = cam_pos
        cam_obj.rotation_euler = (target - cam_pos).to_track_quat("-Z", "Y").to_euler()
        bpy.context.view_layer.update()

        shadow_mat = _make_shadow_mat()
        wheel_mat = _make_flat_mat("Vehicle_Wheel", (0.04, 0.04, 0.055, 1.0))
        car_mats = mats.get("vehicle_colors") or [mats["road_dash"]]
        cabin_mat = mats.get("vehicle_cabin", mats["roof"])
        bus_body_mat = mats.get("bus_body", car_mats[0])
        bus_stripe_mat = mats.get("bus_stripe", mats["road_dash"])
        tram_low_mat = mats.get("steel_light", mats["roof"])
        tram_up_mat = mats.get("transit_stripe_1", bus_body_mat)
        tram_roof_mat = mats.get("parapet", mats["roof"])

        specs: list[dict] = []
        car_shadow = _make_shadow_oval("Shadow_Car", 2.45, 1.25, shadow_mat, scene)
        bus_shadow = _make_shadow_oval("Shadow_Bus", 5.55, 1.50, shadow_mat, scene)
        tram_shadow = _make_shadow_oval("Shadow_Tram", 7.35, 1.55, shadow_mat, scene)

        for idx_c in range(min(6, len(car_mats))):
            obj = _build_car_object(f"Sprite_Car_{idx_c}", car_mats[idx_c], cabin_mat, wheel_mat, ink_coll)
            specs.append(
                {
                    "id": f"car_{idx_c}",
                    "row": idx_c,
                    "kind": "car",
                    "length_m": 4.2,
                    "width_m": 2.0,
                    "obj": obj,
                    "shadow": car_shadow,
                }
            )

        bus_obj = _build_bus_object("Sprite_Bus", bus_body_mat, bus_stripe_mat, cabin_mat, ink_coll)
        specs.append(
            {
                "id": "bus",
                "row": 6,
                "kind": "bus",
                "length_m": 10.2,
                "width_m": 2.5,
                "obj": bus_obj,
                "shadow": bus_shadow,
            }
        )

        tram_obj = _build_streetcar_object(
            "Sprite_Streetcar", tram_low_mat, tram_up_mat, tram_roof_mat, cabin_mat, ink_coll
        )
        specs.append(
            {
                "id": "streetcar",
                "row": 7,
                "kind": "streetcar",
                "length_m": 13.8,
                "width_m": 2.55,
                "obj": tram_obj,
                "shadow": tram_shadow,
            }
        )

        for sp in specs:
            sp["obj"].hide_render = True
            sp["shadow"].hide_render = True

        n_angles = int(args.angles)
        rendered = 0
        for sp in specs:
            obj = sp["obj"]
            sh = sp["shadow"]
            obj.hide_render = False
            sh.hide_render = False
            for k in range(n_angles):
                ang = (2.0 * math.pi * k) / n_angles
                obj.rotation_euler = (0.0, 0.0, ang)
                sh.rotation_euler = (0.0, 0.0, ang)
                frame_path = frames_dir / f"r{sp['row']:02d}_c{k:02d}.png"
                scene.render.filepath = str(frame_path)
                bpy.ops.render.render(write_still=True)
                rendered += 1
            obj.hide_render = True
            sh.hide_render = True

        payload = {
            "status": "ok",
            "frames_dir": str(frames_dir),
            "cell_px": int(args.cell_px),
            "rows": len(specs),
            "cols": n_angles,
            "ortho_scale_m": float(args.ortho_scale),
            "rendered_frames": rendered,
            "types": [
                {
                    "id": sp["id"],
                    "row": sp["row"],
                    "kind": sp["kind"],
                    "length_m": sp["length_m"],
                    "width_m": sp["width_m"],
                }
                for sp in specs
            ],
            "elapsed_s": round(time.perf_counter() - t0, 2),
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
