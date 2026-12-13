"""Chunky Stylized Miniature ('chunky') preset for Blender 5.3.1 Eevee."""

from __future__ import annotations

import math
import bpy
from mathutils import Vector


STYLE_OPTIONS = {
    "tree_style": "lush_cluster",
    "add_street_life": True,
    "add_rooftop_life": True,
    "ink_trees_and_props": False,
    "bevel_buildings": 0.0,
}


def _hex_to_rgba(hex_str: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    h = hex_str.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return (_lin(r), _lin(g), _lin(b), alpha)


FACADE_HEXES = [
    "#EE7B5A",  # Warm coral
    "#F2BC58",  # Butterscotch
    "#F6E9D2",  # Creamy vanilla
    "#DC6D6A",  # Dusty rose
    "#6AA5D8",  # Sky blue
    "#8DC48E",  # Sage pistachio
    "#E4A564",  # Honey ochre
    "#66B8B2",  # Seafoam
    "#C46E6D",  # Plum terracotta
    "#E8CFAF",  # Warm sand
]

GLASS_HEXES = [
    "#4A96D6",  # Vibrant sapphire
    "#44B0B3",  # Turquoise glass
    "#D9A65B",  # Golden bronze tower
]

VEHICLE_HEXES = [
    "#F6C344",  # Taxi yellow
    "#E3564D",  # Toy red
    "#44B6C7",  # Sky teal
    "#F08556",  # Tangerine
    "#FAF2E1",  # Cream
    "#69CA9A",  # Mint
]


def _make_clay_mat(
    name: str,
    hex_color: str,
    roughness: float = 0.62,
    specular: float = 0.42,
    metallic: float = 0.0,
    coat: float = 0.10,
) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = _hex_to_rgba(hex_color)
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Specular IOR Level"].default_value = specular
    bsdf.inputs["Metallic"].default_value = metallic
    if coat > 0.0 and "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = coat
    return mat


def _build_window_uv_sockets(nt: bpy.types.NodeTree):
    geom = nt.nodes.new("ShaderNodeNewGeometry")
    sep_n = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geom.outputs["Normal"], sep_n.inputs["Vector"])

    abs_nx = nt.nodes.new("ShaderNodeMath")
    abs_nx.operation = "ABSOLUTE"
    nt.links.new(sep_n.outputs["X"], abs_nx.inputs[0])

    abs_ny = nt.nodes.new("ShaderNodeMath")
    abs_ny.operation = "ABSOLUTE"
    nt.links.new(sep_n.outputs["Y"], abs_ny.inputs[0])

    cmp_n = nt.nodes.new("ShaderNodeMath")
    cmp_n.operation = "GREATER_THAN"
    nt.links.new(abs_nx.outputs["Value"], cmp_n.inputs[0])
    nt.links.new(abs_ny.outputs["Value"], cmp_n.inputs[1])

    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep_pos = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Object"], sep_pos.inputs["Vector"])

    mix_u = nt.nodes.new("ShaderNodeMix")
    mix_u.data_type = "FLOAT"
    nt.links.new(cmp_n.outputs["Value"], mix_u.inputs["Factor"])
    nt.links.new(sep_pos.outputs["X"], mix_u.inputs[2])
    nt.links.new(sep_pos.outputs["Y"], mix_u.inputs[3])
    return mix_u.outputs[0], sep_pos.outputs["Z"]


def _band_mask(nt: bpy.types.NodeTree, sock, period: float, lo: float, hi: float):
    d = nt.nodes.new("ShaderNodeMath")
    d.operation = "DIVIDE"
    d.inputs[1].default_value = period
    nt.links.new(sock, d.inputs[0])
    fr = nt.nodes.new("ShaderNodeMath")
    fr.operation = "FRACT"
    nt.links.new(d.outputs["Value"], fr.inputs[0])
    g = nt.nodes.new("ShaderNodeMath")
    g.operation = "GREATER_THAN"
    g.inputs[1].default_value = lo
    nt.links.new(fr.outputs["Value"], g.inputs[0])
    l = nt.nodes.new("ShaderNodeMath")
    l.operation = "LESS_THAN"
    l.inputs[1].default_value = hi
    nt.links.new(fr.outputs["Value"], l.inputs[0])
    m = nt.nodes.new("ShaderNodeMath")
    m.operation = "MULTIPLY"
    nt.links.new(g.outputs["Value"], m.inputs[0])
    nt.links.new(l.outputs["Value"], m.inputs[1])
    return m.outputs["Value"]


def _make_chunky_window_mat(name: str, wall_hex: str) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Specular IOR Level"].default_value = 0.50
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = 0.08
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    u_sock, z_sock = _build_window_uv_sockets(nt)
    u_win = _band_mask(nt, u_sock, period=3.0, lo=0.21, hi=0.79)
    z_win = _band_mask(nt, z_sock, period=3.6, lo=0.23, hi=0.80)

    is_win = nt.nodes.new("ShaderNodeMath")
    is_win.operation = "MULTIPLY"
    nt.links.new(u_win, is_win.inputs[0])
    nt.links.new(z_win, is_win.inputs[1])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_col.inputs[7].default_value = _hex_to_rgba("#2B3B54")
    nt.links.new(is_win.outputs["Value"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])

    mix_rough = nt.nodes.new("ShaderNodeMix")
    mix_rough.data_type = "FLOAT"
    mix_rough.inputs[2].default_value = 0.65
    mix_rough.inputs[3].default_value = 0.14
    nt.links.new(is_win.outputs["Value"], mix_rough.inputs["Factor"])
    nt.links.new(mix_rough.outputs[0], bsdf.inputs["Roughness"])
    return mat


def _make_chunky_glass_mat(name: str, glass_hex: str) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Specular IOR Level"].default_value = 0.72
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    u_sock, z_sock = _build_window_uv_sockets(nt)
    u_pane = _band_mask(nt, u_sock, period=2.4, lo=0.08, hi=0.92)
    z_pane = _band_mask(nt, z_sock, period=3.6, lo=0.16, hi=0.88)

    is_glass = nt.nodes.new("ShaderNodeMath")
    is_glass.operation = "MULTIPLY"
    nt.links.new(u_pane, is_glass.inputs[0])
    nt.links.new(z_pane, is_glass.inputs[1])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba("#D6DEE8")
    mix_col.inputs[7].default_value = _hex_to_rgba(glass_hex)
    nt.links.new(is_glass.outputs["Value"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])

    mix_r = nt.nodes.new("ShaderNodeMix")
    mix_r.data_type = "FLOAT"
    mix_r.inputs[2].default_value = 0.38
    mix_r.inputs[3].default_value = 0.12
    nt.links.new(is_glass.outputs["Value"], mix_r.inputs["Factor"])
    nt.links.new(mix_r.outputs[0], bsdf.inputs["Roughness"])

    mix_m = nt.nodes.new("ShaderNodeMix")
    mix_m.data_type = "FLOAT"
    mix_m.inputs[2].default_value = 0.35
    mix_m.inputs[3].default_value = 0.30
    nt.links.new(is_glass.outputs["Value"], mix_m.inputs["Factor"])
    nt.links.new(mix_m.outputs[0], bsdf.inputs["Metallic"])
    return mat


def _make_chunky_parking_mat(name: str) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.72
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep_pos = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Object"], sep_pos.inputs["Vector"])

    div = nt.nodes.new("ShaderNodeMath")
    div.operation = "DIVIDE"
    div.inputs[1].default_value = 3.1
    nt.links.new(sep_pos.outputs["Z"], div.inputs[0])
    fr = nt.nodes.new("ShaderNodeMath")
    fr.operation = "FRACT"
    nt.links.new(div.outputs["Value"], fr.inputs[0])
    gt = nt.nodes.new("ShaderNodeMath")
    gt.operation = "GREATER_THAN"
    gt.inputs[1].default_value = 0.38
    nt.links.new(fr.outputs["Value"], gt.inputs[0])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba("#E0D5C5")
    mix_col.inputs[7].default_value = _hex_to_rgba("#3D4557")
    nt.links.new(gt.outputs["Value"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])
    return mat


def _make_textured_clay_mat(name: str, hex_a: str, hex_b: str, noise_scale: float, roughness: float = 0.80) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Specular IOR Level"].default_value = 0.14
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tc = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = noise_scale
    noise.inputs["Detail"].default_value = 3.0
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba(hex_a)
    mix_col.inputs[7].default_value = _hex_to_rgba(hex_b)
    nt.links.new(noise.outputs["Fac"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])
    return mat


def create_materials() -> dict[str, object]:
    """Create and return the warm tactile miniature palette."""
    facades = [_make_chunky_window_mat(f"ck_facade_{i}", hx) for i, hx in enumerate(FACADE_HEXES)]
    glass_facades = [_make_chunky_glass_mat(f"ck_glass_{i}", hx) for i, hx in enumerate(GLASS_HEXES)]
    tree_crowns = [
        _make_clay_mat("ck_tree_0", "#4DB346", roughness=0.68, specular=0.25, coat=0.05),
        _make_clay_mat("ck_tree_1", "#73CA4E", roughness=0.68, specular=0.25, coat=0.05),
        _make_clay_mat("ck_tree_2", "#3B9642", roughness=0.68, specular=0.25, coat=0.05),
        _make_clay_mat("ck_tree_3", "#91D65C", roughness=0.68, specular=0.25, coat=0.05),
        _make_clay_mat("ck_tree_4", "#F299B0", roughness=0.65, specular=0.25, coat=0.05),
    ]
    vehicle_colors = [
        _make_clay_mat(f"ck_veh_{i}", hx, roughness=0.35, specular=0.55, coat=0.25)
        for i, hx in enumerate(VEHICLE_HEXES)
    ]

    return {
        "facades": facades,
        "glass_facades": glass_facades,
        "parking_facade": _make_chunky_parking_mat("ck_parking"),
        "roof": _make_clay_mat("ck_roof", "#EFE3CE", roughness=0.72, specular=0.22, coat=0.04),
        "pitched_roof": _make_clay_mat("ck_pitched", "#C76652", roughness=0.66, specular=0.25),
        "gold_dome": _make_clay_mat("ck_gold_dome", "#ECC03B", roughness=0.22, specular=0.70, metallic=0.82),
        "stadium_shell": _make_clay_mat("ck_stadium_shell", "#4B5D73", roughness=0.38, specular=0.55, metallic=0.32),
        "stadium_rib": _make_clay_mat("ck_stadium_rib", "#EEF1F6", roughness=0.28, specular=0.60, metallic=0.38),
        "parapet": _make_clay_mat("ck_parapet", "#5A5059", roughness=0.66, specular=0.25),
        "hvac": _make_clay_mat("ck_hvac", "#BEB5A6", roughness=0.58, metallic=0.18),
        "umbrella": _make_clay_mat("ck_umbrella", "#EE6D5A", roughness=0.50, specular=0.35),
        "landmark_white": _make_clay_mat("ck_lm_white", "#F7F1E6", roughness=0.35, specular=0.45, coat=0.20),
        "landmark_accent": _make_clay_mat("ck_lm_accent", "#3F82BF", roughness=0.32, specular=0.50),
        "ground": _make_clay_mat("ck_ground", "#E6D9C5", roughness=0.88, specular=0.08, coat=0.0),
        "park": _make_textured_clay_mat("ck_park", "#6EC055", "#89D464", noise_scale=0.04, roughness=0.82),
        "water": _make_clay_mat("ck_water", "#4CC2DB", roughness=0.16, specular=0.68, coat=0.25),
        "sidewalk": _make_clay_mat("ck_sidewalk", "#EFE3CF", roughness=0.82, specular=0.12, coat=0.0),
        "road_major": _make_textured_clay_mat("ck_road_major", "#5B6270", "#646C7B", noise_scale=0.10, roughness=0.82),
        "road_local": _make_clay_mat("ck_road_local", "#777E8C", roughness=0.84, specular=0.10, coat=0.0),
        "road_dash": _make_clay_mat("ck_road_dash", "#FAF6EC", roughness=0.68, specular=0.18, coat=0.0),
        "rail": _make_clay_mat("ck_rail", "#3B404B", roughness=0.48, metallic=0.35),
        "tree_crowns": tree_crowns,
        "tree_trunk": _make_clay_mat("ck_tree_trunk", "#78533D", roughness=0.84, specular=0.08, coat=0.0),
        "vehicle_colors": vehicle_colors,
        "vehicle_cabin": _make_clay_mat("ck_veh_cabin", "#314258", roughness=0.24, specular=0.60, coat=0.25),
        "bus_body": _make_clay_mat("ck_bus_body", "#2B7CD3", roughness=0.34, specular=0.55, coat=0.25),
        "bus_stripe": _make_clay_mat("ck_bus_stripe", "#F5BC42", roughness=0.38, specular=0.45),
    }


def setup_lighting_and_render(
    scene: bpy.types.Scene,
    ink_collection: bpy.types.Collection | None = None,
) -> None:
    """Configure warm golden-hour tabletop miniature lighting without ink outlines."""
    scene.render.engine = "BLENDER_EEVEE"
    scene.eevee.taa_render_samples = 24
    scene.eevee.use_shadows = True
    if hasattr(scene.eevee, "use_gtao"):
        scene.eevee.use_gtao = True

    scene.view_settings.view_transform = "Standard"
    try:
        scene.view_settings.look = "Medium High Contrast"
    except Exception:
        scene.view_settings.look = "None"
    scene.view_settings.exposure = -0.05

    world = bpy.data.worlds.new("TinyWorld_Chunky")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = _hex_to_rgba("#BFD4F5")
        bg.inputs["Strength"].default_value = 0.62

    sun_data = bpy.data.lights.new(name="Sun_Key", type="SUN")
    sun_data.energy = 2.95
    sun_data.color = (1.0, 0.90, 0.74)
    sun_data.angle = math.radians(7.5)
    sun_obj = bpy.data.objects.new(name="Sun_Key", object_data=sun_data)
    scene.collection.objects.link(sun_obj)
    sun_pos = Vector((-820.0, 310.0, 880.0))
    sun_obj.location = sun_pos
    sun_obj.rotation_euler = (Vector((0.0, 0.0, 0.0)) - sun_pos).to_track_quat("-Z", "Y").to_euler()

    fill_data = bpy.data.lights.new(name="Sun_Rim", type="SUN")
    fill_data.energy = 0.55
    fill_data.color = (0.95, 0.86, 0.78)
    fill_data.angle = math.radians(20.0)
    fill_obj = bpy.data.objects.new(name="Sun_Rim", object_data=fill_data)
    scene.collection.objects.link(fill_obj)
    fill_pos = Vector((720.0, -520.0, 620.0))
    fill_obj.location = fill_pos
    fill_obj.rotation_euler = (Vector((0.0, 0.0, 0.0)) - fill_pos).to_track_quat("-Z", "Y").to_euler()

    scene.render.use_freestyle = False
