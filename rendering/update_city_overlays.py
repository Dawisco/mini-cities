"""Sanitize places.json building names and project major_roads into city pixel space."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
from pyproj import Transformer
import rasterio
from shapely.geometry import LineString, MultiLineString, MultiPoint, Point, box
from shapely.ops import linemerge
from shapely.strtree import STRtree

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json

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
    "atlanta",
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


def _clean_str(val) -> str | None:
    """Return stripped string or None for null/NaN/empty placeholder values."""
    if val is None:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "n/a", "<na>"):
        return None
    return s


def _canonical_road_name(raw_name: str) -> str:
    """Normalize minor Overture spelling variants (e.g. Junior vs Jr.) for grouping."""
    name = re.sub(r"\s+", " ", raw_name.strip())
    name = re.sub(r"\bMartin Luther King\s+(?:Junior|Jr\.?)\b", "Martin Luther King Jr", name, flags=re.IGNORECASE)
    name = re.sub(r"\bIvan Allen\s+(?:Junior|Jr\.?)\b", "Ivan Allen Jr", name, flags=re.IGNORECASE)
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


def _load_dem_sampler(dem_path: Path, crs_metric: str):
    """Load DEM matching export_scene.py smoothing and return sample_z_rel(xs, ys)."""
    with rasterio.open(dem_path) as dem_src:
        dem_arr = dem_src.read(1).astype(np.float64)
        dem_nodata = dem_src.nodata
        valid_mask = (
            np.isfinite(dem_arr)
            if dem_nodata is None
            else (np.isfinite(dem_arr) & (dem_arr != dem_nodata))
        )
        z_min_m = float(dem_arr[valid_mask].min()) if valid_mask.any() else 0.0
        z_mean_rel = float(dem_arr[valid_mask].mean() - z_min_m) if valid_mask.any() else 10.0
        dem_clean = np.where(valid_mask, dem_arr - z_min_m, z_mean_rel)
        for _ in range(2):
            p = np.pad(dem_clean, 1, mode="edge")
            dem_clean = (
                p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
                + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
                + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
            ) / 9.0
        dem_crs = str(dem_src.crs)
        dem_inv = ~dem_src.transform
        dem_h, dem_w = dem_clean.shape

    to_dem = Transformer.from_crs(crs_metric, dem_crs, always_xy=True)

    def sample_z_rel(world_xs: np.ndarray, world_ys: np.ndarray) -> np.ndarray:
        if len(world_xs) == 0:
            return np.array([], dtype=float)
        dxs, dys = to_dem.transform(world_xs, world_ys)
        cols, rows = dem_inv * (np.asarray(dxs), np.asarray(dys))
        c0 = np.clip(np.floor(cols).astype(int), 0, dem_w - 2)
        r0 = np.clip(np.floor(rows).astype(int), 0, dem_h - 2)
        fc = np.clip(cols - c0, 0.0, 1.0)
        fr = np.clip(rows - r0, 0.0, 1.0)
        v00 = dem_clean[r0, c0]
        v10 = dem_clean[r0, c0 + 1]
        v01 = dem_clean[r0 + 1, c0]
        v11 = dem_clean[r0 + 1, c0 + 1]
        return (1.0 - fr) * ((1.0 - fc) * v00 + fc * v10) + fr * ((1.0 - fc) * v01 + fc * v11)

    return sample_z_rel


def _project_xyz(x_rel: np.ndarray, y_rel: np.ndarray, z_rel: np.ndarray, proj: dict) -> tuple[np.ndarray, np.ndarray]:
    ox, oy = proj["origin_px"]
    dx = proj["dx_per_m"]
    dy = proj["dy_per_m"]
    dz = proj["dz_per_m"]
    px = ox + dx[0] * x_rel + dy[0] * y_rel + dz[0] * z_rel
    py = oy + dx[1] * x_rel + dy[1] * y_rel + dz[1] * z_rel
    return px, py


def _verify_landmark_projection(landmarks: list[dict], proj: dict) -> float:
    """Verify linear camera_projection matches Blender world_to_camera_view within < 0.75 px."""
    max_err = 0.0
    for lm in landmarks:
        if not all(k in lm for k in ("x_rel", "y_rel", "z_rel", "px", "py")):
            continue
        px_calc, py_calc = _project_xyz(
            np.array([float(lm["x_rel"])]),
            np.array([float(lm["y_rel"])]),
            np.array([float(lm["z_rel"])]),
            proj,
        )
        err = max(abs(float(px_calc[0]) - float(lm["px"])), abs(float(py_calc[0]) - float(lm["py"])))
        max_err = max(max_err, err)
    if max_err >= 0.75:
        raise RuntimeError(
            f"camera_projection alignment check failed: max landmark error {max_err:.3f} px >= 0.75 px"
        )
    return max_err


def _extract_lines(geom) -> list[LineString]:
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


def _densify_line(line: LineString, step_m: float = 15.0) -> tuple[np.ndarray, np.ndarray]:
    length = line.length
    if length <= step_m or length == 0.0:
        coords = list(line.coords)
    else:
        n_steps = max(2, int(np.ceil(length / step_m)) + 1)
        coords = [(pt.x, pt.y) for pt in (line.interpolate(d) for d in np.linspace(0.0, length, n_steps))]
    arr = np.asarray(coords, dtype=float)
    return arr[:, 0], arr[:, 1]


def update_city_overlays(cfg: dict, city_tiles_root: Path) -> dict:
    """Sanitize places.json buildings and add projected major_roads from GPKG + DEM."""
    meta_path = city_tiles_root / "city_meta.json"
    places_path = city_tiles_root / "places.json"
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    places_data = json.loads(places_path.read_text(encoding="utf-8"))

    landmarks = places_data.get("landmarks", [])
    proj = city_meta["camera_projection"]
    max_lm_err = _verify_landmark_projection(landmarks, proj)

    gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
    dem_path = resolve_path(cfg["outputs"]["dem"])
    crs_metric = city_meta["crs_metric"]
    cx, cy = city_meta["origin_utm"]
    canvas_px = float(city_meta["canvas_px"])

    sample_z_rel = _load_dem_sampler(dem_path, crs_metric)
    avail_layers = {r[0] for r in pyogrio.list_layers(gpkg_path)}
    bldgs_gdf = gpd.read_file(gpkg_path, layer="buildings").to_crs(crs_metric) if "buildings" in avail_layers else gpd.GeoDataFrame()
    parts_gdf = gpd.read_file(gpkg_path, layer="building_parts").to_crs(crs_metric) if "building_parts" in avail_layers else gpd.GeoDataFrame()
    places_gdf = gpd.read_file(gpkg_path, layer="places").to_crs(crs_metric) if "places" in avail_layers else gpd.GeoDataFrame()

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

    raw_buildings = places_data.get("buildings", [])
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
            px_n, py_n = _project_xyz(np.array([x_rel]), np.array([y_rel]), np.array([z_anc]), proj)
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
                pxs, pys = _project_xyz(x_all, y_all, z_all, proj)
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
                    b_tokens = {w for w in re.findall(r"[a-z0-9]+", b_info["name"].lower()) if len(w) >= 4 and w not in _AUDIT_STOPWORDS}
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
    roads_gdf = gpd.read_file(gpkg_path, layer="roads").to_crs(crs_metric)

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
            canon_name = _canonical_road_name(raw_name)
            r_cls = (_clean_str(row.get("class")) or "secondary").lower()
            if r_cls not in _CLASS_PRIORITY:
                r_cls = "secondary"

            for ln in _extract_lines(row.geometry):
                wxs, wys = _densify_line(ln, step_m=15.0)
                wzs = sample_z_rel(wxs, wys)
                pxs, pys = _project_xyz(wxs - cx, wys - cy, wzs, proj)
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
            for item in nbhd_raw:
                name = _clean_str(item.get("name"))
                if not name or "lat" not in item or "lon" not in item:
                    continue
                wx, wy = wgs_to_metric.transform(float(item["lon"]), float(item["lat"]))
                z_rel = float(sample_z_rel(np.array([wx]), np.array([wy]))[0]) + 12.0
                px_arr, py_arr = _project_xyz(
                    np.array([wx - cx]),
                    np.array([wy - cy]),
                    np.array([z_rel]),
                    proj,
                )
                px_v = float(px_arr[0])
                py_v = float(py_arr[0])
                if margin_px <= px_v <= (canvas_px - margin_px) and margin_px <= py_v <= (canvas_px - margin_px):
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

    updated_payload = {
        "landmarks": landmarks,
        "neighborhoods": neighborhoods_out,
        "buildings": clean_buildings,
        "major_roads": major_roads_out,
    }
    atomic_write_json(places_path, updated_payload, indent=2)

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
    }
    print(
        f"Updated overlays in {places_path}: "
        f"{summary['clean_buildings']} named buildings "
        f"(reanchored {summary['reanchored_towers']} towers, hid {summary['occluded_lowrise_removed']} occluded low-rise, "
        f"places corroborated {summary['places_corroborated']}, mismatches {summary['potential_mismatches']}), "
        f"{summary['major_roads']} major roads, "
        f"{summary['neighborhoods']} neighborhoods, "
        f"landmark check max_err={summary['landmark_projection_max_err_px']} px"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Sanitize places.json and project major roads")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--city-id", required=True, help="Web city identifier under output/tiles/")
    args = parser.parse_args()

    cfg = load_config(args.config)
    city_tiles_root = resolve_path(f"output/tiles/{args.city_id}")
    update_city_overlays(cfg, city_tiles_root)


if __name__ == "__main__":
    main()
