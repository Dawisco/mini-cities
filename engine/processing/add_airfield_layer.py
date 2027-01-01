"""Add/refresh the `airfield` layer (runways, taxiways, aprons) in existing sector GeoPackages.

Fetches only Overture `infrastructure` for each selected sector (cached under
data/original/overture/<project>_infrastructure.parquet) and writes a single `airfield` layer
into the existing `sector.gpkg`. All other layers are left untouched, so no sector needs a full
re-prep (no DEM/LiDAR/NAIP work).

Examples:
    python -m engine.processing.add_airfield_layer --config projects/atlanta_itp/itp.yaml --dry-run
    python -m engine.processing.add_airfield_layer --config projects/atlanta_itp/itp.yaml
    python -m engine.processing.add_airfield_layer --config projects/atlanta_itp/itp.yaml --sectors s_2_2,s_5_6
"""

from __future__ import annotations

import argparse
import json

import geopandas as gpd
import pyogrio
from shapely.geometry import box

from engine import compute_bboxes, load_config, resolve_path
from engine.acquisition.fetch_pilot import _upsert_sources_metadata, fetch_overture_type
from engine.processing.build_gpkg import _normalize_gdf, build_airfield_layer
from engine.sectors import parse_sector_id, resolve_sector_config, sector_id_str

# Generous WGS84 (west, south, east, north) boxes around airfields with runways we render.
DEFAULT_AIRPORT_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "PDK": (-84.318, 33.858, -84.285, 33.892),
    "ATL": (-84.480, 33.590, -84.380, 33.680),
    "FTY": (-84.545, 33.760, -84.500, 33.800),  # Fulton County Airport-Brown Field
}


def _sectors_for_bboxes(cfg: dict, bboxes: list[tuple[float, float, float, float]]) -> list[tuple[int, int]]:
    """Return (sx, sy) for on-disk sectors whose buffered bbox intersects any airport bbox."""
    root = resolve_path((cfg.get("chunking") or {}).get("sector_cache_dir", ""))
    found: list[tuple[int, int]] = []
    if not root.is_dir():
        return found
    targets = [box(*b) for b in bboxes]
    for d in sorted(root.glob("s_*_*")):
        if not (d / "sector.gpkg").is_file():
            continue
        sx, sy = parse_sector_id(d.name, cfg)
        _, buf = compute_bboxes(resolve_sector_config(cfg, sx, sy))
        sb = box(*buf)
        if any(sb.intersects(t) for t in targets):
            found.append((sx, sy))
    return found


def add_airfield_layer(cfg: dict, sx: int, sy: int, *, force: bool = False, dry_run: bool = False) -> dict:
    sec_cfg = resolve_sector_config(cfg, sx, sy)
    project_id = sec_cfg["project_id"]
    sid = sector_id_str(sx, sy)
    gpkg_path = resolve_path(sec_cfg["outputs"]["gpkg"])
    if not gpkg_path.is_file():
        return {"sector": sid, "status": "skipped_no_gpkg"}
    _, buffered_bbox = compute_bboxes(sec_cfg)
    release = sec_cfg["overture"]["release"]
    meta_path = resolve_path(sec_cfg.get("metadata_path", "data/metadata/sources.json"))

    if dry_run:
        return {"sector": sid, "status": "dry_run", "gpkg": str(gpkg_path)}

    rec = fetch_overture_type(
        project_id=project_id,
        overture_type="infrastructure",
        buffered_bbox=buffered_bbox,
        release=release,
        force_download=force,
        sources_json=meta_path,
    )
    _upsert_sources_metadata([rec], meta_path=meta_path)

    raw = gpd.read_parquet(resolve_path(f"data/original/overture/{project_id}_infrastructure.parquet"))
    norm = _normalize_gdf(
        raw,
        rec.get("source", "Overture Maps Foundation"),
        rec.get("license_id", "ODbL-1.0"),
        rec.get("retrieved_at_utc", ""),
    )
    layer = build_airfield_layer(norm, buffered_bbox)

    existing = {name for name, _ in pyogrio.list_layers(gpkg_path)}
    if len(layer) > 0:
        pyogrio.write_dataframe(layer, gpkg_path, layer="airfield", driver="GPKG")
        status = "written"
    elif "airfield" in existing:
        status = "stale_layer_kept_no_features"
    else:
        status = "no_airfield_features"
    by_class = layer["class"].value_counts().to_dict() if len(layer) > 0 else {}
    return {
        "sector": sid,
        "status": status,
        "features": int(len(layer)),
        "by_class": {str(k): int(v) for k, v in by_class.items()},
        "other_layers_intact": sorted(n for n, _ in pyogrio.list_layers(gpkg_path)),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--sectors", default=None, help="Comma-separated sector ids (default: sectors touching PDK + ATL)")
    ap.add_argument("--force", action="store_true", help="Re-download infrastructure even if cached")
    ap.add_argument("--dry-run", action="store_true", help="List selected sectors without fetching or writing")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.sectors:
        sectors = [parse_sector_id(s.strip(), cfg) for s in args.sectors.split(",") if s.strip()]
    else:
        sectors = _sectors_for_bboxes(cfg, list(DEFAULT_AIRPORT_BBOXES.values()))
    print(f"Selected sectors: {[sector_id_str(*s) for s in sectors]}")
    results = [add_airfield_layer(cfg, sx, sy, force=args.force, dry_run=args.dry_run) for sx, sy in sectors]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
