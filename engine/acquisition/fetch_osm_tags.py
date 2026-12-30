"""Offline cached OpenStreetMap Overpass building-tag enricher for Mini Cities.

Fetches architectural metadata (name, building:colour, building:material,
roof:shape, roof:colour, roof:material, wikidata, historic) and named POI nodes
into local JSON caches under `data/original/osm/<project_id>/`.

During scene export, `load_cached_osm_for_bbox()` reads ONLY local cache files
so offline renders never trigger network requests.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import geopandas as gpd
from pyproj import Transformer
import requests
from shapely import points
from shapely.geometry import box

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json
from engine.sectors import (
    cell_clip_bbox_metric,
    cell_to_sector,
    filter_cells_by_mask,
    load_mask_polygon_metric,
    parse_sector_id,
    resolve_sector_config,
    sector_id_str,
)
from rendering.common.projection import get_chunk_frame

_OSM_FILE_CACHE_LOCK = threading.Lock()
_OSM_FILE_CACHE: dict[
    str,
    tuple[int, tuple[float, float, float, float] | None, list[dict[str, Any]], list[dict[str, Any]]],
] = {}

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
USER_AGENT = "MiniCitiesMap/1.0 (https://minicities.net; offline-cache)"
HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")

# Curated palette-friendly hex mappings for common OSM building:colour names
OSM_COLOR_HEX: dict[str, str] = {
    "white": "#F2F0EA",
    "offwhite": "#ECE8DF",
    "ivory": "#F0EBDD",
    "cream": "#EAE0CA",
    "beige": "#DCCCB1",
    "tan": "#CBB28D",
    "sand": "#DECBA8",
    "wheat": "#DFC99D",
    "buff": "#D8C19A",
    "yellow": "#E0BE64",
    "gold": "#D4AE54",
    "ochre": "#D19D4E",
    "orange": "#D17D4E",
    "terracotta": "#B6644B",
    "salmon": "#CD7B68",
    "pink": "#CF938C",
    "red": "#A94E43",
    "darkred": "#7E3A36",
    "brick": "#A85340",
    "maroon": "#6E3738",
    "brown": "#8C654B",
    "lightbrown": "#B18B6A",
    "darkbrown": "#5C4337",
    "bronze": "#8C7052",
    "copper": "#7E8E81",
    "gray": "#9EA3AA",
    "grey": "#9EA3AA",
    "lightgray": "#C9CBCF",
    "lightgrey": "#C9CBCF",
    "darkgray": "#666C75",
    "darkgrey": "#666C75",
    "silver": "#BCC2C8",
    "charcoal": "#4B515C",
    "black": "#3E434D",
    "blue": "#5A7FA3",
    "lightblue": "#8CAEC9",
    "darkblue": "#3A5470",
    "teal": "#4C8388",
    "green": "#5D8768",
    "lightgreen": "#8EAF8E",
    "darkgreen": "#3E6249",
    "olive": "#7E845C",
    "purple": "#736382",
}

# Map OSM building:material values to ligne_claire custom facade styles
OSM_MATERIAL_TO_STYLE: dict[str, str] = {
    "brick": "brick_industrial",
    "bricks": "brick_industrial",
    "glass": "granite_tower",
    "mirror_glass": "granite_tower",
    "curtain_wall": "granite_tower",
    "stone": "limestone_civic",
    "limestone": "limestone_civic",
    "sandstone": "limestone_civic",
    "granite": "limestone_civic",
    "marble": "limestone_civic",
    "concrete": "limestone_civic",
    "cement_block": "limestone_civic",
    "plaster": "white_modernist",
    "stucco": "white_modernist",
    "metal": "retail_glass",
    "steel": "retail_glass",
}

# Map OSM roof:colour / roof:material values to existing ligne_claire roof_styles
OSM_ROOF_STYLE_MAP: dict[str, str] = {
    "white": "white_membrane",
    "light_gray": "concrete",
    "lightgray": "concrete",
    "lightgrey": "concrete",
    "gray": "concrete",
    "grey": "concrete",
    "silver": "concrete",
    "concrete": "concrete",
    "cream": "cream",
    "beige": "cream",
    "tan": "cream",
    "sand": "cream",
    "brown": "terracotta",
    "red": "terracotta",
    "terracotta": "terracotta",
    "brick": "terracotta",
    "orange": "terracotta",
    "clay": "terracotta",
    "tile": "terracotta",
    "tiles": "terracotta",
    "roof_tiles": "terracotta",
    "slate": "slate",
    "blue": "steel_blue",
    "lightblue": "steel_blue",
    "metal": "steel_blue",
    "steel": "steel_blue",
    "zinc": "steel_blue",
    "black": "charcoal",
    "darkgray": "charcoal",
    "darkgrey": "charcoal",
    "charcoal": "charcoal",
    "tar_paper": "charcoal",
    "asphalt": "charcoal",
    "gravel": "concrete",
    "green": "copper_sage",
    "copper": "copper_sage",
    "verdigris": "copper_sage",
    "turf": "green",
    "grass": "green",
    "plants": "green",
}

OSM_ROOF_SHAPE_MAP: dict[str, str] = {
    "flat": "flat",
    "gabled": "gabled",
    "gable": "gabled",
    "hipped": "hipped",
    "hip": "hipped",
    "half-hipped": "hipped",
    "pyramidal": "pyramidal",
    "pyramid": "pyramidal",
    "dome": "dome",
    "mansard": "hipped",
    "gambrel": "gabled",
}

OSM_POI_KEYS = ("amenity", "tourism", "shop", "office", "historic", "building", "leisure")


def _normalize_osm_color(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if not s:
        return None
    m = HEX_RE.match(s)
    if m:
        hx = m.group(1).upper()
        if len(hx) == 3:
            hx = "".join(ch * 2 for ch in hx)
        return f"#{hx}"
    if s in OSM_COLOR_HEX:
        return OSM_COLOR_HEX[s]
    # Handle light/dark modifiers not explicitly listed
    for suffix, hex_val in OSM_COLOR_HEX.items():
        if s.endswith(suffix) and len(s) <= len(suffix) + 6:
            return hex_val
    return None


def _normalize_osm_material(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if not s:
        return None
    first = s.split(";")[0].strip()
    return OSM_MATERIAL_TO_STYLE.get(first)


def _normalize_osm_roof_style(roof_colour: Any, roof_material: Any) -> str | None:
    for raw in (roof_colour, roof_material):
        if raw is None:
            continue
        s = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
        if not s:
            continue
        first = s.split(";")[0].strip()
        if first in OSM_ROOF_STYLE_MAP:
            return OSM_ROOF_STYLE_MAP[first]
        # Strip non-alphanumeric for compound color names
        compact = first.replace("_", "")
        if compact in OSM_ROOF_STYLE_MAP:
            return OSM_ROOF_STYLE_MAP[compact]
    return None


def _normalize_osm_roof_shape(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lower().split(";")[0].strip()
    return OSM_ROOF_SHAPE_MAP.get(s)


def _osm_cache_dir(project_id: str) -> Path:
    return resolve_path(f"data/original/osm/{project_id}")


def _build_overpass_query(south: float, west: float, north: float, east: float) -> str:
    bb = f"{south:.6f},{west:.6f},{north:.6f},{east:.6f}"
    return (
        "[out:json][timeout:40];\n"
        "(\n"
        f'  way["building"]["name"]({bb});\n'
        f'  way["building"]["building:colour"]({bb});\n'
        f'  way["building"]["building:material"]({bb});\n'
        f'  way["building"]["roof:shape"]({bb});\n'
        f'  way["building"]["roof:colour"]({bb});\n'
        f'  way["building"]["roof:material"]({bb});\n'
        f'  way["building"]["wikidata"]({bb});\n'
        f'  way["building"]["historic"]({bb});\n'
        f'  relation["building"]["name"]({bb});\n'
        f'  relation["building"]["building:colour"]({bb});\n'
        f'  relation["building"]["building:material"]({bb});\n'
        f'  relation["building"]["roof:shape"]({bb});\n'
        f'  relation["building"]["roof:colour"]({bb});\n'
        f'  relation["building"]["roof:material"]({bb});\n'
        f'  relation["building"]["wikidata"]({bb});\n'
        f'  node["name"]["historic"]({bb});\n'
        f'  node["name"]["tourism"]({bb});\n'
        f'  node["name"]["amenity"~"^(courthouse|townhall|theatre|arts_centre|library|museum|university|college|place_of_worship|community_centre|marketplace)$"]({bb});\n'
        f'  node["name"]["building"]({bb});\n'
        ");\n"
        "out center tags;\n"
    )


def _query_overpass(query: str, timeout_s: int = 45, max_retries: int = 3) -> dict[str, Any]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    last_err: Exception | None = None
    for attempt in range(max_retries):
        endpoint = OVERPASS_ENDPOINTS[attempt % len(OVERPASS_ENDPOINTS)]
        try:
            resp = requests.post(
                endpoint,
                data={"data": query},
                headers=headers,
                timeout=timeout_s,
            )
            if resp.status_code in (429, 500, 502, 503, 504):
                wait_s = min(15.0, 2.5 * (2 ** attempt))
                print(
                    f"  [osm] {endpoint} returned HTTP {resp.status_code}; retrying in {wait_s:.1f}s...",
                    flush=True,
                )
                time.sleep(wait_s)
                last_err = RuntimeError(f"HTTP {resp.status_code} from {endpoint}")
                continue
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or "elements" not in payload:
                raise ValueError(f"Unexpected Overpass response shape from {endpoint}")
            return payload
        except Exception as exc:
            last_err = exc
            if attempt + 1 < max_retries:
                wait_s = min(15.0, 2.5 * (2 ** attempt))
                print(
                    f"  [osm] {endpoint} failed ({exc}); retrying in {wait_s:.1f}s...",
                    flush=True,
                )
                time.sleep(wait_s)
    raise RuntimeError(f"All Overpass endpoints failed: {last_err}")


def _extract_compact_records(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for el in elements:
        el_type = el.get("type")
        el_id = el.get("id")
        tags = el.get("tags") or {}
        if not isinstance(tags, dict) or not tags:
            continue
        if el_type == "node":
            lat = el.get("lat")
            lon = el.get("lon")
        else:
            center = el.get("center") or {}
            lat = center.get("lat")
            lon = center.get("lon")
        if lat is None or lon is None:
            continue
        keep_tags = {
            k: str(v)
            for k, v in tags.items()
            if k in {
                "name",
                "building",
                "building:colour",
                "building:material",
                "roof:shape",
                "roof:colour",
                "roof:material",
                "wikidata",
                "wikipedia",
                "historic",
                "amenity",
                "tourism",
                "shop",
                "office",
                "leisure",
            }
            and v is not None
            and str(v).strip() != ""
        }
        if not keep_tags:
            continue
        records.append(
            {
                "type": el_type,
                "id": el_id,
                "lat": round(float(lat), 7),
                "lon": round(float(lon), 7),
                "tags": keep_tags,
            }
        )
    return records


def _build_rides_overpass_query(south: float, west: float, north: float, east: float) -> str:
    bb = f"{south:.6f},{west:.6f},{north:.6f},{east:.6f}"
    return (
        "[out:json][timeout:25];\n"
        "(\n"
        f'  way["roller_coaster"]({bb});\n'
        f'  way["attraction"~"^(roller_coaster|log_flume|water_slide)$"]({bb});\n'
        f'  node["attraction"~"^(drop_tower|carousel|ferris_wheel)$"]({bb});\n'
        f'  way["attraction"~"^(drop_tower|carousel|ferris_wheel)$"]({bb});\n'
        ");\n"
        "out geom tags;\n"
    )


def _extract_compact_rides(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rides: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for el in elements:
        el_type = str(el.get("type") or "")
        el_id = el.get("id")
        tags = el.get("tags") or {}
        if not isinstance(tags, dict):
            continue
        if tags.get("roller_coaster") or tags.get("attraction") == "roller_coaster":
            kind = "roller_coaster"
        else:
            kind = str(tags.get("attraction") or "").strip().lower()
        if kind not in {"roller_coaster", "log_flume", "water_slide", "drop_tower", "carousel", "ferris_wheel"}:
            continue
        key = (kind, el_id)
        if key in seen:
            continue
        seen.add(key)
        keep_tags = {
            k: str(v)
            for k, v in tags.items()
            if k in {"name", "colour", "height", "material", "roller_coaster", "attraction", "structure"}
            and v is not None
            and str(v).strip() != ""
        }
        if el_type == "way" and isinstance(el.get("geometry"), list) and len(el["geometry"]) >= 2:
            coords = [
                [round(float(pt["lon"]), 6), round(float(pt["lat"]), 6)]
                for pt in el["geometry"]
                if pt.get("lon") is not None and pt.get("lat") is not None
            ]
            if len(coords) < 2:
                continue
            avg_lon = sum(c[0] for c in coords) / len(coords)
            avg_lat = sum(c[1] for c in coords) / len(coords)
            rides.append(
                {
                    "type": "way",
                    "kind": kind,
                    "id": el_id,
                    "name": str(tags.get("name") or "").strip(),
                    "lon": round(avg_lon, 6),
                    "lat": round(avg_lat, 6),
                    "coords": coords,
                    "tags": keep_tags,
                }
            )
        elif el_type == "node" and el.get("lon") is not None and el.get("lat") is not None:
            rides.append(
                {
                    "type": "node",
                    "kind": kind,
                    "id": el_id,
                    "name": str(tags.get("name") or "").strip(),
                    "lon": round(float(el["lon"]), 6),
                    "lat": round(float(el["lat"]), 6),
                    "tags": keep_tags,
                }
            )
    return rides


def fetch_osm_bbox(
    project_id: str,
    cache_key: str,
    bbox_wgs84: tuple[float, float, float, float],
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch and atomically cache OSM building/POI tags and rides for (west, south, east, north)."""
    cache_dir = _osm_cache_dir(project_id)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_path = cache_dir / f"{cache_key}.json"
    west, south, east, north = (float(v) for v in bbox_wgs84)

    if out_path.exists() and not force:
        data = json.loads(out_path.read_text(encoding="utf-8"))
        return data

    query = _build_overpass_query(south, west, north, east)
    raw = _query_overpass(query)
    records = _extract_compact_records(raw.get("elements") or [])

    rides: list[dict[str, Any]] = []
    try:
        time.sleep(0.6)
        raw_rides = _query_overpass(_build_rides_overpass_query(south, west, north, east), timeout_s=30, max_retries=2)
        rides = _extract_compact_rides(raw_rides.get("elements") or [])
    except Exception as exc:
        print(f"  [osm] Rides query failed for {cache_key} ({exc}); continuing with buildings only.", flush=True)

    payload = {
        "project_id": project_id,
        "cache_key": cache_key,
        "bbox_wgs84": [round(west, 6), round(south, 6), round(east, 6), round(north, 6)],
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "record_count": len(records),
        "records": records,
        "ride_count": len(rides),
        "rides": rides,
    }
    atomic_write_json(out_path, payload)
    return payload


def config_bbox_wgs84(cfg: dict) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) for cfg['bbox'], expanded by buffer_m when crs_metric is set."""
    bb = cfg["bbox"]
    west = float(bb["west"])
    south = float(bb["south"])
    east = float(bb["east"])
    north = float(bb["north"])
    buffer_m = float(bb.get("buffer_m") or 0.0)
    crs_metric = cfg.get("crs_metric")
    if buffer_m > 0.0 and crs_metric:
        to_m = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
        to_ll = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
        corners_m = [to_m.transform(x, y) for x in (west, east) for y in (south, north)]
        min_x = min(p[0] for p in corners_m) - buffer_m
        min_y = min(p[1] for p in corners_m) - buffer_m
        max_x = max(p[0] for p in corners_m) + buffer_m
        max_y = max(p[1] for p in corners_m) + buffer_m
        corners_ll = [to_ll.transform(x, y) for x in (min_x, max_x) for y in (min_y, max_y)]
        return (
            min(p[0] for p in corners_ll),
            min(p[1] for p in corners_ll),
            max(p[0] for p in corners_ll),
            max(p[1] for p in corners_ll),
        )
    return (west, south, east, north)


def fetch_osm_for_config(cfg: dict, *, force: bool = False) -> tuple[Path, dict[str, Any], bool]:
    """Fetch/reuse cached OSM building/POI tags for a city or sector config."""
    base_pid = str(cfg.get("base_project_id") or cfg["project_id"])
    sec_meta = cfg.get("_sector")
    if isinstance(sec_meta, dict) and sec_meta.get("id"):
        cache_key = f"sector_{sec_meta['id']}"
    else:
        cache_key = "city_bbox"
    out_path = _osm_cache_dir(base_pid) / f"{cache_key}.json"
    existed = out_path.exists() and not force
    payload = fetch_osm_bbox(base_pid, cache_key, config_bbox_wgs84(cfg), force=force)
    return out_path, payload, existed


def _iter_cached_osm_entries(
    project_id: str,
    bbox_wgs84: tuple[float, float, float, float],
):
    """Yield (records, rides) from locally cached OSM JSON files overlapping bbox_wgs84."""
    cache_dir = _osm_cache_dir(project_id)
    if not cache_dir.exists():
        return
    w_t, s_t, e_t, n_t = (float(v) for v in bbox_wgs84)
    for fp in sorted(cache_dir.glob("*.json")):
        if fp.name.endswith(".cache.json"):
            continue
        try:
            mtime_ns = fp.stat().st_mtime_ns
        except OSError:
            continue
        fp_key = str(fp)
        with _OSM_FILE_CACHE_LOCK:
            cached = _OSM_FILE_CACHE.get(fp_key)
        if cached is not None and cached[0] == mtime_ns:
            _, bb_tuple, records, rides = cached
        else:
            try:
                payload = json.loads(fp.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"[warn] Failed reading OSM cache {fp}: {exc}", file=sys.stderr, flush=True)
                continue
            bb = payload.get("bbox_wgs84")
            if isinstance(bb, list) and len(bb) == 4:
                bb_tuple = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
            else:
                bb_tuple = None
            records = payload.get("records") or []
            rides = payload.get("rides") or []
            with _OSM_FILE_CACHE_LOCK:
                _OSM_FILE_CACHE[fp_key] = (mtime_ns, bb_tuple, records, rides)
        if bb_tuple is not None and (bb_tuple[2] < w_t or bb_tuple[0] > e_t or bb_tuple[3] < s_t or bb_tuple[1] > n_t):
            continue
        yield records, rides


def load_cached_osm_for_bbox(
    project_id: str,
    bbox_wgs84: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    """Read ONLY locally cached OSM tag JSON files overlapping bbox_wgs84 (west, south, east, north)."""
    w_t, s_t, e_t, n_t = (float(v) for v in bbox_wgs84)
    seen: set[tuple[str, Any]] = set()
    out: list[dict[str, Any]] = []
    for records, _ in _iter_cached_osm_entries(project_id, bbox_wgs84):
        for rec in records:
            key = (str(rec.get("type")), rec.get("id"))
            if key in seen:
                continue
            lat, lon = rec.get("lat"), rec.get("lon")
            if lat is None or lon is None:
                continue
            if not (w_t <= float(lon) <= e_t and s_t <= float(lat) <= n_t):
                continue
            seen.add(key)
            out.append(rec)
    return out


def load_cached_osm_rides_for_bbox(
    project_id: str,
    bbox_wgs84: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    """Read ONLY locally cached OSM amusement-park ride features overlapping bbox_wgs84."""
    w_t, s_t, e_t, n_t = (float(v) for v in bbox_wgs84)
    seen: set[tuple[str, Any]] = set()
    out: list[dict[str, Any]] = []
    for _, rides in _iter_cached_osm_entries(project_id, bbox_wgs84):
        for rd in rides:
            key = (str(rd.get("kind")), rd.get("id"))
            if key in seen:
                continue
            coords = rd.get("coords")
            if isinstance(coords, list) and coords:
                hit = any(w_t <= float(c[0]) <= e_t and s_t <= float(c[1]) <= n_t for c in coords)
            else:
                lon, lat = rd.get("lon"), rd.get("lat")
                hit = lon is not None and lat is not None and w_t <= float(lon) <= e_t and s_t <= float(lat) <= n_t
            if not hit:
                continue
            seen.add(key)
            out.append(rd)
    return out


def match_osm_tags_to_buildings(
    buildings_gdf: gpd.GeoDataFrame,
    osm_records: list[dict[str, Any]],
    crs_metric: str,
) -> dict[str, dict[str, Any]]:
    """Spatially match cached OSM ways/relations/POI nodes onto Overture building polygons.

    Prefers building ways/relations over POI nodes when both cover the same building.
    Returns {building_id: {name, wall_color, facade_style, roof_style, roof_shape, wikidata}}.
    """
    if len(buildings_gdf) == 0 or not osm_records:
        return {}

    tf = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
    lons = [float(r["lon"]) for r in osm_records]
    lats = [float(r["lat"]) for r in osm_records]
    xs, ys = tf.transform(lons, lats)

    pts_gdf = gpd.GeoDataFrame(
        {
            "rec_idx": list(range(len(osm_records))),
            "is_bldg_el": [
                (r.get("type") in ("way", "relation")) and ("building" in (r.get("tags") or {}))
                for r in osm_records
            ],
        },
        geometry=points(xs, ys),
        crs=crs_metric,
    )

    bldgs = buildings_gdf[["geometry"]].copy()
    if "id" in buildings_gdf.columns:
        bldgs["b_id"] = buildings_gdf["id"].astype(str)
    else:
        bldgs["b_id"] = [f"b_{i}" for i in buildings_gdf.index.tolist()]
    if bldgs.crs is None:
        bldgs = bldgs.set_crs(crs_metric)

    # Primary pass: exact point-in-polygon
    joined = gpd.sjoin(pts_gdf, bldgs[["b_id", "geometry"]], how="inner", predicate="within")
    matched_rec_indices = set(joined["rec_idx"].tolist())

    # Fallback pass: small 4 m nearest-building match for edge/entrance nodes
    unmatched = pts_gdf[~pts_gdf["rec_idx"].isin(matched_rec_indices)]
    if len(unmatched) > 0:
        near = gpd.sjoin_nearest(
            unmatched,
            bldgs[["b_id", "geometry"]],
            how="inner",
            max_distance=4.0,
            distance_col="_dist",
        )
        near = near.sort_values("_dist").drop_duplicates(subset=["rec_idx"], keep="first")
        joined = gpd.pd.concat([joined, near[["rec_idx", "is_bldg_el", "geometry", "b_id"]]], ignore_index=True)

    if len(joined) == 0:
        return {}

    # Prefer building way/relation records over POI nodes
    joined = joined.sort_values("is_bldg_el", ascending=False)
    out: dict[str, dict[str, Any]] = {}
    for rec_idx, is_bldg_el, b_id in zip(
        joined["rec_idx"].tolist(),
        joined["is_bldg_el"].tolist(),
        joined["b_id"].tolist(),
    ):
        tags = osm_records[rec_idx].get("tags") or {}
        entry = out.setdefault(str(b_id), {})
        if not entry.get("name") and tags.get("name"):
            entry["name"] = str(tags["name"]).strip()
        if not entry.get("wikidata") and tags.get("wikidata"):
            entry["wikidata"] = str(tags["wikidata"]).strip()
        if is_bldg_el:
            if not entry.get("wall_color") and tags.get("building:colour"):
                wc = _normalize_osm_color(tags.get("building:colour"))
                if wc:
                    entry["wall_color"] = wc
            if not entry.get("facade_style") and tags.get("building:material"):
                fs = _normalize_osm_material(tags.get("building:material"))
                if fs:
                    entry["facade_style"] = fs
            if not entry.get("roof_style") and (tags.get("roof:colour") or tags.get("roof:material")):
                rs = _normalize_osm_roof_style(tags.get("roof:colour"), tags.get("roof:material"))
                if rs:
                    entry["roof_style"] = rs
            if not entry.get("roof_shape") and tags.get("roof:shape"):
                rsh = _normalize_osm_roof_shape(tags.get("roof:shape"))
                if rsh:
                    entry["roof_shape"] = rsh

    return {bid: data for bid, data in out.items() if data}


def _summarize_records(records: list[dict[str, Any]]) -> dict[str, int]:
    stats = {
        "total": len(records),
        "bldg_ways": 0,
        "poi_nodes": 0,
        "named": 0,
        "wall_color": 0,
        "material": 0,
        "roof_shape": 0,
        "roof_style": 0,
        "wikidata": 0,
    }
    for r in records:
        t = r.get("tags") or {}
        is_b = r.get("type") in ("way", "relation") and "building" in t
        if is_b:
            stats["bldg_ways"] += 1
        else:
            stats["poi_nodes"] += 1
        if t.get("name"):
            stats["named"] += 1
        if _normalize_osm_color(t.get("building:colour")):
            stats["wall_color"] += 1
        if _normalize_osm_material(t.get("building:material")):
            stats["material"] += 1
        if _normalize_osm_roof_shape(t.get("roof:shape")):
            stats["roof_shape"] += 1
        if _normalize_osm_roof_style(t.get("roof:colour"), t.get("roof:material")):
            stats["roof_style"] += 1
        if t.get("wikidata"):
            stats["wikidata"] += 1
    return stats


def _cell_bbox_wgs84(cfg: dict, tx: int, ty: int) -> tuple[float, float, float, float]:
    frame = get_chunk_frame(cfg)
    clip_m = cell_clip_bbox_metric(
        tx,
        ty,
        frame.grid_n,
        frame.world_span_m,
        frame.origin_utm[0],
        frame.origin_utm[1],
        frame.z_mean_rel_m,
        halo_m=frame.cell_halo_m,
        z_min_rel=frame.z_min_rel_m,
        z_max_rel=frame.z_max_rel_m,
    )
    tf = Transformer.from_crs(frame.crs_metric, "EPSG:4326", always_xy=True)
    x0, y0, x1, y1 = clip_m
    corners = [tf.transform(x, y) for x in (x0, x1) for y in (y0, y1)]
    lons = [c[0] for c in corners]
    lats = [c[1] for c in corners]
    return (min(lons), min(lats), max(lons), max(lats))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch and cache OSM Overpass building/POI tags")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--cells", nargs="*", default=[], help="List of tx,ty cells to cache")
    parser.add_argument("--sector", nargs="*", default=[], help="List of sector specs (e.g. s_3_4 3,4) to cache as 1 Overpass call each")
    parser.add_argument("--all-sectors", action="store_true", help="Cache all active sectors matching chunking.mask_geojson (or full grid)")
    parser.add_argument("--city-bbox", action="store_true", help="Cache the single config bbox (default for non-sectored configs)")
    parser.add_argument("--force", action="store_true", help="Re-fetch even if cached")
    parser.add_argument("--sleep", type=float, default=1.2, help="Polite delay between Overpass calls (s)")
    args = parser.parse_args()

    cfg = load_config(args.config)
    base_pid = str(cfg.get("base_project_id") or cfg["project_id"])
    jobs: list[tuple[str, str, tuple[float, float, float, float]]] = []

    if args.cells:
        for raw_cell in args.cells:
            parts = raw_cell.strip().split(",")
            if len(parts) != 2:
                raise ValueError(f"Invalid --cells entry {raw_cell!r}; expected tx,ty")
            tx, ty = int(parts[0]), int(parts[1])
            ck = f"cell_{tx}_{ty}"
            jobs.append((ck, ck, _cell_bbox_wgs84(cfg, tx, ty)))

    if args.sector:
        for spec in args.sector:
            sx, sy = parse_sector_id(spec, cfg)
            sec_cfg = resolve_sector_config(cfg, sx, sy)
            sid = sector_id_str(sx, sy)
            ck = f"sector_{sid}"
            jobs.append((ck, ck, config_bbox_wgs84(sec_cfg)))

    if args.all_sectors:
        frame = get_chunk_frame(cfg)
        mask_poly = load_mask_polygon_metric(cfg)
        all_cells = [(tx, ty) for ty in range(frame.grid_n) for tx in range(frame.grid_n)]
        active_cells, _ = filter_cells_by_mask(
            all_cells,
            frame.grid_n,
            frame.world_span_m,
            frame.origin_utm[0],
            frame.origin_utm[1],
            mask_poly,
        )
        active_sectors = sorted({cell_to_sector(tx, ty, sector_cells=frame.sector_cells) for tx, ty in active_cells})
        for sx, sy in active_sectors:
            sec_cfg = resolve_sector_config(cfg, sx, sy)
            sid = sector_id_str(sx, sy)
            ck = f"sector_{sid}"
            jobs.append((ck, ck, config_bbox_wgs84(sec_cfg)))

    is_sectored = bool((cfg.get("chunking") or {}).get("sector_cache_dir"))
    if args.city_bbox or (not jobs and not is_sectored):
        jobs.append(("city_bbox", "city_bbox", config_bbox_wgs84(cfg)))

    if not jobs:
        parser.error("Sectored config requires --cells, --sector, --all-sectors, or --city-bbox.")

    agg_records: dict[tuple[str, Any], dict[str, Any]] = {}
    for idx, (label, cache_key, bbox_ll) in enumerate(jobs):
        out_path = _osm_cache_dir(base_pid) / f"{cache_key}.json"
        existed = out_path.exists() and not args.force
        print(f"[{idx + 1}/{len(jobs)}] {label} bbox={tuple(round(v, 5) for v in bbox_ll)} ...", flush=True)
        payload = fetch_osm_bbox(base_pid, cache_key, bbox_ll, force=args.force)
        recs = payload.get("records") or []
        s = _summarize_records(recs)
        tag = "cached" if existed else "fetched"
        print(
            f"  -> {tag}: {s['total']} records (bldgs={s['bldg_ways']}, pois={s['poi_nodes']}, "
            f"named={s['named']}, colour={s['wall_color']}, material={s['material']}, "
            f"roof_shape={s['roof_shape']}, roof_style={s['roof_style']}, wikidata={s['wikidata']})",
            flush=True,
        )
        for r in recs:
            agg_records[(str(r.get("type")), r.get("id"))] = r
        if not existed and idx + 1 < len(jobs):
            time.sleep(max(0.0, args.sleep))

    tot = _summarize_records(list(agg_records.values()))
    print(
        f"OSM summary (unique across {len(jobs)} jobs): total={tot['total']}, "
        f"bldgs={tot['bldg_ways']}, pois={tot['poi_nodes']}, named={tot['named']}, "
        f"colour={tot['wall_color']}, material={tot['material']}, "
        f"roof_shape={tot['roof_shape']}, roof_style={tot['roof_style']}, wikidata={tot['wikidata']}",
        flush=True,
    )


if __name__ == "__main__":
    main()
