"""Shared orthographic camera constants, per-cell positioning, and depth math."""

from __future__ import annotations

import math

ISO_STANDOFF_XY_M = 1600.0
ISO_STANDOFF_Z_M = math.hypot(ISO_STANDOFF_XY_M, ISO_STANDOFF_XY_M)
ISO_STANDOFF_DIST_M = 3200.0
ISO_CLIP_START_M = 10.0
ISO_CLIP_END_M = 8000.0
DEPTH_MIN_M = 800.0
DEPTH_MAX_M = 5800.0
SINGLE_PASS_DEPTH_MAX_SPAN_M = 2600.0
INV_SQRT2 = 1.0 / math.sqrt(2.0)


def cell_uv_center_m(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
) -> tuple[float, float]:
    """Return orthographic (u, v) center offsets in meters for grid cell (tx, ty)."""
    u = ((tx + 0.5) / grid_n - 0.5) * world_span_m
    v = (0.5 - (ty + 0.5) / grid_n) * world_span_m
    return u, v


def cell_ground_target_xyz(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    z_mean_rel: float,
) -> tuple[float, float, float]:
    """Return world (x, y, z) ground target intersected by cell (tx, ty)'s center ray."""
    u, v = cell_uv_center_m(tx, ty, grid_n, world_span_m)
    return (
        u * INV_SQRT2 + v,
        -u * INV_SQRT2 + v,
        float(z_mean_rel),
    )


def cell_camera_location_xyz(
    tx: int,
    ty: int,
    grid_n: int,
    world_span_m: float,
    z_mean_rel: float,
) -> tuple[float, float, float]:
    """Place cell camera along the exact view ray at a constant 3200 m ground standoff."""
    gx, gy, gz = cell_ground_target_xyz(tx, ty, grid_n, world_span_m, z_mean_rel)
    return (
        gx - ISO_STANDOFF_XY_M,
        gy - ISO_STANDOFF_XY_M,
        gz + ISO_STANDOFF_Z_M,
    )


def cell_row_for_py(py: float, canvas_px: float, grid_n: int) -> int:
    """Return clamped grid row index `ty` containing canvas pixel `py`."""
    if grid_n <= 1 or canvas_px <= 0:
        return 0
    return max(0, min(grid_n - 1, int(math.floor((py / canvas_px) * grid_n))))


def compute_camera_depth_m(
    wx: float,
    wy: float,
    wz: float,
    z_mean_rel: float,
    *,
    py: float | None = None,
    canvas_px: float | None = None,
    grid_n: int = 1,
    world_span_m: float = 0.0,
    depth_mode: str = "global",
) -> float:
    """Compute metric distance along the camera view direction matching Blender's Z pass."""
    d_global = ISO_STANDOFF_DIST_M + 0.5 * (wx + wy) - (wz - z_mean_rel) * INV_SQRT2
    if depth_mode == "cell_local" and grid_n > 1 and py is not None and canvas_px:
        ty = cell_row_for_py(py, canvas_px, grid_n)
        _, v_cell = cell_uv_center_m(0, ty, grid_n, world_span_m)
        return d_global - v_cell
    return d_global
