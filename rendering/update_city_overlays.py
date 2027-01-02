"""Sanitize places.json building names and project major_roads into city pixel space."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _atomic_write_json_stdlib(path: Path, payload: Any, *, indent: int | None = None, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    text = (
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        if compact
        else json.dumps(payload, indent=indent, ensure_ascii=False)
    )
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _is_valid_overlay_name(val: Any) -> bool:
    if val is None:
        return False
    s = str(val).strip()
    if not s:
        return False
    return s.lower() not in {"nan", "none", "null", "n/a", "<na>"}


def build_search_index_payload(
    clean_buildings: list[dict],
    major_roads_out: list[dict],
    city_meta: dict,
) -> dict:
    """Build compact per-city search_index.json payload ([name, kind, px, py, sector, id, cls, h, label])."""
    sector_cells = int(city_meta.get("sector_cells") or 0)
    cell_px = int(city_meta.get("cell_px") or 0)
    sec_span_px = sector_cells * cell_px if sector_cells > 0 and cell_px > 0 else 0

    def _sector_for(px_v: float, py_v: float, explicit: str | None = None) -> str:
        if explicit:
            return str(explicit)
        if sec_span_px > 0:
            return f"s_{int(math.floor(px_v / sec_span_px))}_{int(math.floor(py_v / sec_span_px))}"
        return ""

    items: list[list[Any]] = []
    seen_roads: set[str] = set()
    for r in major_roads_out:
        name = str(r.get("name") or "").strip()
        if not _is_valid_overlay_name(name):
            continue
        rid = str(r.get("id") or "")
        if rid and rid in seen_roads:
            continue
        if rid:
            seen_roads.add(rid)
        lp = r.get("label_point") or [r.get("px", 0.0), r.get("py", 0.0)]
        px_v = round(float(lp[0]), 1)
        py_v = round(float(lp[1]), 1)
        sec = _sector_for(px_v, py_v, r.get("sector"))
        cls_name = str(r.get("road_class") or "secondary").strip().lower()
        label = str(r.get("label") or name).strip()
        items.append([name, "r", px_v, py_v, sec, rid, cls_name, 0, label])

    seen_bldgs: set[str] = set()
    for b in clean_buildings:
        name = str(b.get("name") or "").strip()
        if not _is_valid_overlay_name(name):
            continue
        bid = str(b.get("id") or "")
        key = bid or f"{name}_{b.get('px')}_{b.get('py')}"
        if key in seen_bldgs:
            continue
        seen_bldgs.add(key)
        px_v = round(float(b.get("px") or 0.0), 1)
        py_v = round(float(b.get("py") or 0.0), 1)
        sec = _sector_for(px_v, py_v, b.get("sector"))
        cls_name = str(b.get("class") or "building").strip().lower()
        h_raw = b.get("height_m")
        h_val = round(float(h_raw), 1) if isinstance(h_raw, (int, float)) and math.isfinite(float(h_raw)) else 0.0
        items.append([name, "b", px_v, py_v, sec, bid, cls_name, h_val, ""])

    return {
        "version": 1,
        "cols": ["name", "kind", "px", "py", "sector", "id", "cls", "h", "label"],
        "items": items,
    }


def rebuild_search_index_from_tiles(city_tiles_root: Path) -> dict:
    """Rebuild search_index.json strictly from existing city_meta.json + places.json (+ sector shards)."""
    meta_path = city_tiles_root / "city_meta.json"
    places_path = city_tiles_root / "places.json"
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    places_data = json.loads(places_path.read_text(encoding="utf-8"))

    buildings: list[dict] = []
    roads: list[dict] = []
    if places_data.get("sharded") and isinstance(places_data.get("sector_shards"), dict):
        for sid, shard_info in sorted(places_data["sector_shards"].items()):
            shard_rel = shard_info.get("file") if isinstance(shard_info, dict) else None
            if not shard_rel:
                continue
            shard_path = city_tiles_root / shard_rel
            if not shard_path.is_file():
                continue
            shard_obj = json.loads(shard_path.read_text(encoding="utf-8"))
            sec_id = str(shard_obj.get("sector_id") or sid)
            for b in shard_obj.get("buildings") or []:
                buildings.append({**b, "sector": sec_id})
            for r in shard_obj.get("major_roads") or []:
                roads.append({**r, "sector": sec_id})
    else:
        buildings = list(places_data.get("buildings") or [])
        roads = list(places_data.get("major_roads") or [])

    payload = build_search_index_payload(buildings, roads, city_meta)
    out_path = city_tiles_root / "search_index.json"
    _atomic_write_json_stdlib(out_path, payload, compact=True)
    if places_data.get("search_index") != "search_index.json":
        places_data["search_index"] = "search_index.json"
        _atomic_write_json_stdlib(places_path, places_data, indent=2)

    b_count = sum(1 for it in payload["items"] if it[1] == "b")
    r_count = sum(1 for it in payload["items"] if it[1] == "r")
    print(
        f"Rebuilt {out_path}: {len(payload['items'])} items "
        f"({r_count} roads, {b_count} buildings, {out_path.stat().st_size / 1024:.1f} KB raw)"
    )
    return {
        "search_index_items": len(payload["items"]),
        "roads": r_count,
        "buildings": b_count,
        "bytes": out_path.stat().st_size,
    }

IMPORTANT_CLASSES = {
    "civic",
    "hotel",
    "museum",
    "stadium",
    "cathedral",
    "church",
    "religious",
    "university",
    "hospital",
    "train_station",
    "government",
    "public",
    "theatre",
    "arena",
    "library",
}
_AUDIT_STOPWORDS = {
    "downtown",
    "building",
    "center",
    "centre",
    "tower",
    "plaza",
    "street",
    "avenue",
    "parking",
    "garage",
    "deck",
    "hotel",
    "house",
    "place",
    "north",
    "south",
    "east",
    "west",
}


_CLASS_PRIORITY = {"motorway": 3, "primary": 2, "secondary": 1}

_ABBREV_RULES = [
    (r"\bMartin Luther King Junior\b", "Martin Luther King Jr"),
    (r"\bMartin Luther King Jr\.\b", "Martin Luther King Jr"),
    (r"\bJunior\b", "Jr"),
    (r"\bBoulevard\b", "Blvd"),
    (r"\bStreet\b", "St"),
    (r"\bAvenue\b", "Ave"),
    (r"\bDrive\b", "Dr"),
    (r"\bFreeway\b", "Fwy"),
    (r"\bParkway\b", "Pkwy"),
    (r"\bPlaza\b", "Plz"),
    (r"\bConnector\b", "Conn"),
    (r"\bNortheast\b", "NE"),
    (r"\bNorthwest\b", "NW"),
    (r"\bSoutheast\b", "SE"),
    (r"\bSouthwest\b", "SW"),
]


def _canonical_road_name(raw_name: str, extra_aliases: list[dict] | None = None) -> str:
    """Normalize minor Overture spelling variants (e.g. Junior vs Jr.) for grouping."""
    name = re.sub(r"\s+", " ", raw_name.strip())
    name = re.sub(r"\bMartin Luther King\s+(?:Junior|Jr\.?)\b", "Martin Luther King Jr", name, flags=re.IGNORECASE)
    for alias in extra_aliases or []:
        if not isinstance(alias, dict):
            continue
        pat = alias.get("pattern")
        repl = alias.get("replacement")
        if pat and repl is not None:
            name = re.sub(str(pat), str(repl), name, flags=re.IGNORECASE)
    return name


def _compact_road_label(name: str) -> str:
    """Shorten common street suffixes and directional words for compact map badges."""
    label = name
    for pattern, repl in _ABBREV_RULES:
        label = re.sub(pattern, repl, label)
    return re.sub(r"\s+", " ", label).strip()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return f"road-{slug}" if slug else "road-unnamed"


def _extract_lines(geom) -> list[LineString]:
    from shapely.geometry import LineString, MultiLineString

    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom] if len(geom.coords) >= 2 and geom.length > 0.5 else []
    if isinstance(geom, MultiLineString):
        return [g for g in geom.geoms if isinstance(g, LineString) and len(g.coords) >= 2 and g.length > 0.5]
    if hasattr(geom, "geoms"):
        out: list[LineString] = []
        for g in geom.geoms:
            out.extend(_extract_lines(g))
        return out
    return []


def _discover_rendered_cells(cells_dir: Path) -> list[tuple[int, int]] | None:
    """Discover rendered (tx, ty) cell coordinates from cell_<tx>_<ty>.png files."""
    if not cells_dir.is_dir():
        return None
    cells: list[tuple[int, int]] = []
    for p in cells_dir.glob("cell_*_*.png"):
        m = re.fullmatch(r"cell_(\d+)_(\d+)\.png", p.name)
        if m:
            cells.append((int(m.group(1)), int(m.group(2))))
    return cells if cells else None


def update_city_overlays(
    cfg: dict,
    city_tiles_root: Path,
    rendered_cells: list[tuple[int, int]] | None = None,
    *,
    refresh_landmarks: bool = False,
    sync_meta: bool = False,
    style: str = "ligne_claire",
) -> dict:
    """Sanitize places.json buildings and add projected major_roads from GPKG + DEM.

    When chunking.sector_cache_dir is configured, loads each rendered sector's isolated
    GPKG/DEM and writes per-sector overlay shards under places/<sid>.json.
    """
    import geopandas as gpd
    import numpy as np
    import pyogrio
    from pyproj import Transformer
    from shapely.geometry import LineString, MultiPoint, Point, box
    from shapely.ops import linemerge
    from shapely.strtree import STRtree

    from engine import resolve_path
    from engine.io_utils import atomic_write_json
    from engine.sectors import parse_sector_id, resolve_sector_config
    from rendering.common.dem import (
        combine_dem_samplers as _combine_dem_samplers,
        load_dem_sampler as _load_dem_sampler,
        load_multi_dem_lonlat_sampler,
    )
    from rendering.common.geo_utils import (
        clean_str as _clean_str,
        densify_line_arrays as _densify_line,
    )
    from rendering.common.projection import (
        DEFAULT_ATTRIBUTION,
        get_chunk_frame,
        project_rel_point,
        project_rel_xyz,
        validate_landmarks,
        verify_landmark_projection,
    )

    meta_path = city_tiles_root / "city_meta.json"
    places_path = city_tiles_root / "places.json"
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    places_data = json.loads(places_path.read_text(encoding="utf-8"))

    chunk_cfg = cfg.get("chunking") or {}
    overlays_cfg = cfg.get("overlays") or {}
    road_name_aliases = list(overlays_cfg.get("road_name_aliases") or [])
    audit_stopwords = set(_AUDIT_STOPWORDS)
    for tok in re.findall(r"[a-z0-9]+", str(cfg.get("city") or "").lower()):
        if len(tok) >= 4:
            audit_stopwords.add(tok)
    for sw in overlays_cfg.get("audit_stopwords") or []:
        sw_norm = str(sw or "").strip().lower()
        if sw_norm:
            audit_stopwords.add(sw_norm)

    if sync_meta:
        frame = get_chunk_frame(cfg)
        city_meta["z_min_m"] = round(frame.z_min_m, 2)
        city_meta["z_mean_rel_m"] = round(frame.z_mean_rel_m, 2)
        city_meta["ground_msl_m"] = round(frame.ground_msl_m, 2)
        city_meta["iso_standoff_dist_m"] = frame.iso_standoff_dist_m
        city_meta["attribution"] = str(cfg.get("attribution") or DEFAULT_ATTRIBUTION)
        counts_meta = city_meta.get("counts")
        if isinstance(counts_meta, dict) and "trees" in counts_meta:
            counts_meta.pop("trees", None)
        atomic_write_json(meta_path, city_meta, indent=2)

    use_sector_cache = bool(chunk_cfg.get("sector_cache_dir"))
    crs_metric = city_meta["crs_metric"]
    cx, cy = float(city_meta["origin_utm"][0]), float(city_meta["origin_utm"][1])
    canvas_px = float(city_meta["canvas_px"])
    proj = city_meta["camera_projection"]
    z_min_ovr = float(chunk_cfg["z_min_m"]) if chunk_cfg.get("z_min_m") is not None else None
    z_mean_ovr = float(chunk_cfg["z_mean_rel_m"]) if chunk_cfg.get("z_mean_rel_m") is not None else None

    landmarks = places_data.get("landmarks", [])
    if refresh_landmarks:
        cfg_path_raw_lm = cfg.get("_config_path")
        if not cfg_path_raw_lm:
            raise RuntimeError("cfg['_config_path'] is required for refresh_landmarks")
        curated_in = Path(cfg_path_raw_lm).parent / "landmarks.json"
        if not curated_in.exists():
            raise FileNotFoundError(f"Curated landmarks.json not found: {curated_in}")
        raw_lms = json.loads(curated_in.read_text(encoding="utf-8"))
        validate_landmarks(raw_lms, crs_metric)

        frame_lm = get_chunk_frame(cfg) if (z_min_ovr is None or z_mean_ovr is None) else None
        lm_z_min = float(city_meta["z_min_m"]) if city_meta.get("z_min_m") is not None else (
            z_min_ovr if z_min_ovr is not None else frame_lm.z_min_m
        )
        lm_z_mean = float(city_meta["z_mean_rel_m"]) if city_meta.get("z_mean_rel_m") is not None else (
            z_mean_ovr if z_mean_ovr is not None else frame_lm.z_mean_rel_m
        )

        if use_sector_cache:
            rendered_sids_lm = list(city_meta.get("rendered_sectors") or [])
            if not rendered_sids_lm:
                raise RuntimeError("city_meta.json missing rendered_sectors for refresh_landmarks")
            lm_dem_paths: list[Path] = []
            for sid in rendered_sids_lm:
                sx, sy = parse_sector_id(sid, cfg)
                scfg = resolve_sector_config(cfg, sx, sy)
                lm_dem_paths.append(resolve_path(scfg["outputs"]["dem"]))
        else:
            lm_dem_paths = [resolve_path(cfg["outputs"]["dem"])]

        sample_z_ground = load_multi_dem_lonlat_sampler(
            lm_dem_paths, lm_z_min, lm_z_mean, on_out_of_bounds="warn"
        )
        to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)

        eff_rendered_cells = (
            list(rendered_cells)
            if rendered_cells is not None
            else _discover_rendered_cells(city_tiles_root / "_cells" / style)
        )
        eff_rendered_set = set(eff_rendered_cells) if eff_rendered_cells else None
        grid_n_meta = int(city_meta.get("grid_n") or 0)
        cell_px_meta_lm = int(city_meta.get("cell_px") or 0)
        rb_lm = city_meta.get("rendered_bounds_px")
        rb_bounds = tuple(float(v) for v in rb_lm) if (rb_lm and len(rb_lm) == 4) else (0.0, 0.0, canvas_px, canvas_px)
        partial_grid = (
            eff_rendered_set is not None
            and grid_n_meta > 0
            and len(eff_rendered_set) < grid_n_meta * grid_n_meta
        )

        prepared_rel: list[dict] = []
        projected_landmarks: list[dict] = []
        kept_coords: set[tuple[float, float]] = set()
        for lm in raw_lms:
            mx, my = to_metric.transform(float(lm["lon"]), float(lm["lat"]))
            z_ground = sample_z_ground(float(lm["lon"]), float(lm["lat"]))
            x_rel = round(float(mx - cx), 3)
            y_rel = round(float(my - cy), 3)
            z_rel = round(float(z_ground + float(lm.get("z_offset_m", 10.0))), 3)
            rel_entry = {**lm, "x_rel": x_rel, "y_rel": y_rel, "z_rel": z_rel}
            prepared_rel.append(rel_entry)

            px_v, py_v = project_rel_point(x_rel, y_rel, z_rel, proj)
            if partial_grid and cell_px_meta_lm > 0:
                if (int(math.floor(px_v / cell_px_meta_lm)), int(math.floor(py_v / cell_px_meta_lm))) not in eff_rendered_set:
                    continue
            elif eff_rendered_set is None:
                if not (rb_bounds[0] <= px_v <= rb_bounds[2] and rb_bounds[1] <= py_v <= rb_bounds[3]):
                    continue
            projected_landmarks.append({**rel_entry, "px": px_v, "py": py_v})
            kept_coords.add((float(lm["lon"]), float(lm["lat"])))

        oob_kept = [pt for pt in getattr(sample_z_ground, "oob_points", []) if pt in kept_coords]
        if oob_kept:
            raise RuntimeError(
                f"DEM coverage miss for {len(oob_kept)} rendered landmark(s): {oob_kept[:5]}"
            )

        curated_rel_path = resolve_path(f"rendering/geometry/{cfg['project_id']}_landmarks_rel.json")
        atomic_write_json(curated_rel_path, prepared_rel, indent=2)
        landmarks = projected_landmarks
        rendered_cells = eff_rendered_cells

    max_lm_err = verify_landmark_projection(landmarks, city_meta)

    if use_sector_cache:
        import pandas as pd

        rendered_sids = list(city_meta.get("rendered_sectors") or [])
        if not rendered_sids:
            raise RuntimeError("city_meta.json missing rendered_sectors for sectored overlay update")
        samplers: dict[str, object] = {}
        b_list, p_list, pl_list, r_list = [], [], [], []
        for sid in rendered_sids:
            sx, sy = parse_sector_id(sid, cfg)
            scfg = resolve_sector_config(cfg, sx, sy)
            sgpkg = resolve_path(scfg["outputs"]["gpkg"])
            sdem = resolve_path(scfg["outputs"]["dem"])
            samplers[sid] = _load_dem_sampler(sdem, crs_metric, z_min_ovr, z_mean_ovr)
            savail = {r[0] for r in pyogrio.list_layers(sgpkg)}
            if "buildings" in savail:
                b_list.append(gpd.read_file(sgpkg, layer="buildings").to_crs(crs_metric))
            if "building_parts" in savail:
                p_list.append(gpd.read_file(sgpkg, layer="building_parts").to_crs(crs_metric))
            if "places" in savail:
                pl_list.append(gpd.read_file(sgpkg, layer="places").to_crs(crs_metric))
            if "roads" in savail:
                r_list.append(gpd.read_file(sgpkg, layer="roads").to_crs(crs_metric))
        sample_z_rel = _combine_dem_samplers([samplers[sid] for sid in rendered_sids])
        bldgs_gdf = pd.concat(b_list, ignore_index=True).drop_duplicates(subset=["id"]) if b_list else gpd.GeoDataFrame()
        parts_gdf = pd.concat(p_list, ignore_index=True).drop_duplicates(subset=["id"]) if p_list else gpd.GeoDataFrame()
        places_gdf = pd.concat(pl_list, ignore_index=True).drop_duplicates(subset=["id"]) if pl_list else gpd.GeoDataFrame()
        roads_gdf = pd.concat(r_list, ignore_index=True).drop_duplicates(subset=["id"]) if r_list else gpd.GeoDataFrame()
    else:
        gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
        dem_path = resolve_path(cfg["outputs"]["dem"])
        sample_z_rel = _load_dem_sampler(dem_path, crs_metric, z_min_ovr, z_mean_ovr)
        avail_layers = {r[0] for r in pyogrio.list_layers(gpkg_path)}
        bldgs_gdf = gpd.read_file(gpkg_path, layer="buildings").to_crs(crs_metric) if "buildings" in avail_layers else gpd.GeoDataFrame()
        parts_gdf = gpd.read_file(gpkg_path, layer="building_parts").to_crs(crs_metric) if "building_parts" in avail_layers else gpd.GeoDataFrame()
        places_gdf = gpd.read_file(gpkg_path, layer="places").to_crs(crs_metric) if "places" in avail_layers else gpd.GeoDataFrame()
        roads_gdf = gpd.read_file(gpkg_path, layer="roads").to_crs(crs_metric) if "roads" in avail_layers else gpd.GeoDataFrame()

    # 1. Sanitize buildings list, re-anchor multi-part skyscrapers, and filter occluded low-rise labels
    tallest_part_by_bid: dict[str, dict] = {}
    if len(parts_gdf) > 0 and "building_id" in parts_gdf.columns:
        for _, prow in parts_gdf.iterrows():
            bid_p = _clean_str(prow.get("building_id"))
            if not bid_p or prow.geometry is None or prow.geometry.is_empty:
                continue
            raw_ph = prow.get("height")
            if raw_ph is None or not np.isfinite(raw_ph) or float(raw_ph) <= 0.0:
                continue
            ph_val = float(raw_ph)
            prev = tallest_part_by_bid.get(bid_p)
            if prev is None or ph_val > prev["h"]:
                pc = prow.geometry.centroid
                zb = float(sample_z_rel(np.array([pc.x]), np.array([pc.y]))[0])
                tallest_part_by_bid[bid_p] = {"wx": float(pc.x), "wy": float(pc.y), "h": ph_val, "zb": zb}

    raw_buildings = list(places_data.get("buildings") or [])
    if not raw_buildings and places_data.get("sharded") and places_data.get("sector_shards"):
        seen_bids: set[str] = set()
        for shard_info in (places_data.get("sector_shards") or {}).values():
            shard_rel = shard_info.get("file") if isinstance(shard_info, dict) else None
            if not shard_rel:
                continue
            shard_path = city_tiles_root / shard_rel
            if not shard_path.is_file():
                continue
            shard_obj = json.loads(shard_path.read_text(encoding="utf-8"))
            for b in shard_obj.get("buildings") or []:
                bid_key = str(b.get("id") or f"{b.get('name')}_{b.get('px')}_{b.get('py')}")
                if bid_key in seen_bids:
                    continue
                seen_bids.add(bid_key)
                raw_buildings.append(b)
    clean_buildings: list[dict] = []
    reanchored_towers: list[dict] = []
    for b in raw_buildings:
        clean_name = _clean_str(b.get("name"))
        if not clean_name:
            continue
        clean_cls = (_clean_str(b.get("class")) or "building").lower()
        b_out = {**b, "name": clean_name, "class": clean_cls}
        bid = str(b_out.get("id") or "")
        tp = tallest_part_by_bid.get(bid)
        if tp is not None and tp["h"] > float(b_out.get("height_m") or 0.0) + 1.0:
            old_h = float(b_out.get("height_m") or 0.0)
            new_h = round(tp["h"], 1)
            x_rel = round(tp["wx"] - cx, 3)
            y_rel = round(tp["wy"] - cy, 3)
            z_anc = round(tp["zb"] + min(tp["h"], max(4.0, tp["h"] * 0.72)), 2)
            px_n, py_n = project_rel_xyz(np.array([x_rel]), np.array([y_rel]), np.array([z_anc]), proj)
            b_out.update(
                {
                    "height_m": new_h,
                    "x": x_rel,
                    "y": y_rel,
                    "z_anchor": z_anc,
                    "px": round(float(px_n[0]), 2),
                    "py": round(float(py_n[0]), 2),
                }
            )
            if 0.0 <= b_out["px"] <= canvas_px and 0.0 <= b_out["py"] <= canvas_px:
                reanchored_towers.append({"name": clean_name, "old_h": old_h, "new_h": new_h, "px": b_out["px"], "py": b_out["py"]})
        clean_buildings.append(b_out)

    # Build 2D screen-space silhouettes for tall structures (>= 24 m) to filter occluded low-rise labels behind them
    occ_records: list[tuple] = []
    def _add_occluders(gdf_src: gpd.GeoDataFrame, h_col: str) -> None:
        if len(gdf_src) == 0 or h_col not in gdf_src.columns:
            return
        for _, r in gdf_src.iterrows():
            geom = r.geometry
            raw_h = r.get(h_col)
            if geom is None or geom.is_empty or raw_h is None or not np.isfinite(raw_h):
                continue
            h_v = float(raw_h)
            if h_v < 24.0:
                continue
            polys = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
            for g in polys:
                if not hasattr(g, "exterior") or len(g.exterior.coords) < 3:
                    continue
                coords = list(g.exterior.coords)[:-1]
                if len(coords) > 24:
                    step = max(1, len(coords) // 16)
                    coords = coords[::step]
                xs = np.array([p[0] for p in coords], dtype=float)
                ys = np.array([p[1] for p in coords], dtype=float)
                zb = float(sample_z_rel(np.array([g.centroid.x]), np.array([g.centroid.y]))[0])
                x_all = np.concatenate([xs - cx, xs - cx])
                y_all = np.concatenate([ys - cy, ys - cy])
                z_all = np.concatenate([np.full(len(xs), zb), np.full(len(xs), zb + h_v)])
                pxs, pys = project_rel_xyz(x_all, y_all, z_all, proj)
                hull = MultiPoint(list(zip(pxs.tolist(), pys.tolist()))).convex_hull
                if hull.area < 4.0:
                    continue
                cam_d = 0.5 * (float(g.centroid.x - cx) + float(g.centroid.y - cy)) - (zb + h_v * 0.72) / math.sqrt(2.0)
                occ_records.append((hull, h_v, cam_d))

    _add_occluders(bldgs_gdf, "effective_height_m")
    _add_occluders(parts_gdf, "height")

    filtered_buildings: list[dict] = []
    occluded_lowrise_removed: list[dict] = []
    if occ_records:
        occ_geoms = [o[0] for o in occ_records]
        occ_tree = STRtree(occ_geoms)
        for b in clean_buildings:
            bh = float(b.get("height_m") or 0.0)
            if bh < 12.0 and b["class"] not in IMPORTANT_CLASSES:
                pt = Point(float(b["px"]), float(b["py"]))
                b_cam_d = 0.5 * (float(b["x"]) + float(b["y"])) - float(b.get("z_anchor", 0.0)) / math.sqrt(2.0)
                occluded_by = None
                for idx_o in occ_tree.query(pt):
                    hull, occ_h, occ_cam_d = occ_records[int(idx_o)]
                    if occ_h >= 24.0 and occ_h >= bh + 15.0 and occ_cam_d < (b_cam_d - 8.0) and hull.contains(pt):
                        occluded_by = occ_h
                        break
                if occluded_by is not None:
                    occluded_lowrise_removed.append({"name": b["name"], "class": b["class"], "height_m": bh, "occluded_by_h": round(occluded_by, 1)})
                    continue
            filtered_buildings.append(b)
    else:
        filtered_buildings = clean_buildings

    filtered_buildings.sort(
        key=lambda b: (1 if b["class"] in IMPORTANT_CLASSES else 0, float(b.get("height_m") or 0.0)),
        reverse=True,
    )

    # Second-source cross-check against high-confidence Overture Places POIs for towers (>= 25 m)
    places_corroborated = 0
    potential_mismatches: list[dict] = []
    if len(bldgs_gdf) > 0 and len(places_gdf) > 0 and "primary_name" in places_gdf.columns:
        p_valid = places_gdf[places_gdf["primary_name"].notna()].copy()
        if "confidence" in p_valid.columns:
            p_valid = p_valid[p_valid["confidence"].fillna(0.0) >= 0.70]
        if len(p_valid) > 0:
            tall_by_id = {str(b["id"]): b for b in filtered_buildings if float(b.get("height_m") or 0.0) >= 25.0}
            b_tall = bldgs_gdf[bldgs_gdf["id"].astype(str).isin(tall_by_id.keys())][["id", "primary_name", "geometry"]].copy()
            if len(b_tall) > 0:
                p_cols = ["primary_name", "geometry"] + (["basic_category"] if "basic_category" in p_valid.columns else []) + (["confidence"] if "confidence" in p_valid.columns else [])
                joined_p = gpd.sjoin(p_valid[p_cols], b_tall, how="inner", predicate="within")
                poi_by_bid: dict[str, list[dict]] = {}
                for _, jrow in joined_p.iterrows():
                    bid_j = str(jrow["id"])
                    poi_by_bid.setdefault(bid_j, []).append({
                        "name": _clean_str(jrow.get("primary_name_left")) or "",
                        "cat": (_clean_str(jrow.get("basic_category")) or "").lower(),
                        "conf": round(float(jrow.get("confidence") or 0.0), 2),
                    })
                sig_cats = ("hotel", "hospital", "museum", "university", "stadium", "government", "courthouse", "college", "bank")
                for bid_j, b_info in tall_by_id.items():
                    pois = poi_by_bid.get(bid_j) or []
                    if not pois:
                        continue
                    b_tokens = {w for w in re.findall(r"[a-z0-9]+", b_info["name"].lower()) if len(w) >= 4 and w not in audit_stopwords}
                    matched = any(
                        bool(b_tokens & {w for w in re.findall(r"[a-z0-9]+", pr["name"].lower()) if len(w) >= 4})
                        for pr in pois
                    )
                    if matched:
                        places_corroborated += 1
                    else:
                        major_pois = [pr for pr in pois if any(sc in pr["cat"] for sc in sig_cats)]
                        if major_pois:
                            potential_mismatches.append({
                                "building_name": b_info["name"],
                                "height_m": b_info["height_m"],
                                "high_conf_pois": major_pois[:4],
                            })

    clean_buildings = filtered_buildings

    # 2. Project major roads from GPKG into canvas pixel coordinates
    rb = city_meta.get("rendered_bounds_px")
    if rb and len(rb) == 4:
        rb_x0, rb_y0, rb_x1, rb_y1 = (float(v) for v in rb)
        canvas_margin_box = box(rb_x0 - 64.0, rb_y0 - 64.0, rb_x1 + 64.0, rb_y1 + 64.0)
        visible_box = box(rb_x0, rb_y0, rb_x1, rb_y1)
        safe_label_box = box(rb_x0 + 180.0, rb_y0 + 180.0, rb_x1 - 180.0, rb_y1 - 180.0)
    else:
        canvas_margin_box = box(-64.0, -64.0, canvas_px + 64.0, canvas_px + 64.0)
        visible_box = box(0.0, 0.0, canvas_px, canvas_px)
        safe_label_box = box(180.0, 180.0, canvas_px - 180.0, canvas_px - 180.0)

    grouped: dict[str, dict] = {}
    if len(roads_gdf) > 0:
        major_gdf = roads_gdf[roads_gdf["network_group"] == "road_major"]
        for _, row in major_gdf.iterrows():
            raw_name = _clean_str(row.get("primary_name"))
            if not raw_name:
                continue
            canon_name = _canonical_road_name(raw_name, road_name_aliases)
            r_cls = (_clean_str(row.get("class")) or "secondary").lower()
            if r_cls not in _CLASS_PRIORITY:
                r_cls = "secondary"

            for ln in _extract_lines(row.geometry):
                wxs, wys = _densify_line(ln, step_m=15.0)
                wzs = sample_z_rel(wxs, wys)
                pxs, pys = project_rel_xyz(wxs - cx, wys - cy, wzs, proj)
                px_line = LineString(zip(pxs.tolist(), pys.tolist()))
                clipped = px_line.intersection(canvas_margin_box)
                lines_clipped = _extract_lines(clipped)
                if not lines_clipped:
                    continue

                entry = grouped.setdefault(
                    canon_name,
                    {"name": canon_name, "road_class": r_cls, "lines": []},
                )
                if _CLASS_PRIORITY[r_cls] > _CLASS_PRIORITY[entry["road_class"]]:
                    entry["road_class"] = r_cls
                entry["lines"].extend(lines_clipped)

    major_roads_out: list[dict] = []
    used_ids: set[str] = set()
    for canon_name, info in grouped.items():
        merged = linemerge(info["lines"])
        merged_lines = _extract_lines(merged) or info["lines"]
        merged_lines = [ln.simplify(1.2, preserve_topology=False) for ln in merged_lines]

        vis_lines: list[LineString] = []
        vis_len = 0.0
        for ln in merged_lines:
            vis = ln.intersection(visible_box)
            v_parts = _extract_lines(vis)
            vis_lines.extend(v_parts)
            vis_len += sum(p.length for p in v_parts)

        if vis_len < 80.0 or not vis_lines:
            continue

        safe_lines: list[LineString] = []
        for ln in vis_lines:
            safe_lines.extend(_extract_lines(ln.intersection(safe_label_box)))

        anchor_pool = safe_lines if safe_lines else vis_lines
        best_ln = max(anchor_pool, key=lambda g: g.length)
        mid_pt = best_ln.interpolate(best_ln.length * 0.5)

        road_id = _slugify(canon_name)
        suffix = 2
        while road_id in used_ids:
            road_id = f"{_slugify(canon_name)}-{suffix}"
            suffix += 1
        used_ids.add(road_id)

        polylines = [
            [[round(float(x), 1), round(float(y), 1)] for x, y in ln.coords]
            for ln in merged_lines
            if len(ln.coords) >= 2
        ]
        major_roads_out.append(
            {
                "id": road_id,
                "name": canon_name,
                "label": _compact_road_label(canon_name),
                "road_class": info["road_class"],
                "length_px": round(float(vis_len), 1),
                "label_point": [round(float(mid_pt.x), 1), round(float(mid_pt.y), 1)],
                "polylines": polylines,
            }
        )

    major_roads_out.sort(
        key=lambda r: (_CLASS_PRIORITY.get(r["road_class"], 0), r["length_px"]),
        reverse=True,
    )

    # 3. Project curated neighborhood anchors (if neighborhoods.json sits next to config)
    neighborhoods_out: list[dict] = []
    cfg_path_raw = cfg.get("_config_path")
    if cfg_path_raw:
        nbhd_path = Path(cfg_path_raw).parent / "neighborhoods.json"
        if nbhd_path.exists():
            nbhd_raw = json.loads(nbhd_path.read_text(encoding="utf-8"))
            wgs_to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
            margin_px = 48.0
            nb_x0, nb_y0, nb_x1, nb_y1 = (float(v) for v in rb) if (rb and len(rb) == 4) else (0.0, 0.0, canvas_px, canvas_px)
            rendered_cell_set = set(rendered_cells) if rendered_cells else None
            cell_px_meta = int(city_meta.get("cell_px", 0))
            for item in nbhd_raw:
                name = _clean_str(item.get("name"))
                if not name or "lat" not in item or "lon" not in item:
                    continue
                wx, wy = wgs_to_metric.transform(float(item["lon"]), float(item["lat"]))
                z_rel = float(sample_z_rel(np.array([wx]), np.array([wy]))[0]) + 12.0
                px_arr, py_arr = project_rel_xyz(
                    np.array([wx - cx]),
                    np.array([wy - cy]),
                    np.array([z_rel]),
                    proj,
                )
                px_v = float(px_arr[0])
                py_v = float(py_arr[0])
                if not ((nb_x0 + margin_px) <= px_v <= (nb_x1 - margin_px) and (nb_y0 + margin_px) <= py_v <= (nb_y1 - margin_px)):
                    continue
                if rendered_cell_set is not None and cell_px_meta > 0:
                    if (int(math.floor(px_v / cell_px_meta)), int(math.floor(py_v / cell_px_meta))) not in rendered_cell_set:
                        continue
                tier = str(item.get("tier") or "district").strip().lower()
                if tier not in ("major", "district"):
                    tier = "district"
                neighborhoods_out.append(
                    {
                        "id": str(item.get("id") or f"nbhd-{len(neighborhoods_out)}"),
                        "name": name,
                        "tier": tier,
                        "px": round(px_v, 1),
                        "py": round(py_v, 1),
                    }
                )

    if use_sector_cache:
        sector_cells_meta = int(city_meta.get("sector_cells", chunk_cfg.get("sector_cells", 8)))
        cell_px_meta = int(city_meta.get("cell_px", chunk_cfg.get("cell_px", 2048)))
        sec_span_px = sector_cells_meta * cell_px_meta
        places_dir = city_tiles_root / "places"
        places_dir.mkdir(parents=True, exist_ok=True)
        shard_buckets: dict[str, dict] = {}
        for sid in city_meta.get("rendered_sectors") or []:
            sx, sy = parse_sector_id(sid, cfg)
            shard_buckets[sid] = {
                "sx": sx,
                "sy": sy,
                "bounds_px": [sx * sec_span_px, sy * sec_span_px, min(int(canvas_px), (sx + 1) * sec_span_px), min(int(canvas_px), (sy + 1) * sec_span_px)],
                "buildings": [],
                "major_roads": [],
            }
        for b in clean_buildings:
            bsx = int(math.floor(float(b["px"]) / sec_span_px))
            bsy = int(math.floor(float(b["py"]) / sec_span_px))
            sid_b = f"s_{bsx}_{bsy}"
            if sid_b in shard_buckets:
                shard_buckets[sid_b]["buildings"].append(b)
        for r in major_roads_out:
            lp = r.get("label_point") or [0.0, 0.0]
            rsx = int(math.floor(float(lp[0]) / sec_span_px))
            rsy = int(math.floor(float(lp[1]) / sec_span_px))
            sid_r = f"s_{rsx}_{rsy}"
            if sid_r in shard_buckets:
                shard_buckets[sid_r]["major_roads"].append(r)
            elif shard_buckets:
                # Assign to nearest rendered sector if label falls slightly across seam
                rbox = box(lp[0] - 256, lp[1] - 256, lp[0] + 256, lp[1] + 256)
                for sid_k, bucket in shard_buckets.items():
                    if rbox.intersects(box(*bucket["bounds_px"])):
                        bucket["major_roads"].append(r)
                        break

        sector_shards_index: dict[str, dict] = {}
        for sid, bucket in sorted(shard_buckets.items()):
            shard_file = f"places/{sid}.json"
            atomic_write_json(
                places_dir / f"{sid}.json",
                {
                    "sector_id": sid,
                    "bounds_px": bucket["bounds_px"],
                    "buildings": bucket["buildings"],
                    "major_roads": bucket["major_roads"],
                },
                compact=True,
            )
            sector_shards_index[sid] = {
                "id": sid,
                "sx": bucket["sx"],
                "sy": bucket["sy"],
                "bounds_px": bucket["bounds_px"],
                "file": shard_file,
                "buildings_count": len(bucket["buildings"]),
                "major_roads_count": len(bucket["major_roads"]),
            }

        updated_payload = {
            "sharded": True,
            "search_index": "search_index.json",
            "landmarks": landmarks,
            "neighborhoods": neighborhoods_out,
            "buildings_total": sum(len(b["buildings"]) for b in shard_buckets.values()),
            "major_roads_total": sum(len(b["major_roads"]) for b in shard_buckets.values()),
            "sector_shards": sector_shards_index,
            "buildings": [],
            "major_roads": [],
        }
    else:
        updated_payload = {
            "sharded": False,
            "search_index": "search_index.json",
            "landmarks": landmarks,
            "neighborhoods": neighborhoods_out,
            "buildings": clean_buildings,
            "major_roads": major_roads_out,
        }
    atomic_write_json(places_path, updated_payload, indent=2)

    search_index_payload = build_search_index_payload(clean_buildings, major_roads_out, city_meta)
    search_index_path = city_tiles_root / "search_index.json"
    atomic_write_json(search_index_path, search_index_payload, compact=True)

    audit_payload = {
        "reanchored_towers_count": len(reanchored_towers),
        "reanchored_towers_sample": reanchored_towers[:25],
        "occluded_lowrise_removed_count": len(occluded_lowrise_removed),
        "occluded_lowrise_removed": occluded_lowrise_removed,
        "places_corroborated_tall_buildings": places_corroborated,
        "potential_mismatches": potential_mismatches,
    }
    audit_path = resolve_path(f"output/previews/{cfg['project_id']}_label_audit.json")
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(audit_path, audit_payload, indent=2)

    ambient_summary: dict[str, Any] | None = None
    try:
        from rendering.export_ambient import export_city_ambient

        ambient_summary = export_city_ambient(cfg, city_tiles_root, style=style)
    except Exception as exc:
        print(f"Warning: skipped ambient.json export ({exc})")

    summary = {
        "landmark_projection_max_err_px": round(max_lm_err, 4),
        "raw_buildings": len(raw_buildings),
        "clean_buildings": len(clean_buildings),
        "removed_bad_buildings": len(raw_buildings) - len(clean_buildings),
        "reanchored_towers": len(reanchored_towers),
        "occluded_lowrise_removed": len(occluded_lowrise_removed),
        "places_corroborated": places_corroborated,
        "potential_mismatches": len(potential_mismatches),
        "major_roads": len(major_roads_out),
        "neighborhoods": len(neighborhoods_out),
        "search_index_items": len(search_index_payload["items"]),
        "ambient_summary": ambient_summary,
    }
    print(
        f"Updated overlays in {places_path}: "
        f"{summary['clean_buildings']} named buildings "
        f"(reanchored {summary['reanchored_towers']} towers, hid {summary['occluded_lowrise_removed']} occluded low-rise, "
        f"places corroborated {summary['places_corroborated']}, mismatches {summary['potential_mismatches']}), "
        f"{summary['major_roads']} major roads, "
        f"{summary['neighborhoods']} neighborhoods, "
        f"search_index={summary['search_index_items']} items, "
        f"landmark check max_err={summary['landmark_projection_max_err_px']} px"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Sanitize places.json and project major roads")
    parser.add_argument("--config", default=None, help="Path to city YAML config (optional with --search-index-only)")
    parser.add_argument("--city-id", required=True, help="Web city identifier under output/tiles/")
    parser.add_argument(
        "--search-index-only",
        action="store_true",
        help="Rebuild search_index.json strictly from existing places.json (+ sector shards) without GIS deps",
    )
    parser.add_argument(
        "--ambient-only",
        action="store_true",
        help="Rebuild ambient.json only (cemeteries, ponds, parks, fountains, trails, signatures)",
    )
    parser.add_argument(
        "--refresh-landmarks",
        action="store_true",
        help="Re-validate and re-project curated landmarks.json against rendered DEMs",
    )
    parser.add_argument(
        "--sync-meta",
        action="store_true",
        help="Sync z_min_m, z_mean_rel_m, ground_msl_m, iso_standoff_dist_m, attribution, and drop counts.trees",
    )
    parser.add_argument("--style", default="ligne_claire", help="Style folder for rendered cell discovery (default: ligne_claire)")
    args = parser.parse_args()

    if args.search_index_only:
        city_tiles_root = REPO_ROOT / "output" / "tiles" / args.city_id
        rebuild_search_index_from_tiles(city_tiles_root)
        return

    if not args.config:
        parser.error("--config is required unless --search-index-only is set.")

    from engine import load_config, resolve_path

    cfg = load_config(args.config)
    city_tiles_root = resolve_path(f"output/tiles/{args.city_id}")
    if args.ambient_only:
        from rendering.export_ambient import export_city_ambient

        export_city_ambient(cfg, city_tiles_root, style=args.style)
        return
    update_city_overlays(
        cfg,
        city_tiles_root,
        refresh_landmarks=args.refresh_landmarks,
        sync_meta=args.sync_meta,
        style=args.style,
    )


if __name__ == "__main__":
    main()
