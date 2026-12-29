"""Generate permanent, dual-carriageway-deduplicated highway shields from city GeoPackages.

City-agnostic: supports both sectored projects (`data/sectors/<project>/s_*_*/sector.gpkg`
with `sector_dem.tif`) and single-GPKG projects (`outputs.gpkg` + `outputs.dem`).

Usage:
    python engine/export/build_highway_shields.py \
        --config projects/atlanta_itp/itp.yaml \
        --city-id atlanta \
        --out web/data/atlanta_highways.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import geopandas as gpd
import rasterio
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString, box
from shapely.ops import linemerge, unary_union

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json
from engine.sectors import load_mask_polygon_metric
from rendering.common.projection import get_chunk_frame

INTERSTATE_MIN_LEN_M = 400.0
OTHER_MIN_LEN_M = 1200.0
MAJOR_STATE_MIN_LEN_M = 2500.0


def _slugify(val: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(val or "").strip().lower()).strip("-")
    return s or "city"


def _ref_sort_key(ref: str) -> tuple[int, str]:
    digits = "".join(ch for ch in ref if ch.isdigit())
    return (int(digits) if digits else 99999, ref)


def _parse_route_candidates(raw_routes: Any) -> dict[str, list[tuple[str, str]]] | None:
    """Extract Interstate, US, and state route tags from an Overture `routes` JSON cell."""
    if not raw_routes:
        return None
    s = str(raw_routes).strip()
    if not s or s in ("nan", "None"):
        return None
    try:
        rts = json.loads(s)
    except Exception:
        return None
    if not isinstance(rts, list):
        return None

    interstates: set[str] = set()
    us_hwys: set[str] = set()
    state_entries: set[tuple[str, str]] = set()

    for x in rts:
        if not isinstance(x, dict):
            continue
        net = str(x.get("network", "")).strip()
        ref = str(x.get("ref", "")).strip()
        if not ref:
            continue
        if net == "US:I":
            interstates.add(ref)
        elif net == "US:US":
            us_hwys.add(ref)
        elif re.fullmatch(r"US:[A-Za-z]{2}", net):
            state_code = net.split(":", 1)[1].upper()
            state_entries.add((state_code, ref))

    if not interstates and not us_hwys and not state_entries:
        return None

    return {
        "interstate": [("I", r) for r in sorted(interstates, key=_ref_sort_key)],
        "us": [("US", r) for r in sorted(us_hwys, key=_ref_sort_key)],
        "state": sorted(state_entries, key=lambda pair: _ref_sort_key(pair[1])),
    }


def _canonicalize_route_key(
    parsed: dict[str, list[tuple[str, str]]],
    state_ref_lengths: dict[tuple[str, str], float],
) -> tuple[str, str, str] | None:
    """Resolve a segment's parsed route tags into a canonical (kind, ref, label) key."""
    if parsed["interstate"]:
        refs = [r for _, r in parsed["interstate"]]
        ref = "/".join(refs)
        return ("interstate", ref, f"I-{ref}")

    if parsed["us"]:
        _, ref = parsed["us"][0]
        return ("us", ref, f"US {ref}")

    if parsed["state"]:
        # For concurrent state routes (e.g. GA 154 & GA 166), prefer the longer motorway corridor
        sc, ref = max(
            parsed["state"],
            key=lambda pair: (state_ref_lengths.get(pair, 0.0), -_ref_sort_key(pair[1])[0]),
        )
        return ("state", ref, f"{sc} {ref}")

    return None


def _iter_linestrings(geom) -> list[LineString]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom] if geom.length >= 1.0 else []
    if isinstance(geom, MultiLineString):
        return [g for g in geom.geoms if isinstance(g, LineString) and g.length >= 1.0]
    if hasattr(geom, "geoms"):
        out: list[LineString] = []
        for g in geom.geoms:
            out.extend(_iter_linestrings(g))
        return out
    return []


def _route_priority(kind: str, ref: str, total_len: float) -> tuple[int, int, float]:
    """Generic priority: concurrent Interstates -> 2-digit -> 3-digit -> US -> State."""
    if kind == "interstate":
        if "/" in ref:
            return (0, 0, -total_len)
        digits = "".join(ch for ch in ref if ch.isdigit())
        n_dig = len(digits) if digits else 4
        return (1, n_dig, -total_len)
    if kind == "us":
        return (2, 0, -total_len)
    if total_len >= MAJOR_STATE_MIN_LEN_M:
        return (3, 0, -total_len)
    return (4, 0, -total_len)


def _pick_route_name(name_counts: dict[str, float], fallback_label: str) -> str:
    if not name_counts:
        return fallback_label
    return max(name_counts.items(), key=lambda kv: kv[1])[0]


def _sample_centered_candidates(
    lines: list[LineString],
    step_m: float = 200.0,
) -> list[tuple[float, float]]:
    """Sample points every step_m and center dual-carriageway pairs onto the median."""
    if not lines:
        return []

    bboxes = [ln.bounds for ln in lines]
    pad = 60.0
    candidates: list[tuple[float, float]] = []

    for i, ln in enumerate(lines):
        length = ln.length
        if length < 30.0:
            continue
        start_d = min(step_m * 0.5, length * 0.5)
        n_steps = max(1, int(math.floor((length - start_d) / step_m)) + 1)
        if length < step_m:
            dists = [length * 0.5]
        else:
            dists = [start_d + k * step_m for k in range(n_steps) if start_d + k * step_m <= length - 15.0]
            if not dists:
                dists = [length * 0.5]

        for d in dists:
            pt = ln.interpolate(d)
            px, py = pt.x, pt.y
            best_dist = 9999.0
            best_pt: tuple[float, float] | None = None
            for j, other in enumerate(lines):
                if i == j:
                    continue
                ob = bboxes[j]
                if px < ob[0] - pad or px > ob[2] + pad or py < ob[1] - pad or py > ob[3] + pad:
                    continue
                proj_d = other.project(pt)
                q = other.interpolate(proj_d)
                dist = math.hypot(q.x - px, q.y - py)
                if 10.0 <= dist <= 55.0 and dist < best_dist:
                    best_dist = dist
                    best_pt = (q.x, q.y)
            if best_pt is not None:
                candidates.append(((px + best_pt[0]) * 0.5, (py + best_pt[1]) * 0.5))
            else:
                candidates.append((px, py))

    dedup: list[tuple[float, float]] = []
    dedup_r2 = 80.0 * 80.0
    for cx, cy in candidates:
        if any((cx - ox) ** 2 + (cy - oy) ** 2 < dedup_r2 for ox, oy in dedup):
            continue
        dedup.append((cx, cy))
    return dedup


def _min_dist(pt: tuple[float, float], others: list[tuple[float, float]]) -> float:
    if not others:
        return float("inf")
    px, py = pt
    return min(math.hypot(px - ox, py - oy) for ox, oy in others)


def _sample_dem_z_rel(
    mx: float,
    my: float,
    dem_datasets: list[tuple[tuple[float, float, float, float], rasterio.DatasetReader]],
    z_min_m: float,
    fallback_z_rel: float,
) -> float:
    for (minx, miny, maxx, maxy), ds in dem_datasets:
        if minx <= mx <= maxx and miny <= my <= maxy:
            val = next(ds.sample([(mx, my)]))[0]
            nodata = ds.nodata
            if val is not None and math.isfinite(float(val)):
                if nodata is None or abs(float(val) - float(nodata)) > 1e-3:
                    return round(float(val) - z_min_m, 1)
    return round(fallback_z_rel, 1)


def _discover_sources(config_path: Path, cfg: dict[str, Any]) -> tuple[list[Path], list[Path]]:
    """Return (gpkg_paths, dem_paths) for either a sectored or single-GPKG project."""
    sector_cache_dir = (cfg.get("chunking") or {}).get("sector_cache_dir")
    candidates: list[Path] = []
    if sector_cache_dir:
        candidates.append(resolve_path(sector_cache_dir))
    candidates.append(REPO_ROOT / "data" / "sectors" / config_path.parent.name)
    for sectors_dir in candidates:
        if sectors_dir.is_dir():
            gpkgs = sorted(p for p in (s / "sector.gpkg" for s in sectors_dir.glob("s_*_*")) if p.is_file())
            dems = sorted(p for p in (s / "sector_dem.tif" for s in sectors_dir.glob("s_*_*")) if p.is_file())
            if gpkgs:
                return gpkgs, dems

    outputs = cfg.get("outputs") or {}
    gpkgs = []
    dems = []
    if outputs.get("gpkg"):
        gp = REPO_ROOT / str(outputs["gpkg"])
        if gp.is_file():
            gpkgs.append(gp)
    if outputs.get("dem"):
        dp = REPO_ROOT / str(outputs["dem"])
        if dp.is_file():
            dems.append(dp)
    if not gpkgs:
        raise FileNotFoundError(f"No GeoPackage sources found for config: {config_path}")
    return gpkgs, dems


def build_highway_shields(config_path: Path, out_path: Path, city_id_override: str | None = None) -> dict[str, Any]:
    cfg = load_config(config_path)
    city_id = _slugify(city_id_override or cfg.get("city_id") or cfg.get("city") or config_path.parent.name)
    frame = get_chunk_frame(cfg)
    crs_m = frame.crs_metric
    z_min_m = frame.z_min_m
    z_mean_rel = frame.z_mean_rel_m

    gpkg_paths, dem_paths = _discover_sources(config_path, cfg)

    # Load optional clip mask; load_mask_polygon_metric returns None when undefined
    mask_poly = load_mask_polygon_metric(cfg)

    seen_ids: set[str] = set()
    raw_segments: list[tuple[dict[str, list[tuple[str, str]]], list[LineString], str]] = []
    state_ref_lengths: dict[tuple[str, str], float] = defaultdict(float)

    clip_poly = None
    if mask_poly is not None:
        eroded = mask_poly.buffer(-80.0)
        clip_poly = eroded if not eroded.is_empty else mask_poly

    for gpkg in gpkg_paths:
        gdf = gpd.read_file(gpkg, layer="roads", where="class = 'motorway'")
        if len(gdf) == 0:
            continue
        gdf = gdf.to_crs(crs_m)
        if clip_poly is None:
            minx, miny, maxx, maxy = gdf.total_bounds
            active_bounds = box(minx, miny, maxx, maxy)
        else:
            active_bounds = clip_poly

        for _, row in gdf.iterrows():
            rid = str(row.get("id", "")).strip()
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            if str(row.get("subclass", "") or "").lower() == "link":
                continue
            parsed = _parse_route_candidates(row.get("routes"))
            if parsed is None:
                continue
            geom = row.geometry
            if geom is None or geom.is_empty or not geom.intersects(active_bounds):
                continue
            clipped = geom.intersection(active_bounds) if clip_poly is not None else geom
            segs = _iter_linestrings(clipped)
            if not segs:
                continue
            nm = str(row.get("primary_name", "") or "").strip()
            seg_len = sum(s.length for s in segs)
            for sc, sref in parsed["state"]:
                state_ref_lengths[(sc, sref)] += seg_len
            raw_segments.append((parsed, segs, nm))

    route_lines: dict[tuple[str, str, str], list[LineString]] = defaultdict(list)
    route_lengths: dict[tuple[str, str, str], float] = defaultdict(float)
    route_names: dict[tuple[str, str, str], dict[str, float]] = defaultdict(lambda: defaultdict(float))

    for parsed, segs, nm in raw_segments:
        rkey = _canonicalize_route_key(parsed, state_ref_lengths)
        if rkey is None:
            continue
        for seg in segs:
            route_lines[rkey].append(seg)
            route_lengths[rkey] += seg.length
            if nm and nm not in ("None", "nan"):
                route_names[rkey][nm] += seg.length

    kept_routes = []
    for rkey, total_len in route_lengths.items():
        kind = rkey[0]
        min_len = INTERSTATE_MIN_LEN_M if kind == "interstate" else OTHER_MIN_LEN_M
        if total_len < min_len:
            continue
        kept_routes.append(rkey)
    kept_routes.sort(key=lambda k: (_route_priority(k[0], k[1], route_lengths[k]), k[2]))

    route_candidates: dict[tuple[str, str, str], list[tuple[float, float]]] = {}
    for rkey in kept_routes:
        raw_segs = route_lines[rkey]
        merged = linemerge(unary_union(raw_segs))
        merged_lines = _iter_linestrings(merged) or raw_segs
        route_candidates[rkey] = _sample_centered_candidates(merged_lines, step_m=200.0)

    placed_all: list[tuple[float, float]] = []
    placed_by_route: dict[tuple[str, str, str], list[tuple[float, float]]] = defaultdict(list)
    shields_metric: list[dict[str, Any]] = []

    def _add_shield(rkey: tuple[str, str, str], tier: str, pt: tuple[float, float], idx: int) -> None:
        kind, ref, label = rkey
        slug = label.lower().replace("/", "-").replace(" ", "-")
        name = _pick_route_name(route_names[rkey], label)
        shields_metric.append(
            {
                "id": f"{slug}-{tier}-{idx}",
                "kind": kind,
                "ref": ref,
                "label": label,
                "name": name,
                "tier": tier,
                "mx": pt[0],
                "my": pt[1],
            }
        )
        placed_all.append(pt)
        placed_by_route[rkey].append(pt)

    # Pass 1: Tier "major" (Interstates, US motorways, and long state-route motorways)
    major_routes = [
        k for k in kept_routes
        if k[0] in ("interstate", "us") or route_lengths[k] >= MAJOR_STATE_MIN_LEN_M
    ]
    for rkey in major_routes:
        cands = route_candidates[rkey]
        if not cands:
            continue
        r_placed = placed_by_route[rkey]
        idx = 0
        for pt in cands:
            if _min_dist(pt, r_placed) < 3600.0:
                continue
            if _min_dist(pt, placed_all) < 1400.0:
                continue
            _add_shield(rkey, "major", pt, idx)
            idx += 1
        if idx == 0:
            best_pt = max(cands, key=lambda p: _min_dist(p, placed_all))
            if _min_dist(best_pt, placed_all) >= 500.0:
                _add_shield(rkey, "major", best_pt, 0)

    # Pass 2: Tier "detail" (intermediate shields for all kept routes)
    for rkey in kept_routes:
        cands = route_candidates[rkey]
        if not cands:
            continue
        r_placed = placed_by_route[rkey]
        idx = 0
        for pt in cands:
            if _min_dist(pt, r_placed) < 1500.0:
                continue
            if _min_dist(pt, placed_all) < 600.0:
                continue
            _add_shield(rkey, "detail", pt, idx)
            idx += 1

    dem_datasets: list[tuple[tuple[float, float, float, float], rasterio.DatasetReader]] = []
    t_to_ll = Transformer.from_crs(crs_m, "EPSG:4326", always_xy=True)
    shields_out: list[dict[str, Any]] = []
    try:
        for dp in dem_paths:
            ds = rasterio.open(dp)
            b = ds.bounds
            dem_datasets.append(((b.left, b.bottom, b.right, b.top), ds))
        for sh in shields_metric:
            mx, my = sh["mx"], sh["my"]
            z_rel = _sample_dem_z_rel(mx, my, dem_datasets, z_min_m, z_mean_rel)
            lon, lat = t_to_ll.transform(mx, my)
            shields_out.append(
                {
                    "id": sh["id"],
                    "kind": sh["kind"],
                    "ref": sh["ref"],
                    "label": sh["label"],
                    "name": sh["name"],
                    "tier": sh["tier"],
                    "lat": round(float(lat), 6),
                    "lon": round(float(lon), 6),
                    "z_rel": z_rel,
                }
            )
    finally:
        for _, ds in dem_datasets:
            ds.close()

    payload = {
        "city_id": city_id,
        "routes": [k[2] for k in kept_routes],
        "shields": shields_out,
    }
    atomic_write_json(out_path, payload, indent=2)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser(description="Build permanent highway shields JSON from city GeoPackages.")
    ap.add_argument("--config", required=True, help="Path to project YAML config (e.g. projects/atlanta_itp/itp.yaml)")
    ap.add_argument("--city-id", default=None, help="Optional web city identifier (defaults to slug of config city_id/city)")
    ap.add_argument("--out", required=True, help="Output JSON path (e.g. web/data/atlanta_highways.json)")
    args = ap.parse_args()

    payload = build_highway_shields(Path(args.config), Path(args.out), city_id_override=args.city_id)
    shields = payload["shields"]
    maj = sum(1 for s in shields if s["tier"] == "major")
    det = sum(1 for s in shields if s["tier"] == "detail")
    print(f"Wrote {args.out}: {len(shields)} shields ({maj} major, {det} detail) across {len(payload['routes'])} routes: {payload['routes']}")


if __name__ == "__main__":
    main()
