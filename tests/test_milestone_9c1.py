"""Milestone 9C.1 automated tests (unified city registry, R2 transit_static.json, Worker & proxy)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.acquisition.sync_marta_gtfs import build_transit_static_payload
from engine.export.sync_city_registry import build_city_manifests


def _import_publish_r2():
    """Import rendering.publish_r2 even in environments missing optional deps."""
    if "pyproj" not in sys.modules:
        try:
            import pyproj  # noqa: F401
        except ModuleNotFoundError:
            stub = types.ModuleType("pyproj")
            stub.Geod = lambda *_a, **_kw: None
            sys.modules["pyproj"] = stub
    if "requests" not in sys.modules:
        try:
            import requests  # noqa: F401
        except ModuleNotFoundError:
            stub = types.ModuleType("requests")
            stub.Session = object
            stub.adapters = types.ModuleType("requests.adapters")
            stub.adapters.HTTPAdapter = object
            sys.modules["requests"] = stub
            sys.modules["requests.adapters"] = stub.adapters
    if "urllib3" not in sys.modules:
        try:
            import urllib3  # noqa: F401
        except ModuleNotFoundError:
            u3 = types.ModuleType("urllib3")
            u3_util = types.ModuleType("urllib3.util")
            u3_retry = types.ModuleType("urllib3.util.retry")
            u3_retry.Retry = object
            sys.modules["urllib3"] = u3
            sys.modules["urllib3.util"] = u3_util
            sys.modules["urllib3.util.retry"] = u3_retry
    if "pmtiles" not in sys.modules:
        try:
            import pmtiles  # noqa: F401
        except ModuleNotFoundError:
            pm = types.ModuleType("pmtiles")
            pm.__path__ = []
            pm_reader = types.ModuleType("pmtiles.reader")
            pm_reader.Reader = object
            pm_tile = types.ModuleType("pmtiles.tile")
            pm_writer = types.ModuleType("pmtiles.writer")
            pm_tile.Compression = types.SimpleNamespace(NONE=0)
            pm_tile.TileType = types.SimpleNamespace(JPEG=2)
            pm_tile.zxy_to_tileid = lambda *_a: 0
            pm_writer.Writer = object
            sys.modules["pmtiles"] = pm
            sys.modules["pmtiles.reader"] = pm_reader
            sys.modules["pmtiles.tile"] = pm_tile
            sys.modules["pmtiles.writer"] = pm_writer
    from rendering import publish_r2

    return publish_r2


class TestCityRegistry(unittest.TestCase):
    def test_repo_manifests_match_registry(self) -> None:
        web_payload, worker_payload = build_city_manifests(
            REPO_ROOT / "projects" / "cities.yaml",
            repo_root=REPO_ROOT,
        )
        web_disk = json.loads((REPO_ROOT / "web" / "cities.json").read_text(encoding="utf-8"))
        worker_disk = json.loads((REPO_ROOT / "worker" / "cities_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(web_disk, web_payload)
        self.assertEqual(worker_disk, worker_payload)
        self.assertEqual(worker_disk["cities"]["atlanta"]["bbox"], [33.614, -84.51, 33.925, -84.236])
        self.assertEqual(web_disk["cities"][0]["transit"]["staticFile"], "transit_static.json")
        self.assertNotIn("routesUrl", web_disk["cities"][0]["transit"])
        self.assertNotIn("shapesUrl", web_disk["cities"][0]["transit"])

    def test_drift_detection_fails_on_bbox_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj_dir = root / "projects" / "demo"
            proj_dir.mkdir(parents=True)
            (proj_dir / "demo.yaml").write_text(
                "bbox:\n  west: -84.5\n  south: 33.6\n  east: -84.2\n  north: 33.9\n",
                encoding="utf-8",
            )
            (proj_dir / "landmarks.json").write_text(
                json.dumps([{"id": "tower", "flagship": True}, {"id": "park", "flagship": False}]),
                encoding="utf-8",
            )
            reg_path = root / "projects" / "cities.yaml"
            reg_path.write_text(
                "\n".join(
                    [
                        "brand: Mini Cities",
                        "default_city: demo",
                        "cities:",
                        "  - id: demo",
                        "    name: Demo",
                        "    status: ready",
                        "    project_config: projects/demo/demo.yaml",
                        "    landmarks_file: projects/demo/landmarks.json",
                        "    center_lat_lon: [33.75, -84.35]",
                        "    bbox: [33.5, -84.5, 33.9, -84.2]",
                        "    transit: null",
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                build_city_manifests(reg_path, repo_root=root)


class TestTransitStaticPayload(unittest.TestCase):
    def test_combined_schema(self) -> None:
        routes_payload = {
            "source": "MARTA Static GTFS",
            "line_colors": {"RED": "#CE242B"},
            "routes": {"1": {"short_name": "1", "long_name": "Centennial", "mode": "bus", "color": "#38BDF8"}},
            "stops": {"s1": "Five Points"},
            "rail_corridors": {"red": {"lines": ["RED"], "stations": []}},
        }
        shapes_payload = {
            "source": "MARTA Static GTFS",
            "routes": {"1": [[[33.75, -84.39], [33.76, -84.38]]]},
            "rail": {"RED": [[[33.75, -84.39], [33.78, -84.38]]]},
        }
        combined = build_transit_static_payload(routes_payload, shapes_payload, city_id="atlanta")
        self.assertEqual(combined["version"], 1)
        self.assertEqual(combined["city_id"], "atlanta")
        self.assertEqual(combined["routes"], routes_payload["routes"])
        self.assertEqual(combined["stops"], routes_payload["stops"])
        self.assertEqual(combined["rail_corridors"], routes_payload["rail_corridors"])
        self.assertEqual(combined["shapes"]["routes"], shapes_payload["routes"])
        self.assertEqual(combined["shapes"]["rail"], shapes_payload["rail"])


class TestPublishR2TransitStatic(unittest.TestCase):
    def test_transit_static_in_phase2_without_changing_release_id(self) -> None:
        publish_r2 = _import_publish_r2()
        with tempfile.TemporaryDirectory() as tmp:
            city_dir = Path(tmp) / "output" / "tiles" / "atlanta"
            city_dir.mkdir(parents=True)
            for fname, body in (
                ("minimap.png", b"\x89PNG"),
                ("styles.json", b"{}"),
                ("places.json", b"{}"),
                ("search_index.json", b'{"version":1,"cols":[],"items":[]}'),
                ("traffic_manifest.json", b"{}"),
                ("city_meta.json", b'{"tiles_version":"4.0"}'),
            ):
                (city_dir / fname).write_bytes(body)

            with mock.patch.object(publish_r2, "REPO_ROOT", Path(tmp)):
                rel_before = publish_r2._compute_release_id(city_dir, "4.0")
                (city_dir / "transit_static.json").write_bytes(b'{"version":1,"routes":{}}')
                rel_after = publish_r2._compute_release_id(city_dir, "4.0")
                self.assertEqual(rel_before, rel_after)

                bundle = dict(publish_r2._iter_bundle_files(city_dir))
                self.assertNotIn("transit_static.json", bundle)

                items = publish_r2._collect_upload_items(
                    "atlanta",
                    "ligne_claire",
                    "4.0",
                    rel_after,
                    {"tiles_version": "4.0"},
                    allow_missing_pmtiles=True,
                )
                transit_items = [it for it in items if it.r2_key == "atlanta/transit_static.json"]
                self.assertEqual(len(transit_items), 1)
                self.assertEqual(transit_items[0].phase, 2)
                self.assertEqual(transit_items[0].cache_control, "public, max-age=300")
                self.assertFalse(transit_items[0].immutable)

                only_items = publish_r2._collect_transit_only_items("atlanta")
                self.assertEqual([it.r2_key for it in only_items], ["atlanta/transit_static.json"])


class TestLiveFeedsAndWorkerDecoupling(unittest.TestCase):
    def test_live_feeds_loads_manifest_and_transit_static(self) -> None:
        web_dir = str(REPO_ROOT / "web")
        if web_dir not in sys.path:
            sys.path.insert(0, web_dir)
        import live_feeds

        self.assertIn("atlanta", live_feeds.CITIES)
        self.assertIn("pensacola", live_feeds.CITIES)
        self.assertEqual(live_feeds.CITIES["atlanta"]["transit"]["static_path"], "atlanta/transit_static.json")
        self.assertIsNone(live_feeds.CITIES["pensacola"]["transit"])

        static_data = live_feeds._load_transit_static("atlanta", live_feeds.CITIES["atlanta"]["transit"])
        self.assertIn("routes", static_data)
        self.assertIn("stops", static_data)
        self.assertIn("rail_corridors", static_data)
        self.assertIn("shapes", static_data)
        self.assertGreater(len(static_data["routes"]), 50)
        self.assertGreater(len(static_data["shapes"]["rail"]), 0)

        mocked_arrivals = [
            {
                "train_id": "T999",
                "is_realtime": "true",
                "line": "RED",
                "direction": "N",
                "station": "PEACHTREE CENTER STATION",
                "destination": "North Springs",
                "waiting_time": "1 min",
                "waiting_seconds_raw": "60",
                "delay_raw": "T0S",
                "lat_raw": "",
                "lon_raw": "",
                "next_arr": "",
                "event_time": "",
            }
        ]
        trains = live_feeds._interpolate_rail_trains(
            mocked_arrivals,
            static_data,
            static_data["shapes"],
            live_feeds.CITIES["atlanta"]["transit"]["rail"]["gps_box"],
        )
        self.assertEqual(len(trains), 1)
        self.assertEqual(trains[0]["line"], "RED")
        self.assertEqual(trains[0]["station"], "PEACHTREE CENTER STATION")

    def test_worker_and_legacy_files_decoupled(self) -> None:
        worker_src = (REPO_ROOT / "worker" / "index.js").read_text(encoding="utf-8")
        self.assertIn('import cityManifest from "./cities_manifest.json";', worker_src)
        self.assertNotIn("marta_routes.json", worker_src)
        self.assertNotIn("marta_shapes.json", worker_src)
        self.assertIn("loadTransitStatic", worker_src)
        self.assertFalse((REPO_ROOT / "web" / "data" / "marta_routes.json").exists())
        self.assertFalse((REPO_ROOT / "web" / "data" / "marta_shapes.json").exists())
        self.assertTrue((REPO_ROOT / "output" / "tiles" / "atlanta" / "transit_static.json").is_file())


if __name__ == "__main__":
    unittest.main()
