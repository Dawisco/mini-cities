"""Procedural airfield pavement and runway marking surface meshes."""

from __future__ import annotations

from mesh_terrain import _build_tris_mesh

# Z offsets sit above plazas (0.40) and water (0.45), safely clearing the 0.25 m
# pavement terrain_tol_m chord tolerance, and below parking lots (0.50) / roads (0.80).
_AIRFIELD_LAYER_ORDER: tuple[tuple[str, float, str, str], ...] = (
    ("airfield_pavement", 0.48, "parking_lot", "Airfield_Pavement"),
    ("airfield_markings", 0.58, "road_dash", "Airfield_Markings"),
)


def build_airfield_surfaces(scene_data: dict, mats: dict) -> int:
    """Build welded draped meshes for airfield pavement and markings; return total triangles added."""
    layers = scene_data.get("airfield_layers") or {}
    if not layers:
        return 0
    total_tris = 0
    for mat_key, z_off, fallback, obj_name in _AIRFIELD_LAYER_ORDER:
        tris = layers.get(mat_key)
        if not tris:
            continue
        mat = mats.get(mat_key) or mats.get(fallback)
        if mat is None:
            continue
        _build_tris_mesh(obj_name, tris, z_off, mat)
        total_tris += len(tris)
    return total_tris
