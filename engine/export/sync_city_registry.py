"""Generate and validate web/cities.json and worker/cities_manifest.json from projects/cities.yaml.

Keeps per-city metadata, bounding boxes (from projects/<city>/*.yaml), flagship landmark IDs
(from landmarks.json), and live-feed configs synchronized across the browser viewer, local
Python proxy (web/live_feeds.py), and Cloudflare Worker (worker/index.js).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.io_utils import atomic_write_json

DEFAULT_REGISTRY = REPO_ROOT / "projects" / "cities.yaml"
DEFAULT_WEB_OUT = REPO_ROOT / "web" / "cities.json"
DEFAULT_WORKER_OUT = REPO_ROOT / "worker" / "cities_manifest.json"

CITY_ID_RE = re.compile(r"^[a-z0-9-]{1,32}$")
VALID_STATUSES = {"ready", "coming_soon"}


def _validate_pair(val: Any, label: str) -> list[float]:
    if not isinstance(val, (list, tuple)) or len(val) != 2:
        raise ValueError(f"{label} must be a 2-element [lat, lon] list, got {val!r}")
    out = [float(val[0]), float(val[1])]
    return out


def _validate_bbox(val: Any, label: str) -> list[float]:
    if not isinstance(val, (list, tuple)) or len(val) != 4:
        raise ValueError(f"{label} must be [south, west, north, east], got {val!r}")
    south, west, north, east = (float(val[0]), float(val[1]), float(val[2]), float(val[3]))
    if not (south < north and west < east):
        raise ValueError(f"{label} invalid bounds ordering (expected south<north, west<east): {val!r}")
    return [south, west, north, east]


def _resolve_repo_path(raw: str, repo_root: Path) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (repo_root / p)


def _load_bbox_from_project_config(cfg_path: Path) -> list[float]:
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Project config not found: {cfg_path}")
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    b = data.get("bbox")
    if not isinstance(b, dict):
        raise ValueError(f"Project config missing 'bbox' mapping: {cfg_path}")
    return _validate_bbox(
        [b["south"], b["west"], b["north"], b["east"]],
        f"{cfg_path.name}:bbox",
    )


def _load_flagships_from_landmarks(lm_path: Path) -> list[str]:
    if not lm_path.is_file():
        raise FileNotFoundError(f"Landmarks file not found: {lm_path}")
    data = json.loads(lm_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected list in landmarks file: {lm_path}")
    out: list[str] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict) or not item.get("flagship"):
            continue
        lid = str(item.get("id") or "").strip()
        if lid and lid not in seen:
            seen.add(lid)
            out.append(lid)
    return out


def build_city_manifests(
    registry_path: Path = DEFAULT_REGISTRY,
    repo_root: Path = REPO_ROOT,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load projects/cities.yaml and return (web_cities_json, worker_manifest_json)."""
    if not registry_path.is_file():
        raise FileNotFoundError(f"City registry not found: {registry_path}")

    reg = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
    if not isinstance(reg, dict):
        raise ValueError(f"City registry must be a YAML mapping: {registry_path}")

    brand = str(reg.get("brand") or "Mini Cities").strip()
    default_city = str(reg.get("default_city") or "").strip()
    site_origin = str(reg.get("site_origin") or "https://minicities.net").strip().rstrip("/")
    tiles_origin = str(reg.get("tiles_origin") or "https://tiles.minicities.net").strip().rstrip("/")
    nws_user_agent = str(
        reg.get("nws_user_agent") or "MiniCitiesMap/1.0 (https://minicities.net; dawisco@proton.me)"
    ).strip()

    recent_updates: list[dict[str, str]] = []
    raw_updates = reg.get("recent_updates")
    if raw_updates is not None:
        if not isinstance(raw_updates, list):
            raise ValueError(f"recent_updates must be a list in {registry_path}")
        for idx, u in enumerate(raw_updates):
            if not isinstance(u, dict):
                raise ValueError(f"recent_updates[{idx}] must be a mapping")
            u_date = str(u.get("date") or "").strip()
            u_title = str(u.get("title") or "").strip()
            u_summary = str(u.get("summary") or "").strip()
            if not (u_date and u_title and u_summary):
                raise ValueError(f"recent_updates[{idx}] must define non-empty date, title, and summary")
            recent_updates.append({"date": u_date, "title": u_title, "summary": u_summary})

    raw_cities = reg.get("cities")
    if not isinstance(raw_cities, list) or not raw_cities:
        raise ValueError(f"City registry must contain a non-empty 'cities' list: {registry_path}")

    web_cities_list: list[dict[str, Any]] = []
    worker_cities_map: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()

    for idx, entry in enumerate(raw_cities):
        if not isinstance(entry, dict):
            raise ValueError(f"cities[{idx}] must be a mapping")
        cid = str(entry.get("id") or "").strip()
        if not CITY_ID_RE.match(cid):
            raise ValueError(f"Invalid city id {cid!r} at cities[{idx}] (must match {CITY_ID_RE.pattern})")
        if cid in seen_ids:
            raise ValueError(f"Duplicate city id {cid!r} in {registry_path}")
        seen_ids.add(cid)

        status = str(entry.get("status") or "").strip()
        if status not in VALID_STATUSES:
            raise ValueError(f"City {cid!r} has invalid status {status!r} (expected one of {sorted(VALID_STATUSES)})")

        name = str(entry.get("name") or cid.title()).strip()
        title = str(entry.get("title") or f"{brand}: {name}").strip()
        area_label = str(entry.get("area_label") or name).strip()
        about_description = str(entry.get("about_description") or "").strip()
        og_description = str(entry.get("og_description") or about_description).strip()
        og_image = str(entry.get("og_image") or f"{site_origin}/og-preview.jpg").strip()
        og_image_alt = str(entry.get("og_image_alt") or f"{title} — Interactive Isometric City Map").strip()

        center_lat_lon = _validate_pair(entry.get("center_lat_lon"), f"{cid}.center_lat_lon")
        api_center = (
            _validate_pair(entry["api_center"], f"{cid}.api_center")
            if entry.get("api_center") is not None
            else list(center_lat_lon)
        )

        # Resolve authoritative bbox (project_config overrides inline bbox if both present; assert match)
        project_cfg_raw = entry.get("project_config")
        if project_cfg_raw:
            proj_bbox = _load_bbox_from_project_config(_resolve_repo_path(str(project_cfg_raw), repo_root))
            if entry.get("bbox") is not None:
                inline_bbox = _validate_bbox(entry["bbox"], f"{cid}.bbox")
                for a, b in zip(proj_bbox, inline_bbox):
                    if abs(a - b) > 1e-6:
                        raise ValueError(
                            f"City {cid!r} inline bbox {inline_bbox} disagrees with {project_cfg_raw} bbox {proj_bbox}"
                        )
            bbox = proj_bbox
        elif entry.get("bbox") is not None:
            bbox = _validate_bbox(entry["bbox"], f"{cid}.bbox")
        else:
            raise ValueError(f"City {cid!r} must specify either 'project_config' or 'bbox'")

        # Resolve flagship landmark IDs
        if entry.get("flagship_ids") is not None:
            flagship_ids = [str(x).strip() for x in entry["flagship_ids"] if str(x).strip()]
        elif entry.get("landmarks_file"):
            flagship_ids = _load_flagships_from_landmarks(_resolve_repo_path(str(entry["landmarks_file"]), repo_root))
        else:
            flagship_ids = []

        ground_msl_m = entry.get("ground_msl_m", 0)
        aircraft_radius_nm = int(entry.get("default_aircraft_radius_nm", 15))

        raw_transit = entry.get("transit")
        web_transit: dict[str, Any] | None = None
        worker_transit: dict[str, Any] | None = None

        if isinstance(raw_transit, dict):
            static_file = str(raw_transit.get("static_file") or "transit_static.json").strip().lstrip("/")
            enabled = bool(raw_transit.get("enabled", True))
            web_transit = {
                "enabled": enabled,
                "agency": str(raw_transit.get("agency") or "Transit").strip(),
                "summaryLabel": str(raw_transit.get("summary_label") or "Live transit").strip(),
                "busLabel": str(raw_transit.get("bus_label") or "Bus").strip(),
                "routePrefix": str(raw_transit.get("route_prefix") or "Route").strip(),
                "railLabel": str(raw_transit.get("rail_label") or "Rail").strip(),
                "streetcarLabel": str(raw_transit.get("streetcar_label") or "Streetcar").strip(),
                "streetcarLoopLabel": str(raw_transit.get("streetcar_loop_label") or "Loop").strip(),
                "feedLabel": str(raw_transit.get("feed_label") or "GTFS-Realtime").strip(),
                "staticFile": static_file,
                "stationAcronyms": [str(a).strip() for a in (raw_transit.get("station_acronyms") or []) if str(a).strip()],
            }
            if raw_transit.get("vehicles_url"):
                static_path = str(raw_transit.get("static_path") or f"{cid}/{static_file}").strip().lstrip("/")
                rail_raw = raw_transit.get("rail")
                worker_rail: dict[str, Any] | None = None
                if isinstance(rail_raw, dict) and rail_raw.get("url"):
                    gps_box_raw = rail_raw.get("gps_box")
                    worker_rail = {
                        "url": str(rail_raw["url"]).strip(),
                        "apiKeyEnv": str(rail_raw.get("api_key_env") or "").strip(),
                    }
                    if isinstance(gps_box_raw, (list, tuple)) and len(gps_box_raw) == 4:
                        worker_rail["gpsBox"] = [float(x) for x in gps_box_raw]
                worker_transit = {
                    "provider": str(raw_transit.get("provider") or "gtfs-rt").strip(),
                    "sourceLabel": str(raw_transit.get("source_label") or "GTFS-RT").strip(),
                    "staticPath": static_path,
                    "vehiclesUrl": str(raw_transit["vehicles_url"]).strip(),
                    "tripUpdatesUrl": str(raw_transit.get("trip_updates_url") or "").strip() or None,
                    "rail": worker_rail,
                }
        elif raw_transit is not None:
            raise ValueError(f"City {cid!r} transit must be a mapping or null, got {type(raw_transit).__name__}")

        raw_live_feeds = entry.get("live_feeds_label")
        if raw_live_feeds is not None and str(raw_live_feeds).strip():
            live_feeds_label = str(raw_live_feeds).strip()
        elif web_transit and web_transit.get("enabled"):
            live_feeds_label = f"{web_transit['feedLabel']} · NOAA / NWS Weather"
        else:
            live_feeds_label = "NOAA / NWS Weather"

        web_city: dict[str, Any] = {
            "id": cid,
            "name": name,
            "title": title,
            "areaLabel": area_label,
            "aboutDescription": about_description,
            "ogDescription": og_description,
            "ogImage": og_image,
            "ogImageAlt": og_image_alt,
            "liveFeedsLabel": live_feeds_label,
            "flagshipIds": flagship_ids,
            "status": status,
        }
        if entry.get("base_url"):
            web_city["baseUrl"] = str(entry["base_url"]).strip()
        if entry.get("prod_base_url"):
            web_city["prodBaseUrl"] = str(entry["prod_base_url"]).strip()
        web_city["centerLatLon"] = center_lat_lon
        web_city["groundMslM"] = ground_msl_m
        web_city["transit"] = web_transit
        if entry.get("badge"):
            web_city["badge"] = str(entry["badge"]).strip()
        web_cities_list.append(web_city)

        worker_cities_map[cid] = {
            "id": cid,
            "name": name,
            "title": title,
            "areaLabel": area_label,
            "aboutDescription": about_description,
            "ogDescription": og_description,
            "ogImage": og_image,
            "ogImageAlt": og_image_alt,
            "liveFeedsLabel": live_feeds_label,
            "status": status,
            "center": api_center,
            "bbox": bbox,
            "defaultAircraftRadiusNm": aircraft_radius_nm,
            "transit": worker_transit,
        }

    if not default_city or default_city not in seen_ids:
        raise ValueError(f"default_city {default_city!r} not found in cities list {sorted(seen_ids)}")

    web_payload = {
        "brand": brand,
        "defaultCity": default_city,
        "recentUpdates": recent_updates,
        "cities": web_cities_list,
    }
    worker_payload = {
        "version": 1,
        "brand": brand,
        "defaultCity": default_city,
        "siteOrigin": site_origin,
        "tilesOrigin": tiles_origin,
        "nwsUserAgent": nws_user_agent,
        "cities": worker_cities_map,
    }
    return web_payload, worker_payload


def _canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2) + "\n"


def _check_file(path: Path, expected_payload: dict[str, Any]) -> tuple[bool, str]:
    if not path.is_file():
        return False, f"missing file: {path}"
    try:
        actual = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"invalid JSON in {path}: {exc}"
    if actual != expected_payload:
        return False, f"out of sync with registry: {path}"
    return True, f"ok: {path}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync web/cities.json and worker/cities_manifest.json from projects/cities.yaml"
    )
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY, help="Path to cities.yaml")
    parser.add_argument("--web-out", type=Path, default=DEFAULT_WEB_OUT, help="Output path for web/cities.json")
    parser.add_argument(
        "--worker-out",
        type=Path,
        default=DEFAULT_WORKER_OUT,
        help="Output path for worker/cities_manifest.json",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing output files match registry without modifying them",
    )
    args = parser.parse_args()

    repo_root = args.registry.resolve().parents[1] if args.registry.parent.name == "projects" else REPO_ROOT
    web_payload, worker_payload = build_city_manifests(args.registry, repo_root=repo_root)

    if args.check:
        ok = True
        for out_path, payload in ((args.web_out, web_payload), (args.worker_out, worker_payload)):
            matched, msg = _check_file(out_path, payload)
            print(msg)
            if not matched:
                ok = False
        if not ok:
            print("City registry check FAILED. Run engine/export/sync_city_registry.py to regenerate.", file=sys.stderr)
            return 1
        print("City registry check PASSED.")
        return 0

    args.web_out.parent.mkdir(parents=True, exist_ok=True)
    args.worker_out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.web_out, web_payload, compact=False)
    atomic_write_json(args.worker_out, worker_payload, compact=False)
    print(f"Wrote {args.web_out} ({len(web_payload['cities'])} cities)")
    print(f"Wrote {args.worker_out} ({len(worker_payload['cities'])} cities)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
