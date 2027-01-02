"""Unit tests for airfield pavement export (runway, taxiway, apron)."""

import sys
import unittest
from pathlib import Path

import geopandas as gpd
import numpy as np
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon, box

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rendering.geometry.export_airfield import (
    _dash_polys_for_line,
    build_airfield_layers,
    parse_width_m,
)
from rendering.geometry.export_trees import export_trees
from rendering.geometry.geom_helpers import _poly_to_3d_tris


def _zero_z(xs, ys):
    return np.zeros_like(np.asarray(xs, dtype=float))


class TestAirfieldExport(unittest.TestCase):
    def test_basic_runway_and_taxiway(self):
        """Two runways and a taxiway buffer into pavement and produce markings."""
        g = gpd.GeoDataFrame(
            {
                "id": ["r1", "r2", "t1"],
                "class": ["runway", "runway", "taxiway"],
                "geometry": [
                    LineString([(748000, 3751000), (749500, 3751000)]),
                    LineString([(748200, 3751100), (749700, 3751100)]),
                    LineString([(748700, 3750900), (748700, 3751200)]),
                ],
            },
            crs="EPSG:32616",
        )
        active = box(748600, 3750950, 749200, 3751150)
        r = build_airfield_layers(
            g,
            active,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748900,
            cy=3751050,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 3)
        self.assertEqual(r["airfield_by_class"], {"runway": 2, "taxiway": 1})
        self.assertIn("airfield_pavement", r["airfield_layers"])
        self.assertIn("airfield_markings", r["airfield_layers"])
        self.assertGreater(len(r["airfield_layers"]["airfield_pavement"]), 0)
        self.assertGreater(len(r["airfield_layers"]["airfield_markings"]), 0)
        self.assertIsNotNone(r["airfield_union"])
        self.assertGreater(r["airfield_union"].area, 1000.0)

    def test_deduplication(self):
        """Duplicate IDs from overlapping sectors are deduplicated."""
        g = gpd.GeoDataFrame(
            {
                "id": ["r1", "r1", "t1"],
                "class": ["runway", "runway", "taxiway"],
                "geometry": [
                    LineString([(748000, 3751000), (749000, 3751000)]),
                    LineString([(748000, 3751000), (749000, 3751000)]),
                    LineString([(748500, 3750900), (748500, 3751100)]),
                ],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748500,
            cy=3751000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 2)  # r1 deduplicated
        self.assertEqual(r["airfield_by_class"], {"runway": 1, "taxiway": 1})

    def test_apron_polygon_passthrough(self):
        """Apron polygons are merged with buffered lines."""
        g = gpd.GeoDataFrame(
            {
                "id": ["r1", "a1"],
                "class": ["runway", "apron"],
                "geometry": [
                    LineString([(748000, 3751000), (749000, 3751000)]),
                    Polygon([(748200, 3750900), (748400, 3750900), (748400, 3751100), (748200, 3751100)]),
                ],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748500,
            cy=3751000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 2)
        self.assertEqual(r["airfield_by_class"], {"runway": 1, "apron": 1})
        self.assertGreater(len(r["airfield_layers"]["airfield_pavement"]), 0)

    def test_no_markings_for_short_stub(self):
        """Very short runway stubs (< 100 m) get no centerline markings."""
        g = gpd.GeoDataFrame(
            {
                "id": ["stub"],
                "class": ["runway"],
                "geometry": [LineString([(748000, 3751000), (748050, 3751000)])],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748025,
            cy=3751000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 1)
        self.assertEqual(len(r["airfield_layers"]["airfield_markings"]), 0)

    def test_subtraction(self):
        """Airfield pavement is clipped by subtract_geom (buildings/water)."""
        g = gpd.GeoDataFrame(
            {
                "id": ["r1"],
                "class": ["runway"],
                "geometry": [LineString([(748000, 3751000), (749000, 3751000)])],
            },
            crs="EPSG:32616",
        )
        obstacle = box(748400, 3750980, 748600, 3751020)
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=obstacle,
            sample_z_rel=_zero_z,
            cx=748500,
            cy=3751000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 1)
        self.assertIsNotNone(r["airfield_union"])
        # The pavement should be split by the obstacle
        self.assertLess(r["airfield_union"].area, 36.0 * 1000.0)

    def test_width_parsing_from_tags(self):
        """Runway/taxiway widths come from source_tags, falling back to defaults."""
        self.assertAlmostEqual(parse_width_m(["['width' '150 ft']"], "runway"), 45.72, places=2)
        self.assertAlmostEqual(parse_width_m(["['width' '30.48']"], "runway"), 30.48, places=2)
        self.assertAlmostEqual(parse_width_m(["['width' '60 ft']"], "taxiway"), 18.288, places=2)
        self.assertAlmostEqual(parse_width_m(["['surface' 'paved']"], "runway"), 36.0, places=2)
        self.assertAlmostEqual(parse_width_m(None, "taxilane"), 10.0, places=2)

        g = gpd.GeoDataFrame(
            {
                "id": ["r_wide", "r_narrow"],
                "class": ["runway", "runway"],
                "source_tags": ["['width' '150 ft']", "['width' '30.48']"],
                "geometry": [
                    LineString([(748000, 3751000), (749000, 3751000)]),
                    LineString([(748000, 3753000), (749000, 3753000)]),
                ],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748500,
            cy=3752000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        # 1000 m * (45.72 + 30.48) = 76,200 m^2
        self.assertAlmostEqual(r["airfield_union"].area, 76200.0, delta=50.0)

    def test_airport_boundary_excluded(self):
        """The huge class=='airport' property polygon is not turned into pavement."""
        boundary = Polygon(
            [(747000, 3749000), (751000, 3749000), (751000, 3753000), (747000, 3753000)]
        )  # 16 km^2
        g = gpd.GeoDataFrame(
            {
                "id": ["airport1", "r1", "a1"],
                "class": ["airport", "runway", "apron"],
                "geometry": [
                    boundary,
                    LineString([(748000, 3750500), (749000, 3750500)]),
                    Polygon([(748200, 3750900), (748400, 3750900), (748400, 3751100), (748200, 3751100)]),
                ],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748500,
            cy=3751000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertIsNotNone(r["airfield_union"])
        # 36 m * 1000 m + 200 * 200 m = 76,000 m^2, nowhere near the 16 km^2 boundary
        self.assertAlmostEqual(r["airfield_union"].area, 76000.0, delta=100.0)
        self.assertEqual(r["airfield_count"], 3)
        self.assertEqual(r["airfield_by_class"], {"airport": 1, "runway": 1, "apron": 1})

    def test_multipolygon_and_multilinestring_parts(self):
        """All parts of MultiPolygon aprons and MultiLineString runways are exported."""
        mp = MultiPolygon(
            [
                Polygon([(748000, 3750000), (748100, 3750000), (748100, 3750100), (748000, 3750100)]),
                Polygon([(749000, 3750500), (749100, 3750500), (749100, 3750600), (749000, 3750600)]),
            ]
        )
        mls = MultiLineString(
            [
                [(748000, 3751000), (748500, 3751000)],
                [(748000, 3752000), (748500, 3752000)],
            ]
        )
        g = gpd.GeoDataFrame(
            {
                "id": ["a1", "r1"],
                "class": ["apron", "runway"],
                "geometry": [mp, mls],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748500,
            cy=3751000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 2)
        # Both apron parts (2 * 100*100 = 20,000) + two 36 m * 500 m runways (36,000) = 56,000 m^2
        self.assertAlmostEqual(r["airfield_union"].area, 56000.0, delta=50.0)
        self.assertGreater(len(r["airfield_layers"]["airfield_markings"]), 0)
        # Both distant apron parts (y 0..100 and y 500..600 -> world y 3750000..3750100 & 3750500..3750600)
        ys = [pt[1] for tri in r["airfield_layers"]["airfield_pavement"] for pt in tri]
        self.assertLess(min(ys), -900.0)
        self.assertGreater(max(ys), -600.0)

    def test_continuous_dash_phase_across_vertices(self):
        """Dashes continue across a runway bend without resetting phase at the vertex."""
        line = LineString([(748000, 3751000), (748110, 3751000), (748110, 3751110)])
        dashes = _dash_polys_for_line(line)
        # Total length 220 m: dashes land at [0,15], [20,35], ..., [200,215].
        # The dash spanning the vertex at s=110 (100..115 m) emits two abutting quads.
        self.assertEqual(len(dashes), 12)
        total_area = sum(d.area for d in dashes)
        # 11 dashes * 15 m * 1 m = 165 m^2
        self.assertAlmostEqual(total_area, 165.0, delta=0.5)
        # Point 7.5 m up the second leg (s=117.5) lies in the 5 m gap (115..120);
        # a per-segment reset would have restarted a dash at s=110..125.
        gap_pt = LineString([(748110, 3751000), (748110, 3751110)]).interpolate(7.5)
        self.assertFalse(any(d.contains(gap_pt) for d in dashes))
        # Point 2.5 m up the second leg (s=112.5) is inside the dash spanning the vertex.
        dash_pt = LineString([(748110, 3751000), (748110, 3751110)]).interpolate(2.5)
        self.assertTrue(any(d.contains(dash_pt) for d in dashes))

    def test_grass_helipad_skipped(self):
        """Grass-surfaced helipads are skipped; concrete helipads are kept."""
        g = gpd.GeoDataFrame(
            {
                "id": ["h_grass", "h_conc"],
                "class": ["helipad", "helipad"],
                "surface": ["grass", "concrete"],
                "geometry": [
                    Polygon([(748000, 3750000), (748030, 3750000), (748030, 3750030), (748000, 3750030)]),
                    Polygon([(748500, 3750000), (748530, 3750000), (748530, 3750030), (748500, 3750030)]),
                ],
            },
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748200,
            cy=3750000,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        self.assertEqual(r["airfield_count"], 2)
        self.assertAlmostEqual(r["airfield_union"].area, 900.0, delta=1.0)
        self.assertGreater(r["airfield_union"].centroid.x, 748400.0)

    def test_trees_excluded_from_airfield_union(self):
        """export_trees rejects candidate trees inside airfield_union."""
        park = box(748000, 3750000, 748200, 3750200)
        common = dict(
            bminx=748000,
            bminy=3750000,
            bmaxx=748200,
            bmaxy=3750200,
            cx=748100,
            cy=3750100,
            z_min_m=220.0,
            active_poly=park,
            naip_available=False,
            dsm_available=False,
            sample_naip_rgbnir=lambda xs, ys: None,
            sample_dsm_abs=lambda xs, ys: (None, None),
            sample_dem_bilinear=_zero_z,
            sample_z_rel=_zero_z,
            bldg_union=None,
            road_union=None,
            ped_union=None,
            water_union=None,
            park_union=park,
            roads_gdf=gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:32616"),
        )
        trees, mode = export_trees(**common, airfield_union=park)
        self.assertEqual(len(trees), 0)
        self.assertEqual(mode, "synthetic_grid")
        trees_no_af, _ = export_trees(**common, airfield_union=None)
        self.assertGreater(len(trees_no_af), 0)

    def test_acute_taxiway_bend_uses_round_join(self):
        """Acute taxiway bends stay rounded within half-width instead of spiking with mitre joins."""
        # ~20 degree hairpin bend (default taxiway width is 18.0 m -> half-width 9.0 m)
        line = LineString([(748000.0, 3751000.0), (748100.0, 3751000.0), (748006.0, 3751034.0)])
        g = gpd.GeoDataFrame(
            {"id": ["tw_acute"], "class": ["taxiway"], "geometry": [line]},
            crs="EPSG:32616",
        )
        r = build_airfield_layers(
            g,
            None,
            crs_metric="EPSG:32616",
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=748050.0,
            cy=3751015.0,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        union = r["airfield_union"]
        self.assertIsNotNone(union)
        max_dist = max(line.distance(Point(x, y)) for x, y in union.exterior.coords)
        self.assertLessEqual(max_dist, 9.1)


if __name__ == "__main__":
    unittest.main()
