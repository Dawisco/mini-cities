"""Building footprint, LiDAR height/penthouse, hero archetype, and roof-prop export."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Callable

import geopandas as gpd
import numpy as np
from pyproj import Transformer
from shapely.geometry import MultiPolygon, Point, Polygon, box

from engine import resolve_path
from engine.acquisition.fetch_osm_tags import load_cached_osm_for_bbox, match_osm_tags_to_buildings
from rendering.geometry.geom_helpers import _clean_str, _col_list, _polygon_to_dict


def export_buildings(
    *,
    cfg: dict,
    crs_metric: str,
    cx: float,
    cy: float,
    z_min_m: float,
    z_mean_rel: float,
    traffic_only: bool,
    read_layer: Callable[..., gpd.GeoDataFrame],
    sample_z_rel: Callable,
    sample_dsm_abs: Callable,
    sample_naip_rgbnir: Callable,
    sample_poly_grid: Callable,
    classify_naip_roof: Callable[[float, float, float, float], str],
    dsm_available: bool,
    naip_available: bool,
    clip_bounds_metric: tuple[float, float, float, float] | None = None,
    theme_park_union=None,
) -> dict[str, Any]:
    """Export buildings, 3D building parts, hero special landmarks, and named buildings."""
    if traffic_only:
        return {
            "buildings": [],
            "building_parts": [],
            "special_landmarks": [],
            "named_buildings": [],
            "building_polys_for_trees": [],
            "point_landmark_defs": [],
            "lidar_height_upgraded": 0,
            "lidar_penthouse_count": 0,
            "roof_prop_total": 0,
            "roof_style_counts": {},
            "roof_prop_kinds": {},
            "hero_tag_counts": {},
            "osm_stats": {},
        }

    buildings_gdf = read_layer("buildings")
    parts_gdf = read_layer("building_parts")
    dsm_arr = True if dsm_available else None
    naip_bands = True if naip_available else None
    _sample_dsm_abs = sample_dsm_abs
    _sample_naip_rgbnir = sample_naip_rgbnir
    _sample_poly_grid = sample_poly_grid
    _classify_naip_roof = classify_naip_roof

    # Load locally cached OSM architectural tags (offline-only, zero network calls)
    osm_tags_by_bid: dict[str, dict[str, Any]] = {}
    osm_stats: dict[str, int] = {"records": 0, "matched": 0, "named": 0, "wall_color": 0, "facade_style": 0, "roof_style": 0, "roof_shape": 0}
    project_id = str(cfg.get("base_project_id") or cfg.get("project_id") or "")
    if project_id and len(buildings_gdf) > 0:
        if clip_bounds_metric is not None:
            bx0, by0, bx1, by1 = clip_bounds_metric
        else:
            bx0, by0, bx1, by1 = (float(v) for v in buildings_gdf.total_bounds)
        tf_to_ll = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
        corners_ll = [tf_to_ll.transform(x, y) for x in (bx0, bx1) for y in (by0, by1)]
        lons_ll = [c[0] for c in corners_ll]
        lats_ll = [c[1] for c in corners_ll]
        bbox_wgs84 = (min(lons_ll), min(lats_ll), max(lons_ll), max(lats_ll))
        osm_records = load_cached_osm_for_bbox(project_id, bbox_wgs84)
        osm_stats["records"] = len(osm_records)
        if osm_records:
            osm_tags_by_bid = match_osm_tags_to_buildings(buildings_gdf, osm_records, crs_metric)
            osm_stats["matched"] = len(osm_tags_by_bid)
            for td in osm_tags_by_bid.values():
                for k in ("name", "wall_color", "facade_style", "roof_style", "roof_shape"):
                    if td.get(k):
                        sk = "named" if k == "name" else k
                        osm_stats[sk] += 1

    # Pre-index child building_parts by parent building_id so hero towers get exact top anchors
    part_parent_indices: set = set()
    hero_top_by_bid: dict[str, dict] = {}
    if len(buildings_gdf) > 0 and len(parts_gdf) > 0:
        p_pts = parts_gdf[["geometry"]].copy()
        p_pts["geometry"] = p_pts.geometry.representative_point()
        joined = gpd.sjoin(p_pts, buildings_gdf[["geometry"]], how="inner", predicate="within")
        part_parent_indices = set(joined["index_right"].unique().tolist())

        if "building_id" in parts_gdf.columns:
            for p_geom, bid_raw, raw_ph in zip(
                parts_gdf.geometry.tolist(),
                _col_list(parts_gdf, "building_id"),
                _col_list(parts_gdf, "height"),
            ):
                bid_p = _clean_str(bid_raw)
                if not bid_p or p_geom is None or p_geom.is_empty:
                    continue
                if raw_ph is None or not np.isfinite(raw_ph) or float(raw_ph) <= 0.0:
                    continue
                ph_val = float(raw_ph)
                prev = hero_top_by_bid.get(bid_p)
                if prev is None or ph_val > prev["h"]:
                    pc = p_geom.centroid
                    hero_top_by_bid[bid_p] = {
                        "wx": float(pc.x),
                        "wy": float(pc.y),
                        "h": ph_val,
                        "r": float(np.sqrt(max(12.0, p_geom.area) / np.pi)),
                    }

    # Load per-city hero building archetypes & point landmarks from config
    heroes_cfg = {}
    heroes_rel = cfg.get("heroes_file")
    if heroes_rel:
        hp = resolve_path(heroes_rel)
        if hp.exists():
            heroes_cfg = json.loads(hp.read_text(encoding="utf-8"))
    building_hero_rules = heroes_cfg.get("building_heroes", [])
    point_landmark_defs = heroes_cfg.get("point_landmarks", [])

    # Pre-project coordinate-based hero rules to crs_metric and find single best building per rule
    coord_rule_winner: dict[Any, dict] = {}
    if building_hero_rules and len(buildings_gdf) > 0:
        tf_to_m = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)
        for r_idx, rule in enumerate(building_hero_rules):
            if rule.get("lon") is None or rule.get("lat") is None:
                continue
            hx, hy = tf_to_m.transform(float(rule["lon"]), float(rule["lat"]))
            h_pt = Point(hx, hy)
            max_d = float(rule.get("max_dist_m", 10.0))
            best_idx = None
            best_key = (2, 1e12, -0.0)
            for idx_b, geom_b in zip(buildings_gdf.index.tolist(), buildings_gdf.geometry.tolist()):
                if geom_b is None or geom_b.is_empty:
                    continue
                if geom_b.contains(h_pt):
                    cand_key = (0, 0.0, -float(geom_b.area))
                else:
                    d_val = float(geom_b.distance(h_pt))
                    if d_val > max_d:
                        continue
                    cand_key = (1, d_val, -float(geom_b.area))
                if cand_key < best_key:
                    best_key = cand_key
                    best_idx = idx_b
            if best_idx is not None and best_idx not in coord_rule_winner:
                coord_rule_winner[best_idx] = rule

    def _palette_idx(key: str) -> int:
        digest = hashlib.md5(key.encode("utf-8")).digest()
        return int(digest[0])

    buildings_out: list[dict] = []
    special_landmarks: list[dict] = []
    named_buildings_out: list[dict] = []
    seen_named_ids: set[str] = set()
    suppress_part_bldg_ids: set[str] = set()
    part_overrides_by_bid: dict[str, dict[str, Any]] = {}
    hero_tag_counts: dict[str, int] = {}
    building_polys_for_trees: list = []
    lidar_height_upgraded = 0
    lidar_penthouse_count = 0
    roof_style_counts: dict[str, int] = {}
    roof_prop_kinds: dict[str, int] = {}
    roof_prop_total = 0

    prop_rng = np.random.default_rng(1042)

    for (
        idx,
        b_geom,
        b_eff_h,
        b_h,
        b_id_raw,
        b_name_raw,
        b_cls_raw,
        b_sub_raw,
        b_roof_raw,
        b_h_src_raw,
    ) in zip(
        buildings_gdf.index.tolist(),
        buildings_gdf.geometry.tolist(),
        _col_list(buildings_gdf, "effective_height_m"),
        _col_list(buildings_gdf, "height"),
        _col_list(buildings_gdf, "id"),
        _col_list(buildings_gdf, "primary_name"),
        _col_list(buildings_gdf, "class"),
        _col_list(buildings_gdf, "subtype"),
        _col_list(buildings_gdf, "roof_shape"),
        _col_list(buildings_gdf, "height_source"),
    ):
        geom = b_geom.simplify(0.35, preserve_topology=True)
        polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else [])
        eff_h = float(b_eff_h or b_h or 7.0)
        b_id = str(b_id_raw or f"b_{idx}")
        b_name = _clean_str(b_name_raw)
        osm_meta = osm_tags_by_bid.get(b_id) or {}
        if not b_name and osm_meta.get("name"):
            b_name = str(osm_meta["name"]).strip()
        b_cls = (_clean_str(b_cls_raw) or "").lower()
        b_sub = (_clean_str(b_sub_raw) or "").lower()
        b_roof = (_clean_str(b_roof_raw) or "").lower()
        h_src = str(b_h_src_raw or "")
        has_parts = idx in part_parent_indices
        pal_i = _palette_idx(b_id)

        lname = (b_name or "").lower()
        matched_rule: dict | None = coord_rule_winner.get(idx)
        if matched_rule is None and lname and building_hero_rules:
            for rule in building_hero_rules:
                inc = rule.get("name_contains") or []
                if not inc:
                    continue
                exc = rule.get("exclude_contains") or []
                if any(k in lname for k in inc) and not any(ex in lname for ex in exc):
                    matched_rule = rule
                    break

        landmark_tag = str(matched_rule.get("archetype") or "") if matched_rule else ""
        if matched_rule and matched_rule.get("suppress_parts"):
            suppress_part_bldg_ids.add(b_id)

        # Precedence: heroes.json > OSM tags > NAIP/Overture defaults
        eff_wall_color = (
            str(matched_rule["wall_color"])
            if (matched_rule and matched_rule.get("wall_color"))
            else (str(osm_meta["wall_color"]) if osm_meta.get("wall_color") else None)
        )
        eff_facade_style = (
            str(matched_rule["facade_style"])
            if (matched_rule and matched_rule.get("facade_style"))
            else (str(osm_meta["facade_style"]) if osm_meta.get("facade_style") else None)
        )
        hero_roof_style = (
            str(matched_rule["roof_style"])
            if (matched_rule and matched_rule.get("roof_style"))
            else (str(osm_meta["roof_style"]) if osm_meta.get("roof_style") else None)
        )
        hero_roof_shape = (
            str(matched_rule["roof_shape"]).lower()
            if (matched_rule and matched_rule.get("roof_shape"))
            else (str(osm_meta["roof_shape"]).lower() if osm_meta.get("roof_shape") else None)
        )
        if any((landmark_tag, eff_wall_color, eff_facade_style, hero_roof_style, hero_roof_shape)):
            part_overrides_by_bid[b_id] = {
                "landmark_tag": landmark_tag,
                "wall_color": eff_wall_color,
                "facade_style": eff_facade_style,
                "roof_style": hero_roof_style,
                "roof_shape": hero_roof_shape,
            }

        if landmark_tag:
            hero_tag_counts[landmark_tag] = hero_tag_counts.get(landmark_tag, 0) + 1
        elif matched_rule and matched_rule.get("model_file"):
            hero_tag_counts["glb_model"] = hero_tag_counts.get("glb_model", 0) + 1

        # Render Tier 3 .glb drop-in models or Ferris wheels / footprint-replacing hero structures
        if matched_rule and matched_rule.get("replace_footprint") and polys:
            p0 = max(polys, key=lambda g: g.area)
            sample_pts = list(p0.exterior.coords) + [(p0.centroid.x, p0.centroid.y)]
            zs = sample_z_rel([pt[0] for pt in sample_pts], [pt[1] for pt in sample_pts])
            z_base = float(zs.min()) if len(zs) else z_mean_rel
            mrr = p0.minimum_rotated_rectangle
            mrr_pts = list(mrr.exterior.coords)
            e0 = (mrr_pts[1][0] - mrr_pts[0][0], mrr_pts[1][1] - mrr_pts[0][1])
            e1 = (mrr_pts[2][0] - mrr_pts[1][0], mrr_pts[2][1] - mrr_pts[1][1])
            long_e = e0 if np.hypot(*e0) >= np.hypot(*e1) else e1
            angle_rad = float(np.arctan2(long_e[1], long_e[0]))
            c_pt = p0.centroid
            if matched_rule.get("model_file"):
                special_landmarks.append(
                    {
                        "type": "glb_model",
                        "model_file": str(matched_rule["model_file"]),
                        "name": b_name or str(matched_rule.get("name") or ""),
                        "x": round(float(c_pt.x - cx), 3),
                        "y": round(float(c_pt.y - cy), 3),
                        "z_base": round(z_base, 3),
                        "z_offset_m": float(matched_rule.get("z_offset_m", 0.0)),
                        "rotation_deg": float(matched_rule.get("rotation_deg", np.degrees(angle_rad))),
                        "scale": float(matched_rule.get("scale", 1.0)),
                    }
                )
            else:
                special_landmarks.append(
                    {
                        "type": landmark_tag,
                        "name": b_name,
                        "x": round(float(c_pt.x - cx), 3),
                        "y": round(float(c_pt.y - cy), 3),
                        "z_base": round(z_base, 3),
                        "height_m": round(eff_h, 2),
                        "angle_rad": round(angle_rad, 4),
                    }
                )
            building_polys_for_trees.append(p0)
            continue

        for p in polys:
            # Skip tiny wall slivers that would extrude into thin vertical blades
            if p.area < 14.0 or (p.area < 28.0 and eff_h > 15.0):
                continue
            building_polys_for_trees.append(p)
            p_eff_h = eff_h
            if matched_rule and matched_rule.get("height_override_m") is not None:
                p_eff_h = float(matched_rule["height_override_m"])
            in_theme_park = (
                theme_park_union is not None
                and not theme_park_union.is_empty
                and not landmark_tag
                and p.area < 2200.0
                and theme_park_union.contains(p.centroid)
            )
            if in_theme_park and p_eff_h > 9.5:
                p_eff_h = 9.5
            roof_style = None
            lidar_penthouse = None

            if dsm_arr is not None or naip_bands is not None:
                sxs, sys_pts = _sample_poly_grid(p, erode_m=1.5)
                if dsm_arr is not None and len(sxs) > 0 and not in_theme_park and not (matched_rule and matched_rule.get("height_override_m") is not None):
                    dsm_vals, dsm_ok = _sample_dsm_abs(sxs, sys_pts)
                    dem_abs = sample_z_rel(sxs, sys_pts) + z_min_m
                    ndsm = dsm_vals - dem_abs
                    v_mask = dsm_ok & (ndsm >= 2.0) & (ndsm <= 340.0)
                    if int(v_mask.sum()) >= 3:
                        v_ndsm = ndsm[v_mask]
                        v_xs, v_ys = sxs[v_mask], sys_pts[v_mask]
                        p80 = float(np.percentile(v_ndsm, 80))
                        if (h_src != "source_height" or p_eff_h <= 7.5) and p80 >= 5.0:
                            p_eff_h = round(p80, 2)
                            lidar_height_upgraded += 1

                        if p.area > 350.0 and not landmark_tag and b_roof in ("", "flat"):
                            p55 = float(np.percentile(v_ndsm, 55))
                            p95 = float(np.percentile(v_ndsm, 95))
                            hi = v_ndsm >= (p55 + 2.8)
                            if (p95 - p55) >= 3.2 and int(hi.sum()) >= 4:
                                hi_xs, hi_ys = v_xs[hi], v_ys[hi]
                                ph_x = float((hi_xs.min() + hi_xs.max()) * 0.5)
                                ph_y = float((hi_ys.min() + hi_ys.max()) * 0.5)
                                safe_poly = p.buffer(-1.0)
                                if not safe_poly.is_empty:
                                    ph_w = float(np.clip(hi_xs.max() - hi_xs.min() + 1.5, 3.0, 24.0))
                                    ph_d = float(np.clip(hi_ys.max() - hi_ys.min() + 1.5, 3.0, 24.0))
                                    for scale_try in (1.0, 0.78, 0.58):
                                        tw = ph_w * scale_try
                                        td = ph_d * scale_try
                                        if tw < 2.5 or td < 2.5:
                                            continue
                                        ph_box = box(ph_x - tw * 0.5, ph_y - td * 0.5, ph_x + tw * 0.5, ph_y + td * 0.5)
                                        if safe_poly.contains(ph_box):
                                            lidar_penthouse = {
                                                "cx": round(ph_x - cx, 2),
                                                "cy": round(ph_y - cy, 2),
                                                "w": round(tw, 2),
                                                "d": round(td, 2),
                                                "h": round(float(np.clip(p95 - p55, 2.5, 14.0)), 2),
                                            }
                                            lidar_penthouse_count += 1
                                            break

                if naip_bands is not None and len(sxs) > 0:
                    r_b, g_b, b_b, nir_b = _sample_naip_rgbnir(sxs, sys_pts)
                    roof_style = _classify_naip_roof(
                        float(np.median(r_b)),
                        float(np.median(g_b)),
                        float(np.median(b_b)),
                        float(np.median(nir_b)),
                    )
                    roof_style_counts[roof_style] = roof_style_counts.get(roof_style, 0) + 1

            # Precedence: hero/OSM roof_shape > Overture > residential pitched default
            p_roof_shape = hero_roof_shape or b_roof
            if (
                not landmark_tag
                and not p_roof_shape
                and b_cls in {"house", "detached", "residential", "semidetached_house", "terrace", "bungalow"}
                and p.area < 260.0
                and p_eff_h <= 10.5
            ):
                p_roof_shape = "gabled"
            if hero_roof_style:
                roof_style = hero_roof_style

            # Deterministic, building-aligned & quarter-turn rotated rooftop architectural kits
            roof_props: list[dict] = []
            if not landmark_tag and p_roof_shape in ("", "flat") and p.area >= 140.0:
                safe_roof_poly = p.buffer(-2.2)
                if not safe_roof_poly.is_empty:
                    b_rng = np.random.default_rng(int(hashlib.md5(b_id.encode("utf-8")).hexdigest()[:8], 16))
                    mrr = p.minimum_rotated_rectangle
                    mrr_pts = list(mrr.exterior.coords)
                    e0 = (mrr_pts[1][0] - mrr_pts[0][0], mrr_pts[1][1] - mrr_pts[0][1])
                    e1 = (mrr_pts[2][0] - mrr_pts[1][0], mrr_pts[2][1] - mrr_pts[1][1])
                    long_e = e0 if np.hypot(*e0) >= np.hypot(*e1) else e1
                    bldg_ang = float(np.arctan2(long_e[1], long_e[0]))

                    if p.area < 450.0:
                        target_props = int(b_rng.integers(1, 3))
                    elif p.area < 1500.0:
                        target_props = int(b_rng.integers(2, 5))
                    elif p.area < 3500.0:
                        target_props = int(b_rng.integers(4, 7))
                    else:
                        target_props = int(b_rng.integers(7, 11))
                    if b_cls == "parking":
                        target_props = min(3, max(1, target_props // 2))

                    if b_cls == "parking":
                        roof_archetype = "parking_mech"
                    elif b_cls in {"industrial", "warehouse", "transportation", "stadium"}:
                        roof_archetype = "solar_industrial" if (p.area >= 900.0 and b_rng.random() < 0.22) else "industrial"
                    elif b_cls in {"apartments", "residential", "hotel", "dormitory"} and p.area >= 300.0 and b_rng.random() < 0.35:
                        roof_archetype = "terrace"
                    elif p.area >= 900.0 and p_eff_h <= 58.0 and b_rng.random() < 0.18:
                        roof_archetype = "solar_commercial"
                    elif 12.0 <= p_eff_h <= 65.0 and 300.0 <= p.area <= 2400.0 and b_rng.random() < 0.12:
                        roof_archetype = "terrace"
                    elif p.area >= 1200.0 and b_rng.random() < 0.28:
                        roof_archetype = "atrium"
                    elif p_eff_h < 42.0 and p.area >= 240.0 and b_rng.random() < 0.12:
                        roof_archetype = "historic_mech"
                    else:
                        roof_archetype = "office_mech"

                    c_rxs, c_rys = _sample_poly_grid(p, erode_m=2.4)
                    if len(c_rxs) == 0:
                        c_pt_r = p.centroid
                        c_rxs = np.array([c_pt_r.x], dtype=float)
                        c_rys = np.array([c_pt_r.y], dtype=float)

                    if p.area > 1200.0 and len(c_rxs) >= 8 and b_rng.random() < 0.65:
                        n_anc = 1 if p.area < 3000.0 else 2
                        anc_idxs = b_rng.choice(len(c_rxs), size=min(n_anc, len(c_rxs)), replace=False)
                        scores = np.full(len(c_rxs), np.inf, dtype=float)
                        for ai in np.atleast_1d(anc_idxs):
                            dists = np.hypot(c_rxs - c_rxs[int(ai)], c_rys - c_rys[int(ai)])
                            scores = np.minimum(scores, dists)
                        scores = scores + b_rng.uniform(0.0, 18.0, size=len(c_rxs))
                        cand_order = np.argsort(scores)
                    else:
                        cand_order = b_rng.permutation(len(c_rxs))

                    if p.area > 3500.0:
                        min_prop_sep = max(11.0, min(20.0, float(np.sqrt(p.area)) * 0.16))
                    else:
                        min_prop_sep = max(6.5, min(14.0, float(np.sqrt(p.area)) * 0.18))
                    min_prop_sep2 = min_prop_sep * min_prop_sep

                    ph_pad_box = None
                    if lidar_penthouse:
                        ph_wx = lidar_penthouse["cx"] + cx
                        ph_wy = lidar_penthouse["cy"] + cy
                        ph_pad_box = box(
                            ph_wx - lidar_penthouse["w"] * 0.5 - 2.4,
                            ph_wy - lidar_penthouse["d"] * 0.5 - 2.4,
                            ph_wx + lidar_penthouse["w"] * 0.5 + 2.4,
                            ph_wy + lidar_penthouse["d"] * 0.5 + 2.4,
                        )

                    if p.area > 3500.0:
                        prop_dims = {
                            "hvac_bank": (9.2, 6.4, 2.4),
                            "skylight": (12.5, 6.8, 2.0),
                            "bulkhead": (8.2, 6.2, 3.6),
                            "garden": (9.0, 7.0, 0.7),
                            "water_tower": (4.8, 4.8, 4.6),
                            "solar_array": (11.5, 6.2, 0.9),
                        }
                    else:
                        prop_dims = {
                            "hvac_bank": (4.2, 3.0, 1.4),
                            "skylight": (5.6, 3.4, 1.3),
                            "bulkhead": (4.4, 3.4, 2.6),
                            "garden": (5.5, 4.5, 0.6),
                            "water_tower": (3.6, 3.6, 4.2),
                            "solar_array": (6.4, 4.0, 0.8),
                        }
                    placed_world_pts: list[tuple[float, float]] = []
                    solar_q = int(b_rng.integers(0, 4))
                    has_garden = False
                    has_tower = False
                    solar_placed = 0

                    for ci_idx in cand_order:
                        if len(roof_props) >= target_props:
                            break
                        ax = float(c_rxs[int(ci_idx)] + b_rng.uniform(-0.85, 0.85))
                        ay = float(c_rys[int(ci_idx)] + b_rng.uniform(-0.85, 0.85))
                        if ph_pad_box is not None and ph_pad_box.contains(Point(ax, ay)):
                            continue
                        if any((ax - ox) ** 2 + (ay - oy) ** 2 < min_prop_sep2 for ox, oy in placed_world_pts):
                            continue

                        slot_k = len(roof_props)
                        if roof_archetype == "parking_mech":
                            p_kind = "bulkhead" if slot_k % 2 == 0 else "hvac_bank"
                        elif roof_archetype in ("solar_industrial", "solar_commercial"):
                            if solar_placed < 3 and (slot_k == 0 or b_rng.random() < 0.55):
                                p_kind = "solar_array"
                            else:
                                p_kind = "hvac_bank" if slot_k % 2 == 0 else "bulkhead"
                        elif roof_archetype == "industrial":
                            p_kind = "hvac_bank" if b_rng.random() < 0.65 else "bulkhead"
                        elif roof_archetype == "terrace":
                            if not has_garden and slot_k == 0:
                                p_kind = "garden"
                            else:
                                p_kind = "hvac_bank" if slot_k % 2 == 1 else "bulkhead"
                        elif roof_archetype == "atrium":
                            if slot_k % 3 == 0 or (slot_k == 1 and b_rng.random() < 0.5):
                                p_kind = "skylight"
                            else:
                                p_kind = "hvac_bank" if slot_k % 2 == 0 else "bulkhead"
                        elif roof_archetype == "historic_mech":
                            if not has_tower and slot_k == 0:
                                p_kind = "water_tower"
                            else:
                                p_kind = "bulkhead" if slot_k % 2 == 1 else "hvac_bank"
                        else:
                            r_pick = float(b_rng.random())
                            if r_pick < 0.18:
                                p_kind = "skylight"
                            elif r_pick < 0.58:
                                p_kind = "hvac_bank"
                            else:
                                p_kind = "bulkhead"

                        q_turn = solar_q if p_kind == "solar_array" else int(b_rng.integers(0, 4))
                        prop_ang = bldg_ang + q_turn * (np.pi * 0.5)
                        ca_p, sa_p = float(np.cos(prop_ang)), float(np.sin(prop_ang))
                        sw = float(b_rng.uniform(0.82, 1.20))
                        sd = sw if p_kind == "water_tower" else float(b_rng.uniform(0.82, 1.20))
                        bw, bd, bh = prop_dims[p_kind]

                        for s_try in (1.0, 0.74):
                            tw = bw * sw * s_try
                            td = bd * sd * s_try
                            hw, hd = tw * 0.5, td * 0.5
                            corners = [
                                (ax + lx * ca_p - ly * sa_p, ay + lx * sa_p + ly * ca_p)
                                for lx, ly in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd))
                            ]
                            p_box = Polygon(corners)
                            if safe_roof_poly.contains(p_box) and (ph_pad_box is None or not ph_pad_box.intersects(p_box)):
                                placed_world_pts.append((ax, ay))
                                if p_kind == "garden":
                                    has_garden = True
                                elif p_kind == "water_tower":
                                    has_tower = True
                                elif p_kind == "solar_array":
                                    solar_placed += 1
                                roof_prop_kinds[p_kind] = roof_prop_kinds.get(p_kind, 0) + 1
                                roof_props.append(
                                    {
                                        "cx": round(ax - cx, 2),
                                        "cy": round(ay - cy, 2),
                                        "w": round(tw, 2),
                                        "d": round(td, 2),
                                        "h": round(bh, 2),
                                        "angle": round(prop_ang, 4),
                                        "kind": p_kind,
                                        "color_idx": int((pal_i + slot_k) % 4),
                                    }
                                )
                                roof_prop_total += 1
                                break

            # Sample minimum terrain height under footprint corners/centroid so walls stay grounded on slopes
            c_pt = p.centroid
            sample_pts = list(p.exterior.coords) + [(c_pt.x, c_pt.y)]
            zs = sample_z_rel([pt[0] for pt in sample_pts], [pt[1] for pt in sample_pts])
            z_base = float(zs.min()) if len(zs) else z_mean_rel
            c_rel = [round(float(c_pt.x - cx), 3), round(float(c_pt.y - cy), 3)]
            p_shifted = Polygon(
                [(x - cx, y - cy) for x, y in p.exterior.coords],
                [[(x - cx, y - cy) for x, y in r.coords] for r in p.interiors],
            )
            extra = {
                "id": b_id,
                "name": b_name,
                "bldg_class": b_cls,
                "bldg_subtype": b_sub,
                "roof_shape": p_roof_shape,
                "landmark_tag": landmark_tag,
                "centroid_xy": c_rel,
                "height_m": round(p_eff_h, 2),
                "area_m2": round(float(p.area), 1),
                "palette_idx": pal_i,
                "has_parts": has_parts,
            }
            if roof_style:
                extra["roof_style"] = roof_style
            if eff_wall_color:
                extra["wall_color"] = eff_wall_color
            if eff_facade_style:
                extra["facade_style"] = eff_facade_style
            if matched_rule and matched_rule.get("roof_shape"):
                extra["hero_roof_pitched"] = True
            if hero_roof_style:
                extra["explicit_roof_style"] = True
            if matched_rule and matched_rule.get("stadium_sport"):
                extra["stadium_sport"] = str(matched_rule["stadium_sport"]).lower()
            if matched_rule and matched_rule.get("accent_color_slot") is not None:
                extra["accent_color_slot"] = int(matched_rule["accent_color_slot"])
            if lidar_penthouse:
                extra["lidar_penthouse"] = lidar_penthouse
            if roof_props:
                extra["roof_props"] = roof_props
            if matched_rule and matched_rule.get("anchor_tallest_part") and p.area >= 400.0:
                ht = hero_top_by_bid.get(b_id)
                if ht is not None:
                    extra["hero_top"] = {
                        "cx": round(ht["wx"] - cx, 2),
                        "cy": round(ht["wy"] - cy, 2),
                        "h": round(ht["h"], 2),
                        "r": round(ht["r"], 2),
                    }
                else:
                    extra["hero_top"] = {
                        "cx": c_rel[0],
                        "cy": c_rel[1],
                        "h": round(p_eff_h, 2),
                        "r": round(float(np.sqrt(p.area / np.pi)), 2),
                    }

            rec = _polygon_to_dict(p_shifted, z_base, extra)
            if rec:
                buildings_out.append(rec)
                if b_name and b_id not in seen_named_ids:
                    seen_named_ids.add(b_id)
                    ht_lbl = hero_top_by_bid.get(b_id)
                    if ht_lbl is not None and float(ht_lbl["h"]) > p_eff_h:
                        disp_h = float(ht_lbl["h"])
                        lx = round(float(ht_lbl["wx"] - cx), 3)
                        ly = round(float(ht_lbl["wy"] - cy), 3)
                        z_anc = round(z_base + min(disp_h, max(4.0, disp_h * 0.72)), 2)
                    else:
                        disp_h = p_eff_h
                        lx, ly = c_rel[0], c_rel[1]
                        z_anc = round(z_base + min(p_eff_h, max(4.0, p_eff_h * 0.55)), 2)
                    named_buildings_out.append(
                        {
                            "id": b_id,
                            "name": b_name,
                            "class": b_cls or b_sub or "building",
                            "height_m": round(disp_h, 1),
                            "x": lx,
                            "y": ly,
                            "z_anchor": z_anc,
                        }
                    )

    parts_out: list[dict] = []
    for idx, p_geom, p_bid, p_id_raw, raw_h, raw_min_h, p_roof_raw in zip(
        parts_gdf.index.tolist(),
        parts_gdf.geometry.tolist(),
        _col_list(parts_gdf, "building_id"),
        _col_list(parts_gdf, "id"),
        _col_list(parts_gdf, "height"),
        _col_list(parts_gdf, "min_height"),
        _col_list(parts_gdf, "roof_shape"),
    ):
        p_id = str(p_bid or p_id_raw or f"bp_{idx}")
        if p_id in suppress_part_bldg_ids:
            continue
        geom = p_geom.simplify(0.35, preserve_topology=True)
        polys = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else [])
        part_h = float(raw_h) if (raw_h is not None and np.isfinite(raw_h) and float(raw_h) > 0) else 10.0
        min_h = float(raw_min_h) if (raw_min_h is not None and np.isfinite(raw_min_h) and float(raw_min_h) >= 0) else 0.0
        if part_h <= min_h:
            part_h = min_h + 4.0
        p_roof = (_clean_str(p_roof_raw) or "").lower()
        pal_i = _palette_idx(p_id)
        for p in polys:
            if p.area < 12.0 or (p.area < 28.0 and (part_h - min_h) > 15.0):
                continue
            sample_pts = list(p.exterior.coords) + [(p.centroid.x, p.centroid.y)]
            zs = sample_z_rel([pt[0] for pt in sample_pts], [pt[1] for pt in sample_pts])
            z_base = float(zs.min()) if len(zs) else z_mean_rel
            p_shifted = Polygon(
                [(x - cx, y - cy) for x, y in p.exterior.coords],
                [[(x - cx, y - cy) for x, y in r.coords] for r in p.interiors],
            )
            ov = part_overrides_by_bid.get(p_id) or {}
            p_extra = {
                "id": p_id,
                "roof_shape": ov.get("roof_shape") or p_roof,
                "min_height_m": round(min_h, 2),
                "height_m": round(part_h, 2),
                "area_m2": round(float(p.area), 1),
                "palette_idx": pal_i,
            }
            if ov.get("landmark_tag"):
                p_extra["landmark_tag"] = ov["landmark_tag"]
            if ov.get("wall_color"):
                p_extra["wall_color"] = ov["wall_color"]
            if ov.get("facade_style"):
                p_extra["facade_style"] = ov["facade_style"]
            if ov.get("roof_style"):
                p_extra["roof_style"] = ov["roof_style"]
                p_extra["explicit_roof_style"] = True
            rec = _polygon_to_dict(p_shifted, z_base, p_extra)
            if rec:
                parts_out.append(rec)


    return {
        "buildings": buildings_out,
        "building_parts": parts_out,
        "special_landmarks": special_landmarks,
        "named_buildings": named_buildings_out,
        "building_polys_for_trees": building_polys_for_trees,
        "point_landmark_defs": point_landmark_defs,
        "lidar_height_upgraded": lidar_height_upgraded,
        "lidar_penthouse_count": lidar_penthouse_count,
        "roof_prop_total": roof_prop_total,
        "roof_style_counts": roof_style_counts,
        "roof_prop_kinds": roof_prop_kinds,
        "hero_tag_counts": hero_tag_counts,
        "osm_stats": osm_stats,
    }
