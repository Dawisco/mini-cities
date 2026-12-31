"""Milestone 9C.3 automated tests (clean city URLs, HTMLRewriter SEO/OG cards, dynamic About feeds)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.export.sync_city_registry import build_city_manifests


class TestCleanUrlsAndSeo(unittest.TestCase):
    def test_registry_and_manifests_include_seo_fields_and_chattanooga(self) -> None:
        web_expected, worker_expected = build_city_manifests(
            REPO_ROOT / "projects" / "cities.yaml",
            repo_root=REPO_ROOT,
        )
        web_disk = json.loads((REPO_ROOT / "web" / "cities.json").read_text(encoding="utf-8"))
        worker_disk = json.loads((REPO_ROOT / "worker" / "cities_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(web_disk, web_expected)
        self.assertEqual(worker_disk, worker_expected)
        self.assertEqual(worker_disk["siteOrigin"], "https://minicities.net")

        web_ids = {c["id"]: c for c in web_disk["cities"]}
        for cid in ("atlanta", "pensacola", "chattanooga"):
            self.assertIn(cid, web_ids)
            self.assertIn(cid, worker_disk["cities"])
            for field in ("ogDescription", "ogImage", "ogImageAlt", "liveFeedsLabel"):
                self.assertTrue(web_ids[cid].get(field), f"Missing {field} for {cid} in web/cities.json")
                self.assertTrue(worker_disk["cities"][cid].get(field), f"Missing {field} for {cid} in worker manifest")

    def test_wrangler_and_worker_html_rewriter(self) -> None:
        wrangler = json.loads((REPO_ROOT / "wrangler.jsonc").read_text(encoding="utf-8"))
        rwf = wrangler["assets"]["run_worker_first"]
        self.assertIn("/api/*", rwf)
        self.assertIn("/", rwf)

        worker_src = (REPO_ROOT / "worker" / "index.js").read_text(encoding="utf-8")
        for token in (
            "function resolveCityPageRoute(",
            "async function renderCityHtml(",
            "new HTMLRewriter()",
            "Response.redirect(dest.toString(), 301)",
            'meta[property="og:title"]',
            'meta[property="og:description"]',
            'meta[property="og:image"]',
            'meta[property="og:url"]',
            'link[rel="canonical"]',
            "#city-title-label",
            "#status-text",
            "#about-title",
            "#about-body",
            "#about-live-feeds",
        ):
            self.assertIn(token, worker_src, f"Missing expected Worker SEO token: {token}")

    def test_frontend_root_absolute_paths_and_dynamic_about(self) -> None:
        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        ver_match = re.search(r'<meta name="minicities-asset-version" content="([^"]+)">', html)
        self.assertIsNotNone(ver_match, "Missing minicities-asset-version meta tag")
        ver = ver_match.group(1)
        self.assertIn(f'content="{ver}"', html)
        self.assertIn('id="about-live-feeds"', html)
        self.assertIn("Loading map…", html)
        for asset in (
            f'href="/style.css?v={ver}"',
            f'href="/favicon.png?v={ver}"',
            f'href="/apple-touch-icon.png?v={ver}"',
            f'src="/geo.js?v={ver}"',
            f'src="/traffic.js?v={ver}"',
            f'src="/transit.js?v={ver}"',
            f'src="/aircraft.js?v={ver}"',
            f'src="/weather.js?v={ver}"',
            f'src="/app.js?v={ver}"',
        ):
            self.assertIn(asset, html, f"Expected root-absolute asset {asset}")

        app_src = (REPO_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('fetchJson("/cities.json")', app_src)
        self.assertIn("dom.aboutLiveFeeds", app_src)
        self.assertIn("applyCleanCityPath", app_src)
        self.assertIn("coming soon", app_src)

        traffic_src = (REPO_ROOT / "web" / "traffic.js").read_text(encoding="utf-8")
        self.assertIn("/sprites/vehicles_meta.json", traffic_src)
        self.assertIn("/sprites/vehicles_sheet.png", traffic_src)

        transit_src = (REPO_ROOT / "web" / "transit.js").read_text(encoding="utf-8")
        self.assertIn("/sprites/vehicles_meta.json", transit_src)
        self.assertIn("/sprites/vehicles_sheet.png", transit_src)


if __name__ == "__main__":
    unittest.main()
