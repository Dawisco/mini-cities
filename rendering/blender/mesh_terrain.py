"""Terrain grid, polygons, roads, rail tracks, bridges, and shared bmesh primitives."""

from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector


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
    wood_rows = grid.get("woodland_rows")
    earth_rows = grid.get("warm_earth_rows")
    attr = mesh.color_attributes.new(name="TerrainCover", type="FLOAT_COLOR", domain="POINT")
    for iy in range(ny):
        imp_r = imp_rows[iy] if imp_rows is not None else None
        wood_r = wood_rows[iy] if wood_rows is not None else None
        earth_r = earth_rows[iy] if earth_rows is not None else None
        row_off = iy * nx
        for ix in range(nx):
            v_imp = float(imp_r[ix]) if imp_r is not None else 0.0
            v_wood = float(wood_r[ix]) if wood_r is not None else 0.0
            v_earth = float(earth_r[ix]) if earth_r is not None else 0.0
            attr.data[row_off + ix].color = (v_imp, v_wood, v_earth, 1.0)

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


