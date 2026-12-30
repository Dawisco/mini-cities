"""Roof prop prototypes, street life (cars/trams), trees, and special landmarks."""

from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector

from mesh_buildings import _add_oriented_prisms_in_bm, _add_rooftop_box
from mesh_terrain import (
    _add_strut,
    _box_part,
    _extract_bm_parts,
    _stamp_proto,
    _stamp_proto_parts,
    _translate_matrix,
)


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

        elif l_type == "drop_tower":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            th = float(lm.get("height_m", 52.0))
            _add_rooftop_box(bm, cx, cy, z_base - 0.5, 4.2, 4.2, th, 5)
            for sx, sy in ((-1.8, -1.8), (1.8, -1.8), (1.8, 1.8), (-1.8, 1.8)):
                _add_strut(bm, Vector((cx + sx, cy + sy, z_base)), Vector((cx + sx * 0.72, cy + sy * 0.72, z_base + th)), 0.35, mat_idx=1)
            # Gondola ring near 72% height + crown cap
            _add_ring_band(bm, cx, cy, z_base + th * 0.68, z_base + th * 0.73, 5.2, 2.8, mat_idx=11, segs=16)
            res_cap = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=12, radius1=4.0, radius2=0.4, depth=3.8,
                matrix=_translate_matrix(cx, cy, z_base + th + 1.9),
            )
            for f in set(f for v in res_cap["verts"] for f in v.link_faces):
                f.material_index = 8
            built += 1

        elif l_type == "carousel_pavilion":
            cx, cy, z_base = float(lm["x"]), float(lm["y"]), float(lm["z_base"])
            r_c = 7.8
            res_base = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=18, radius1=r_c * 1.04, radius2=r_c * 1.04, depth=1.0,
                matrix=_translate_matrix(cx, cy, z_base + 0.5),
            )
            for f in set(f for v in res_base["verts"] for f in v.link_faces):
                f.material_index = 0
            for k in range(10):
                th_k = 2.0 * math.pi * k / 10.0
                _add_rooftop_box(bm, cx + r_c * 0.85 * math.cos(th_k), cy + r_c * 0.85 * math.sin(th_k), z_base + 1.0, 0.36, 0.36, 4.4, 0)
            res_tent = bmesh.ops.create_cone(
                bm, cap_ends=True, cap_tris=False, segments=16, radius1=r_c * 1.08, radius2=0.25, depth=4.6,
                matrix=_translate_matrix(cx, cy, z_base + 7.6),
            )
            for f_i, f in enumerate(set(f for v in res_tent["verts"] for f in v.link_faces)):
                f.material_index = 11 if (f_i % 2 == 0) else 0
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


def _build_cemetery_features(
    markers: list[list[float]],
    mausoleums: list[list[float]],
    mats: dict,
    ink_collection: bpy.types.Collection | None = None,
) -> tuple[int, int]:
    """Batch orderly East-West cemetery headstones/obelisks (no ink outline) and gabled mausoleums."""
    marker_count = 0
    if markers:
        # Build 3 tiny prototypes once (outward normals recalc'd per prototype) for pure O(1) stamping
        tmp_s = bmesh.new()
        _add_rooftop_box(tmp_s, 0.0, 0.0, -0.06, 1.55, 0.58, 1.90, 0)
        bmesh.ops.recalc_face_normals(tmp_s, faces=tmp_s.faces)
        proto_slab = _extract_bm_parts(tmp_s)

        tmp_m = bmesh.new()
        _add_rooftop_box(tmp_m, 0.0, 0.0, -0.08, 2.55, 1.05, 0.42, 0)
        _add_rooftop_box(tmp_m, 0.0, 0.0, 0.34, 2.15, 0.64, 1.92, 0)
        bmesh.ops.recalc_face_normals(tmp_m, faces=tmp_m.faces)
        proto_monument = _extract_bm_parts(tmp_m)

        tmp_o = bmesh.new()
        _add_rooftop_box(tmp_o, 0.0, 0.0, -0.10, 1.35, 1.35, 0.85, 0)
        bmesh.ops.create_cone(
            tmp_o,
            cap_ends=True,
            cap_tris=False,
            segments=4,
            radius1=0.60,
            radius2=0.16,
            depth=3.55,
            matrix=Matrix.Translation((0.0, 0.0, 2.52)) @ Matrix.Rotation(math.pi * 0.25, 4, "Z"),
        )
        bmesh.ops.recalc_face_normals(tmp_o, faces=tmp_o.faces)
        proto_obelisk = _extract_bm_parts(tmp_o)

        protos = (proto_slab, proto_monument, proto_obelisk)
        bm_h = bmesh.new()
        bm_verts_new = bm_h.verts.new
        bm_faces_new = bm_h.faces.new
        for rec in markers:
            mx, my, mz = float(rec[0]), float(rec[1]), float(rec[2])
            kind = int(rec[3]) if len(rec) > 3 else 0
            if kind < 0 or kind > 2:
                kind = 0
            tone = int(rec[4]) % 3 if len(rec) > 4 else 0
            p_verts, p_faces = protos[kind]
            v_objs = [bm_verts_new((vx + mx, vy + my, vz + mz)) for vx, vy, vz in p_verts]
            for f_idx in p_faces:
                try:
                    f = bm_faces_new(tuple(v_objs[i] for i in f_idx))
                    f.material_index = tone
                except ValueError:
                    pass
            marker_count += 1

        if len(bm_h.faces) > 0:
            hm = bpy.data.meshes.new("Cemetery_Headstones_Mesh")
            bm_h.to_mesh(hm)
            hm.materials.append(mats.get("headstone_light", mats["hvac"]))
            hm.materials.append(mats.get("headstone_warm", mats["hvac"]))
            hm.materials.append(mats.get("headstone_slate", mats["hvac"]))
            # Keep small headstones OUTSIDE Freestyle ink_collection to prevent black speckling
            bpy.context.scene.collection.objects.link(bpy.data.objects.new("Cemetery_Headstones", hm))
        bm_h.free()

    maus_count = 0
    if mausoleums:
        bm_m = bmesh.new()
        for rec in mausoleums:
            mx, my, mz = float(rec[0]), float(rec[1]), float(rec[2])
            mw = float(rec[3]) if len(rec) > 3 else 4.6
            md = float(rec[4]) if len(rec) > 4 else 6.0
            mh = float(rec[5]) if len(rec) > 5 else 3.4
            _add_rooftop_box(bm_m, mx, my, mz - 0.15, mw, md, mh, 0)
            _add_rooftop_box(bm_m, mx, my, mz + mh - 0.15, mw + 0.45, md + 0.45, 0.34, 1)
            # Low hipped stone roof cap
            hw, hd = (mw + 0.35) * 0.5, (md + 0.35) * 0.5
            z_eave = mz + mh + 0.19
            v0 = bm_m.verts.new((mx - hw, my - hd, z_eave))
            v1 = bm_m.verts.new((mx + hw, my - hd, z_eave))
            v2 = bm_m.verts.new((mx + hw, my + hd, z_eave))
            v3 = bm_m.verts.new((mx - hw, my + hd, z_eave))
            r0 = bm_m.verts.new((mx, my - hd * 0.45, z_eave + 1.25))
            r1 = bm_m.verts.new((mx, my + hd * 0.45, z_eave + 1.25))
            for verts_f in ((v0, v1, r0), (v1, v2, r1, r0), (v2, v3, r1), (v3, v0, r0, r1)):
                try:
                    f = bm_m.faces.new(verts_f)
                    f.material_index = 1
                except ValueError:
                    pass
            # Subtle dark doorway recess on south face
            _add_rooftop_box(bm_m, mx, my - md * 0.5 - 0.04, mz, 1.35, 0.16, 2.25, 2)
            maus_count += 1

        if len(bm_m.faces) > 0:
            bmesh.ops.recalc_face_normals(bm_m, faces=bm_m.faces)
            mm = bpy.data.meshes.new("Cemetery_Mausoleums_Mesh")
            bm_m.to_mesh(mm)
            mm.materials.append(mats.get("headstone_light", mats["roof"]))
            mm.materials.append(mats.get("headstone_slate", mats["parapet"]))
            mm.materials.append(mats.get("parapet", mats["rail"]))
            target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
            target_coll.objects.link(bpy.data.objects.new("Cemetery_Mausoleums", mm))
        bm_m.free()

    return marker_count, maus_count


def _build_coaster_tracks(
    coaster_tracks: list[dict],
    mats: dict,
    ink_collection: bpy.types.Collection | None = None,
) -> int:
    """Render elevated 3D roller coaster tracks with spine, twin rails, and support columns."""
    if not coaster_tracks:
        return 0
    color_slot = {
        "orange": 0,
        "red": 1,
        "blue": 2,
        "teal": 3,
        "gold": 4,
        "white_wood": 5,
    }
    bm = bmesh.new()
    built = 0
    for tr in coaster_tracks:
        pts = tr.get("pts") or []
        if len(pts) < 4:
            continue
        ck = str(tr.get("color") or "orange")
        m_track = color_slot.get(ck, 0)
        m_supp = 7 if ck == "white_wood" else 6
        vecs = [Vector((float(p[0]), float(p[1]), float(p[3]))) for p in pts]
        g_zs = [float(p[2]) for p in pts]
        for i in range(len(vecs) - 1):
            p0, p1 = vecs[i], vecs[i + 1]
            d = p1 - p0
            horiz = math.hypot(d.x, d.y)
            if horiz < 0.25:
                continue
            _add_strut(bm, p0, p1, half_r=0.48, mat_idx=m_track)
            nx = -d.y / horiz
            ny = d.x / horiz
            off = Vector((nx * 0.80, ny * 0.80, 0.30))
            _add_strut(bm, p0 + off, p1 + off, half_r=0.18, mat_idx=m_track)
            _add_strut(bm, p0 - off, p1 - off, half_r=0.18, mat_idx=m_track)
        # Support columns every ~4 samples (~32 m) down to terrain
        for i in range(0, len(vecs), 4):
            pt = vecs[i]
            gz = g_zs[i]
            if pt.z > gz + 4.0:
                _add_strut(bm, Vector((pt.x, pt.y, gz - 0.5)), Vector((pt.x, pt.y, pt.z - 0.3)), half_r=0.30, mat_idx=m_supp)
        built += 1

    if len(bm.faces) > 0:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        mesh = bpy.data.meshes.new("Coaster_Tracks_Mesh")
        bm.to_mesh(mesh)
        mesh.materials.append(mats.get("coaster_orange", mats.get("accent_red", mats["roof"])))
        mesh.materials.append(mats.get("accent_red", mats["roof"]))
        mesh.materials.append(mats.get("accent_blue", mats["roof"]))
        mesh.materials.append(mats.get("coaster_teal", mats.get("skylight_glass", mats["roof"])))
        mesh.materials.append(mats.get("gold_dome", mats["roof"]))
        mesh.materials.append(mats.get("landmark_white", mats["roof"]))
        mesh.materials.append(mats.get("steel_light", mats["hvac"]))
        mesh.materials.append(mats.get("wood_deck", mats["roof"]))
        target_coll = ink_collection if ink_collection is not None else bpy.context.scene.collection
        target_coll.objects.link(bpy.data.objects.new("Coaster_Tracks", mesh))
    bm.free()
    return built


