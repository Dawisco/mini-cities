"""Pictorial Ligne-Claire illustrated diorama preset for Blender 5.3.1 Eevee."""

from __future__ import annotations

import math
import bpy
from mathutils import Vector


STYLE_OPTIONS = {
    "tree_style": "lush_cluster",
    "add_street_life": True,
    "add_baked_street_vehicles": False,
    "add_rooftop_life": True,
    "ink_trees_and_props": False,
    "bevel_buildings": 0.0,
    "add_pictorial_trim": True,
    "diversify_roofs": True,
}


def _hex_to_rgba(hex_str: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    h = hex_str.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return (_lin(r), _lin(g), _lin(b), alpha)


FACADE_HEXES = [
    "#DE6C4B",  # 0: Warm terracotta brick (punched masonry)
    "#E6AD47",  # 1: Golden marigold ochre (horizontal ribbon)
    "#EAD8BC",  # 2: Warm travertine limestone (punched masonry)
    "#C95D55",  # 3: Deep heritage brick rose (punched masonry)
    "#D9BC98",  # 4: Warm sandstone putty (horizontal ribbon)
    "#E6925A",  # 5: Sunset apricot sandstone (punched masonry)
    "#B87A56",  # 6: Roasted caramel masonry (punched masonry)
    "#B8AFA2",  # 7: Weathered limestone gray (horizontal ribbon)
    "#D0AF6C",  # 8: Warm golden biscuit (punched masonry)
    "#7393BA",  # 9: Slate coastal blue (horizontal ribbon)
]

GLASS_HEXES = [
    "#D2BD9F",  # Warm limestone tower
    "#BA8C59",  # Champagne-bronze glass
    "#C97157",  # Terracotta/brick high-rise
    "#5E6C84",  # Deep charcoal-slate steel
    "#6C849A",  # Cool silver-slate glass
    "#4B8FC4",  # Deep sky-blue glass accent
]

VEHICLE_HEXES = [
    "#CFCAC0",  # Warm pearl-stone
    "#9FA8B3",  # Muted pewter-silver
    "#6E7E91",  # Dusty slate-blue
    "#8A9A8F",  # Soft sage-gray
    "#A67568",  # Muted clay-terracotta
    "#5F6672",  # Soft charcoal
]


def _attach_cel_shade(
    nt: bpy.types.NodeTree,
    base_color_socket,
    grain_strength: float = 0.08,
    ao_strength: float = 0.0,
    ao_distance: float = 12.0,
    rim_strength: float = 0.0,
    rim_blend: float = 0.35,
    rim_hex: str = "#1C1A26",
) -> None:
    """Apply golden-afternoon 5-stop painterly cel shading, subtle paper grain, and optional contact AO."""
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    diff = nt.nodes.new("ShaderNodeBsdfDiffuse")
    diff.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    diff.inputs["Roughness"].default_value = 0.0

    s2rgb = nt.nodes.new("ShaderNodeShaderToRGB")
    nt.links.new(diff.outputs["BSDF"], s2rgb.inputs["Shader"])

    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "LINEAR"
    e0 = ramp.color_ramp.elements[0]
    e1 = ramp.color_ramp.elements[1]
    e0.position = 0.00
    e0.color = _hex_to_rgba("#7D86A3")
    e1.position = 0.24
    e1.color = _hex_to_rgba("#9BA3BC")
    e2 = ramp.color_ramp.elements.new(0.36)
    e2.color = _hex_to_rgba("#D2C6B2")
    e3 = ramp.color_ramp.elements.new(0.54)
    e3.color = _hex_to_rgba("#F4E7CF")
    e4 = ramp.color_ramp.elements.new(0.82)
    e4.color = _hex_to_rgba("#FFF4DD")
    nt.links.new(s2rgb.outputs["Color"], ramp.inputs["Fac"])

    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type = "RGBA"
    mul.blend_type = "MULTIPLY"
    mul.inputs["Factor"].default_value = 1.0
    if base_color_socket is not None:
        nt.links.new(base_color_socket, mul.inputs[6])
    nt.links.new(ramp.outputs["Color"], mul.inputs[7])

    final_col = mul.outputs[2]
    if grain_strength > 0.0:
        tc = nt.nodes.new("ShaderNodeTexCoord")
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 0.14
        noise.inputs["Detail"].default_value = 4.0
        nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

        mr = nt.nodes.new("ShaderNodeMapRange")
        mr.inputs["From Min"].default_value = 0.25
        mr.inputs["From Max"].default_value = 0.75
        mr.inputs["To Min"].default_value = 1.0 - grain_strength
        mr.inputs["To Max"].default_value = 1.0 + grain_strength * 0.65
        nt.links.new(noise.outputs["Fac"], mr.inputs["Value"])

        grain_mul = nt.nodes.new("ShaderNodeMix")
        grain_mul.data_type = "RGBA"
        grain_mul.blend_type = "MULTIPLY"
        grain_mul.inputs["Factor"].default_value = 1.0
        nt.links.new(final_col, grain_mul.inputs[6])
        # Broadcast scalar grain into RGB via CombineColor
        comb = nt.nodes.new("ShaderNodeCombineColor")
        nt.links.new(mr.outputs["Result"], comb.inputs["Red"])
        nt.links.new(mr.outputs["Result"], comb.inputs["Green"])
        nt.links.new(mr.outputs["Result"], comb.inputs["Blue"])
        nt.links.new(comb.outputs["Color"], grain_mul.inputs[7])
        final_col = grain_mul.outputs[2]

    if ao_strength > 0.0:
        ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
        ao.samples = 8
        ao.inputs["Distance"].default_value = ao_distance

        ao_mr = nt.nodes.new("ShaderNodeMapRange")
        ao_mr.inputs["From Min"].default_value = 0.0
        ao_mr.inputs["From Max"].default_value = 1.0
        ao_mr.inputs["To Min"].default_value = 1.0 - ao_strength
        ao_mr.inputs["To Max"].default_value = 1.0
        nt.links.new(ao.outputs["AO"], ao_mr.inputs["Value"])

        ao_comb = nt.nodes.new("ShaderNodeCombineColor")
        nt.links.new(ao_mr.outputs["Result"], ao_comb.inputs["Red"])
        nt.links.new(ao_mr.outputs["Result"], ao_comb.inputs["Green"])
        nt.links.new(ao_mr.outputs["Result"], ao_comb.inputs["Blue"])

        ao_mul = nt.nodes.new("ShaderNodeMix")
        ao_mul.data_type = "RGBA"
        ao_mul.blend_type = "MULTIPLY"
        ao_mul.inputs["Factor"].default_value = 1.0
        nt.links.new(final_col, ao_mul.inputs[6])
        nt.links.new(ao_comb.outputs["Color"], ao_mul.inputs[7])
        final_col = ao_mul.outputs[2]

    if rim_strength > 0.0:
        lw = nt.nodes.new("ShaderNodeLayerWeight")
        lw.inputs["Blend"].default_value = rim_blend

        rim_mr = nt.nodes.new("ShaderNodeMapRange")
        rim_mr.clamp = True
        rim_mr.inputs["From Min"].default_value = 0.52
        rim_mr.inputs["From Max"].default_value = 0.80
        rim_mr.inputs["To Min"].default_value = 0.0
        rim_mr.inputs["To Max"].default_value = rim_strength
        nt.links.new(lw.outputs["Facing"], rim_mr.inputs["Value"])

        rim_mix = nt.nodes.new("ShaderNodeMix")
        rim_mix.data_type = "RGBA"
        rim_mix.blend_type = "MIX"
        nt.links.new(rim_mr.outputs["Result"], rim_mix.inputs["Factor"])
        nt.links.new(final_col, rim_mix.inputs[6])
        rim_mix.inputs[7].default_value = _hex_to_rgba(rim_hex)
        final_col = rim_mix.outputs[2]

    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Strength"].default_value = 1.0
    nt.links.new(final_col, emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])


def _make_cel_mat(
    name: str,
    hex_color: str,
    grain_strength: float = 0.07,
    ao_strength: float = 0.0,
    ao_distance: float = 12.0,
    rim_strength: float = 0.0,
    rim_blend: float = 0.35,
    rim_hex: str = "#1C1A26",
) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    col_node = nt.nodes.new("ShaderNodeRGB")
    col_node.outputs[0].default_value = _hex_to_rgba(hex_color)
    _attach_cel_shade(
        nt,
        col_node.outputs[0],
        grain_strength=grain_strength,
        ao_strength=ao_strength,
        ao_distance=ao_distance,
        rim_strength=rim_strength,
        rim_blend=rim_blend,
        rim_hex=rim_hex,
    )
    return mat


def _make_pure_emit_mat(name: str, hex_color: str, strength: float = 2.0) -> bpy.types.Material:
    """Create unshaded warm emission material for streetlamp globes."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = _hex_to_rgba(hex_color)
    emit.inputs["Strength"].default_value = strength
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def _make_cel_plaza_mat(name: str) -> bpy.types.Material:
    """Create warm terracotta-brick paver pattern for civic plazas."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    tc = nt.nodes.new("ShaderNodeTexCoord")
    brick = nt.nodes.new("ShaderNodeTexBrick")
    brick.offset = 0.5
    brick.inputs["Scale"].default_value = 0.45
    brick.inputs["Mortar Size"].default_value = 0.04
    brick.inputs["Mortar Smooth"].default_value = 0.05
    brick.inputs["Color1"].default_value = _hex_to_rgba("#C98B68")
    brick.inputs["Color2"].default_value = _hex_to_rgba("#D8A582")
    brick.inputs["Mortar"].default_value = _hex_to_rgba("#9E6C52")
    nt.links.new(tc.outputs["Object"], brick.inputs["Vector"])

    _attach_cel_shade(nt, brick.outputs["Color"], grain_strength=0.06, ao_strength=0.20, ao_distance=10.0)
    return mat


def _make_cel_ground_mat(
    name: str,
    yard_a: str = "#7C9666",
    yard_b: str = "#88A170",
    wood_a: str = "#527A4E",
    wood_b: str = "#5E8758",
    concrete_a: str = "#8C8D92",
    concrete_b: str = "#7E8086",
    earth_hex: str = "#A89882",
    ao_strength: float = 0.12,
    ao_distance: float = 8.0,
) -> bpy.types.Material:
    """Multi-zone terrain material: muted sage yards, deep woodland understory, warm stone aprons, and earth accent."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    tc = nt.nodes.new("ShaderNodeTexCoord")
    macro_noise = nt.nodes.new("ShaderNodeTexNoise")
    macro_noise.inputs["Scale"].default_value = 0.012
    macro_noise.inputs["Detail"].default_value = 2.0
    nt.links.new(tc.outputs["Object"], macro_noise.inputs["Vector"])

    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 0.06
    noise.inputs["Detail"].default_value = 3.0
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

    yard_fac = nt.nodes.new("ShaderNodeMath")
    yard_fac.operation = "MULTIPLY_ADD"
    yard_fac.use_clamp = True
    yard_fac.inputs[1].default_value = 0.55
    nt.links.new(macro_noise.outputs["Fac"], yard_fac.inputs[0])
    noise_scaled = nt.nodes.new("ShaderNodeMath")
    noise_scaled.operation = "MULTIPLY"
    noise_scaled.inputs[1].default_value = 0.45
    nt.links.new(noise.outputs["Fac"], noise_scaled.inputs[0])
    nt.links.new(noise_scaled.outputs["Value"], yard_fac.inputs[2])

    yard_mix = nt.nodes.new("ShaderNodeMix")
    yard_mix.data_type = "RGBA"
    yard_mix.inputs[6].default_value = _hex_to_rgba(yard_a)
    yard_mix.inputs[7].default_value = _hex_to_rgba(yard_b)
    nt.links.new(yard_fac.outputs["Value"], yard_mix.inputs["Factor"])

    wood_mix = nt.nodes.new("ShaderNodeMix")
    wood_mix.data_type = "RGBA"
    wood_mix.inputs[6].default_value = _hex_to_rgba(wood_a)
    wood_mix.inputs[7].default_value = _hex_to_rgba(wood_b)
    nt.links.new(noise.outputs["Fac"], wood_mix.inputs["Factor"])

    conc_mix = nt.nodes.new("ShaderNodeMix")
    conc_mix.data_type = "RGBA"
    conc_mix.inputs[6].default_value = _hex_to_rgba(concrete_a)
    conc_mix.inputs[7].default_value = _hex_to_rgba(concrete_b)
    nt.links.new(noise.outputs["Fac"], conc_mix.inputs["Factor"])

    attr = nt.nodes.new("ShaderNodeAttribute")
    attr.attribute_name = "TerrainCover"
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(attr.outputs["Color"], sep.inputs["Color"])

    edge_noise = nt.nodes.new("ShaderNodeTexNoise")
    edge_noise.inputs["Scale"].default_value = 0.035
    edge_noise.inputs["Detail"].default_value = 2.5
    nt.links.new(tc.outputs["Object"], edge_noise.inputs["Vector"])

    # Woodland understory (G channel) over base yard sage
    wood_jitter = nt.nodes.new("ShaderNodeMapRange")
    wood_jitter.clamp = True
    wood_jitter.inputs["From Min"].default_value = 0.0
    wood_jitter.inputs["From Max"].default_value = 1.0
    wood_jitter.inputs["To Min"].default_value = -0.06
    wood_jitter.inputs["To Max"].default_value = 0.06
    nt.links.new(edge_noise.outputs["Fac"], wood_jitter.inputs["Value"])

    wood_add = nt.nodes.new("ShaderNodeMath")
    wood_add.operation = "ADD"
    nt.links.new(sep.outputs["Green"], wood_add.inputs[0])
    nt.links.new(wood_jitter.outputs["Result"], wood_add.inputs[1])

    wood_ramp = nt.nodes.new("ShaderNodeMapRange")
    wood_ramp.interpolation_type = "SMOOTHSTEP"
    wood_ramp.clamp = True
    wood_ramp.inputs["From Min"].default_value = 0.28
    wood_ramp.inputs["From Max"].default_value = 0.72
    wood_ramp.inputs["To Min"].default_value = 0.0
    wood_ramp.inputs["To Max"].default_value = 1.0
    nt.links.new(wood_add.outputs["Value"], wood_ramp.inputs["Value"])

    veg_mix = nt.nodes.new("ShaderNodeMix")
    veg_mix.data_type = "RGBA"
    nt.links.new(wood_ramp.outputs["Result"], veg_mix.inputs["Factor"])
    nt.links.new(yard_mix.outputs[2], veg_mix.inputs[6])
    nt.links.new(wood_mix.outputs[2], veg_mix.inputs[7])

    # Warm limestone-gravel urban/commercial apron (R channel)
    imp_jitter = nt.nodes.new("ShaderNodeMapRange")
    imp_jitter.clamp = True
    imp_jitter.inputs["From Min"].default_value = 0.0
    imp_jitter.inputs["From Max"].default_value = 1.0
    imp_jitter.inputs["To Min"].default_value = -0.07
    imp_jitter.inputs["To Max"].default_value = 0.07
    nt.links.new(edge_noise.outputs["Fac"], imp_jitter.inputs["Value"])

    imp_add = nt.nodes.new("ShaderNodeMath")
    imp_add.operation = "ADD"
    nt.links.new(sep.outputs["Red"], imp_add.inputs[0])
    nt.links.new(imp_jitter.outputs["Result"], imp_add.inputs[1])

    imp_ramp = nt.nodes.new("ShaderNodeMapRange")
    imp_ramp.interpolation_type = "SMOOTHSTEP"
    imp_ramp.clamp = True
    imp_ramp.inputs["From Min"].default_value = 0.38
    imp_ramp.inputs["From Max"].default_value = 0.62
    imp_ramp.inputs["To Min"].default_value = 0.0
    imp_ramp.inputs["To Max"].default_value = 1.0
    nt.links.new(imp_add.outputs["Value"], imp_ramp.inputs["Value"])

    cover_mix = nt.nodes.new("ShaderNodeMix")
    cover_mix.data_type = "RGBA"
    nt.links.new(imp_ramp.outputs["Result"], cover_mix.inputs["Factor"])
    nt.links.new(veg_mix.outputs[2], cover_mix.inputs[6])
    nt.links.new(conc_mix.outputs[2], cover_mix.inputs[7])

    # Subtle warm ochre/sandstone gravel accent (B channel * 0.25)
    earth_fac = nt.nodes.new("ShaderNodeMath")
    earth_fac.operation = "MULTIPLY"
    earth_fac.use_clamp = True
    earth_fac.inputs[1].default_value = 0.25
    nt.links.new(sep.outputs["Blue"], earth_fac.inputs[0])

    earth_mix = nt.nodes.new("ShaderNodeMix")
    earth_mix.data_type = "RGBA"
    nt.links.new(earth_fac.outputs["Value"], earth_mix.inputs["Factor"])
    nt.links.new(cover_mix.outputs[2], earth_mix.inputs[6])
    earth_mix.inputs[7].default_value = _hex_to_rgba(earth_hex)

    _attach_cel_shade(nt, earth_mix.outputs[2], grain_strength=0.07, ao_strength=ao_strength, ao_distance=ao_distance)
    return mat


def _make_cel_roof_mat(
    name: str,
    hex_a: str,
    hex_b: str,
    ao_strength: float = 0.0,
    ao_distance: float = 12.0,
) -> bpy.types.Material:
    """Create subtly textured flat rooftop or ground surface with optional contact AO."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    tc = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 0.06
    noise.inputs["Detail"].default_value = 3.0
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba(hex_a)
    mix_col.inputs[7].default_value = _hex_to_rgba(hex_b)
    nt.links.new(noise.outputs["Fac"], mix_col.inputs["Factor"])

    _attach_cel_shade(nt, mix_col.outputs[2], grain_strength=0.07, ao_strength=ao_strength, ao_distance=ao_distance)
    return mat


def _uv_sep(nt: bpy.types.NodeTree, uv_name: str):
    uv_node = nt.nodes.new("ShaderNodeUVMap")
    uv_node.uv_map = uv_name
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(uv_node.outputs["UV"], sep.inputs["Vector"])
    return sep.outputs["X"], sep.outputs["Y"]


def _range_mask(nt: bpy.types.NodeTree, sock, lo: float, hi: float):
    gt = nt.nodes.new("ShaderNodeMath")
    gt.operation = "GREATER_THAN"
    gt.inputs[1].default_value = lo
    nt.links.new(sock, gt.inputs[0])

    lt = nt.nodes.new("ShaderNodeMath")
    lt.operation = "LESS_THAN"
    lt.inputs[1].default_value = hi
    nt.links.new(sock, lt.inputs[0])

    mul = nt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    nt.links.new(gt.outputs["Value"], mul.inputs[0])
    nt.links.new(lt.outputs["Value"], mul.inputs[1])
    return mul.outputs["Value"]


def _band_mask(nt: bpy.types.NodeTree, sock, period: float, lo: float, hi: float):
    d = nt.nodes.new("ShaderNodeMath")
    d.operation = "DIVIDE"
    d.inputs[1].default_value = period
    nt.links.new(sock, d.inputs[0])
    fr = nt.nodes.new("ShaderNodeMath")
    fr.operation = "FRACT"
    nt.links.new(d.outputs["Value"], fr.inputs[0])
    return _range_mask(nt, fr.outputs["Value"], lo, hi)


def _mul(nt: bpy.types.NodeTree, a, b):
    m = nt.nodes.new("ShaderNodeMath")
    m.operation = "MULTIPLY"
    nt.links.new(a, m.inputs[0])
    nt.links.new(b, m.inputs[1])
    return m.outputs["Value"]


def _make_punched_masonry_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Architectural masonry facade with solid corner piers, frieze, and ground storefront."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    # Solid corner piers + upper cornice frieze + above ground-floor plinth
    pier_mask = _range_mask(nt, un_x, 0.08, 0.92)
    upper_mask = _mul(nt, _range_mask(nt, um_y, 7.6, 9999.0), _range_mask(nt, un_y, 0.0, 0.90))

    u_win = _band_mask(nt, um_x, period=4.2, lo=0.24, hi=0.76)
    z_win = _band_mask(nt, um_y, period=3.9, lo=0.25, hi=0.78)
    upper_win = _mul(nt, _mul(nt, pier_mask, upper_mask), _mul(nt, u_win, z_win))

    # Ground-floor retail storefront bays (visible 3.2m .. 6.8m above buried base)
    gf_z = _range_mask(nt, um_y, 3.2, 6.8)
    gf_u = _band_mask(nt, um_x, period=4.2, lo=0.14, hi=0.86)
    gf_win = _mul(nt, _mul(nt, pier_mask, gf_z), gf_u)

    # Subtle cornice highlight stripe near top of facade
    cornice_band = _range_mask(nt, un_y, 0.90, 0.95)

    mix_base = nt.nodes.new("ShaderNodeMix")
    mix_base.data_type = "RGBA"
    mix_base.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_base.inputs[7].default_value = _hex_to_rgba("#EDE1CE")  # Stone cornice band
    nt.links.new(cornice_band, mix_base.inputs["Factor"])

    mix_gf = nt.nodes.new("ShaderNodeMix")
    mix_gf.data_type = "RGBA"
    nt.links.new(mix_base.outputs[2], mix_gf.inputs[6])
    mix_gf.inputs[7].default_value = _hex_to_rgba("#273549")
    nt.links.new(gf_win, mix_gf.inputs["Factor"])

    mix_up = nt.nodes.new("ShaderNodeMix")
    mix_up.data_type = "RGBA"
    nt.links.new(mix_gf.outputs[2], mix_up.inputs[6])
    mix_up.inputs[7].default_value = _hex_to_rgba("#31425B")
    nt.links.new(upper_win, mix_up.inputs["Factor"])

    _attach_cel_shade(nt, mix_up.outputs[2], grain_strength=0.07, ao_strength=0.14, ao_distance=10.0)
    return mat


def _make_ribbon_facade_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Clean horizontal architectural ribbon windows framed inside solid corner piers."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    pier_mask = _range_mask(nt, un_x, 0.07, 0.93)
    body_z = _mul(nt, _range_mask(nt, um_y, 7.2, 9999.0), _range_mask(nt, un_y, 0.0, 0.91))
    z_band = _band_mask(nt, um_y, period=4.0, lo=0.34, hi=0.80)
    bay_sep = _band_mask(nt, um_x, period=11.0, lo=0.05, hi=0.95)
    ribbon_win = _mul(nt, _mul(nt, pier_mask, body_z), _mul(nt, z_band, bay_sep))

    gf_win = _mul(nt, _mul(nt, pier_mask, _range_mask(nt, um_y, 3.2, 6.7)), _band_mask(nt, um_x, period=5.2, lo=0.14, hi=0.86))

    mix_gf = nt.nodes.new("ShaderNodeMix")
    mix_gf.data_type = "RGBA"
    mix_gf.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_gf.inputs[7].default_value = _hex_to_rgba("#28374C")
    nt.links.new(gf_win, mix_gf.inputs["Factor"])

    mix_rib = nt.nodes.new("ShaderNodeMix")
    mix_rib.data_type = "RGBA"
    nt.links.new(mix_gf.outputs[2], mix_rib.inputs[6])
    mix_rib.inputs[7].default_value = _hex_to_rgba("#354965")
    nt.links.new(ribbon_win, mix_rib.inputs["Factor"])

    _attach_cel_shade(nt, mix_rib.outputs[2], grain_strength=0.07, ao_strength=0.14, ao_distance=10.0)
    return mat


def _make_tower_curtain_mat(name: str, glass_hex: str) -> bpy.types.Material:
    """Skyscraper curtain wall with vertical sky gradient & solid top mechanical crown."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    # Subtle vertical tonal lift from warm base to airy sky crown
    grad_mix = nt.nodes.new("ShaderNodeMix")
    grad_mix.data_type = "RGBA"
    nt.links.new(un_y, grad_mix.inputs["Factor"])
    grad_mix.inputs[6].default_value = _hex_to_rgba("#C7BBAE")
    grad_mix.inputs[7].default_value = _hex_to_rgba(glass_hex)

    # Blend subtle warmth (only 35%) into glass hue
    glass_tint = nt.nodes.new("ShaderNodeMix")
    glass_tint.data_type = "RGBA"
    glass_tint.inputs["Factor"].default_value = 0.68
    nt.links.new(grad_mix.outputs[2], glass_tint.inputs[6])
    glass_tint.inputs[7].default_value = _hex_to_rgba(glass_hex)

    pier_mask = _range_mask(nt, un_x, 0.04, 0.96)
    shaft_mask = _range_mask(nt, un_y, 0.05, 0.93)
    u_pane = _band_mask(nt, um_x, period=3.2, lo=0.10, hi=0.90)
    z_pane = _band_mask(nt, um_y, period=4.0, lo=0.22, hi=0.86)
    is_glass = _mul(nt, _mul(nt, pier_mask, shaft_mask), _mul(nt, u_pane, z_pane))

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba("#DFD6C7")  # Stone/metal crown & mullions
    nt.links.new(glass_tint.outputs[2], mix_col.inputs[7])
    nt.links.new(is_glass, mix_col.inputs["Factor"])

    _attach_cel_shade(nt, mix_col.outputs[2], grain_strength=0.06, ao_strength=0.14, ao_distance=10.0)
    return mat


def _make_cel_parking_mat(name: str) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    _, um_y = _uv_sep(nt, "WallUV")
    un_x, _ = _uv_sep(nt, "WallNorm")
    pier = _range_mask(nt, un_x, 0.07, 0.93)
    bay = _band_mask(nt, um_y, period=3.2, lo=0.38, hi=0.88)
    is_bay = _mul(nt, pier, bay)

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba("#E8DFCC")
    mix_col.inputs[7].default_value = _hex_to_rgba("#454E63")
    nt.links.new(is_bay, mix_col.inputs["Factor"])

    _attach_cel_shade(nt, mix_col.outputs[2], grain_strength=0.07, ao_strength=0.14, ao_distance=10.0)
    return mat


def _make_cel_park_mat(name: str, hex_a: str, hex_b: str) -> bpy.types.Material:
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    tc = nt.nodes.new("ShaderNodeTexCoord")
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 0.035
    noise.inputs["Detail"].default_value = 2.0
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])

    ramp = nt.nodes.new("ShaderNodeMapRange")
    ramp.interpolation_type = "SMOOTHSTEP"
    ramp.clamp = True
    ramp.inputs["From Min"].default_value = 0.30
    ramp.inputs["From Max"].default_value = 0.70
    ramp.inputs["To Min"].default_value = 0.0
    ramp.inputs["To Max"].default_value = 1.0
    nt.links.new(noise.outputs["Fac"], ramp.inputs["Value"])

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba(hex_a)
    mix_col.inputs[7].default_value = _hex_to_rgba(hex_b)
    nt.links.new(ramp.outputs["Result"], mix_col.inputs["Factor"])

    _attach_cel_shade(nt, mix_col.outputs[2], grain_strength=0.06)
    return mat


def create_materials(tree_rim_ink: bool = False) -> dict[str, object]:
    """Create and return the pictorial Ligne-Claire material palette."""
    ribbon_indices = {1, 4, 7, 9}
    facades = [
        _make_ribbon_facade_mat(f"lc_facade_{i}", hx)
        if i in ribbon_indices
        else _make_punched_masonry_mat(f"lc_facade_{i}", hx)
        for i, hx in enumerate(FACADE_HEXES)
    ]
    glass_facades = [_make_tower_curtain_mat(f"lc_glass_{i}", hx) for i, hx in enumerate(GLASS_HEXES)]
    tree_kw = (
        {
            "ao_strength": 0.28,
            "ao_distance": 5.5,
            "rim_strength": 0.68,
            "rim_blend": 0.35,
            "rim_hex": "#1C1A26",
        }
        if tree_rim_ink
        else {}
    )
    tree_crowns = [
        _make_cel_mat("lc_tree_0", "#2E6E3E", grain_strength=0.05, **tree_kw),
        _make_cel_mat("lc_tree_1", "#3E8846", grain_strength=0.05, **tree_kw),
        _make_cel_mat("lc_tree_2", "#5A9A48", grain_strength=0.05, **tree_kw),
        _make_cel_mat("lc_tree_3", "#467D42", grain_strength=0.05, **tree_kw),
        _make_cel_mat("lc_tree_4", "#80A64C", grain_strength=0.05, **tree_kw),
        _make_cel_mat("lc_tree_5", "#356B45", grain_strength=0.05, **tree_kw),
    ]
    vehicle_colors = [_make_cel_mat(f"lc_veh_{i}", hx, grain_strength=0.03) for i, hx in enumerate(VEHICLE_HEXES)]
    umbrella_colors = [
        _make_cel_mat(f"lc_umb_{i}", hx, grain_strength=0.03)
        for i, hx in enumerate(("#E05A4F", "#ECA93A", "#3D9DB0", "#F0E2C6"))
    ]

    return {
        "facades": facades,
        "glass_facades": glass_facades,
        "parking_facade": _make_cel_parking_mat("lc_parking"),
        "roof": _make_cel_roof_mat("lc_roof", "#E3D3B5", "#D4C2A2"),
        "roof_styles": {
            "cream": _make_cel_roof_mat("lc_roof_cream", "#E3D3B5", "#D4C2A2"),
            "concrete": _make_cel_roof_mat("lc_roof_concrete", "#AEB5BE", "#9FA7B1"),
            "terracotta": _make_cel_roof_mat("lc_roof_terracotta", "#A27367", "#916459"),
            "slate": _make_cel_roof_mat("lc_roof_slate", "#5C677C", "#4E586C"),
            "charcoal": _make_cel_roof_mat("lc_roof_charcoal", "#42495B", "#373D4D"),
            "green": _make_cel_roof_mat("lc_roof_green", "#549F4C", "#458A3E"),
            "white_membrane": _make_cel_roof_mat("lc_roof_white", "#C6CBD1", "#B8BFC6"),
            "steel_blue": _make_cel_roof_mat("lc_roof_steel_blue", "#7B90A8", "#6B8098"),
            "copper_sage": _make_cel_roof_mat("lc_roof_copper_sage", "#7A9188", "#6B8279"),
        },
        "pitched_roof": _make_cel_mat("lc_pitched", "#C36247"),
        "gold_dome": _make_cel_mat("lc_gold_dome", "#F5C642"),
        "stadium_shell": _make_cel_mat("lc_stadium_shell", "#4E627A"),
        "stadium_rib": _make_cel_mat("lc_stadium_rib", "#F2F4F8"),
        "parapet": _make_cel_mat("lc_parapet", "#3E384A"),
        "hvac": _make_cel_mat("lc_hvac", "#B6B2A8"),
        "hvac_dark": _make_cel_mat("lc_hvac_dark", "#5A6272"),
        "skylight_glass": _make_cel_mat("lc_skylight", "#5CA8CA", grain_strength=0.03),
        "solar_panel": _make_cel_mat("lc_solar_panel", "#2D4C73", grain_strength=0.02),
        "roof_garden": _make_cel_mat("lc_roof_garden", "#4F9C4B", grain_strength=0.05),
        "wood_deck": _make_cel_mat("lc_wood_deck", "#B88454", grain_strength=0.05),
        "umbrella": umbrella_colors[0],
        "umbrella_colors": umbrella_colors,
        "lamp_post": _make_cel_mat("lc_lamp_post", "#2A2E39", grain_strength=0.02),
        "lamp_glow": _make_pure_emit_mat("lc_lamp_glow", "#FFD47A", strength=2.0),
        "landmark_white": _make_cel_mat("lc_lm_white", "#FAF4E8"),
        "landmark_accent": _make_cel_mat("lc_lm_accent", "#3B7EB8"),
        "ground": _make_cel_ground_mat("lc_ground", ao_strength=0.12, ao_distance=8.0),
        "park": _make_cel_park_mat("lc_park", "#54AE50", "#64BC58"),
        "preserve": _make_cel_park_mat("lc_preserve", "#467F50", "#558F5C"),
        "cemetery_lawn": _make_cel_park_mat("lc_cemetery_lawn", "#6F8E6E", "#7E9C7B"),
        "headstone_light": _make_cel_mat("lc_headstone_light", "#D8D5CE", grain_strength=0.04),
        "headstone_warm": _make_cel_mat("lc_headstone_warm", "#C9C3B7", grain_strength=0.04),
        "headstone_slate": _make_cel_mat("lc_headstone_slate", "#B2B6BA", grain_strength=0.04),
        "plaza": _make_cel_plaza_mat("lc_plaza"),
        "water": _make_cel_roof_mat("lc_water", "#2E90B2", "#47B6D4"),
        "sidewalk": _make_cel_roof_mat("lc_sidewalk", "#C9CFD5", "#BCC3CA", ao_strength=0.24, ao_distance=12.0),
        "road_major": _make_cel_roof_mat("lc_road_major", "#454D5D", "#3C4453", ao_strength=0.22, ao_distance=10.0),
        "road_local": _make_cel_roof_mat("lc_road_local", "#565F70", "#4D5566", ao_strength=0.22, ao_distance=10.0),
        "parking_lot": _make_cel_roof_mat("lc_parking_lot", "#525A6B", "#474F5F", ao_strength=0.22, ao_distance=10.0),
        "road_dash": _make_cel_mat("lc_road_dash", "#FBF5E8", grain_strength=0.02),
        "airfield_pavement": _make_cel_roof_mat("lc_airfield_pavement", "#687180", "#5C6574", ao_strength=0.18, ao_distance=12.0),
        "airfield_markings": _make_cel_mat("lc_airfield_markings", "#FBF5E8", grain_strength=0.02),
        "rail": _make_cel_mat("lc_rail", "#333644"),
        "rail_ballast": _make_cel_roof_mat("lc_rail_ballast", "#A89F92", "#968D80", ao_strength=0.22, ao_distance=8.0),
        "rail_tie": _make_cel_mat("lc_rail_tie", "#684C37", grain_strength=0.05),
        "rail_steel": _make_cel_mat("lc_rail_steel", "#262C38", grain_strength=0.02),
        "tree_crowns": tree_crowns,
        "tree_trunk": _make_cel_mat("lc_tree_trunk", "#694531"),
        "vehicle_colors": vehicle_colors,
        "vehicle_cabin": _make_cel_mat("lc_veh_cabin", "#394B63", grain_strength=0.02),
        "accent_red": _make_cel_mat("lc_accent_red", "#C4453E", grain_strength=0.04),
        "accent_blue": _make_cel_mat("lc_accent_blue", "#3F7EA6", grain_strength=0.04),
        "copper_green": _make_cel_mat("lc_copper_green", "#5C9A82", grain_strength=0.05),
        "sign_green": _make_cel_mat("lc_sign_green", "#2E6F52", grain_strength=0.03),
        "transit_stripe_1": _make_cel_mat("lc_transit_1", "#3874A8", grain_strength=0.03),
        "transit_stripe_2": _make_cel_mat("lc_transit_2", "#DFAD46", grain_strength=0.03),
        "transit_stripe_3": _make_cel_mat("lc_transit_3", "#D47542", grain_strength=0.03),
        "water_foam": _make_cel_mat("lc_water_foam", "#EDF8FC", grain_strength=0.02),
        "steel_light": _make_cel_mat("lc_steel_light", "#C8CED6", grain_strength=0.03),
        "sand": _make_cel_roof_mat("lc_sand", "#E6D6B3", "#DBC8A0"),
        "pier_wood": _make_cel_mat("lc_pier_wood", "#9E7852", grain_strength=0.06),
        "bus_body": _make_cel_mat("lc_bus_body", "#4F7CA8", grain_strength=0.02),
        "bus_stripe": _make_cel_mat("lc_bus_stripe", "#D8B064", grain_strength=0.02),
        "sports_turf": _make_cel_park_mat("lc_sports_turf", "#3F9B48", "#48A650"),
        "sports_turf_dark": _make_cel_park_mat("lc_sports_turf_dark", "#34853E", "#3B9245"),
        "sports_clay": _make_cel_roof_mat("lc_sports_clay", "#C88E5E", "#BC8253"),
        "sports_clay_dark": _make_cel_roof_mat("lc_sports_clay_dark", "#AE7245", "#A2673B"),
        "sports_track": _make_cel_roof_mat("lc_sports_track", "#B8523F", "#AA4937"),
        "sports_court_blue": _make_cel_roof_mat("lc_sports_court_blue", "#3F73A8", "#356695"),
        "sports_court_green": _make_cel_roof_mat("lc_sports_court_green", "#4B8F6A", "#41815E"),
        "sports_court_red": _make_cel_roof_mat("lc_sports_court_red", "#B85749", "#A84C3F"),
        "sports_sand": _make_cel_roof_mat("lc_sports_sand", "#E4D2A6", "#D9C493"),
        "sports_line": _make_cel_mat("lc_sports_line", "#FBF5E8", grain_strength=0.02),
        "sports_net": _make_cel_mat("lc_sports_net", "#2E3742", grain_strength=0.02),
    }


def _make_brick_industrial_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Historic red-brick warehouse / mill facade with tall dark industrial windows."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    pier_mask = _range_mask(nt, un_x, 0.04, 0.96)
    body_z = _mul(nt, _range_mask(nt, um_y, 6.2, 9999.0), _range_mask(nt, un_y, 0.0, 0.92))
    u_win = _band_mask(nt, um_x, period=3.6, lo=0.20, hi=0.80)
    z_win = _band_mask(nt, um_y, period=4.2, lo=0.20, hi=0.84)
    upper_win = _mul(nt, _mul(nt, pier_mask, body_z), _mul(nt, u_win, z_win))

    gf_win = _mul(nt, _mul(nt, pier_mask, _range_mask(nt, um_y, 3.0, 5.8)), _band_mask(nt, um_x, period=4.0, lo=0.14, hi=0.86))
    cornice = _range_mask(nt, un_y, 0.92, 0.97)

    mix_base = nt.nodes.new("ShaderNodeMix")
    mix_base.data_type = "RGBA"
    mix_base.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_base.inputs[7].default_value = _hex_to_rgba("#D8C9B4")
    nt.links.new(cornice, mix_base.inputs["Factor"])

    mix_gf = nt.nodes.new("ShaderNodeMix")
    mix_gf.data_type = "RGBA"
    nt.links.new(mix_base.outputs[2], mix_gf.inputs[6])
    mix_gf.inputs[7].default_value = _hex_to_rgba("#242E3D")
    nt.links.new(gf_win, mix_gf.inputs["Factor"])

    mix_up = nt.nodes.new("ShaderNodeMix")
    mix_up.data_type = "RGBA"
    nt.links.new(mix_gf.outputs[2], mix_up.inputs[6])
    mix_up.inputs[7].default_value = _hex_to_rgba("#2D3A4D")
    nt.links.new(upper_win, mix_up.inputs["Factor"])

    _attach_cel_shade(nt, mix_up.outputs[2], grain_strength=0.08, ao_strength=0.15, ao_distance=10.0)
    return mat


def _make_granite_tower_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """High-rise dark granite / stone tower with strong vertical piers and reflective glass ribs."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    pier_mask = _range_mask(nt, un_x, 0.06, 0.94)
    shaft_mask = _range_mask(nt, un_y, 0.04, 0.95)
    u_rib = _band_mask(nt, um_x, period=2.8, lo=0.22, hi=0.78)
    z_band = _band_mask(nt, um_y, period=4.4, lo=0.22, hi=0.84)
    is_glass = _mul(nt, _mul(nt, pier_mask, shaft_mask), _mul(nt, u_rib, z_band))

    mix_col = nt.nodes.new("ShaderNodeMix")
    mix_col.data_type = "RGBA"
    mix_col.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_col.inputs[7].default_value = _hex_to_rgba("#2B3B52")
    nt.links.new(is_glass, mix_col.inputs["Factor"])

    _attach_cel_shade(nt, mix_col.outputs[2], grain_strength=0.06, ao_strength=0.15, ao_distance=12.0)
    return mat


def _make_white_modernist_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Gleaming white porcelain-panel modernist museum / pavilion facade."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    # Crisp subtle porcelain panel grid seams
    u_seam = _band_mask(nt, um_x, period=3.0, lo=0.0, hi=0.06)
    z_seam = _band_mask(nt, um_y, period=3.0, lo=0.0, hi=0.06)
    seam_raw = nt.nodes.new("ShaderNodeMath")
    seam_raw.operation = "MAXIMUM"
    nt.links.new(u_seam, seam_raw.inputs[0])
    nt.links.new(z_seam, seam_raw.inputs[1])

    # Restrained horizontal modernist glazing strip
    win_band = _mul(nt, _range_mask(nt, un_x, 0.08, 0.92), _mul(nt, _range_mask(nt, um_y, 3.6, 8.6), _band_mask(nt, um_x, period=8.0, lo=0.22, hi=0.78)))

    mix_seam = nt.nodes.new("ShaderNodeMix")
    mix_seam.data_type = "RGBA"
    mix_seam.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_seam.inputs[7].default_value = _hex_to_rgba("#D6D3CB")
    nt.links.new(seam_raw.outputs["Value"], mix_seam.inputs["Factor"])

    mix_win = nt.nodes.new("ShaderNodeMix")
    mix_win.data_type = "RGBA"
    nt.links.new(mix_seam.outputs[2], mix_win.inputs[6])
    mix_win.inputs[7].default_value = _hex_to_rgba("#4E7391")
    nt.links.new(win_band, mix_win.inputs["Factor"])

    _attach_cel_shade(nt, mix_win.outputs[2], grain_strength=0.03, ao_strength=0.14, ao_distance=10.0)
    return mat


def _make_limestone_civic_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Cut civic granite / limestone facade with tall classical punched windows and cornice."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    pier_mask = _range_mask(nt, un_x, 0.08, 0.92)
    upper_mask = _mul(nt, _range_mask(nt, um_y, 4.4, 9999.0), _range_mask(nt, un_y, 0.0, 0.87))
    u_win = _band_mask(nt, um_x, period=4.0, lo=0.28, hi=0.72)
    z_win = _band_mask(nt, um_y, period=4.8, lo=0.22, hi=0.80)
    wins = _mul(nt, _mul(nt, pier_mask, upper_mask), _mul(nt, u_win, z_win))

    cornice = _range_mask(nt, un_y, 0.88, 0.95)
    mix_corn = nt.nodes.new("ShaderNodeMix")
    mix_corn.data_type = "RGBA"
    mix_corn.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_corn.inputs[7].default_value = _hex_to_rgba("#E4E1D9")
    nt.links.new(cornice, mix_corn.inputs["Factor"])

    mix_win = nt.nodes.new("ShaderNodeMix")
    mix_win.data_type = "RGBA"
    nt.links.new(mix_corn.outputs[2], mix_win.inputs[6])
    mix_win.inputs[7].default_value = _hex_to_rgba("#38495E")
    nt.links.new(wins, mix_win.inputs["Factor"])

    _attach_cel_shade(nt, mix_win.outputs[2], grain_strength=0.06, ao_strength=0.14, ao_distance=10.0)
    return mat


def _make_retail_glass_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Warm stone piers with wide modern commercial storefront / clerestory glass bands."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    pier_mask = _range_mask(nt, un_x, 0.05, 0.95)
    gf_glass = _mul(nt, _mul(nt, pier_mask, _range_mask(nt, um_y, 3.2, 6.4)), _band_mask(nt, um_x, period=9.0, lo=0.14, hi=0.86))
    cornice = _range_mask(nt, un_y, 0.88, 0.96)

    mix_c = nt.nodes.new("ShaderNodeMix")
    mix_c.data_type = "RGBA"
    mix_c.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_c.inputs[7].default_value = _hex_to_rgba("#ECE7DC")
    nt.links.new(cornice, mix_c.inputs["Factor"])

    mix_g = nt.nodes.new("ShaderNodeMix")
    mix_g.data_type = "RGBA"
    nt.links.new(mix_c.outputs[2], mix_g.inputs[6])
    mix_g.inputs[7].default_value = _hex_to_rgba("#527A96")
    nt.links.new(gf_glass, mix_g.inputs["Factor"])

    _attach_cel_shade(nt, mix_g.outputs[2], grain_strength=0.05, ao_strength=0.13, ao_distance=10.0)
    return mat


def _make_mausoleum_stone_mat(name: str, wall_hex: str) -> bpy.types.Material:
    """Quiet classical ashlar limestone facade for cemetery mausoleums and chapels."""
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    um_x, um_y = _uv_sep(nt, "WallUV")
    un_x, un_y = _uv_sep(nt, "WallNorm")

    u_course = _band_mask(nt, um_y, period=1.6, lo=0.0, hi=0.09)
    cornice = _range_mask(nt, un_y, 0.84, 0.94)
    # Single restrained arched/rectangular doorway hint near center of long walls
    door = _mul(nt, _range_mask(nt, un_x, 0.42, 0.58), _range_mask(nt, un_y, 0.12, 0.58))

    mix_course = nt.nodes.new("ShaderNodeMix")
    mix_course.data_type = "RGBA"
    mix_course.inputs[6].default_value = _hex_to_rgba(wall_hex)
    mix_course.inputs[7].default_value = _hex_to_rgba("#BFB9AD")
    nt.links.new(u_course, mix_course.inputs["Factor"])

    mix_corn = nt.nodes.new("ShaderNodeMix")
    mix_corn.data_type = "RGBA"
    nt.links.new(mix_course.outputs[2], mix_corn.inputs[6])
    mix_corn.inputs[7].default_value = _hex_to_rgba("#E4E0D6")
    nt.links.new(cornice, mix_corn.inputs["Factor"])

    mix_door = nt.nodes.new("ShaderNodeMix")
    mix_door.data_type = "RGBA"
    nt.links.new(mix_corn.outputs[2], mix_door.inputs[6])
    mix_door.inputs[7].default_value = _hex_to_rgba("#4A4F55")
    nt.links.new(door, mix_door.inputs["Factor"])

    _attach_cel_shade(nt, mix_door.outputs[2], grain_strength=0.05, ao_strength=0.14, ao_distance=8.0)
    return mat


def make_custom_facade_mat(
    name: str,
    wall_hex: str,
    facade_style: str = "masonry",
) -> bpy.types.Material:
    """Create a custom Ligne-Claire facade material from hero/OSM color and style."""
    hx = wall_hex if (isinstance(wall_hex, str) and wall_hex.startswith("#") and len(wall_hex) == 7) else "#D8CEBC"
    fs = (facade_style or "masonry").strip().lower()
    if fs == "brick_industrial":
        return _make_brick_industrial_mat(name, hx)
    if fs == "granite_tower":
        return _make_granite_tower_mat(name, hx)
    if fs == "white_modernist":
        return _make_white_modernist_mat(name, hx)
    if fs == "limestone_civic":
        return _make_limestone_civic_mat(name, hx)
    if fs == "retail_glass":
        return _make_retail_glass_mat(name, hx)
    if fs == "mausoleum_stone":
        return _make_mausoleum_stone_mat(name, hx)
    if fs == "ribbon":
        return _make_ribbon_facade_mat(name, hx)
    return _make_punched_masonry_mat(name, hx)


def _rgba_to_hex(rgba) -> str:
    def _srgb(c: float) -> int:
        c = max(0.0, min(1.0, float(c)))
        s = c * 12.92 if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
        return max(0, min(255, int(round(s * 255.0))))

    return f"#{_srgb(rgba[0]):02X}{_srgb(rgba[1]):02X}{_srgb(rgba[2]):02X}"


def convert_imported_materials_to_cel(objs: list[bpy.types.Object]) -> int:
    """Convert imported GLB/GLTF Principled BSDF materials into native Ligne-Claire cel shaders."""
    converted: dict[str, bpy.types.Material] = {}
    for obj in objs:
        if obj.type != "MESH" or not obj.data:
            continue
        mesh = obj.data
        if len(mesh.materials) == 0:
            if "__default__" not in converted:
                converted["__default__"] = _make_cel_mat("lc_glb_default", "#D8D0C0", grain_strength=0.04, ao_strength=0.14)
            mesh.materials.append(converted["__default__"])
            continue
        for idx, mat in enumerate(mesh.materials):
            if mat is None:
                continue
            if mat.name in converted:
                mesh.materials[idx] = converted[mat.name]
                continue
            hex_col = "#D8D0C0"
            if mat.use_nodes and mat.node_tree:
                for node in mat.node_tree.nodes:
                    if node.type == "BSDF_PRINCIPLED":
                        bc = node.inputs.get("Base Color")
                        if bc is not None:
                            hex_col = _rgba_to_hex(bc.default_value)
                        break
            cel_mat = _make_cel_mat(f"lc_glb_{mat.name}", hex_col, grain_strength=0.04, ao_strength=0.14, ao_distance=8.0)
            converted[mat.name] = cel_mat
            mesh.materials[idx] = cel_mat
    return len(converted)


def setup_lighting_and_render(
    scene: bpy.types.Scene,
    ink_collection: bpy.types.Collection | None = None,
) -> None:
    """Configure golden-afternoon Ligne-Claire lighting and two-tier calligraphic ink."""
    scene.render.engine = "BLENDER_EEVEE"
    scene.eevee.taa_render_samples = 24
    scene.eevee.use_shadows = True

    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0

    world = bpy.data.worlds.new("MiniCities_LigneClaire")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = _hex_to_rgba("#BFD4EE")
        bg.inputs["Strength"].default_value = 0.56

    sun_data = bpy.data.lights.new(name="Sun_Key", type="SUN")
    sun_data.energy = 3.5
    sun_data.color = (1.0, 0.93, 0.82)
    sun_data.angle = math.radians(1.2)
    sun_obj = bpy.data.objects.new(name="Sun_Key", object_data=sun_data)
    scene.collection.objects.link(sun_obj)
    sun_pos = Vector((-920.0, 380.0, 740.0))
    sun_obj.location = sun_pos
    sun_obj.rotation_euler = (Vector((0.0, 0.0, 0.0)) - sun_pos).to_track_quat("-Z", "Y").to_euler()

    scene.render.use_freestyle = True
    vl = bpy.context.view_layer
    fs = vl.freestyle_settings
    fs.crease_angle = math.radians(52.0)

    # Tier 1: Bold espresso-indigo hand-inked silhouettes
    ls_sil = fs.linesets.new("lc_silhouette")
    ls_sil.select_contour = True
    ls_sil.select_border = True
    ls_sil.select_crease = False
    ls_sil.select_silhouette = False
    if ink_collection is not None:
        ls_sil.select_by_collection = True
        ls_sil.collection = ink_collection
    ls_sil.linestyle.color = (0.10, 0.08, 0.13)
    ls_sil.linestyle.thickness = 2.15

    cal = ls_sil.linestyle.thickness_modifiers.new(name="HandInkCalligraphy", type="CALLIGRAPHY")
    if hasattr(cal, "thickness_min"):
        cal.thickness_min = 1.55
    if hasattr(cal, "thickness_max"):
        cal.thickness_max = 2.45
    if hasattr(cal, "orientation"):
        cal.orientation = math.radians(55.0)

    sn_sil = ls_sil.linestyle.geometry_modifiers.new(name="InkWobble", type="SPATIAL_NOISE")
    if hasattr(sn_sil, "amplitude"):
        sn_sil.amplitude = 0.45
    if hasattr(sn_sil, "scale"):
        sn_sil.scale = 18.0
    if hasattr(sn_sil, "octaves"):
        sn_sil.octaves = 2
    if hasattr(sn_sil, "smooth"):
        sn_sil.smooth = True

    # Tier 2: Crisp building corner & roofline creases
    ls_cr = fs.linesets.new("lc_creases")
    ls_cr.select_contour = False
    ls_cr.select_border = False
    ls_cr.select_crease = True
    ls_cr.select_silhouette = False
    if ink_collection is not None:
        ls_cr.select_by_collection = True
        ls_cr.collection = ink_collection
    ls_cr.linestyle.color = (0.16, 0.13, 0.20)
    ls_cr.linestyle.thickness = 1.25
    ls_cr.linestyle.alpha = 0.86

    sn_cr = ls_cr.linestyle.geometry_modifiers.new(name="CreaseWobble", type="SPATIAL_NOISE")
    if hasattr(sn_cr, "amplitude"):
        sn_cr.amplitude = 0.25
    if hasattr(sn_cr, "scale"):
        sn_cr.scale = 18.0
    if hasattr(sn_cr, "octaves"):
        sn_cr.octaves = 2
    if hasattr(sn_cr, "smooth"):
        sn_cr.smooth = True
