"""City-agnostic ambient map-life & Easter-egg zone exporter (`ambient.json`).

Extracts simplified GIS polygons, polylines, and points from rendered sector (or single-city)
GeoPackages, offline-cached OSM fountain records, and optional YAML `ambient:` overrides, then
projects them into the viewer's exact orthographic pixel space (`[px, py]`).
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import geopandas as gpd
import pyogrio
from pyproj import Transformer
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon
from shapely.ops import linemerge, unary_union

from engine import resolve_path
from engine.io_utils import atomic_write_json
from engine.sectors import parse_sector_id, resolve_sector_config
from rendering.common.dem import load_multi_dem_lonlat_sampler
from rendering.common.projection import get_chunk_frame, project_rel_point

_TRAIL_NAME_RE = re.compile(
    r"(?:beltline|\bpath\b|\btrail\b|greenway|silver comet|freedom park|"
    r"peachtree creek|proctor creek|riverwalk)",
    re.IGNORECASE,
)

_POND_INCLUDE = {"pond", "lake", "water", "reservoir", "basin"}
_POND_EXCLUDE = {
    "swimming_pool",
    "drain",
    "ditch",
    "stream",
    "canal",
    "river",
    "ocean",
    "bay",
    "sea",
    "estuary",
    "reflecting_pool",
    "fountain",
}
_OPEN_WATER_CLASSES = {"river", "bay", "ocean", "sea", "estuary", "harbor", "sound", "lagoon"}
_PARK_CLASSES = {"park", "recreation_ground", "grass", "meadow", "village_green"}


def _iter_polygons(geom: Any) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if g is not None and not g.is_empty]
    geoms = getattr(geom, "geoms", None)
    if geoms:
        out: list[Polygon] = []
        for g in geoms:
            out.extend(_iter_polygons(g))
        return out
    return []


def _iter_lines(geom: Any) -> list[LineString]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    if isinstance(geom, MultiLineString):
        return [g for g in geom.geoms if g is not None and not g.is_empty]
    geoms = getattr(geom, "geoms", None)
    if geoms:
        out: list[LineString] = []
        for g in geoms:
            out.extend(_iter_lines(g))
        return out
    return []


def _safe_name(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    return "" if s.lower() in {"nan", "none", "null", "n/a", "<na>"} else s


def _read_layer_cols(gpkg_path: Path, avail_layers: set[str], layer: str, desired_cols: list[str], crs_metric: str) -> gpd.GeoDataFrame | None:
    if layer not in avail_layers:
        return None
    try:
        info = pyogrio.read_info(gpkg_path, layer=layer)
        fields = set(info.get("fields") or [])
        cols = [c for c in desired_cols if c in fields]
        gdf = gpd.read_file(gpkg_path, layer=layer, columns=cols)
    except Exception:
        gdf = gpd.read_file(gpkg_path, layer=layer)
    if gdf is None or len(gdf) == 0:
        return None
    if gdf.crs is not None:
        gdf = gdf.to_crs(crs_metric)
    return gdf


def _in_bounds(px_v: float, py_v: float, bounds_px: tuple[float, float, float, float]) -> bool:
    return bounds_px[0] <= px_v <= bounds_px[2] and bounds_px[1] <= py_v <= bounds_px[3]


def _sample_interior_anchors(
    poly: Polygon,
    target_count: int,
    min_sep_m: float,
    proj_metric_fn,
    zc: float,
) -> list[list[float]]:
    """Greedily pick well-separated interior points inside poly, ordered by shoreline clearance."""
    candidates: list[tuple[float, float, float]] = []
    rp = poly.representative_point()
    cen = poly.centroid
    boundary = poly.boundary
    for seed_pt in (rp, cen):
        if poly.contains(seed_pt):
            candidates.append((float(boundary.distance(seed_pt)), float(seed_pt.x), float(seed_pt.y)))

    if target_count > 1:
        bx0, by0, bx1, by1 = poly.bounds
        w = bx1 - bx0
        h = by1 - by0
        if w > 1.0 and h > 1.0:
            n_grid = 12
            for ix in range(1, n_grid):
                px = bx0 + w * (ix / n_grid)
                for iy in range(1, n_grid):
                    py = by0 + h * (iy / n_grid)
                    pt = Point(px, py)
                    if poly.contains(pt):
                        candidates.append((float(boundary.distance(pt)), float(px), float(py)))

    # Sort deepest interior first so anchors hug open coves/lawns instead of edges
    candidates.sort(key=lambda it: it[0], reverse=True)
    # Pick well-separated points; relax separation gently if polygon is narrow/elongated
    chosen: list[tuple[float, float, float]] = []
    for sep_mult in (1.0, 0.65, 0.42):
        sep_sq = (min_sep_m * sep_mult) ** 2
        for clr_m, mx, my in candidates:
            if len(chosen) >= target_count:
                break
            if any(_dist_sq(mx, my, ox, oy) < sep_sq for _c, ox, oy in chosen):
                continue
            chosen.append((clr_m, mx, my))
        if len(chosen) >= target_count:
            break

    if not chosen:
        clr = max(4.0, float(boundary.distance(rp)))
        chosen = [(clr, float(rp.x), float(rp.y))]

    anchors: list[list[float]] = []
    for clr_m, mx, my in chosen:
        ax_px, ay_px = proj_metric_fn(mx, my, zc)
        px_e, _ = proj_metric_fn(mx + max(5.0, clr_m), my, zc)
        safe_r_px = max(14.0, round(abs(px_e - ax_px), 1))
        anchors.append([ax_px, ay_px, safe_r_px])
    return anchors


def _pond_group_target(area_m2: float) -> int:
    if area_m2 >= 140000.0:
        return 6
    if area_m2 >= 70000.0:
        return 5
    if area_m2 >= 28000.0:
        return 4
    if area_m2 >= 10000.0:
        return 2
    return 1


def _cemetery_ghost_target(area_m2: float) -> int:
    if area_m2 >= 250000.0:
        return 8
    if area_m2 >= 120000.0:
        return 6
    if area_m2 >= 45000.0:
        return 4
    if area_m2 >= 12000.0:
        return 2
    return 1


def _dist_sq(ax: float, ay: float, bx: float, by: float) -> float:
    return (ax - bx) ** 2 + (ay - by) ** 2


def _simplify_ring_coords(poly: Polygon, tol_m: float, max_pts: int = 24) -> list[tuple[float, float]]:
    simp = poly.simplify(tol_m, preserve_topology=True)
    ring = getattr(simp, "exterior", None)
    if ring is None:
        return []
    coords = list(ring.coords)
    if len(coords) > 1 and coords[0] == coords[-1]:
        coords = coords[:-1]
    if len(coords) > max_pts:
        step = max(1, math.ceil(len(coords) / max_pts))
        coords = coords[::step][:max_pts]
    return [(float(x), float(y)) for x, y in coords]


def _resolve_inputs(
    cfg: dict[str, Any],
    city_meta: dict[str, Any],
) -> tuple[list[Path], list[Path]]:
    """Return (gpkg_paths, dem_paths) for rendered sectors or single-city fallback."""
    chunk_cfg = cfg.get("chunking") or {}
    use_sector_cache = bool(chunk_cfg.get("sector_cache_dir"))
    gpkg_paths: list[Path] = []
    dem_paths: list[Path] = []
    if use_sector_cache:
        rendered_sids = list(city_meta.get("rendered_sectors") or [])
        for sid in rendered_sids:
            sx, sy = parse_sector_id(sid, cfg)
            scfg = resolve_sector_config(cfg, sx, sy)
            gp = resolve_path(scfg["outputs"]["gpkg"])
            dp = resolve_path(scfg["outputs"]["dem"])
            if gp.is_file():
                gpkg_paths.append(gp)
            if dp.is_file():
                dem_paths.append(dp)
    else:
        gp = resolve_path(cfg["outputs"]["gpkg"])
        dp = resolve_path(cfg["outputs"]["dem"])
        if gp.is_file():
            gpkg_paths.append(gp)
        if dp.is_file():
            dem_paths.append(dp)
    return gpkg_paths, dem_paths


def export_city_ambient(
    cfg: dict[str, Any],
    city_tiles_root: Path,
    *,
    style: str = "ligne_claire",
    gpkg_paths_override: list[Path] | None = None,
    dem_sampler_override: Any | None = None,
    osm_records_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build and atomically write `<city_tiles_root>/ambient.json`."""
    meta_path = city_tiles_root / "city_meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"city_meta.json not found: {meta_path}")
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))

    crs_metric = str(city_meta["crs_metric"])
    cx, cy = float(city_meta["origin_utm"][0]), float(city_meta["origin_utm"][1])
    canvas_px = float(city_meta["canvas_px"])
    proj = city_meta["camera_projection"]
    rb_raw = city_meta.get("rendered_bounds_px")
    bounds_px: tuple[float, float, float, float] = (
        (float(rb_raw[0]), float(rb_raw[1]), float(rb_raw[2]), float(rb_raw[3]))
        if (isinstance(rb_raw, (list, tuple)) and len(rb_raw) == 4)
        else (0.0, 0.0, canvas_px, canvas_px)
    )

    chunk_cfg = cfg.get("chunking") or {}
    biome = str(cfg.get("biome") or "temperate").strip().lower()
    ambient_cfg = cfg.get("ambient") or {}
    is_coastal = biome == "coastal"
    is_riverfront = biome == "riverfront" or bool(ambient_cfg.get("riverfront"))

    if gpkg_paths_override is not None:
        gpkg_paths = [Path(p) for p in gpkg_paths_override if Path(p).is_file()]
        dem_paths: list[Path] = []
    else:
        gpkg_paths, dem_paths = _resolve_inputs(cfg, city_meta)

    if dem_sampler_override is not None:
        sample_z = dem_sampler_override
    elif dem_paths:
        frame = get_chunk_frame(cfg)
        z_min = float(city_meta["z_min_m"]) if city_meta.get("z_min_m") is not None else frame.z_min_m
        z_mean = float(city_meta["z_mean_rel_m"]) if city_meta.get("z_mean_rel_m") is not None else frame.z_mean_rel_m
        sample_z = load_multi_dem_lonlat_sampler(dem_paths, z_min, z_mean, on_out_of_bounds="warn")
    else:
        sample_z = lambda _lon, _lat: 0.0  # noqa: E731

    to_wgs = Transformer.from_crs(crs_metric, "EPSG:4326", always_xy=True)
    to_metric = Transformer.from_crs("EPSG:4326", crs_metric, always_xy=True)

    def proj_metric(mx: float, my: float, z_rel: float | None = None) -> tuple[float, float]:
        if z_rel is None:
            lon, lat = to_wgs.transform(mx, my)
            z_rel = float(sample_z(float(lon), float(lat)))
        px_v, py_v = project_rel_point(mx - cx, my - cy, z_rel, proj)
        return round(float(px_v), 1), round(float(py_v), 1)

    def proj_latlon(lat: float, lon: float, z_offset_m: float = 0.0) -> tuple[float, float]:
        mx, my = to_metric.transform(lon, lat)
        z_rel = float(sample_z(lon, lat)) + z_offset_m
        px_v, py_v = project_rel_point(mx - cx, my - cy, z_rel, proj)
        return round(float(px_v), 1), round(float(py_v), 1)

    cem_raw: list[Polygon] = []
    park_raw: list[Polygon] = []
    pond_raw: list[Polygon] = []
    open_water_raw: list[Polygon] = []
    trail_raw: list[tuple[str, LineString]] = []
    fountain_metric_pts: list[tuple[float, float, str]] = []

    for gp in gpkg_paths:
        try:
            avail = {r[0] for r in pyogrio.list_layers(gp)}
        except Exception:
            continue

        # parks_land -> cemeteries + open lawns
        parks_gdf = _read_layer_cols(gp, avail, "parks_land", ["class", "subtype", "primary_name"], crs_metric)
        if parks_gdf is not None:
            sub = parks_gdf["subtype"].fillna("").astype(str).str.lower() if "subtype" in parks_gdf.columns else ""
            cls = parks_gdf["class"].fillna("").astype(str).str.lower() if "class" in parks_gdf.columns else ""
            is_cem = (sub == "cemetery") | cls.isin(["cemetery", "grave_yard"]) if hasattr(cls, "isin") else False
            if hasattr(is_cem, "any") and bool(is_cem.any()):
                for geom in parks_gdf.loc[is_cem, "geometry"]:
                    for poly in _iter_polygons(geom):
                        if poly.area >= 400.0:
                            cem_raw.append(poly)
            if hasattr(cls, "isin"):
                is_park = (~is_cem) & cls.isin(_PARK_CLASSES) & (parks_gdf.geometry.area >= 3000.0)
                if bool(is_park.any()):
                    for geom in parks_gdf.loc[is_park, "geometry"]:
                        for poly in _iter_polygons(geom):
                            park_raw.append(poly)

        # water -> ponds, fountains, and optional open coastal/riverfront water
        water_gdf = _read_layer_cols(gp, avail, "water", ["class", "subtype", "primary_name"], crs_metric)
        if water_gdf is not None:
            wcls = water_gdf["class"].fillna("").astype(str).str.lower() if "class" in water_gdf.columns else None
            wsub = water_gdf["subtype"].fillna("").astype(str).str.lower() if "subtype" in water_gdf.columns else None
            wnam = water_gdf["primary_name"].fillna("").astype(str) if "primary_name" in water_gdf.columns else None

            if wcls is not None:
                is_fnt = wcls.isin(["fountain", "reflecting_pool"])
                if wnam is not None:
                    is_fnt = is_fnt | wnam.str.lower().str.contains("fountain", regex=False)
                if bool(is_fnt.any()):
                    for _, row in water_gdf.loc[is_fnt].iterrows():
                        geom = row.geometry
                        if geom is None or geom.is_empty:
                            continue
                        pt = geom.representative_point()
                        fountain_metric_pts.append((float(pt.x), float(pt.y), _safe_name(row.get("primary_name"))))

                is_pond_cls = wcls.isin(_POND_INCLUDE)
                if wsub is not None:
                    is_pond_cls = is_pond_cls | wsub.isin(_POND_INCLUDE)
                is_pond = (
                    water_gdf.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
                    & (~wcls.isin(_POND_EXCLUDE))
                    & is_pond_cls
                    & (~is_fnt)
                    & (water_gdf.geometry.area >= 500.0)
                )
                if bool(is_pond.any()):
                    for geom in water_gdf.loc[is_pond, "geometry"]:
                        for poly in _iter_polygons(geom):
                            pond_raw.append(poly)

                if is_coastal or is_riverfront:
                    is_open = (
                        water_gdf.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
                        & wcls.isin(_OPEN_WATER_CLASSES)
                        & (water_gdf.geometry.area >= 20000.0)
                    )
                    if bool(is_open.any()):
                        for geom in water_gdf.loc[is_open, "geometry"]:
                            for poly in _iter_polygons(geom):
                                open_water_raw.append(poly)

        # places -> real civic/park fountains only (exclude commercial POIs sharing the word "fountain")
        places_gdf = _read_layer_cols(gp, avail, "places", ["primary_name", "categories"], crs_metric)
        if places_gdf is not None and "primary_name" in places_gdf.columns:
            pnam = places_gdf["primary_name"].fillna("").astype(str)
            is_pf = pnam.str.contains(r"\bfountains?\b", case=False, regex=True)
            if bool(is_pf.any()):
                skip_poi_tokens = (
                    "tire", "soda", "youth", "church", "apartment", "school", "elementary",
                    "inn", "hotel", "auto", "supply", "grill", "cafe", "bar", "insurance",
                    "dental", "clinic", "shopping", "center", "cntr", "tcby", "vet", "laser",
                    "companies", "company", "inc", "llc", "advisor", "counseling", "hope",
                    "praise", "deliverance", "alzheimer", "fountainview", "fountainhead",
                    "oaks", "hobbs", "architectural", "store", "market", "plaza",
                )
                for _, row in places_gdf.loc[is_pf].iterrows():
                    geom = row.geometry
                    if geom is None or geom.is_empty:
                        continue
                    nm = _safe_name(row.get("primary_name"))
                    nl = nm.lower()
                    if any(tok in nl for tok in skip_poi_tokens):
                        continue
                    cats_str = str(row.get("categories") or "").lower()
                    if cats_str and any(c in cats_str for c in ("shop", "retail", "store", "restaurant", "food", "medical", "health", "service", "religious", "church", "school", "education", "financial", "real_estate", "automotive")):
                        continue
                    pt = geom.representative_point()
                    fountain_metric_pts.append((float(pt.x), float(pt.y), nm))

        # pedestrian -> BeltLine / cycleway / named greenway trails
        ped_gdf = _read_layer_cols(gp, avail, "pedestrian", ["class", "primary_name"], crs_metric)
        if ped_gdf is not None and "class" in ped_gdf.columns:
            pcls = ped_gdf["class"].fillna("").astype(str).str.lower()
            pnam = ped_gdf["primary_name"].fillna("").astype(str) if "primary_name" in ped_gdf.columns else None
            is_trail = pcls == "cycleway"
            if pnam is not None:
                is_trail = is_trail | (pcls.isin(["path", "footway", "bridleway"]) & pnam.str.contains(_TRAIL_NAME_RE, na=False))
            is_trail = is_trail & (ped_gdf.geometry.length >= 25.0)
            if bool(is_trail.any()):
                for _, row in ped_gdf.loc[is_trail].iterrows():
                    nm = _safe_name(row.get("primary_name"))
                    for line in _iter_lines(row.geometry):
                        trail_raw.append((nm, line))

    # Offline-cached OSM amenity=fountain lookup
    osm_recs: list[dict[str, Any]] = []
    if osm_records_override is not None:
        osm_recs = list(osm_records_override)
    else:
        try:
            from engine.acquisition.fetch_osm_tags import load_cached_osm_for_bbox

            base_pid = str(cfg.get("project_id") or "").split("__", 1)[0]
            bbox = cfg.get("bbox") or {}
            if base_pid and bbox:
                osm_recs = load_cached_osm_for_bbox(
                    base_pid,
                    (float(bbox["west"]), float(bbox["south"]), float(bbox["east"]), float(bbox["north"])),
                )
        except Exception:
            osm_recs = []

    for rec in osm_recs:
        tags = rec.get("tags") or {}
        if str(tags.get("amenity") or "").strip().lower() != "fountain":
            continue
        lat_v = rec.get("lat")
        lon_v = rec.get("lon")
        if lat_v is None or lon_v is None:
            continue
        mx_f, my_f = to_metric.transform(float(lon_v), float(lat_v))
        fountain_metric_pts.append((float(mx_f), float(my_f), _safe_name(tags.get("name"))))

    # YAML explicit fountains + point_landmarks (ring_fountain)
    for fdef in ambient_cfg.get("fountains") or []:
        if not isinstance(fdef, dict) or fdef.get("lat") is None or fdef.get("lon") is None:
            continue
        mx_f, my_f = to_metric.transform(float(fdef["lon"]), float(fdef["lat"]))
        fountain_metric_pts.append((float(mx_f), float(my_f), _safe_name(fdef.get("name"))))
    for pdef in cfg.get("point_landmarks") or []:
        if isinstance(pdef, dict) and pdef.get("type") == "ring_fountain" and pdef.get("lat") is not None and pdef.get("lon") is not None:
            mx_f, my_f = to_metric.transform(float(pdef["lon"]), float(pdef["lat"]))
            fountain_metric_pts.append((float(mx_f), float(my_f), _safe_name(pdef.get("name"))))

    # --- Merge & project cemeteries ---
    cemeteries_out: list[dict[str, Any]] = []
    if cem_raw:
        merged_cem = unary_union(cem_raw)
        polys = sorted(_iter_polygons(merged_cem), key=lambda p: p.area, reverse=True)
        for poly in polys:
            if poly.area < 2500.0:
                continue
            rp = poly.representative_point()
            lon_c, lat_c = to_wgs.transform(rp.x, rp.y)
            zc = float(sample_z(float(lon_c), float(lat_c)))
            cpx, cpy = proj_metric(float(rp.x), float(rp.y), zc)
            if not _in_bounds(cpx, cpy, bounds_px):
                continue
            ring_m = _simplify_ring_coords(poly, tol_m=12.0, max_pts=24)
            if len(ring_m) < 3:
                continue
            ring_px = [[px_r, py_r] for (mx_r, my_r) in ring_m for px_r, py_r in [proj_metric(mx_r, my_r, zc)]]
            g_target = _cemetery_ghost_target(float(poly.area))
            g_sep_m = max(38.0, min(95.0, math.sqrt(float(poly.area) / max(1, g_target)) * 0.58))
            anchors = _sample_interior_anchors(poly, g_target, g_sep_m, proj_metric, zc)
            cemeteries_out.append({
                "cx": cpx,
                "cy": cpy,
                "area_m2": round(float(poly.area)),
                "ring": ring_px,
                "anchors": anchors,
            })
            if len(cemeteries_out) >= 120:
                break

    # --- Merge & project ponds (strictly excluding swimming pools & rivers) ---
    ponds_out: list[dict[str, Any]] = []
    if pond_raw:
        merged_ponds = unary_union(pond_raw)
        polys = sorted(_iter_polygons(merged_ponds), key=lambda p: p.area, reverse=True)
        for poly in polys:
            if not (1200.0 <= poly.area <= 350000.0):
                continue
            cen = poly.centroid
            anchor = cen if poly.contains(cen) else poly.representative_point()
            lon_c, lat_c = to_wgs.transform(anchor.x, anchor.y)
            zc = float(sample_z(float(lon_c), float(lat_c)))
            cpx, cpy = proj_metric(float(anchor.x), float(anchor.y), zc)
            if not _in_bounds(cpx, cpy, bounds_px):
                continue
            bx0, by0, bx1, by1 = poly.bounds
            safe_r_m = max(6.0, float(poly.boundary.distance(anchor)))
            rx_m = min(safe_r_m * 0.85, (bx1 - bx0) * 0.32)
            ry_m = min(safe_r_m * 0.85, (by1 - by0) * 0.32)
            px_e, _ = proj_metric(float(anchor.x + rx_m), float(anchor.y), zc)
            _, py_n = proj_metric(float(anchor.x), float(anchor.y + ry_m), zc)
            rx_px = max(6.0, round(abs(px_e - cpx), 1))
            ry_px = max(4.0, round(abs(py_n - cpy), 1))
            p_target = _pond_group_target(float(poly.area))
            p_sep_m = max(28.0, min(80.0, math.sqrt(float(poly.area) / max(1, p_target)) * 0.55))
            anchors = _sample_interior_anchors(poly, p_target, p_sep_m, proj_metric, zc)
            ponds_out.append({
                "cx": cpx,
                "cy": cpy,
                "rx": rx_px,
                "ry": ry_px,
                "area_m2": round(float(poly.area)),
                "anchors": anchors,
            })
            if len(ponds_out) >= 160:
                break

    # --- Merge & project open park lawns (for kites & rare hot-air balloon) ---
    parks_out: list[dict[str, Any]] = []
    if park_raw:
        merged_parks = unary_union(park_raw)
        polys = sorted(_iter_polygons(merged_parks), key=lambda p: p.area, reverse=True)
        for poly in polys:
            if poly.area < 14000.0:
                continue
            cen = poly.centroid
            anchor = cen if poly.contains(cen) else poly.representative_point()
            lon_c, lat_c = to_wgs.transform(anchor.x, anchor.y)
            zc = float(sample_z(float(lon_c), float(lat_c)))
            cpx, cpy = proj_metric(float(anchor.x), float(anchor.y), zc)
            if not _in_bounds(cpx, cpy, bounds_px):
                continue
            safe_r_m = max(12.0, float(poly.boundary.distance(anchor)))
            px_e, _ = proj_metric(float(anchor.x + safe_r_m * 0.65), float(anchor.y), zc)
            r_px = max(18.0, round(abs(px_e - cpx), 1))
            parks_out.append({
                "cx": cpx,
                "cy": cpy,
                "r": r_px,
                "area_m2": round(float(poly.area)),
            })
            if len(parks_out) >= 140:
                break

    # --- Deduplicate & project fountains (25 m dedup) ---
    fountains_out: list[dict[str, Any]] = []
    kept_metric_fnt: list[tuple[float, float]] = []
    for mx_f, my_f, nm in fountain_metric_pts:
        if any(_dist_sq(mx_f, my_f, ox, oy) < (25.0 * 25.0) for ox, oy in kept_metric_fnt):
            continue
        fpx, fpy = proj_metric(mx_f, my_f)
        if not _in_bounds(fpx, fpy, bounds_px):
            continue
        kept_metric_fnt.append((mx_f, my_f))
        entry: dict[str, Any] = {"px": fpx, "py": fpy}
        if nm:
            entry["name"] = nm
        fountains_out.append(entry)
        if len(fountains_out) >= 120:
            break

    # --- Merge & project multi-use trails (BeltLine, greenways, cycleways) ---
    trails_out: list[dict[str, Any]] = []
    if trail_raw:
        by_name: dict[str, list[LineString]] = {}
        for nm, line in trail_raw:
            by_name.setdefault(nm, []).append(line)
        merged_entries: list[tuple[float, str, LineString]] = []
        seen_trail_sig: set[tuple[str, int, int, int]] = set()
        for nm, lines in by_name.items():
            # Union lines first to eliminate sector-buffer duplicate segments
            unioned = unary_union(lines)
            merged = unioned if isinstance(unioned, LineString) else linemerge(_iter_lines(unioned))
            for ls in _iter_lines(merged):
                if ls.length >= 180.0:
                    c0 = ls.coords[0]
                    sig = (nm.lower(), round(float(ls.length)), round(float(c0[0]) / 20.0), round(float(c0[1]) / 20.0))
                    if sig in seen_trail_sig:
                        continue
                    seen_trail_sig.add(sig)
                    merged_entries.append((float(ls.length), nm, ls))
        merged_entries.sort(key=lambda it: it[0], reverse=True)
        for length_m, nm, ls in merged_entries:
            simp = ls.simplify(6.0, preserve_topology=False)
            coords = list(simp.coords)
            if len(coords) < 2:
                continue
            if len(coords) > 64:
                step = max(1, math.ceil(len(coords) / 64))
                coords = coords[::step]
                if coords[-1] != list(simp.coords)[-1]:
                    coords.append(list(simp.coords)[-1])
            pts_px = [[px_t, py_t] for (mx_t, my_t) in coords for px_t, py_t in [proj_metric(float(mx_t), float(my_t))]]
            # Keep trail if at least 2 points fall within rendered bounds
            in_b = [pt for pt in pts_px if _in_bounds(pt[0], pt[1], bounds_px)]
            if len(in_b) < 2:
                continue
            trails_out.append({
                "name": nm or "Multi-Use Trail",
                "length_m": round(length_m),
                "pts": pts_px,
            })
            if len(trails_out) >= 80:
                break

    # --- Optional open coastal / riverfront water & shorelines ---
    water_open_out: list[dict[str, Any]] = []
    shorelines_out: list[dict[str, Any]] = []
    if open_water_raw and (is_coastal or is_riverfront):
        merged_ow = unary_union(open_water_raw)
        polys = sorted(_iter_polygons(merged_ow), key=lambda p: p.area, reverse=True)
        for poly in polys:
            if poly.area < 120000.0:
                continue
            anchor = poly.representative_point()
            lon_c, lat_c = to_wgs.transform(anchor.x, anchor.y)
            zc = float(sample_z(float(lon_c), float(lat_c)))
            cpx, cpy = proj_metric(float(anchor.x), float(anchor.y), zc)
            if not _in_bounds(cpx, cpy, bounds_px):
                continue
            ring_m = _simplify_ring_coords(poly, tol_m=22.0, max_pts=32)
            if len(ring_m) < 3:
                continue
            ring_px = [[px_r, py_r] for (mx_r, my_r) in ring_m for px_r, py_r in [proj_metric(mx_r, my_r, zc)]]
            water_open_out.append({
                "cx": cpx,
                "cy": cpy,
                "area_m2": round(float(poly.area)),
                "ring": ring_px,
            })
            if is_coastal:
                shorelines_out.append({"cx": cpx, "cy": cpy, "ring": ring_px})
            if len(water_open_out) >= 40:
                break

    # --- Optional YAML signature Easter eggs (e.g., Blue Angels, cable car) ---
    signatures_out: list[dict[str, Any]] = []
    for sig in ambient_cfg.get("signatures") or []:
        if not isinstance(sig, dict):
            continue
        sig_type = str(sig.get("type") or "").strip()
        if not sig_type:
            continue
        entry_s: dict[str, Any] = {"type": sig_type}
        if sig.get("name"):
            entry_s["name"] = str(sig["name"])
        if sig.get("lat") is not None and sig.get("lon") is not None:
            spx, spy = proj_latlon(float(sig["lat"]), float(sig["lon"]), float(sig.get("z_offset_m", 0.0)))
            if not _in_bounds(spx, spy, bounds_px):
                continue
            entry_s["px"] = spx
            entry_s["py"] = spy
        if isinstance(sig.get("corridor"), list) and len(sig["corridor"]) >= 2:
            pts_c = []
            for pt in sig["corridor"]:
                if isinstance(pt, (list, tuple)) and len(pt) == 2:
                    cpx, cpy = proj_latlon(float(pt[0]), float(pt[1]), float(sig.get("z_offset_m", 0.0)))
                    pts_c.append([cpx, cpy])
            if len(pts_c) >= 2:
                entry_s["pts"] = pts_c
        signatures_out.append(entry_s)

    payload: dict[str, Any] = {
        "version": 1,
        "biome": biome,
        "canvas_px": round(canvas_px),
        "bounds_px": [round(v, 1) for v in bounds_px],
        "cemeteries": cemeteries_out,
        "ponds": ponds_out,
        "parks": parks_out,
        "fountains": fountains_out,
        "trails": trails_out,
        "water_open": water_open_out,
        "shorelines": shorelines_out,
        "signatures": signatures_out,
    }
    out_path = city_tiles_root / "ambient.json"
    atomic_write_json(out_path, payload, compact=True)
    size_kb = out_path.stat().st_size / 1024.0
    print(
        f"Exported {out_path} ({size_kb:.1f} KB): "
        f"{len(cemeteries_out)} cemeteries, {len(ponds_out)} ponds, {len(parks_out)} parks, "
        f"{len(fountains_out)} fountains, {len(trails_out)} trails, "
        f"{len(water_open_out)} open water, {len(signatures_out)} signatures"
    )
    return {
        "path": str(out_path),
        "bytes": out_path.stat().st_size,
        "cemeteries": len(cemeteries_out),
        "ponds": len(ponds_out),
        "parks": len(parks_out),
        "fountains": len(fountains_out),
        "trails": len(trails_out),
        "water_open": len(water_open_out),
        "shorelines": len(shorelines_out),
        "signatures": len(signatures_out),
    }
