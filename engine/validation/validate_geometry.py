"""Automated Overture <-> GeoPackage parity check and geometry anomaly scanner."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path


def _read_parquet_count(project_id: str, ov_type: str) -> int | None:
    p = resolve_path(f"data/original/overture/{project_id}_{ov_type}.parquet")
    if not p.exists():
        return None
    return len(gpd.read_parquet(p))


def run_validation(cfg: dict) -> dict:
    """Verify Overture <-> GeoPackage parity and scan for anomalous geometry."""
    project_id = cfg["project_id"]
    gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
    crs_metric = cfg["crs_metric"]

    available = {row[0] for row in pyogrio.list_layers(gpkg_path)}
    gpkg_layers: dict[str, gpd.GeoDataFrame] = {}
    for name in available:
        gpkg_layers[name] = gpd.read_file(gpkg_path, layer=name)

    def _cnt(layer: str) -> int:
        return len(gpkg_layers[layer]) if layer in gpkg_layers else 0

    # 1. Parity checks between raw Overture extracts and processed GeoPackage
    ov_b = _read_parquet_count(project_id, "building")
    ov_bp = _read_parquet_count(project_id, "building_part")
    ov_seg = _read_parquet_count(project_id, "segment")
    ov_lu = _read_parquet_count(project_id, "land_use")
    ov_lc = _read_parquet_count(project_id, "land_cover")
    ov_w = _read_parquet_count(project_id, "water")
    ov_pl = _read_parquet_count(project_id, "place")

    seg_gpkg = _cnt("roads") + _cnt("pedestrian") + _cnt("rail")
    parity = {
        "buildings": {
            "raw_overture": ov_b,
            "gpkg": _cnt("buildings"),
            "exact_match": ov_b == _cnt("buildings"),
        },
        "building_parts": {
            "raw_overture": ov_bp,
            "gpkg": _cnt("building_parts"),
            "exact_match": ov_bp == _cnt("building_parts"),
        },
        "segments_total": {
            "raw_overture": ov_seg,
            "gpkg_roads_plus_ped_plus_rail": seg_gpkg,
            "exact_match": ov_seg == seg_gpkg,
        },
        "water": {
            "raw_overture": ov_w,
            "gpkg": _cnt("water"),
            "exact_match": ov_w == _cnt("water"),
        },
        "places": {
            "raw_overture": ov_pl,
            "gpkg": _cnt("places"),
            "exact_match": ov_pl == _cnt("places"),
        },
        "parks_land": {
            "raw_land_use_plus_cover": (ov_lu or 0) + (ov_lc or 0),
            "gpkg_filtered_parks": _cnt("parks_land"),
            "note": "Intentionally filtered to local urban parks/plazas <= 2x bbox area.",
        },
    }

    # Verify CRS and geometry validity across all GPKG layers
    invalid_layers: list[str] = []
    crs_mismatches: list[str] = []
    for name, gdf in gpkg_layers.items():
        if str(gdf.crs).upper() != cfg.get("crs_storage", "EPSG:4326").upper():
            crs_mismatches.append(f"{name}:{gdf.crs}")
        if len(gdf) > 0 and not gdf.geometry.is_valid.all():
            invalid_layers.append(name)

    # 2. Geometry anomaly scan (thin-tall blades, tiny tall slivers, height outliers)
    anomalies: list[dict] = []
    for layer_name in ("buildings", "building_parts"):
        if layer_name not in gpkg_layers or len(gpkg_layers[layer_name]) == 0:
            continue
        df = gpkg_layers[layer_name].to_crs(crs_metric)
        areas = df.geometry.area
        perims = df.geometry.length.clip(lower=0.1)
        thin_ws = (2.0 * areas) / perims
        h_col = "effective_height_m" if "effective_height_m" in df.columns else "height"
        heights = pd.to_numeric(df[h_col], errors="coerce") if h_col in df.columns else pd.Series(np.nan, index=df.index)

        for idx, row in df.iterrows():
            area = float(areas.loc[idx])
            tw = float(thin_ws.loc[idx])
            h = float(heights.loc[idx]) if pd.notna(heights.loc[idx]) else None
            name = str(row.get("primary_name")) if pd.notna(row.get("primary_name")) else None

            flags: list[str] = []
            if h is not None and h > 15.0 and tw < 3.5:
                flags.append("thin_tall_blade")
            if h is not None and h > 15.0 and area < 30.0:
                flags.append("tiny_tall_sliver")
            if h is not None and (h > 320.0 or h <= 0.0):
                flags.append("height_outlier")
            if area < 6.0:
                flags.append("micro_footprint")

            if flags:
                handled = bool(name and ("ferris" in name.lower()))
                anomalies.append(
                    {
                        "layer": layer_name,
                        "id": str(row.get("id") or idx),
                        "name": name,
                        "height_m": round(h, 2) if h is not None else None,
                        "area_m2": round(area, 1),
                        "thin_width_m": round(tw, 2),
                        "flags": flags,
                        "handled_by_special_rule": handled,
                    }
                )

    all_parity_ok = all(
        v["exact_match"] for k, v in parity.items() if isinstance(v, dict) and "exact_match" in v
    )

    report = {
        "project_id": project_id,
        "parity_ok": all_parity_ok and not invalid_layers and not crs_mismatches,
        "parity": parity,
        "crs_mismatches": crs_mismatches,
        "invalid_geometry_layers": invalid_layers,
        "anomaly_count": len(anomalies),
        "anomalies": anomalies,
    }

    out_path = resolve_path(f"output/previews/{project_id}_qa_anomalies.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"\n=== QA Validation ({project_id}) ===")
    print(f"Overture <-> GPKG Parity: {'PASS' if report['parity_ok'] else 'MISMATCH'}")
    for k, v in parity.items():
        if "exact_match" in v:
            print(f"  {k}: raw={v['raw_overture']} | gpkg={v.get('gpkg', v.get('gpkg_roads_plus_ped_plus_rail'))} | match={v['exact_match']}")
    print(f"Geometry Anomalies Flagged: {len(anomalies)}")
    for a in anomalies[:10]:
        tag = " [HANDLED: Ferris wheel]" if a["handled_by_special_rule"] else ""
        print(f"  - {a['layer']} | {a['name'] or a['id'][:12]} | h={a['height_m']}m | area={a['area_m2']}m2 | thin_w={a['thin_width_m']}m | {a['flags']}{tag}")
    print(f"Saved QA report -> {out_path.name}")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Overture <-> GeoPackage parity and anomalies")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    args = parser.parse_args()
    run_validation(load_config(args.config))


if __name__ == "__main__":
    main()
