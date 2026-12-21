"""Building extrusions, roofs, domes, pictorial trim, rooftop life, and grouping."""

from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector

from mesh_terrain import _add_strut, _stamp_proto_parts, _translate_matrix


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
        from mesh_props import _build_roof_prop_protos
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


