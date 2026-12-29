"""Download immutable Overture Maps & USGS 3DEP bounding-box extracts."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
from overturemaps import core as overture_core
from pyproj import Transformer
import rasterio

from engine import compute_bboxes, load_config, resolve_path
from engine.io_utils import (
    atomic_write_json,
    bbox_fingerprint,
    cache_matches,
    download_arcgis_image_tiled,
    get_provenance_versions,
    read_cache_manifest,
    replace_with_retry,
    stream_download,
    write_cache_manifest,
)

USGS_3DEP_EXPORT_URL = (
    "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage"
)


def _upsert_sources_metadata(records: list[dict], meta_path: Path | None = None) -> None:
    """Insert or update dataset provenance records in the project/sector sources JSON."""
    target = meta_path if meta_path is not None else resolve_path("data/metadata/sources.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        data = json.loads(target.read_text(encoding="utf-8"))
    else:
        data = {"schema_version": "1.0", "datasets": []}

    existing = {d["dataset_id"]: d for d in data.get("datasets", []) if "dataset_id" in d}
    for rec in records:
        existing[rec["dataset_id"]] = rec
    data["datasets"] = sorted(existing.values(), key=lambda r: r["dataset_id"])
    atomic_write_json(target, data, indent=2)


def _license_for_overture(overture_type: str) -> str:
    return "CDLA-Permissive-2.0" if overture_type == "place" else "ODbL-1.0"


def fetch_overture_type(
    project_id: str,
    overture_type: str,
    buffered_bbox: tuple[float, float, float, float],
    release: str,
    force_download: bool = False,
    sources_json: Path | None = None,
) -> dict:
    """Download one Overture type into data/original/overture/ unless already cached."""
    out_dir = resolve_path("data/original/overture")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{project_id}_{overture_type}.parquet"
    dataset_id = f"{project_id}_overture_{overture_type}"
    expected_cache = {
        "project_id": project_id,
        "overture_type": overture_type,
        "release": release,
        "bbox_hash": bbox_fingerprint(buffered_bbox),
    }

    pkg_versions = get_provenance_versions(("overturemaps", "geopandas", "pyarrow"))
    if not force_download and cache_matches(
        out_path,
        expected_cache,
        sources_json=sources_json or resolve_path("data/metadata/sources.json"),
        repo_root=resolve_path("."),
    ):
        gdf = gpd.read_parquet(out_path)
        count = len(gdf)
        manifest = read_cache_manifest(out_path) or {}
        pkg_versions = manifest.get("package_versions") or pkg_versions
        print(f"  [cached] Overture {overture_type} ({release}): {count} features -> {out_path.name}")
    else:
        t0 = time.perf_counter()
        gdf = overture_core.geodataframe(
            overture_type,
            bbox=buffered_bbox,
            release=release,
            connect_timeout=30,
            request_timeout=120,
        )
        if gdf is None or len(gdf) == 0:
            gdf = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")
        elif gdf.crs is None:
            gdf = gdf.set_crs("EPSG:4326")
        tmp_pq = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
        try:
            gdf.to_parquet(tmp_pq)
            replace_with_retry(tmp_pq, out_path)
        except Exception:
            tmp_pq.unlink(missing_ok=True)
            raise
        count = len(gdf)
        write_cache_manifest(
            out_path,
            {
                **expected_cache,
                "bbox_buffered": list(buffered_bbox),
                "feature_count": count,
                "package_versions": pkg_versions,
            },
        )
        dt = time.perf_counter() - t0
        print(f"  [downloaded] Overture {overture_type} ({release}): {count} features in {dt:.1f}s")

    return {
        "dataset_id": dataset_id,
        "project_id": project_id,
        "source": "Overture Maps Foundation",
        "overture_type": overture_type,
        "release": release,
        "url": f"https://overturemaps.org/ (release {release})",
        "license_id": _license_for_overture(overture_type),
        "bbox_buffered": list(buffered_bbox),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "local_path": str(out_path.relative_to(resolve_path("."))).replace("\\", "/"),
        "size_bytes": out_path.stat().st_size,
        "feature_count": count,
        "package_versions": pkg_versions,
    }


def _epsg_code(crs_str: str) -> str:
    """Extract numeric EPSG code from e.g. 'EPSG:32616'."""
    s = str(crs_str or "").strip()
    if ":" in s:
        prefix, code = s.split(":", 1)
        if prefix.upper() == "EPSG" and code.isdigit():
            return code
    raise ValueError(f"Expected 'EPSG:<code>' metric CRS, got: {crs_str!r}")


def fetch_usgs_dem(
    project_id: str,
    buffered_bbox: tuple[float, float, float, float],
    crs_metric: str,
    pixel_resolution_m: float,
    force_download: bool = False,
    sources_json: Path | None = None,
) -> dict:
    """Download USGS 3DEP floating-point GeoTIFF DEM for the buffered bbox."""
    out_dir = resolve_path("data/original/elevation")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{project_id}_usgs_3dep.tif"
    dataset_id = f"{project_id}_usgs_3dep"

    epsg = _epsg_code(crs_metric)
    transformer = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    corners_m = [
        transformer.transform(lon, lat)
        for lon in (buffered_bbox[0], buffered_bbox[2])
        for lat in (buffered_bbox[1], buffered_bbox[3])
    ]
    x_min = min(p[0] for p in corners_m)
    y_min = min(p[1] for p in corners_m)
    x_max = max(p[0] for p in corners_m)
    y_max = max(p[1] for p in corners_m)
    width_px = max(128, int(round((x_max - x_min) / pixel_resolution_m)))
    height_px = max(128, int(round((y_max - y_min) / pixel_resolution_m)))
    if max(width_px, height_px) > 4096:
        raise ValueError(
            f"Requested DEM size {width_px}x{height_px} exceeds 4096 px cap at "
            f"{pixel_resolution_m} m/px; acquire DEM per sector instead."
        )

    params = {
        "bbox": f"{x_min:.3f},{y_min:.3f},{x_max:.3f},{y_max:.3f}",
        "bboxSR": epsg,
        "imageSR": epsg,
        "size": f"{width_px},{height_px}",
        "format": "tiff",
        "pixelType": "F32",
        "interpolation": "RSP_BilinearInterpolation",
        "f": "image",
    }

    sha256_hex: str | None = None
    http_meta: dict[str, str] = {}
    pkg_versions = get_provenance_versions(("rasterio", "pyproj", "numpy"))
    expected_cache = {
        "project_id": project_id,
        "crs_metric": crs_metric,
        "pixel_resolution_m": round(float(pixel_resolution_m), 3),
        "bbox_hash": bbox_fingerprint(buffered_bbox),
    }
    if not force_download and cache_matches(
        out_path,
        expected_cache,
        sources_json=sources_json or resolve_path("data/metadata/sources.json"),
        repo_root=resolve_path("."),
    ):
        with rasterio.open(out_path) as src:
            dims = f"{src.width}x{src.height}"
        manifest = read_cache_manifest(out_path) or {}
        sha256_hex = manifest.get("sha256")
        pkg_versions = manifest.get("package_versions") or pkg_versions
        for k in ("http_etag", "http_last_modified"):
            if manifest.get(k):
                http_meta[k] = manifest[k]
        print(f"  [cached] USGS 3DEP DEM: {dims} px -> {out_path.name}")
    else:
        t0 = time.perf_counter()
        dims_box: list[str] = []

        def _validate_dem(p: Path) -> None:
            with rasterio.open(p) as src:
                dims_box.append(f"{src.width}x{src.height}")

        try:
            _, sha256_hex = download_arcgis_image_tiled(
                USGS_3DEP_EXPORT_URL,
                out_path,
                x_min=x_min,
                y_min=y_min,
                x_max=x_max,
                y_max=y_max,
                width_px=width_px,
                height_px=height_px,
                epsg=epsg,
                pixel_type="F32",
                interpolation="RSP_BilinearInterpolation",
                max_tile_px=1536,
                workers=2,
                timeout=(15.0, 120.0),
                validator=_validate_dem,
                attempts=3,
                meta_out=http_meta,
            )
            dims = dims_box[-1]
        except Exception as exc:
            raise RuntimeError(f"USGS 3DEP download failed: {exc}") from exc

        manifest_meta = {
            **expected_cache,
            "bbox_buffered": list(buffered_bbox),
            "dimensions_px": dims,
            "sha256": sha256_hex,
            "package_versions": pkg_versions,
        }
        for k in ("http_etag", "http_last_modified"):
            if http_meta.get(k):
                manifest_meta[k] = http_meta[k]
        write_cache_manifest(out_path, manifest_meta)
        dt = time.perf_counter() - t0
        print(f"  [downloaded] USGS 3DEP DEM ({dims} px) in {dt:.1f}s")

    rec = {
        "dataset_id": dataset_id,
        "project_id": project_id,
        "source": "USGS 3D Elevation Program (3DEP)",
        "overture_type": None,
        "release": "dynamic",
        "url": USGS_3DEP_EXPORT_URL,
        "license_id": "US-Public-Domain-USGS",
        "bbox_buffered": list(buffered_bbox),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "local_path": str(out_path.relative_to(resolve_path("."))).replace("\\", "/"),
        "size_bytes": out_path.stat().st_size,
        "dimensions_px": dims,
        "package_versions": pkg_versions,
    }
    if sha256_hex is not None:
        rec["sha256"] = sha256_hex
    for k in ("http_etag", "http_last_modified"):
        if http_meta.get(k):
            rec[k] = http_meta[k]
    return rec


def run_acquisition(
    cfg: dict,
    force_download: bool = False,
    allow_unpinned_release: bool = False,
) -> list[dict]:
    """Fetch all configured datasets for a pilot/city config."""
    project_id = cfg["project_id"]
    _, buffered_bbox = compute_bboxes(cfg)
    ov_cfg = cfg["overture"]
    release = ov_cfg.get("release")
    if not release:
        if not allow_unpinned_release:
            raise ValueError(
                "overture.release must be explicitly pinned in config (e.g. '2026-11-18.0') "
                "to prevent cross-sector schema/ID drift; pass --allow-latest-release to override."
            )
        release = overture_core.get_latest_release()
    print(f"Acquiring data for '{project_id}' (Overture release {release})...")

    meta_path = resolve_path(cfg.get("metadata_path", "data/metadata/sources.json"))
    records: list[dict] = []
    for ov_type in ov_cfg["types"]:
        rec = fetch_overture_type(
            project_id=project_id,
            overture_type=ov_type,
            buffered_bbox=buffered_bbox,
            release=release,
            force_download=force_download,
            sources_json=meta_path,
        )
        records.append(rec)

    elev_cfg = cfg.get("elevation", {})
    if elev_cfg.get("source") == "usgs_3dep":
        dem_rec = fetch_usgs_dem(
            project_id=project_id,
            buffered_bbox=buffered_bbox,
            crs_metric=cfg["crs_metric"],
            pixel_resolution_m=float(elev_cfg.get("pixel_resolution_m", 3.0)),
            force_download=force_download,
            sources_json=meta_path,
        )
        records.append(dem_rec)

    _upsert_sources_metadata(records, meta_path=meta_path)
    return records


if __name__ == "__main__":
    import argparse
    from engine.sectors import parse_sector_id, resolve_sector_config

    parser = argparse.ArgumentParser(description="Acquire city base GIS & DEM datasets")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--sector", default=None, help="Optional sector ID (e.g. s_3_4, 3,4, or sector_1)")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--allow-latest-release",
        action="store_true",
        help="Allow resolving Overture's latest release when overture.release is null",
    )
    args = parser.parse_args()
    cfg = load_config(args.config)
    if args.sector:
        sx, sy = parse_sector_id(args.sector, cfg)
        cfg = resolve_sector_config(cfg, sx, sy)
    run_acquisition(
        cfg,
        force_download=args.force,
        allow_unpinned_release=args.allow_latest_release,
    )
