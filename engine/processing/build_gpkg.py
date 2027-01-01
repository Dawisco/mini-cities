"""Normalize immutable source extracts into a single GeoPackage + benchmark report."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import time
from ctypes import wintypes
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import rasterio
from rasterio.warp import Resampling, calculate_default_transform, reproject
from shapely import make_valid
from shapely.geometry import box

from engine import compute_bboxes, load_config, resolve_path
from engine.io_utils import replace_with_retry

PARK_KEEP_CLASSES = {
    "park",
    "recreation",
    "protected",
    "pedestrian",
    "plaza",
    "square",
    "grass",
    "meadow",
    "forest",
    "garden",
    "cemetery",
    "pitch",
    "playground",
    "golf",
    "tree",
    "shrub",
    "wood",
    "greenfield",
    "village_green",
    "recreation_ground",
}

# Overture `infrastructure` (subtype == "airport") classes kept for the `airfield` layer.
AIRFIELD_CLASSES = {"runway", "taxiway", "taxilane", "apron", "helipad", "airport"}

PEDESTRIAN_CLASSES = {
    "footway",
    "sidewalk",
    "pedestrian",
    "path",
    "living_street",
    "crosswalk",
}
RECREATIONAL_CLASSES = {"cycleway", "bridleway", "track"}
ACCESS_CLASSES = {"service", "alley", "driveway", "parking_aisle"}
MAJOR_ROAD_CLASSES = {"motorway", "trunk", "primary", "secondary"}


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _get_peak_rss_mb() -> float | None:
    """Return peak process working set in MiB on Windows."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        hproc = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(hproc, ctypes.byref(counters), counters.cb):
            return round(counters.PeakWorkingSetSize / (1024 * 1024), 1)
    except Exception:
        return None
    return None


def _json_safe(val):
    """Convert nested dict/list/ndarray objects to JSON strings for SQLite/GPKG."""
    if val is None:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    if val is pd.NA:
        return None
    if isinstance(val, np.ndarray):
        return json.dumps(val.tolist(), ensure_ascii=False, default=str)
    if isinstance(val, (dict, list, tuple)):
        return json.dumps(val, ensure_ascii=False, default=str)
    if isinstance(val, (np.integer,)):
        return int(val)
    if isinstance(val, (np.floating,)):
        return float(val)
    if isinstance(val, (np.bool_,)):
        return bool(val)
    return val


def _extract_primary_name(val) -> str | None:
    if isinstance(val, dict):
        p = val.get("primary")
        return str(p) if p is not None else None
    return None


def _extract_primary_category(val) -> str | None:
    if isinstance(val, dict):
        p = val.get("primary")
        return str(p) if p is not None else None
    return None


def _extract_source_dataset(val) -> str | None:
    if isinstance(val, np.ndarray):
        val = val.tolist()
    if isinstance(val, list) and val:
        first = val[0]
        if isinstance(first, dict) and first.get("dataset"):
            return str(first["dataset"])
    return None


def _normalize_gdf(
    gdf: gpd.GeoDataFrame,
    source_label: str,
    license_id: str,
    retrieved_at: str,
    provenance_status: str = "source_confirmed",
) -> gpd.GeoDataFrame:
    """Repair geometries, extract scalar helpers, add provenance, and flatten structs."""
    if gdf is None or len(gdf) == 0:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")

    out = gdf.copy()
    if out.crs is None:
        out = out.set_crs("EPSG:4326")
    elif str(out.crs).upper() != "EPSG:4326":
        out = out.to_crs("EPSG:4326")

    out = out[out.geometry.notna() & ~out.geometry.is_empty].copy()
    if len(out) == 0:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")

    invalid_mask = ~out.geometry.is_valid
    if invalid_mask.any():
        out.loc[invalid_mask, "geometry"] = out.loc[invalid_mask, "geometry"].apply(make_valid)
        out = out[out.geometry.notna() & ~out.geometry.is_empty].copy()

    if "bbox" in out.columns:
        out = out.drop(columns=["bbox"])

    if "names" in out.columns:
        out["primary_name"] = out["names"].apply(_extract_primary_name)
    else:
        out["primary_name"] = None

    if "categories" in out.columns:
        out["primary_category"] = out["categories"].apply(_extract_primary_category)

    if "sources" in out.columns:
        out["source_dataset"] = out["sources"].apply(_extract_source_dataset)
    else:
        out["source_dataset"] = None

    out["_source"] = source_label
    out["_license"] = license_id
    out["_retrieved_at"] = retrieved_at
    out["_provenance_status"] = provenance_status

    geom_col = out.geometry.name
    for col in out.columns:
        if col == geom_col:
            continue
        if out[col].dtype == object or str(out[col].dtype).startswith("struct"):
            out[col] = out[col].apply(_json_safe)

    return out


def _classify_segment(subtype: str, road_class: str) -> str:
    if subtype == "rail":
        return "rail"
    if road_class == "steps":
        return "pedestrian_vertical"
    if road_class in PEDESTRIAN_CLASSES:
        return "pedestrian"
    if road_class in RECREATIONAL_CLASSES:
        return "recreational"
    if road_class in ACCESS_CLASSES:
        return "access"
    if road_class in MAJOR_ROAD_CLASSES:
        return "road_major"
    return "road_local"


def _load_source_meta_map(project_id: str, meta_path: Path | None = None) -> dict[str, dict]:
    target = meta_path if meta_path is not None else resolve_path("data/metadata/sources.json")
    if not target.exists():
        return {}
    data = json.loads(target.read_text(encoding="utf-8"))
    return {
        d["dataset_id"]: d
        for d in data.get("datasets", [])
        if d.get("project_id") == project_id
    }


def _enrich_building_heights(
    buildings: gpd.GeoDataFrame,
    building_parts: gpd.GeoDataFrame,
) -> gpd.GeoDataFrame:
    """Add non-destructive effective_height_m and height_source provenance columns."""
    if len(buildings) == 0:
        return buildings

    out = buildings.copy()
    raw_h = (
        pd.to_numeric(out["height"], errors="coerce")
        if "height" in out.columns
        else pd.Series(np.nan, index=out.index)
    )
    floors = (
        pd.to_numeric(out["num_floors"], errors="coerce")
        if "num_floors" in out.columns
        else pd.Series(np.nan, index=out.index)
    )

    parts_max: dict = {}
    if len(building_parts) > 0 and "height" in building_parts.columns:
        vp = building_parts.copy()
        vp["_part_h"] = pd.to_numeric(vp["height"], errors="coerce")
        vp = vp[vp["_part_h"] > 0]
        if len(vp) > 0:
            pts = vp[["_part_h", "geometry"]].copy()
            pts["geometry"] = pts.geometry.representative_point()
            joined = gpd.sjoin(pts, out[["geometry"]], how="inner", predicate="within")
            if len(joined) > 0:
                parts_max = joined.groupby("index_right")["_part_h"].max().to_dict()

    cls_s = out["class"].fillna("").astype(str).str.lower() if "class" in out.columns else pd.Series("", index=out.index)
    sub_s = out["subtype"].fillna("").astype(str).str.lower() if "subtype" in out.columns else pd.Series("", index=out.index)

    res_classes = {
        "residential", "house", "detached", "semidetached_house",
        "terrace", "bungalow", "garage", "garages", "shed", "outbuilding", "carport",
    }
    com_classes = {
        "commercial", "retail", "office", "civic", "public", "government",
        "school", "university", "college", "hospital", "hotel", "apartments",
        "stadium", "transportation", "industrial", "warehouse",
    }

    part_h = (
        pd.to_numeric(pd.Series(out.index.map(parts_max), index=out.index), errors="coerce")
        if parts_max
        else pd.Series(np.nan, index=out.index, dtype=np.float64)
    )
    has_raw = (raw_h.notna() & (raw_h > 0)).to_numpy()
    has_part = (part_h.notna() & (part_h > 0)).to_numpy()
    has_fl = (floors.notna() & (floors > 0)).to_numpy()

    is_res = (cls_s.isin(res_classes) | sub_s.isin(res_classes)).to_numpy()
    is_com = (cls_s.isin(com_classes) | sub_s.isin(com_classes)).to_numpy()
    default_h = np.where(is_res, 5.5, np.where(is_com, 8.0, 7.0))

    raw_vals = np.round(raw_h.fillna(0.0).to_numpy(dtype=np.float64), 2)
    part_vals = np.round(part_h.fillna(0.0).to_numpy(dtype=np.float64), 2)
    floor_vals = np.round(floors.fillna(0.0).to_numpy(dtype=np.float64) * 3.5, 1)

    out["effective_height_m"] = np.select(
        [has_raw, has_part, has_fl],
        [raw_vals, part_vals, floor_vals],
        default=default_h,
    )
    out["height_source"] = np.select(
        [has_raw, has_part, has_fl],
        ["source_height", "derived_from_parts", "derived_from_floors"],
        default="estimated_default",
    )
    return out


def build_airfield_layer(
    infrastructure: gpd.GeoDataFrame,
    buffered_bbox: tuple[float, float, float, float] | None = None,
) -> gpd.GeoDataFrame:
    """Filter Overture `infrastructure` down to airport surfaces (runways, taxiways, aprons...).

    Input is an already-normalized EPSG:4326 frame (see ``_normalize_gdf``). Returns an empty
    frame when the sector has no airfield features. Lines keep their geometry (width is applied
    later in the renderer); polygons (aprons, helipads, airport boundary) are kept as-is.
    """
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")
    if infrastructure is None or len(infrastructure) == 0:
        return empty
    sub_s = (
        infrastructure["subtype"].fillna("").astype(str).str.lower()
        if "subtype" in infrastructure.columns
        else pd.Series("", index=infrastructure.index)
    )
    cls_s = (
        infrastructure["class"].fillna("").astype(str).str.lower()
        if "class" in infrastructure.columns
        else pd.Series("", index=infrastructure.index)
    )
    gtype = infrastructure.geometry.geom_type
    keep = (sub_s == "airport") & cls_s.isin(AIRFIELD_CLASSES) & gtype.isin(
        ["LineString", "MultiLineString", "Polygon", "MultiPolygon"]
    )
    out = infrastructure[keep].copy()
    if len(out) == 0:
        return empty
    if buffered_bbox is not None:
        clip_box = gpd.GeoDataFrame({"geometry": [box(*buffered_bbox)]}, crs="EPSG:4326")
        out = gpd.clip(out, clip_box)
        out = out[out.geometry.notna() & ~out.geometry.is_empty].copy()
    return out.reset_index(drop=True)


def run_processing(cfg: dict) -> dict:
    """Build normalized GeoPackage, copy/stat DEM, and output benchmark stats."""
    t0 = time.perf_counter()
    project_id = cfg["project_id"]
    core_bbox, buffered_bbox = compute_bboxes(cfg)
    meta_path = resolve_path(cfg.get("metadata_path", "data/metadata/sources.json"))
    meta_map = _load_source_meta_map(project_id, meta_path=meta_path)

    def _meta_for(ds_id: str, default_license: str) -> tuple[str, str, str]:
        m = meta_map.get(ds_id, {})
        return (
            m.get("source", "Overture Maps Foundation"),
            m.get("license_id", default_license),
            m.get("retrieved_at_utc", ""),
        )

    def _read_ov(ov_type: str) -> gpd.GeoDataFrame:
        p = resolve_path(f"data/original/overture/{project_id}_{ov_type}.parquet")
        if not p.exists():
            return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")
        return gpd.read_parquet(p)

    # 1. Buildings & building parts
    b_src, b_lic, b_ts = _meta_for(f"{project_id}_overture_building", "ODbL-1.0")
    buildings = _normalize_gdf(_read_ov("building"), b_src, b_lic, b_ts)

    bp_src, bp_lic, bp_ts = _meta_for(f"{project_id}_overture_building_part", "ODbL-1.0")
    building_parts = _normalize_gdf(_read_ov("building_part"), bp_src, bp_lic, bp_ts)
    buildings = _enrich_building_heights(buildings, building_parts)

    # 2. Segments -> roads, pedestrian, rail
    s_src, s_lic, s_ts = _meta_for(f"{project_id}_overture_segment", "ODbL-1.0")
    segments = _normalize_gdf(_read_ov("segment"), s_src, s_lic, s_ts)
    if len(segments) > 0:
        sub_series = (
            segments["subtype"].fillna("").astype(str).str.lower()
            if "subtype" in segments.columns
            else pd.Series([""] * len(segments), index=segments.index)
        )
        cls_series = (
            segments["class"].fillna("").astype(str).str.lower()
            if "class" in segments.columns
            else pd.Series([""] * len(segments), index=segments.index)
        )
        segments["network_group"] = [
            _classify_segment(st, cl) for st, cl in zip(sub_series, cls_series)
        ]
        roads = segments[segments["network_group"].isin(["road_major", "road_local", "access"])].copy()
        pedestrian = segments[
            segments["network_group"].isin(["pedestrian", "pedestrian_vertical", "recreational"])
        ].copy()
        rail = segments[segments["network_group"] == "rail"].copy()
    else:
        roads = segments.copy()
        pedestrian = segments.copy()
        rail = segments.copy()

    # 3. Parks & green open space from land_use + land_cover (polygons only)
    lu_src, lu_lic, lu_ts = _meta_for(f"{project_id}_overture_land_use", "ODbL-1.0")
    lu = _normalize_gdf(_read_ov("land_use"), lu_src, lu_lic, lu_ts)
    if len(lu) > 0:
        lu["ov_theme_type"] = "land_use"

    lc_src, lc_lic, lc_ts = _meta_for(f"{project_id}_overture_land_cover", "ODbL-1.0")
    lc = _normalize_gdf(_read_ov("land_cover"), lc_src, lc_lic, lc_ts)
    if len(lc) > 0:
        lc["ov_theme_type"] = "land_cover"

    land_parts = [df for df in (lu, lc) if len(df) > 0]
    if land_parts:
        land_all = gpd.GeoDataFrame(pd.concat(land_parts, ignore_index=True), geometry="geometry", crs="EPSG:4326")
        poly_mask = land_all.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
        sub_s = land_all["subtype"].fillna("").astype(str).str.lower() if "subtype" in land_all.columns else pd.Series("", index=land_all.index)
        cls_s = land_all["class"].fillna("").astype(str).str.lower() if "class" in land_all.columns else pd.Series("", index=land_all.index)
        areas_m2 = land_all.to_crs(cfg["crs_metric"]).geometry.area
        # Exclude continental/regional macro biomes (>50 km² by default) without dropping large urban parks in small sectors
        max_park_area_m2 = float((cfg.get("processing") or {}).get("max_park_area_m2", 50_000_000.0))
        local_mask = areas_m2 <= max_park_area_m2
        keep_mask = poly_mask & local_mask & (sub_s.isin(PARK_KEEP_CLASSES) | cls_s.isin(PARK_KEEP_CLASSES))
        parks_land = land_all[keep_mask].copy()
        if len(parks_land) > 0:
            clip_box_gdf = gpd.GeoDataFrame({"geometry": [box(*buffered_bbox)]}, crs="EPSG:4326")
            parks_land = gpd.clip(parks_land, clip_box_gdf)
            parks_land = parks_land[parks_land.geometry.notna() & ~parks_land.geometry.is_empty].copy()
            parks_land = parks_land[parks_land.geometry.geom_type.isin(["Polygon", "MultiPolygon"])].copy()
    else:
        parks_land = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")

    # 4. Water & Places
    w_src, w_lic, w_ts = _meta_for(f"{project_id}_overture_water", "ODbL-1.0")
    water = _normalize_gdf(_read_ov("water"), w_src, w_lic, w_ts)

    p_src, p_lic, p_ts = _meta_for(f"{project_id}_overture_place", "CDLA-Permissive-2.0")
    places = _normalize_gdf(_read_ov("place"), p_src, p_lic, p_ts)

    # 4b. Airfield (runways, taxiways, aprons) from Overture infrastructure, if fetched
    i_src, i_lic, i_ts = _meta_for(f"{project_id}_overture_infrastructure", "ODbL-1.0")
    airfield = build_airfield_layer(
        _normalize_gdf(_read_ov("infrastructure"), i_src, i_lic, i_ts),
        buffered_bbox,
    )

    # 5. Pilot boundary layer
    pilot_boundary = gpd.GeoDataFrame(
        {
            "boundary_type": ["core_pilot", "buffered_acquisition"],
            "description": [cfg.get("description", ""), "Core bbox + acquisition buffer"],
            "geometry": [box(*core_bbox), box(*buffered_bbox)],
        },
        geometry="geometry",
        crs="EPSG:4326",
    )

    # Write fresh GeoPackage atomically (.tmp -> os.replace)
    gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
    gpkg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_gpkg = gpkg_path.with_name(f".{gpkg_path.name}.{os.getpid()}.tmp.gpkg")
    if tmp_gpkg.exists():
        tmp_gpkg.unlink()

    layers_to_write = [
        ("buildings", buildings),
        ("building_parts", building_parts),
        ("roads", roads),
        ("pedestrian", pedestrian),
        ("rail", rail),
        ("parks_land", parks_land),
        ("water", water),
        ("places", places),
        ("airfield", airfield),
        ("pilot_boundary", pilot_boundary),
    ]

    layer_counts: dict[str, int] = {}
    try:
        for layer_name, gdf in layers_to_write:
            layer_counts[layer_name] = int(len(gdf))
            if len(gdf) > 0:
                pyogrio.write_dataframe(gdf, tmp_gpkg, layer=layer_name, driver="GPKG")
        replace_with_retry(tmp_gpkg, gpkg_path)
    except Exception:
        tmp_gpkg.unlink(missing_ok=True)
        raise

    # Warp DEM to crs_metric once during processing (or copy if already in crs_metric), atomically
    raw_dem = resolve_path(f"data/original/elevation/{project_id}_usgs_3dep.tif")
    out_dem = resolve_path(cfg["outputs"]["dem"])
    out_dem.parent.mkdir(parents=True, exist_ok=True)
    tmp_dem = out_dem.with_name(f".{out_dem.name}.{os.getpid()}.tmp.tif")
    target_crs = cfg["crs_metric"]
    try:
        with rasterio.open(raw_dem) as src:
            same_crs = src.crs is not None and str(src.crs).upper() == str(target_crs).upper()
            if not same_crs:
                dst_transform, dst_w, dst_h = calculate_default_transform(
                    src.crs, target_crs, src.width, src.height, *src.bounds
                )
                profile = src.profile.copy()
                profile.update(
                    crs=target_crs,
                    transform=dst_transform,
                    width=dst_w,
                    height=dst_h,
                    compress="deflate",
                )
                with rasterio.open(tmp_dem, "w", **profile) as dst:
                    for band_idx in range(1, src.count + 1):
                        reproject(
                            source=rasterio.band(src, band_idx),
                            destination=rasterio.band(dst, band_idx),
                            src_transform=src.transform,
                            src_crs=src.crs,
                            dst_transform=dst_transform,
                            dst_crs=target_crs,
                            resampling=Resampling.bilinear,
                        )
        if same_crs:
            shutil.copy2(raw_dem, tmp_dem)
        replace_with_retry(tmp_dem, out_dem)
    except Exception:
        tmp_dem.unlink(missing_ok=True)
        raise

    with rasterio.open(out_dem) as src:
        arr = src.read(1).astype(np.float64)
        nodata = src.nodata
        valid_mask = np.isfinite(arr) if nodata is None else (np.isfinite(arr) & (arr != nodata))
        valid_vals = arr[valid_mask]
        dem_stats = {
            "width_px": int(src.width),
            "height_px": int(src.height),
            "crs": str(src.crs),
            "valid_pixel_ratio": round(float(valid_mask.mean()), 4),
            "min_m": round(float(valid_vals.min()), 2) if valid_vals.size else None,
            "max_m": round(float(valid_vals.max()), 2) if valid_vals.size else None,
            "mean_m": round(float(valid_vals.mean()), 2) if valid_vals.size else None,
            "min_ft": round(float(valid_vals.min() * 3.28084), 1) if valid_vals.size else None,
            "max_ft": round(float(valid_vals.max() * 3.28084), 1) if valid_vals.size else None,
        }

    # Building height & network coverage metrics
    b_total = len(buildings)
    has_height = int(buildings["height"].notna().sum()) if (b_total and "height" in buildings.columns) else 0
    has_floors = int(buildings["num_floors"].notna().sum()) if (b_total and "num_floors" in buildings.columns) else 0
    max_height_m = (
        round(float(buildings["height"].dropna().max()), 1)
        if (has_height > 0)
        else None
    )
    height_source_counts = (
        {str(k): int(v) for k, v in buildings["height_source"].value_counts().to_dict().items()}
        if (b_total and "height_source" in buildings.columns)
        else {}
    )

    network_counts = (
        segments["network_group"].value_counts().to_dict() if len(segments) > 0 else {}
    )
    network_counts = {str(k): int(v) for k, v in network_counts.items()}

    # Disk sizes
    orig_bytes = sum(
        p.stat().st_size
        for p in resolve_path("data/original").rglob("*")
        if p.is_file() and p.name.startswith(project_id)
    )
    gpkg_bytes = gpkg_path.stat().st_size if gpkg_path.exists() else 0
    dem_bytes = out_dem.stat().st_size if out_dem.exists() else 0

    benchmark = {
        "project_id": project_id,
        "city": cfg.get("city"),
        "core_bbox": list(core_bbox),
        "buffered_bbox": list(buffered_bbox),
        "layers": layer_counts,
        "buildings_coverage": {
            "total": b_total,
            "with_height": has_height,
            "with_height_pct": round(100.0 * has_height / b_total, 1) if b_total else 0.0,
            "with_num_floors": has_floors,
            "with_num_floors_pct": round(100.0 * has_floors / b_total, 1) if b_total else 0.0,
            "max_height_m": max_height_m,
            "height_source_breakdown": height_source_counts,
        },
        "network_group_counts": network_counts,
        "dem": dem_stats,
        "disk_sizes_mb": {
            "original_downloads_mb": round(orig_bytes / (1024 * 1024), 3),
            "gpkg_mb": round(gpkg_bytes / (1024 * 1024), 3),
            "dem_mb": round(dem_bytes / (1024 * 1024), 3),
        },
        "processing_seconds": round(time.perf_counter() - t0, 2),
        "peak_rss_mb": _get_peak_rss_mb(),
    }

    report_path = resolve_path(cfg["outputs"]["report_json"])
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(benchmark, indent=2), encoding="utf-8")
    print(f"Built GeoPackage -> {gpkg_path.name} ({benchmark['disk_sizes_mb']['gpkg_mb']} MB) in {benchmark['processing_seconds']}s")
    return benchmark


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Build processed city GeoPackage")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    args = parser.parse_args()
    run_processing(load_config(args.config))
