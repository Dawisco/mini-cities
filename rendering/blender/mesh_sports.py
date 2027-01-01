"""Procedural sports field, court, and running track surface meshes (9C.6)."""

from __future__ import annotations

import bpy

from mesh_terrain import _build_tris_mesh

# Z offsets sit above parks (0.16) / cemeteries (0.17) and below plazas (0.40).
# Ordered lowest to highest so overlapping overlays (lines, nets) render cleanly.
_SPORTS_LAYER_ORDER: tuple[tuple[str, float, str], ...] = (
    ("sports_track", 0.185, "park"),
    ("sports_court_blue", 0.190, "park"),
    ("sports_court_green", 0.190, "park"),
    ("sports_court_red", 0.190, "park"),
    ("sports_sand", 0.190, "park"),
    ("sports_turf", 0.192, "park"),
    ("sports_turf_dark", 0.196, "park"),
    ("sports_clay", 0.198, "park"),
    ("sports_clay_dark", 0.202, "park"),
    ("sports_line", 0.214, "park"),
    ("sports_net", 0.216, "park"),
)


def build_sports_surfaces(scene_data: dict, mats: dict) -> int:
    """Build one welded draped mesh per sports material layer; return total triangles added."""
    layers = scene_data.get("sports_layers") or {}
    if not layers:
        return 0
    total_tris = 0
    for mat_key, z_off, fallback in _SPORTS_LAYER_ORDER:
        tris = layers.get(mat_key)
        if not tris:
            continue
        mat = mats.get(mat_key) or mats.get(fallback)
        if mat is None:
            continue
        _build_tris_mesh(f"Sports_{mat_key}", tris, z_off, mat)
        total_tris += len(tris)
    return total_tris
