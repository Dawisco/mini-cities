"""Milestone 9C.2 automated tests (hot-swappable city lifecycle & abortable teardown)."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestHotSwappableLifecycle(unittest.TestCase):
    def test_app_js_wires_teardown_load_and_race_guards(self) -> None:
        src = (REPO_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        for token in (
            "function teardownCity()",
            "async function loadCity(cityId, options)",
            "cityLoadSeq",
            "cityAbortController",
            "userLayerPrefs",
            "restoreLayerTogglesFromPrefs",
            "window.addEventListener(\"popstate\"",
            "state.uiEventsBound",
            "getLifecycleStats",
            "let layerDestroyed = false;",
            "activeObjUrls",
            "destroyCtrl(state.buildingsController)",
            "destroyCtrl(state.sharedMotion)",
            "destroyCtrl(state.weatherController)",
            "destroyCtrl(state.aircraftController)",
            "destroyCtrl(state.transitController)",
            "destroyCtrl(state.trafficController)",
        ):
            self.assertIn(token, src, f"Missing expected lifecycle token in web/app.js: {token}")

        # City switcher must hot-swap via loadCity instead of full-page reload
        m = re.search(r"function renderCityList\(\)\s*\{(.*?)\n  \}", src, re.S)
        self.assertIsNotNone(m, "Could not locate renderCityList()")
        render_city_body = m.group(1)
        self.assertIn("loadCity(id", render_city_body)
        self.assertNotIn("window.location.href =", render_city_body)

    def test_controllers_abort_in_flight_polls_on_destroy(self) -> None:
        for rel in ("web/transit.js", "web/aircraft.js", "web/weather.js"):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("lifecycleAbort", src, f"Missing lifecycleAbort in {rel}")
            self.assertIn("lifecycleAbort.abort()", src, f"Missing abort() in destroy() of {rel}")
            self.assertIn("externalSignal", src, f"Missing externalSignal wiring in fetchJson of {rel}")
            self.assertIn("if (destroyed) return;", src, f"Missing post-catch destroyed guard in {rel}")

    def test_index_html_asset_version_bumped_to_6_1(self) -> None:
        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="minicities-asset-version" content="6.1">', html)
        for asset in (
            "style.css?v=6.1",
            "geo.js?v=6.1",
            "traffic.js?v=6.1",
            "transit.js?v=6.1",
            "aircraft.js?v=6.1",
            "weather.js?v=6.1",
            "app.js?v=6.1",
            "favicon.png?v=6.1",
            "apple-touch-icon.png?v=6.1",
            "og-preview.jpg?v=6.1",
        ):
            self.assertIn(asset, html, f"Expected versioned asset {asset} in web/index.html")
        self.assertNotIn("?v=6.0", html)


if __name__ == "__main__":
    unittest.main()
