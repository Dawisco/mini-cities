"""Acquire public-domain USDA NAIP (RGB+NIR) and USGS 3DEP LiDAR point clouds -> 1.5m DSM."""

from __future__ import annotations

import argparse
import math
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
from engine.acquisition.fetch_pilot import _upsert_sources_metadata
from engine.io_utils import (
    bbox_fingerprint,
    cache_matches,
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
) -> tuple[Path, dict]:
    """Download 4-band RGB+NIR USDA NAIP GeoTIFF for the buffered bbox."""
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
        "bbox_hash": bbox_fingerprint(buffered_bbox),
    }

    if not force_download and cache_matches(
        out_path,
        expected_cache,
        sources_json=resolve_path("data/metadata/sources.json"),
        repo_root=resolve_path("."),
    ):
        used_url = USGS_NAIP_URLS[0]
        with rasterio.open(out_path) as src:
            dims = f"{src.width}x{src.height}"
            bands = src.count
        if bands < 4:
            raise RuntimeError(f"Cached NAIP GeoTIFF has {bands} bands (< 4): {out_path}")
        print(f"  [cached] USDA NAIP Imagery: {dims} px, {bands} bands -> {out_path.name}")
    else:
        t0 = time.perf_counter()
        params = {
            "bbox": f"{buffered_bbox[0]},{buffered_bbox[1]},{buffered_bbox[2]},{buffered_bbox[3]}",
            "bboxSR": "4326",
            "imageSR": "4326",
            "size": f"{size_px},{size_px}",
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
                stream_download(
                    naip_url,
                    out_path,
                    params=params,
                    timeout=(15.0, 120.0),
                    reject_html_json=True,
                    validator=_validate_naip,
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
        write_cache_manifest(
            out_path,
            {
                **expected_cache,
                "bbox_buffered": list(buffered_bbox),
                "dimensions_px": dims,
                "bands": bands,
            },
        )
        print(f"  [downloaded] USDA NAIP Imagery ({dims} px, {bands} bands) in {time.perf_counter() - t0:.1f}s")

    write_cache_manifest(
        out_dsm_path,
        {
            **expected_cache,
            "bbox_buffered": list(buffered_bbox),
            "dimensions_px": f"{width}x{height}",
            "tile_count": len(nodes),
            "coverage_pct": round(coverage_pct, 2),
            "max_ndsm_m": round(max_ndsm, 2),
        },
    )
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
    }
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


def _collect_ept_nodes(
    ept_base_url: str,
    buffered_bbox: tuple[float, float, float, float],
    max_depth: int = 10,
) -> tuple[list[tuple[str, int]], CRS]:
    """Walk AWS EPT hierarchy and return intersecting (node_key, point_count) up to max_depth."""
    ept_meta = http_get_json(f"{ept_base_url}/ept.json", timeout=(15.0, 20.0))
    bounds = ept_meta["bounds"]
    root_w = float(bounds[3] - bounds[0])
    ept_epsg = ept_meta.get("srs", {}).get("horizontal", "3857")
    ept_crs = CRS.from_user_input(f"EPSG:{ept_epsg}")

    to_ept = Transformer.from_crs("EPSG:4326", ept_crs, always_xy=True)
    qx0, qy0 = to_ept.transform(buffered_bbox[0], buffered_bbox[1])
    qx1, qy1 = to_ept.transform(buffered_bbox[2], buffered_bbox[3])

    root_hier = http_get_json(f"{ept_base_url}/ept-hierarchy/0-0-0-0.json", timeout=(15.0, 25.0))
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
                sub = http_get_json(f"{ept_base_url}/ept-hierarchy/{key}.json", timeout=(15.0, 25.0))
                stack.append(sub)
            elif cnt > 0:
                hits.append((key, int(cnt)))
    return hits, ept_crs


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
    res_m: float = 1.5,
    force_download: bool = False,
) -> tuple[Path, dict]:
    """Download intersecting USGS AWS EPT LAZ chunks and rasterize a 1.5 m Digital Surface Model."""
    expected_cache = {
        "project_id": project_id,
        "crs_metric": crs_metric,
        "res_m": round(float(res_m), 3),
        "ept_base_url": ept_base_url,
        "bbox_hash": bbox_fingerprint(buffered_bbox),
    }
    if not force_download and cache_matches(
        out_dsm_path,
        expected_cache,
        sources_json=resolve_path("data/metadata/sources.json"),
        repo_root=resolve_path("."),
    ):
        with rasterio.open(out_dsm_path) as dsm_src:
            width, height = dsm_src.width, dsm_src.height
        manifest = read_cache_manifest(out_dsm_path) or {}
        print(f"  [cached] LiDAR DSM: {width}x{height} px -> {out_dsm_path.name}")
        rec = {
            "dataset_id": f"{project_id}_usgs_3dep_lidar_dsm",
            "project_id": project_id,
            "source": lidar_label,
            "overture_type": None,
            "release": "2018+",
            "url": f"{ept_base_url}/ept.json",
            "license_id": "US-Public-Domain-USGS",
            "bbox_buffered": list(buffered_bbox),
            "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "local_path": str(out_dsm_path.relative_to(resolve_path("."))).replace("\\", "/"),
            "size_bytes": out_dsm_path.stat().st_size,
            "dimensions_px": f"{width}x{height}",
            "tile_count": manifest.get("tile_count"),
            "coverage_pct": manifest.get("coverage_pct"),
            "max_ndsm_m": manifest.get("max_ndsm_m"),
        }
        return out_dsm_path, rec

    t_collect = time.perf_counter()
    nodes, ept_crs = _collect_ept_nodes(ept_base_url, buffered_bbox, max_depth=10)
    if not nodes:
        raise RuntimeError("No USGS AWS EPT LiDAR nodes found intersecting bbox")
    total_expected_pts = sum(c for _, c in nodes)
    print(f"  [ept] Found {len(nodes)} octree chunks ({total_expected_pts:,} pts) in {time.perf_counter() - t_collect:.1f}s")

    lidar_cache_dir.mkdir(parents=True, exist_ok=True)
    laz_paths: list[Path] = []
    if not out_dsm_path.exists() or force_download:
        t_dl = time.perf_counter()
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [
                pool.submit(_download_ept_laz, ept_base_url, key, lidar_cache_dir / f"{key}.laz", force_download)
                for key, _ in nodes
            ]
            for fut in as_completed(futs):
                laz_paths.append(fut.result())
        total_mb = round(sum(p.stat().st_size for p in laz_paths) / 1e6, 1)
        print(f"  [ready] {len(laz_paths)} EPT LAZ chunks ({total_mb} MB) in {time.perf_counter() - t_dl:.1f}s")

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
        t0 = time.perf_counter()
        nodata = -9999.0
        dsm = np.full((height, width), nodata, dtype=np.float32)
        xf_to_metric = Transformer.from_crs(ept_crs, crs_metric, always_xy=True)

        z_min_clip = dem_median - 60.0
        z_max_clip = dem_max + 360.0
        total_pts_used = 0

        for laz_p in laz_paths:
            las = laspy.read(laz_p)
            zs = np.asarray(las.z, dtype=np.float64)
            z_scale = _detect_vertical_scale(ept_crs, zs[: min(5000, len(zs))], dem_median)
            if z_scale != 1.0:
                zs = zs * z_scale

            cls_arr = np.asarray(las.classification)
            keep = (cls_arr != 7) & (cls_arr != 18) & (zs >= z_min_clip) & (zs <= z_max_clip)
            if not np.any(keep):
                continue

            xs_w, ys_w = xf_to_metric.transform(
                np.asarray(las.x, dtype=np.float64)[keep],
                np.asarray(las.y, dtype=np.float64)[keep],
            )
            zs_k = zs[keep].astype(np.float32)

            cols = np.floor((xs_w - x_min) / res_m).astype(np.int64)
            rows = np.floor((y_max - ys_w) / res_m).astype(np.int64)
            in_grid = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)
            if not np.any(in_grid):
                continue

            np.maximum.at(dsm, (rows[in_grid], cols[in_grid]), zs_k[in_grid])
            total_pts_used += int(np.count_nonzero(in_grid))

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

        out_dsm_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = out_dsm_path.with_suffix(".tif.tmp")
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
        print(
            f"  [rasterized] 1.5m LiDAR DSM ({width}x{height} px, {total_pts_used:,} pts) "
            f"in {time.perf_counter() - t0:.1f}s -> {out_dsm_path.name}"
        )

    # Validate DSM coverage & max(DSM - DEM) against DEM
    with rasterio.open(out_dsm_path) as dsm_src:
        dsm_arr = dsm_src.read(1)
        nd = dsm_src.nodata
        valid_mask = np.isfinite(dsm_arr) & (dsm_arr != nd)
        coverage_pct = float(valid_mask.mean() * 100.0)
        rs, cs = np.where(valid_mask)
        xs_m, ys_m = rasterio.transform.xy(dsm_src.transform, rs, cs)
        to_dem = Transformer.from_crs(crs_metric, dem_crs, always_xy=True)
        dxs, dys = to_dem.transform(np.asarray(xs_m), np.asarray(ys_m))
        dcols, drows = dem_inv * (np.asarray(dxs), np.asarray(dys))
        ci = np.clip(np.round(dcols).astype(int), 0, dem_w - 1)
        ri = np.clip(np.round(drows).astype(int), 0, dem_h - 1)
        ndsm = dsm_arr[rs, cs] - dem_arr[ri, ci]
        max_ndsm = float(np.percentile(ndsm, 99.99))
        med_dsm = float(np.median(dsm_arr[rs, cs]))

    print(
        f"  [verified] DSM coverage={coverage_pct:.2f}% | median_dsm={med_dsm:.1f}m "
        f"(dem_median={dem_median:.1f}m) | p99.99(DSM-DEM)={max_ndsm:.1f}m"
    )
    if coverage_pct < 95.0:
        raise RuntimeError(f"DSM coverage too low: {coverage_pct:.2f}% < 95%")
    if not (min_expected_ndsm_m <= max_ndsm <= max_expected_ndsm_m):
        raise RuntimeError(
            f"Unexpected max(DSM - DEM) = {max_ndsm:.1f}m "
            f"(expected {min_expected_ndsm_m}..{max_expected_ndsm_m}m)"
        )

    write_cache_manifest(
        out_dsm_path,
        {
            **expected_cache,
            "bbox_buffered": list(buffered_bbox),
            "dimensions_px": f"{width}x{height}",
            "tile_count": len(nodes),
            "coverage_pct": round(coverage_pct, 2),
            "max_ndsm_m": round(max_ndsm, 2),
        },
    )
    rec = {
        "dataset_id": f"{project_id}_usgs_3dep_lidar_dsm",
        "project_id": project_id,
        "source": lidar_label,
        "overture_type": None,
        "release": "2018+",
        "url": f"{ept_base_url}/ept.json",
        "license_id": "US-Public-Domain-USGS",
        "bbox_buffered": list(buffered_bbox),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "local_path": str(out_dsm_path.relative_to(resolve_path("."))).replace("\\", "/"),
        "size_bytes": out_dsm_path.stat().st_size,
        "dimensions_px": f"{width}x{height}",
        "tile_count": len(nodes),
        "coverage_pct": round(coverage_pct, 2),
        "max_ndsm_m": round(max_ndsm, 2),
    }
    return out_dsm_path, rec


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch USDA NAIP imagery & USGS 3DEP LiDAR DSM")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    cfg = load_config(args.config)
    project_id = cfg["project_id"]
    _, buffered_bbox = compute_bboxes(cfg)
    dem_path = resolve_path(cfg["outputs"]["dem"])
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
    )
    records = [naip_rec]

    ept_url = dg.get("lidar_ept_url")
    if ept_url:
        cache_dir = resolve_path(dg.get("lidar_cache_dir") or f"data/original/lidar/{project_id}_ept")
        _, dsm_rec = fetch_usgs_lidar_dsm(
            project_id,
            buffered_bbox,
            crs_metric=cfg["crs_metric"],
            dem_path=dem_path,
            out_dsm_path=out_dsm_path,
            ept_base_url=str(ept_url).rstrip("/"),
            lidar_cache_dir=cache_dir,
            lidar_label=str(dg.get("lidar_label") or "USGS 3DEP Lidar Point Cloud via AWS EPT"),
            min_expected_ndsm_m=float(dg.get("min_expected_ndsm_m", 10.0)),
            max_expected_ndsm_m=float(dg.get("max_expected_ndsm_m", 500.0)),
            res_m=1.5,
            force_download=args.force,
        )
        records.append(dsm_rec)
    else:
        print(f"  [skip] No detail_guides.lidar_ept_url configured for '{project_id}'; skipping LiDAR DSM.")

    _upsert_sources_metadata(records)
    print("Detail guides ready and logged to data/metadata/sources.json.")


if __name__ == "__main__":
    main()
