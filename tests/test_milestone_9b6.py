"""Milestone 9B.6 automated tests (ambient.json exporter, R2 bundle, recentUpdates, web/ambient.js)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

import geopandas as gpd
from shapely.geometry import LineString, Point, Polygon

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.export.sync_city_registry import build_city_manifests
from rendering.export_ambient import export_city_ambient
from rendering.publish_r2 import _collect_upload_items, _iter_bundle_files


class TestAmbientExportAndBundle(unittest.TestCase):
    def test_export_ambient_filters_pools_and_dedups_fountains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            gpkg = tdir / "synthetic.gpkg"
            crs = "EPSG:32616"
            origin_x, origin_y = 745300.0, 3740800.0

            # Cemetery (area = 40,000 m²) + big park lawn (area = 50,000 m²)
            parks = gpd.GeoDataFrame(
                [
                    {"subtype": "cemetery", "class": "cemetery", "primary_name": "Test Cemetery",
                     "geometry": Polygon([(origin_x, origin_y), (origin_x + 200, origin_y), (origin_x + 200, origin_y + 200), (origin_x, origin_y + 200)])},
                    {"subtype": "park", "class": "park", "primary_name": "Test Park",
                     "geometry": Polygon([(origin_x + 300, origin_y), (origin_x + 550, origin_y), (origin_x + 550, origin_y + 200), (origin_x + 300, origin_y + 200)])},
                ],
                crs=crs,
            )
            parks.to_file(gpkg, layer="parks_land", driver="GPKG")

            # Valid pond (20,000 m²), swimming pool (excluded), fountain water poly
            water = gpd.GeoDataFrame(
                [
                    {"subtype": "pond", "class": "pond", "primary_name": "Duck Pond",
                     "geometry": Polygon([(origin_x, origin_y + 300), (origin_x + 200, origin_y + 300), (origin_x + 200, origin_y + 400), (origin_x, origin_y + 400)])},
                    {"subtype": "human_made", "class": "swimming_pool", "primary_name": "Pool",
                     "geometry": Polygon([(origin_x + 250, origin_y + 300), (origin_x + 350, origin_y + 300), (origin_x + 350, origin_y + 400), (origin_x + 250, origin_y + 400)])},
                    {"subtype": "human_made", "class": "fountain", "primary_name": "Ring Fountain",
                     "geometry": Point(origin_x + 400, origin_y + 100).buffer(8)},
                ],
                crs=crs,
            )
            water.to_file(gpkg, layer="water", driver="GPKG")

            # Duplicate named fountain inside places within 25 m + a BeltLine trail >= 180 m
            places = gpd.GeoDataFrame(
                [
                    {"primary_name": "Ring Fountain", "categories": "landmark",
                     "geometry": Point(origin_x + 405, origin_y + 102)},
                    {"primary_name": "Fountain Tire", "categories": "auto",
                     "geometry": Point(origin_x + 100, origin_y + 50)},
                ],
                crs=crs,
            )
            places.to_file(gpkg, layer="places", driver="GPKG")

            ped = gpd.GeoDataFrame(
                [
                    {"class": "path", "primary_name": "Atlanta BeltLine Eastside Trail",
                     "geometry": LineString([(origin_x, origin_y + 500), (origin_x + 400, origin_y + 520)])},
                    {"class": "footway", "primary_name": "Sidewalk",
                     "geometry": LineString([(origin_x, origin_y + 600), (origin_x + 400, origin_y + 600)])},
                ],
                crs=crs,
            )
            ped.to_file(gpkg, layer="pedestrian", driver="GPKG")

            city_meta = {
                "crs_metric": crs,
                "origin_utm": [origin_x, origin_y],
                "canvas_px": 131072,
                "rendered_bounds_px": [0, 0, 131072, 131072],
                "camera_projection": {
                    "origin_px": [65536.0, 65762.28],
                    "dx_per_m": [2.8284, -2.0],
                    "dy_per_m": [-2.8284, -2.0],
                    "dz_per_m": [0.0, -2.8285],
                },
            }
            (tdir / "city_meta.json").write_text(json.dumps(city_meta), encoding="utf-8")

            cfg = {
                "project_id": "synth",
                "biome": "temperate",
                "bbox": {"west": -84.5, "south": 33.7, "east": -84.3, "north": 33.9},
            }
            summary = export_city_ambient(
                cfg,
                tdir,
                gpkg_paths_override=[gpkg],
                dem_sampler_override=lambda _lon, _lat: 0.0,
                osm_records_override=[],
            )
            self.assertEqual(summary["cemeteries"], 1)
            self.assertEqual(summary["parks"], 1)
            self.assertEqual(summary["ponds"], 1)  # swimming pool excluded
            self.assertEqual(summary["fountains"], 1)  # duplicate merged + tire shop excluded
            self.assertEqual(summary["trails"], 1)  # BeltLine kept, generic sidewalk excluded
            self.assertEqual(summary["water_open"], 0)  # temperate inland city

            data = json.loads((tdir / "ambient.json").read_text(encoding="utf-8"))
            self.assertEqual(data["version"], 1)
            self.assertEqual(data["biome"], "temperate")
            self.assertEqual(len(data["cemeteries"][0]["ring"]), 4)
            self.assertGreaterEqual(data["ponds"][0]["rx"], 6.0)
            self.assertGreaterEqual(len(data["ponds"][0].get("anchors") or []), 2)  # 20,000 m² -> 2 duck groups
            self.assertGreaterEqual(len(data["cemeteries"][0].get("anchors") or []), 2)  # 40,000 m² -> 2 ghost zones

    def test_publish_r2_includes_ambient_json(self) -> None:
        city_dir = REPO_ROOT / "output" / "tiles" / "atlanta"
        ambient_path = city_dir / "ambient.json"
        if not ambient_path.is_file():
            self.skipTest("output/tiles/atlanta/ambient.json not generated yet")
        bundle = dict(_iter_bundle_files(city_dir))
        self.assertIn("ambient.json", bundle)
        meta = json.loads((city_dir / "city_meta.json").read_text(encoding="utf-8"))
        items = _collect_upload_items(
            "atlanta",
            "ligne_claire",
            str(meta.get("tiles_version") or "4.0.test"),
            "4.0.test-abc1234567",
            meta,
            allow_missing_pmtiles=True,
        )
        keys = {it.r2_key for it in items}
        self.assertIn("atlanta/v/4.0.test-abc1234567/ambient.json", keys)
        self.assertIn("atlanta/ambient.json", keys)

    def test_city_registry_recent_updates(self) -> None:
        web_expected, _worker_expected = build_city_manifests(
            REPO_ROOT / "projects" / "cities.yaml",
            repo_root=REPO_ROOT,
        )
        web_disk = json.loads((REPO_ROOT / "web" / "cities.json").read_text(encoding="utf-8"))
        self.assertEqual(web_disk, web_expected)
        updates = web_disk.get("recentUpdates")
        self.assertIsInstance(updates, list)
        self.assertGreaterEqual(len(updates), 6)
        for entry in updates:
            self.assertTrue(entry.get("date"))
            self.assertTrue(entry.get("title"))
            self.assertTrue(entry.get("summary"))

    def test_ambient_js_contract_and_removed_drawers(self) -> None:
        src = (REPO_ROOT / "web" / "ambient.js").read_text(encoding="utf-8")
        # All 14 approved drawers present
        for name in (
            "ghost:",
            "ducks:",
            "kite:",
            "birdFlock:",
            "fountainShimmer:",
            "hotAirBalloon:",
            "cyclist:",
            "jogger:",
            "coastalBirds:",
            "dolphin:",
            "coastalBoats:",
            "blueAngels:",
            "paddlewheeler:",
            "cableCar:",
        ):
            self.assertIn(name, src, f"Missing approved drawer: {name}")
        # Removed sprites must stay absent
        for removed in ("airportBeacon", "gorgeMist", "ridgeFlyers", "_drawPelican", "_drawHawk", "_drawHangGlider"):
            self.assertNotIn(removed, src, f"Removed sprite symbol still present: {removed}")
        # Locked z7-z9 / z6=0.78 zoom curve & reduced-motion support
        self.assertIn("if (!Number.isFinite(num) || num >= 7) return 1.0;", src)
        self.assertIn("if (num <= 6) return 0.78;", src)
        self.assertIn("prefers-reduced-motion: reduce", src)
        self.assertIn("MAX_VIEWPORT_SPRITES = 16", src)


if __name__ == "__main__":
    unittest.main()
