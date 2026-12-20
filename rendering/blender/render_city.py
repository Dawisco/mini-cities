"""Headless Blender 5.3.1 isometric scene builder and renderer."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import shutil
import sys
import time
import traceback
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector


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


def _sample_grid_z(grid: dict, x: float, y: float) -> float:
    """Bilinearly interpolate exact terrain elevation from terrain_grid."""
    xs = grid["x_coords"]
    ys = grid["y_coords"]
    z_rows = grid["z_rows"]
    nx = len(xs)
    ny = len(ys)
    dx = (xs[-1] - xs[0]) / max(1, nx - 1)
    dy = (ys[-1] - ys[0]) / max(1, ny - 1)
    fx = min(nx - 1.000001, max(0.0, (x - xs[0]) / dx))
    fy = min(ny - 1.000001, max(0.0, (y - ys[0]) / dy))
    ix = int(math.floor(fx))
    iy = int(math.floor(fy))
    tx = fx - ix
    ty = fy - iy
    z00 = float(z_rows[iy][ix])
    z10 = float(z_rows[iy][ix + 1])
    z01 = float(z_rows[iy + 1][ix])
    z11 = float(z_rows[iy + 1][ix + 1])
    if tx >= ty:
        return z00 + tx * (z10 - z00) + ty * (z11 - z10)
    return z00 + tx * (z11 - z01) + ty * (z01 - z00)


def _build_terrain(grid: dict, mat: bpy.types.Material) -> bpy.types.Object:
    xs = grid["x_coords"]
    ys = grid["y_coords"]
    z_rows = grid["z_rows"]
    nx = len(xs)
    ny = len(ys)

    bm = bmesh.new()
    verts_grid: list[list[bmesh.types.BMVert]] = []
    for iy, y in enumerate(ys):
        row_v = []
        zr = z_rows[iy]
        for ix, x in enumerate(xs):
            row_v.append(bm.verts.new((x, y, zr[ix])))
        verts_grid.append(row_v)

    for iy in range(ny - 1):
        for ix in range(nx - 1):
            v00 = verts_grid[iy][ix]
            v10 = verts_grid[iy][ix + 1]
            v11 = verts_grid[iy + 1][ix + 1]
            v01 = verts_grid[iy + 1][ix]
            bm.faces.new((v00, v10, v11))
            bm.faces.new((v00, v11, v01))

    mesh = bpy.data.meshes.new("Terrain_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    imp_rows = grid.get("impervious_rows")
    attr = mesh.color_attributes.new(name="TerrainCover", type="BYTE_COLOR", domain="POINT")
    for iy in range(ny):
        imp_r = imp_rows[iy] if imp_rows is not None else None
        row_off = iy * nx
        for ix in range(nx):
            v_imp = float(imp_r[ix]) if imp_r is not None else 0.0
            attr.data[row_off + ix].color = (v_imp, v_imp, v_imp, 1.0)

    mesh.materials.append(mat)
    obj = bpy.data.objects.new("Terrain", mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _add_flat_poly_to_bm(bm: bmesh.types.BMesh, poly_rec: dict, grid: dict, z_offset: float) -> None:
    """Add a draped polygon (or pre-triangulated holed polygon) into a bmesh."""
    if poly_rec.get("roof_tris"):
        for tri in poly_rec["roof_tris"]:
            vs = [bm.verts.new((x, y, _sample_grid_z(grid, x, y) + z_offset)) for x, y in tri]
            try:
                bm.faces.new(vs)
            except ValueError:
                pass
        return

    ext = poly_rec["exterior"]
    if len(ext) < 3:
        return
    vs = [bm.verts.new((x, y, _sample_grid_z(grid, x, y) + z_offset)) for x, y in ext]
    try:
        bm.faces.new(vs)
    except ValueError:
        pass


def _build_batched_polys(name: str, items: list[dict], grid: dict, z_offset: float, mat: bpy.types.Material) -> None:
    if not items:
        return
    bm = bmesh.new()
    for rec in items:
        _add_flat_poly_to_bm(bm, rec, grid, z_offset)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)


def _add_ribbon_to_bm(
    bm: bmesh.types.BMesh,
    coords_3d: list[list[float]],
    half_width: float,
    z_offset: float,
) -> None:
    n = len(coords_3d)
    if n < 2:
        return
    left_vs = []
    right_vs = []
    for i, (x, y, z) in enumerate(coords_3d):
        if i == 0:
            dx = coords_3d[1][0] - x
            dy = coords_3d[1][1] - y
        elif i == n - 1:
            dx = x - coords_3d[i - 1][0]
            dy = y - coords_3d[i - 1][1]
        else:
            dx = coords_3d[i + 1][0] - coords_3d[i - 1][0]
            dy = coords_3d[i + 1][1] - coords_3d[i - 1][1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            continue
        nx, ny = -dy / length, dx / length
        zz = z + z_offset
        left_vs.append(bm.verts.new((x + nx * half_width, y + ny * half_width, zz)))
        right_vs.append(bm.verts.new((x - nx * half_width, y - ny * half_width, zz)))

    for i in range(len(left_vs) - 1):
        try:
            bm.faces.new((left_vs[i], right_vs[i], right_vs[i + 1], left_vs[i + 1]))
        except ValueError:
            pass


def _add_road_dashes_to_bm(
    bm: bmesh.types.BMesh,
    coords_3d: list[list[float]],
    dash_len: float = 3.0,
    gap_len: float = 3.5,
    half_w: float = 0.22,
    z_offset: float = 0.34,
) -> None:
    """Add dashed white centerline strips along major roads."""
    for i in range(len(coords_3d) - 1):
        x0, y0, z0 = coords_3d[i]
        x1, y1, z1 = coords_3d[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < dash_len + 1.0:
            continue
        ux, uy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
        nx, ny = -uy, ux
        pos = 1.5
        while pos + dash_len <= seg_len - 1.0:
            t0 = pos / seg_len
            t1 = (pos + dash_len) / seg_len
            ax, ay, az = x0 + ux * pos, y0 + uy * pos, z0 + (z1 - z0) * t0 + z_offset
            bx, by, bz = x0 + ux * (pos + dash_len), y0 + uy * (pos + dash_len), z0 + (z1 - z0) * t1 + z_offset
            v0 = bm.verts.new((ax + nx * half_w, ay + ny * half_w, az))
            v1 = bm.verts.new((ax - nx * half_w, ay - ny * half_w, az))
            v2 = bm.verts.new((bx - nx * half_w, by - ny * half_w, bz))
            v3 = bm.verts.new((bx + nx * half_w, by + ny * half_w, bz))
            try:
                bm.faces.new((v0, v1, v2, v3))
            except ValueError:
                pass
            pos += dash_len + gap_len


def _add_rail_track_to_bm(
    bm_ties: bmesh.types.BMesh | None,
    bm_rails: bmesh.types.BMesh,
    coords_3d: list[list[float]],
    s_offset: float = 0.0,
    include_ties: bool = True,
    z_tie: float = 1.00,
    z_rail: float = 1.06,
    gauge_half_m: float = 0.72,
    rail_half_w: float = 0.13,
    tie_half_len: float = 1.08,
    tie_half_w: float = 0.20,
    tie_spacing: float = 1.75,
) -> None:
    """Add twin continuous steel rails and optional world-aligned cross-ties along a 3D track polyline."""
    pts: list[tuple[float, float, float]] = []
    for c in coords_3d:
        x, y, z = float(c[0]), float(c[1]), float(c[2])
        if not pts or math.hypot(x - pts[-1][0], y - pts[-1][1]) >= 0.05:
            pts.append((x, y, z))
    n_pts = len(pts)
    if n_pts < 2:
        return

    seg_normals: list[tuple[float, float]] = []
    seg_tangents: list[tuple[float, float]] = []
    seg_lens: list[float] = []
    for i in range(n_pts - 1):
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        L = math.hypot(dx, dy)
        ux, uy = dx / L, dy / L
        seg_tangents.append((ux, uy))
        seg_normals.append((-uy, ux))
        seg_lens.append(L)

    # Mitered per-vertex normals so twin rails stay continuous around bends without spikes
    v_norms: list[tuple[float, float]] = []
    for i in range(n_pts):
        if i == 0:
            v_norms.append(seg_normals[0])
        elif i == n_pts - 1:
            v_norms.append(seg_normals[-1])
        else:
            n0x, n0y = seg_normals[i - 1]
            n1x, n1y = seg_normals[i]
            mx, my = n0x + n1x, n0y + n1y
            m_len = math.hypot(mx, my)
            if m_len < 1e-4:
                v_norms.append((n1x, n1y))
            else:
                mx, my = mx / m_len, my / m_len
                dot = max(0.62, mx * n1x + my * n1y)
                scale = min(1.6, 1.0 / dot)
                v_norms.append((mx * scale, my * scale))

    for side in (-1.0, 1.0):
        off_in = side * gauge_half_m - rail_half_w
        off_out = side * gauge_half_m + rail_half_w
        ring_in = []
        ring_out = []
        for (px, py, pz), (nx, ny) in zip(pts, v_norms):
            rz = pz + z_rail
            ring_in.append(bm_rails.verts.new((px + nx * off_in, py + ny * off_in, rz)))
            ring_out.append(bm_rails.verts.new((px + nx * off_out, py + ny * off_out, rz)))
        for i in range(n_pts - 1):
            try:
                bm_rails.faces.new((ring_in[i], ring_out[i], ring_out[i + 1], ring_in[i + 1]))
            except ValueError:
                pass

    if include_ties and bm_ties is not None and tie_spacing > 0.1:
        cum_s = float(s_offset)
        next_s = math.ceil(cum_s / tie_spacing) * tie_spacing
        if next_s < cum_s:
            next_s += tie_spacing
        for i in range(n_pts - 1):
            seg_len = seg_lens[i]
            if seg_len < 1e-4:
                continue
            seg_end = cum_s + seg_len
            ux, uy = seg_tangents[i]
            nx, ny = seg_normals[i]
            x0, y0, z0 = pts[i]
            x1, y1, z1 = pts[i + 1]
            while next_s <= seg_end:
                t = (next_s - cum_s) / seg_len
                cx = x0 + (x1 - x0) * t
                cy = y0 + (y1 - y0) * t
                cz = z0 + (z1 - z0) * t + z_tie
                v0 = bm_ties.verts.new((cx - ux * tie_half_w - nx * tie_half_len, cy - uy * tie_half_w - ny * tie_half_len, cz))
                v1 = bm_ties.verts.new((cx + ux * tie_half_w - nx * tie_half_len, cy + uy * tie_half_w - ny * tie_half_len, cz))
                v2 = bm_ties.verts.new((cx + ux * tie_half_w + nx * tie_half_len, cy + uy * tie_half_w + ny * tie_half_len, cz))
                v3 = bm_ties.verts.new((cx - ux * tie_half_w + nx * tie_half_len, cy - uy * tie_half_w + ny * tie_half_len, cz))
                try:
                    bm_ties.faces.new((v0, v1, v2, v3))
                except ValueError:
                    pass
                next_s += tie_spacing
            cum_s = seg_end


def _build_tris_mesh(
    name: str,
    tris_3d: list[list[list[float]]],
    z_offset: float,
    mat: bpy.types.Material,
) -> None:
    """Build one welded seamless surface mesh from 3D triangles."""
    if not tris_3d:
        return
    bm = bmesh.new()
    for tri in tris_3d:
        vs = [bm.verts.new((float(x), float(y), float(z) + z_offset)) for x, y, z in tri]
        try:
            bm.faces.new(vs)
        except ValueError:
            pass
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.05)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for f in bm.faces:
        if f.normal.z < 0.0:
            f.normal_flip()
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(mat)
    bpy.context.scene.collection.objects.link(bpy.data.objects.new(name, mesh))


def _build_bridge_deck_mesh(
    name: str,
    tris_3d: list[list[list[float]]],
    z_offset: float,
    top_mat: bpy.types.Material,
    side_mat: bpy.types.Material,
    thickness: float = 0.90,
    ink_collection: bpy.types.Collection | None = None,
) -> None:
    """Build a solid 3D elevated bridge/viaduct deck with underside & concrete rim thickness."""
    if not tris_3d:
        return
    bm = bmesh.new()
    for tri in tris_3d:
        vs = [bm.verts.new((float(x), float(y), float(z) + z_offset)) for x, y, z in tri]
        try:
            bm.faces.new(vs)
        except ValueError:
            pass
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.05)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    for f in bm.faces:
        if f.normal.z < 0.0:
            f.normal_flip()
    mesh = bpy.data.meshes.new(f"{name}_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(top_mat)
    mesh.materials.append(side_mat)
    obj = bpy.data.objects.new(name, mesh)
    sol = obj.modifiers.new(name="DeckSolidify", type="SOLIDIFY")
    sol.thickness = float(thickness)
    sol.offset = -1.0
    sol.use_rim = True
    sol.material_offset = 1
    sol.material_offset_rim = 1
    target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
    target_coll.objects.link(obj)


def _build_networks(
    scene_data: dict,
    mats: dict,
    ink_collection: bpy.types.Collection | None = None,
) -> None:
    """Build seamless unioned sidewalks, roads, dashed centerlines, rail, elevated decks, and bridge piers."""
    _build_tris_mesh("Sidewalks", scene_data.get("sidewalks_tris", []), 0.55, mats["sidewalk"])
    _build_tris_mesh("Roads", scene_data.get("roads_tris", []), 0.80, mats["road_major"])

    concrete_mat = mats.get("hvac", mats["parapet"])
    for lvl_s, etris in sorted(
        (scene_data.get("elevated_roads_by_level") or {}).items(),
        key=lambda kv: int(kv[0]),
    ):
        _build_bridge_deck_mesh(
            f"Elevated_Roads_L{lvl_s}",
            etris,
            0.80,
            mats["road_major"],
            concrete_mat,
            thickness=0.90,
            ink_collection=ink_collection,
        )

    bm_dash = bmesh.new()
    for r in scene_data.get("roads", []):
        if r.get("group") == "road_major":
            _add_road_dashes_to_bm(bm_dash, r["coords"], z_offset=0.92)
    if len(bm_dash.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_dash, faces=bm_dash.faces)
        mm = bpy.data.meshes.new("Road_Dashes_Mesh")
        bm_dash.to_mesh(mm)
        mm.materials.append(mats["road_dash"])
        bpy.context.scene.collection.objects.link(bpy.data.objects.new("Road_Dashes", mm))
    bm_dash.free()

    rail_ballast_mat = mats.get("rail_ballast", mats["rail"])
    _build_tris_mesh("Rail", scene_data.get("rail_tris", []), 0.94, rail_ballast_mat)
    rail_elev = scene_data.get("elevated_rail_tris") or []
    if rail_elev:
        _build_bridge_deck_mesh(
            "Elevated_Rail",
            rail_elev,
            0.94,
            rail_ballast_mat,
            concrete_mat,
            thickness=0.95,
            ink_collection=ink_collection,
        )

    rail_lines = scene_data.get("rail_lines") or []
    if rail_lines:
        bm_ties = bmesh.new()
        bm_rails = bmesh.new()
        bm_tram = bmesh.new()
        for rl in rail_lines:
            coords = rl.get("coords") or []
            s_off = float(rl.get("s_offset", 0.0))
            if rl.get("kind") == "tram":
                _add_rail_track_to_bm(
                    None,
                    bm_tram,
                    coords,
                    s_offset=s_off,
                    include_ties=False,
                    z_rail=0.98,
                    rail_half_w=0.11,
                )
            else:
                _add_rail_track_to_bm(
                    bm_ties,
                    bm_rails,
                    coords,
                    s_offset=s_off,
                    include_ties=True,
                )
        for bm_part, obj_name, mat_part in (
            (bm_ties, "Rail_Ties", mats.get("rail_tie", mats["tree_trunk"])),
            (bm_rails, "Rail_Steel", mats.get("rail_steel", mats["rail"])),
            (bm_tram, "Tram_Rails", mats.get("steel_light", mats["road_dash"])),
        ):
            if len(bm_part.faces) > 0:
                bmesh.ops.recalc_face_normals(bm_part, faces=bm_part.faces)
                for f in bm_part.faces:
                    if f.normal.z < 0.0:
                        f.normal_flip()
                mesh_part = bpy.data.meshes.new(f"{obj_name}_Mesh")
                bm_part.to_mesh(mesh_part)
                mesh_part.materials.append(mat_part)
                bpy.context.scene.collection.objects.link(bpy.data.objects.new(obj_name, mesh_part))
            bm_part.free()

    piers = scene_data.get("bridge_piers") or []
    if piers:
        bm_p = bmesh.new()
        col_v, col_f, _ = _box_part(0.0, 0.0, 0.0, 1.5, 1.5, 1.0, 0)
        cap_v, cap_f, _ = _box_part(0.0, 0.0, 0.0, 1.0, 1.4, 0.70, 0)
        for px_p, py_p, zg_p, zd_p, hw_p in piers:
            z_bot = float(zg_p) - 1.5
            z_cap_bot = (float(zd_p) + 0.80) - 0.90 - 0.70
            h_col = z_cap_bot - z_bot
            if h_col <= 1.2:
                continue
            _stamp_proto_parts(bm_p, [(col_v, col_f, 0)], px_p, py_p, z_bot, sx=1.0, sy=1.0, sz=h_col)
            cap_w = max(2.2, min(5.4, float(hw_p) * 1.35))
            _stamp_proto_parts(bm_p, [(cap_v, cap_f, 0)], px_p, py_p, z_cap_bot, sx=cap_w, sy=1.0, sz=1.0)
        if len(bm_p.faces) > 0:
            bmesh.ops.recalc_face_normals(bm_p, faces=bm_p.faces)
            mp = bpy.data.meshes.new("Bridge_Piers_Mesh")
            bm_p.to_mesh(mp)
            mp.materials.append(concrete_mat)
            target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
            target_coll.objects.link(bpy.data.objects.new("Bridge_Piers", mp))
        bm_p.free()


def _extrude_ring_into_bm(
    bm: bmesh.types.BMesh,
    ring: list[list[float]],
    z_bot: float,
    z_top: float,
    wall_mat_idx: int,
    cap_top: bool,
    roof_mat_idx: int,
) -> None:
    """Extrude a closed 2D ring from z_bot to z_top with material slots and WallUV/WallNorm."""
    if len(ring) < 3:
        return
    uv_m = bm.loops.layers.uv.get("WallUV") or bm.loops.layers.uv.new("WallUV")
    uv_n = bm.loops.layers.uv.get("WallNorm") or bm.loops.layers.uv.new("WallNorm")
    h_wall = max(0.5, z_top - z_bot)

    bot_vs = [bm.verts.new((x, y, z_bot)) for x, y in ring]
    top_vs = [bm.verts.new((x, y, z_top)) for x, y in ring]
    n = len(ring)
    for i in range(n):
        j = (i + 1) % n
        seg_len = math.hypot(ring[j][0] - ring[i][0], ring[j][1] - ring[i][1])
        try:
            f = bm.faces.new((bot_vs[i], bot_vs[j], top_vs[j], top_vs[i]))
            f.material_index = wall_mat_idx
            uvs_m = ((0.0, 0.0), (seg_len, 0.0), (seg_len, h_wall), (0.0, h_wall))
            uvs_n = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
            for lp, u_m, u_n in zip(f.loops, uvs_m, uvs_n):
                lp[uv_m].uv = u_m
                lp[uv_n].uv = u_n
        except ValueError:
            pass
    if cap_top:
        try:
            f_top = bm.faces.new(top_vs)
            f_top.material_index = roof_mat_idx
        except ValueError:
            pass


def _add_rooftop_box(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    z_roof: float,
    w: float,
    d: float,
    h: float,
    mat_idx: int,
) -> None:
    hw, hd = w / 2.0, d / 2.0
    ring = [[cx - hw, cy - hd], [cx + hw, cy - hd], [cx + hw, cy + hd], [cx - hw, cy + hd]]
    _extrude_ring_into_bm(bm, ring, z_roof, z_roof + h, mat_idx, cap_top=True, roof_mat_idx=mat_idx)


def _add_dome(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    z_roof: float,
    radius: float,
    dome_mat_idx: int,
    drum_mat_idx: int,
) -> None:
    """Add a low-poly architectural drum + dome atop a building roof."""
    drum_h = radius * 0.45
    res_d = bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=14,
        radius1=radius,
        radius2=radius * 0.94,
        depth=drum_h,
        matrix=_translate_matrix(cx, cy, z_roof + drum_h * 0.5),
    )
    for f in set(f for v in res_d["verts"] for f in v.link_faces):
        f.material_index = drum_mat_idx

    res_s = bmesh.ops.create_uvsphere(
        bm,
        u_segments=14,
        v_segments=8,
        radius=radius * 0.92,
        matrix=_translate_matrix(cx, cy, z_roof + drum_h),
    )
    for v in res_s["verts"]:
        if v.co.z < z_roof + drum_h:
            v.co.z = z_roof + drum_h
        else:
            v.co.z = z_roof + drum_h + (v.co.z - (z_roof + drum_h)) * 0.85
    for f in set(f for v in res_s["verts"] for f in v.link_faces):
        f.material_index = dome_mat_idx


def _add_stadium_roof_detail(
    bm: bmesh.types.BMesh,
    ext: list[list[float]],
    z_roof: float,
    shell_mat_idx: int,
    rib_mat_idx: int,
) -> None:
    """Add radial petal roof ribs & central dark oculus for petal stadiums."""
    cx = sum(p[0] for p in ext) / len(ext)
    cy = sum(p[1] for p in ext) / len(ext)
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in ext]
    r_outer = min(radii) * 0.88 if radii else 80.0
    r_inner = r_outer * 0.22
    # Central recessed oculus
    res_o = bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=16,
        radius1=r_inner,
        radius2=r_inner * 0.88,
        depth=3.0,
        matrix=_translate_matrix(cx, cy, z_roof + 1.5),
    )
    for f in set(f for v in res_o["verts"] for f in v.link_faces):
        f.material_index = shell_mat_idx

    # 8 radial metallic petal ribs
    for i in range(8):
        ang = 2.0 * math.pi * i / 8.0
        p0 = Vector((cx + r_inner * 0.9 * math.cos(ang), cy + r_inner * 0.9 * math.sin(ang), z_roof + 2.8))
        p1 = Vector((cx + r_outer * math.cos(ang + 0.18), cy + r_outer * math.sin(ang + 0.18), z_roof + 0.4))
        _add_strut(bm, p0, p1, half_r=1.35, mat_idx=rib_mat_idx)


def _add_rooftop_life(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    z_roof: float,
    area: float,
    palette_idx: int,
    hvac_mat_idx: int,
    parapet_mat_idx: int,
    umbrella_mat_idx: int,
) -> None:
    """Add playful rooftop props (water tower, skylight penthouse, or patio umbrellas)."""
    kind = int(palette_idx) % 3
    if kind == 0:
        z_tank = z_roof + 1.4
        for sx in (-0.95, 0.95):
            for sy in (-0.95, 0.95):
                _add_rooftop_box(bm, cx + sx, cy + sy, z_roof, 0.28, 0.28, 1.5, parapet_mat_idx)
        res_t = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=10,
            radius1=1.65,
            radius2=1.65,
            depth=2.4,
            matrix=_translate_matrix(cx, cy, z_tank + 1.2),
        )
        for f in set(f for v in res_t["verts"] for f in v.link_faces):
            f.material_index = hvac_mat_idx
        res_c = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=10,
            radius1=1.82,
            radius2=0.1,
            depth=1.05,
            matrix=_translate_matrix(cx, cy, z_tank + 2.9),
        )
        for f in set(f for v in res_c["verts"] for f in v.link_faces):
            f.material_index = umbrella_mat_idx
    elif kind == 1:
        _add_rooftop_box(bm, cx - 0.6, cy + 0.5, z_roof, 4.0, 3.2, 1.7, hvac_mat_idx)
        _add_rooftop_box(bm, cx - 0.6, cy + 0.5, z_roof + 1.7, 2.2, 1.8, 0.65, parapet_mat_idx)
    else:
        offsets = [(-1.4, 1.1), (1.4, -1.0)] if area > 420.0 else [(0.0, 0.0)]
        for ox, oy in offsets:
            _add_rooftop_box(bm, cx + ox, cy + oy, z_roof, 0.22, 0.22, 2.1, parapet_mat_idx)
            res_u = bmesh.ops.create_cone(
                bm,
                cap_ends=True,
                cap_tris=False,
                segments=8,
                radius1=1.85,
                radius2=0.12,
                depth=0.95,
                matrix=_translate_matrix(cx + ox, cy + oy, z_roof + 2.4),
            )
            for f in set(f for v in res_u["verts"] for f in v.link_faces):
                f.material_index = umbrella_mat_idx


ROOF_STYLE_SLOTS = {
    "cream": 8,
    "concrete": 9,
    "terracotta": 10,
    "slate": 11,
    "charcoal": 12,
    "green": 13,
    "white_membrane": 25,
    "steel_blue": 26,
    "copper_sage": 27,
}

ROOF_DIVERSIFY_CYCLE = (
    "white_membrane",
    "concrete",
    "steel_blue",
    "cream",
    "slate",
    "terracotta",
    "white_membrane",
    "charcoal",
    "copper_sage",
    "concrete",
    "steel_blue",
    "cream",
)


def _add_pictorial_trim(
    bm: bmesh.types.BMesh,
    ext: list[list[float]],
    z_bot: float,
    z_top: float,
    area: float,
    height_m: float,
    bldg_class: str,
    palette_idx: int,
    parapet_mat_idx: int,
    umbrella_mat_idx: int,
) -> None:
    """Add overhanging cornice trim and storefront awnings on visible street facades."""
    if len(ext) < 3 or area < 80.0 or area > 4500.0 or height_m >= 65.0:
        return

    # Signed area detects winding so outward edge normals always point out of building
    signed_a = 0.0
    n = len(ext)
    for i in range(n):
        j = (i + 1) % n
        signed_a += ext[i][0] * ext[j][1] - ext[j][0] * ext[i][1]
    winding = 1.0 if signed_a >= 0.0 else -1.0

    # Overhanging roof cornice band (subtle 0.45m outward step)
    cx = sum(p[0] for p in ext) / n
    cy = sum(p[1] for p in ext) / n
    cornice_ring = []
    for x, y in ext:
        vx, vy = x - cx, y - cy
        dist = math.hypot(vx, vy)
        if dist > 0.5:
            cornice_ring.append([x + (vx / dist) * 0.45, y + (vy / dist) * 0.45])
        else:
            cornice_ring.append([x, y])
    _extrude_ring_into_bm(
        bm,
        cornice_ring,
        z_top - 0.15,
        z_top + 0.50,
        parapet_mat_idx,
        cap_top=False,
        roof_mat_idx=parapet_mat_idx,
    )

    # Sloped colorful storefront awnings on visible Southwest walls
    if bldg_class == "parking" or height_m < 8.0 or (palette_idx % 2 != 0 and area <= 260.0):
        return
    z_aw_top = z_bot + 6.9
    z_aw_bot = z_bot + 6.25
    awn_count = 0
    for i in range(n):
        if awn_count >= 3:
            break
        j = (i + 1) % n
        dx = ext[j][0] - ext[i][0]
        dy = ext[j][1] - ext[i][1]
        seg_len = math.hypot(dx, dy)
        if seg_len < 10.0:
            continue
        nx = winding * (dy / seg_len)
        ny = winding * (-dx / seg_len)
        if nx + ny >= -0.15:
            continue

        tx, ty = dx / seg_len, dy / seg_len
        spans = [0.5] if seg_len < 22.0 else [0.30, 0.70]
        aw_w = min(6.2, seg_len * 0.36)
        for frac in spans:
            mx = ext[i][0] + dx * frac
            my = ext[i][1] + dy * frac
            hw = aw_w * 0.5
            p0 = Vector((mx - tx * hw, my - ty * hw, z_aw_top))
            p1 = Vector((mx + tx * hw, my + ty * hw, z_aw_top))
            p2 = Vector((mx + tx * hw + nx * 1.7, my + ty * hw + ny * 1.7, z_aw_bot))
            p3 = Vector((mx - tx * hw + nx * 1.7, my - ty * hw + ny * 1.7, z_aw_bot))
            p4 = Vector((p2.x, p2.y, z_aw_bot - 0.25))
            p5 = Vector((p3.x, p3.y, z_aw_bot - 0.25))
            vs = [bm.verts.new(pt) for pt in (p0, p1, p2, p3, p4, p5)]
            awn_slots = (umbrella_mat_idx, 18, 19, 20)
            awn_slot = awn_slots[(palette_idx + awn_count) % len(awn_slots)]
            for face_vs in ((vs[0], vs[1], vs[2], vs[3]), (vs[3], vs[2], vs[4], vs[5])):
                try:
                    f = bm.faces.new(face_vs)
                    f.material_index = awn_slot
                except ValueError:
                    pass
            awn_count += 1


def _add_roof_prop_item(
    bm: bmesh.types.BMesh,
    prop: dict,
    z_roof: float,
    hvac_mat_idx: int = 3,
    parapet_mat_idx: int = 2,
    hvac_dark_idx: int = 14,
    skylight_idx: int = 15,
    garden_idx: int = 16,
    deck_idx: int = 17,
    umb_slots: tuple[int, ...] = (7, 18, 19, 20),
) -> None:
    """Build detailed multi-part rooftop equipment, skylight, garden deck, or water tower."""
    cx = float(prop["cx"])
    cy = float(prop["cy"])
    w = float(prop["w"])
    d = float(prop["d"])
    h = float(prop["h"])
    kind = str(prop.get("kind") or "hvac_bank")
    col_idx = int(prop.get("color_idx", 0))

    if kind == "hvac_bank":
        _add_rooftop_box(bm, cx, cy, z_roof, w * 0.96, d * 0.96, 0.26, hvac_mat_idx)
        n_units = 2 if w < 3.6 else 3
        span = w * 0.78
        unit_w = (span / n_units) * 0.78
        unit_d = d * 0.72
        for u_i in range(n_units):
            ux = cx - span * 0.5 + span * ((u_i + 0.5) / n_units)
            _add_rooftop_box(bm, ux, cy, z_roof + 0.26, unit_w, unit_d, h * 0.78, hvac_mat_idx)
            _add_rooftop_box(bm, ux, cy, z_roof + 0.26 + h * 0.78, unit_w * 0.88, unit_d * 0.86, 0.22, hvac_dark_idx)
        _add_rooftop_box(bm, cx, cy - unit_d * 0.18, z_roof + 0.26, span * 0.86, d * 0.18, 0.42, parapet_mat_idx)
    elif kind == "skylight":
        _add_rooftop_box(bm, cx, cy, z_roof, w, d, 0.52, parapet_mat_idx)
        _add_rooftop_box(bm, cx, cy, z_roof + 0.52, w * 0.82, d * 0.76, h * 0.62, skylight_idx)
        _add_rooftop_box(bm, cx, cy, z_roof + 0.52 + h * 0.62, w * 0.84, 0.24, 0.16, parapet_mat_idx)
    elif kind == "bulkhead":
        body_h = max(1.4, h * 0.78)
        _add_rooftop_box(bm, cx, cy, z_roof, w * 0.94, d * 0.94, body_h, hvac_mat_idx)
        _add_rooftop_box(bm, cx, cy, z_roof + body_h, w, d, 0.38, parapet_mat_idx)
        _add_rooftop_box(bm, cx + w * 0.18, cy - d * 0.12, z_roof + body_h + 0.38, w * 0.38, d * 0.38, 0.44, hvac_dark_idx)
    elif kind == "garden":
        _add_rooftop_box(bm, cx, cy, z_roof, w, d, 0.26, deck_idx)
        _add_rooftop_box(bm, cx - w * 0.08, cy + d * 0.06, z_roof + 0.26, w * 0.72, d * 0.70, 0.34, garden_idx)
        ox, oy = cx + w * 0.22, cy - d * 0.18
        _add_rooftop_box(bm, ox, oy, z_roof + 0.26, 0.20, 0.20, 1.85, parapet_mat_idx)
        res_u = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=8,
            radius1=min(1.55, w * 0.28),
            radius2=0.10,
            depth=0.80,
            matrix=_translate_matrix(ox, oy, z_roof + 2.25),
        )
        u_slot = umb_slots[col_idx % len(umb_slots)]
        for f in set(f for v in res_u["verts"] for f in v.link_faces):
            f.material_index = u_slot
    else:
        z_tank = z_roof + 1.25
        leg_off = min(0.95, min(w, d) * 0.28)
        for sx in (-leg_off, leg_off):
            for sy in (-leg_off, leg_off):
                _add_rooftop_box(bm, cx + sx, cy + sy, z_roof, 0.26, 0.26, 1.35, parapet_mat_idx)
        rad = min(1.55, min(w, d) * 0.40)
        res_t = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=10,
            radius1=rad,
            radius2=rad,
            depth=2.1,
            matrix=_translate_matrix(cx, cy, z_tank + 1.05),
        )
        for f in set(f for v in res_t["verts"] for f in v.link_faces):
            f.material_index = hvac_mat_idx
        res_c = bmesh.ops.create_cone(
            bm,
            cap_ends=True,
            cap_tris=False,
            segments=10,
            radius1=rad * 1.10,
            radius2=0.10,
            depth=0.95,
            matrix=_translate_matrix(cx, cy, z_tank + 2.55),
        )
        u_slot = umb_slots[col_idx % len(umb_slots)]
        for f in set(f for v in res_c["verts"] for f in v.link_faces):
            f.material_index = u_slot


def _footprint_frame(ext: list[list[float]]) -> tuple[float, float, float, float, float]:
    """Return centroid (cx, cy), major axis angle (rad), major span, and minor span."""
    n = len(ext)
    cx = sum(p[0] for p in ext) / n
    cy = sum(p[1] for p in ext) / n
    sxx = sum((p[0] - cx) ** 2 for p in ext) / max(1, n)
    syy = sum((p[1] - cy) ** 2 for p in ext) / max(1, n)
    sxy = sum((p[0] - cx) * (p[1] - cy) for p in ext) / max(1, n)
    ang = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
    ca, sa = math.cos(ang), math.sin(ang)
    us = [(p[0] - cx) * ca + (p[1] - cy) * sa for p in ext]
    vs = [-(p[0] - cx) * sa + (p[1] - cy) * ca for p in ext]
    u_span = max(4.0, max(us) - min(us))
    v_span = max(4.0, max(vs) - min(vs))
    if v_span > u_span:
        ang += math.pi * 0.5
        u_span, v_span = v_span, u_span
    return cx, cy, ang, u_span, v_span


def _point_in_ring(x: float, y: float, ring: list[list[float]]) -> bool:
    """Standard ray-cast point-in-polygon test in 2D."""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _add_oriented_prisms_in_bm(
    bm: bmesh.types.BMesh,
    center: Vector,
    ang: float,
    sx: float,
    sy: float,
    sz: float,
    mat_idx: int,
) -> None:
    mat = Matrix.Translation(center) @ Matrix.Rotation(ang, 4, "Z") @ Matrix.Diagonal((sx, sy, sz, 1.0))
    res = bmesh.ops.create_cube(bm, size=1.0, matrix=mat)
    for f in set(f for v in res["verts"] for f in v.link_faces):
        f.material_index = mat_idx


def _add_building_record_to_bm(
    bm: bmesh.types.BMesh,
    rec: dict,
    z_bot: float,
    z_top: float,
    wall_mat_idx: int = 0,
    roof_mat_idx: int = 1,
    parapet_mat_idx: int = 2,
    hvac_mat_idx: int = 3,
    pitched_mat_idx: int = 4,
    dome_mat_idx: int = 5,
    rib_mat_idx: int = 6,
    umbrella_mat_idx: int = 7,
    add_rooftop_life: bool = False,
    add_pictorial_trim: bool = False,
    roof_prop_queue: list[tuple[dict, float]] | None = None,
    diversify_roofs: bool = False,
) -> None:
    ext = rec["exterior"]
    if len(ext) < 3:
        return
    holes = rec.get("holes") or []
    roof_tris = rec.get("roof_tris")
    roof_shape = (rec.get("roof_shape") or "").lower()
    landmark_tag = rec.get("landmark_tag") or ""
    area = float(rec.get("area_m2") or 0.0)
    height_m = float(rec.get("height_m") or max(1.0, z_top - z_bot))
    raw_roof_style = str(rec.get("roof_style") or "").lower()
    if diversify_roofs and not landmark_tag and raw_roof_style in ("", "cream", "concrete"):
        raw_roof_style = ROOF_DIVERSIFY_CYCLE[int(rec.get("palette_idx", 0)) % len(ROOF_DIVERSIFY_CYCLE)]
    resolved_roof_mat_idx = ROOF_STYLE_SLOTS.get(raw_roof_style, roof_mat_idx)

    # Cylindrical glass tower + cantilevered crown + mast archetype
    if landmark_tag == "cylindrical_tower_spire" and area >= 400.0 and not roof_tris:
        cx, cy, _, u_span, v_span = _footprint_frame(ext)
        z_podium = min(z_top - 20.0, z_bot + 26.0)
        _extrude_ring_into_bm(bm, ext, z_bot, z_podium, parapet_mat_idx, cap_top=True, roof_mat_idx=resolved_roof_mat_idx)
        r_cyl = min(21.0, max(13.5, math.sqrt(area / math.pi) * 0.68))
        n_c = 24
        cyl_ring = [[cx + r_cyl * math.cos(2 * math.pi * k / n_c), cy + r_cyl * math.sin(2 * math.pi * k / n_c)] for k in range(n_c)]
        z_crown_bot = z_top - 10.0
        _extrude_ring_into_bm(bm, cyl_ring, z_podium - 1.5, z_crown_bot, wall_mat_idx, cap_top=False, roof_mat_idx=parapet_mat_idx)
        sun_ring = [[cx + (r_cyl * 1.07) * math.cos(2 * math.pi * k / n_c), cy + (r_cyl * 1.07) * math.sin(2 * math.pi * k / n_c)] for k in range(n_c)]
        _extrude_ring_into_bm(bm, sun_ring, z_crown_bot, z_top - 2.0, 22, cap_top=True, roof_mat_idx=parapet_mat_idx)
        cap_ring = [[cx + (r_cyl * 0.72) * math.cos(2 * math.pi * k / n_c), cy + (r_cyl * 0.72) * math.sin(2 * math.pi * k / n_c)] for k in range(n_c)]
        _extrude_ring_into_bm(bm, cap_ring, z_top - 2.0, z_top + 3.0, 24, cap_top=True, roof_mat_idx=resolved_roof_mat_idx)
        res_m = bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=8, radius1=1.2, radius2=0.18, depth=26.0,
            matrix=_translate_matrix(cx, cy, z_top + 16.0),
        )
        for f in set(f for v in res_m["verts"] for f in v.link_faces):
            f.material_index = 24
        return

    is_pitched = (
        not roof_tris
        and not landmark_tag
        and roof_shape in {"gabled", "hipped", "pyramidal"}
        and area < 650.0
        and len(ext) <= 12
    )

    if roof_tris:
        _extrude_ring_into_bm(bm, ext, z_bot, z_top, wall_mat_idx, cap_top=False, roof_mat_idx=resolved_roof_mat_idx)
        for h_ring in holes:
            _extrude_ring_into_bm(bm, h_ring, z_bot, z_top, wall_mat_idx, cap_top=False, roof_mat_idx=resolved_roof_mat_idx)
        for tri in roof_tris:
            vs = [bm.verts.new((x, y, z_top)) for x, y in tri]
            try:
                f = bm.faces.new(vs)
                f.material_index = resolved_roof_mat_idx
            except ValueError:
                pass
    elif is_pitched:
        _extrude_ring_into_bm(bm, ext, z_bot, z_top, wall_mat_idx, cap_top=False, roof_mat_idx=pitched_mat_idx)
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)
        apex_h = min(4.2, max(1.8, math.sqrt(max(16.0, area)) * 0.16))
        top_vs = [bm.verts.new((x, y, z_top)) for x, y in ext]
        apex_v = bm.verts.new((cx, cy, z_top + apex_h))
        n = len(top_vs)
        for i in range(n):
            j = (i + 1) % n
            try:
                f = bm.faces.new((top_vs[i], top_vs[j], apex_v))
                f.material_index = pitched_mat_idx
            except ValueError:
                pass
    else:
        top_mat = wall_mat_idx if landmark_tag in ("petal_stadium", "ribbed_arena") else resolved_roof_mat_idx
        _extrude_ring_into_bm(bm, ext, z_bot, z_top, wall_mat_idx, cap_top=True, roof_mat_idx=top_mat)

    if landmark_tag == "gold_dome_capitol":
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)
        _add_dome(bm, cx, cy, z_top, radius=13.5, dome_mat_idx=dome_mat_idx, drum_mat_idx=roof_mat_idx)
        res_cup = bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=10, radius1=2.6, radius2=1.9, depth=5.5,
            matrix=_translate_matrix(cx, cy, z_top + 18.0),
        )
        for f in set(f for v in res_cup["verts"] for f in v.link_faces):
            f.material_index = dome_mat_idx
        res_sp = bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=6, radius1=0.65, radius2=0.12, depth=8.0,
            matrix=_translate_matrix(cx, cy, z_top + 24.5),
        )
        for f in set(f for v in res_sp["verts"] for f in v.link_faces):
            f.material_index = dome_mat_idx
        return

    if landmark_tag == "petal_stadium":
        _add_stadium_roof_detail(bm, ext, z_top, shell_mat_idx=wall_mat_idx, rib_mat_idx=rib_mat_idx)
        return

    if landmark_tag == "ribbed_arena" and area >= 400.0:
        cx, cy, ang, u_span, v_span = _footprint_frame(ext)
        _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_top + 1.8)), ang, u_span * 0.62, v_span * 0.62, 3.4, 11)
        _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_top + 4.2)), ang, u_span * 0.42, v_span * 0.42, 2.2, 24)
        for off_u in (-0.28, -0.10, 0.10, 0.28):
            du = u_span * off_u
            ca, sa = math.cos(ang), math.sin(ang)
            _add_oriented_prisms_in_bm(bm, Vector((cx + du * ca, cy + du * sa, z_top + 2.8)), ang, 1.8, v_span * 0.72, 3.2, 24)
        _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_top - 1.5)), ang, u_span * 0.55, 2.6, 2.4, 21)
        return

    if landmark_tag == "wave_skylight_hall" and area >= 400.0:
        cx, cy, ang, u_span, v_span = _footprint_frame(ext)
        ca, sa = math.cos(ang), math.sin(ang)
        for k_w, (u_f, h_w, mat_w) in enumerate(((-0.24, 5.2, 22), (-0.06, 7.6, 15), (0.14, 6.2, 22), (0.30, 4.4, 24))):
            du = u_span * u_f
            _add_oriented_prisms_in_bm(
                bm,
                Vector((cx + du * ca, cy + du * sa, z_top + h_w * 0.5)),
                ang,
                u_span * 0.17,
                v_span * 0.52,
                h_w,
                mat_w,
            )
        _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_top + 1.4)), ang, u_span * 0.74, v_span * 0.58, 2.6, 24)
        return

    if landmark_tag == "rotunda_pavilion" and area >= 300.0:
        cx, cy, ang, u_span, v_span = _footprint_frame(ext)
        ca, sa = math.cos(ang), math.sin(ang)
        rx = cx - u_span * 0.16 * ca
        ry = cy - u_span * 0.16 * sa
        r_rot = min(11.5, max(7.0, min(u_span, v_span) * 0.24))
        res_c = bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=18, radius1=r_rot, radius2=r_rot * 1.03, depth=7.5,
            matrix=_translate_matrix(rx, ry, z_top + 3.75),
        )
        for f in set(f for v in res_c["verts"] for f in v.link_faces):
            f.material_index = 21
        res_sk = bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=18, radius1=r_rot * 0.76, radius2=r_rot * 0.45, depth=2.6,
            matrix=_translate_matrix(rx, ry, z_top + 8.6),
        )
        for f in set(f for v in res_sk["verts"] for f in v.link_faces):
            f.material_index = 15
        return

    if landmark_tag == "twin_spire_hall" and area >= 120.0:
        cx, cy, ang, u_span, v_span = _footprint_frame(ext)
        ca, sa = math.cos(ang), math.sin(ang)
        nx, ny = -sa, ca
        _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_top + 1.5)), ang, u_span * 0.74, v_span * 0.58, 3.0, 11)
        _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_top + 3.5)), ang, u_span * 0.72, v_span * 0.24, 1.8, 4)
        for s_side in (-1.0, 1.0):
            tx = cx - u_span * 0.26 * ca + s_side * v_span * 0.28 * nx
            ty = cy - u_span * 0.26 * sa + s_side * v_span * 0.28 * ny
            _add_rooftop_box(bm, tx, ty, z_top, 3.8, 3.8, 5.2, wall_mat_idx)
            res_b = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=8, radius1=2.3, radius2=0.15, depth=4.6,
                matrix=_translate_matrix(tx, ty, z_top + 7.5),
            )
            for f in set(f for v in res_b["verts"] for f in v.link_faces):
                f.material_index = 23
        return

    hero_top = rec.get("hero_top")
    if hero_top and landmark_tag in ("twin_lantern_crown", "ziggurat_crown", "saucer_dome_crown"):
        z_base_b = float(rec["z_base"])
        hx = float(hero_top["cx"])
        hy = float(hero_top["cy"])
        hz = z_base_b + float(hero_top["h"])
        hr = float(hero_top.get("r", 15.0))
        if landmark_tag == "saucer_dome_crown":
            _add_rooftop_box(bm, hx, hy, hz, 6.2, 6.2, 5.8, 24)
            res_u1 = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=20, radius1=6.5, radius2=11.8, depth=2.6,
                matrix=_translate_matrix(hx, hy, hz + 7.1),
            )
            for f in set(f for v in res_u1["verts"] for f in v.link_faces):
                f.material_index = 24
            res_u2 = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=20, radius1=11.6, radius2=3.5, depth=6.2,
                matrix=_translate_matrix(hx, hy, hz + 11.4),
            )
            for f in set(f for v in res_u2["verts"] for f in v.link_faces):
                f.material_index = 22
        elif landmark_tag == "twin_lantern_crown":
            span_u = min(14.0, max(7.0, hr * 0.52))
            for ox in (-span_u * 0.55, span_u * 0.55):
                _add_rooftop_box(bm, hx + ox, hy, hz, 7.6, 7.6, 9.5, 24)
                _add_rooftop_box(bm, hx + ox, hy, hz + 9.5, 6.2, 6.2, 4.5, 15)
                res_p = bmesh.ops.create_cone(
                    bm, cap_ends=True, cap_tris=False, segments=4, radius1=4.8, radius2=0.2, depth=7.5,
                    matrix=_translate_matrix(hx + ox, hy, hz + 17.5),
                )
                for f in set(f for v in res_p["verts"] for f in v.link_faces):
                    f.material_index = 24
        elif landmark_tag == "ziggurat_crown":
            _add_rooftop_box(bm, hx, hy, hz, 16.0, 16.0, 6.5, resolved_roof_mat_idx)
            _add_rooftop_box(bm, hx, hy, hz + 6.5, 10.5, 10.5, 6.5, 15)
            res_t = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=4, radius1=6.5, radius2=0.25, depth=9.0,
                matrix=_translate_matrix(hx, hy, hz + 17.5),
            )
            for f in set(f for v in res_t["verts"] for f in v.link_faces):
                f.material_index = 24

    if roof_shape == "dome" and area > 80.0:
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)
        r_dom = min(14.0, max(4.0, math.sqrt(area) * 0.28))
        _add_dome(bm, cx, cy, z_top, radius=r_dom, dome_mat_idx=parapet_mat_idx, drum_mat_idx=roof_mat_idx)

    # Subtle parapet rim & rooftop props on flat roofs > 140 m2
    if not roof_tris and not is_pitched and area > 140.0:
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)
        inset_ring = [[cx + (x - cx) * 0.94, cy + (y - cy) * 0.94] for x, y in ext]
        _extrude_ring_into_bm(bm, ext, z_top - 0.05, z_top + 0.80, parapet_mat_idx, cap_top=False, roof_mat_idx=parapet_mat_idx)
        _extrude_ring_into_bm(bm, inset_ring, z_top, z_top + 0.80, parapet_mat_idx, cap_top=False, roof_mat_idx=parapet_mat_idx)
        n = len(ext)
        outer_top = [bm.verts.new((x, y, z_top + 0.80)) for x, y in ext]
        inner_top = [bm.verts.new((x, y, z_top + 0.80)) for x, y in inset_ring]
        for i in range(n):
            j = (i + 1) % n
            try:
                f = bm.faces.new((outer_top[i], outer_top[j], inner_top[j], inner_top[i]))
                f.material_index = parapet_mat_idx
            except ValueError:
                pass

    if add_pictorial_trim and not roof_tris and not is_pitched:
        _add_pictorial_trim(
            bm,
            ext,
            z_bot,
            z_top,
            area,
            height_m,
            str(rec.get("bldg_class") or ""),
            int(rec.get("palette_idx", 0)),
            parapet_mat_idx,
            umbrella_mat_idx,
        )

    # Recommendation #1: Architectural step-back tier on taller flat slab towers without parts or LiDAR penthouse
    lidar_ph = rec.get("lidar_penthouse")
    setback_h = 0.0
    setback_inner_safe: list[list[float]] | None = None
    setback_outer_ring: list[list[float]] | None = None
    if (
        not roof_tris
        and not is_pitched
        and not landmark_tag
        and str(rec.get("bldg_class") or "") != "parking"
        and not rec.get("has_parts")
        and not lidar_ph
        and height_m >= 42.0
        and area >= 900.0
    ):
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)
        setback_h = min(5.5, height_m * 0.08)
        setback_outer_ring = [[cx + (x - cx) * 0.84, cy + (y - cy) * 0.84] for x, y in ext]
        setback_inner_safe = [[cx + (x - cx) * 0.74, cy + (y - cy) * 0.74] for x, y in ext]
        _extrude_ring_into_bm(
            bm,
            setback_outer_ring,
            z_top,
            z_top + setback_h,
            wall_mat_idx,
            cap_top=True,
            roof_mat_idx=resolved_roof_mat_idx,
        )
        _extrude_ring_into_bm(
            bm,
            setback_outer_ring,
            z_top + setback_h - 0.05,
            z_top + setback_h + 0.65,
            parapet_mat_idx,
            cap_top=False,
            roof_mat_idx=parapet_mat_idx,
        )

    if not roof_tris and not is_pitched and area > 140.0 and not hero_top:
        cx = sum(p[0] for p in ext) / len(ext)
        cy = sum(p[1] for p in ext) / len(ext)

        if lidar_ph:
            _add_rooftop_box(
                bm,
                float(lidar_ph["cx"]),
                float(lidar_ph["cy"]),
                z_top,
                float(lidar_ph["w"]),
                float(lidar_ph["d"]),
                float(lidar_ph["h"]),
                hvac_mat_idx,
            )
            _add_rooftop_box(
                bm,
                float(lidar_ph["cx"]),
                float(lidar_ph["cy"]),
                z_top + float(lidar_ph["h"]),
                float(lidar_ph["w"]) * 0.92,
                float(lidar_ph["d"]) * 0.92,
                0.38,
                14,
            )

        roof_props = rec.get("roof_props") or []
        if add_rooftop_life and roof_props:
            for rp in roof_props:
                if setback_h > 0.0 and setback_inner_safe is not None and setback_outer_ring is not None:
                    if _point_in_ring(float(rp["cx"]), float(rp["cy"]), setback_inner_safe):
                        z_rp = z_top + setback_h
                    elif not _point_in_ring(float(rp["cx"]), float(rp["cy"]), setback_outer_ring):
                        z_rp = z_top
                    else:
                        continue
                else:
                    z_rp = z_top
                if roof_prop_queue is not None:
                    roof_prop_queue.append((rp, z_rp))
                else:
                    _add_roof_prop_item(bm, rp, z_rp)
        elif not lidar_ph and setback_h == 0.0:
            if add_rooftop_life and 200.0 < area <= 900.0:
                _add_rooftop_life(
                    bm,
                    cx,
                    cy,
                    z_top,
                    area,
                    int(rec.get("palette_idx", 0)),
                    hvac_mat_idx,
                    parapet_mat_idx,
                    umbrella_mat_idx,
                )
            else:
                if area > 260.0:
                    _add_rooftop_box(bm, cx + 1.5, cy - 1.2, z_top, 3.2, 2.4, 1.5, hvac_mat_idx)
                if area > 900.0:
                    _add_rooftop_box(bm, cx - 4.0, cy + 3.0, z_top, 4.5, 3.5, 2.1, hvac_mat_idx)


def _pick_building_group_key(rec: dict, n_pal: int, n_glass: int, is_part: bool = False) -> tuple[str, int]:
    """Select material family ('facade', 'glass', 'parking', 'stadium') and slot index."""
    if rec.get("landmark_tag") == "petal_stadium":
        return "stadium", 0
    if rec.get("bldg_class") == "parking":
        return "parking", 0
    h = float(rec.get("height_m") or 0.0)
    area = float(rec.get("area_m2") or 0.0)
    pal_i = int(rec.get("palette_idx", 0))
    # Huge boxy exhibition halls / marts keep architectural masonry/facade instead of glass
    if area > 5000.0 and h < 90.0:
        return "facade", pal_i % n_pal
    if not is_part and ((h >= 58.0 and area <= 5000.0) or h >= 90.0) and n_glass > 0:
        return "glass", pal_i % n_glass
    if is_part and ((h >= 68.0 and area <= 5000.0) or h >= 90.0) and n_glass > 0:
        return "glass", pal_i % n_glass
    return "facade", pal_i % n_pal


def _build_buildings(
    scene_data: dict,
    mats: dict,
    ink_collection: bpy.types.Collection | None = None,
    add_rooftop_life: bool = False,
    bevel_buildings: float = 0.0,
    add_pictorial_trim: bool = False,
    diversify_roofs: bool = False,
) -> tuple[int, int]:
    """Batch buildings + building_parts by architectural material family."""
    facades = mats["facades"]
    glass_facades = mats.get("glass_facades") or facades
    n_pal = len(facades)
    n_glass = len(glass_facades)

    bms: dict[tuple[str, int], bmesh.types.BMesh] = {}
    mat_lookup: dict[tuple[str, int], bpy.types.Material] = {}
    for i, m in enumerate(facades):
        bms[("facade", i)] = bmesh.new()
        mat_lookup[("facade", i)] = m
    for i, m in enumerate(glass_facades):
        bms[("glass", i)] = bmesh.new()
        mat_lookup[("glass", i)] = m
    bms[("parking", 0)] = bmesh.new()
    mat_lookup[("parking", 0)] = mats.get("parking_facade", facades[0])
    bms[("stadium", 0)] = bmesh.new()
    mat_lookup[("stadium", 0)] = mats.get("stadium_shell", facades[0])

    part_family_by_id: dict[str, tuple[str, int]] = {}
    roof_prop_queue: list[tuple[dict, float]] = []
    b_count = 0
    for rec in scene_data.get("buildings", []):
        key = _pick_building_group_key(rec, n_pal, n_glass, is_part=False)
        part_family_by_id[str(rec.get("id") or "")] = key
        z_bot = float(rec["z_base"]) - 3.0
        z_top = float(rec["z_base"]) + float(rec["height_m"])
        _add_building_record_to_bm(
            bms[key],
            rec,
            z_bot,
            z_top,
            add_rooftop_life=add_rooftop_life,
            add_pictorial_trim=add_pictorial_trim,
            roof_prop_queue=roof_prop_queue if add_rooftop_life else None,
            diversify_roofs=diversify_roofs,
        )
        b_count += 1

    bp_count = 0
    for rec in scene_data.get("building_parts", []):
        pid = str(rec.get("id") or "")
        key = part_family_by_id.get(pid) or _pick_building_group_key(rec, n_pal, n_glass, is_part=True)
        z_bot = float(rec["z_base"]) + max(0.0, float(rec.get("min_height_m", 0.0))) - 0.5
        z_top = float(rec["z_base"]) + float(rec["height_m"])
        if z_top > z_bot + 0.5:
            _add_building_record_to_bm(bms[key], rec, z_bot, z_top, add_rooftop_life=False, diversify_roofs=diversify_roofs)
            bp_count += 1

    for (fam, idx_g), bm in bms.items():
        if len(bm.faces) > 0:
            bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
            mesh = bpy.data.meshes.new(f"Buildings_{fam}_{idx_g}_Mesh")
            bm.to_mesh(mesh)
            mesh.materials.append(mat_lookup[(fam, idx_g)])
            mesh.materials.append(mats["roof"])
            mesh.materials.append(mats["parapet"])
            mesh.materials.append(mats["hvac"])
            mesh.materials.append(mats.get("pitched_roof", mats["roof"]))
            mesh.materials.append(mats.get("gold_dome", mats["roof"]))
            mesh.materials.append(mats.get("stadium_rib", mats["roof"]))
            mesh.materials.append(mats.get("umbrella", mats["hvac"]))
            roof_styles_map = mats.get("roof_styles") or {}
            for rs_name in ("cream", "concrete", "terracotta", "slate", "charcoal", "green"):
                mesh.materials.append(roof_styles_map.get(rs_name, mats["roof"]))
            mesh.materials.append(mats.get("hvac_dark", mats["parapet"]))
            mesh.materials.append(mats.get("skylight_glass", mats["hvac"]))
            mesh.materials.append(mats.get("roof_garden", mats["park"]))
            mesh.materials.append(mats.get("wood_deck", mats["roof"]))
            umb_list = mats.get("umbrella_colors") or [mats.get("umbrella", mats["hvac"])]
            for u_i in (1, 2, 3):
                mesh.materials.append(umb_list[u_i % len(umb_list)])
            mesh.materials.append(mats.get("accent_red", mats.get("pitched_roof", mats["roof"])))
            mesh.materials.append(mats.get("accent_blue", mats.get("skylight_glass", mats.get("landmark_accent", mats["roof"]))))
            mesh.materials.append(mats.get("copper_green", mats["park"]))
            mesh.materials.append(mats.get("steel_light", mats["hvac"]))
            for extra_rs in ("white_membrane", "steel_blue", "copper_sage"):
                mesh.materials.append(roof_styles_map.get(extra_rs, mats["roof"]))
            obj = bpy.data.objects.new(f"Buildings_{fam}_{idx_g}", mesh)
            if bevel_buildings > 0.0:
                bev = obj.modifiers.new(name="ToyBevel", type="BEVEL")
                bev.width = float(bevel_buildings)
                bev.segments = 2
                bev.limit_method = "ANGLE"
                bev.angle_limit = math.radians(35.0)
                bev.use_clamp_overlap = True
            target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
            target_coll.objects.link(obj)
        bm.free()

    if add_rooftop_life and roof_prop_queue:
        rp_protos = _build_roof_prop_protos()
        bm_rp = bmesh.new()
        umb_col_base = 8
        for rp, z_rp in roof_prop_queue:
            cx_r = float(rp["cx"])
            cy_r = float(rp["cy"])
            w_r = float(rp["w"])
            d_r = float(rp["d"])
            h_r = float(rp["h"])
            ang_r = float(rp.get("angle", 0.0))
            ca_r, sa_r = math.cos(ang_r), math.sin(ang_r)
            kind_r = str(rp.get("kind") or "hvac_bank")
            col_slot = umb_col_base + (int(rp.get("color_idx", 0)) % 4)
            remap = {-1: col_slot}
            if kind_r == "water_tower":
                r_sc = min(w_r, d_r)
                _stamp_proto_parts(bm_rp, rp_protos["water_tower"], cx_r, cy_r, z_rp, ca_r, sa_r, r_sc, r_sc, h_r, remap)
            elif kind_r == "garden":
                _stamp_proto_parts(bm_rp, rp_protos["garden"], cx_r, cy_r, z_rp, ca_r, sa_r, w_r, d_r, h_r, remap)
                ox_l, oy_l = 0.22 * w_r, -0.18 * d_r
                ux = cx_r + ox_l * ca_r - oy_l * sa_r
                uy = cy_r + ox_l * sa_r + oy_l * ca_r
                u_sc = min(1.55, w_r * 0.28)
                _stamp_proto_parts(bm_rp, rp_protos["garden_umbrella"], ux, uy, z_rp + 0.26, ca_r, sa_r, u_sc, u_sc, 1.0, remap)
            else:
                proto = rp_protos.get(kind_r, rp_protos["hvac_bank"])
                _stamp_proto_parts(bm_rp, proto, cx_r, cy_r, z_rp, ca_r, sa_r, w_r, d_r, h_r, remap)
        if len(bm_rp.faces) > 0:
            bmesh.ops.recalc_face_normals(bm_rp, faces=bm_rp.faces)
            rp_mesh = bpy.data.meshes.new("Roof_Props_Mesh")
            bm_rp.to_mesh(rp_mesh)
            umb_list_rp = mats.get("umbrella_colors") or [mats.get("umbrella", mats["hvac"])]
            for m_rp in (
                mats["hvac"],
                mats["parapet"],
                mats.get("hvac_dark", mats["parapet"]),
                mats.get("skylight_glass", mats["hvac"]),
                mats.get("roof_garden", mats["park"]),
                mats.get("wood_deck", mats["roof"]),
                mats.get("solar_panel", mats.get("hvac_dark", mats["parapet"])),
                mats.get("steel_light", mats["hvac"]),
                umb_list_rp[0 % len(umb_list_rp)],
                umb_list_rp[1 % len(umb_list_rp)],
                umb_list_rp[2 % len(umb_list_rp)],
                umb_list_rp[3 % len(umb_list_rp)],
            ):
                rp_mesh.materials.append(m_rp)
            # Keep small rooftop props outside heavy Freestyle ink tracing for faster clean roofs
            bpy.context.scene.collection.objects.link(bpy.data.objects.new("Roof_Props", rp_mesh))
        bm_rp.free()

    return b_count, bp_count


def _add_oriented_box(
    bm: bmesh.types.BMesh,
    center: Vector,
    angle_rad: float,
    sx: float,
    sy: float,
    sz: float,
    mat_idx: int = 0,
) -> None:
    mat = Matrix.Translation(center) @ Matrix.Rotation(angle_rad, 4, "Z") @ Matrix.Diagonal((sx, sy, sz, 1.0))
    res = bmesh.ops.create_cube(bm, size=1.0, matrix=mat)
    for f in set(f for v in res["verts"] for f in v.link_faces):
        f.material_index = mat_idx


def _extract_bm_parts(bm: bmesh.types.BMesh) -> tuple[list[tuple[float, float, float]], list[tuple[int, ...]]]:
    """Extract raw vertex/face templates from a temporary prototype bmesh and free it."""
    bm.verts.index_update()
    verts = [(v.co.x, v.co.y, v.co.z) for v in bm.verts]
    faces = [tuple(v.index for v in f.verts) for f in bm.faces]
    bm.free()
    return verts, faces


def _stamp_proto(
    bm: bmesh.types.BMesh,
    verts_tpl: list[tuple[float, float, float]],
    faces_tpl: list[tuple[int, ...]],
    x: float,
    y: float,
    z: float,
    ca: float = 1.0,
    sa: float = 0.0,
    sc: float = 1.0,
    mat_idx: int = 0,
) -> None:
    """Stamp a cached prototype geometry into a bmesh in O(1) vertices/faces."""
    new_vs = [
        bm.verts.new((x + (vx * ca - vy * sa) * sc, y + (vx * sa + vy * ca) * sc, z + vz * sc))
        for vx, vy, vz in verts_tpl
    ]
    for f_idx in faces_tpl:
        try:
            f = bm.faces.new(tuple(new_vs[i] for i in f_idx))
            if mat_idx != 0:
                f.material_index = mat_idx
        except ValueError:
            pass


def _stamp_proto_parts(
    bm: bmesh.types.BMesh,
    parts: list[tuple[list[tuple[float, float, float]], list[tuple[int, ...]], int]],
    x: float,
    y: float,
    z: float,
    ca: float = 1.0,
    sa: float = 0.0,
    sx: float = 1.0,
    sy: float = 1.0,
    sz: float = 1.0,
    slot_remap: dict[int, int] | None = None,
) -> None:
    """Stamp a multi-material, non-uniformly scaled prototype into a bmesh."""
    for verts_tpl, faces_tpl, raw_slot in parts:
        mat_idx = slot_remap.get(raw_slot, raw_slot) if slot_remap else raw_slot
        new_vs = [
            bm.verts.new((x + (vx * sx) * ca - (vy * sy) * sa, y + (vx * sx) * sa + (vy * sy) * ca, z + vz * sz))
            for vx, vy, vz in verts_tpl
        ]
        for f_idx in faces_tpl:
            try:
                f = bm.faces.new(tuple(new_vs[i] for i in f_idx))
                if mat_idx != 0:
                    f.material_index = mat_idx
            except ValueError:
                pass


def _box_part(
    cx: float,
    cy: float,
    z_bot: float,
    w: float,
    d: float,
    h: float,
    mat_idx: int,
    tilt_x_rad: float = 0.0,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, ...]], int]:
    """Build one unit-normalized box part with optional local X tilt."""
    bm = bmesh.new()
    m = Matrix.Translation((cx, cy, z_bot + h * 0.5))
    if tilt_x_rad != 0.0:
        m = m @ Matrix.Rotation(tilt_x_rad, 4, "X")
    m = m @ Matrix.Diagonal((w, d, h, 1.0))
    bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    verts, faces = _extract_bm_parts(bm)
    return verts, faces, mat_idx


def _build_roof_prop_protos() -> dict[str, list[tuple[list[tuple[float, float, float]], list[tuple[int, ...]], int]]]:
    """Pre-build normalized rooftop mechanical, skylight, solar, garden, and water-tower prototypes.

    Material slots: 0=hvac, 1=parapet, 2=hvac_dark, 3=skylight_glass,
    4=roof_garden, 5=wood_deck, 6=solar_panel, 7=steel_light, -1=umbrella remap.
    """
    protos: dict[str, list] = {}

    # 1. Asymmetric HVAC bank (3 units + offset duct header)
    hvac_parts = [_box_part(0.0, 0.0, 0.0, 0.96, 0.96, 0.18, 0)]
    for u_i in range(3):
        ux = -0.39 + 0.78 * ((u_i + 0.5) / 3.0)
        hvac_parts.append(_box_part(ux, 0.05, 0.18, 0.21, 0.68, 0.68, 0))
        hvac_parts.append(_box_part(ux, 0.05, 0.86, 0.18, 0.58, 0.14, 2))
    hvac_parts.append(_box_part(0.0, -0.34, 0.18, 0.86, 0.18, 0.34, 1))
    protos["hvac_bank"] = hvac_parts

    # 2. Atrium skylight with frame and raised glass mullion
    protos["skylight"] = [
        _box_part(0.0, 0.0, 0.0, 1.0, 1.0, 0.34, 1),
        _box_part(0.0, 0.0, 0.34, 0.82, 0.76, 0.54, 3),
        _box_part(0.0, 0.0, 0.88, 0.84, 0.08, 0.12, 1),
    ]

    # 3. Asymmetric stairwell / elevator bulkhead
    protos["bulkhead"] = [
        _box_part(0.0, 0.0, 0.0, 0.94, 0.94, 0.78, 0),
        _box_part(0.0, 0.0, 0.78, 1.0, 1.0, 0.12, 1),
        _box_part(0.18, -0.14, 0.90, 0.38, 0.38, 0.12, 2),
    ]

    # 4. Garden terrace deck + offset planter (paired with circular umbrella)
    protos["garden"] = [
        _box_part(0.0, 0.0, 0.0, 1.0, 1.0, 0.36, 5),
        _box_part(-0.10, 0.06, 0.36, 0.70, 0.70, 0.48, 4),
    ]
    bm_u = bmesh.new()
    bmesh.ops.create_cone(bm_u, cap_ends=True, cap_tris=False, segments=8, radius1=1.0, radius2=0.07, depth=0.80, matrix=_translate_matrix(0.0, 0.0, 2.0))
    uv, uf = _extract_bm_parts(bm_u)
    protos["garden_umbrella"] = [
        _box_part(0.0, 0.0, 0.0, 0.20, 0.20, 1.85, 1),
        (uv, uf, -1),
    ]

    # 5. Solar panel bank (3 tilted photovoltaic rows on light aluminum racks)
    solar_parts = [
        _box_part(-0.34, 0.0, 0.0, 0.08, 0.94, 0.16, 7),
        _box_part(0.34, 0.0, 0.0, 0.08, 0.94, 0.16, 7),
    ]
    for row_y in (-0.30, 0.0, 0.30):
        solar_parts.append(_box_part(0.0, row_y + 0.06, 0.16, 0.92, 0.08, 0.38, 7))
        solar_parts.append(_box_part(0.0, row_y, 0.42, 0.94, 0.26, 0.14, 6, tilt_x_rad=-0.42))
    protos["solar_array"] = solar_parts

    # 6. Circular water tower on 4 steel legs
    wt_parts = []
    for sx_l in (-0.26, 0.26):
        for sy_l in (-0.26, 0.26):
            wt_parts.append(_box_part(sx_l, sy_l, 0.0, 0.08, 0.08, 0.34, 1))
    bm_wt = bmesh.new()
    bmesh.ops.create_cone(bm_wt, cap_ends=True, cap_tris=False, segments=10, radius1=0.40, radius2=0.40, depth=0.46, matrix=_translate_matrix(0.0, 0.0, 0.55))
    wtv, wtf = _extract_bm_parts(bm_wt)
    wt_parts.append((wtv, wtf, 0))
    bm_wc = bmesh.new()
    bmesh.ops.create_cone(bm_wc, cap_ends=True, cap_tris=False, segments=10, radius1=0.44, radius2=0.04, depth=0.22, matrix=_translate_matrix(0.0, 0.0, 0.89))
    wcv, wcf = _extract_bm_parts(bm_wc)
    wt_parts.append((wcv, wcf, -1))
    protos["water_tower"] = wt_parts

    return protos


def _build_car_proto() -> tuple[
    list[tuple[float, float, float]],
    list[tuple[int, ...]],
    list[tuple[float, float, float]],
    list[tuple[int, ...]],
]:
    """Build reusable single-car body + cabin prototype geometry for O(1) stamping."""
    bm_b = bmesh.new()
    res_b = bmesh.ops.create_cube(bm_b, size=1.0, matrix=Matrix.Translation((0.0, 0.0, 0.55)) @ Matrix.Diagonal((4.2, 2.0, 1.1, 1.0)))
    bm_b.verts.index_update()
    body_v = [(v.co.x, v.co.y, v.co.z) for v in bm_b.verts]
    body_f = [tuple(v.index for v in f.verts) for f in bm_b.faces]
    bm_b.free()

    bm_c = bmesh.new()
    bmesh.ops.create_cube(bm_c, size=1.0, matrix=Matrix.Translation((0.0, 0.0, 1.50)) @ Matrix.Diagonal((2.2, 1.7, 0.8, 1.0)))
    bm_c.verts.index_update()
    cab_v = [(v.co.x, v.co.y, v.co.z) for v in bm_c.verts]
    cab_f = [tuple(v.index for v in f.verts) for f in bm_c.faces]
    bm_c.free()
    return body_v, body_f, cab_v, cab_f


def _build_street_life(
    scene_data: dict,
    mats: dict,
    ink_collection: bpy.types.Collection | None = None,
    street_life_collection: bpy.types.Collection | None = None,
) -> int:
    """Add crosswalks, moving/parked vehicles, sidewalk streetlamps, and plaza patios."""
    roads = [r for r in scene_data.get("roads", []) if r.get("group") == "road_major"]
    tram_lines = scene_data.get("tram_lines") or []
    parked_cars = scene_data.get("parked_cars") or []
    plaza_props = scene_data.get("plaza_props") or []
    if not roads and not tram_lines and not parked_cars and not plaza_props:
        return 0

    bm_cross = bmesh.new()
    vehicle_mats = mats.get("vehicle_colors") or [mats["road_dash"]]
    bm_cars = [bmesh.new() for _ in range(len(vehicle_mats))]
    bm_buses = bmesh.new()
    bm_lamp_posts = bmesh.new()
    bm_lamp_globes = bmesh.new()
    bm_plaza_wood = bmesh.new()
    umb_mats = mats.get("umbrella_colors") or [mats.get("umbrella", mats["road_dash"])]
    bm_plaza_umbs = [bmesh.new() for _ in range(len(umb_mats))]

    cabin_mat = mats.get("vehicle_cabin", mats["roof"])
    bus_body_mat = mats.get("bus_body", vehicle_mats[0])
    bus_stripe_mat = mats.get("bus_stripe", mats["road_dash"])

    # Streetlamp prototypes for O(N) sidewalk stamping
    tmp_p = bmesh.new()
    bmesh.ops.create_cone(
        tmp_p,
        cap_ends=True,
        cap_tris=False,
        segments=6,
        radius1=0.18,
        radius2=0.12,
        depth=4.4,
        matrix=_translate_matrix(0.0, 0.0, 2.2),
    )
    tmp_p.verts.index_update()
    pole_verts = [(v.co.x, v.co.y, v.co.z) for v in tmp_p.verts]
    pole_faces = [tuple(v.index for v in f.verts) for f in tmp_p.faces]
    tmp_p.free()

    tmp_g = bmesh.new()
    bmesh.ops.create_icosphere(
        tmp_g,
        subdivisions=1,
        radius=0.42,
        matrix=_translate_matrix(0.0, 0.0, 4.65),
    )
    tmp_g.verts.index_update()
    globe_verts = [(v.co.x, v.co.y, v.co.z) for v in tmp_g.verts]
    globe_faces = [tuple(v.index for v in f.verts) for f in tmp_g.faces]
    tmp_g.free()

    car_body_v, car_body_f, car_cab_v, car_cab_f = _build_car_proto()
    bus_body_v, bus_body_f, _ = _box_part(0.0, 0.0, 0.835, 10.2, 2.5, 2.65, 0)
    bus_stripe_v, bus_stripe_f, _ = _box_part(0.0, 0.0, 3.44, 8.8, 1.8, 0.16, 1)
    tram_bot_v, tram_bot_f, _ = _box_part(0.0, 0.0, 1.025, 14.5, 2.6, 1.65, 0)
    tram_top_v, tram_top_f, _ = _box_part(0.0, 0.0, 2.575, 14.0, 2.45, 0.95, 1)
    tram_roof_v, tram_roof_f, _ = _box_part(0.0, 0.0, 3.545, 6.0, 1.4, 0.35, 2)
    patio_tbl_v, patio_tbl_f, _ = _box_part(0.0, 0.0, 0.09, 1.6, 1.6, 0.72, 0)
    patio_pole_v, patio_pole_f, _ = _box_part(0.0, 0.0, 0.0, 0.16, 0.16, 2.1, 0)
    bench_v, bench_f, _ = _box_part(0.0, 0.0, 0.005, 2.4, 0.85, 0.75, 0)
    bm_pu = bmesh.new()
    bmesh.ops.create_cone(bm_pu, cap_ends=True, cap_tris=False, segments=8, radius1=1.65, radius2=0.12, depth=0.85, matrix=_translate_matrix(0.0, 0.0, 2.25))
    patio_umb_v, patio_umb_f = _extract_bm_parts(bm_pu)

    max_total_cars = int(scene_data.get("max_total_cars", 1000))
    moving_car_cands: list[tuple[float, float, float, float]] = []

    veh_count = 0
    for r_idx, r in enumerate(roads):
        coords = r.get("coords") or []
        if len(coords) < 2:
            continue

        cum = [0.0]
        for i in range(len(coords) - 1):
            dx = coords[i + 1][0] - coords[i][0]
            dy = coords[i + 1][1] - coords[i][1]
            cum.append(cum[-1] + math.hypot(dx, dy))
        total_len = cum[-1]
        if total_len < 12.0:
            continue

        def _sample_along(dist: float) -> tuple[float, float, float, float]:
            dist = min(total_len, max(0.0, dist))
            for i in range(len(cum) - 1):
                if cum[i + 1] >= dist or i == len(cum) - 2:
                    span = max(1e-5, cum[i + 1] - cum[i])
                    t = (dist - cum[i]) / span
                    x = coords[i][0] + (coords[i + 1][0] - coords[i][0]) * t
                    y = coords[i][1] + (coords[i + 1][1] - coords[i][1]) * t
                    z = coords[i][2] + (coords[i + 1][2] - coords[i][2]) * t
                    ang = math.atan2(coords[i + 1][1] - coords[i][1], coords[i + 1][0] - coords[i][0])
                    return x, y, z, ang
            return coords[-1][0], coords[-1][1], coords[-1][2], 0.0

        is_mway = r.get("road_class") == "motorway"
        if total_len >= 30.0 and not is_mway:
            for cw_dist in (5.0, total_len - 5.0):
                cx, cy, cz, ang = _sample_along(cw_dist)
                nx, ny = -math.sin(ang), math.cos(ang)
                for k in range(-2, 3):
                    lat = k * 1.45
                    _add_oriented_box(
                        bm_cross,
                        Vector((cx + nx * lat, cy + ny * lat, cz + 0.92)),
                        ang,
                        3.2,
                        0.65,
                        0.08,
                        0,
                    )

        if total_len >= 24.0 and not is_mway:
            d_l = 12.0 + (r_idx % 2) * 6.0
            lamp_step = 0
            while d_l <= total_len - 10.0:
                lx, ly, lz, ang = _sample_along(d_l)
                nx, ny = -math.sin(ang), math.cos(ang)
                sides = (-1.0, 1.0) if total_len >= 60.0 else ((1.0 if (r_idx + lamp_step) % 2 == 0 else -1.0),)
                for side in sides:
                    sx_p = lx + nx * 6.3 * side
                    sy_p = ly + ny * 6.3 * side
                    sz_p = lz + 0.55
                    _stamp_proto(bm_lamp_posts, pole_verts, pole_faces, sx_p, sy_p, sz_p)
                    _stamp_proto(bm_lamp_globes, globe_verts, globe_faces, sx_p, sy_p, sz_p)
                lamp_step += 1
                d_l += 26.0

        if total_len >= 26.0:
            d = 14.0 + (r_idx % 3) * 8.0
            step_idx = 0
            while d <= total_len - 12.0:
                vx, vy, vz, ang = _sample_along(d)
                lane_sign = 1.0 if ((r_idx + step_idx) % 2 == 0) else -1.0
                nx, ny = -math.sin(ang), math.cos(ang)
                px = vx + nx * 1.9 * lane_sign
                py = vy + ny * 1.9 * lane_sign

                moving_car_cands.append((px, py, vz, ang))
                step_idx += 1
                d += 68.0

    # Enforce hard <= max_total_cars cap across moving + parked cars using O(1) prototype stamping
    moving_budget = max(0, max_total_cars - len(parked_cars))
    if len(moving_car_cands) > moving_budget and moving_budget > 0:
        stride_idxs = [int(k * len(moving_car_cands) / moving_budget) for k in range(moving_budget)]
        moving_car_cands = [moving_car_cands[i] for i in stride_idxs]
    elif moving_budget == 0:
        moving_car_cands = []

    for idx_m, (px, py, vz, ang) in enumerate(moving_car_cands):
        c_idx = idx_m % len(bm_cars)
        ca, sa = math.cos(ang), math.sin(ang)
        _stamp_proto(bm_cars[c_idx], car_body_v, car_body_f, px, py, vz + 0.86, ca, sa, 1.0, mat_idx=0)
        _stamp_proto(bm_cars[c_idx], car_cab_v, car_cab_f, px, py, vz + 0.86, ca, sa, 1.0, mat_idx=1)
        veh_count += 1

    # Streetcars resting along tram lines
    bm_trams = bmesh.new()
    tram_pts_placed: list[tuple[float, float]] = []
    for t_rec in tram_lines:
        t_coords = t_rec.get("coords") or []
        if len(t_coords) < 2:
            continue
        t_cum = [0.0]
        for i in range(len(t_coords) - 1):
            t_cum.append(t_cum[-1] + math.hypot(t_coords[i + 1][0] - t_coords[i][0], t_coords[i + 1][1] - t_coords[i][1]))
        t_len = t_cum[-1]
        if t_len < 30.0:
            continue
        for frac in (0.35, 0.72) if t_len > 140.0 else (0.50,):
            target_d = t_len * frac
            for i in range(len(t_cum) - 1):
                if t_cum[i + 1] >= target_d or i == len(t_cum) - 2:
                    span = max(1e-5, t_cum[i + 1] - t_cum[i])
                    t_u = (target_d - t_cum[i]) / span
                    tx = t_coords[i][0] + (t_coords[i + 1][0] - t_coords[i][0]) * t_u
                    ty = t_coords[i][1] + (t_coords[i + 1][1] - t_coords[i][1]) * t_u
                    tz = t_coords[i][2] + (t_coords[i + 1][2] - t_coords[i][2]) * t_u
                    t_ang = math.atan2(t_coords[i + 1][1] - t_coords[i][1], t_coords[i + 1][0] - t_coords[i][0])
                    if any((tx - ox) ** 2 + (ty - oy) ** 2 < (45.0 * 45.0) for ox, oy in tram_pts_placed):
                        break
                    tram_pts_placed.append((tx, ty))
                    ca_t, sa_t = math.cos(t_ang), math.sin(t_ang)
                    _stamp_proto(bm_trams, tram_bot_v, tram_bot_f, tx, ty, tz, ca_t, sa_t, 1.0, mat_idx=0)
                    _stamp_proto(bm_trams, tram_top_v, tram_top_f, tx, ty, tz, ca_t, sa_t, 1.0, mat_idx=1)
                    _stamp_proto(bm_trams, tram_roof_v, tram_roof_f, tx, ty, tz, ca_t, sa_t, 1.0, mat_idx=2)
                    veh_count += 1
                    break

    for px, py, pz, ang, col_i in parked_cars:
        c_idx = int(col_i) % len(bm_cars)
        ca, sa = math.cos(ang), math.sin(ang)
        _stamp_proto(bm_cars[c_idx], car_body_v, car_body_f, px, py, pz + 0.52, ca, sa, 1.0, mat_idx=0)
        _stamp_proto(bm_cars[c_idx], car_cab_v, car_cab_f, px, py, pz + 0.52, ca, sa, 1.0, mat_idx=1)
        veh_count += 1

    for pp in plaza_props:
        px, py, pz = float(pp["x"]), float(pp["y"]), float(pp["z"]) + 0.40
        ang = float(pp.get("ang", 0.0))
        ca_pl, sa_pl = math.cos(ang), math.sin(ang)
        if pp.get("kind") == "patio":
            _stamp_proto(bm_plaza_wood, patio_tbl_v, patio_tbl_f, px, py, pz, ca_pl, sa_pl, 1.0, mat_idx=0)
            c_idx = int(pp.get("color_idx", 0)) % len(bm_plaza_umbs)
            _stamp_proto(bm_lamp_posts, patio_pole_v, patio_pole_f, px, py, pz, 1.0, 0.0, 1.0, mat_idx=0)
            _stamp_proto(bm_plaza_umbs[c_idx], patio_umb_v, patio_umb_f, px, py, pz, 1.0, 0.0, 1.0, mat_idx=0)
        else:
            _stamp_proto(bm_plaza_wood, bench_v, bench_f, px, py, pz, ca_pl, sa_pl, 1.0, mat_idx=0)

    scene_coll = street_life_collection if street_life_collection is not None else bpy.context.scene.collection

    if len(bm_cross.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_cross, faces=bm_cross.faces)
        mc = bpy.data.meshes.new("Crosswalks_Mesh")
        bm_cross.to_mesh(mc)
        mc.materials.append(mats["road_dash"])
        scene_coll.objects.link(bpy.data.objects.new("Crosswalks", mc))
    bm_cross.free()

    if len(bm_lamp_posts.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_lamp_posts, faces=bm_lamp_posts.faces)
        mlp = bpy.data.meshes.new("Streetlamp_Posts_Mesh")
        bm_lamp_posts.to_mesh(mlp)
        mlp.materials.append(mats.get("lamp_post", mats["rail"]))
        scene_coll.objects.link(bpy.data.objects.new("Streetlamp_Posts", mlp))
    bm_lamp_posts.free()

    if len(bm_lamp_globes.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_lamp_globes, faces=bm_lamp_globes.faces)
        mlg = bpy.data.meshes.new("Streetlamp_Globes_Mesh")
        bm_lamp_globes.to_mesh(mlg)
        mlg.materials.append(mats.get("lamp_glow", mats["road_dash"]))
        scene_coll.objects.link(bpy.data.objects.new("Streetlamp_Globes", mlg))
    bm_lamp_globes.free()

    # Keep vehicles and street props out of Freestyle Ink_Outline for 3x-5x faster contour pass
    if len(bm_plaza_wood.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_plaza_wood, faces=bm_plaza_wood.faces)
        mpw = bpy.data.meshes.new("Plaza_Wood_Mesh")
        bm_plaza_wood.to_mesh(mpw)
        mpw.materials.append(mats.get("wood_deck", mats["roof"]))
        scene_coll.objects.link(bpy.data.objects.new("Plaza_Wood", mpw))
    bm_plaza_wood.free()

    for idx_u, bm_u in enumerate(bm_plaza_umbs):
        if len(bm_u.faces) > 0:
            bmesh.ops.recalc_face_normals(bm_u, faces=bm_u.faces)
            mu = bpy.data.meshes.new(f"Plaza_Umbrellas_{idx_u}_Mesh")
            bm_u.to_mesh(mu)
            mu.materials.append(umb_mats[idx_u])
            scene_coll.objects.link(bpy.data.objects.new(f"Plaza_Umbrellas_{idx_u}", mu))
        bm_u.free()

    for idx_c, bm_c in enumerate(bm_cars):
        if len(bm_c.faces) > 0:
            bmesh.ops.recalc_face_normals(bm_c, faces=bm_c.faces)
            mesh = bpy.data.meshes.new(f"Cars_{idx_c}_Mesh")
            bm_c.to_mesh(mesh)
            mesh.materials.append(vehicle_mats[idx_c])
            mesh.materials.append(cabin_mat)
            scene_coll.objects.link(bpy.data.objects.new(f"Cars_{idx_c}", mesh))
        bm_c.free()

    if len(bm_buses.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_buses, faces=bm_buses.faces)
        mb = bpy.data.meshes.new("Buses_Mesh")
        bm_buses.to_mesh(mb)
        mb.materials.append(bus_body_mat)
        mb.materials.append(bus_stripe_mat)
        scene_coll.objects.link(bpy.data.objects.new("Buses", mb))
    bm_buses.free()

    if len(bm_trams.faces) > 0:
        bmesh.ops.recalc_face_normals(bm_trams, faces=bm_trams.faces)
        mtr = bpy.data.meshes.new("Streetcars_Mesh")
        bm_trams.to_mesh(mtr)
        mtr.materials.append(mats.get("steel_light", mats["roof"]))
        mtr.materials.append(mats.get("transit_stripe_1", bus_body_mat))
        mtr.materials.append(mats.get("parapet", mats["rail"]))
        scene_coll.objects.link(bpy.data.objects.new("Streetcars", mtr))
    bm_trams.free()

    return veh_count


def _build_trees(
    trees: list[list[float]],
    mats: dict,
    tree_style: str = "icosphere",
    ink_collection: bpy.types.Collection | None = None,
    biome: str = "temperate",
) -> int:
    """Build low-poly or multi-species botanical trees batched by crown material + trunk mesh."""
    if not trees:
        return 0
    crowns = mats["tree_crowns"]
    n_var = len(crowns)
    bm_crowns = [bmesh.new() for _ in range(n_var)]
    bm_trunks = bmesh.new()

    crown_protos: list[tuple[list[tuple[float, float, float]], list[tuple[int, ...]]]] = []
    trunk_verts: list[tuple[float, float, float]] = []
    trunk_faces: list[tuple[int, ...]] = []
    if tree_style == "lush_cluster":
        # Species 0: Broad Southern Oak (4-puff rounded wide canopy)
        tmp_0 = bmesh.new()
        for r_p, pos_p in (
            (2.8, (0.0, 0.0, 4.4)),
            (2.1, (1.65, 0.1, 4.0)),
            (1.9, (-1.2, 1.1, 3.9)),
            (1.7, (-0.7, -1.4, 4.1)),
        ):
            bmesh.ops.create_icosphere(tmp_0, subdivisions=1, radius=r_p, matrix=_translate_matrix(*pos_p))
        tmp_0.verts.index_update()
        crown_protos.append(([(v.co.x, v.co.y, v.co.z) for v in tmp_0.verts], [tuple(v.index for v in f.verts) for f in tmp_0.faces]))
        tmp_0.free()

        # Species 1: Tall upright Magnolia / Cypress (tapered vertical 3-puff)
        tmp_1 = bmesh.new()
        for r_p, pos_p in (
            (2.2, (0.0, 0.0, 3.2)),
            (1.9, (0.15, -0.1, 5.1)),
            (1.3, (-0.1, 0.1, 6.7)),
        ):
            bmesh.ops.create_icosphere(tmp_1, subdivisions=1, radius=r_p, matrix=_translate_matrix(*pos_p))
        tmp_1.verts.index_update()
        crown_protos.append(([(v.co.x, v.co.y, v.co.z) for v in tmp_1.verts], [tuple(v.index for v in f.verts) for f in tmp_1.faces]))
        tmp_1.free()

        # Species 2: Wide asymmetrical Park Elm (3-puff spread)
        tmp_2 = bmesh.new()
        for r_p, pos_p in (
            (2.6, (0.4, 0.2, 4.3)),
            (2.2, (-1.5, -0.3, 4.0)),
            (1.8, (0.8, -1.3, 4.9)),
        ):
            bmesh.ops.create_icosphere(tmp_2, subdivisions=1, radius=r_p, matrix=_translate_matrix(*pos_p))
        crown_protos.append(_extract_bm_parts(tmp_2))

        # Species 3: Layered Pine / Conifer (3 stacked tapered cones)
        tmp_3 = bmesh.new()
        for z_c, r1_c, r2_c, dep_c in (
            (2.9, 2.35, 0.85, 2.3),
            (4.4, 1.85, 0.55, 2.1),
            (5.8, 1.30, 0.12, 1.8),
        ):
            bmesh.ops.create_cone(
                tmp_3, cap_ends=True, cap_tris=False, segments=7, radius1=r1_c, radius2=r2_c, depth=dep_c,
                matrix=_translate_matrix(0.0, 0.0, z_c),
            )
        crown_protos.append(_extract_bm_parts(tmp_3))

        # Species 4: Compact Ornamental / Dogwood-Cherry (tighter low 4-puff cluster)
        tmp_4 = bmesh.new()
        for r_p, pos_p in (
            (1.9, (0.0, 0.0, 3.6)),
            (1.5, (1.15, -0.3, 3.2)),
            (1.45, (-0.95, 0.75, 3.3)),
            (1.35, (0.2, 1.05, 3.9)),
        ):
            bmesh.ops.create_icosphere(tmp_4, subdivisions=1, radius=r_p, matrix=_translate_matrix(*pos_p))
        crown_protos.append(_extract_bm_parts(tmp_4))

        tmp_t = bmesh.new()
        bmesh.ops.create_cone(
            tmp_t,
            cap_ends=True,
            cap_tris=False,
            segments=7,
            radius1=0.58,
            radius2=0.42,
            depth=3.0,
            matrix=_translate_matrix(0.0, 0.0, 1.5),
        )
        trunk_verts, trunk_faces = _extract_bm_parts(tmp_t)

        # Coastal Palm prototype (for coastal biome cities — needs visual testing on Pensacola)
        palm_trunk_verts: list[tuple[float, float, float]] = []
        palm_trunk_faces: list[tuple[int, ...]] = []
        palm_crown_verts: list[tuple[float, float, float]] = []
        palm_crown_faces: list[tuple[int, ...]] = []
        if biome == "coastal":
            tmp_pt = bmesh.new()
            bmesh.ops.create_cone(
                tmp_pt, cap_ends=True, cap_tris=False, segments=6, radius1=0.38, radius2=0.22, depth=6.6,
                matrix=_translate_matrix(0.25, 0.0, 3.3),
            )
            palm_trunk_verts, palm_trunk_faces = _extract_bm_parts(tmp_pt)

            tmp_pc = bmesh.new()
            for p_ang in range(5):
                th = 2.0 * math.pi * p_ang / 5.0
                bmesh.ops.create_icosphere(
                    tmp_pc, subdivisions=1, radius=1.55,
                    matrix=Matrix.Translation((0.25 + math.cos(th) * 1.45, math.sin(th) * 1.45, 6.7)) @ Matrix.Diagonal((1.4, 0.75, 0.45, 1.0)),
                )
            bmesh.ops.create_icosphere(tmp_pc, subdivisions=1, radius=1.35, matrix=_translate_matrix(0.25, 0.0, 7.1))
            palm_crown_verts, palm_crown_faces = _extract_bm_parts(tmp_pc)
    else:
        is_lolli = tree_style == "graphic_lollipop"
        tmp_st = bmesh.new()
        bmesh.ops.create_cone(
            tmp_st,
            cap_ends=True,
            cap_tris=False,
            segments=6,
            radius1=0.55 if is_lolli else 0.45,
            radius2=0.40 if is_lolli else 0.35,
            depth=3.1 if is_lolli else 2.8,
            matrix=_translate_matrix(0.0, 0.0, 1.55 if is_lolli else 1.4),
        )
        trunk_verts, trunk_faces = _extract_bm_parts(tmp_st)

        tmp_sc = bmesh.new()
        bmesh.ops.create_icosphere(
            tmp_sc,
            subdivisions=1,
            radius=3.7 if is_lolli else 3.1,
            matrix=_translate_matrix(0.0, 0.0, 4.8 if is_lolli else 4.4),
        )
        crown_protos.append(_extract_bm_parts(tmp_sc))

    for x, y, z, scale, variant in trees:
        v_raw = int(variant)
        if n_var >= 6:
            v_idx = 5 if (v_raw % 12 == 11) else (v_raw % 5)
        else:
            v_idx = v_raw % n_var
        sc = float(scale)
        if tree_style == "lush_cluster":
            t_seed = int(hashlib.md5(f"{round(x, 1)}_{round(y, 1)}".encode("utf-8")).hexdigest()[:8], 16)
            ang = (t_seed % 360) * (math.pi / 180.0)
            ca, sa = math.cos(ang), math.sin(ang)
            if biome == "coastal" and (v_raw % 3 == 0) and palm_crown_verts:
                _stamp_proto(bm_trunks, palm_trunk_verts, palm_trunk_faces, x, y, z, ca, sa, sc)
                _stamp_proto(bm_crowns[v_idx], palm_crown_verts, palm_crown_faces, x, y, z, ca, sa, sc)
            else:
                _stamp_proto(bm_trunks, trunk_verts, trunk_faces, x, y, z, 1.0, 0.0, sc)
                p_idx = (v_raw // 12) % len(crown_protos)
                proto_verts, proto_faces = crown_protos[p_idx]
                _stamp_proto(bm_crowns[v_idx], proto_verts, proto_faces, x, y, z, ca, sa, sc)
        else:
            _stamp_proto(bm_trunks, trunk_verts, trunk_faces, x, y, z, 1.0, 0.0, sc)
            proto_verts, proto_faces = crown_protos[0]
            _stamp_proto(bm_crowns[v_idx], proto_verts, proto_faces, x, y, z, 1.0, 0.0, sc)

    target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection

    bmesh.ops.recalc_face_normals(bm_trunks, faces=bm_trunks.faces)
    m_tr = bpy.data.meshes.new("Tree_Trunks_Mesh")
    bm_trunks.to_mesh(m_tr)
    bm_trunks.free()
    m_tr.materials.append(mats["tree_trunk"])
    target_coll.objects.link(bpy.data.objects.new("Tree_Trunks", m_tr))

    for i, bm_c in enumerate(bm_crowns):
        if len(bm_c.faces) > 0:
            bmesh.ops.recalc_face_normals(bm_c, faces=bm_c.faces)
            mc = bpy.data.meshes.new(f"Tree_Crowns_{i}_Mesh")
            bm_c.to_mesh(mc)
            if tree_style == "lush_cluster" and len(mc.polygons) > 0:
                mc.polygons.foreach_set("use_smooth", [True] * len(mc.polygons))
            mc.materials.append(crowns[i])
            target_coll.objects.link(bpy.data.objects.new(f"Tree_Crowns_{i}", mc))
        bm_c.free()

    return len(trees)


def _translate_matrix(x: float, y: float, z: float):
    from mathutils import Matrix
    return Matrix.Translation((x, y, z))


def _add_strut(bm: bmesh.types.BMesh, p0: Vector, p1: Vector, half_r: float, mat_idx: int) -> None:
    """Create a 4-sided structural beam between 3D points p0 and p1."""
    vec = p1 - p0
    length = vec.length
    if length < 1e-4:
        return
    u = vec.normalized()
    ref = Vector((0.0, 0.0, 1.0)) if abs(u.z) < 0.9 else Vector((1.0, 0.0, 0.0))
    a = u.cross(ref).normalized() * half_r
    b = u.cross(a).normalized() * half_r
    ring0 = [bm.verts.new(p0 + s) for s in (a + b, -a + b, -a - b, a - b)]
    ring1 = [bm.verts.new(p1 + s) for s in (a + b, -a + b, -a - b, a - b)]
    for i in range(4):
        j = (i + 1) % 4
        try:
            f = bm.faces.new((ring0[i], ring0[j], ring1[j], ring1[i]))
            f.material_index = mat_idx
        except ValueError:
            pass
    try:
        f0 = bm.faces.new(tuple(reversed(ring0)))
        f0.material_index = mat_idx
        f1 = bm.faces.new(tuple(ring1))
        f1.material_index = mat_idx
    except ValueError:
        pass


def _add_ring_band(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    z_bot: float,
    z_top: float,
    r_outer: float,
    r_inner: float,
    mat_idx: int,
    segs: int = 20,
) -> None:
    """Create a solid 3D annular ring curb between r_inner and r_outer."""
    out_b = [bm.verts.new((cx + r_outer * math.cos(2 * math.pi * i / segs), cy + r_outer * math.sin(2 * math.pi * i / segs), z_bot)) for i in range(segs)]
    out_t = [bm.verts.new((cx + r_outer * math.cos(2 * math.pi * i / segs), cy + r_outer * math.sin(2 * math.pi * i / segs), z_top)) for i in range(segs)]
    in_b = [bm.verts.new((cx + r_inner * math.cos(2 * math.pi * i / segs), cy + r_inner * math.sin(2 * math.pi * i / segs), z_bot)) for i in range(segs)]
    in_t = [bm.verts.new((cx + r_inner * math.cos(2 * math.pi * i / segs), cy + r_inner * math.sin(2 * math.pi * i / segs), z_top)) for i in range(segs)]
    for i in range(segs):
        j = (i + 1) % segs
        for quad in (
            (out_b[i], out_b[j], out_t[j], out_t[i]),
            (in_t[i], in_t[j], in_b[j], in_b[i]),
            (out_t[i], out_t[j], in_t[j], in_t[i]),
        ):
            try:
                f = bm.faces.new(quad)
                f.material_index = mat_idx
            except ValueError:
                pass


def _build_special_landmarks(
    landmarks: list[dict],
    mats: dict,
    ink_collection: bpy.types.Collection | None = None,
) -> int:
    """Build generic procedural landmark & micro-district structures."""
    if not landmarks:
        return 0
    bm = bmesh.new()
    built = 0
    for lm in landmarks:
        l_type = lm.get("type")
        if l_type == "ferris_wheel":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            ang = float(lm.get("angle_rad", 0.0))
            ca, sa = math.cos(ang), math.sin(ang)
            R = min(25.0, max(16.0, (float(lm.get("height_m", 61.0)) - 6.0) / 2.0))
            z_hub = z_base + R + 6.0

            def _wpt(u: float, v: float, w: float) -> Vector:
                return Vector((cx + u * ca - v * sa, cy + u * sa + v * ca, w))

            n_seg = 24
            for v_side in (-1.45, 1.45):
                outer_pts = [
                    _wpt(R * math.cos(2 * math.pi * i / n_seg), v_side, z_hub + R * math.sin(2 * math.pi * i / n_seg))
                    for i in range(n_seg)
                ]
                inner_pts = [
                    _wpt(0.65 * R * math.cos(2 * math.pi * i / n_seg), v_side, z_hub + 0.65 * R * math.sin(2 * math.pi * i / n_seg))
                    for i in range(n_seg)
                ]
                hub_pt = _wpt(0.0, v_side, z_hub)
                for i in range(n_seg):
                    j = (i + 1) % n_seg
                    _add_strut(bm, outer_pts[i], outer_pts[j], 0.42, mat_idx=0)
                    _add_strut(bm, inner_pts[i], inner_pts[j], 0.25, mat_idx=0)
                    if i % 2 == 0:
                        _add_strut(bm, hub_pt, outer_pts[i], 0.20, mat_idx=0)

            n_gon = 18
            for i in range(n_gon):
                th = 2 * math.pi * i / n_gon
                gu, gw = R * math.cos(th), z_hub + R * math.sin(th)
                _add_strut(bm, _wpt(gu, -1.45, gw), _wpt(gu, 1.45, gw), 0.20, mat_idx=0)
                res = bmesh.ops.create_cube(bm, size=1.0)
                for v in res["verts"]:
                    v.co.x *= 1.8
                    v.co.y *= 2.1
                    v.co.z *= 2.0
                    lx, ly, lz = v.co.x + gu, v.co.y, v.co.z + gw - 1.3
                    v.co = _wpt(lx, ly, lz)
                for f in set(f for v in res["verts"] for f in v.link_faces):
                    f.material_index = 1

            _add_strut(bm, _wpt(0.0, -2.5, z_hub), _wpt(0.0, 2.5, z_hub), 0.75, mat_idx=0)
            for v_leg in (-2.3, 2.3):
                hub_end = _wpt(0.0, v_leg * 0.9, z_hub)
                _add_strut(bm, _wpt(-12.5, v_leg * 1.3, z_base - 1.5), hub_end, 0.55, mat_idx=0)
                _add_strut(bm, _wpt(12.5, v_leg * 1.3, z_base - 1.5), hub_end, 0.55, mat_idx=0)
            built += 1

        elif l_type == "ring_fountain":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            _add_ring_band(bm, cx, cy, z_base + 0.42, z_base + 1.12, 14.5, 13.2, mat_idx=4, segs=24)
            res_w = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=24, radius1=13.4, radius2=13.4, depth=0.35,
                matrix=_translate_matrix(cx, cy, z_base + 0.66),
            )
            for f in set(f for v in res_w["verts"] for f in v.link_faces):
                f.material_index = 2
            # 5 interlocking Olympic rings + white vertical water-jet spray plumes
            ring_offsets = [(-6.2, 2.4), (0.0, 2.4), (6.2, 2.4), (-3.1, -2.1), (3.1, -2.1)]
            for idx_r, (ox, oy) in enumerate(ring_offsets):
                rx, ry = cx + ox, cy + oy
                _add_ring_band(bm, rx, ry, z_base + 0.62, z_base + 1.32, 3.3, 2.65, mat_idx=1 if idx_r % 2 == 0 else 4, segs=16)
                for jp in range(4):
                    th = 2 * math.pi * jp / 4.0 + 0.4
                    jx = rx + 2.95 * math.cos(th)
                    jy = ry + 2.95 * math.sin(th)
                    jh = 3.2 if (idx_r + jp) % 2 == 0 else 2.2
                    res_j = bmesh.ops.create_cone(
                        bm, cap_ends=True, cap_tris=False, segments=6, radius1=0.48, radius2=0.10, depth=jh,
                        matrix=_translate_matrix(jx, jy, z_base + 1.12 + jh * 0.5),
                    )
                    for f in set(f for v in res_j["verts"] for f in v.link_faces):
                        f.material_index = 3
            built += 1

        elif l_type == "transit_canopy":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            ang = float(lm.get("angle_rad", 0.0))
            ca, sa = math.cos(ang), math.sin(ang)
            for cu, cv in ((-4.2, -2.2), (4.2, -2.2), (-4.2, 2.2), (4.2, 2.2)):
                px = cx + cu * ca - cv * sa
                py = cy + cu * sa + cv * ca
                _add_rooftop_box(bm, px, py, z_base + 0.45, 0.45, 0.45, 3.8, 5)
            _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_base + 4.45)), ang, 11.2, 6.2, 0.55, 10)
            _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_base + 4.95)), ang, 11.5, 6.5, 0.30, 7)
            _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_base + 5.25)), ang, 11.5, 6.5, 0.25, 8)
            _add_oriented_prisms_in_bm(bm, Vector((cx, cy, z_base + 5.50)), ang, 11.5, 6.5, 0.25, 9)
            built += 1

        elif l_type == "waterfront_pier":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            ang = float(lm.get("angle_rad", 0.0))
            pier_len = float(lm.get("length_m", 65.0))
            pier_w = 7.5
            ca, sa = math.cos(ang), math.sin(ang)
            nx, ny = -sa, ca
            _add_oriented_prisms_in_bm(bm, Vector((cx + (pier_len * 0.5) * ca, cy + (pier_len * 0.5) * sa, z_base + 1.45)), ang, pier_len, pier_w, 0.55, 12)
            for d_p in range(4, int(pier_len) + 1, 9):
                for side in (-1.0, 1.0):
                    px_p = cx + d_p * ca + side * (pier_w * 0.44) * nx
                    py_p = cy + d_p * sa + side * (pier_w * 0.44) * ny
                    _add_rooftop_box(bm, px_p, py_p, z_base - 1.5, 0.55, 0.55, 3.6, 4)
            built += 1

        elif l_type == "highway_gantry":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            ang = float(lm.get("angle_rad", 0.0))
            w_m = float(lm.get("width_m", 15.0))
            ca, sa = math.cos(ang), math.sin(ang)
            nx, ny = -sa, ca
            p_l = Vector((cx - nx * (w_m * 0.5), cy - ny * (w_m * 0.5), z_base + 0.5))
            p_r = Vector((cx + nx * (w_m * 0.5), cy + ny * (w_m * 0.5), z_base + 0.5))
            top_l = Vector((p_l.x, p_l.y, z_base + 8.0))
            top_r = Vector((p_r.x, p_r.y, z_base + 8.0))
            _add_strut(bm, p_l, top_l, 0.35, mat_idx=5)
            _add_strut(bm, p_r, top_r, 0.35, mat_idx=5)
            _add_strut(bm, top_l, top_r, 0.42, mat_idx=5)
            for s_off in (-3.2, 3.2):
                sx = cx + nx * s_off
                sy = cy + ny * s_off
                _add_oriented_prisms_in_bm(bm, Vector((sx, sy, z_base + 7.2)), ang, 0.45, 5.0, 2.3, 6)
                _add_oriented_prisms_in_bm(bm, Vector((sx, sy, z_base + 8.0)), ang, 0.52, 3.6, 0.38, 0)
            built += 1

        elif l_type == "park_fountain":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            _add_ring_band(bm, cx, cy, z_base + 0.20, z_base + 0.72, 3.9, 3.2, mat_idx=0, segs=14)
            res_p1 = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=14, radius1=3.3, radius2=3.3, depth=0.35,
                matrix=_translate_matrix(cx, cy, z_base + 0.40),
            )
            for f in set(f for v in res_p1["verts"] for f in v.link_faces):
                f.material_index = 2
            _add_ring_band(bm, cx, cy, z_base + 0.50, z_base + 1.25, 1.6, 1.1, mat_idx=0, segs=12)
            res_sp = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=8, radius1=0.65, radius2=0.12, depth=2.6,
                matrix=_translate_matrix(cx, cy, z_base + 2.4),
            )
            for f in set(f for v in res_sp["verts"] for f in v.link_faces):
                f.material_index = 3
            built += 1

    if len(bm.faces) > 0:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        mesh = bpy.data.meshes.new("Special_Landmarks_Mesh")
        bm.to_mesh(mesh)
        mesh.materials.append(mats.get("landmark_white", mats["roof"]))
        mesh.materials.append(mats.get("landmark_accent", mats["parapet"]))
        mesh.materials.append(mats.get("water", mats["roof"]))
        mesh.materials.append(mats.get("water_foam", mats["road_dash"]))
        mesh.materials.append(mats.get("parapet", mats["rail"]))
        mesh.materials.append(mats.get("steel_light", mats["hvac"]))
        mesh.materials.append(mats.get("sign_green", mats["park"]))
        mesh.materials.append(mats.get("transit_stripe_1", mats.get("landmark_accent", mats["roof"])))
        mesh.materials.append(mats.get("transit_stripe_2", mats.get("gold_dome", mats["roof"])))
        mesh.materials.append(mats.get("transit_stripe_3", mats.get("pitched_roof", mats["roof"])))
        mesh.materials.append(mats.get("skylight_glass", mats.get("landmark_accent", mats["roof"])))
        mesh.materials.append(mats.get("accent_red", mats.get("pitched_roof", mats["roof"])))
        mesh.materials.append(mats.get("pier_wood", mats.get("wood_deck", mats["roof"])))
        target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
        target_coll.objects.link(bpy.data.objects.new("Special_Landmarks", mesh))
    bm.free()
    return built


def _setup_locked_ortho_camera(scene: bpy.types.Scene, scene_data: dict) -> tuple[bpy.types.Object, float]:
    """Create the locked 45-degree isometric orthographic camera."""
    cam_data = bpy.data.cameras.new(name="IsoCamera")
    cam_data.type = "ORTHO"
    core_w, core_h = scene_data["core_size_m"]
    full_scale = max(core_w, core_h) * 0.96
    standoff_xy = 1600.0 if full_scale <= 4000.0 else max(1600.0, full_scale * 0.75)
    cam_data.clip_start = 10.0
    cam_data.clip_end = max(8000.0, standoff_xy * 2.0 + full_scale * 1.5)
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


DEPTH_MIN_M = 800.0
DEPTH_MAX_M = 5800.0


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


def build_full_scene(
    scene_data: dict,
    style_mod,
    scene: bpy.types.Scene,
    include_street_life: bool = True,
    ink_trees_override: bool | None = None,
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
    _build_batched_polys("Plazas", scene_data.get("plazas", []), scene_data["terrain_grid"], 0.40, mats.get("plaza", mats["sidewalk"]))
    _build_batched_polys("Water", scene_data.get("water", []), scene_data["terrain_grid"], 0.45, mats["water"])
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
    )
    _build_special_landmarks(scene_data.get("special_landmarks", []), mats, ink_collection=ink_coll)

    prop_ink_coll = ink_coll if ink_trees else None
    street_life_coll = bpy.data.collections.new("Street_Life")
    scene.collection.children.link(street_life_coll)
    if include_street_life and opts.get("add_street_life"):
        _build_street_life(
            scene_data,
            mats,
            ink_collection=prop_ink_coll,
            street_life_collection=street_life_coll,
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
        "counts": {"buildings": b_cnt, "building_parts": bp_cnt, "trees": tree_cnt},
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
        built = build_full_scene(scene_data, style_mod, scene)
        b_cnt = built["counts"]["buildings"]
        bp_cnt = built["counts"]["building_parts"]
        tree_cnt = built["counts"]["trees"]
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
            "counts": {"buildings": b_cnt, "building_parts": bp_cnt, "trees": tree_cnt},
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
