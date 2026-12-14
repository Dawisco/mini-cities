"""Build static MARTA GTFS route & Downtown rail corridor lookup JSON for Tiny World.

Downloads MARTA's official static GTFS archive (google_transit.zip), extracts
route_id -> public route_short_name/long_name/color/mode mappings, and anchors
Downtown Atlanta heavy-rail corridor stations (with underground segment flags)
into web/data/marta_routes.json.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

GTFS_URL = "https://www.itsmarta.com/google_transit_feed/google_transit.zip"
REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_PATH = REPO_ROOT / "web" / "data" / "marta_routes.json"

LINE_COLORS = {
    "RED": "#CE242B",
    "GOLD": "#D4A723",
    "BLUE": "#0075B2",
    "GREEN": "#009D4B",
}

CORRIDOR_DEFS = {
    "ns": {
        "lines": ["RED", "GOLD"],
        "forward_dir": "S",
        "reverse_dir": "N",
        "segment_underground": [True, True, True, True, False],
        "stations": [
            {
                "name": "NORTH AVENUE STATION",
                "aliases": ["NORTH AVENUE", "NORTH AVE STATION"],
                "underground": True,
                "stop_patterns": ["NORTH AVENUE STATION"],
            },
            {
                "name": "CIVIC CENTER STATION",
                "aliases": ["CIVIC CENTER"],
                "underground": False,
                "stop_patterns": ["CIVIC CENTER STATION"],
            },
            {
                "name": "PEACHTREE CENTER STATION",
                "aliases": ["PEACHTREE CENTER"],
                "underground": True,
                "stop_patterns": ["PEACHTREE CENTER STATION"],
            },
            {
                "name": "FIVE POINTS STATION",
                "aliases": ["FIVE POINTS"],
                "underground": True,
                "stop_patterns": ["FIVE POINTS STATION"],
            },
            {
                "name": "GARNETT STATION",
                "aliases": ["GARNETT"],
                "underground": False,
                "stop_patterns": ["GARNETT STATION"],
            },
            {
                "name": "WEST END STATION",
                "aliases": ["WEST END"],
                "underground": False,
                "stop_patterns": ["WEST END STATION"],
            },
        ],
    },
    "ew": {
        "lines": ["BLUE", "GREEN"],
        "forward_dir": "E",
        "reverse_dir": "W",
        "segment_underground": [True, True, True, False, False],
        "stations": [
            {
                "name": "ASHBY STATION",
                "aliases": ["ASHBY"],
                "underground": True,
                "stop_patterns": ["ASHBY STATION"],
            },
            {
                "name": "VINE CITY STATION",
                "aliases": ["VINE CITY"],
                "underground": True,
                "stop_patterns": ["VINE CITY STATION"],
            },
            {
                "name": "OMNI DOME STATION",
                "aliases": [
                    "GWCC/CNN CENTER STATION",
                    "SEC DISTRICT STATION",
                    "OMNI DOME STATION",
                    "GWCC STATION",
                    "DOME/GWCC/PHILIPS ARENA/CNN CENTER STATION",
                    "GWCC / CNN CENTER",
                ],
                "underground": True,
                "stop_patterns": [
                    "SEC DISTRICT STATION",
                    "GWCC",
                    "OMNI",
                    "CNN CENTER",
                ],
            },
            {
                "name": "FIVE POINTS STATION",
                "aliases": ["FIVE POINTS"],
                "underground": True,
                "stop_patterns": ["FIVE POINTS STATION"],
            },
            {
                "name": "GEORGIA STATE STATION",
                "aliases": ["GEORGIA STATE"],
                "underground": False,
                "stop_patterns": ["GEORGIA STATE STATION"],
            },
            {
                "name": "KING MEMORIAL STATION",
                "aliases": ["KING MEMORIAL"],
                "underground": False,
                "stop_patterns": ["KING MEMORIAL STATION"],
            },
        ],
    },
}


def _norm_hex(raw: str | None, fallback: str = "#38BDF8") -> str:
    val = (raw or "").strip().lstrip("#").upper()
    if len(val) == 6 and all(c in "0123456789ABCDEF" for c in val):
        return f"#{val}"
    return fallback


def _download_gtfs_zip() -> bytes:
    req = Request(
        GTFS_URL,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        },
        method="GET",
    )
    with urlopen(req, timeout=25) as resp:
        return resp.read()


def _find_station_coords(stops_rows: list[dict[str, str]], patterns: list[str]) -> tuple[float, float]:
    lats: list[float] = []
    lons: list[float] = []
    for pat in patterns:
        p_up = pat.upper()
        for row in stops_rows:
            name = (row.get("stop_name") or "").upper()
            if p_up in name:
                try:
                    lat = float(row["stop_lat"])
                    lon = float(row["stop_lon"])
                except (KeyError, TypeError, ValueError):
                    continue
                if 33.6 <= lat <= 33.9 and -84.6 <= lon <= -84.2:
                    lats.append(lat)
                    lons.append(lon)
        if lats:
            break
    if not lats:
        raise RuntimeError(f"Could not locate GTFS stop coordinates for patterns: {patterns}")
    return round(sum(lats) / len(lats), 6), round(sum(lons) / len(lons), 6)


def build_lookup() -> dict:
    raw_zip = _download_gtfs_zip()
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        route_rows = list(csv.DictReader(io.TextIOWrapper(zf.open("routes.txt"), encoding="utf-8-sig")))
        stop_rows = list(csv.DictReader(io.TextIOWrapper(zf.open("stops.txt"), encoding="utf-8-sig")))

    routes_out: dict[str, dict[str, str]] = {}
    for row in route_rows:
        rid = (row.get("route_id") or "").strip()
        if not rid:
            continue
        rtype = (row.get("route_type") or "3").strip()
        raw_short = (row.get("route_short_name") or "").strip()
        raw_long = (row.get("route_long_name") or "").strip()
        if rtype == "0" or raw_short.upper() == "ATLSC" or "streetcar" in raw_long.lower():
            mode = "streetcar"
            short_name = "SC" if raw_short.upper() in ("", "ATLSC") else raw_short
            color = "#F59E0B"
        elif rtype == "1":
            mode = "rail"
            short_name = raw_short.upper() or raw_long.upper()
            color = LINE_COLORS.get(short_name, _norm_hex(row.get("route_color"), "#38BDF8"))
        else:
            mode = "bus"
            short_name = raw_short or rid
            color = _norm_hex(row.get("route_color"), "#38BDF8")

        routes_out[rid] = {
            "short_name": short_name,
            "long_name": raw_long or short_name,
            "mode": mode,
            "color": color,
        }

    rail_corridors: dict[str, dict] = {}
    for cid, cdef in CORRIDOR_DEFS.items():
        stations_out = []
        for sdef in cdef["stations"]:
            lat, lon = _find_station_coords(stop_rows, sdef["stop_patterns"])
            stations_out.append(
                {
                    "name": sdef["name"],
                    "aliases": sdef["aliases"],
                    "lat": lat,
                    "lon": lon,
                    "underground": bool(sdef["underground"]),
                }
            )
        rail_corridors[cid] = {
            "lines": cdef["lines"],
            "forward_dir": cdef["forward_dir"],
            "reverse_dir": cdef["reverse_dir"],
            "segment_underground": cdef["segment_underground"],
            "stations": stations_out,
        }

    return {
        "source": "MARTA Static GTFS",
        "line_colors": LINE_COLORS,
        "routes": routes_out,
        "rail_corridors": rail_corridors,
    }


def main() -> None:
    payload = build_lookup()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    n_routes = len(payload["routes"])
    n_stations = sum(len(c["stations"]) for c in payload["rail_corridors"].values())
    print(f"Wrote {OUT_PATH} ({OUT_PATH.stat().st_size} bytes): {n_routes} routes, {n_stations} corridor anchors")


if __name__ == "__main__":
    main()
