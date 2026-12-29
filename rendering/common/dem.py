"""Shared raster windowing and DEM elevation sampling helpers."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Sequence

import numpy as np
from pyproj import Transformer
import rasterio
from rasterio.windows import Window, from_bounds as window_from_bounds


def metric_bbox_to_crs_bounds(
    bbox_metric: tuple[float, float, float, float],
    crs_metric: str,
    target_crs: str,
) -> tuple[float, float, float, float]:
    """Project all 4 corners of a metric bbox into `target_crs` and return outer envelope."""
    if str(target_crs) == str(crs_metric):
        return (
            float(bbox_metric[0]),
            float(bbox_metric[1]),
            float(bbox_metric[2]),
            float(bbox_metric[3]),
        )
    xf = Transformer.from_crs(crs_metric, str(target_crs), always_xy=True)
    pts = [
        xf.transform(x, y)
        for x in (bbox_metric[0], bbox_metric[2])
        for y in (bbox_metric[1], bbox_metric[3])
    ]
    return (
        min(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[0] for p in pts),
        max(p[1] for p in pts),
    )


def read_raster_window(
    src: rasterio.DatasetReader,
    bbox_metric: tuple[float, float, float, float],
    crs_metric: str,
    indexes: int | list[int],
    *,
    pad_px: int = 4,
    min_size: int = 1,
):
    """Read a padded, clamped raster window covering `bbox_metric` plus its transform."""
    rminx, rminy, rmaxx, rmaxy = metric_bbox_to_crs_bounds(bbox_metric, crs_metric, str(src.crs))
    win = window_from_bounds(rminx, rminy, rmaxx, rmaxy, transform=src.transform)
    col_off = max(0, int(np.floor(win.col_off)) - pad_px)
    row_off = max(0, int(np.floor(win.row_off)) - pad_px)
    col_end = min(src.width, int(np.ceil(win.col_off + win.width)) + pad_px)
    row_end = min(src.height, int(np.ceil(win.row_off + win.height)) + pad_px)
    if (col_end - col_off) < min_size or (row_end - row_off) < min_size:
        return None, None
    clamped = Window(col_off, row_off, col_end - col_off, row_end - row_off)
    return src.read(indexes, window=clamped), src.window_transform(clamped)


def load_dem_sampler(
    dem_path: Path,
    crs_metric: str,
    z_min_override: float | None = None,
    z_mean_override: float | None = None,
    *,
    window_bbox_metric: tuple[float, float, float, float] | None = None,
    window_pad_px: int = 6,
    smooth_passes: int = 2,
):
    """Load full or windowed DEM, smooth micro-noise, and return bilinear sample_z_rel(xs, ys)."""
    with rasterio.open(dem_path) as dem_src:
        dem_nodata = dem_src.nodata
        if (
            window_bbox_metric is not None
            and z_min_override is not None
            and z_mean_override is not None
        ):
            win_arr, win_tf = read_raster_window(
                dem_src, window_bbox_metric, crs_metric, 1, pad_px=window_pad_px, min_size=2
            )
            if win_arr is not None:
                dem_arr = win_arr.astype(np.float64)
                dem_transform = win_tf
            else:
                dem_arr = dem_src.read(1).astype(np.float64)
                dem_transform = dem_src.transform
            z_min_m = float(z_min_override)
            z_mean_rel = float(z_mean_override)
            valid_mask = (
                np.isfinite(dem_arr)
                if dem_nodata is None
                else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
            )
        else:
            dem_arr = dem_src.read(1).astype(np.float64)
            dem_transform = dem_src.transform
            valid_mask = (
                np.isfinite(dem_arr)
                if dem_nodata is None
                else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
            )
            dem_z_min = float(dem_arr[valid_mask].min()) if valid_mask.any() else 0.0
            dem_z_mean_rel = (
                float(dem_arr[valid_mask].mean() - dem_z_min) if valid_mask.any() else 10.0
            )
            z_min_m = float(z_min_override) if z_min_override is not None else dem_z_min
            z_mean_rel = float(z_mean_override) if z_mean_override is not None else dem_z_mean_rel

        if valid_mask.all():
            dem_clean = dem_arr - z_min_m
            for _ in range(smooth_passes):
                p = np.pad(dem_clean, 1, mode="edge")
                dem_clean = (
                    p[:-2, :-2]
                    + p[:-2, 1:-1]
                    + p[:-2, 2:]
                    + p[1:-1, :-2]
                    + p[1:-1, 1:-1]
                    + p[1:-1, 2:]
                    + p[2:, :-2]
                    + p[2:, 1:-1]
                    + p[2:, 2:]
                ) / 9.0
        else:
            vals = np.where(valid_mask, dem_arr - z_min_m, 0.0)
            w = valid_mask.astype(np.float64)
            # Valid-weight-normalized smoothing so NoData voids never bleed into real terrain.
            for _ in range(smooth_passes):
                pv = np.pad(vals * w, 1, mode="edge")
                pw = np.pad(w, 1, mode="edge")
                sv = (
                    pv[:-2, :-2] + pv[:-2, 1:-1] + pv[:-2, 2:]
                    + pv[1:-1, :-2] + pv[1:-1, 1:-1] + pv[1:-1, 2:]
                    + pv[2:, :-2] + pv[2:, 1:-1] + pv[2:, 2:]
                )
                sw = (
                    pw[:-2, :-2] + pw[:-2, 1:-1] + pw[:-2, 2:]
                    + pw[1:-1, :-2] + pw[1:-1, 1:-1] + pw[1:-1, 2:]
                    + pw[2:, :-2] + pw[2:, 1:-1] + pw[2:, 2:]
                )
                has_n = sw > 0.0
                vals = np.where(has_n & valid_mask, sv / np.where(has_n, sw, 1.0), vals)
            # Nearest-neighbor dilation into void pixels without fabricating z_mean_rel spikes.
            filled = valid_mask.copy()
            for _ in range(12):
                if filled.all():
                    break
                fw = filled.astype(np.float64)
                pv = np.pad(vals * fw, 1, mode="constant", constant_values=0.0)
                pw = np.pad(fw, 1, mode="constant", constant_values=0.0)
                sv = (
                    pv[:-2, :-2] + pv[:-2, 1:-1] + pv[:-2, 2:]
                    + pv[1:-1, :-2] + pv[1:-1, 1:-1] + pv[1:-1, 2:]
                    + pv[2:, :-2] + pv[2:, 1:-1] + pv[2:, 2:]
                )
                sw = (
                    pw[:-2, :-2] + pw[:-2, 1:-1] + pw[:-2, 2:]
                    + pw[1:-1, :-2] + pw[1:-1, 1:-1] + pw[1:-1, 2:]
                    + pw[2:, :-2] + pw[2:, 1:-1] + pw[2:, 2:]
                )
                grow = (~filled) & (sw > 0.0)
                if not grow.any():
                    break
                vals = np.where(grow, sv / np.where(grow, sw, 1.0), vals)
                filled = filled | grow
            if not filled.all():
                fallback_rel = float(np.median(dem_arr[valid_mask] - z_min_m)) if valid_mask.any() else 0.0
                vals = np.where(filled, vals, fallback_rel)
            dem_clean = vals
        dem_crs = str(dem_src.crs)
        dem_bounds = dem_src.bounds
        dem_inv = ~dem_transform
        dem_h, dem_w = dem_clean.shape

    to_dem = Transformer.from_crs(crs_metric, dem_crs, always_xy=True)
    if dem_crs == crs_metric:
        bounds_metric = (
            float(dem_bounds.left),
            float(dem_bounds.bottom),
            float(dem_bounds.right),
            float(dem_bounds.top),
        )
    else:
        to_metric_b = Transformer.from_crs(dem_crs, crs_metric, always_xy=True)
        bx_vals, by_vals = to_metric_b.transform(
            [dem_bounds.left, dem_bounds.right, dem_bounds.left, dem_bounds.right],
            [dem_bounds.bottom, dem_bounds.bottom, dem_bounds.top, dem_bounds.top],
        )
        bounds_metric = (
            float(min(bx_vals)),
            float(min(by_vals)),
            float(max(bx_vals)),
            float(max(by_vals)),
        )

    def sample_z_rel(world_xs: np.ndarray, world_ys: np.ndarray) -> np.ndarray:
        if len(world_xs) == 0:
            return np.array([], dtype=float)
        dxs, dys = to_dem.transform(world_xs, world_ys)
        cols, rows = dem_inv * (np.asarray(dxs), np.asarray(dys))
        c0 = np.clip(np.floor(cols).astype(int), 0, dem_w - 2)
        r0 = np.clip(np.floor(rows).astype(int), 0, dem_h - 2)
        fc = np.clip(cols - c0, 0.0, 1.0)
        fr = np.clip(rows - r0, 0.0, 1.0)
        v00 = dem_clean[r0, c0]
        v10 = dem_clean[r0, c0 + 1]
        v01 = dem_clean[r0 + 1, c0]
        v11 = dem_clean[r0 + 1, c0 + 1]
        return (1.0 - fr) * ((1.0 - fc) * v00 + fc * v10) + fr * ((1.0 - fc) * v01 + fc * v11)

    sample_z_rel.bounds_metric = bounds_metric
    sample_z_rel.z_min_m = z_min_m
    sample_z_rel.z_mean_rel = z_mean_rel
    return sample_z_rel


def combine_dem_samplers(samplers_list: list):
    """Sample each metric point from the first sector DEM whose bounds contain it."""
    if not samplers_list:
        raise ValueError("combine_dem_samplers requires at least one sampler")
    if len(samplers_list) == 1:
        return samplers_list[0]

    def sample_z_rel(world_xs: np.ndarray, world_ys: np.ndarray) -> np.ndarray:
        xs = np.asarray(world_xs, dtype=float)
        ys = np.asarray(world_ys, dtype=float)
        if len(xs) == 0:
            return np.array([], dtype=float)
        out = np.empty(len(xs), dtype=float)
        unassigned = np.ones(len(xs), dtype=bool)
        for s in samplers_list:
            if not unassigned.any():
                break
            x0, y0, x1, y1 = s.bounds_metric
            mask = unassigned & (xs >= x0) & (xs <= x1) & (ys >= y0) & (ys <= y1)
            if mask.any():
                out[mask] = s(xs[mask], ys[mask])
                unassigned[mask] = False
        if unassigned.any():
            n_miss = int(unassigned.sum())
            miss_idx = int(np.flatnonzero(unassigned)[0])
            fallback_z = getattr(samplers_list[0], "z_mean_rel", None)
            print(
                f"[warn] combine_dem_samplers coverage miss for {n_miss} point(s) "
                f"(first=({float(xs[miss_idx]):.1f}, {float(ys[miss_idx]):.1f})); "
                f"falling back to {'z_mean_rel' if fallback_z is not None else 'samplers_list[0]'}.",
                file=sys.stderr,
                flush=True,
            )
            if fallback_z is not None and math.isfinite(float(fallback_z)):
                out[unassigned] = float(fallback_z)
            else:
                out[unassigned] = samplers_list[0](xs[unassigned], ys[unassigned])
        return out

    return sample_z_rel


def load_multi_dem_lonlat_sampler(
    dem_path: Path | Sequence[Path],
    z_min_m: float,
    z_mean_rel: float,
    *,
    on_out_of_bounds: str = "warn",
):
    """Load one or more DEMs and return nearest-pixel sample_z_ground(lon, lat) -> z_rel."""
    if on_out_of_bounds not in ("warn", "raise"):
        raise ValueError(
            f"Invalid on_out_of_bounds={on_out_of_bounds!r} (expected 'warn' or 'raise')"
        )
    dem_paths = [Path(dem_path)] if isinstance(dem_path, (str, Path)) else [Path(p) for p in dem_path]
    if not dem_paths:
        raise ValueError("load_multi_dem_lonlat_sampler requires at least one DEM path")

    dem_entries = []
    for dp in dem_paths:
        with rasterio.open(dp) as dem_src:
            dem_arr = dem_src.read(1)
            dem_nodata = dem_src.nodata
            to_dem = Transformer.from_crs("EPSG:4326", str(dem_src.crs), always_xy=True)
            dem_entries.append((dem_arr, dem_nodata, dem_src.bounds, ~dem_src.transform, to_dem))

    oob_points: list[tuple[float, float]] = []

    def _sample_z_ground(lon: float, lat: float) -> float:
        in_any_bounds = False
        for dem_arr, dem_nodata, bounds, dem_inv, to_dem in dem_entries:
            dx, dy = to_dem.transform(lon, lat)
            if not (bounds.left <= dx <= bounds.right and bounds.bottom <= dy <= bounds.top):
                continue
            in_any_bounds = True
            h, w = dem_arr.shape
            col, row = dem_inv * (dx, dy)
            ci = min(w - 1, max(0, int(round(col))))
            ri = min(h - 1, max(0, int(round(row))))
            val = float(dem_arr[ri, ci])
            if (dem_nodata is None or val != dem_nodata) and math.isfinite(val):
                return val - z_min_m
        if not in_any_bounds:
            oob_points.append((float(lon), float(lat)))
            if on_out_of_bounds == "raise":
                raise ValueError(
                    f"Point (lon={lon:.6f}, lat={lat:.6f}) lies outside all {len(dem_entries)} loaded DEM(s)."
                )
            print(
                f"[warn] DEM coverage miss at (lon={lon:.6f}, lat={lat:.6f}): "
                f"outside all {len(dem_entries)} loaded DEM(s); falling back to z_mean_rel={z_mean_rel:.2f}m.",
                file=sys.stderr,
                flush=True,
            )
            return float(z_mean_rel)
        print(
            f"[warn] DEM NoData at (lon={lon:.6f}, lat={lat:.6f}); falling back to z_mean_rel={z_mean_rel:.2f}m.",
            file=sys.stderr,
            flush=True,
        )
        return float(z_mean_rel)

    _sample_z_ground.oob_points = oob_points
    return _sample_z_ground
