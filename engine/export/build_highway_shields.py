"""Generate permanent, dual-carriageway-deduplicated highway shields from sector GeoPackages.

Usage:
    python engine/export/build_highway_shields.py \
        --config projects/atlanta_itp/itp.yaml \
        --out web/data/atlanta_highways.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import geopandas as gpd
import rasterio
import yaml
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString, Point
from shapely.ops import linemerge, unary_union

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.sectors import load_mask_polygon_metric

INTERSTATE_PRIORITY = {
    "75/85": 0,
    "75": 1,
    "85": 2,
    "20": 3,
    "285": 4,
    "675": 5,
}
PRIMARY_EXPRESSWAYS = {("state", "400"), ("state", "166"), ("us", "78")}
SECONDARY_EXPRESSWAYS = {("state", "13"), ("state", "141")}


def _ref_sort_key(ref: str) -> tuple[int, str]:
    digits = "".join(ch for ch in ref if ch.isdigit())
    return (int(digits) if digits else 99999, ref)


def _extract_route_key(raw_routes: Any) -> tuple[str, str, str] | None:
    """Return (kind, ref, label) or None if no supported route tag exists."""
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

    interstates = sorted(
        {
            str(x.get("ref", "")).strip()
            for x in rts
            if isinstance(x, dict) and x.get("network") == "US:I" and x.get("ref")
        },
        key=_ref_sort_key,
    )
    if interstates:
        ref = "/".join(interstates)
        return ("interstate", ref, f"I-{ref}")

    us_hwys = sorted(
        {
            str(x.get("ref", "")).strip()
            for x in rts
            if isinstance(x, dict) and x.get("network") == "US:US" and x.get("ref")
        },
        key=_ref_sort_key,
    )
    if us_hwys:
        ref = us_hwys[0]
        return ("us", ref, f"US {ref}")

    state_entries = []
    for x in rts:
        if not isinstance(x, dict):
            continue
        net = str(x.get("network", "")).strip()
        ref = str(x.get("ref", "")).strip()
        if net.startswith("US:") and net not in ("US:I", "US:US") and ref:
            state_code = net.split(":", 1)[1].upper()
            state_entries.append((state_code, ref))
    if state_entries:
        state_refs = {r for _, r in state_entries}
        if "166" in state_refs:
            sc = next(c for c, r in state_entries if r == "166")
            return ("state", "166", f"{sc} 166")
        sc, ref = sorted(set(state_entries), key=lambda pair: _ref_sort_key(pair[1]))[0]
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


def _route_priority(kind: str, ref: str) -> int:
    if kind == "interstate":
        return INTERSTATE_PRIORITY.get(ref, 9)
    if (kind, ref) in PRIMARY_EXPRESSWAYS:
        return 20 + _ref_sort_key(ref)[0]
    if (kind, ref) in SECONDARY_EXPRESSWAYS:
        return 500 + _ref_sort_key(ref)[0]
    return 1000 + _ref_sort_key(ref)[0]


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

    # Build quick bounding boxes for pairwise carriageway lookup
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

    # Deduplicate overlapping median points from the paired opposite carriageway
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


def build_highway_shields(config_path: Path, out_path: Path) -> dict[str, Any]:
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    city_id = str(cfg.get("city_id") or cfg.get("city") or "atlanta").lower()
    if "atlanta" in city_id:
        city_id = "atlanta"
    cc = cfg["chunking"]
    crs_m = cfg.get("crs_metric", "EPSG:32616")
    z_min_m = float(cc.get("z_min_m", 0.0))
    z_mean_rel = float(cc.get("z_mean_rel", 80.0))

    mask_poly = load_mask_polygon_metric(cfg)
    clip_poly = mask_poly.buffer(-80.0)
    if clip_poly.is_empty:
        clip_poly = mask_poly

    sectors_dir = REPO_ROOT / "data" / "sectors" / Path(config_path).parent.name
    if not sectors_dir.is_dir():
        raise FileNotFoundError(f"Sectors directory not found: {sectors_dir}")

    seen_ids: set[str] = set()
    route_lines: dict[tuple[str, str, str], list[LineString]] = defaultdict(list)
    route_lengths: dict[tuple[str, str, str], float] = defaultdict(float)
    route_names: dict[tuple[str, str, str], dict[str, float]] = defaultdict(lambda: defaultdict(float))

    dem_paths: list[Path] = []
    for sdir in sorted(sectors_dir.glob("s_*_*")):
        gpkg = sdir / "sector.gpkg"
        if not gpkg.is_file():
            continue
        dem_p = sdir / "sector_dem.tif"
        if dem_p.is_file():
            dem_paths.append(dem_p)
        gdf = gpd.read_file(gpkg, layer="roads", where="class = 'motorway'")
        if len(gdf) == 0:
            continue
        gdf = gdf.to_crs(crs_m)
        for _, row in gdf.iterrows():
            rid = str(row.get("id", "")).strip()
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            if str(row.get("subclass", "") or "").lower() == "link":
                continue
            rkey = _extract_route_key(row.get("routes"))
            if rkey is None:
                continue
            geom = row.geometry
            if geom is None or geom.is_empty or not geom.intersects(clip_poly):
                continue
            clipped = geom.intersection(clip_poly)
            segs = _iter_linestrings(clipped)
            if not segs:
                continue
            nm = str(row.get("primary_name", "") or "").strip()
            for seg in segs:
                route_lines[rkey].append(seg)
                route_lengths[rkey] += seg.length
                if nm and nm not in ("None", "nan"):
                    route_names[rkey][nm] += seg.length

    # Filter routes by minimum total clipped length
    kept_routes = []
    for rkey, total_len in route_lengths.items():
        kind, ref, label = rkey
        min_len = 400.0 if kind == "interstate" else 1200.0
        if total_len < min_len:
            continue
        kept_routes.append(rkey)
    kept_routes.sort(key=lambda k: (_route_priority(k[0], k[1]), k[2]))

    # Sample median-centered candidates per route (merge contiguous segments per route first)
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

    # Pass 1: Tier "major" (Interstates + primary expressways)
    major_routes = [k for k in kept_routes if k[0] == "interstate" or (k[0], k[1]) in PRIMARY_EXPRESSWAYS]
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
        # Ensure at least 1 major shield per included route if a clear point exists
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

    # Open DEM rasters once to sample terrain elevation for each shield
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

    route_labels = [k[2] for k in kept_routes]
    payload = {
        "city_id": city_id,
        "routes": route_labels,
        "shields": shields_out,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def main() -> None:
    ap = argparse.ArgumentParser(description="Build permanent highway shields JSON from sector GeoPackages.")
    ap.add_argument("--config", required=True, help="Path to project YAML config (e.g. projects/atlanta_itp/itp.yaml)")
    ap.add_argument("--out", required=True, help="Output JSON path (e.g. web/data/atlanta_highways.json)")
    args = ap.parse_args()

    payload = build_highway_shields(Path(args.config), Path(args.out))
    shields = payload["shields"]
    maj = sum(1 for s in shields if s["tier"] == "major")
    det = sum(1 for s in shields if s["tier"] == "detail")
    print(f"Wrote {args.out}: {len(shields)} shields ({maj} major, {det} detail) across {len(payload['routes'])} routes: {payload['routes']}")


if __name__ == "__main__":
    main()
