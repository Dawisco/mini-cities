"""Export scene, render 4x4 Blender ortho tiles, stitch 4096px master, and slice z=0..4 Leaflet pyramid."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Mapping, Sequence

from PIL import Image
from pyproj import Transformer
import rasterio

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json, pid_is_running, rename_with_retry, replace_with_retry

_STITCH_MANIFEST_NAME = "_stitch_manifest.json"
_INCREMENTAL_DIRTY_RATIO_LIMIT = 0.65


_TILE_TEMP_PID_RE = re.compile(r"\.(?:tmp|old)_(\d+)$")


def _cleanup_orphan_tile_temps(style_dir: Path) -> int:
    """Remove orphaned sibling .tmp_<pid> and .old_<pid> tile directories from dead PIDs."""
    parent = style_dir.parent
    if not parent.is_dir():
        return 0
    removed = 0
    own_pid = os.getpid()
    seen: set[Path] = set()
    for pattern in (f".{style_dir.name}.tmp_*", f".{style_dir.name}.old_*"):
        for candidate in parent.glob(pattern):
            if candidate in seen:
                continue
            seen.add(candidate)
            m = _TILE_TEMP_PID_RE.search(candidate.name)
            if not m:
                continue
            pid = int(m.group(1))
            if pid == own_pid or pid_is_running(pid):
                continue
            try:
                if candidate.is_dir():
                    shutil.rmtree(candidate, ignore_errors=True)
                else:
                    candidate.unlink(missing_ok=True)
                if not candidate.exists():
                    removed += 1
            except OSError:
                continue
    if removed:
        print(f"Cleaned up {removed} orphaned tile temp dir(s) for '{style_dir.name}'.", flush=True)
    return removed
from rendering.common.blender_runner import run_blender_script
from rendering.common.dem import load_multi_dem_lonlat_sampler
from rendering.common.projection import (
    DEFAULT_ATTRIBUTION,
    ISO_STANDOFF_DIST_M,
    validate_landmarks,
)
from rendering.geometry.export_scene import export_scene
from rendering.update_city_overlays import update_city_overlays

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _verify_png(path: Path) -> bool:
    if not path.exists():
        return False
    with path.open("rb") as fh:
        return fh.read(8) == PNG_MAGIC


def _prepare_landmarks_rel(
    landmarks_path: Path,
    scene_data: dict,
    dem_path: Path | Sequence[Path],
    out_path: Path,
    *,
    on_out_of_bounds: str = "warn",
) -> list[tuple[float, float]]:
    """Convert curated lon/lat landmarks to centered relative (x_rel, y_rel, z_rel).

    Accepts either a single DEM path or a sequence of sector DEM paths so multi-sector
    grids sample each landmark from a DEM that covers it instead of edge-clamping.
    """
    raw_lms = json.loads(landmarks_path.read_text(encoding="utf-8"))
    crs_metric = scene_data["crs_metric"]
    cx, cy = scene_data["origin_utm"]
    z_min_m = scene_data["z_min_m"]
    z_mean_rel = scene_data["z_mean_rel_m"]

    validate_landmarks(raw_lms, crs_metric)
    to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    _sample_z_ground = load_multi_dem_lonlat_sampler(
        dem_path, z_min_m, z_mean_rel, on_out_of_bounds=on_out_of_bounds
    )

    prepared = []
    for lm in raw_lms:
        mx, my = to_metric.transform(lm["lon"], lm["lat"])
        z_ground = _sample_z_ground(lm["lon"], lm["lat"])
        prepared.append(
            {
                **lm,
                "x_rel": round(float(mx - cx), 3),
                "y_rel": round(float(my - cy), 3),
                "z_rel": round(float(z_ground + float(lm.get("z_offset_m", 10.0))), 3),
            }
        )
    atomic_write_json(out_path, prepared, indent=2)
    return list(getattr(_sample_z_ground, "oob_points", []))


def _is_uniform_background(
    img: Image.Image,
    bg_fill: tuple[int, int, int] | None,
    tol: int = 2,
) -> bool:
    """Return True if every pixel in img is within tol of bg_fill (skip empty background tiles)."""
    if bg_fill is None:
        return False
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    extrema = rgb.getextrema()
    return all(
        abs(int(lo) - int(c)) <= tol and abs(int(hi) - int(c)) <= tol
        for (lo, hi), c in zip(extrema, bg_fill)
    )


def _save_tile(img: Image.Image, path: Path, ext: str, jpeg_quality: int = 88) -> None:
    if ext == "jpg":
        rgb = img if img.mode == "RGB" else img.convert("RGB")
        rgb.save(
            path,
            format="JPEG",
            quality=jpeg_quality,
            optimize=True,
            progressive=True,
        )
    else:
        img.save(path, format="PNG", optimize=True)


def _save_tile_atomic(img: Image.Image, path: Path, ext: str, jpeg_quality: int = 88) -> None:
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        _save_tile(img, tmp_path, ext, jpeg_quality=jpeg_quality)
        replace_with_retry(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _cell_fingerprint(path: Path) -> dict[str, int]:
    st = path.stat()
    return {"size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}


def _build_cells_manifest(cell_paths: Mapping[tuple[int, int], Path]) -> dict[str, dict[str, int]]:
    return {f"{tx},{ty}": _cell_fingerprint(p) for (tx, ty), p in sorted(cell_paths.items())}


def _make_stitch_manifest(
    *,
    grid_n: int,
    cell_px: int,
    tile_px: int,
    max_zoom: int,
    ext: str,
    jpeg_quality: int,
    bg_fill: tuple[int, int, int],
    skip_empty: bool,
    cells: dict[str, dict[str, int]],
    in_progress: bool = False,
    pending_dirty_cells: list[str] | None = None,
) -> dict:
    return {
        "version": 1,
        "grid_n": int(grid_n),
        "cell_px": int(cell_px),
        "tile_px": int(tile_px),
        "max_zoom": int(max_zoom),
        "ext": str(ext),
        "jpeg_quality": int(jpeg_quality),
        "bg_fill": [int(c) for c in bg_fill],
        "skip_empty": bool(skip_empty),
        "in_progress": bool(in_progress),
        "pending_dirty_cells": list(pending_dirty_cells or []),
        "cells": cells,
    }


def _manifest_config_matches(
    manifest: dict,
    *,
    grid_n: int,
    cell_px: int,
    tile_px: int,
    max_zoom: int,
    ext: str,
    jpeg_quality: int,
    bg_fill: tuple[int, int, int],
    skip_empty: bool,
) -> bool:
    return (
        manifest.get("version") == 1
        and manifest.get("grid_n") == int(grid_n)
        and manifest.get("cell_px") == int(cell_px)
        and manifest.get("tile_px") == int(tile_px)
        and manifest.get("max_zoom") == int(max_zoom)
        and manifest.get("ext") == str(ext)
        and manifest.get("jpeg_quality") == int(jpeg_quality)
        and manifest.get("bg_fill") == [int(c) for c in bg_fill]
        and manifest.get("skip_empty") == bool(skip_empty)
    )


def _parse_cell_key(key: str) -> tuple[int, int] | None:
    try:
        tx_s, ty_s = str(key).split(",")
        return int(tx_s), int(ty_s)
    except Exception:
        return None


def _count_pyramid_tiles(style_dir: Path, max_zoom: int, ext: str) -> tuple[int, int]:
    suffix = f".{ext}"
    total_tiles = 0
    total_bytes = 0
    for z in range(max_zoom + 1):
        z_dir = style_dir / str(z)
        if not z_dir.is_dir():
            continue
        with os.scandir(z_dir) as x_entries:
            for x_entry in x_entries:
                if not x_entry.is_dir() or not x_entry.name.isdigit():
                    continue
                with os.scandir(x_entry.path) as y_entries:
                    for y_entry in y_entries:
                        if y_entry.is_file() and y_entry.name.endswith(suffix):
                            total_tiles += 1
                            total_bytes += int(y_entry.stat().st_size)
    return total_tiles, total_bytes


def _prune_empty_dir(path: Path) -> None:
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError:
        pass


def seed_stitch_manifest(
    cell_paths: Mapping[tuple[int, int], Path],
    style_dir: Path,
    grid_n: int,
    cell_px: int,
    tile_px: int = 256,
    tile_format: str = "jpg",
    jpeg_quality: int = 88,
    bg_fill: tuple[int, int, int] = (203, 191, 169),
    skip_empty: bool = True,
) -> dict[str, int | str]:
    """Seed _stitch_manifest.json for an already-stitched pyramid without re-slicing tiles."""
    if cell_px % tile_px != 0:
        raise ValueError(f"cell_px ({cell_px}) must be a multiple of tile_px ({tile_px})")
    full_px = grid_n * cell_px
    grid_tiles = full_px // tile_px
    if grid_tiles < 1 or (grid_tiles & (grid_tiles - 1)) != 0:
        raise ValueError(f"full_px/tile_px ({grid_tiles}) must be a power of 2")
    if not cell_paths:
        raise RuntimeError("No rendered cell PNGs supplied to seed_stitch_manifest")

    max_zoom = int(math.log2(grid_tiles))
    tiles_per_cell = cell_px // tile_px
    ext = "jpg" if tile_format.lower() in ("jpg", "jpeg") else "png"

    if not style_dir.is_dir():
        raise FileNotFoundError(f"Style tile directory not found: {style_dir}")
    root_tile = style_dir / "0" / "0" / f"0.{ext}"
    if not root_tile.is_file():
        raise FileNotFoundError(f"Root tile missing in pyramid: {root_tile}")
    z_base_dir = style_dir / str(max_zoom)
    if not z_base_dir.is_dir():
        raise FileNotFoundError(f"Base zoom directory missing in pyramid: {z_base_dir}")

    for tx, ty in sorted(cell_paths.keys(), key=lambda c: (c[1], c[0])):
        first_tile = z_base_dir / str(tx * tiles_per_cell) / f"{ty * tiles_per_cell}.{ext}"
        if os.path.exists(first_tile):
            continue
        found_any = False
        for ox in range(tiles_per_cell):
            x_dir_str = str(tx * tiles_per_cell + ox)
            for oy in range(tiles_per_cell):
                if ox == 0 and oy == 0:
                    continue
                if os.path.exists(z_base_dir / x_dir_str / f"{ty * tiles_per_cell + oy}.{ext}"):
                    found_any = True
                    break
            if found_any:
                break
        if not found_any and not skip_empty:
            raise RuntimeError(
                f"Cannot seed manifest: cell ({tx},{ty}) has no z{max_zoom} tiles in {z_base_dir}"
            )

    total_tiles, total_bytes = _count_pyramid_tiles(style_dir, max_zoom, ext)
    if total_tiles <= 0:
        raise RuntimeError(f"Cannot seed manifest: no .{ext} tiles found in {style_dir}")

    manifest = _make_stitch_manifest(
        grid_n=grid_n,
        cell_px=cell_px,
        tile_px=tile_px,
        max_zoom=max_zoom,
        ext=ext,
        jpeg_quality=jpeg_quality,
        bg_fill=bg_fill,
        skip_empty=skip_empty,
        cells=_build_cells_manifest(cell_paths),
        in_progress=False,
        pending_dirty_cells=[],
    )
    atomic_write_json(style_dir / _STITCH_MANIFEST_NAME, manifest, indent=2)
    return {
        "cells": len(cell_paths),
        "total_tiles": total_tiles,
        "total_bytes": total_bytes,
        "max_zoom": max_zoom,
        "ext": ext,
    }


def _update_leaflet_pyramid_incremental(
    *,
    cell_paths: Mapping[tuple[int, int], Path],
    style_dir: Path,
    prev_cells: dict[str, dict[str, int]],
    changed_or_added: set[tuple[int, int]],
    removed: set[tuple[int, int]],
    grid_n: int,
    cell_px: int,
    tile_px: int,
    ext: str,
    jpeg_quality: int,
    bg_fill: tuple[int, int, int],
    skip_empty: bool,
    max_zoom: int,
) -> dict[str, int | str]:
    tiles_per_cell = cell_px // tile_px
    manifest_path = style_dir / _STITCH_MANIFEST_NAME
    dirty_all = changed_or_added | removed

    tiles_written = 0
    tiles_removed = 0
    skipped_tiles = 0

    if dirty_all:
        in_progress_manifest = _make_stitch_manifest(
            grid_n=grid_n,
            cell_px=cell_px,
            tile_px=tile_px,
            max_zoom=max_zoom,
            ext=ext,
            jpeg_quality=jpeg_quality,
            bg_fill=bg_fill,
            skip_empty=skip_empty,
            cells=prev_cells,
            in_progress=True,
            pending_dirty_cells=sorted(f"{tx},{ty}" for tx, ty in dirty_all),
        )
        atomic_write_json(manifest_path, in_progress_manifest, indent=2)

        dirty_by_z: dict[int, set[tuple[int, int]]] = {max_zoom: set()}
        z_base_dir = style_dir / str(max_zoom)

        # 1a. Remove deleted cells from base zoom
        for tx, ty in sorted(removed, key=lambda c: (c[1], c[0])):
            for ox in range(tiles_per_cell):
                x = tx * tiles_per_cell + ox
                x_dir = z_base_dir / str(x)
                for oy in range(tiles_per_cell):
                    y = ty * tiles_per_cell + oy
                    tpath = x_dir / f"{y}.{ext}"
                    if tpath.exists():
                        tpath.unlink()
                        tiles_removed += 1
                    dirty_by_z[max_zoom].add((x, y))
                _prune_empty_dir(x_dir)

        # 1b. Re-slice changed or newly added cells at base zoom
        for tx, ty in sorted(changed_or_added, key=lambda c: (c[1], c[0])):
            cpath = cell_paths[(tx, ty)]
            if not _verify_png(cpath):
                raise RuntimeError(f"Missing/invalid rendered cell PNG: {cpath}")
            with Image.open(cpath) as raw_img:
                if raw_img.size != (cell_px, cell_px):
                    raise ValueError(
                        f"Cell ({tx},{ty}) size {raw_img.size} != expected {(cell_px, cell_px)}"
                    )
                cell_rgb = raw_img.convert("RGB")
            try:
                for ox in range(tiles_per_cell):
                    x = tx * tiles_per_cell + ox
                    x_dir = z_base_dir / str(x)
                    x_dir_ready = x_dir.is_dir()
                    removed_any_in_col = False
                    for oy in range(tiles_per_cell):
                        y = ty * tiles_per_cell + oy
                        tpath = x_dir / f"{y}.{ext}"
                        crop = cell_rgb.crop(
                            (ox * tile_px, oy * tile_px, (ox + 1) * tile_px, (oy + 1) * tile_px)
                        )
                        try:
                            if skip_empty and _is_uniform_background(crop, bg_fill):
                                skipped_tiles += 1
                                if tpath.exists():
                                    tpath.unlink()
                                    tiles_removed += 1
                                    removed_any_in_col = True
                            else:
                                if not x_dir_ready:
                                    x_dir.mkdir(parents=True, exist_ok=True)
                                    x_dir_ready = True
                                _save_tile_atomic(crop, tpath, ext, jpeg_quality=jpeg_quality)
                                tiles_written += 1
                        finally:
                            crop.close()
                        dirty_by_z[max_zoom].add((x, y))
                    if removed_any_in_col:
                        _prune_empty_dir(x_dir)
            finally:
                cell_rgb.close()

        # 2. Recompute only affected parent tiles bottom-up to z=0
        buf = Image.new("RGB", (tile_px * 2, tile_px * 2), bg_fill)
        try:
            for z in range(max_zoom - 1, -1, -1):
                parents = sorted({(cx // 2, cy // 2) for (cx, cy) in dirty_by_z[z + 1]})
                dirty_by_z[z] = set()
                z_child_dir = style_dir / str(z + 1)
                z_dir = style_dir / str(z)

                for px, py in parents:
                    existing_children: list[tuple[int, int, Path]] = []
                    for dx in (0, 1):
                        for dy in (0, 1):
                            cx, cy = px * 2 + dx, py * 2 + dy
                            cpath = z_child_dir / str(cx) / f"{cy}.{ext}"
                            if cpath.is_file():
                                existing_children.append((dx, dy, cpath))

                    x_dir = z_dir / str(px)
                    tpath = x_dir / f"{py}.{ext}"
                    if not existing_children:
                        if tpath.exists():
                            tpath.unlink()
                            tiles_removed += 1
                            _prune_empty_dir(x_dir)
                        dirty_by_z[z].add((px, py))
                        continue

                    buf.paste(bg_fill, (0, 0, tile_px * 2, tile_px * 2))
                    for dx, dy, cpath in existing_children:
                        with Image.open(cpath) as c_img:
                            buf.paste(c_img.convert("RGB"), (dx * tile_px, dy * tile_px))
                    down = buf.resize((tile_px, tile_px), Image.Resampling.LANCZOS)
                    try:
                        x_dir.mkdir(parents=True, exist_ok=True)
                        _save_tile_atomic(down, tpath, ext, jpeg_quality=jpeg_quality)
                        tiles_written += 1
                    finally:
                        down.close()
                    dirty_by_z[z].add((px, py))
        finally:
            buf.close()

    final_manifest = _make_stitch_manifest(
        grid_n=grid_n,
        cell_px=cell_px,
        tile_px=tile_px,
        max_zoom=max_zoom,
        ext=ext,
        jpeg_quality=jpeg_quality,
        bg_fill=bg_fill,
        skip_empty=skip_empty,
        cells=_build_cells_manifest(cell_paths),
        in_progress=False,
        pending_dirty_cells=[],
    )
    atomic_write_json(manifest_path, final_manifest, indent=2)
    total_tiles, total_bytes = _count_pyramid_tiles(style_dir, max_zoom, ext)
    return {
        "total_tiles": total_tiles,
        "total_bytes": total_bytes,
        "skipped_tiles": skipped_tiles,
        "max_zoom": max_zoom,
        "ext": ext,
        "mode": "incremental",
        "dirty_cells": len(dirty_all),
        "tiles_written": tiles_written,
        "tiles_removed": tiles_removed,
    }


def _atomic_swap_dir(src_dir: Path, dst_dir: Path) -> None:
    """Windows-safe atomic directory swap with rollback if the live rename fails."""
    backup_dir = dst_dir.parent / f".{dst_dir.name}.old_{os.getpid()}"
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    had_dst = dst_dir.exists()
    if had_dst:
        rename_with_retry(dst_dir, backup_dir)
    try:
        rename_with_retry(src_dir, dst_dir)
    except Exception:
        if had_dst and backup_dir.exists() and not dst_dir.exists():
            rename_with_retry(backup_dir, dst_dir)
        raise
    if had_dst and backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)


def _stream_leaflet_pyramid(
    cell_paths: Mapping[tuple[int, int], Path],
    style_dir: Path,
    grid_n: int,
    cell_px: int,
    tile_px: int = 256,
    tile_format: str = "jpg",
    jpeg_quality: int = 88,
    bg_fill: tuple[int, int, int] = (203, 191, 169),
    skip_empty: bool = True,
    force_full: bool = False,
) -> dict[str, int | str]:
    """Build or incrementally update a Leaflet CRS.Simple z/x/y pyramid (<20 MB RAM).

    When a compatible _stitch_manifest.json exists and the dirty cell ratio is within
    _INCREMENTAL_DIRTY_RATIO_LIMIT, updates only changed/added/removed cells and their
    z=max_zoom-1..0 ancestor chain using atomic tile swaps. Otherwise performs a full
    rebuild in a sibling temp directory and swaps atomically.
    """
    if cell_px % tile_px != 0:
        raise ValueError(f"cell_px ({cell_px}) must be a multiple of tile_px ({tile_px})")
    full_px = grid_n * cell_px
    grid_tiles = full_px // tile_px
    if grid_tiles < 1 or (grid_tiles & (grid_tiles - 1)) != 0:
        raise ValueError(f"full_px/tile_px ({grid_tiles}) must be a power of 2")
    if not cell_paths:
        raise RuntimeError("No rendered cell PNGs supplied to _stream_leaflet_pyramid")

    max_zoom = int(math.log2(grid_tiles))
    tiles_per_cell = cell_px // tile_px
    ext = "jpg" if tile_format.lower() in ("jpg", "jpeg") else "png"

    # Check eligibility for incremental dirty-cell update
    manifest_path = style_dir / _STITCH_MANIFEST_NAME
    if (
        not force_full
        and style_dir.is_dir()
        and manifest_path.is_file()
        and (style_dir / "0" / "0" / f"0.{ext}").is_file()
    ):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = None
        if (
            isinstance(manifest, dict)
            and _manifest_config_matches(
                manifest,
                grid_n=grid_n,
                cell_px=cell_px,
                tile_px=tile_px,
                max_zoom=max_zoom,
                ext=ext,
                jpeg_quality=jpeg_quality,
                bg_fill=bg_fill,
                skip_empty=skip_empty,
            )
            and isinstance(manifest.get("cells"), dict)
        ):
            in_prog = bool(manifest.get("in_progress"))
            pending_raw = manifest.get("pending_dirty_cells")
            prior_pending: set[tuple[int, int]] = set()
            valid_recovery = True
            if in_prog:
                if not isinstance(pending_raw, list) or not pending_raw:
                    valid_recovery = False
                else:
                    for key in pending_raw:
                        parsed = _parse_cell_key(key)
                        if parsed is None:
                            valid_recovery = False
                            break
                        prior_pending.add(parsed)
            if valid_recovery:
                prev_cells: dict[str, dict[str, int]] = manifest["cells"]
                curr_cells_map = _build_cells_manifest(cell_paths)
                changed_or_added: set[tuple[int, int]] = set()
                removed: set[tuple[int, int]] = set()
                for key, fp in curr_cells_map.items():
                    if prev_cells.get(key) != fp:
                        parsed = _parse_cell_key(key)
                        if parsed is not None:
                            changed_or_added.add(parsed)
                for key in prev_cells:
                    if key not in curr_cells_map:
                        parsed = _parse_cell_key(key)
                        if parsed is not None:
                            removed.add(parsed)
                for cell in prior_pending:
                    if cell in cell_paths:
                        changed_or_added.add(cell)
                    else:
                        removed.add(cell)
                dirty_total = len(changed_or_added | removed)
                if dirty_total <= int(max(1, len(cell_paths)) * _INCREMENTAL_DIRTY_RATIO_LIMIT):
                    return _update_leaflet_pyramid_incremental(
                        cell_paths=cell_paths,
                        style_dir=style_dir,
                        prev_cells=prev_cells,
                        changed_or_added=changed_or_added,
                        removed=removed,
                        grid_n=grid_n,
                        cell_px=cell_px,
                        tile_px=tile_px,
                        ext=ext,
                        jpeg_quality=jpeg_quality,
                        bg_fill=bg_fill,
                        skip_empty=skip_empty,
                        max_zoom=max_zoom,
                    )

    style_dir.parent.mkdir(parents=True, exist_ok=True)
    _cleanup_orphan_tile_temps(style_dir)
    tmp_dir = style_dir.parent / f".{style_dir.name}.tmp_{os.getpid()}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    total_tiles = 0
    skipped_tiles = 0
    active_by_z: dict[int, set[tuple[int, int]]] = {max_zoom: set()}

    try:
        # 1. Base zoom (z = max_zoom): stream one cell PNG at a time
        z_base_dir = tmp_dir / str(max_zoom)
        for tx, ty in sorted(cell_paths.keys(), key=lambda c: (c[1], c[0])):
            cpath = cell_paths[(tx, ty)]
            if not _verify_png(cpath):
                raise RuntimeError(f"Missing/invalid rendered cell PNG: {cpath}")
            with Image.open(cpath) as raw_img:
                if raw_img.size != (cell_px, cell_px):
                    raise ValueError(
                        f"Cell ({tx},{ty}) size {raw_img.size} != expected {(cell_px, cell_px)}"
                    )
                cell_rgb = raw_img.convert("RGB")
            try:
                for ox in range(tiles_per_cell):
                    x = tx * tiles_per_cell + ox
                    x_dir = z_base_dir / str(x)
                    x_dir_ready = False
                    for oy in range(tiles_per_cell):
                        y = ty * tiles_per_cell + oy
                        crop = cell_rgb.crop(
                            (ox * tile_px, oy * tile_px, (ox + 1) * tile_px, (oy + 1) * tile_px)
                        )
                        try:
                            if skip_empty and _is_uniform_background(crop, bg_fill):
                                skipped_tiles += 1
                                continue
                            if not x_dir_ready:
                                x_dir.mkdir(parents=True, exist_ok=True)
                                x_dir_ready = True
                            _save_tile(crop, x_dir / f"{y}.{ext}", ext, jpeg_quality=jpeg_quality)
                            active_by_z[max_zoom].add((x, y))
                            total_tiles += 1
                        finally:
                            crop.close()
            finally:
                cell_rgb.close()

        # 2. Parent zooms (z = max_zoom - 1 down to 0): 2x2 bottom-up composite
        buf = Image.new("RGB", (tile_px * 2, tile_px * 2), bg_fill)
        try:
            for z in range(max_zoom - 1, -1, -1):
                child_set = active_by_z[z + 1]
                parents = sorted({(cx // 2, cy // 2) for (cx, cy) in child_set})
                active_by_z[z] = set()
                z_child_dir = tmp_dir / str(z + 1)
                z_dir = tmp_dir / str(z)

                for px, py in parents:
                    buf.paste(bg_fill, (0, 0, tile_px * 2, tile_px * 2))
                    for dx in (0, 1):
                        for dy in (0, 1):
                            cx, cy = px * 2 + dx, py * 2 + dy
                            if (cx, cy) in child_set:
                                cpath = z_child_dir / str(cx) / f"{cy}.{ext}"
                                with Image.open(cpath) as c_img:
                                    buf.paste(c_img.convert("RGB"), (dx * tile_px, dy * tile_px))
                    down = buf.resize((tile_px, tile_px), Image.Resampling.LANCZOS)
                    try:
                        x_dir = z_dir / str(px)
                        x_dir.mkdir(parents=True, exist_ok=True)
                        _save_tile(down, x_dir / f"{py}.{ext}", ext, jpeg_quality=jpeg_quality)
                    finally:
                        down.close()
                    active_by_z[z].add((px, py))
                    total_tiles += 1
        finally:
            buf.close()

        full_manifest = _make_stitch_manifest(
            grid_n=grid_n,
            cell_px=cell_px,
            tile_px=tile_px,
            max_zoom=max_zoom,
            ext=ext,
            jpeg_quality=jpeg_quality,
            bg_fill=bg_fill,
            skip_empty=skip_empty,
            cells=_build_cells_manifest(cell_paths),
            in_progress=False,
            pending_dirty_cells=[],
        )
        atomic_write_json(tmp_dir / _STITCH_MANIFEST_NAME, full_manifest, indent=2)

        # 3. Atomic swap into live style directory
        _atomic_swap_dir(tmp_dir, style_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    _, total_bytes = _count_pyramid_tiles(style_dir, max_zoom, ext)
    return {
        "total_tiles": total_tiles,
        "total_bytes": total_bytes,
        "skipped_tiles": skipped_tiles,
        "max_zoom": max_zoom,
        "ext": ext,
        "mode": "full",
        "dirty_cells": len(cell_paths),
        "tiles_written": total_tiles,
        "tiles_removed": 0,
    }


def _assemble_tile_region(
    style_dir: Path,
    z: int,
    tx0: int,
    ty0: int,
    tx1: int,
    ty1: int,
    tile_px: int = 256,
    ext: str = "jpg",
    bg_fill: tuple[int, int, int] = (203, 191, 169),
) -> Image.Image:
    """Stitch a bounded rectangle of tiles [tx0, tx1) x [ty0, ty1) at zoom z."""
    w = max(1, tx1 - tx0) * tile_px
    h = max(1, ty1 - ty0) * tile_px
    canvas = Image.new("RGB", (w, h), bg_fill)
    z_dir = style_dir / str(z)
    for tx in range(tx0, tx1):
        x_dir = z_dir / str(tx)
        if not x_dir.exists():
            continue
        for ty in range(ty0, ty1):
            tpath = x_dir / f"{ty}.{ext}"
            if tpath.exists():
                with Image.open(tpath) as t_img:
                    canvas.paste(t_img.convert("RGB"), ((tx - tx0) * tile_px, (ty - ty0) * tile_px))
    return canvas


def _build_previews_from_tiles(
    style_dir: Path,
    max_zoom: int,
    full_px: int,
    preview_full: Path,
    preview_detail: Path,
    minimap_path: Path | None = None,
    tile_px: int = 256,
    ext: str = "jpg",
    bg_fill: tuple[int, int, int] = (203, 191, 169),
    rendered_cells: list[tuple[int, int]] | None = None,
    cell_px: int | None = None,
    focus_bounds_px: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Build minimap (512px), full preview (1536px), and 1:1 detail crop from pyramid tiles.

    Returns the pixel bounds [x0, y0, x1, y1] covered by minimap.png.
    """
    if focus_bounds_px is not None:
        fx0, fy0, fx1, fy1 = (int(v) for v in focus_bounds_px)
        fw = max(tile_px, fx1 - fx0)
        fh = max(tile_px, fy1 - fy0)
        side = max(fw, fh)
        cx_f = (fx0 + fx1) // 2
        cy_f = (fy0 + fy1) // 2
        mx0 = max(0, min(full_px - side, cx_f - side // 2))
        my0 = max(0, min(full_px - side, cy_f - side // 2))
        mx1 = min(full_px, mx0 + side)
        my1 = min(full_px, my0 + side)
        minimap_bounds = (mx0, my0, mx1, my1)
    else:
        minimap_bounds = (0, 0, full_px, full_px)

    def _assemble_bounds(bx0: int, by0: int, bx1: int, by1: int, target_px: int) -> Image.Image:
        span = max(1, max(bx1 - bx0, by1 - by0))
        desired_z_px = full_px * (target_px / span)
        z_pick = max(0, min(max_zoom, int(math.ceil(math.log2(max(1.0, desired_z_px / tile_px))))))
        scale = (tile_px * (2**z_pick)) / float(full_px)
        sx0 = max(0, int(math.floor(bx0 * scale)))
        sy0 = max(0, int(math.floor(by0 * scale)))
        sx1 = min(tile_px * (2**z_pick), int(math.ceil(bx1 * scale)))
        sy1 = min(tile_px * (2**z_pick), int(math.ceil(by1 * scale)))
        tx0, ty0 = sx0 // tile_px, sy0 // tile_px
        tx1 = max(tx0 + 1, (sx1 - 1) // tile_px + 1)
        ty1 = max(ty0 + 1, (sy1 - 1) // tile_px + 1)
        region = _assemble_tile_region(style_dir, z_pick, tx0, ty0, tx1, ty1, tile_px, ext, bg_fill)
        try:
            crop = region.crop((sx0 - tx0 * tile_px, sy0 - ty0 * tile_px, sx1 - tx0 * tile_px, sy1 - ty0 * tile_px))
            try:
                return crop.resize((target_px, target_px), Image.Resampling.LANCZOS)
            finally:
                crop.close()
        finally:
            region.close()

    # Minimap (512x512) focused on rendered bounds
    if minimap_path is not None:
        mini = _assemble_bounds(*minimap_bounds, target_px=512)
        try:
            mini.save(minimap_path, format="PNG", optimize=True)
        finally:
            mini.close()

    # Full preview (1536x1536) focused on rendered bounds
    full_img = _assemble_bounds(*minimap_bounds, target_px=1536)
    try:
        full_img.save(preview_full, format="PNG")
    finally:
        full_img.close()

    # 1:1 native detail crop (1200x900) stitched only from intersecting z=max_zoom tiles
    cx_p = (minimap_bounds[0] + minimap_bounds[2]) // 2
    cy_p = (minimap_bounds[1] + minimap_bounds[3]) // 2
    if rendered_cells and cell_px:
        center_cell = (cx_p // cell_px, cy_p // cell_px)
        if center_cell not in rendered_cells:
            mean_x = sum(c[0] for c in rendered_cells) / len(rendered_cells)
            mean_y = sum(c[1] for c in rendered_cells) / len(rendered_cells)
            best_tx, best_ty = min(
                rendered_cells,
                key=lambda c: (c[0] - mean_x) ** 2 + (c[1] - mean_y) ** 2,
            )
            cx_p = best_tx * cell_px + cell_px // 2
            cy_p = best_ty * cell_px + cell_px // 2

    crop_w = min(1200, full_px)
    crop_h = min(900, full_px)
    left = max(0, min(full_px - crop_w, cx_p - crop_w // 2))
    top = max(0, min(full_px - crop_h, cy_p - crop_h // 2))
    right = left + crop_w
    bottom = top + crop_h

    tx0 = left // tile_px
    ty0 = top // tile_px
    tx1 = (right - 1) // tile_px + 1
    ty1 = (bottom - 1) // tile_px + 1

    win = _assemble_tile_region(style_dir, max_zoom, tx0, ty0, tx1, ty1, tile_px, ext, bg_fill)
    try:
        detail = win.crop((left - tx0 * tile_px, top - ty0 * tile_px, right - tx0 * tile_px, bottom - ty0 * tile_px))
        try:
            detail.save(preview_detail, format="PNG")
        finally:
            detail.close()
    finally:
        win.close()

    return minimap_bounds


def main() -> None:
    parser = argparse.ArgumentParser(description="Build multi-zoom isometric city tile pyramid")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", required=True, help="Web city identifier under output/tiles/")
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--world-span", type=float, default=2048.0)
    parser.add_argument("--grid-n", type=int, default=4)
    parser.add_argument("--tile-px", type=int, default=1024)
    parser.add_argument("--samples", type=int, default=24)
    parser.add_argument("--skip-export", action="store_true")
    parser.add_argument("--stitch-only", action="store_true")
    parser.add_argument("--timeout", type=int, default=2400)
    args = parser.parse_args()

    t_start = time.perf_counter()
    cfg = load_config(args.config)
    project_id = cfg["project_id"]
    scene_path = resolve_path(f"rendering/geometry/{project_id}_scene.json")

    if not args.stitch_only and (not args.skip_export or not scene_path.exists()):
        scene_path = export_scene(cfg)

    scene_data = json.loads(scene_path.read_text(encoding="utf-8"))

    # Prepare curated landmarks if present next to config
    cfg_dir = Path(cfg["_config_path"]).parent
    curated_in = cfg_dir / "landmarks.json"
    curated_rel_path = resolve_path(f"rendering/geometry/{project_id}_landmarks_rel.json")
    if not args.stitch_only and curated_in.exists():
        _prepare_landmarks_rel(curated_in, scene_data, resolve_path(cfg["outputs"]["dem"]), curated_rel_path)

    city_tiles_root = resolve_path(f"output/tiles/{args.city_id}")
    raw_dir = city_tiles_root / f"_raw_{args.style}"
    depth_dir = city_tiles_root / "_depth"
    depth_dir.mkdir(parents=True, exist_ok=True)
    depth_out = depth_dir / "depth_full.png"
    log_path = city_tiles_root / f"_{args.style}_tiles_log.json"
    blender_script = resolve_path("rendering/blender/render_tiles.py")
    script_args = [
        "--scene",
        str(scene_path),
        "--style",
        args.style,
        "--raw-dir",
        str(raw_dir),
        "--depth-out",
        str(depth_out),
        "--world-span",
        str(args.world_span),
        "--grid-n",
        str(args.grid_n),
        "--tile-px",
        str(args.tile_px),
        "--samples",
        str(args.samples),
    ]
    if curated_rel_path.exists():
        script_args.extend(["--landmarks-in", str(curated_rel_path)])

    if not args.stitch_only:
        print(f"Launching Blender 5.3.1 4x4 tile render for '{args.city_id}' ({args.style})...")
    else:
        print(f"Waiting to stitch existing Blender render for '{args.city_id}' ({args.style})...")

    res = run_blender_script(
        blender_script,
        script_args,
        log_path,
        timeout_s=args.timeout,
        poll_interval_s=1.0,
        launch=not args.stitch_only,
        error_label="Blender tile render",
    )

    # Stream bottom-up 2x2 JPEG tile pyramid directly from raw cell PNGs (atomic swap)
    full_px = int(res["full_px"])
    bg_fill = (203, 191, 169) if args.style == "ligne_claire" else (218, 210, 194)
    cell_paths: dict[tuple[int, int], Path] = {}
    for tf in res["tile_files"]:
        tp = Path(tf["path"])
        if not _verify_png(tp):
            raise RuntimeError(f"Missing/invalid rendered tile: {tp}")
        cell_paths[(int(tf["tx"]), int(tf["ty"]))] = tp

    style_tiles_dir = city_tiles_root / args.style
    pyr = _stream_leaflet_pyramid(
        cell_paths=cell_paths,
        style_dir=style_tiles_dir,
        grid_n=args.grid_n,
        cell_px=args.tile_px,
        tile_px=256,
        tile_format="jpg",
        jpeg_quality=88,
        bg_fill=bg_fill,
        skip_empty=True,
    )
    total_tiles = int(pyr["total_tiles"])
    max_zoom = int(pyr["max_zoom"])
    tile_ext = str(pyr["ext"])

    # Build previews & minimap from low-zoom tiles (no full-canvas Image.new)
    previews_dir = resolve_path("output/previews")
    previews_dir.mkdir(parents=True, exist_ok=True)
    preview_full = previews_dir / f"{args.city_id}_{args.style}_full.png"
    preview_detail = previews_dir / f"{args.city_id}_{args.style}_detail.png"
    minimap_path = city_tiles_root / "minimap.png"
    _build_previews_from_tiles(
        style_dir=style_tiles_dir,
        max_zoom=max_zoom,
        full_px=full_px,
        preview_full=preview_full,
        preview_detail=preview_detail,
        minimap_path=minimap_path,
        tile_px=256,
        ext=tile_ext,
        bg_fill=bg_fill,
        rendered_cells=list(cell_paths.keys()),
        cell_px=args.tile_px,
    )

    # Clean up intermediate raw tiles
    if raw_dir.exists():
        shutil.rmtree(raw_dir)

    # Write styles.json (preserve existing styles if updating)
    styles_path = city_tiles_root / "styles.json"
    style_labels = {
        "ligne_claire": ("Illustrated", "Hand-inked Ligne-Claire pictorial city map"),
        "cyber": ("Cyber", "Neon circuit metropolis"),
    }
    label, desc = style_labels.get(args.style, (args.style.title(), ""))
    if styles_path.exists():
        styles_manifest = json.loads(styles_path.read_text(encoding="utf-8"))
    else:
        styles_manifest = {"defaultStyle": args.style, "styles": []}
    if args.style == "ligne_claire":
        styles_manifest["defaultStyle"] = "ligne_claire"
    styles_by_id = {s["id"]: s for s in styles_manifest.get("styles", [])}
    styles_by_id[args.style] = {
        "id": args.style,
        "label": label,
        "description": desc,
        "tilePath": f"{args.style}/{{z}}/{{x}}/{{y}}.jpg",
    }
    order = ["ligne_claire", "cyber"]
    styles_manifest["styles"] = sorted(
        styles_by_id.values(),
        key=lambda s: order.index(s["id"]) if s["id"] in order else 99,
    )
    atomic_write_json(styles_path, styles_manifest, indent=2)

    # Write city_meta.json & places.json
    z_min_m = float(scene_data["z_min_m"])
    z_mean_rel = float(scene_data["z_mean_rel_m"])
    city_meta = {
        "city_id": args.city_id,
        "title": f"Mini Cities: {args.city_id.title()}",
        "subtitle": cfg.get("description", ""),
        "canvas_px": full_px,
        "tile_px": 256,
        "max_zoom": max_zoom,
        "min_zoom": 0,
        "world_span_m": args.world_span,
        "crs_metric": scene_data["crs_metric"],
        "origin_utm": scene_data["origin_utm"],
        "z_min_m": round(z_min_m, 2),
        "z_mean_rel_m": round(z_mean_rel, 2),
        "ground_msl_m": round(z_min_m + z_mean_rel, 2),
        "iso_standoff_dist_m": ISO_STANDOFF_DIST_M,
        "camera_orientation": "Up on screen is northeast (45° isometric looking from southwest)",
        "camera_projection": res["camera_projection"],
        "counts": {k: v for k, v in (res.get("counts") or {}).items() if k != "trees"},
        "attribution": str(cfg.get("attribution") or DEFAULT_ATTRIBUTION),
    }
    atomic_write_json(city_tiles_root / "city_meta.json", city_meta, indent=2)

    places_payload = {
        "landmarks": res["projected_landmarks"],
        "buildings": res["projected_buildings"],
    }
    atomic_write_json(city_tiles_root / "places.json", places_payload, indent=2)
    overlay_summary = update_city_overlays(cfg, city_tiles_root)

    tiles_bytes = sum(p.stat().st_size for p in style_tiles_dir.rglob(f"*.{tile_ext}"))
    print(f"\n=== City Tile Pyramid Built ({args.city_id} / {args.style}) ===")
    print(
        f"Tiles sliced:  {total_tiles} {tile_ext.upper()}s "
        f"(z=0..{max_zoom}, skipped={pyr['skipped_tiles']}, {round(tiles_bytes / (1024 * 1024), 2)} MB)"
    )
    print(
        f"Landmarks:     {len(res['projected_landmarks'])} curated + "
        f"{overlay_summary['clean_buildings']} named buildings + "
        f"{overlay_summary['major_roads']} major roads"
    )
    print(f"Timings:       blender_tiles={res['timings_s']['tiles']}s | depth={res['timings_s']['depth']}s | wall={time.perf_counter() - t_start:.1f}s")
    print(f"Preview full:  {preview_full}")
    print(f"Preview 1:1:   {preview_detail}")


if __name__ == "__main__":
    main()
