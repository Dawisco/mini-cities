"""Sanitize places.json building names and project major_roads into city pixel space."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
from pyproj import Transformer
import rasterio
from shapely.geometry import LineString, MultiLineString, box
from shapely.ops import linemerge

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path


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

    # 1. Sanitize buildings list: drop NaN/empty names and clean class values
    raw_buildings = places_data.get("buildings", [])
    clean_buildings: list[dict] = []
    for b in raw_buildings:
        clean_name = _clean_str(b.get("name"))
        if not clean_name:
            continue
        clean_cls = _clean_str(b.get("class")) or "building"
        clean_buildings.append({**b, "name": clean_name, "class": clean_cls.lower()})

    # 2. Project major roads from GPKG into canvas pixel coordinates
    gpkg_path = resolve_path(cfg["outputs"]["gpkg"])
    dem_path = resolve_path(cfg["outputs"]["dem"])
    crs_metric = city_meta["crs_metric"]
    cx, cy = city_meta["origin_utm"]
    canvas_px = float(city_meta["canvas_px"])

    sample_z_rel = _load_dem_sampler(dem_path, crs_metric)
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

    updated_payload = {
        "landmarks": landmarks,
        "buildings": clean_buildings,
        "major_roads": major_roads_out,
    }
    places_path.write_text(json.dumps(updated_payload, indent=2), encoding="utf-8")

    summary = {
        "landmark_projection_max_err_px": round(max_lm_err, 4),
        "raw_buildings": len(raw_buildings),
        "clean_buildings": len(clean_buildings),
        "removed_bad_buildings": len(raw_buildings) - len(clean_buildings),
        "major_roads": len(major_roads_out),
    }
    print(
        f"Updated overlays in {places_path}: "
        f"{summary['clean_buildings']} named buildings (removed {summary['removed_bad_buildings']} invalid), "
        f"{summary['major_roads']} major roads, "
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
