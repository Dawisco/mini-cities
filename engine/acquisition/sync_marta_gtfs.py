"""Download and compile MARTA's official static GTFS feed into compact web JSON.

Produces:
  - output/tiles/<city_id>/transit_static.json : combined route metadata, stop_id -> name
                                                 lookup, full-metro MARTA rail corridors
                                                 (RED, GOLD, BLUE, GREEN), and simplified
                                                 polylines for live route highlighting in
                                                 web/transit.js and server rail snapping.

Zero third-party dependencies (Python stdlib only).
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import re
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GTFS_URL = "https://itsmarta.com/google_transit_feed/google_transit.zip"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from engine.io_utils import (
    atomic_write_json,
    get_provenance_versions,
    stream_download,
    write_cache_manifest,
)
DEFAULT_CACHE_ZIP = PROJECT_ROOT / "data" / "original" / "marta_gtfs" / "google_transit.zip"
DEFAULT_OUT_DIR = PROJECT_ROOT / "output" / "tiles"

LINE_COLORS = {
    "RED": "#CE242B",
    "GOLD": "#D4A723",
    "BLUE": "#0075B2",
    "GREEN": "#009D4B",
}

# Full MARTA Rail station catalog (canonical name, aliases returned by MARTA Rail API,
# fallback lat/lon if not matched in stops.txt, and underground station flag).
RAIL_STATIONS: dict[str, dict[str, Any]] = {
    "NORTH SPRINGS STATION": {"aliases": ["NORTH SPRINGS"], "lat": 33.945225, "lon": -84.357263, "underground": False},
    "SANDY SPRINGS STATION": {"aliases": ["SANDY SPRINGS"], "lat": 33.932104, "lon": -84.351352, "underground": True},
    "DUNWOODY STATION": {"aliases": ["DUNWOODY"], "lat": 33.921200, "lon": -84.344400, "underground": False},
    "MEDICAL CENTER STATION": {"aliases": ["MEDICAL CENTER"], "lat": 33.910626, "lon": -84.351375, "underground": False},
    "BUCKHEAD STATION": {"aliases": ["BUCKHEAD"], "lat": 33.847874, "lon": -84.367296, "underground": False},
    "DORAVILLE STATION": {"aliases": ["DORAVILLE"], "lat": 33.902688, "lon": -84.280251, "underground": False},
    "CHAMBLEE STATION": {"aliases": ["CHAMBLEE"], "lat": 33.887970, "lon": -84.304680, "underground": False},
    "BROOKHAVEN STATION": {"aliases": ["BROOKHAVEN", "BROOKHAVEN/OGLETHORPE STATION", "BROOKHAVEN - OGLETHORPE STATION"], "lat": 33.859928, "lon": -84.339220, "underground": False},
    "LENOX STATION": {"aliases": ["LENOX"], "lat": 33.845137, "lon": -84.357854, "underground": False},
    "LINDBERGH STATION": {"aliases": ["LINDBERGH", "LINDBERGH CENTER STATION"], "lat": 33.823698, "lon": -84.369248, "underground": False},
    "ARTS CENTER STATION": {"aliases": ["ARTS CENTER"], "lat": 33.789283, "lon": -84.387125, "underground": True},
    "MIDTOWN STATION": {"aliases": ["MIDTOWN"], "lat": 33.780737, "lon": -84.386657, "underground": True},
    "NORTH AVENUE STATION": {"aliases": ["NORTH AVENUE", "NORTH AVE STATION"], "lat": 33.771607, "lon": -84.387231, "underground": True},
    "CIVIC CENTER STATION": {"aliases": ["CIVIC CENTER"], "lat": 33.765681, "lon": -84.387342, "underground": False},
    "PEACHTREE CENTER STATION": {"aliases": ["PEACHTREE CENTER"], "lat": 33.758505, "lon": -84.387580, "underground": True},
    "FIVE POINTS STATION": {"aliases": ["FIVE POINTS"], "lat": 33.754018, "lon": -84.391807, "underground": True},
    "GARNETT STATION": {"aliases": ["GARNETT"], "lat": 33.748726, "lon": -84.395725, "underground": False},
    "WEST END STATION": {"aliases": ["WEST END"], "lat": 33.736133, "lon": -84.413546, "underground": False},
    "OAKLAND CITY STATION": {"aliases": ["OAKLAND CITY"], "lat": 33.717264, "lon": -84.425279, "underground": False},
    "LAKEWOOD STATION": {"aliases": ["LAKEWOOD", "LAKEWOOD/FT MCPHERSON STATION", "LAKEWOOD / FT. MCPHERSON STATION"], "lat": 33.700649, "lon": -84.429541, "underground": False},
    "EAST POINT STATION": {"aliases": ["EAST POINT"], "lat": 33.677423, "lon": -84.440595, "underground": False},
    "COLLEGE PARK STATION": {"aliases": ["COLLEGE PARK"], "lat": 33.651381, "lon": -84.447016, "underground": False},
    "AIRPORT STATION": {"aliases": ["AIRPORT"], "lat": 33.640758, "lon": -84.446198, "underground": False},
    "HAMILTON E HOLMES STATION": {"aliases": ["H.E. HOLMES STATION", "H E HOLMES STATION", "HAMILTON E. HOLMES STATION"], "lat": 33.754553, "lon": -84.469302, "underground": False},
    "WEST LAKE STATION": {"aliases": ["WEST LAKE"], "lat": 33.753328, "lon": -84.445329, "underground": False},
    "BANKHEAD STATION": {"aliases": ["BANKHEAD"], "lat": 33.772979, "lon": -84.428537, "underground": False},
    "ASHBY STATION": {"aliases": ["ASHBY"], "lat": 33.756385, "lon": -84.417382, "underground": True},
    "VINE CITY STATION": {"aliases": ["VINE CITY"], "lat": 33.756599, "lon": -84.403974, "underground": True},
    "OMNI DOME STATION": {
        "aliases": [
            "GWCC/CNN CENTER STATION",
            "SEC DISTRICT STATION",
            "GWCC STATION",
            "DOME/GWCC/PHILIPS ARENA/CNN CENTER STATION",
            "GWCC / CNN CENTER",
            "GWCC/CNN CENTER",
        ],
        "lat": 33.756182,
        "lon": -84.397252,
        "underground": True,
    },
    "GEORGIA STATE STATION": {"aliases": ["GEORGIA STATE"], "lat": 33.750069, "lon": -84.385919, "underground": False},
    "KING MEMORIAL STATION": {"aliases": ["KING MEMORIAL"], "lat": 33.750017, "lon": -84.375698, "underground": False},
    "INMAN PARK STATION": {"aliases": ["INMAN PARK", "INMAN PARK/REYNOLDSTOWN STATION", "INMAN PARK - REYNOLDSTOWN STATION"], "lat": 33.757317, "lon": -84.352620, "underground": False},
    "EDGEWOOD CANDLER PARK STATION": {"aliases": ["EDGEWOOD/CANDLER PARK STATION", "EDGEWOOD - CANDLER PARK STATION", "CANDLER PARK STATION"], "lat": 33.761812, "lon": -84.340064, "underground": False},
    "EAST LAKE STATION": {"aliases": ["EAST LAKE"], "lat": 33.765062, "lon": -84.312611, "underground": False},
    "DECATUR STATION": {"aliases": ["DECATUR"], "lat": 33.774455, "lon": -84.297131, "underground": True},
    "AVONDALE STATION": {"aliases": ["AVONDALE"], "lat": 33.775330, "lon": -84.280715, "underground": False},
    "KENSINGTON STATION": {"aliases": ["KENSINGTON"], "lat": 33.772093, "lon": -84.252217, "underground": False},
    "INDIAN CREEK STATION": {"aliases": ["INDIAN CREEK"], "lat": 33.769212, "lon": -84.229255, "underground": False},
}

# Ordered corridors (forward_dir -> increasing index, reverse_dir -> decreasing index).
CORRIDOR_DEFS: dict[str, dict[str, Any]] = {
    "red": {
        "lines": ["RED"],
        "forward_dir": "S",
        "reverse_dir": "N",
        "stations": [
            "NORTH SPRINGS STATION",
            "SANDY SPRINGS STATION",
            "DUNWOODY STATION",
            "MEDICAL CENTER STATION",
            "BUCKHEAD STATION",
            "LINDBERGH STATION",
            "ARTS CENTER STATION",
            "MIDTOWN STATION",
            "NORTH AVENUE STATION",
            "CIVIC CENTER STATION",
            "PEACHTREE CENTER STATION",
            "FIVE POINTS STATION",
            "GARNETT STATION",
            "WEST END STATION",
            "OAKLAND CITY STATION",
            "LAKEWOOD STATION",
            "EAST POINT STATION",
            "COLLEGE PARK STATION",
            "AIRPORT STATION",
        ],
        "segment_underground": [
            False, True, False, False, False, False,
            True, True, True, True, True, True,
            False, False, False, False, False, False,
        ],
    },
    "gold": {
        "lines": ["GOLD"],
        "forward_dir": "S",
        "reverse_dir": "N",
        "stations": [
            "DORAVILLE STATION",
            "CHAMBLEE STATION",
            "BROOKHAVEN STATION",
            "LENOX STATION",
            "LINDBERGH STATION",
            "ARTS CENTER STATION",
            "MIDTOWN STATION",
            "NORTH AVENUE STATION",
            "CIVIC CENTER STATION",
            "PEACHTREE CENTER STATION",
            "FIVE POINTS STATION",
            "GARNETT STATION",
            "WEST END STATION",
            "OAKLAND CITY STATION",
            "LAKEWOOD STATION",
            "EAST POINT STATION",
            "COLLEGE PARK STATION",
            "AIRPORT STATION",
        ],
        "segment_underground": [
            False, False, False, False, False,
            True, True, True, True, True, True,
            False, False, False, False, False, False,
        ],
    },
    "blue": {
        "lines": ["BLUE"],
        "forward_dir": "E",
        "reverse_dir": "W",
        "stations": [
            "HAMILTON E HOLMES STATION",
            "WEST LAKE STATION",
            "ASHBY STATION",
            "VINE CITY STATION",
            "OMNI DOME STATION",
            "FIVE POINTS STATION",
            "GEORGIA STATE STATION",
            "KING MEMORIAL STATION",
            "INMAN PARK STATION",
            "EDGEWOOD CANDLER PARK STATION",
            "EAST LAKE STATION",
            "DECATUR STATION",
            "AVONDALE STATION",
            "KENSINGTON STATION",
            "INDIAN CREEK STATION",
        ],
        "segment_underground": [
            False, False, True, True, True,
            False, False, False, False, False, True, True, False, False,
        ],
    },
    "green": {
        "lines": ["GREEN"],
        "forward_dir": "E",
        "reverse_dir": "W",
        "stations": [
            "BANKHEAD STATION",
            "ASHBY STATION",
            "VINE CITY STATION",
            "OMNI DOME STATION",
            "FIVE POINTS STATION",
            "GEORGIA STATE STATION",
            "KING MEMORIAL STATION",
            "INMAN PARK STATION",
            "EDGEWOOD CANDLER PARK STATION",
        ],
        "segment_underground": [
            False, True, True, True,
            False, False, False, False,
        ],
    },
}

_UPPER_TOKENS = {"SW", "NW", "NE", "SE", "N", "S", "E", "W", "US", "GA", "MLK", "MARTA", "GWCC", "CNN", "ATL", "II", "III", "SR"}


def _clean_stop_name(raw: str) -> str:
    txt = re.sub(r"\s+", " ", (raw or "").strip())
    if not txt:
        return ""
    if txt.isupper():
        parts = []
        for token in txt.split(" "):
            bare = token.strip(".,/()-")
            if bare in _UPPER_TOKENS or re.match(r"^I-\d+$", bare):
                parts.append(token)
            else:
                parts.append(token.capitalize())
        txt = " ".join(parts)
    txt = txt.replace("@", " @ ")
    return re.sub(r"\s+", " ", txt).strip()


def _pt_seg_dist_sq(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx = bx - ax
    dy = by - ay
    if dx == 0.0 and dy == 0.0:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    cx = ax + t * dx
    cy = ay + t * dy
    return (px - cx) ** 2 + (py - cy) ** 2


def _simplify_rdp(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    tol_sq = tol * tol
    keep = [False] * len(pts)
    keep[0] = True
    keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i0, i1 = stack.pop()
        ax, ay = pts[i0]
        bx, by = pts[i1]
        best_d = -1.0
        best_idx = -1
        for idx in range(i0 + 1, i1):
            px, py = pts[idx]
            d = _pt_seg_dist_sq(px, py, ax, ay, bx, by)
            if d > best_d:
                best_d = d
                best_idx = idx
        if best_d > tol_sq and best_idx != -1:
            keep[best_idx] = True
            stack.append((i0, best_idx))
            stack.append((best_idx, i1))
    return [pts[i] for i, flag in enumerate(keep) if flag]


def _validate_zip(p: Path) -> None:
    with zipfile.ZipFile(p, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupt ZIP entry: {bad}")


def _download_gtfs(dest: Path, refresh: bool) -> Path:
    if dest.exists() and not refresh:
        try:
            _validate_zip(dest)
            return dest
        except Exception:
            dest.unlink(missing_ok=True)
    http_meta: dict[str, Any] = {}
    _, sha256_hex = stream_download(
        GTFS_URL,
        dest,
        headers={"User-Agent": "MiniCitiesMap/1.0 (GTFS sync)"},
        timeout=(15.0, 45.0),
        min_bytes=1024,
        validator=_validate_zip,
        meta_out=http_meta,
    )
    manifest: dict[str, Any] = {
        "url": GTFS_URL,
        "sha256": sha256_hex,
        "size_bytes": dest.stat().st_size,
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "package_versions": get_provenance_versions(("requests",)),
    }
    for k in ("http_etag", "http_last_modified", "http_content_type"):
        if http_meta.get(k):
            manifest[k] = http_meta[k]
    write_cache_manifest(dest, manifest)
    return dest


def _read_csv_from_zip(zf: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    with zf.open(name) as fh:
        text = io.TextIOWrapper(fh, encoding="utf-8-sig", newline="")
        return list(csv.DictReader(text))


def build_marta_data(zip_path: Path, tol_deg: float = 0.00018) -> tuple[dict[str, Any], dict[str, Any]]:
    with zipfile.ZipFile(zip_path, "r") as zf:
        routes_rows = _read_csv_from_zip(zf, "routes.txt")
        stops_rows = _read_csv_from_zip(zf, "stops.txt")
        trips_rows = _read_csv_from_zip(zf, "trips.txt")
        shapes_rows = _read_csv_from_zip(zf, "shapes.txt")

    routes_out: dict[str, dict[str, str]] = {}
    rail_route_ids: dict[str, str] = {}
    for row in routes_rows:
        rid = (row.get("route_id") or "").strip()
        if not rid:
            continue
        short_name = (row.get("route_short_name") or "").strip()
        long_name = (row.get("route_long_name") or "").strip()
        rtype = (row.get("route_type") or "3").strip()
        raw_color = (row.get("route_color") or "").strip().lstrip("#")

        hint = f"{short_name} {long_name}".lower()
        if rtype == "1" or short_name.upper() in LINE_COLORS:
            mode = "rail"
            line_up = short_name.upper() if short_name.upper() in LINE_COLORS else long_name.upper()
            if line_up in LINE_COLORS:
                rail_route_ids[line_up] = rid
        elif rtype == "0" or "streetcar" in hint or short_name.upper() == "SC":
            mode = "streetcar"
        else:
            mode = "bus"

        if re.fullmatch(r"[0-9A-Fa-f]{6}", raw_color):
            color = f"#{raw_color.upper()}"
        elif mode == "rail" and short_name.upper() in LINE_COLORS:
            color = LINE_COLORS[short_name.upper()]
        elif mode == "streetcar":
            color = "#F59E0B"
        else:
            color = "#38BDF8"

        routes_out[rid] = {
            "short_name": short_name or rid,
            "long_name": long_name,
            "mode": mode,
            "color": color,
        }

    stops_out: dict[str, str] = {}
    station_coords_from_gtfs: dict[str, tuple[float, float]] = {}
    for row in stops_rows:
        sid = (row.get("stop_id") or "").strip()
        sname = (row.get("stop_name") or "").strip()
        if not sid or not sname:
            continue
        stops_out[sid] = _clean_stop_name(sname)
        up = sname.upper().strip()
        if "STATION" in up:
            try:
                lat = float(row.get("stop_lat") or "")
                lon = float(row.get("stop_lon") or "")
                if math.isfinite(lat) and math.isfinite(lon):
                    station_coords_from_gtfs.setdefault(up, (lat, lon))
            except ValueError:
                pass

    # Build full-metro rail corridors with GTFS-verified coordinates when available.
    corridors_out: dict[str, dict[str, Any]] = {}
    for cname, cdef in CORRIDOR_DEFS.items():
        st_list: list[dict[str, Any]] = []
        for st_name in cdef["stations"]:
            meta = RAIL_STATIONS[st_name]
            lat, lon = meta["lat"], meta["lon"]
            for candidate in [st_name] + list(meta["aliases"]):
                if candidate.upper() in station_coords_from_gtfs:
                    lat, lon = station_coords_from_gtfs[candidate.upper()]
                    break
            st_list.append(
                {
                    "name": st_name,
                    "aliases": list(meta["aliases"]),
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "underground": bool(meta["underground"]),
                }
            )
        corridors_out[cname] = {
            "lines": list(cdef["lines"]),
            "forward_dir": cdef["forward_dir"],
            "reverse_dir": cdef["reverse_dir"],
            "segment_underground": list(cdef["segment_underground"]),
            "stations": st_list,
        }

    # Pick the most common shape_id per (route_id, direction_id)
    shape_counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for row in trips_rows:
        rid = (row.get("route_id") or "").strip()
        shid = (row.get("shape_id") or "").strip()
        dir_id = (row.get("direction_id") or "0").strip()
        if rid and shid:
            shape_counts[(rid, dir_id)][shid] += 1

    selected_shapes_by_route: dict[str, list[str]] = defaultdict(list)
    needed_shape_ids: set[str] = set()
    for (rid, _dir_id), counter in shape_counts.items():
        top_shape = counter.most_common(1)[0][0]
        if top_shape not in selected_shapes_by_route[rid]:
            selected_shapes_by_route[rid].append(top_shape)
            needed_shape_ids.add(top_shape)

    raw_shapes: dict[str, list[tuple[int, float, float]]] = defaultdict(list)
    for row in shapes_rows:
        shid = (row.get("shape_id") or "").strip()
        if shid not in needed_shape_ids:
            continue
        try:
            seq = int(row.get("shape_pt_sequence") or "0")
            lat = float(row.get("shape_pt_lat") or "")
            lon = float(row.get("shape_pt_lon") or "")
        except ValueError:
            continue
        raw_shapes[shid].append((seq, lat, lon))

    rail_shape_ids: set[str] = set()
    for line_name, rid in rail_route_ids.items():
        for s in selected_shapes_by_route.get(rid, []):
            rail_shape_ids.add(s)

    simplified_shapes: dict[str, list[list[float]]] = {}
    rail_tol = min(tol_deg, 0.00004)
    for shid, pts_seq in raw_shapes.items():
        pts_seq.sort(key=lambda item: item[0])
        pts = [(lat, lon) for _, lat, lon in pts_seq]
        use_tol = rail_tol if shid in rail_shape_ids else tol_deg
        simp = _simplify_rdp(pts, use_tol)
        simplified_shapes[shid] = [[round(lat, 6), round(lon, 6)] if shid in rail_shape_ids else [round(lat, 5), round(lon, 5)] for lat, lon in simp]

    route_shapes_out: dict[str, list[list[list[float]]]] = {}
    for rid, shids in selected_shapes_by_route.items():
        polys = [simplified_shapes[s] for s in shids if s in simplified_shapes and len(simplified_shapes[s]) >= 2]
        if polys:
            route_shapes_out[rid] = polys

    rail_shapes_out: dict[str, list[list[list[float]]]] = {}
    for line_name, rid in rail_route_ids.items():
        if rid in route_shapes_out:
            rail_shapes_out[line_name] = route_shapes_out[rid]
    # Fallback to corridor station polylines if a rail line lacks shape_id
    for cname, cdata in corridors_out.items():
        for line_name in cdata["lines"]:
            if line_name not in rail_shapes_out:
                rail_shapes_out[line_name] = [
                    [[st["lat"], st["lon"]] for st in cdata["stations"]]
                ]

    routes_payload = {
        "source": "MARTA Static GTFS",
        "line_colors": LINE_COLORS,
        "routes": routes_out,
        "stops": stops_out,
        "rail_corridors": corridors_out,
    }
    shapes_payload = {
        "source": "MARTA Static GTFS",
        "routes": route_shapes_out,
        "rail": rail_shapes_out,
    }
    return routes_payload, shapes_payload


def build_transit_static_payload(
    routes_payload: dict[str, Any],
    shapes_payload: dict[str, Any],
    city_id: str = "atlanta",
) -> dict[str, Any]:
    """Combine routes/stops/corridors and simplified shapes into one R2-ready payload."""
    return {
        "version": 1,
        "city_id": city_id,
        "source": routes_payload.get("source", "MARTA Static GTFS"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "line_colors": routes_payload["line_colors"],
        "routes": routes_payload["routes"],
        "stops": routes_payload["stops"],
        "rail_corridors": routes_payload["rail_corridors"],
        "shapes": {
            "routes": shapes_payload["routes"],
            "rail": shapes_payload["rail"],
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync MARTA static GTFS into output/tiles/<city_id>/transit_static.json"
    )
    parser.add_argument("--refresh", action="store_true", help="Force re-download of google_transit.zip")
    parser.add_argument("--zip", type=Path, default=DEFAULT_CACHE_ZIP, help="Local cache path for google_transit.zip")
    parser.add_argument("--city-id", default="atlanta", help="Target city ID under output/tiles/ (default: atlanta)")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional explicit output path (default: output/tiles/<city-id>/transit_static.json)",
    )
    parser.add_argument("--tol", type=float, default=0.00018, help="Douglas-Peucker simplification tolerance in degrees")
    args = parser.parse_args()

    zip_path = _download_gtfs(args.zip, refresh=args.refresh)
    routes_payload, shapes_payload = build_marta_data(zip_path, tol_deg=args.tol)
    static_payload = build_transit_static_payload(routes_payload, shapes_payload, city_id=args.city_id)

    out_path = args.out if args.out is not None else (DEFAULT_OUT_DIR / args.city_id / "transit_static.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(out_path, static_payload, compact=True)

    size_kb = out_path.stat().st_size / 1024.0
    print(f"Synced MARTA static GTFS from {zip_path}")
    print(
        f"  {out_path} : "
        f"{len(static_payload['routes'])} routes, "
        f"{len(static_payload['stops'])} stops, "
        f"{len(static_payload['rail_corridors'])} rail corridors, "
        f"{len(static_payload['shapes']['routes'])} route shapes, "
        f"{len(static_payload['shapes']['rail'])} rail lines "
        f"({size_kb:.1f} KB)"
    )


if __name__ == "__main__":
    main()
