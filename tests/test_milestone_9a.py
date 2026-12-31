"""Milestone 9A automated tests (search index, R2 bundle, cemetery cells, Worker aircraft relay)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rendering.find_cemetery_cells import find_cells_intersecting_rings
from rendering.update_city_overlays import (
    build_search_index_payload,
    rebuild_search_index_from_tiles,
)


def _import_publish_r2():
    """Import rendering.publish_r2 even in environments missing optional deps."""
    if "pyproj" not in sys.modules:
        try:
            import pyproj  # noqa: F401
        except ModuleNotFoundError:
            stub = types.ModuleType("pyproj")
            stub.Geod = lambda *_a, **_kw: None
            sys.modules["pyproj"] = stub
    if "yaml" not in sys.modules:
        try:
            import yaml  # noqa: F401
        except ModuleNotFoundError:
            stub = types.ModuleType("yaml")
            stub.safe_load = lambda *_a, **_kw: {}
            sys.modules["yaml"] = stub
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


class TestSearchIndex(unittest.TestCase):
    def test_build_search_index_dedupes_and_filters_invalid(self) -> None:
        city_meta = {"sector_cells": 8, "cell_px": 2048}
        buildings = [
            {"id": "b1", "name": "Bank of America Plaza", "class": "office", "height_m": 312.4, "px": 58210.2, "py": 61042.8},
            {"id": "b1", "name": "Bank of America Plaza", "class": "office", "height_m": 312.4, "px": 58210.2, "py": 61042.8},
            {"id": "b2", "name": "nan", "class": "building", "height_m": 10, "px": 100, "py": 100},
            {"id": "b3", "name": "   ", "class": "building", "height_m": 12, "px": 200, "py": 200},
        ]
        roads = [
            {"id": "road-peachtree", "name": "Peachtree Street NE", "label": "Peachtree St NE", "road_class": "primary", "label_point": [59000.0, 62000.0]},
            {"id": "road-peachtree", "name": "Peachtree Street NE", "label": "Peachtree St NE", "road_class": "primary", "label_point": [59000.0, 62000.0]},
            {"id": "road-bad", "name": "NULL", "road_class": "secondary", "label_point": [100, 100]},
        ]
        payload = build_search_index_payload(buildings, roads, city_meta)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(
            payload["cols"],
            ["name", "kind", "px", "py", "sector", "id", "cls", "h", "label"],
        )
        self.assertEqual(len(payload["items"]), 2)
        self.assertEqual(
            payload["items"][0],
            ["Peachtree Street NE", "r", 59000.0, 62000.0, "s_3_3", "road-peachtree", "primary", 0, "Peachtree St NE"],
        )
        self.assertEqual(
            payload["items"][1],
            ["Bank of America Plaza", "b", 58210.2, 61042.8, "s_3_3", "b1", "office", 312.4, ""],
        )

    def test_rebuild_search_index_from_tiles_sharded_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            places_dir = root / "places"
            places_dir.mkdir(parents=True)
            (root / "city_meta.json").write_text(
                json.dumps({"sector_cells": 8, "cell_px": 2048, "canvas_px": 131072}),
                encoding="utf-8",
            )
            (places_dir / "s_3_4.json").write_text(
                json.dumps(
                    {
                        "sector_id": "s_3_4",
                        "bounds_px": [49152, 65536, 65536, 81920],
                        "buildings": [
                            {"id": "boa", "name": "Bank of America Plaza", "class": "office", "height_m": 312, "px": 58000, "py": 70000},
                            {"id": "bad", "name": "None", "class": "building", "height_m": 10, "px": 58100, "py": 70100},
                        ],
                        "major_roads": [
                            {"id": "road-p", "name": "Peachtree Street NE", "label": "Peachtree St NE", "road_class": "primary", "label_point": [58500, 70500]},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (places_dir / "s_6_5.json").write_text(
                json.dumps(
                    {
                        "sector_id": "s_6_5",
                        "bounds_px": [98304, 81920, 114688, 98304],
                        "buildings": [
                            {"id": "far-bldg", "name": "Gillem South Hub", "class": "warehouse", "height_m": 24, "px": 105000, "py": 88000},
                        ],
                        "major_roads": [],
                    }
                ),
                encoding="utf-8",
            )
            (root / "places.json").write_text(
                json.dumps(
                    {
                        "sharded": True,
                        "landmarks": [],
                        "neighborhoods": [],
                        "sector_shards": {
                            "s_3_4": {"id": "s_3_4", "file": "places/s_3_4.json"},
                            "s_6_5": {"id": "s_6_5", "file": "places/s_6_5.json"},
                        },
                        "buildings": [],
                        "major_roads": [],
                    }
                ),
                encoding="utf-8",
            )

            stats = rebuild_search_index_from_tiles(root)
            self.assertEqual(stats["search_index_items"], 3)
            self.assertEqual(stats["roads"], 1)
            self.assertEqual(stats["buildings"], 2)

            places_after = json.loads((root / "places.json").read_text(encoding="utf-8"))
            self.assertEqual(places_after["search_index"], "search_index.json")

            idx = json.loads((root / "search_index.json").read_text(encoding="utf-8"))
            names = [row[0] for row in idx["items"]]
            self.assertIn("Gillem South Hub", names)
            self.assertIn("Bank of America Plaza", names)
            self.assertIn("Peachtree Street NE", names)
            self.assertNotIn("None", names)

            # Verify CLI --search-index-only works without --config or GIS deps
            cli_dir = REPO_ROOT / "output" / "tiles" / "_test_search_cli"
            if cli_dir.exists():
                shutil.rmtree(cli_dir)
            try:
                shutil.copytree(root, cli_dir)
                (cli_dir / "search_index.json").unlink()
                proc = subprocess.run(
                    [sys.executable, str(REPO_ROOT / "rendering" / "update_city_overlays.py"), "--city-id", "_test_search_cli", "--search-index-only"],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn("3 items", proc.stdout)
                self.assertTrue((cli_dir / "search_index.json").is_file())
            finally:
                if cli_dir.exists():
                    shutil.rmtree(cli_dir)


class TestPublishR2SearchIndex(unittest.TestCase):
    def test_collect_upload_items_includes_search_index(self) -> None:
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
                bundle = dict(publish_r2._iter_bundle_files(city_dir))
                self.assertIn("search_index.json", bundle)
                items = publish_r2._collect_upload_items(
                    "atlanta",
                    "ligne_claire",
                    "4.0",
                    "4.0-abc123",
                    {"tiles_version": "4.0"},
                    allow_missing_pmtiles=True,
                )
            keys = {it.r2_key for it in items}
            self.assertIn("atlanta/v/4.0-abc123/search_index.json", keys)
            self.assertIn("atlanta/search_index.json", keys)


class TestCemeteryCellScanner(unittest.TestCase):
    def test_arlington_multicell_polygon_hits_neighbor_cells(self) -> None:
        # Center of Arlington Memorial Park in EPSG:32616 (~741078, 3756608)
        cx_a, cy_a = 741078.0, 3756608.0
        # ~700 m x 750 m polygon approximating 122-acre Arlington Memorial Park
        half_w, half_h = 350.0, 375.0
        ring = [
            (cx_a - half_w, cy_a - half_h),
            (cx_a + half_w, cy_a - half_h),
            (cx_a + half_w, cy_a + half_h),
            (cx_a - half_w, cy_a + half_h),
        ]
        active = [(tx, ty) for ty in range(17, 24) for tx in range(2, 7)]
        hits = find_cells_intersecting_rings(
            [ring],
            active_cells=active,
            grid_n=64,
            world_span_m=32768.0,
            global_cx=745300.0,
            global_cy=3740800.0,
            halo_m=15.0,
        )
        self.assertIn((4, 20), hits)
        self.assertGreater(len(hits), 1, f"Expected multiple cells for Arlington polygon, got {hits}")
        for expected in ((3, 20), (4, 19), (4, 21)):
            self.assertIn(expected, hits, f"Expected neighbor {expected} in {hits}")


class TestWorkerAircraftProviders(unittest.TestCase):
    def test_aircraft_relay_api_key_and_offline_fallback(self) -> None:
        if shutil.which("node") is None:
            self.skipTest("node is not installed in this environment")
        script = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const workerSrcPath = path.resolve("worker/index.js");
const rawSrc = fs.readFileSync(workerSrcPath, "utf8");
const patched = rawSrc.replace(
  /from\s+"(\.[^"]+\.json)"\s*;/g,
  (_m, rel) => {
    const abs = path.resolve(path.dirname(workerSrcPath), rel);
    return `from ${JSON.stringify(pathToFileURL(abs).href)} with { type: "json" };`;
  }
);
const tmpWorker = path.resolve(".tmp_test_worker.mjs");
fs.writeFileSync(tmpWorker, patched, "utf8");
let worker;
try {
  worker = (await import(pathToFileURL(tmpWorker).href)).default;
} finally {
  fs.rmSync(tmpWorker, { force: true });
}

const cacheStore = new Map();
globalThis.caches = {
  default: {
    async match(req) {
      return cacheStore.get(typeof req === "string" ? req : req.url) || undefined;
    },
    async put(req, res) {
      cacheStore.set(typeof req === "string" ? req : req.url, res.clone());
    },
  },
};

const ctx = { waitUntil() {} };
const origFetch = globalThis.fetch;

// Case 1: AIRCRAFT_RELAY_URL succeeds first with bearer token
{
  cacheStore.clear();
  let seenUrl = "";
  let seenAuth = "";
  globalThis.fetch = async (url, init = {}) => {
    seenUrl = String(url);
    seenAuth = (init.headers && init.headers.Authorization) || "";
    return new Response(
      JSON.stringify({
        aircraft: [{ hex: "a1b2c3", callsign: "DAL101", lat: 33.76, lon: -84.39, alt_baro_ft: 4000, on_ground: false }],
      }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };
  const res = await worker.fetch(
    new Request("https://minicities.net/api/aircraft?city=atlanta&radius_nm=15"),
    { AIRCRAFT_RELAY_URL: "https://relay.example.com/adsb", AIRCRAFT_RELAY_TOKEN: "secret-tok" },
    ctx
  );
  const body = await res.json();
  assert.equal(res.status, 200);
  assert.equal(body.source, "relay");
  assert.equal(body.count, 1);
  assert.equal(seenAuth, "Bearer secret-tok");
  assert.ok(seenUrl.startsWith("https://relay.example.com/adsb?city=atlanta"));
}

// Case 2: ADSB_API_URL + ADSB_API_KEY succeeds when relay is absent
{
  cacheStore.clear();
  let seenUrl = "";
  let seenKey = "";
  globalThis.fetch = async (url, init = {}) => {
    seenUrl = String(url);
    seenKey = (init.headers && init.headers["X-RapidAPI-Key"]) || "";
    return new Response(
      JSON.stringify({ ac: [{ hex: "d4e5f6", flight: "SWA22 ", lat: 33.75, lon: -84.38, alt_baro: 5200, gs: 210 }] }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };
  const res = await worker.fetch(
    new Request("https://minicities.net/api/aircraft?city=atlanta&radius_nm=12"),
    {
      ADSB_API_URL: "https://adsb-api.example.com/v2/lat/{lat}/lon/{lon}/dist/{dist}/",
      ADSB_API_KEY: "api-key-123",
      ADSB_API_HEADER: "X-RapidAPI-Key",
    },
    ctx
  );
  const body = await res.json();
  assert.equal(res.status, 200);
  assert.equal(body.source, "adsb_api");
  assert.equal(body.count, 1);
  assert.equal(seenKey, "api-key-123");
  assert.ok(seenUrl.includes("/dist/12/"));
}

// Case 3: Graceful 200 unavailable fallback when all upstreams fail
{
  cacheStore.clear();
  globalThis.fetch = async () => new Response("blocked", { status: 403 });
  const res = await worker.fetch(
    new Request("https://minicities.net/api/aircraft?city=atlanta"),
    {},
    ctx
  );
  const body = await res.json();
  assert.equal(res.status, 200);
  assert.equal(body.ok, true);
  assert.equal(body.unavailable, true);
  assert.equal(body.count, 0);
}

globalThis.fetch = origFetch;
console.log("Worker aircraft provider tests PASS");
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("PASS", proc.stdout)


if __name__ == "__main__":
    unittest.main()
