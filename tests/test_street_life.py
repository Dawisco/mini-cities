"""Regression checks for street life configuration (live traffic owns roadway cars)."""

import ast
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestStreetLifeConfig(unittest.TestCase):
    def test_ligne_claire_disables_baked_street_vehicles(self):
        preset_src = (REPO_ROOT / "rendering/styles/ligne_claire/preset.py").read_text(encoding="utf-8")
        tree = ast.parse(preset_src)
        options = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "STYLE_OPTIONS":
                        options = ast.literal_eval(node.value)
        self.assertIsNotNone(options)
        self.assertTrue(options["add_street_life"])
        self.assertIs(options["add_baked_street_vehicles"], False)

    def test_mesh_props_gates_road_cars_and_streetcars(self):
        src = (REPO_ROOT / "rendering/blender/mesh_props.py").read_text(encoding="utf-8")
        self.assertIn("include_baked_street_vehicles: bool = False", src)
        self.assertIn("if include_baked_street_vehicles and total_len >= 26.0:", src)
        self.assertIn("for t_rec in (tram_lines if include_baked_street_vehicles else []):", src)

    def test_render_city_passes_style_option(self):
        src = (REPO_ROOT / "rendering/blender/render_city.py").read_text(encoding="utf-8")
        self.assertIn('include_baked_street_vehicles=bool(opts.get("add_baked_street_vehicles", False))', src)


if __name__ == "__main__":
    unittest.main()
