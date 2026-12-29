"""Acquire public-domain USDA NAIP (RGB+NIR) and USGS 3DEP LiDAR point clouds -> 1.5m DSM."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import laspy
import numpy as np
from pyproj import CRS, Transformer
import rasterio
from rasterio.transform import from_origin

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import compute_bboxes, load_config, resolve_path
from engine.acquisition.fetch_pilot import _epsg_code, _upsert_sources_metadata
from engine.io_utils import (
    atomic_write_json,
    bbox_fingerprint,
    cache_matches,
    download_arcgis_image_tiled,
    get_http_session,
    get_provenance_versions,
    http_get_json,
    read_cache_manifest,
    stream_download,
    write_cache_manifest,
)

USGS_NAIP_URLS = (
    "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/exportImage",
    "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPPlus/ImageServer/exportImage",
)


def fetch_usgs_naip(
    project_id: str,
    buffered_bbox: tuple[float, float, float, float],
    size_px: int = 1200,
    force_download: bool = False,
    out_path: Path | None = None,
    crs_metric: str | None = None,
    res_m: float | None = None,
    sources_json: Path | None = None,
) -> tuple[Path, dict]:
    """Download 4-band RGB+NIR USDA NAIP GeoTIFF in metric CRS with square pixels."""
    if not crs_metric:
        raise ValueError("crs_metric is required for fetch_usgs_naip.")
    out_dir = resolve_path("data/original/imagery")
    out_dir.mkdir(parents=True, exist_ok=True)
    if out_path is None:
        out_path = out_dir / f"{project_id}_naip.tif"
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    dataset_id = f"{project_id}_usgs_naip"
    expected_cache = {
        "project_id": project_id,
        "size_px": int(size_px),
        "res_m": round(float(res_m), 3) if res_m is not None else None,
        "bbox_hash": bbox_fingerprint(buffered_bbox),
    }

    http_meta: dict[str, str] = {}
    pkg_versions = get_provenance_versions(("rasterio", "pyproj", "numpy"))
    if not force_download and cache_matches(
        out_path,
        expected_cache,
        sources_json=sources_json or resolve_path("data/metadata/sources.json"),
        repo_root=resolve_path("."),
    ):
        used_url = USGS_NAIP_URLS[0]
        with rasterio.open(out_path) as src:
            dims = f"{src.width}x{src.height}"
            bands = src.count
        if bands < 4:
            raise RuntimeError(f"Cached NAIP GeoTIFF has {bands} bands (< 4): {out_path}")
        manifest = read_cache_manifest(out_path) or {}
        pkg_versions = manifest.get("package_versions") or pkg_versions
        for k in ("http_etag", "http_last_modified"):
            if manifest.get(k):
                http_meta[k] = manifest[k]
        print(f"  [cached] USDA NAIP Imagery: {dims} px, {bands} bands -> {out_path.name}")
    else:
        t0 = time.perf_counter()
        epsg = _epsg_code(crs_metric)
        to_m = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
        corners_m = [
            to_m.transform(lon, lat)
            for lon in (buffered_bbox[0], buffered_bbox[2])
            for lat in (buffered_bbox[1], buffered_bbox[3])
        ]
        x_min = min(p[0] for p in corners_m)
        y_min = min(p[1] for p in corners_m)
        x_max = max(p[0] for p in corners_m)
        y_max = max(p[1] for p in corners_m)
        span_x = max(1.0, x_max - x_min)
        span_y = max(1.0, y_max - y_min)
        if res_m is not None:
            width_px = max(128, int(round(span_x / float(res_m))))
            height_px = max(128, int(round(span_y / float(res_m))))
            if max(width_px, height_px) > 4096:
                raise ValueError(
                    f"Requested NAIP size {width_px}x{height_px} exceeds 4096 px cap at "
                    f"{res_m} m/px; acquire NAIP per sector instead."
                )
        else:
            if span_x >= span_y:
                width_px = int(size_px)
                height_px = max(128, int(round(size_px * (span_y / span_x))))
            else:
                height_px = int(size_px)
                width_px = max(128, int(round(size_px * (span_x / span_y))))

        params = {
            "bbox": f"{x_min:.3f},{y_min:.3f},{x_max:.3f},{y_max:.3f}",
            "bboxSR": epsg,
            "imageSR": epsg,
            "size": f"{width_px},{height_px}",
            "format": "tiff",
            "pixelType": "U8",
            "interpolation": "RSP_BilinearInterpolation",
            "f": "image",
        }
        info_box: list[tuple[str, int]] = []

        def _validate_naip(p: Path) -> None:
            with rasterio.open(p) as src:
                d = f"{src.width}x{src.height}"
                b = src.count
            if b < 4:
                raise RuntimeError(f"Downloaded NAIP GeoTIFF has {b} bands (< 4)")
            info_box.append((d, b))

        last_err: Exception | None = None
        used_url = USGS_NAIP_URLS[0]
        for idx_url, naip_url in enumerate(USGS_NAIP_URLS):
            try:
                download_arcgis_image_tiled(
                    naip_url,
                    out_path,
                    x_min=x_min,
                    y_min=y_min,
                    x_max=x_max,
                    y_max=y_max,
                    width_px=width_px,
                    height_px=height_px,
                    epsg=epsg,
                    pixel_type="U8",
                    interpolation="RSP_BilinearInterpolation",
                    max_tile_px=1536,
                    workers=2,
                    timeout=(15.0, 120.0),
                    validator=_validate_naip,
                    meta_out=http_meta,
                )
                dims, bands = info_box[-1]
                used_url = naip_url
                break
            except Exception as exc:
                last_err = exc
                if idx_url + 1 < len(USGS_NAIP_URLS):
                    time.sleep(2)
        else:
            raise RuntimeError(f"USGS NAIP download failed after fallback: {last_err}") from last_err
        manifest_meta = {
            **expected_cache,
            "bbox_buffered": list(buffered_bbox),
            "dimensions_px": dims,
            "bands": bands,
            "package_versions": pkg_versions,
        }
        for k in ("http_etag", "http_last_modified"):
            if http_meta.get(k):
                manifest_meta[k] = http_meta[k]
        write_cache_manifest(out_path, manifest_meta)
        print(f"  [downloaded] USDA NAIP Imagery ({dims} px, {bands} bands) in {time.perf_counter() - t0:.1f}s")

    rec = {
        "dataset_id": dataset_id,
        "project_id": project_id,
        "source": "USDA National Agriculture Imagery Program (NAIP) via USGS TNM",
        "overture_type": None,
        "release": "latest",
        "url": used_url,
        "license_id": "US-Public-Domain-USDA",
        "bbox_buffered": list(buffered_bbox),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "local_path": str(out_path.relative_to(resolve_path("."))).replace("\\", "/"),
        "size_bytes": out_path.stat().st_size,
        "dimensions_px": dims,
        "bands": bands,
        "package_versions": pkg_versions,
    }
    for k in ("http_etag", "http_last_modified"):
        if http_meta.get(k):
            rec[k] = http_meta[k]
    return out_path, rec


def _validate_laz(p: Path) -> None:
    with laspy.open(p) as fh:
        _ = fh.header.point_count


def _download_ept_laz(ept_base_url: str, key: str, dest: Path, force_download: bool = False) -> Path:
    if dest.exists() and not force_download:
        try:
            if dest.stat().st_size > 100:
                _validate_laz(dest)
                return dest
        except Exception:
            pass
        dest.unlink(missing_ok=True)
    url = f"{ept_base_url}/ept-data/{key}.laz"
    try:
        stream_download(
            url,
            dest,
            timeout=(15.0, 60.0),
            min_bytes=100,
            validator=_validate_laz,
            attempts=3,
        )
        return dest
    except Exception as exc:
        raise RuntimeError(f"Failed downloading EPT tile {url}: {exc}") from exc


def _detect_vertical_scale(las_crs: CRS | None, sample_zs: np.ndarray, dem_median: float) -> float:
    """Return multiplier converting LAZ Z values into meters."""
    if las_crs is not None:
        sub = list(getattr(las_crs, "sub_crs_list", []) or [])
        for s in sub:
            if s.is_vertical and s.axis_info:
                unit = (s.axis_info[0].unit_name or "").lower()
                if "us survey foot" in unit:
                    return 1200.0 / 3937.0
                if "foot" in unit or "feet" in unit:
                    return 0.3048
                if "metre" in unit or "meter" in unit:
                    return 1.0
    if len(sample_zs) > 0 and dem_median > 10.0:
        med = float(np.median(sample_zs))
        if med > dem_median * 2.2:
            return 1200.0 / 3937.0
    return 1.0


def _cached_ept_json(
    url: str,
    cache_path: Path | None,
    timeout: tuple[float, float] = (15.0, 25.0),
    meta_out: dict[str, str] | None = None,
) -> dict:
    """Return parsed EPT JSON, reading/persisting locally when `cache_path` is provided."""
    if cache_path is not None and cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if meta_out is not None:
                    cached_meta = read_cache_manifest(cache_path) or {}
                    for k in ("http_etag", "http_last_modified"):
                        if cached_meta.get(k):
                            meta_out[k] = cached_meta[k]
                return data
        except Exception:
            cache_path.unlink(missing_ok=True)
    resp = get_http_session().get(url, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    http_meta: dict[str, str] = {}
    etag = (resp.headers.get("ETag") or "").strip()
    last_mod = (resp.headers.get("Last-Modified") or "").strip()
    if etag:
        http_meta["http_etag"] = etag
    if last_mod:
        http_meta["http_last_modified"] = last_mod
    if meta_out is not None:
        meta_out.update(http_meta)
    if cache_path is not None:
        atomic_write_json(cache_path, data, compact=True)
        if http_meta:
            write_cache_manifest(cache_path, http_meta)
    return data


def _collect_ept_nodes(
    ept_base_url: str,
    buffered_bbox: tuple[float, float, float, float],
    max_depth: int = 10,
    cache_dir: Path | None = None,
    meta_out: dict[str, str] | None = None,
) -> tuple[list[tuple[str, int]], CRS]:
    """Walk AWS EPT hierarchy (cached locally) and return intersecting (node_key, point_count)."""
    ept_meta = _cached_ept_json(
        f"{ept_base_url}/ept.json",
        (cache_dir / "ept.json") if cache_dir is not None else None,
        timeout=(15.0, 20.0),
        meta_out=meta_out,
    )
    bounds = ept_meta["bounds"]
    root_w = float(bounds[3] - bounds[0])
    srs = ept_meta.get("srs", {})
    if srs.get("wkt"):
        ept_crs = CRS.from_wkt(srs["wkt"])
    else:
        ept_epsg = srs.get("horizontal", "3857")
        ept_crs = CRS.from_user_input(f"EPSG:{ept_epsg}")

    to_ept = Transformer.from_crs("EPSG:4326", ept_crs, always_xy=True)
    qx0, qy0 = to_ept.transform(buffered_bbox[0], buffered_bbox[1])
    qx1, qy1 = to_ept.transform(buffered_bbox[2], buffered_bbox[3])

    if bounds[3] < qx0 or bounds[0] > qx1 or bounds[4] < qy0 or bounds[1] > qy1:
        return [], ept_crs

    root_hier = _cached_ept_json(
        f"{ept_base_url}/ept-hierarchy/0-0-0-0.json",
        (cache_dir / "0-0-0-0.json") if cache_dir is not None else None,
        timeout=(15.0, 25.0),
    )
    stack: list[dict[str, int]] = [root_hier]
    hits: list[tuple[str, int]] = []

    while stack:
        cur = stack.pop()
        for key, cnt in cur.items():
            d_s, x_s, y_s, _ = key.split("-")
            d = int(d_s)
            if d > max_depth:
                continue
            step = root_w / (2**d)
            nx0 = float(bounds[0]) + int(x_s) * step
            ny0 = float(bounds[1]) + int(y_s) * step
            if nx0 + step < qx0 or nx0 > qx1 or ny0 + step < qy0 or ny0 > qy1:
                continue
            if cnt == -1:
                sub = _cached_ept_json(
                    f"{ept_base_url}/ept-hierarchy/{key}.json",
                    (cache_dir / f"{key}.json") if cache_dir is not None else None,
                    timeout=(15.0, 25.0),
                )
                stack.append(sub)
            elif cnt > 0:
                hits.append((key, int(cnt)))
    return hits, ept_crs


def _validate_dsm_against_dem(
    dsm_path: Path,
    dem_path: Path,
    crs_metric: str,
    *,
    min_expected_ndsm_m: float = 10.0,
    max_expected_ndsm_m: float = 500.0,
    min_coverage_pct: float = 95.0,
    max_samples: int = 200_000,
) -> tuple[float, float, float, float]:
    """Validate DSM coverage and sampled nDSM (DSM - DEM) in bounded RAM."""
    with rasterio.open(dem_path) as dem_src:
        dem_arr = dem_src.read(1).astype(np.float64)
        dem_nodata = dem_src.nodata
        valid_dem = np.isfinite(dem_arr) if dem_nodata is None else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
        dem_median = float(np.median(dem_arr[valid_dem]))
        dem_crs = str(dem_src.crs)
        dem_inv = ~dem_src.transform
        dem_h, dem_w = dem_arr.shape

    with rasterio.open(dsm_path) as dsm_src:
        dsm_arr = dsm_src.read(1)
        nd = dsm_src.nodata
        valid_mask = np.isfinite(dsm_arr) & (dsm_arr != nd) if nd is not None else np.isfinite(dsm_arr)
        coverage_pct = float(valid_mask.mean() * 100.0)
        flat_idx = np.flatnonzero(valid_mask)
        if len(flat_idx) == 0:
            raise RuntimeError(f"DSM contains zero valid pixels: {dsm_path}")
        if len(flat_idx) > max_samples:
            step = max(1, len(flat_idx) // max_samples)
            flat_idx = flat_idx[::step][:max_samples]
        rs, cs = np.divmod(flat_idx, dsm_src.width)
        xs_m, ys_m = rasterio.transform.xy(dsm_src.transform, rs, cs)
        to_dem = Transformer.from_crs(crs_metric, dem_crs, always_xy=True)
        dxs, dys = to_dem.transform(np.asarray(xs_m), np.asarray(ys_m))
        dcols, drows = dem_inv * (np.asarray(dxs), np.asarray(dys))
        ci = np.clip(np.round(dcols).astype(int), 0, dem_w - 1)
        ri = np.clip(np.round(drows).astype(int), 0, dem_h - 1)
        sampled_dsm = dsm_arr[rs, cs]
        ndsm = sampled_dsm - dem_arr[ri, ci]
        max_ndsm = float(np.percentile(ndsm, 99.99))
        med_dsm = float(np.median(sampled_dsm))

    if coverage_pct < min_coverage_pct:
        raise RuntimeError(f"DSM coverage too low: {coverage_pct:.2f}% < {min_coverage_pct:.1f}%")
    if not (min_expected_ndsm_m <= max_ndsm <= max_expected_ndsm_m):
        raise RuntimeError(
            f"Unexpected max(DSM - DEM) = {max_ndsm:.1f}m "
            f"(expected {min_expected_ndsm_m}..{max_expected_ndsm_m}m)"
        )
    return coverage_pct, med_dsm, max_ndsm, dem_median


def _accumulate_top3_p95(
    top1: np.ndarray,
    top2: np.ndarray,
    top3: np.ndarray,
    counts: np.ndarray,
    flat_idx: np.ndarray,
    zs: np.ndarray,
    nodata: float = -9999.0,
) -> None:
    """Update per-pixel top-3 elevation arrays and counts in pure vectorized NumPy."""
    if len(flat_idx) == 0:
        return
    order = np.lexsort((zs, flat_idx))
    fi_s = flat_idx[order]
    z_s = zs[order]

    split_pts = np.flatnonzero(np.diff(fi_s))
    group_ends = np.append(split_pts, len(fi_s) - 1)
    starts = np.empty_like(group_ends)
    starts[0] = 0
    if len(split_pts) > 0:
        starts[1:] = split_pts + 1

    g_cnt = group_ends - starts + 1
    g_cells = fi_s[group_ends]
    v1 = z_s[group_ends]
    v2 = np.where(g_cnt >= 2, z_s[np.maximum(starts, group_ends - 1)], nodata).astype(np.float32)
    v3 = np.where(g_cnt >= 3, z_s[np.maximum(starts, group_ends - 2)], nodata).astype(np.float32)

    merged = np.column_stack((top1[g_cells], top2[g_cells], top3[g_cells], v1, v2, v3))
    merged.sort(axis=1)
    top1[g_cells] = merged[:, 5]
    top2[g_cells] = merged[:, 4]
    top3[g_cells] = merged[:, 3]
    counts[g_cells] = np.minimum(65535, counts[g_cells].astype(np.int32) + g_cnt).astype(np.uint16)


def _finalize_p95_dsm(
    top1: np.ndarray,
    top2: np.ndarray,
    top3: np.ndarray,
    counts: np.ndarray,
    height: int,
    width: int,
    nodata: float = -9999.0,
) -> np.ndarray:
    """Compute spike-resistant p95 elevation per pixel from streamed top-3 values & counts."""
    n = counts.astype(np.float32)
    # Fractional distance from the highest value (0 = top1, 1 = top2, 2 = top3)
    rank_from_top = np.clip(0.05 * np.maximum(n - 1.0, 0.0), 0.0, 2.0)

    has_2 = (top2 > nodata + 1.0)
    has_3 = (top3 > nodata + 1.0)
    safe_top2 = np.where(has_2, top2, top1)
    safe_top3 = np.where(has_3, top3, safe_top2)

    w01 = np.clip(rank_from_top, 0.0, 1.0)
    v01 = top1 * (1.0 - w01) + safe_top2 * w01
    w12 = np.clip(rank_from_top - 1.0, 0.0, 1.0)
    v12 = safe_top2 * (1.0 - w12) + safe_top3 * w12

    dsm_flat = np.where(counts == 0, nodata, np.where(rank_from_top <= 1.0, v01, v12)).astype(np.float32)
    return dsm_flat.reshape((height, width))


def fetch_usgs_lidar_dsm(
    project_id: str,
    buffered_bbox: tuple[float, float, float, float],
    crs_metric: str,
    dem_path: Path,
    out_dsm_path: Path,
    ept_base_url: str,
    lidar_cache_dir: Path,
    lidar_label: str = "USGS 3DEP Lidar Point Cloud via AWS EPT",
    min_expected_ndsm_m: float = 10.0,
    max_expected_ndsm_m: float = 500.0,
    min_coverage_pct: float = 95.0,
    res_m: float = 1.5,
    force_download: bool = False,
    ept_sources: list[tuple[str, Path]] | None = None,
) -> tuple[Path, dict]:
    """Download intersecting USGS AWS EPT LAZ chunks and rasterize a 1.5 m Digital Surface Model."""
    sources = (
        [(str(u).rstrip("/"), Path(c)) for u, c in ept_sources]
        if ept_sources
        else [(str(ept_base_url).rstrip("/"), Path(lidar_cache_dir))]
    )
    expected_cache = {
        "project_id": project_id,
        "crs_metric": crs_metric,
        "res_m": round(float(res_m), 3),
        "bbox_hash": bbox_fingerprint(buffered_bbox),
    }
    if len(sources) == 1:
        expected_cache["ept_base_url"] = sources[0][0]
    else:
        expected_cache["ept_base_urls"] = [u for u, _ in sources]

    pkg_versions = get_provenance_versions(("laspy", "lazrs", "rasterio", "pyproj", "numpy"))
    ept_http_meta: dict[str, str] = {}
    if not force_download and cache_matches(
        out_dsm_path,
        expected_cache,
        sources_json=resolve_path("data/metadata/sources.json"),
        repo_root=resolve_path("."),
    ):
        with rasterio.open(out_dsm_path) as dsm_src:
            width, height = dsm_src.width, dsm_src.height
        manifest = read_cache_manifest(out_dsm_path) or {}
        pkg_versions = manifest.get("package_versions") or pkg_versions
        for k in ("http_etag", "http_last_modified"):
            if manifest.get(k):
                ept_http_meta[k] = manifest[k]
        print(f"  [cached] LiDAR DSM: {width}x{height} px -> {out_dsm_path.name}")
        cached_urls = (
            f"{sources[0][0]}/ept.json"
            if len(sources) == 1
            else ", ".join(f"{u}/ept.json" for u, _ in sources)
        )
        rec = {
            "dataset_id": f"{project_id}_usgs_3dep_lidar_dsm",
            "project_id": project_id,
            "source": lidar_label,
            "overture_type": None,
            "release": "2018+",
            "url": cached_urls,
            "license_id": "US-Public-Domain-USGS",
            "bbox_buffered": list(buffered_bbox),
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "local_path": str(out_dsm_path.relative_to(resolve_path("."))).replace("\\", "/"),
            "size_bytes": out_dsm_path.stat().st_size,
            "dimensions_px": f"{width}x{height}",
            "tile_count": manifest.get("tile_count"),
            "coverage_pct": manifest.get("coverage_pct"),
            "max_ndsm_m": manifest.get("max_ndsm_m"),
            "package_versions": pkg_versions,
        }
        for k in ("http_etag", "http_last_modified"):
            if ept_http_meta.get(k):
                rec[k] = ept_http_meta[k]
        return out_dsm_path, rec

    active_sources: list[tuple[str, CRS, list[Path], int]] = []
    for src_url, src_cache_dir in sources:
        src_name = src_url.rstrip("/").split("/")[-1]
        t_collect = time.perf_counter()
        nodes, ept_crs = _collect_ept_nodes(
            src_url,
            buffered_bbox,
            max_depth=10,
            cache_dir=src_cache_dir / "_ept_meta",
            meta_out=ept_http_meta if not ept_http_meta else None,
        )
        if not nodes:
            print(f"  [ept] {src_name}: 0 intersecting chunks (skipped)")
            continue
        total_expected_pts = sum(c for _, c in nodes)
        print(
            f"  [ept] {src_name}: Found {len(nodes)} octree chunks ({total_expected_pts:,} pts) "
            f"in {time.perf_counter() - t_collect:.1f}s"
        )

        src_cache_dir.mkdir(parents=True, exist_ok=True)
        src_laz_paths: list[Path] = []
        if not out_dsm_path.exists() or force_download:
            t_dl = time.perf_counter()
            with ThreadPoolExecutor(max_workers=8) as pool:
                futs = [
                    pool.submit(_download_ept_laz, src_url, key, src_cache_dir / f"{key}.laz", force_download)
                    for key, _ in nodes
                ]
                for fut in as_completed(futs):
                    src_laz_paths.append(fut.result())
            total_mb = round(sum(p.stat().st_size for p in src_laz_paths) / 1e6, 1)
            print(f"  [ready] {src_name}: {len(src_laz_paths)} EPT LAZ chunks ({total_mb} MB) in {time.perf_counter() - t_dl:.1f}s")
        active_sources.append((src_url, ept_crs, src_laz_paths, len(nodes)))

    if not active_sources:
        raise RuntimeError("No USGS AWS EPT LiDAR nodes found intersecting bbox")
    total_nodes = sum(n for _, _, _, n in active_sources)
    urls_str = (
        f"{active_sources[0][0]}/ept.json"
        if len(active_sources) == 1
        else ", ".join(f"{u}/ept.json" for u, _, _, _ in active_sources)
    )

    # Load DEM baseline for vertical unit verification & coverage/nDSM validation
    with rasterio.open(dem_path) as dem_src:
        dem_arr = dem_src.read(1).astype(np.float64)
        dem_nodata = dem_src.nodata
        valid_dem = np.isfinite(dem_arr) if dem_nodata is None else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
        dem_median = float(np.median(dem_arr[valid_dem]))
        dem_max = float(np.max(dem_arr[valid_dem]))
        dem_crs = str(dem_src.crs)
        dem_inv = ~dem_src.transform
        dem_h, dem_w = dem_arr.shape

    to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    x_min, y_min = to_metric.transform(buffered_bbox[0], buffered_bbox[1])
    x_max, y_max = to_metric.transform(buffered_bbox[2], buffered_bbox[3])
    width = int(math.ceil((x_max - x_min) / res_m))
    height = int(math.ceil((y_max - y_min) / res_m))
    transform = from_origin(x_min, y_max, res_m, res_m)

    if out_dsm_path.exists() and not force_download:
        print(f"  [cached] LiDAR DSM: {width}x{height} px -> {out_dsm_path.name}")
    else:
        if width * height > 40_000_000:
            raise ValueError(
                f"Requested DSM grid {width}x{height} ({width * height:,} px) exceeds 40M px cap; "
                "rasterize DSM per sector instead."
            )
        t0 = time.perf_counter()
        nodata = -9999.0
        n_cells = height * width
        top1 = np.full(n_cells, nodata, dtype=np.float32)
        top2 = np.full(n_cells, nodata, dtype=np.float32)
        top3 = np.full(n_cells, nodata, dtype=np.float32)
        counts = np.zeros(n_cells, dtype=np.uint16)

        z_min_clip = dem_median - 60.0
        z_max_clip = dem_max + 360.0
        total_pts_used = 0

        for src_url, ept_crs, src_laz_paths, _ in active_sources:
            xf_to_metric = Transformer.from_crs(ept_crs, crs_metric, always_xy=True)
            # Determine vertical unit once per EPT dataset (not per LAZ file)
            z_scale: float | None = None
            for laz_p in src_laz_paths:
                with laspy.open(laz_p) as las_fh:
                    for chunk in las_fh.chunk_iterator(500_000):
                        zs = np.asarray(chunk.z, dtype=np.float64)
                        if len(zs) == 0:
                            continue
                        if z_scale is None:
                            z_scale = _detect_vertical_scale(ept_crs, zs[: min(5000, len(zs))], dem_median)
                        if z_scale != 1.0:
                            zs = zs * z_scale

                        cls_arr = np.asarray(chunk.classification)
                        # Drop noise (7, 18), LAS 1.2 overlap class (12), and withheld/overlap bitflags
                        keep = (
                            (cls_arr != 7)
                            & (cls_arr != 18)
                            & (cls_arr != 12)
                            & (zs >= z_min_clip)
                            & (zs <= z_max_clip)
                        )
                        withheld = getattr(chunk, "withheld", None)
                        if withheld is not None:
                            keep &= ~np.asarray(withheld, dtype=bool)
                        overlap = getattr(chunk, "overlap", None)
                        if overlap is not None:
                            keep &= ~np.asarray(overlap, dtype=bool)
                        if not np.any(keep):
                            continue

                        xs_w, ys_w = xf_to_metric.transform(
                            np.asarray(chunk.x, dtype=np.float64)[keep],
                            np.asarray(chunk.y, dtype=np.float64)[keep],
                        )
                        zs_k = zs[keep].astype(np.float32)

                        cols = np.floor((xs_w - x_min) / res_m).astype(np.int64)
                        rows = np.floor((y_max - ys_w) / res_m).astype(np.int64)
                        in_grid = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)
                        if not np.any(in_grid):
                            continue

                        flat_in = rows[in_grid] * width + cols[in_grid]
                        _accumulate_top3_p95(top1, top2, top3, counts, flat_in, zs_k[in_grid], nodata=nodata)
                        total_pts_used += int(len(flat_in))

        dsm = _finalize_p95_dsm(top1, top2, top3, counts, height, width, nodata=nodata)
        del top1, top2, top3, counts

        # Fill small nodata gaps (2 passes of 3x3 valid neighbor mean)
        for _ in range(2):
            missing = dsm <= (nodata + 1.0)
            if not np.any(missing):
                break
            valid = ~missing
            val_pad = np.pad(np.where(valid, dsm, 0.0), 1, mode="constant", constant_values=0.0)
            cnt_pad = np.pad(valid.astype(np.float32), 1, mode="constant", constant_values=0.0)
            sum_nb = (
                val_pad[:-2, :-2] + val_pad[:-2, 1:-1] + val_pad[:-2, 2:]
                + val_pad[1:-1, :-2] + val_pad[1:-1, 1:-1] + val_pad[1:-1, 2:]
                + val_pad[2:, :-2] + val_pad[2:, 1:-1] + val_pad[2:, 2:]
            )
            cnt_nb = (
                cnt_pad[:-2, :-2] + cnt_pad[:-2, 1:-1] + cnt_pad[:-2, 2:]
                + cnt_pad[1:-1, :-2] + cnt_pad[1:-1, 1:-1] + cnt_pad[1:-1, 2:]
                + cnt_pad[2:, :-2] + cnt_pad[2:, 1:-1] + cnt_pad[2:, 2:]
            )
            fill_mask = missing & (cnt_nb >= 1.0)
            dsm = np.where(fill_mask, (sum_nb / np.maximum(cnt_nb, 1.0)).astype(np.float32), dsm)

        # Verify raw LiDAR coverage before filling remaining voids from DEM
        pre_dem_coverage_pct = float((dsm > (nodata + 1.0)).mean() * 100.0)
        if pre_dem_coverage_pct < min_coverage_pct:
            raise RuntimeError(
                f"LiDAR DSM coverage too low before DEM void-fill: "
                f"{pre_dem_coverage_pct:.2f}% < {min_coverage_pct:.1f}%"
            )

        # Fill any remaining voids (e.g. open water / LiDAR shadow) from DEM
        rem_missing = dsm <= (nodata + 1.0)
        dem_filled_px = int(np.count_nonzero(rem_missing))
        if dem_filled_px > 0:
            rs_m, cs_m = np.nonzero(rem_missing)
            xs_m_void, ys_m_void = rasterio.transform.xy(transform, rs_m, cs_m)
            to_dem_void = Transformer.from_crs(crs_metric, dem_crs, always_xy=True)
            dxs_v, dys_v = to_dem_void.transform(np.asarray(xs_m_void), np.asarray(ys_m_void))
            dcols_v, drows_v = dem_inv * (np.asarray(dxs_v), np.asarray(dys_v))
            ci_v = np.clip(np.round(dcols_v).astype(int), 0, dem_w - 1)
            ri_v = np.clip(np.round(drows_v).astype(int), 0, dem_h - 1)
            dem_vals_v = dem_arr[ri_v, ci_v]
            ok_v = np.isfinite(dem_vals_v) if dem_nodata is None else (np.isfinite(dem_vals_v) & (dem_vals_v != dem_nodata))
            dsm[rs_m[ok_v], cs_m[ok_v]] = dem_vals_v[ok_v].astype(np.float32)

        out_dsm_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out_dsm_path.with_name(f".{out_dsm_path.name}.{os.getpid()}.tmp")
        try:
            with rasterio.open(
                tmp_out,
                "w",
                driver="GTiff",
                height=height,
                width=width,
                count=1,
                dtype="float32",
                crs=crs_metric,
                transform=transform,
                nodata=nodata,
                compress="deflate",
            ) as dst:
                dst.write(dsm, 1)
            tmp_out.replace(out_dsm_path)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise
        print(
            f"  [rasterized] 1.5m p95 LiDAR DSM ({width}x{height} px, {total_pts_used:,} pts, "
            f"raw_cov={pre_dem_coverage_pct:.2f}%, dem_void_fill={dem_filled_px:,} px) "
            f"in {time.perf_counter() - t0:.1f}s -> {out_dsm_path.name}"
        )

    # Validate DSM coverage & sampled max(DSM - DEM) against DEM
    coverage_pct, med_dsm, max_ndsm, dem_median = _validate_dsm_against_dem(
        out_dsm_path,
        dem_path,
        crs_metric,
        min_expected_ndsm_m=min_expected_ndsm_m,
        max_expected_ndsm_m=max_expected_ndsm_m,
        min_coverage_pct=min_coverage_pct,
    )
    print(
        f"  [verified] DSM coverage={coverage_pct:.2f}% | median_dsm={med_dsm:.1f}m "
        f"(dem_median={dem_median:.1f}m) | p99.99(DSM-DEM)={max_ndsm:.1f}m"
    )

    manifest_meta = {
        **expected_cache,
        "bbox_buffered": list(buffered_bbox),
        "dimensions_px": f"{width}x{height}",
        "tile_count": total_nodes,
        "coverage_pct": round(coverage_pct, 2),
        "max_ndsm_m": round(max_ndsm, 2),
        "package_versions": pkg_versions,
    }
    for k in ("http_etag", "http_last_modified"):
        if ept_http_meta.get(k):
            manifest_meta[k] = ept_http_meta[k]
    write_cache_manifest(out_dsm_path, manifest_meta)
    rec = {
        "dataset_id": f"{project_id}_usgs_3dep_lidar_dsm",
        "project_id": project_id,
        "source": lidar_label,
        "overture_type": None,
        "release": "2018+",
        "url": urls_str,
        "license_id": "US-Public-Domain-USGS",
        "bbox_buffered": list(buffered_bbox),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "local_path": str(out_dsm_path.relative_to(resolve_path("."))).replace("\\", "/"),
        "size_bytes": out_dsm_path.stat().st_size,
        "dimensions_px": f"{width}x{height}",
        "tile_count": total_nodes,
        "coverage_pct": round(coverage_pct, 2),
        "max_ndsm_m": round(max_ndsm, 2),
        "package_versions": pkg_versions,
    }
    for k in ("http_etag", "http_last_modified"):
        if ept_http_meta.get(k):
            rec[k] = ept_http_meta[k]
    return out_dsm_path, rec


def main() -> None:
    from engine.sectors import parse_sector_id, resolve_sector_config

    parser = argparse.ArgumentParser(description="Fetch USDA NAIP imagery & USGS 3DEP LiDAR DSM")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--sector", default=None, help="Optional sector ID (e.g. s_3_4, 3,4, or sector_1)")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.sector:
        sx, sy = parse_sector_id(args.sector, cfg)
        cfg = resolve_sector_config(cfg, sx, sy)

    project_id = cfg["project_id"]
    _, buffered_bbox = compute_bboxes(cfg)
    dem_path = resolve_path(cfg["outputs"]["dem"])
    meta_path = resolve_path(cfg.get("metadata_path", "data/metadata/sources.json"))
    dg = cfg.get("detail_guides", {})

    naip_rel = dg.get("naip_path") or f"data/original/imagery/{project_id}_naip.tif"
    dsm_rel = dg.get("dsm_path") or f"data/processed/{project_id}_dsm.tif"
    naip_out = resolve_path(naip_rel)
    out_dsm_path = resolve_path(dsm_rel)

    print(f"Fetching detail guides for '{project_id}'...")
    _, naip_rec = fetch_usgs_naip(
        project_id,
        buffered_bbox,
        size_px=int(dg.get("naip_size_px", 1200)),
        force_download=args.force,
        out_path=naip_out,
        crs_metric=cfg["crs_metric"],
        res_m=dg.get("naip_res_m"),
        sources_json=meta_path,
    )
    records = [naip_rec]

    raw_ept_sources = dg.get("lidar_ept_sources")
    ept_sources: list[tuple[str, Path]] = []
    if raw_ept_sources:
        for entry in raw_ept_sources:
            if isinstance(entry, dict):
                s_url = str(entry["url"]).rstrip("/")
                s_name = s_url.split("/")[-1]
                s_cache = resolve_path(entry.get("cache_dir") or f"data/original/lidar/ept_{s_name}")
            else:
                s_url = str(entry).rstrip("/")
                s_name = s_url.split("/")[-1]
                s_cache = resolve_path(f"data/original/lidar/ept_{s_name}")
            ept_sources.append((s_url, s_cache))

    ept_url = dg.get("lidar_ept_url")
    if ept_sources or ept_url:
        if ept_sources:
            primary_url, primary_cache = ept_sources[0]
        else:
            primary_url = str(ept_url).rstrip("/")
            primary_cache = resolve_path(dg.get("lidar_cache_dir") or f"data/original/lidar/{project_id}_ept")
            ept_sources = [(primary_url, primary_cache)]
        _, dsm_rec = fetch_usgs_lidar_dsm(
            project_id,
            buffered_bbox,
            crs_metric=cfg["crs_metric"],
            dem_path=dem_path,
            out_dsm_path=out_dsm_path,
            ept_base_url=primary_url,
            lidar_cache_dir=primary_cache,
            lidar_label=str(dg.get("lidar_label") or "USGS 3DEP Lidar Point Cloud via AWS EPT"),
            min_expected_ndsm_m=float(dg.get("min_expected_ndsm_m", 10.0)),
            max_expected_ndsm_m=float(dg.get("max_expected_ndsm_m", 500.0)),
            min_coverage_pct=float(dg.get("min_dsm_coverage_pct", 95.0)),
            res_m=1.5,
            force_download=args.force,
            ept_sources=ept_sources,
        )
        records.append(dsm_rec)
    else:
        print(f"  [skip] No detail_guides.lidar_ept_url configured for '{project_id}'; skipping LiDAR DSM.")

    _upsert_sources_metadata(records, meta_path=meta_path)
    print(f"Detail guides ready and logged to {meta_path}.")


if __name__ == "__main__":
    main()
