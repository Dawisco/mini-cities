"""End-to-end Stage A pilot runner: acquisition -> GeoPackage -> HTML & PNG inspector."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config
from engine.acquisition.fetch_osm_tags import fetch_osm_for_config
from engine.acquisition.fetch_pilot import run_acquisition
from engine.export.build_inspector import run_export
from engine.processing.build_gpkg import run_processing
from engine.sectors import parse_sector_id, resolve_sector_config
from engine.validation.validate_geometry import run_validation


def main() -> None:
    parser = argparse.ArgumentParser(description="Mini Cities Stage A GIS pipeline")
    parser.add_argument(
        "--config",
        required=True,
        help="Path to city YAML config",
    )
    parser.add_argument(
        "--sector",
        default=None,
        help="Optional sector ID for multi-sector configs (e.g. s_3_4, 3,4, or sector_1)",
    )
    parser.add_argument(
        "--force-download",
        action="store_true",
        help="Re-download raw datasets even if already cached in data/original/",
    )
    parser.add_argument(
        "--skip-osm",
        action="store_true",
        help="Skip offline OSM Overpass architectural tag caching",
    )
    args = parser.parse_args()

    t_start = time.perf_counter()
    cfg = load_config(args.config)
    if args.sector:
        sx, sy = parse_sector_id(args.sector, cfg)
        cfg = resolve_sector_config(cfg, sx, sy)

    t0 = time.perf_counter()
    run_acquisition(cfg, force_download=args.force_download)
    if not args.skip_osm:
        try:
            osm_path, osm_payload, osm_existed = fetch_osm_for_config(cfg, force=args.force_download)
            osm_tag = "cached" if osm_existed else "fetched"
            print(
                f"OSM tags ({osm_tag}): {osm_payload.get('record_count', 0)} records -> {osm_path}",
                flush=True,
            )
        except Exception as exc:
            print(
                f"[warn] OSM Overpass tag fetch failed ({exc}); continuing with offline/default styling.",
                file=sys.stderr,
                flush=True,
            )
    t_acq = time.perf_counter() - t0

    t1 = time.perf_counter()
    benchmark = run_processing(cfg)
    t_proc = time.perf_counter() - t1

    run_validation(cfg)

    t2 = time.perf_counter()
    out_html, out_png = run_export(cfg, benchmark=benchmark)
    t_exp = time.perf_counter() - t2

    total_s = time.perf_counter() - t_start
    bc = benchmark["buildings_coverage"]
    dem = benchmark["dem"]
    sizes = benchmark["disk_sizes_mb"]

    print("\n=== Mini Cities Pilot Summary ===")
    print(f"Project:       {benchmark['project_id']} ({benchmark['city']})")
    print(f"Buildings:     {bc['total']} ({bc['with_height_pct']}% w/ height, {bc['with_num_floors_pct']}% w/ floors, max {bc['max_height_m']} m)")
    print(f"3D Parts:      {benchmark['layers'].get('building_parts', 0)}")
    print(f"Roads:         {benchmark['layers'].get('roads', 0)} segments")
    print(f"Walkways:      {benchmark['layers'].get('pedestrian', 0)} segments")
    print(f"Rail:          {benchmark['layers'].get('rail', 0)} segments")
    print(f"Parks/Land:    {benchmark['layers'].get('parks_land', 0)} polygons")
    print(f"Places (POIs): {benchmark['layers'].get('places', 0)} points")
    print(f"Elevation DEM: {dem['min_m']}–{dem['max_m']} m ({dem['min_ft']}–{dem['max_ft']} ft), {dem['width_px']}x{dem['height_px']} px")
    print(f"Disk sizes:    raw={sizes['original_downloads_mb']} MB, gpkg={sizes['gpkg_mb']} MB, dem={sizes['dem_mb']} MB")
    print(f"Peak RAM:      {benchmark['peak_rss_mb']} MB")
    print(f"Timings:       acq={t_acq:.1f}s | proc={t_proc:.1f}s | exp={t_exp:.1f}s | total={total_s:.1f}s")
    print(f"Inspector:     {out_html}")
    print(f"PNG preview:   {out_png}")


if __name__ == "__main__":
    main()
