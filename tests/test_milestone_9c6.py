"""Tests for Milestone 9C.6: procedural sports fields, courts, and tracks."""

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import geopandas as gpd
import numpy as np
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rendering.geometry.export_sports import (
    _gen_baseball,
    _gen_baseball_oriented,
    _gen_basketball,
    _gen_beachvolleyball,
    _gen_football,
    _gen_soccer,
    _gen_tennis,
    _gen_track,
    build_sports_layers,
    classify_sport,
    compute_baseball_frame,
    compute_obb,
    parse_overture_tags,
)
from rendering.geometry.export_trees import export_trees
from rendering.geometry.geom_helpers import _poly_to_3d_tris


def _zero_z(xs, ys):
    return np.zeros_like(np.asarray(xs, dtype=float))


def _tris_to_geom(tris, cx=0.0, cy=0.0):
    polys = [Polygon([(v[0] + cx, v[1] + cy) for v in tri]) for tri in tris]
    return unary_union(polys) if polys else None


class TestMilestone9C6(unittest.TestCase):
    def test_parse_overture_tags_formats(self):
        raw = "[\"['leisure' 'pitch']\", \"['sport' 'baseball']\"]"
        self.assertEqual(parse_overture_tags(raw), {"leisure": "pitch", "sport": "baseball"})
        self.assertEqual(parse_overture_tags({"sport": "Tennis"}), {"sport": "tennis"})
        self.assertEqual(parse_overture_tags(["['sport' 'soccer']"]), {"sport": "soccer"})
        self.assertEqual(parse_overture_tags(None), {})
        self.assertEqual(parse_overture_tags(float("nan")), {})

    def test_classify_sports_and_noise(self):
        cases = [
            ("soccer", box(0, 0, 105, 68).buffer(0), "soccer"),
            ("american_football", box(0, 0, 110, 49).buffer(0), "american_football"),
            ("baseball", box(0, 0, 80, 78).buffer(0), "baseball"),
            ("tennis", box(0, 0, 24, 11).buffer(0), "tennis"),
            ("basketball", box(0, 0, 28, 15).buffer(0), "basketball"),
            ("beachvolleyball", box(0, 0, 20, 12).buffer(0), "beachvolleyball"),
        ]
        for sport, poly, expected in cases:
            res = classify_sport("pitch", {"sport": sport}, poly)
            self.assertIsNotNone(res, sport)
            self.assertEqual(res[0], expected, sport)

        tr = classify_sport("track", {}, box(0, 0, 180, 80).buffer(0))
        self.assertEqual(tr[0], "track")

        # Noise sports rejected
        for noise in ("boules", "skateboard", "table_tennis", "chess", "bocce"):
            self.assertIsNone(classify_sport("pitch", {"sport": noise}, box(0, 0, 30, 20)), noise)

        # Multi-use classification by surface
        self.assertEqual(
            classify_sport("pitch", {"sport": "multi", "surface": "grass"}, box(0, 0, 80, 50))[0],
            "soccer",
        )
        self.assertEqual(
            classify_sport("pitch", {"sport": "multi", "surface": "acrylic"}, box(0, 0, 60, 40))[0],
            "tennis",
        )

        # Untagged large rectangular pitch -> soccer
        self.assertEqual(classify_sport("pitch", {}, box(0, 0, 70, 45))[0], "soccer")
        # Small untagged pitch rejected
        self.assertIsNone(classify_sport("pitch", {}, box(0, 0, 5, 5)))

    def test_oriented_seam_consistency_across_active_windows(self):
        soccer = translate(rotate(Polygon([(-55, -34), (55, -34), (55, 34), (-55, 34)]), 27.0), 1000.0, 2000.0)
        gdf = gpd.GeoDataFrame(
            [{"class": "pitch", "source_tags": "[\"['sport' 'soccer']\"]", "geometry": soccer}],
            crs="EPSG:32616",
        )
        w1 = box(900.0, 1900.0, 1030.0, 2100.0)
        w2 = box(1020.0, 1900.0, 1150.0, 2100.0)
        kw = dict(crs_metric="EPSG:32616", subtract_geom=None, sample_z_rel=_zero_z, cx=1000.0, cy=2000.0, poly_to_3d_tris=_poly_to_3d_tris)
        r1 = build_sports_layers(gdf, active_poly=w1, **kw)
        r2 = build_sports_layers(gdf, active_poly=w2, **kw)
        self.assertEqual(compute_obb(soccer), compute_obb(soccer))
        ov = box(1022.0, 1905.0, 1028.0, 2095.0)
        for key in ("sports_line", "sports_turf"):
            g1 = _tris_to_geom(r1["sports_layers"][key], 1000.0, 2000.0)
            g2 = _tris_to_geom(r2["sports_layers"][key], 1000.0, 2000.0)
            self.assertGreater(g1.intersection(ov).area, 0.0)
            self.assertLess(g1.symmetric_difference(g2).intersection(ov).area, 0.1)

    def test_mockup_markings_track_and_baseball(self):
        tr = _gen_track(199.0, 81.0)
        self.assertIn("sports_track", tr)
        self.assertIn("sports_turf", tr)
        self.assertNotIn("sports_line", tr)

        bb = _gen_baseball(80.0, 80.0)
        self.assertTrue({"sports_turf", "sports_clay", "sports_clay_dark", "sports_line"} <= set(bb))
        # No long outer foul lines: baselines sit inside the home-plate diamond, not full field width
        self.assertLess(bb["sports_line"][0].bounds[2], 20.0)

        bv = _gen_beachvolleyball(20.0, 12.0)
        self.assertTrue({"sports_sand", "sports_line", "sports_net"} <= set(bv))

    def test_baseball_home_plate_orientation_wedges_and_chamfer(self):
        # Quarter-circle baseball wedge with home plate at (0,0) rotated to 4 headings
        arc_pts = [(0.0, 0.0)] + [
            (75.0 * math.cos(math.radians(a)), 75.0 * math.sin(math.radians(a)))
            for a in range(0, 91, 10)
        ]
        base_wedge = Polygon(arc_pts)
        for deg in (0, 62, 145, -110):
            rot_wedge = translate(rotate(base_wedge, deg, origin=(0.0, 0.0)), 500.0, 800.0)
            hx, hy, theta_cf, cf_d, lf_d, rf_d = compute_baseball_frame(rot_wedge)
            expected_hx, expected_hy = 500.0, 800.0
            self.assertLess(math.hypot(hx - expected_hx, hy - expected_hy), 2.5, f"deg={deg}")
            expected_cf = math.radians(deg + 45.0)
            ang_diff = abs(math.atan2(math.sin(theta_cf - expected_cf), math.cos(theta_cf - expected_cf)))
            self.assertLess(math.degrees(ang_diff), 8.0, f"deg={deg}")
            self.assertGreater(cf_d, 60.0)
            self.assertGreater(lf_d, 55.0)
            self.assertGreater(rf_d, 55.0)

        # Chamfered backstop similar to Piedmont Park baseball field
        piedmont_like = Polygon([
            (38.0, 21.5), (21.5, -42.6), (6.2, -38.4), (-10.9, -29.7),
            (-23.0, -16.6), (-27.3, 4.2), (-26.2, 24.3), (-20.6, 41.5), (31.6, 29.0),
        ])
        hx, hy, theta_cf, cf_d, _lf, _rf = compute_baseball_frame(piedmont_like)
        # Home plate lies near the chamfered corner (34.8, 25.25), facing toward (-23, -16) (~ -145°)
        self.assertLess(math.hypot(hx - 34.8, hy - 25.25), 5.0)
        to_cf = math.atan2(-16.0 - hy, -23.0 - hx)
        ang_diff = abs(math.atan2(math.sin(theta_cf - to_cf), math.cos(theta_cf - to_cf)))
        self.assertLess(math.degrees(ang_diff), 25.0)

        bb_or = _gen_baseball_oriented(cf_d, 55.0, 60.0, softball=False)
        self.assertTrue({"sports_clay", "sports_clay_dark", "sports_line"} <= set(bb_or))

    def test_regulation_sizes_capped_inside_oversized_pads(self):
        # Tennis single oversized pad stays capped at regulation 23.77 × 10.97 m
        t_one = _gen_tennis(27.0, 14.0)
        tb = t_one["sports_line"][0].bounds
        self.assertLessEqual(tb[2] - tb[0], 24.3)
        self.assertLessEqual(tb[3] - tb[1], 11.5)

        # Basketball pad oversized (34 × 20 m) keeps regulation 28.65 × 15.24 m lines
        b_one = _gen_basketball(34.0, 20.0)
        bb = b_one["sports_line"][0].bounds
        self.assertLessEqual(bb[2] - bb[0], 29.3)
        self.assertLessEqual(bb[3] - bb[1], 15.8)

        # Beach volleyball (Piedmont's 30.8 × 24.4 m pit) tiles 2 regulation 16×8 m courts
        bv_big = _gen_beachvolleyball(30.8, 24.4)
        self.assertEqual(len(bv_big["sports_net"][0].geoms), 2)

        # Soccer oversized meadow caps at FIFA 105 × 68 m
        sc_big = _gen_soccer(140.0, 95.0)
        sb = sc_big["sports_line"][0].bounds
        self.assertLessEqual(sb[2] - sb[0], 106.0)
        self.assertLessEqual(sb[3] - sb[1], 69.0)

        # American football oversized pad caps at regulation 109.73 × 48.77 m
        fb_big = _gen_football(130.0, 70.0)
        fb = fb_big["sports_line"][0].bounds
        self.assertLessEqual(fb[2] - fb[0], 110.8)
        self.assertLessEqual(fb[3] - fb[1], 49.6)

    def test_mesh_sports_z_offsets_prevent_bleed_through(self):
        # Verify Z offsets stay safely above parks (0.16) / cemeteries (0.17) and below plazas (0.40)
        src = (REPO_ROOT / "rendering" / "blender" / "mesh_sports.py").read_text(encoding="utf-8")
        import re
        pairs = {m.group(1): float(m.group(2)) for m in re.finditer(r'\("(sports_[^"]+)",\s*([0-9.]+),', src)}
        self.assertGreaterEqual(len(pairs), 10)
        for v in pairs.values():
            self.assertGreaterEqual(v, 0.30)
            self.assertLess(v, 0.40)
        # Court fill colors must have distinct Z offsets so overlapping pads never Z-fight
        self.assertEqual(
            len({pairs["sports_court_blue"], pairs["sports_court_red"], pairs["sports_court_green"]}),
            3,
        )

    def test_pickleball_overlapping_tennis_skips_green_fill(self):
        tennis = box(0.0, 0.0, 23.77, 10.97)
        pickle = box(2.0, 2.0, 15.41, 8.10)  # Fully inside tennis pad
        gdf = gpd.GeoDataFrame(
            [
                {"class": "pitch", "source_tags": "[\"['sport' 'tennis']\"]", "geometry": tennis},
                {"class": "pitch", "source_tags": "[\"['sport' 'pickleball']\"]", "geometry": pickle},
            ],
            crs="EPSG:32616",
        )
        res = build_sports_layers(
            gdf,
            crs_metric="EPSG:32616",
            active_poly=box(-5.0, -5.0, 30.0, 20.0),
            subtract_geom=None,
            sample_z_rel=_zero_z,
            cx=0.0,
            cy=0.0,
            poly_to_3d_tris=_poly_to_3d_tris,
        )
        layers = res["sports_layers"]
        self.assertIn("sports_court_blue", layers)
        self.assertNotIn("sports_court_green", layers)
        self.assertIn("sports_line", layers)
        self.assertIn("sports_net", layers)

    def test_tennis_single_and_multicourt_tiling(self):
        one = _gen_tennis(24.0, 11.0)
        multi = _gen_tennis(40.0, 28.0)  # Realistic 2-court fenced tennis pad
        big = _gen_tennis(118.0, 67.0)
        for d in (one, multi, big):
            self.assertIn("sports_line", d)
            self.assertIn("sports_net", d)
        self.assertGreater(multi["sports_line"][0].area, one["sports_line"][0].area * 1.5)
        # Huge complex is capped into a tiled grid, not a single oversized court
        self.assertGreater(big["sports_net"][0].area, multi["sports_net"][0].area * 2.0)

    def test_trees_excluded_from_playing_surfaces(self):
        park = box(0.0, 0.0, 120.0, 120.0)
        play = box(40.0, 40.0, 80.0, 80.0)
        trees, mode = export_trees(
            bminx=0.0, bminy=0.0, bmaxx=120.0, bmaxy=120.0,
            cx=0.0, cy=0.0, z_min_m=0.0,
            active_poly=park,
            naip_available=False, dsm_available=False,
            sample_naip_rgbnir=lambda x, y: (0, 0, 0, 0),
            sample_dsm_abs=lambda x, y: (0, False),
            sample_dem_bilinear=_zero_z,
            sample_z_rel=_zero_z,
            bldg_union=None, road_union=None, ped_union=None, water_union=None,
            park_union=park, roads_gdf=gpd.GeoDataFrame({"network_group": [], "geometry": []}, crs="EPSG:32616"),
            playing_surface_union=play,
        )
        self.assertTrue(trees)
        from shapely.geometry import Point
        inside = [t for t in trees if play.contains(Point(t[0], t[1]))]
        outside = [t for t in trees if not play.contains(Point(t[0], t[1]))]
        self.assertEqual(inside, [])
        self.assertTrue(outside)

    def test_write_night_queue_preserves_top_level_keys(self):
        from rendering.find_sports_cells import _write_night_queue

        with tempfile.TemporaryDirectory() as td:
            qp = Path(td) / "night_queue.json"
            original = {
                "config": "projects/atlanta_itp/itp.yaml",
                "city_id": "atlanta",
                "style": "ligne_claire",
                "workers": 7,
                "timeout_s": 900,
                "batch_size": 4,
                "default_cutoff": "06:30",
                "require_ac_power": True,
                "extra_key": "keep-me",
                "jobs": [],
            }
            qp.write_text(json.dumps(original), encoding="utf-8")
            q = _write_night_queue(
                qp,
                config_rel="projects/atlanta_itp/itp.yaml",
                city_id="atlanta",
                style="ligne_claire",
                stale_by_sector={"s_1_1": [(1, 1), (2, 2)], "s_2_2": [(3, 3)]},
            )
            self.assertEqual(q["workers"], 7)
            self.assertEqual(q["timeout_s"], 900)
            self.assertEqual(q["batch_size"], 4)
            self.assertEqual(q["extra_key"], "keep-me")
            self.assertEqual(len(q["jobs"]), 2)
            self.assertEqual(q["jobs"][0]["cells"], ["1,1", "2,2"])
            self.assertFalse(q["jobs"][0]["auto_stitch"])
            self.assertTrue(q["jobs"][-1]["auto_stitch"])
            self.assertEqual(q["jobs"][0]["mode"], "rerender")


if __name__ == "__main__":
    unittest.main()
