"""Shared chunk-frame validation, analytic 45-deg ortho projection, and landmark verification.

Note: Keep `rendering/common/camera.py` stdlib-only for Blender's bundled Python.
This module adds numpy/pyproj-backed helpers used by host Python build & export tools.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any

import numpy as np
from pyproj import Transformer

from rendering.common.camera import (
    INV_SQRT2,
    ISO_STANDOFF_DIST_M,
    compute_camera_depth_m,
)

DEFAULT_ATTRIBUTION = "Overture Maps (ODbL / CDLA Permissive 2.0)"

__all__ = [
    "ChunkFrame",
    "DEFAULT_ATTRIBUTION",
    "INV_SQRT2",
    "ISO_STANDOFF_DIST_M",
    "compute_camera_depth_m",
    "compute_ortho_basis",
    "get_chunk_frame",
    "project_rel_point",
    "project_rel_xyz",
    "validate_landmarks",
    "verify_landmark_projection",
]


@dataclass(frozen=True)
class ChunkFrame:
    """Validated, immutable chunked master-grid frame derived from a city YAML config."""

    crs_metric: str
    world_span_m: float
    grid_n: int
    sector_cells: int
    cell_px: int
    origin_utm: tuple[float, float]
    z_min_m: float
    z_mean_rel_m: float
    z_min_rel_m: float
    z_max_rel_m: float
    cell_halo_m: float
    min_cell_halo_m: float
    samples: int
    iso_standoff_dist_m: float = ISO_STANDOFF_DIST_M

    @property
    def canvas_px(self) -> int:
        return self.grid_n * self.cell_px

    @property
    def ground_msl_m(self) -> float:
        return self.z_min_m + self.z_mean_rel_m


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool) or val is None:
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def _is_positive_int(val: Any) -> bool:
    if isinstance(val, bool) or val is None:
        return False
    try:
        iv = int(val)
        return iv >= 1 and float(val) == float(iv)
    except (TypeError, ValueError):
        return False


def get_chunk_frame(cfg: dict) -> ChunkFrame:
    """Validate and return the required ChunkFrame from a city YAML config.

    Requires: crs_metric, chunking.world_span_m, chunking.grid_n, chunking.cell_px,
    chunking.origin_utm, chunking.z_min_m, chunking.z_mean_rel_m, and
    chunking.sector_cells (when chunking.sector_cache_dir is configured).
    """
    errors: list[str] = []
    chunk_cfg = cfg.get("chunking") if isinstance(cfg, dict) else None
    if not isinstance(chunk_cfg, dict):
        chunk_cfg = {}

    crs_metric_raw = cfg.get("crs_metric") if isinstance(cfg, dict) else None
    crs_metric = str(crs_metric_raw).strip() if crs_metric_raw is not None else ""
    if not crs_metric:
        errors.append("crs_metric (non-empty string)")

    world_span_raw = chunk_cfg.get("world_span_m")
    if not _is_finite_number(world_span_raw) or float(world_span_raw) <= 0.0:
        errors.append("chunking.world_span_m (finite > 0)")

    grid_n_raw = chunk_cfg.get("grid_n")
    if not _is_positive_int(grid_n_raw):
        errors.append("chunking.grid_n (int >= 1)")

    cell_px_raw = chunk_cfg.get("cell_px")
    if not _is_positive_int(cell_px_raw):
        errors.append("chunking.cell_px (int >= 1)")

    origin_raw = chunk_cfg.get("origin_utm")
    if (
        not isinstance(origin_raw, (list, tuple))
        or len(origin_raw) != 2
        or not _is_finite_number(origin_raw[0])
        or not _is_finite_number(origin_raw[1])
    ):
        errors.append("chunking.origin_utm ([easting, northing] finite floats)")

    z_min_raw = chunk_cfg.get("z_min_m")
    if not _is_finite_number(z_min_raw):
        errors.append("chunking.z_min_m (finite float)")

    z_mean_raw = chunk_cfg.get("z_mean_rel_m")
    if not _is_finite_number(z_mean_raw):
        errors.append("chunking.z_mean_rel_m (finite float)")

    sector_cells_raw = chunk_cfg.get("sector_cells")
    has_sector_cache = bool(chunk_cfg.get("sector_cache_dir"))
    if has_sector_cache:
        if not _is_positive_int(sector_cells_raw):
            errors.append("chunking.sector_cells (int >= 1; required when sector_cache_dir is set)")
    elif sector_cells_raw is not None and not _is_positive_int(sector_cells_raw):
        errors.append("chunking.sector_cells (int >= 1)")

    if errors:
        raise ValueError(
            "Invalid or incomplete city chunk frame configuration; missing/invalid fields: "
            + ", ".join(errors)
        )

    grid_n = int(grid_n_raw)
    sector_cells = int(sector_cells_raw) if sector_cells_raw is not None else grid_n
    z_mean_rel_m = float(z_mean_raw)
    z_min_rel_raw = chunk_cfg.get("z_min_rel_m")
    z_max_rel_raw = chunk_cfg.get("z_max_rel_m")
    cell_halo_raw = chunk_cfg.get("cell_halo_m")
    min_halo_raw = chunk_cfg.get("min_cell_halo_m")
    samples_raw = chunk_cfg.get("samples")
    standoff_raw = chunk_cfg.get("iso_standoff_dist_m")

    return ChunkFrame(
        crs_metric=crs_metric,
        world_span_m=float(world_span_raw),
        grid_n=grid_n,
        sector_cells=sector_cells,
        cell_px=int(cell_px_raw),
        origin_utm=(float(origin_raw[0]), float(origin_raw[1])),
        z_min_m=float(z_min_raw),
        z_mean_rel_m=z_mean_rel_m,
        z_min_rel_m=float(z_min_rel_raw) if _is_finite_number(z_min_rel_raw) else -30.0,
        z_max_rel_m=(
            float(z_max_rel_raw)
            if _is_finite_number(z_max_rel_raw)
            else z_mean_rel_m + 280.0
        ),
        cell_halo_m=float(cell_halo_raw) if _is_finite_number(cell_halo_raw) else 220.0,
        min_cell_halo_m=float(min_halo_raw) if _is_finite_number(min_halo_raw) else 90.0,
        samples=int(samples_raw) if _is_positive_int(samples_raw) else 24,
        iso_standoff_dist_m=(
            float(standoff_raw) if _is_finite_number(standoff_raw) else ISO_STANDOFF_DIST_M
        ),
    )


def compute_ortho_basis(canvas_px: float, world_span_m: float, z_mean_rel_m: float) -> dict:
    """Return the closed-form 45-deg isometric orthographic projection basis."""
    scale = float(canvas_px) / float(world_span_m)
    half = float(canvas_px) * 0.5
    return {
        "origin_px": [half, half + scale * float(z_mean_rel_m) * INV_SQRT2],
        "dx_per_m": [scale * INV_SQRT2, -0.5 * scale],
        "dy_per_m": [-scale * INV_SQRT2, -0.5 * scale],
        "dz_per_m": [0.0, -scale * INV_SQRT2],
    }


def project_rel_xyz(x_rel: Any, y_rel: Any, z_rel: Any, basis: dict):
    """Project relative metric (x_rel, y_rel, z_rel) to canvas (px, py) for scalars or arrays."""
    ox, oy = basis["origin_px"]
    dx = basis["dx_per_m"]
    dy = basis["dy_per_m"]
    dz = basis["dz_per_m"]
    px = ox + dx[0] * x_rel + dy[0] * y_rel + dz[0] * z_rel
    py = oy + dx[1] * x_rel + dy[1] * y_rel + dz[1] * z_rel
    return px, py


def project_rel_point(
    x_rel: float,
    y_rel: float,
    z_rel: float,
    basis: dict,
    ndigits: int = 2,
) -> tuple[float, float]:
    """Project a single relative metric point to rounded canvas (px, py)."""
    px, py = project_rel_xyz(float(x_rel), float(y_rel), float(z_rel), basis)
    return round(float(px), ndigits), round(float(py), ndigits)


def verify_landmark_projection(
    landmarks: list[dict],
    city_meta: dict,
    *,
    tol_px: float = 0.75,
    rel_tol_m: float = 0.05,
) -> float:
    """Independently cross-check stored landmark (x_rel, y_rel, px, py) via pyproj & analytic ortho."""
    crs_metric = city_meta["crs_metric"]
    cx, cy = float(city_meta["origin_utm"][0]), float(city_meta["origin_utm"][1])
    canvas_px = float(city_meta["canvas_px"])
    world_span_m = float(city_meta["world_span_m"])
    basis = city_meta["camera_projection"]

    if _is_finite_number(city_meta.get("z_mean_rel_m")):
        z_mean_rel_m = float(city_meta["z_mean_rel_m"])
    else:
        dz_y = float(basis["dz_per_m"][1])
        origin_py = float(basis["origin_px"][1])
        z_mean_rel_m = (origin_py - canvas_px * 0.5) / -dz_y if dz_y != 0.0 else 0.0

    tf = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    analytic_basis = compute_ortho_basis(canvas_px, world_span_m, z_mean_rel_m)

    max_err = 0.0
    worst_id = ""
    for lm in landmarks:
        if not all(k in lm for k in ("lon", "lat", "z_rel", "px", "py")):
            continue
        lm_id = str(lm.get("id") or lm.get("name") or "<unknown>")
        mx, my = tf.transform(float(lm["lon"]), float(lm["lat"]))
        x_ind = mx - cx
        y_ind = my - cy
        if "x_rel" in lm and "y_rel" in lm:
            rel_err = max(abs(x_ind - float(lm["x_rel"])), abs(y_ind - float(lm["y_rel"])))
            if rel_err > rel_tol_m:
                raise RuntimeError(
                    f"Landmark '{lm_id}' metric offset mismatch: {rel_err:.4f} m > {rel_tol_m:.4f} m"
                )
        z_rel = float(lm["z_rel"])
        lm_px = float(lm["px"])
        lm_py = float(lm["py"])
        px_ind, py_ind = project_rel_xyz(x_ind, y_ind, z_rel, analytic_basis)
        px_bas, py_bas = project_rel_xyz(x_ind, y_ind, z_rel, basis)
        err = max(
            abs(float(px_ind) - lm_px),
            abs(float(py_ind) - lm_py),
            abs(float(px_bas) - lm_px),
            abs(float(py_bas) - lm_py),
        )
        if err > max_err:
            max_err = err
            worst_id = lm_id

    if max_err >= tol_px:
        raise RuntimeError(
            f"camera_projection independent alignment check failed on '{worst_id}': "
            f"max error {max_err:.3f} px >= {tol_px:.3f} px"
        )
    return max_err


def _normalize_landmark_name(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


def validate_landmarks(
    landmarks: list[dict],
    crs_metric: str,
    *,
    min_separation_m: float = 25.0,
) -> None:
    """Validate landmark records for required fields, unique IDs/names, and minimum separation."""
    if not crs_metric:
        raise ValueError("crs_metric is required for validate_landmarks")

    seen_ids: set[str] = set()
    seen_names: dict[str, str] = {}
    coords_ll: list[tuple[str, float, float]] = []

    for idx, lm in enumerate(landmarks):
        if not isinstance(lm, dict):
            raise ValueError(f"Landmark entry #{idx} must be an object")
        lm_id = str(lm.get("id") or "").strip()
        if not lm_id:
            raise ValueError(f"Landmark entry #{idx} missing non-empty 'id'")
        if lm_id in seen_ids:
            raise ValueError(f"Duplicate landmark id: '{lm_id}'")
        seen_ids.add(lm_id)

        name = str(lm.get("name") or "").strip()
        if not name:
            raise ValueError(f"Landmark '{lm_id}' missing non-empty 'name'")
        norm_name = _normalize_landmark_name(name)
        if norm_name in seen_names:
            raise ValueError(
                f"Duplicate landmark name '{name}': '{seen_names[norm_name]}' and '{lm_id}'"
            )
        seen_names[norm_name] = lm_id

        lon = lm.get("lon")
        lat = lm.get("lat")
        if not _is_finite_number(lon) or not _is_finite_number(lat):
            raise ValueError(f"Landmark '{lm_id}' missing valid finite lon/lat")
        coords_ll.append((lm_id, float(lon), float(lat)))

    if min_separation_m <= 0.0 or len(coords_ll) < 2:
        return

    tf = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    lons = np.array([c[1] for c in coords_ll], dtype=np.float64)
    lats = np.array([c[2] for c in coords_ll], dtype=np.float64)
    xs, ys = tf.transform(lons, lats)

    min_sep2 = float(min_separation_m) ** 2
    n = len(coords_ll)
    for i in range(n):
        xi = float(xs[i])
        yi = float(ys[i])
        dx = xs[i + 1 :] - xi
        dy = ys[i + 1 :] - yi
        d2 = dx * dx + dy * dy
        hits = np.flatnonzero(d2 < min_sep2)
        if hits.size > 0:
            j = i + 1 + int(hits[0])
            dist = float(math.sqrt(float(d2[hits[0]])))
            raise ValueError(
                f"Landmarks too close ({dist:.1f} m < {min_separation_m:.1f} m): "
                f"'{coords_ll[i][0]}' and '{coords_ll[j][0]}'"
            )
