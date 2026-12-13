"""Daylight warm architectural isometric preset ('normal') for Blender 5.3.1 Eevee."""

from __future__ import annotations

import math
import bpy
from mathutils import Vector

# Hex helpers -> linear sRGB for Blender Principled BSDF
def _hex_to_rgba(hex_str: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    h = hex_str.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return (_lin(r), _lin(g), _lin(b), alpha)


FACADE_HEXES = [
    "#D97D5E",  # Warm terracotta
    "#E4B66D",  # Golden ochre
    "#ECD7B8",  # Warm sand cream
    "#C86B63",  # Dusty brick rose
    "#DBD1C3",  # Soft stone putty
    "#BAC5B3",  # Muted sage limestone
    "#7F98B0",  # Dusty slate blue
    "#98ADC2",  # Soft steel blue-gray
    "#CFA57E",  # Light caramel tan
    "#B89070",  # Warm biscuit light brown
]


GLASS_HEXES = [
    "#688BA6",  # Cool sky-blue curtain wall
    "#76989E",  # Silver-teal skyscraper glass
    "#857A73",  # Warm bronze-tinted tower glass
]


def _make_simple_mat(
    name: str,
    hex_color: str,
    roughness: float = 0.85,
    specular: float = 0.25,
    metallic: float = 0.0,
) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = _hex_to_rgba(hex_color)
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Specular IOR Level"].default_value = specular
    bsdf.inputs["Metallic"].default_value = metallic
    return mat


def _make_facade_window_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Create a UV-free procedural architectural window-grid facade material."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Specular IOR Level"].default_value = 0.45
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    # Choose X or Y based on dominant horizontal surface normal (so all wall angles work cleanly)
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

    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    sep_pos = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tex_coord.outputs["Object"], sep_pos.inputs["Vector"])

    # U coordinate along wall: if |nx| > |ny| pick Y, else pick X
    mix_u = nt.nodes.new("ShaderNodeMix")
    mix_u.data_type = "FLOAT"
    nt.links.new(cmp_n.outputs["Value"], mix_u.inputs["Factor"])
    nt.links.new(sep_pos.outputs["X"], mix_u.inputs[2])  # A (when False)
    nt.links.new(sep_pos.outputs["Y"], mix_u.inputs[3])  # B (when True)

    def _band_mask(val_socket, period: float, lo: float, hi: float):
        # Use DIVIDE + FRACT so negative X/Y coordinates wrap cleanly into [0, 1)
        div = nt.nodes.new("ShaderNodeMath")
        div.operation = "DIVIDE"
        div.inputs[1].default_value = period
        nt.links.new(val_socket, div.inputs[0])

        frac = nt.nodes.new("ShaderNodeMath")
        frac.operation = "FRACT"
        nt.links.new(div.outputs["Value"], frac.inputs[0])

        gt = nt.nodes.new("ShaderNodeMath")
        gt.operation = "GREATER_THAN"
        gt.inputs[1].default_value = lo
        nt.links.new(frac.outputs["Value"], gt.inputs[0])

        lt = nt.nodes.new("ShaderNodeMath")
        lt.operation = "LESS_THAN"
        lt.inputs[1].default_value = hi
        nt.links.new(frac.outputs["Value"], lt.inputs[0])

        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        nt.links.new(gt.outputs["Value"], mul.inputs[0])
        nt.links.new(lt.outputs["Value"], mul.inputs[1])
        return mul.outputs["Value"]

    u_win = _band_mask(mix_u.outputs[0], period=2.8, lo=0.22, hi=0.78)
    z_win = _band_mask(sep_pos.outputs["Z"], period=3.5, lo=0.24, hi=0.80)

    is_win = nt.nodes.new("ShaderNodeMath")
    is_win.operation = "MULTIPLY"
    nt.links.new(u_win, is_win.inputs[0])
    nt.links.new(z_win, is_win.inputs[1])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_col.inputs[7].default_value = _hex_to_rgba("#323F50")  # Dark tinted architectural glass
    nt.links.new(is_win.outputs["Value"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])

    mix_rough = nt.nodes.new("ShaderNodeMix")
    mix_rough.data_type = "FLOAT"
    mix_rough.inputs[2].default_value = 0.88  # Matte plaster/masonry
    mix_rough.inputs[3].default_value = 0.16  # Glossy window glass
    nt.links.new(is_win.outputs["Value"], mix_rough.inputs["Factor"])
    nt.links.new(mix_rough.outputs[0], bsdf.inputs["Roughness"])

    return mat


def _make_glass_skyscraper_mat(name: str, glass_hex: str) -> bpy.types.Material:
    """Create a sleek curtain-wall glass facade with thin metallic floor spandrels & mullions."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Specular IOR Level"].default_value = 0.65
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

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

    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    sep_pos = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tex_coord.outputs["Object"], sep_pos.inputs["Vector"])

    mix_u = nt.nodes.new("ShaderNodeMix")
    mix_u.data_type = "FLOAT"
    nt.links.new(cmp_n.outputs["Value"], mix_u.inputs["Factor"])
    nt.links.new(sep_pos.outputs["X"], mix_u.inputs[2])
    nt.links.new(sep_pos.outputs["Y"], mix_u.inputs[3])

    def _band(sock, period: float, lo: float, hi: float):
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

    u_pane = _band(mix_u.outputs[0], period=2.4, lo=0.08, hi=0.92)
    z_pane = _band(sep_pos.outputs["Z"], period=3.6, lo=0.16, hi=0.88)
    is_glass = nt.nodes.new("ShaderNodeMath")
    is_glass.operation = "MULTIPLY"
    nt.links.new(u_pane, is_glass.inputs[0])
    nt.links.new(z_pane, is_glass.inputs[1])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba("#A8B0B8")  # Metallic spandrel/mullion frame
    mix_col.inputs[7].default_value = _hex_to_rgba(glass_hex)
    nt.links.new(is_glass.outputs["Value"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])

    mix_r = nt.nodes.new("ShaderNodeMix")
    mix_r.data_type = "FLOAT"
    mix_r.inputs[2].default_value = 0.45
    mix_r.inputs[3].default_value = 0.14
    nt.links.new(is_glass.outputs["Value"], mix_r.inputs["Factor"])
    nt.links.new(mix_r.outputs[0], bsdf.inputs["Roughness"])

    mix_m = nt.nodes.new("ShaderNodeMix")
    mix_m.data_type = "FLOAT"
    mix_m.inputs[2].default_value = 0.50
    mix_m.inputs[3].default_value = 0.25
    nt.links.new(is_glass.outputs["Value"], mix_m.inputs["Factor"])
    nt.links.new(mix_m.outputs[0], bsdf.inputs["Metallic"])
    return mat


def _make_parking_deck_mat(name: str) -> bpy.types.Material:
    """Create a concrete parking structure facade with open horizontal shadow bays."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.88
    bsdf.inputs["Specular IOR Level"].default_value = 0.15
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    sep_pos = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tex_coord.outputs["Object"], sep_pos.inputs["Vector"])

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
    mix_col.inputs[6].default_value = _hex_to_rgba("#C7C1B7")  # Concrete spandrel slab
    mix_col.inputs[7].default_value = _hex_to_rgba("#3D4249")  # Open shaded garage bay
    nt.links.new(gt.outputs["Value"], mix_col.inputs["Factor"])
    nt.links.new(mix_col.outputs[2], bsdf.inputs["Base Color"])
    return mat


def _make_textured_surface_mat(
    name: str,
    hex_a: str,
    hex_b: str,
    noise_scale: float,
    roughness: float = 0.90,
    specular: float = 0.08,
) -> bpy.types.Material:
    """Create a matte surface material with subtle procedural noise variation."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Specular IOR Level"].default_value = specular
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
    """Create and return the full material palette for the 'normal' preset."""
    facades = [_make_facade_window_mat(f"facade_{i}", hx) for i, hx in enumerate(FACADE_HEXES)]
    glass_facades = [_make_glass_skyscraper_mat(f"glass_{i}", hx) for i, hx in enumerate(GLASS_HEXES)]
    tree_crowns = [
        _make_simple_mat("tree_crown_0", "#6CB345", roughness=0.78, specular=0.15),
        _make_simple_mat("tree_crown_1", "#83C34E", roughness=0.78, specular=0.15),
        _make_simple_mat("tree_crown_2", "#589D3D", roughness=0.78, specular=0.15),
        _make_simple_mat("tree_crown_3", "#74B85A", roughness=0.78, specular=0.15),
    ]
    return {
        "facades": facades,
        "glass_facades": glass_facades,
        "parking_facade": _make_parking_deck_mat("parking_deck"),
        "roof": _make_simple_mat("roof_light", "#CFC7BA", roughness=0.92, specular=0.08),
        "pitched_roof": _make_simple_mat("pitched_roof", "#8F6B5D", roughness=0.88, specular=0.12),
        "gold_dome": _make_simple_mat("gold_dome", "#D9B43A", roughness=0.26, specular=0.65, metallic=0.80),
        "stadium_shell": _make_simple_mat("stadium_shell", "#4C5460", roughness=0.45, specular=0.45, metallic=0.35),
        "stadium_rib": _make_simple_mat("stadium_rib", "#DCE0E6", roughness=0.35, specular=0.50, metallic=0.40),
        "parapet": _make_simple_mat("parapet_trim", "#5A5356", roughness=0.82, specular=0.20),
        "hvac": _make_simple_mat("rooftop_hvac", "#A8A298", roughness=0.65, metallic=0.22),
        "landmark_white": _make_simple_mat("landmark_white", "#EFEBE3", roughness=0.45, specular=0.35, metallic=0.15),
        "landmark_accent": _make_simple_mat("landmark_accent", "#4D7396", roughness=0.40, specular=0.40),
        "ground": _make_simple_mat("ground_base", "#CFC9BE", roughness=0.95, specular=0.05),
        "park": _make_textured_surface_mat("park_grass", "#89BC68", "#9BC978", noise_scale=0.04, roughness=0.90),
        "water": _make_simple_mat("water_surface", "#7BC2D6", roughness=0.22, specular=0.55),
        "sidewalk": _make_simple_mat("sidewalk_concrete", "#DDD7CC", roughness=0.92, specular=0.08),
        "road_major": _make_textured_surface_mat("road_major_asphalt", "#6F737A", "#7A7E85", noise_scale=0.12, roughness=0.90),
        "road_local": _make_simple_mat("road_local_asphalt", "#8B8E94", roughness=0.90, specular=0.10),
        "road_dash": _make_simple_mat("road_lane_dash", "#F5F2EB", roughness=0.75, specular=0.15),
        "rail": _make_simple_mat("rail_track", "#3E4249", roughness=0.60, metallic=0.35),
        "tree_crowns": tree_crowns,
        "tree_trunk": _make_simple_mat("tree_trunk", "#6E503B", roughness=0.90, specular=0.05),
    }


def setup_lighting_and_render(
    scene: bpy.types.Scene,
    ink_collection: bpy.types.Collection | None = None,
) -> None:
    """Configure Blender 5.3.1 Eevee lighting, world fill, Freestyle outlines, and color."""
    scene.render.engine = "BLENDER_EEVEE"
    scene.eevee.taa_render_samples = 32
    scene.eevee.use_shadows = True

    # Preserve crisp warm pastel colors without blowing out sunlit roofs
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = -0.15

    # Soft cool-sky ambient fill so shadowed walls stay airy instead of black
    world = bpy.data.worlds.new("TinyWorld_Daylight")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = _hex_to_rgba("#D6E4F2")
        bg.inputs["Strength"].default_value = 0.48

    # Warm directional sunlight illuminating front-left facades and casting isometric shadows right-back
    sun_data = bpy.data.lights.new(name="Sun_Key", type="SUN")
    sun_data.energy = 2.35
    sun_data.color = (1.0, 0.96, 0.89)
    sun_data.angle = math.radians(2.8)
    sun_obj = bpy.data.objects.new(name="Sun_Key", object_data=sun_data)
    scene.collection.objects.link(sun_obj)
    sun_pos = Vector((-800.0, 320.0, 950.0))
    sun_obj.location = sun_pos
    sun_obj.rotation_euler = (Vector((0.0, 0.0, 0.0)) - sun_pos).to_track_quat("-Z", "Y").to_euler()

    # Subtle bounce fill from opposite side
    fill_data = bpy.data.lights.new(name="Sun_Bounce", type="SUN")
    fill_data.energy = 0.45
    fill_data.color = (0.85, 0.91, 1.0)
    fill_data.angle = math.radians(18.0)
    fill_obj = bpy.data.objects.new(name="Sun_Bounce", object_data=fill_data)
    scene.collection.objects.link(fill_obj)
    fill_pos = Vector((700.0, -500.0, 600.0))
    fill_obj.location = fill_pos
    fill_obj.rotation_euler = (Vector((0.0, 0.0, 0.0)) - fill_pos).to_track_quat("-Z", "Y").to_euler()

    # Subtle architectural ink outlines via Freestyle
    scene.render.use_freestyle = True
    vl = bpy.context.view_layer
    fs = vl.freestyle_settings
    fs.crease_angle = math.radians(65.0)
    ls = fs.linesets.new("ink_outlines")
    ls.select_contour = True
    ls.select_crease = True
    ls.select_border = True
    ls.select_silhouette = False
    if ink_collection is not None:
        ls.select_by_collection = True
        ls.collection = ink_collection
    ls.linestyle.color = (0.18, 0.15, 0.16)
    ls.linestyle.thickness = 0.60
