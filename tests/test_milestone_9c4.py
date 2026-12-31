"""Milestone 9C.4 automated tests (--depth-only calibrated sector depth stitching)."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rendering.build_traffic_layer import stitch_sector_calibrated_depths
from rendering.run_night_batch import _job_wants_depth_only, _resolve_job_depth_sectors


def _make_cfg(grid_n: int = 8, sector_cells: int = 4) -> dict:
    return {
        "project_id": "test_city",
        "crs_metric": "EPSG:32616",
        "chunking": {
            "world_span_m": 4096.0,
            "grid_n": grid_n,
            "sector_cells": sector_cells,
            "cell_px": 2048,
            "origin_utm": [745300.0, 3740800.0],
            "z_min_m": 220.0,
            "z_mean_rel_m": 80.0,
        },
    }


def _write_u16_png(path: Path, value: int, size: int = 64) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.full((size, size), value, dtype=np.uint16)
    Image.fromarray(arr).save(path, format="PNG")


class TestDepthOnlyStitch(unittest.TestCase):
    def test_stitch_primary_fallback_preserve_and_rg_parity(self) -> None:
        cfg = _make_cfg(grid_n=4, sector_cells=2)
        with tempfile.TemporaryDirectory() as tmp:
            tiles_root = Path(tmp)
            cells_dir = tiles_root / "_cells" / "ligne_claire"
            depth_sec = tiles_root / "_depth" / "sectors"
            fallback_dir = depth_sec / "_cells_cal"

            # Pre-existing sector depth filled with 1000 (should be preserved for cell (1,1))
            _write_u16_png(depth_sec / "s_0_0_depth_16.png", 1000, size=256)
            # Cell (0,0): primary source = 0x1234 (4660)
            _write_u16_png(cells_dir / "cell_0_0_depth_cal.png", 0x1234, size=64)
            # Cell (1,0): fallback only = 0x5678 (22136)
            _write_u16_png(fallback_dir / "cal_1_0.png", 0x5678, size=64)
            # Cell (0,1): both primary (0xABCD) and fallback (0x0001) -> primary must win
            _write_u16_png(fallback_dir / "cal_0_1.png", 0x0001, size=64)
            _write_u16_png(cells_dir / "cell_0_1_depth_cal.png", 0xABCD, size=64)

            summary = stitch_sector_calibrated_depths(
                cfg,
                "demo",
                sector_specs=["s_0_0"],
                style="ligne_claire",
                depth_res=256,
                city_tiles_root=tiles_root,
            )
            self.assertEqual(summary["updated"], ["s_0_0"])

            d16_path = depth_sec / "s_0_0_depth_16.png"
            drg_path = depth_sec / "s_0_0_depth_rg.png"
            self.assertTrue(d16_path.is_file())
            self.assertTrue(drg_path.is_file())

            with Image.open(d16_path) as im16:
                self.assertEqual(im16.mode, "I;16")
                arr16 = np.array(im16, dtype=np.uint16)
            self.assertEqual(int(arr16[10, 10]), 0x1234)       # (0,0) primary
            self.assertEqual(int(arr16[10, 140]), 0x5678)      # (1,0) fallback
            self.assertEqual(int(arr16[140, 10]), 0xABCD)      # (0,1) primary overrides fallback
            self.assertEqual(int(arr16[140, 140]), 1000)       # (1,1) preserved from existing

            with Image.open(drg_path) as imrg:
                self.assertEqual(imrg.mode, "RGB")
                rgb = np.array(imrg, dtype=np.uint8)
            self.assertEqual(tuple(int(x) for x in rgb[10, 10]), (0x12, 0x34, 0))
            self.assertEqual(tuple(int(x) for x in rgb[10, 140]), (0x56, 0x78, 0))
            self.assertEqual(tuple(int(x) for x in rgb[140, 10]), (0xAB, 0xCD, 0))
            self.assertEqual(tuple(int(x) for x in rgb[140, 140]), (1000 >> 8, 1000 & 0xFF, 0))

    def test_only_stale_existing_only_and_dry_run(self) -> None:
        cfg = _make_cfg(grid_n=4, sector_cells=2)
        with tempfile.TemporaryDirectory() as tmp:
            tiles_root = Path(tmp)
            cells_dir = tiles_root / "_cells" / "ligne_claire"
            # s_0_0 cell (0,0) and s_1_0 cell (2,0)
            _write_u16_png(cells_dir / "cell_0_0_depth_cal.png", 2000, size=64)
            _write_u16_png(cells_dir / "cell_2_0_depth_cal.png", 3000, size=64)

            # dry_run must not write anything
            dry = stitch_sector_calibrated_depths(
                cfg, "demo", style="ligne_claire", depth_res=256, dry_run=True, city_tiles_root=tiles_root
            )
            self.assertEqual(len(dry["dry_run_plan"]), 2)
            self.assertTrue(all(x["stale"] for x in dry["dry_run_plan"]))
            self.assertFalse((tiles_root / "_depth" / "sectors" / "s_0_0_depth_rg.png").exists())

            # First stitch only s_0_0
            first = stitch_sector_calibrated_depths(
                cfg, "demo", sector_specs=["s_0_0"], style="ligne_claire", depth_res=256, city_tiles_root=tiles_root
            )
            self.assertEqual(first["updated"], ["s_0_0"])

            # existing_only + only_stale across all discovered sectors skips s_1_0 (missing) and s_0_0 (fresh)
            second = stitch_sector_calibrated_depths(
                cfg,
                "demo",
                style="ligne_claire",
                depth_res=256,
                only_stale=True,
                existing_only=True,
                city_tiles_root=tiles_root,
            )
            self.assertEqual(second["updated"], [])
            self.assertEqual(second["skipped_fresh"], ["s_0_0"])
            self.assertEqual(second["skipped_missing"], ["s_1_0"])

            # Update cell (0,0) with newer mtime -> s_0_0 becomes stale and refreshes
            time.sleep(0.02)
            p00 = cells_dir / "cell_0_0_depth_cal.png"
            _write_u16_png(p00, 9999, size=64)
            now_ns = time.time_ns() + 2_000_000_000
            os.utime(p00, ns=(now_ns, now_ns))

            third = stitch_sector_calibrated_depths(
                cfg,
                "demo",
                style="ligne_claire",
                depth_res=256,
                only_stale=True,
                existing_only=True,
                city_tiles_root=tiles_root,
            )
            self.assertEqual(third["updated"], ["s_0_0"])
            with Image.open(tiles_root / "_depth" / "sectors" / "s_0_0_depth_16.png") as im16:
                self.assertEqual(int(np.array(im16, dtype=np.uint16)[10, 10]), 9999)

    def test_night_batch_depth_helpers(self) -> None:
        cfg = _make_cfg(grid_n=16, sector_cells=8)
        self.assertTrue(_job_wants_depth_only({"mode": "rerender"}))
        self.assertFalse(_job_wants_depth_only({"mode": "rerender", "rebuild_traffic": True}))
        self.assertFalse(_job_wants_depth_only({"mode": "rerender", "rebuild_depth": False}))
        self.assertFalse(_job_wants_depth_only({"mode": "resume"}))
        self.assertTrue(_job_wants_depth_only({"mode": "resume", "depth_only": True}))

        secs = _resolve_job_depth_sectors({"mode": "rerender"}, ["0,0", "1,2", "8,9", "9,9"], cfg)
        self.assertEqual(secs, ["s_0_0", "s_1_1"])
        self.assertEqual(
            _resolve_job_depth_sectors({"depth_sectors": ["s_3_4"]}, ["0,0"], cfg),
            ["s_3_4"],
        )


if __name__ == "__main__":
    unittest.main()
