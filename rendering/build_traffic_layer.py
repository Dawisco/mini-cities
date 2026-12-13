"""City-agnostic calibrated depth & vector traffic-lane builder for Tiny World."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from rendering.build_city_chunks import (
    _cell_clip_bbox_metric,
    _compute_global_frame,
    _project_from_basis,
)
from rendering.geometry.export_scene import export_scene

DEPTH_MIN_M = 800.0
DEPTH_MAX_M = 5800.0
DEPTH_BIAS_M = 2.8


def _dist2(a: list[float], b: list[float]) -> float:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def _unit_tan(p0: list[float], p1: list[float]) -> tuple[float, float] | None:
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    L = math.hypot(dx, dy)
    if L < 1e-4:
        return None
    return (dx / L, dy / L)


def _polyline_length(coords: list[list[float]]) -> float:
    total = 0.0
    for i in range(len(coords) - 1):
        total += math.hypot(coords[i + 1][0] - coords[i][0], coords[i + 1][1] - coords[i][1])
    return total


def _dedup_coords(coords: list[list[float]], min_step: float = 0.4) -> list[list[float]]:
    if not coords:
        return []
    out = [list(coords[0])]
    for pt in coords[1:]:
        if math.hypot(pt[0] - out[-1][0], pt[1] - out[-1][1]) >= min_step:
            out.append(list(pt))
    if len(out) == 1 and len(coords) > 1:
        out.append(list(coords[-1]))
    return out


def _merge_road_segments(
    raw_items: list[dict],
    directed_only: bool,
    snap_tol_m: float = 1.5,
    max_turn_deg: float = 55.0,
    min_len_m: float = 35.0,
) -> list[dict]:
    """Greedily chain connected segments with matching class/level and smooth join angles."""
    cos_thresh = math.cos(math.radians(max_turn_deg))
    tol2 = snap_tol_m * snap_tol_m

    by_bucket: dict[tuple[str, int], list[list[list[float]]]] = {}
    for item in raw_items:
        coords = _dedup_coords(item.get("coords") or [])
        if len(coords) < 2:
            continue
        cls = str(item.get("road_class") or "")
        lvl = int(item.get("level") or 0)
        by_bucket.setdefault((cls, lvl), []).append(coords)

    merged: list[dict] = []
    for (cls, lvl), segs in by_bucket.items():
        used = [False] * len(segs)
        for i in range(len(segs)):
            if used[i]:
                continue
            used[i] = True
            chain = [list(p) for p in segs[i]]

            # Extend tail repeatedly
            while True:
                t_end = _unit_tan(chain[-2], chain[-1])
                if t_end is None:
                    break
                best_j = -1
                best_rev = False
                best_d2 = tol2
                for j in range(len(segs)):
                    if used[j]:
                        continue
                    c = segs[j]
                    d_head = _dist2(chain[-1], c[0])
                    if d_head <= best_d2:
                        t_cand = _unit_tan(c[0], c[1])
                        if t_cand and (t_end[0] * t_cand[0] + t_end[1] * t_cand[1]) >= cos_thresh:
                            best_d2 = d_head
                            best_j = j
                            best_rev = False
                    if not directed_only:
                        d_tail = _dist2(chain[-1], c[-1])
                        if d_tail <= best_d2:
                            t_cand = _unit_tan(c[-1], c[-2])
                            if t_cand and (t_end[0] * t_cand[0] + t_end[1] * t_cand[1]) >= cos_thresh:
                                best_d2 = d_tail
                                best_j = j
                                best_rev = True
                if best_j < 0:
                    break
                used[best_j] = True
                ext = list(reversed(segs[best_j])) if best_rev else segs[best_j]
                chain.extend([list(p) for p in ext[1:]])

            # Extend head repeatedly
            while True:
                t_start = _unit_tan(chain[0], chain[1])
                if t_start is None:
                    break
                best_j = -1
                best_rev = False
                best_d2 = tol2
                for j in range(len(segs)):
                    if used[j]:
                        continue
                    c = segs[j]
                    d_tail = _dist2(c[-1], chain[0])
                    if d_tail <= best_d2:
                        t_cand = _unit_tan(c[-2], c[-1])
                        if t_cand and (t_cand[0] * t_start[0] + t_cand[1] * t_start[1]) >= cos_thresh:
                            best_d2 = d_tail
                            best_j = j
                            best_rev = False
                    if not directed_only:
                        d_head = _dist2(c[0], chain[0])
                        if d_head <= best_d2:
                            t_cand = _unit_tan(c[1], c[0])
                            if t_cand and (t_cand[0] * t_start[0] + t_cand[1] * t_start[1]) >= cos_thresh:
                                best_d2 = d_head
                                best_j = j
                                best_rev = True
                if best_j < 0:
                    break
                used[best_j] = True
                pre = list(reversed(segs[best_j])) if best_rev else segs[best_j]
                chain = [list(p) for p in pre[:-1]] + chain

            chain = _dedup_coords(chain, min_step=0.4)
            if len(chain) >= 2 and _polyline_length(chain) >= min_len_m:
                merged.append({"road_class": cls, "level": lvl, "coords": chain})
    return merged


def _build_directed_lane(
    lane_id: str,
    kind: str,
    level: int,
    coords: list[list[float]],
    offset_right_m: float,
    speed_mps: float,
    basis: dict,
    z_mean_rel: float,
    canvas_px: int,
) -> dict | None:
    """Offset a 3D centerline to a right-hand lane and project to canvas + metric camera depth."""
    n = len(coords)
    if n < 2:
        return None

    inv_sqrt2 = 1.0 / math.sqrt(2.0)
    offset_pts: list[tuple[float, float, float, float]] = []
    for i in range(n):
        if i == 0:
            tan = _unit_tan(coords[0], coords[1])
        elif i == n - 1:
            tan = _unit_tan(coords[-2], coords[-1])
        else:
            t1 = _unit_tan(coords[i - 1], coords[i])
            t2 = _unit_tan(coords[i], coords[i + 1])
            if t1 and t2:
                sx, sy = t1[0] + t2[0], t1[1] + t2[1]
                sl = math.hypot(sx, sy)
                tan = (sx / sl, sy / sl) if sl > 1e-4 else t1
            else:
                tan = t1 or t2
        if tan is None:
            continue
        tx, ty = tan
        nx, ny = ty, -tx
        wx = float(coords[i][0]) + nx * offset_right_m
        wy = float(coords[i][1]) + ny * offset_right_m
        wz = float(coords[i][2]) + 1.0
        ang = math.atan2(ty, tx) % (2.0 * math.pi)
        offset_pts.append((wx, wy, wz, ang))

    if len(offset_pts) < 2:
        return None

    pts_out: list[list[float]] = []
    cum_m = 0.0
    in_bounds = 0
    for idx, (wx, wy, wz, ang) in enumerate(offset_pts):
        if idx > 0:
            px_w, py_w = offset_pts[idx - 1][0], offset_pts[idx - 1][1]
            cum_m += math.hypot(wx - px_w, wy - py_w)
        px, py = _project_from_basis(basis, wx, wy, wz)
        if -24.0 <= px <= canvas_px + 24.0 and -24.0 <= py <= canvas_px + 24.0:
            in_bounds += 1
        cam_d_m = 3200.0 + 0.5 * (wx + wy) - (wz - z_mean_rel) * inv_sqrt2
        pts_out.append([round(px, 2), round(py, 2), round(cam_d_m, 2), round(ang, 4), round(cum_m, 2)])

    if in_bounds < 2 or cum_m < 25.0:
        return None

    return {
        "id": lane_id,
        "kind": kind,
        "level": level,
        "length_m": round(cum_m, 2),
        "speed_mps": speed_mps,
        "pts": pts_out,
    }


def _pack_depth_16_to_rg(depth16_path: Path, rg_out_path: Path) -> None:
    """Pack lossless uint16 PNG into opaque RGB PNG (R=high byte, G=low byte, B=0)."""
    with Image.open(depth16_path) as im:
        arr16 = np.array(im, dtype=np.uint16)
    h, w = arr16.shape
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    rgb[:, :, 0] = (arr16 >> 8).astype(np.uint8)
    rgb[:, :, 1] = (arr16 & 0xFF).astype(np.uint8)
    rg_out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb, mode="RGB").save(rg_out_path, format="PNG")


def _run_blender_calibrated_depth(
    cfg: dict,
    scene_json: Path,
    style: str,
    world_span_m: float,
    depth_res: int,
    out_16_path: Path,
    workers: int,
) -> None:
    blender_script = resolve_path("rendering/blender/render_depth_calibrated.py")
    depth_dir = out_16_path.parent
    depth_dir.mkdir(parents=True, exist_ok=True)

    if world_span_m <= 2600.0:
        log_file = depth_dir / "depth_cal_log.json"
        if log_file.exists():
            log_file.unlink()
        cmd = [
            "blender-launcher.exe",
            "--background",
            "--python",
            str(blender_script),
            "--",
            "--scene",
            str(scene_json),
            "--style",
            style,
            "--out",
            str(out_16_path),
            "--world-span",
            str(world_span_m),
            "--res",
            str(depth_res),
            "--d-min",
            str(DEPTH_MIN_M),
            "--d-max",
            str(DEPTH_MAX_M),
            "--log-file",
            str(log_file),
        ]
        print(f"Rendering calibrated {depth_res}x{depth_res} depth pass (vehicles excluded)...", flush=True)
        subprocess.run(cmd, check=True)
        deadline = time.perf_counter() + 600
        while not log_file.exists():
            if time.perf_counter() > deadline:
                raise TimeoutError(f"Timed out waiting for depth log: {log_file}")
            time.sleep(0.5)
        res = json.loads(log_file.read_text(encoding="utf-8"))
        if res.get("status") != "ok":
            raise RuntimeError(f"Calibrated depth render failed:\n{res.get('traceback') or res.get('error')}")
        return

    # Chunked fallback for very large cities (> 2.6 km)
    chunk_cfg = cfg.get("chunking", {})
    grid_n = int(chunk_cfg.get("grid_n", 4))
    halo_m = float(chunk_cfg.get("cell_halo_m", 220.0))
    cell_res = max(256, depth_res // grid_n)
    global_cx, global_cy, z_min_m, z_mean_rel = _compute_global_frame(cfg)
    cell_dir = depth_dir / "_cells_cal"
    cell_dir.mkdir(parents=True, exist_ok=True)

    def _run_cell(tx: int, ty: int) -> tuple[int, int, Path]:
        clip_bbox = _cell_clip_bbox_metric(
            tx, ty, grid_n, world_span_m, global_cx, global_cy, z_mean_rel, halo_m=halo_m
        )
        c_scene = cell_dir / f"tmp_scene_{tx}_{ty}.json"
        c_out = cell_dir / f"cal_{tx}_{ty}.png"
        c_log = cell_dir / f"cal_{tx}_{ty}_log.json"
        if c_log.exists():
            c_log.unlink()
        try:
            export_scene(
                cfg,
                clip_bbox_metric=clip_bbox,
                origin_override=(global_cx, global_cy),
                z_min_override=z_min_m,
                z_mean_override=z_mean_rel,
                out_path_override=c_scene,
            )
            cmd = [
                "blender-launcher.exe",
                "--background",
                "--python",
                str(blender_script),
                "--",
                "--scene",
                str(c_scene),
                "--style",
                style,
                "--out",
                str(c_out),
                "--world-span",
                str(world_span_m),
                "--grid-n",
                str(grid_n),
                "--single-cell",
                f"{tx},{ty}",
                "--res",
                str(cell_res),
                "--d-min",
                str(DEPTH_MIN_M),
                "--d-max",
                str(DEPTH_MAX_M),
                "--log-file",
                str(c_log),
            ]
            subprocess.run(cmd, check=True)
            deadline = time.perf_counter() + 600
            while not c_log.exists():
                if time.perf_counter() > deadline:
                    raise TimeoutError(f"Timed out waiting for cell ({tx},{ty}) depth log")
                time.sleep(0.5)
        finally:
            if c_scene.exists():
                c_scene.unlink()
        res = json.loads(c_log.read_text(encoding="utf-8"))
        if res.get("status") != "ok":
            raise RuntimeError(f"Cell ({tx},{ty}) depth failed: {res.get('error')}")
        return tx, ty, c_out

    cells = [(tx, ty) for ty in range(grid_n) for tx in range(grid_n)]
    master = Image.new("I;16", (grid_n * cell_res, grid_n * cell_res), 0)
    with ThreadPoolExecutor(max_workers=max(1, min(2, workers))) as pool:
        futs = [pool.submit(_run_cell, tx, ty) for tx, ty in cells]
        for fut in as_completed(futs):
            tx, ty, c_out = fut.result()
            with Image.open(c_out) as cim:
                master.paste(cim, (tx * cell_res, ty * cell_res))
    if master.width != depth_res:
        master = master.resize((depth_res, depth_res), Image.Resampling.NEAREST)
    master.save(out_16_path, format="PNG")


def build_traffic_layer(
    config_path: str | Path,
    city_id: str,
    style: str = "ligne_claire",
    depth_res: int = 1024,
    skip_depth: bool = False,
    workers: int = 2,
) -> Path:
    t0 = time.perf_counter()
    cfg = load_config(config_path)
    city_tiles_root = resolve_path(f"output/tiles/{city_id}")
    meta_path = city_tiles_root / "city_meta.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"Missing {meta_path}; bake base tiles before building traffic layer.")
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))

    canvas_px = int(city_meta["canvas_px"])
    world_span_m = float(city_meta["world_span_m"])
    basis = city_meta["camera_projection"]
    global_cx, global_cy, z_min_m, z_mean_rel = _compute_global_frame(cfg)

    depth_dir = city_tiles_root / "_depth"
    depth_dir.mkdir(parents=True, exist_ok=True)
    depth_16_path = depth_dir / "depth_calibrated_16.png"
    depth_rg_path = depth_dir / "cam_depth_rg.png"

    full_clip = _cell_clip_bbox_metric(
        0, 0, grid_n=1, world_span_m=world_span_m, global_cx=global_cx, global_cy=global_cy, z_mean_rel=z_mean_rel, halo_m=220.0
    )
    tmp_scene = depth_dir / f"tmp_traffic_scene_{city_id}.json"
    print(f"Exporting 3D road/tram scene for {city_id}...", flush=True)
    try:
        exported_path = export_scene(
            cfg,
            clip_bbox_metric=full_clip,
            origin_override=(global_cx, global_cy),
            z_min_override=z_min_m,
            z_mean_override=z_mean_rel,
            out_path_override=tmp_scene,
        )
        scene_data = json.loads(exported_path.read_text(encoding="utf-8"))

        if not skip_depth:
            _run_blender_calibrated_depth(cfg, tmp_scene, style, world_span_m, depth_res, depth_16_path, workers)
        elif not depth_16_path.exists():
            raise FileNotFoundError(f"--skip-depth passed but {depth_16_path} does not exist.")
    finally:
        if tmp_scene.exists():
            tmp_scene.unlink()

    _pack_depth_16_to_rg(depth_16_path, depth_rg_path)

    roads = [r for r in scene_data.get("roads", []) if r.get("group") == "road_major"]
    local_segs = list(scene_data.get("local_roads") or [])
    oneway_classes = {"motorway", "motorway_link", "trunk_link"}
    oneway_segs = [r for r in roads if str(r.get("road_class") or "").lower() in oneway_classes]
    twoway_segs = [r for r in roads if str(r.get("road_class") or "").lower() not in oneway_classes]
    tram_segs = list(scene_data.get("tram_lines") or [])

    lanes: list[dict] = []
    lane_idx = 0

    for item in _merge_road_segments(oneway_segs, directed_only=True, min_len_m=35.0):
        r_cls = item["road_class"].lower()
        lvl = item["level"]
        coords = item["coords"]
        if r_cls == "motorway":
            offsets = (-1.8, 1.8)
            spd = 19.0
        else:
            offsets = (0.0,)
            spd = 14.0
        for off in offsets:
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}",
                "motorway",
                lvl,
                coords,
                offset_right_m=off,
                speed_mps=spd,
                basis=basis,
                z_mean_rel=z_mean_rel,
                canvas_px=canvas_px,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(twoway_segs, directed_only=False, min_len_m=40.0):
        lvl = item["level"]
        coords = item["coords"]
        for direction_coords in (coords, list(reversed(coords))):
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}",
                "arterial",
                lvl,
                direction_coords,
                offset_right_m=2.0,
                speed_mps=9.5,
                basis=basis,
                z_mean_rel=z_mean_rel,
                canvas_px=canvas_px,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(local_segs, directed_only=False, min_len_m=30.0):
        lvl = item["level"]
        coords = item["coords"]
        for direction_coords in (coords, list(reversed(coords))):
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}",
                "local",
                lvl,
                direction_coords,
                offset_right_m=1.45,
                speed_mps=8.0,
                basis=basis,
                z_mean_rel=z_mean_rel,
                canvas_px=canvas_px,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(tram_segs, directed_only=False, min_len_m=35.0):
        lane = _build_directed_lane(
            f"lane_{lane_idx:04d}",
            "tram",
            item["level"],
            item["coords"],
            offset_right_m=0.0,
            speed_mps=7.5,
            basis=basis,
            z_mean_rel=z_mean_rel,
            canvas_px=canvas_px,
        )
        if lane:
            lanes.append(lane)
            lane_idx += 1

    traffic_payload = {
        "city_id": city_id,
        "canvas_px": canvas_px,
        "world_span_m": world_span_m,
        "depth_map": "_depth/cam_depth_rg.png",
        "depth_res": depth_res,
        "depth_min_m": DEPTH_MIN_M,
        "depth_max_m": DEPTH_MAX_M,
        "depth_bias_m": DEPTH_BIAS_M,
        "lanes": lanes,
    }
    out_json = city_tiles_root / "traffic.json"
    out_json.write_text(json.dumps(traffic_payload, separators=(",", ":")), encoding="utf-8")

    by_kind = {}
    for ln in lanes:
        by_kind[ln["kind"]] = by_kind.get(ln["kind"], 0) + 1
    print(
        f"[TRAFFIC OK] {out_json} ({len(lanes)} lanes: {by_kind}) + {depth_rg_path} in {time.perf_counter() - t0:.1f}s",
        flush=True,
    )
    return out_json


def main() -> None:
    parser = argparse.ArgumentParser(description="Build calibrated depth map and traffic.json for a Tiny World city")
    parser.add_argument("--config", required=True)
    parser.add_argument("--city-id", required=True)
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--depth-res", type=int, default=1024)
    parser.add_argument("--skip-depth", action="store_true")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    build_traffic_layer(
        config_path=args.config,
        city_id=args.city_id,
        style=args.style,
        depth_res=args.depth_res,
        skip_depth=args.skip_depth,
        workers=args.workers,
    )


if __name__ == "__main__":
    main()
