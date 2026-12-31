"""City-agnostic calibrated depth & vector traffic-lane builder for Mini Cities."""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json, replace_with_retry
from engine.sectors import (
    cell_clip_bbox_metric as _cell_clip_bbox_metric,
    cell_to_sector,
    parse_sector_id,
    resolve_sector_config,
    sector_cell_coords,
    sector_id_str,
)
from rendering.build_city_tiles import _verify_png
from rendering.common.blender_runner import run_blender_script
from rendering.common.camera import (
    DEPTH_MAX_M,
    DEPTH_MIN_M,
    SINGLE_PASS_DEPTH_MAX_SPAN_M,
    compute_camera_depth_m,
)
from rendering.common.projection import get_chunk_frame, project_rel_point
from rendering.geometry.export_scene import export_scene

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
    snap_tol_m: float = 2.5,
    max_dz_m: float = 3.5,
    max_turn_deg: float = 55.0,
    min_len_m: float = 25.0,
) -> list[dict]:
    """Greedily chain connected 3D segments across level/class seams when XY, Z, and tangent align."""
    cos_thresh = math.cos(math.radians(max_turn_deg))
    tol2 = snap_tol_m * snap_tol_m

    segs: list[dict] = []
    for item in raw_items:
        coords = _dedup_coords(item.get("coords") or [])
        if len(coords) < 2:
            continue
        segs.append(
            {
                "coords": coords,
                "tier": str(item.get("tier") or item.get("road_class") or ""),
                "road_class": str(item.get("road_class") or ""),
                "level": int(item.get("level") or 0),
                "len": _polyline_length(coords),
            }
        )

    used = [False] * len(segs)
    cell_size = max(float(snap_tol_m), 1e-6)
    inv_cell = 1.0 / cell_size
    head_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    tail_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, seg in enumerate(segs):
        c0 = seg["coords"][0]
        c1 = seg["coords"][-1]
        head_grid[(math.floor(c0[0] * inv_cell), math.floor(c0[1] * inv_cell))].append(idx)
        tail_grid[(math.floor(c1[0] * inv_cell), math.floor(c1[1] * inv_cell))].append(idx)

    def _nearby_unused(pt: list[float], grids: tuple[dict[tuple[int, int], list[int]], ...]) -> list[int]:
        gx = math.floor(pt[0] * inv_cell)
        gy = math.floor(pt[1] * inv_cell)
        cands: set[int] = set()
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                key = (gx + dx, gy + dy)
                for grid in grids:
                    bucket = grid.get(key)
                    if bucket:
                        for j in bucket:
                            if not used[j]:
                                cands.add(j)
        return sorted(cands)

    tail_grids = (head_grid,) if directed_only else (head_grid, tail_grid)
    head_grids = (tail_grid,) if directed_only else (tail_grid, head_grid)

    merged: list[dict] = []
    for i in range(len(segs)):
        if used[i]:
            continue
        used[i] = True
        chain = deque(list(p) for p in segs[i]["coords"])
        tier_len = {segs[i]["tier"]: segs[i]["len"]}
        has_motorway = segs[i]["road_class"].lower() == "motorway"
        max_lvl = segs[i]["level"]

        # Extend tail repeatedly
        while True:
            t_end = _unit_tan(chain[-2], chain[-1])
            if t_end is None:
                break
            best_j = -1
            best_rev = False
            best_d2 = tol2
            for j in _nearby_unused(chain[-1], tail_grids):
                c = segs[j]["coords"]
                if abs(chain[-1][2] - c[0][2]) <= max_dz_m:
                    d_head = _dist2(chain[-1], c[0])
                    if d_head <= best_d2:
                        t_cand = _unit_tan(c[0], c[1])
                        if t_cand and (t_end[0] * t_cand[0] + t_end[1] * t_cand[1]) >= cos_thresh:
                            best_d2 = d_head
                            best_j = j
                            best_rev = False
                if not directed_only and abs(chain[-1][2] - c[-1][2]) <= max_dz_m:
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
            sj = segs[best_j]
            tier_len[sj["tier"]] = tier_len.get(sj["tier"], 0.0) + sj["len"]
            has_motorway = has_motorway or (sj["road_class"].lower() == "motorway")
            max_lvl = max(max_lvl, sj["level"])
            ext = list(reversed(sj["coords"])) if best_rev else sj["coords"]
            chain.extend(list(p) for p in ext[1:])

        # Extend head repeatedly
        while True:
            t_start = _unit_tan(chain[0], chain[1])
            if t_start is None:
                break
            best_j = -1
            best_rev = False
            best_d2 = tol2
            for j in _nearby_unused(chain[0], head_grids):
                c = segs[j]["coords"]
                if abs(c[-1][2] - chain[0][2]) <= max_dz_m:
                    d_tail = _dist2(c[-1], chain[0])
                    if d_tail <= best_d2:
                        t_cand = _unit_tan(c[-2], c[-1])
                        if t_cand and (t_cand[0] * t_start[0] + t_cand[1] * t_start[1]) >= cos_thresh:
                            best_d2 = d_tail
                            best_j = j
                            best_rev = False
                if not directed_only and abs(c[0][2] - chain[0][2]) <= max_dz_m:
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
            sj = segs[best_j]
            tier_len[sj["tier"]] = tier_len.get(sj["tier"], 0.0) + sj["len"]
            has_motorway = has_motorway or (sj["road_class"].lower() == "motorway")
            max_lvl = max(max_lvl, sj["level"])
            pre = list(reversed(sj["coords"])) if best_rev else sj["coords"]
            chain.extendleft(list(p) for p in reversed(pre[:-1]))

        deduped = _dedup_coords(list(chain), min_step=0.4)
        total_len = _polyline_length(deduped)
        if len(deduped) >= 2 and total_len >= min_len_m:
            art_len = tier_len.get("arterial", 0.0)
            dom_tier = "arterial" if art_len >= 0.35 * total_len else max(tier_len, key=tier_len.get)
            merged.append(
                {
                    "tier": dom_tier,
                    "road_class": "motorway" if has_motorway else dom_tier,
                    "level": max_lvl,
                    "coords": deduped,
                }
            )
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
    pair_key: str | None = None,
    depth_mode: str = "global",
    grid_n: int = 1,
    world_span_m: float = 0.0,
    bounds_px: tuple[float, float, float, float] | None = None,
) -> dict | None:
    """Offset a 3D centerline to a right-hand lane and project to canvas + metric camera depth."""
    n = len(coords)
    if n < 2:
        return None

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
    world_pts: list[list[float]] = []
    cum_m = 0.0
    in_bounds = 0
    bx0, by0, bx1, by1 = bounds_px if bounds_px is not None else (0.0, 0.0, float(canvas_px), float(canvas_px))
    for idx, (wx, wy, wz, ang) in enumerate(offset_pts):
        if idx > 0:
            px_w, py_w = offset_pts[idx - 1][0], offset_pts[idx - 1][1]
            cum_m += math.hypot(wx - px_w, wy - py_w)
        px, py = project_rel_point(wx, wy, wz, basis)
        if bx0 - 24.0 <= px <= bx1 + 24.0 and by0 - 24.0 <= py <= by1 + 24.0:
            in_bounds += 1
        cam_d_m = compute_camera_depth_m(
            wx,
            wy,
            wz,
            z_mean_rel,
            py=py,
            canvas_px=canvas_px,
            grid_n=grid_n,
            world_span_m=world_span_m,
            depth_mode=depth_mode,
        )
        pts_out.append([round(px, 2), round(py, 2), round(cam_d_m, 2), round(ang, 4), round(cum_m, 2)])
        world_pts.append([round(wx, 3), round(wy, 3), round(wz, 3), round(ang, 4), round(cum_m, 3)])

    if in_bounds < 2 or cum_m < 25.0:
        return None

    return {
        "id": lane_id,
        "kind": kind,
        "level": level,
        "length_m": round(cum_m, 2),
        "speed_mps": speed_mps,
        "pts": pts_out,
        "world_pts": world_pts,
        "pair_key": pair_key,
    }


def _unpack_rg_depth(depth_rg_path: Path, d_min: float, d_max: float) -> np.ndarray:
    with Image.open(depth_rg_path) as im:
        rgb = np.array(im, dtype=np.uint16)
    u16 = (rgb[:, :, 0] << 8) | rgb[:, :, 1]
    return d_min + (u16.astype(np.float64) / 65535.0) * (d_max - d_min)


def _classify_endpoint(
    pt: list[float],
    world_pt: list[float],
    depth_m: np.ndarray,
    canvas_px: int,
    d_bias: float,
    core_w: float,
    core_h: float,
    bounds_px: tuple[float, float, float, float] | None = None,
) -> tuple[bool, bool]:
    """Return (is_hidden, is_perimeter) for a lane endpoint."""
    wx, wy = float(world_pt[0]), float(world_pt[1])
    px, py, cam_d_m = float(pt[0]), float(pt[1]), float(pt[2])
    if bounds_px is not None:
        bx0, by0, bx1, by1 = bounds_px
        is_perimeter = px <= bx0 + 24.0 or px >= bx1 - 24.0 or py <= by0 + 24.0 or py >= by1 - 24.0
        if px < bx0 + 12.0 or px > bx1 - 12.0 or py < by0 + 12.0 or py > by1 - 12.0:
            is_occluded = True
        else:
            d_res = depth_m.shape[0]
            ix = min(d_res - 1, max(0, int(round((px - bx0) * (d_res / max(1.0, bx1 - bx0))))))
            iy = min(d_res - 1, max(0, int(round((py - by0) * (d_res / max(1.0, by1 - by0))))))
            is_occluded = cam_d_m > float(depth_m[iy, ix]) + d_bias + 1.2
        return (is_occluded or is_perimeter), is_perimeter

    is_perimeter = abs(wx) >= (core_w * 0.5 - 25.0) or abs(wy) >= (core_h * 0.5 - 25.0)
    if px < 12.0 or px > canvas_px - 12.0 or py < 12.0 or py > canvas_px - 12.0:
        is_occluded = True
    else:
        d_res = depth_m.shape[0]
        scale = d_res / float(canvas_px)
        ix = min(d_res - 1, max(0, int(round(px * scale))))
        iy = min(d_res - 1, max(0, int(round(py * scale))))
        is_occluded = cam_d_m > float(depth_m[iy, ix]) + d_bias + 1.2
    return (is_occluded or is_perimeter), is_perimeter


def _build_and_prune_lane_graph(
    lanes: list[dict],
    depth_m: np.ndarray,
    canvas_px: int,
    d_bias: float,
    core_size_m: list[float],
    bounds_px: tuple[float, float, float, float] | None = None,
) -> tuple[list[dict], dict]:
    """Connect 3D lane intersections and iteratively prune open-view dead-ends and orphans."""
    n = len(lanes)
    core_w = float(core_size_m[0])
    core_h = float(core_size_m[1])
    ramp_cos = math.cos(math.radians(85.0))
    next_raw: list[list[list]] = [[] for _ in range(n)]

    # Spatial index of all candidate target lane vertices (cell size >= max search radius 14.0 m)
    search_cell_m = 14.0
    inv_search_cell = 1.0 / search_cell_m
    pt_grid: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for j, lj in enumerate(lanes):
        w_list = lj["world_pts"]
        len_j = lj["length_m"]
        for k in range(len(w_list) - 1):
            wj = w_list[k]
            if k > 0 and (len_j - wj[4]) < 8.0:
                continue
            key = (math.floor(wj[0] * inv_search_cell), math.floor(wj[1] * inv_search_cell))
            pt_grid[key].append((j, k))

    for i in range(n):
        li = lanes[i]
        wi_end = li["world_pts"][-1]
        ex, ey, ez, e_ang = wi_end[0], wi_end[1], wi_end[2], wi_end[3]
        tx_e, ty_e = math.cos(e_ang), math.sin(e_ang)
        ki = li["kind"]
        pi = li.get("pair_key")

        gx = math.floor(ex * inv_search_cell)
        gy = math.floor(ey * inv_search_cell)
        cand_by_lane: dict[int, list[int]] = defaultdict(list)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                bucket = pt_grid.get((gx + dx, gy + dy))
                if bucket:
                    for j, k in bucket:
                        cand_by_lane[j].append(k)

        for j in sorted(cand_by_lane):
            lj = lanes[j]
            kj = lj["kind"]
            pj = lj.get("pair_key")

            if ki == "tram":
                if kj != "tram":
                    continue
                max_xy_start, max_xy_mid, max_dz = 8.0, 8.0, 2.5
                min_dot = -0.30
            elif ki == "motorway":
                if kj == "motorway":
                    max_xy_start, max_xy_mid, max_dz = 14.0, 11.0, 3.0
                    min_dot = -0.25
                elif kj in ("arterial", "local"):
                    max_xy_start, max_xy_mid, max_dz = 13.0, 13.0, 3.0
                    min_dot = ramp_cos
                else:
                    continue
            else:
                if kj == "motorway":
                    max_xy_start, max_xy_mid, max_dz = 13.0, 13.0, 3.0
                    min_dot = ramp_cos
                elif kj in ("arterial", "local"):
                    if pi is not None and pi == pj:
                        continue
                    max_xy_start, max_xy_mid, max_dz = 12.0, 10.5, 2.8
                    min_dot = -0.30
                else:
                    continue

            if i == j and ki != "tram":
                continue

            w_list = lj["world_pts"]
            best_cand = None
            best_d2 = 1e18

            for k in sorted(cand_by_lane[j]):
                if i == j and k >= 1:
                    break
                wj = w_list[k]
                max_xy = max_xy_start if k == 0 else max_xy_mid
                if abs(ez - wj[2]) > max_dz:
                    continue
                d2 = (ex - wj[0]) ** 2 + (ey - wj[1]) ** 2
                if d2 > max_xy * max_xy:
                    continue
                dot = tx_e * math.cos(wj[3]) + ty_e * math.sin(wj[3])
                if dot < min_dot:
                    continue
                # Slightly prefer clean lane-start joins (k==0) over mid-lane cuts
                score_d2 = d2 if k == 0 else d2 + 2.0
                if score_d2 < best_d2:
                    best_d2 = score_d2
                    best_cand = [j, round(float(wj[4]), 2), round(float(dot), 3)]

            if best_cand is not None:
                next_raw[i].append(best_cand)

        next_raw[i].sort(key=lambda item: item[2], reverse=True)

    start_cls = [
        _classify_endpoint(ln["pts"][0], ln["world_pts"][0], depth_m, canvas_px, d_bias, core_w, core_h, bounds_px=bounds_px)
        for ln in lanes
    ]
    end_cls = [
        _classify_endpoint(ln["pts"][-1], ln["world_pts"][-1], depth_m, canvas_px, d_bias, core_w, core_h, bounds_px=bounds_px)
        for ln in lanes
    ]
    start_hidden = [c[0] for c in start_cls]
    start_perim = [c[1] for c in start_cls]
    end_hidden = [c[0] for c in end_cls]
    end_perim = [c[1] for c in end_cls]

    active = [True] * n
    in_deg = [0] * n
    out_deg = [0] * n
    prev_raw: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        edges = next_raw[i]
        out_deg[i] = len(edges)
        for edge in edges:
            j = edge[0]
            in_deg[j] += 1
            prev_raw[j].append(i)

    prune_q: deque[int] = deque()
    for i in range(n):
        if (not end_hidden[i] and out_deg[i] == 0) or (not start_hidden[i] and in_deg[i] == 0):
            active[i] = False
            prune_q.append(i)

    while prune_q:
        u = prune_q.popleft()
        for edge in next_raw[u]:
            v = edge[0]
            if active[v]:
                in_deg[v] -= 1
                if not start_hidden[v] and in_deg[v] == 0:
                    active[v] = False
                    prune_q.append(v)
        for p in prev_raw[u]:
            if active[p]:
                out_deg[p] -= 1
                if not end_hidden[p] and out_deg[p] == 0:
                    active[p] = False
                    prune_q.append(p)

    old_to_new: dict[int, int] = {}
    kept_lanes: list[dict] = []
    for i in range(n):
        if active[i]:
            old_to_new[i] = len(kept_lanes)
            kept_lanes.append(lanes[i])

    total_edges = 0
    hidden_starts = 0
    hidden_ends = 0
    open_dead_ends = 0
    open_orphans = 0
    in_final = [0] * len(kept_lanes)

    for old_i, new_i in old_to_new.items():
        ln = kept_lanes[new_i]
        remapped_next = []
        for target_old, target_dist, dot in next_raw[old_i]:
            if target_old in old_to_new:
                new_j = old_to_new[target_old]
                remapped_next.append([new_j, target_dist, dot])
                in_final[new_j] += 1
        total_edges += len(remapped_next)
        sh = start_hidden[old_i]
        eh = end_hidden[old_i]
        if sh:
            hidden_starts += 1
        if eh:
            hidden_ends += 1
        if not eh and len(remapped_next) == 0:
            open_dead_ends += 1
        ln["id"] = f"lane_{new_i:04d}"
        ln["start_hidden"] = sh
        ln["end_hidden"] = eh
        ln["start_perimeter"] = start_perim[old_i]
        ln["end_perimeter"] = end_perim[old_i]
        ln["next"] = remapped_next
        ln.pop("world_pts", None)
        ln.pop("pair_key", None)

    for new_i, ln in enumerate(kept_lanes):
        if not ln["start_hidden"] and in_final[new_i] == 0:
            open_orphans += 1

    stats = {
        "raw_lanes": n,
        "kept_lanes": len(kept_lanes),
        "pruned_lanes": n - len(kept_lanes),
        "transitions": total_edges,
        "start_hidden": hidden_starts,
        "end_hidden": hidden_ends,
        "open_dead_ends": open_dead_ends,
        "open_orphans": open_orphans,
    }
    return kept_lanes, stats


def _save_png_atomic(img: Image.Image, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.tmp.{os.getpid()}")
    try:
        img.save(tmp_path, format="PNG")
        replace_with_retry(tmp_path, out_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _pack_depth_16_to_rg(depth16_path: Path, rg_out_path: Path) -> None:
    """Pack lossless uint16 PNG into opaque RGB PNG (R=high byte, G=low byte, B=0)."""
    with Image.open(depth16_path) as im:
        arr16 = np.array(im, dtype=np.uint16)
    h, w = arr16.shape
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    rgb[:, :, 0] = (arr16 >> 8).astype(np.uint8)
    rgb[:, :, 1] = (arr16 & 0xFF).astype(np.uint8)
    img_rg = Image.fromarray(rgb, mode="RGB")
    try:
        _save_png_atomic(img_rg, rg_out_path)
    finally:
        img_rg.close()


_CELL_CAL_RE = re.compile(r"^cell_(\d+)_(\d+)_depth_cal\.png$")
_SECTOR_DEPTH_RE = re.compile(r"^s_(\d+)_(\d+)_depth_16\.png$")


def stitch_sector_calibrated_depths(
    cfg: dict,
    city_id: str,
    sector_specs: list[str] | None = None,
    *,
    style: str = "ligne_claire",
    depth_res: int = 1024,
    only_stale: bool = False,
    existing_only: bool = False,
    dry_run: bool = False,
    city_tiles_root: Path | None = None,
) -> dict[str, Any]:
    """Re-stitch calibrated sector depth PNGs from existing cell_*_depth_cal.png files (zero Blender)."""
    t0 = time.perf_counter()
    frame = get_chunk_frame(cfg)
    grid_n = frame.grid_n
    sector_cells = frame.sector_cells

    tiles_root = city_tiles_root if city_tiles_root is not None else resolve_path(f"output/tiles/{city_id}")
    cells_dir = tiles_root / "_cells" / style
    depth_sec_dir = tiles_root / "_depth" / "sectors"
    fallback_cal_dir = depth_sec_dir / "_cells_cal"

    if sector_specs:
        target_sectors = sorted({parse_sector_id(spec, cfg) for spec in sector_specs})
    else:
        discovered: set[tuple[int, int]] = set()
        if cells_dir.is_dir():
            for p in cells_dir.iterdir():
                m = _CELL_CAL_RE.match(p.name)
                if m:
                    tx, ty = int(m.group(1)), int(m.group(2))
                    if 0 <= tx < grid_n and 0 <= ty < grid_n:
                        discovered.add(cell_to_sector(tx, ty, sector_cells=sector_cells))
        if depth_sec_dir.is_dir():
            for p in depth_sec_dir.iterdir():
                m = _SECTOR_DEPTH_RE.match(p.name)
                if m:
                    discovered.add((int(m.group(1)), int(m.group(2))))
        target_sectors = sorted(discovered)

    updated: list[str] = []
    skipped_fresh: list[str] = []
    skipped_missing: list[str] = []
    skipped_empty: list[str] = []
    dry_run_plan: list[dict[str, Any]] = []

    cell_res = max(64, depth_res // sector_cells)
    master_px = sector_cells * cell_res

    for sx, sy in target_sectors:
        sid = sector_id_str(sx, sy)
        depth_16_path = depth_sec_dir / f"{sid}_depth_16.png"
        depth_rg_path = depth_sec_dir / f"{sid}_depth_rg.png"
        if existing_only and not depth_rg_path.exists():
            skipped_missing.append(sid)
            continue

        x0_cell = sx * sector_cells
        y0_cell = sy * sector_cells
        cells = sector_cell_coords(sx, sy, sector_cells=sector_cells, grid_n=grid_n)

        has_both_outputs = depth_16_path.exists() and depth_rg_path.exists()
        out_mtime_ns = depth_rg_path.stat().st_mtime_ns if has_both_outputs else -1

        resolved_sources: list[tuple[int, int, Path, bool]] = []
        is_stale = not has_both_outputs
        primary_count = 0
        fallback_count = 0
        for tx, ty in cells:
            primary_p = cells_dir / f"cell_{tx}_{ty}_depth_cal.png"
            fallback_p = fallback_cal_dir / f"cal_{tx}_{ty}.png"
            src_p: Path | None = None
            is_primary = False
            if primary_p.exists() and _verify_png(primary_p):
                src_p = primary_p
                is_primary = True
                primary_count += 1
            elif fallback_p.exists() and _verify_png(fallback_p):
                src_p = fallback_p
                fallback_count += 1
            if src_p is not None:
                resolved_sources.append((tx, ty, src_p, is_primary))
                if not is_stale and src_p.stat().st_mtime_ns > out_mtime_ns:
                    is_stale = True

        if not resolved_sources and not depth_16_path.exists():
            skipped_empty.append(sid)
            continue

        if only_stale and not is_stale:
            skipped_fresh.append(sid)
            continue

        preserved_count = max(0, len(cells) - len(resolved_sources))
        if dry_run:
            dry_run_plan.append(
                {
                    "sector_id": sid,
                    "stale": is_stale,
                    "primary_cells": primary_count,
                    "fallback_cells": fallback_count,
                    "preserved_cells": preserved_count,
                }
            )
            continue

        if depth_16_path.exists() and _verify_png(depth_16_path):
            with Image.open(depth_16_path) as existing_im:
                base_16 = existing_im.convert("I;16") if existing_im.mode != "I;16" else existing_im.copy()
            if base_16.size != (master_px, master_px):
                master = base_16.resize((master_px, master_px), Image.Resampling.NEAREST)
                base_16.close()
            else:
                master = base_16
        else:
            master = Image.new("I;16", (master_px, master_px), 0)

        try:
            for tx, ty, src_p, _is_primary in resolved_sources:
                with Image.open(src_p) as cim:
                    c16 = cim if cim.mode == "I;16" else cim.convert("I;16")
                    try:
                        if c16.size != (cell_res, cell_res):
                            with c16.resize((cell_res, cell_res), Image.Resampling.NEAREST) as resized_c:
                                master.paste(resized_c, ((tx - x0_cell) * cell_res, (ty - y0_cell) * cell_res))
                        else:
                            master.paste(c16, ((tx - x0_cell) * cell_res, (ty - y0_cell) * cell_res))
                    finally:
                        if c16 is not cim:
                            c16.close()

            if master.width != depth_res or master.height != depth_res:
                final_im = master.resize((depth_res, depth_res), Image.Resampling.NEAREST)
                try:
                    _save_png_atomic(final_im, depth_16_path)
                finally:
                    final_im.close()
            else:
                _save_png_atomic(master, depth_16_path)
        finally:
            master.close()

        _pack_depth_16_to_rg(depth_16_path, depth_rg_path)
        updated.append(sid)

    return {
        "updated": updated,
        "skipped_fresh": skipped_fresh,
        "skipped_missing": skipped_missing,
        "skipped_empty": skipped_empty,
        "dry_run_plan": dry_run_plan,
        "elapsed_s": round(time.perf_counter() - t0, 3),
    }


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

    if world_span_m <= SINGLE_PASS_DEPTH_MAX_SPAN_M:
        log_file = depth_dir / "depth_cal_log.json"
        script_args = [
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
        ]
        print(f"Rendering calibrated {depth_res}x{depth_res} depth pass (vehicles excluded)...", flush=True)
        run_blender_script(
            blender_script,
            script_args,
            log_file,
            timeout_s=600,
            poll_interval_s=0.5,
            error_label="Calibrated depth render",
        )
        return

    # Chunked fallback for very large cities (> 2.6 km)
    frame = get_chunk_frame(cfg)
    if frame.grid_n > 4 or (cfg.get("chunking") or {}).get("sector_cache_dir"):
        raise ValueError(
            f"Legacy non-sector calibrated depth fallback refused for grid_n={frame.grid_n} "
            "(use --sector mode for grids > 4x4 or sectored configs)."
        )
    grid_n = frame.grid_n
    halo_m = frame.cell_halo_m
    cfg_z_min_rel, cfg_z_max_rel = frame.z_min_rel_m, frame.z_max_rel_m
    cell_res = max(256, depth_res // grid_n)
    global_cx, global_cy = frame.origin_utm
    z_min_m, z_mean_rel = frame.z_min_m, frame.z_mean_rel_m
    cell_dir = depth_dir / "_cells_cal"
    cell_dir.mkdir(parents=True, exist_ok=True)

    def _run_cell(tx: int, ty: int) -> tuple[int, int, Path]:
        clip_bbox = _cell_clip_bbox_metric(
            tx,
            ty,
            grid_n,
            world_span_m,
            global_cx,
            global_cy,
            z_mean_rel,
            halo_m=halo_m,
            z_min_rel=cfg_z_min_rel,
            z_max_rel=cfg_z_max_rel,
        )
        c_scene = cell_dir / f"tmp_scene_{tx}_{ty}.json"
        c_out = cell_dir / f"cal_{tx}_{ty}.png"
        c_log = cell_dir / f"cal_{tx}_{ty}_log.json"
        try:
            export_scene(
                cfg,
                clip_bbox_metric=clip_bbox,
                origin_override=(global_cx, global_cy),
                z_min_override=z_min_m,
                z_mean_override=z_mean_rel,
                out_path_override=c_scene,
            )
            script_args = [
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
            ]
            run_blender_script(
                blender_script,
                script_args,
                c_log,
                timeout_s=600,
                poll_interval_s=0.5,
                error_label=f"Cell ({tx},{ty}) depth",
            )
        finally:
            if c_scene.exists():
                c_scene.unlink()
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


def _extract_lanes_from_scene(
    scene_data: dict,
    basis: dict,
    z_mean_rel: float,
    canvas_px: int,
    depth_mode: str,
    depth_grid_n: int,
    world_span_m: float,
    bounds_px: tuple[float, float, float, float] | None = None,
) -> list[dict]:
    roads = [r for r in scene_data.get("roads", []) if r.get("group") == "road_major"]
    local_segs = list(scene_data.get("local_roads") or [])
    oneway_classes = {"motorway", "motorway_link", "trunk_link"}
    mway_main_segs = [
        {**r, "tier": "motorway"}
        for r in roads
        if str(r.get("road_class") or "").lower() == "motorway"
    ]
    mway_link_segs = [
        {**r, "tier": "motorway_link"}
        for r in roads
        if str(r.get("road_class") or "").lower() in {"motorway_link", "trunk_link"}
    ]
    surface_segs = [
        {**r, "tier": "arterial"}
        for r in roads
        if str(r.get("road_class") or "").lower() not in oneway_classes
    ] + [{**r, "tier": "local"} for r in local_segs]
    tram_segs = [{**r, "tier": "tram"} for r in (scene_data.get("tram_lines") or [])]

    lanes: list[dict] = []
    lane_idx = 0

    for item in _merge_road_segments(mway_main_segs, directed_only=True, min_len_m=30.0):
        lvl = item["level"]
        coords = item["coords"]
        for off in (-1.8, 1.8):
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}", "motorway", lvl, coords,
                offset_right_m=off, speed_mps=19.0, basis=basis,
                z_mean_rel=z_mean_rel, canvas_px=canvas_px,
                depth_mode=depth_mode, grid_n=depth_grid_n,
                world_span_m=world_span_m, bounds_px=bounds_px,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(mway_link_segs, directed_only=True, min_len_m=30.0):
        lane = _build_directed_lane(
            f"lane_{lane_idx:04d}", "motorway", item["level"], item["coords"],
            offset_right_m=0.0, speed_mps=14.0, basis=basis,
            z_mean_rel=z_mean_rel, canvas_px=canvas_px,
            depth_mode=depth_mode, grid_n=depth_grid_n,
            world_span_m=world_span_m, bounds_px=bounds_px,
        )
        if lane:
            lanes.append(lane)
            lane_idx += 1

    for surf_i, item in enumerate(_merge_road_segments(surface_segs, directed_only=False, min_len_m=28.0)):
        lvl = item["level"]
        coords = item["coords"]
        kind = "arterial" if item["tier"] == "arterial" else "local"
        off_m = 2.0 if kind == "arterial" else 1.45
        spd = 9.5 if kind == "arterial" else 8.0
        pair_key = f"surf_{surf_i}"
        for direction_coords in (coords, list(reversed(coords))):
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}", kind, lvl, direction_coords,
                offset_right_m=off_m, speed_mps=spd, basis=basis,
                z_mean_rel=z_mean_rel, canvas_px=canvas_px, pair_key=pair_key,
                depth_mode=depth_mode, grid_n=depth_grid_n,
                world_span_m=world_span_m, bounds_px=bounds_px,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(tram_segs, directed_only=False, min_len_m=30.0):
        lane = _build_directed_lane(
            f"lane_{lane_idx:04d}", "tram", item["level"], item["coords"],
            offset_right_m=0.0, speed_mps=7.5, basis=basis,
            z_mean_rel=z_mean_rel, canvas_px=canvas_px,
            depth_mode=depth_mode, grid_n=depth_grid_n,
            world_span_m=world_span_m, bounds_px=bounds_px,
        )
        if lane:
            lanes.append(lane)
            lane_idx += 1
    return lanes


def _run_blender_sector_calibrated_depth(
    sec_cfg: dict,
    cells: list[tuple[int, int]],
    grid_n: int,
    sector_cells: int,
    sx: int,
    sy: int,
    style: str,
    world_span_m: float,
    depth_res: int,
    out_16_path: Path,
    workers: int,
    resume: bool = True,
    cells_dir: Path | None = None,
) -> None:
    blender_script = resolve_path("rendering/blender/render_depth_calibrated.py")
    depth_dir = out_16_path.parent
    cell_dir = depth_dir / "_cells_cal"
    cell_dir.mkdir(parents=True, exist_ok=True)
    frame = get_chunk_frame(sec_cfg)
    halo_m = frame.cell_halo_m
    cell_res = max(64, depth_res // sector_cells)
    global_cx, global_cy = frame.origin_utm
    z_min_m, z_mean_rel = frame.z_min_m, frame.z_mean_rel_m
    sec_z_min_rel, sec_z_max_rel = frame.z_min_rel_m, frame.z_max_rel_m
    x0_cell = sx * sector_cells
    y0_cell = sy * sector_cells

    def _run_cell(tx: int, ty: int) -> tuple[int, int, Path, bool]:
        if cells_dir is not None:
            pre_cal = cells_dir / f"cell_{tx}_{ty}_depth_cal.png"
            if pre_cal.exists() and pre_cal.stat().st_size > 100:
                return tx, ty, pre_cal, True
        c_out = cell_dir / f"cal_{tx}_{ty}.png"
        c_log = cell_dir / f"cal_{tx}_{ty}_log.json"
        if resume and c_out.exists() and c_out.stat().st_size > 100 and c_log.exists():
            try:
                if json.loads(c_log.read_text(encoding="utf-8")).get("status") == "ok":
                    return tx, ty, c_out, False
            except Exception as exc:
                print(
                    f"[warn] Corrupt/unreadable calibrated depth log {c_log}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        clip_bbox = _cell_clip_bbox_metric(
            tx,
            ty,
            grid_n,
            world_span_m,
            global_cx,
            global_cy,
            z_mean_rel,
            halo_m=halo_m,
            z_min_rel=sec_z_min_rel,
            z_max_rel=sec_z_max_rel,
        )
        c_scene = cell_dir / f"tmp_scene_{tx}_{ty}.json"
        try:
            export_scene(
                sec_cfg,
                clip_bbox_metric=clip_bbox,
                origin_override=(global_cx, global_cy),
                z_min_override=z_min_m,
                z_mean_override=z_mean_rel,
                out_path_override=c_scene,
            )
            script_args = [
                "--scene", str(c_scene),
                "--style", style,
                "--out", str(c_out),
                "--world-span", str(world_span_m),
                "--grid-n", str(grid_n),
                "--single-cell", f"{tx},{ty}",
                "--res", str(cell_res),
                "--d-min", str(DEPTH_MIN_M),
                "--d-max", str(DEPTH_MAX_M),
            ]
            run_blender_script(
                blender_script,
                script_args,
                c_log,
                timeout_s=600,
                poll_interval_s=0.5,
                error_label=f"Sector depth cell ({tx},{ty})",
            )
        finally:
            c_scene.unlink(missing_ok=True)
        return tx, ty, c_out, False

    master = Image.new("I;16", (sector_cells * cell_res, sector_cells * cell_res), 0)
    total = len(cells)
    done = 0
    reused = 0
    with ThreadPoolExecutor(max_workers=max(1, min(3, workers))) as pool:
        futs = [pool.submit(_run_cell, tx, ty) for tx, ty in cells]
        for fut in as_completed(futs):
            tx, ty, c_out, was_reused = fut.result()
            if was_reused:
                reused += 1
            with Image.open(c_out) as cim:
                if cim.size != (cell_res, cell_res):
                    with cim.resize((cell_res, cell_res), Image.Resampling.NEAREST) as resized_c:
                        master.paste(resized_c, ((tx - x0_cell) * cell_res, (ty - y0_cell) * cell_res))
                else:
                    master.paste(cim, ((tx - x0_cell) * cell_res, (ty - y0_cell) * cell_res))
            done += 1
            if done % 8 == 0 or done == total:
                print(f"  [DEPTH] {done}/{total} cells calibrated (reused={reused})", flush=True)
    print(f"  [DEPTH SUMMARY] {reused}/{total} cells reused single-pass calibrated depth; {total - reused} rendered/cached fallback", flush=True)
    if master.width != depth_res:
        master = master.resize((depth_res, depth_res), Image.Resampling.NEAREST)
    out_16_path.parent.mkdir(parents=True, exist_ok=True)
    master.save(out_16_path, format="PNG")


def build_sector_traffic_layers(
    config_path: str | Path,
    city_id: str,
    sector_specs: list[str],
    style: str = "ligne_claire",
    depth_res: int = 1024,
    skip_depth: bool = False,
    workers: int = 3,
    resume: bool = True,
) -> Path:
    cfg = load_config(config_path)
    frame = get_chunk_frame(cfg)
    grid_n = frame.grid_n
    sector_cells = frame.sector_cells
    cell_px = frame.cell_px
    world_span_m = frame.world_span_m

    city_tiles_root = resolve_path(f"output/tiles/{city_id}")
    meta_path = city_tiles_root / "city_meta.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"Missing {meta_path}; stitch base tiles before building traffic layer.")
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    canvas_px = int(city_meta["canvas_px"])
    basis = city_meta["camera_projection"]
    global_cx, global_cy = frame.origin_utm
    z_min_m, z_mean_rel = frame.z_min_m, frame.z_mean_rel_m

    depth_sec_dir = city_tiles_root / "_depth" / "sectors"
    traffic_sec_dir = city_tiles_root / "traffic"
    depth_sec_dir.mkdir(parents=True, exist_ok=True)
    traffic_sec_dir.mkdir(parents=True, exist_ok=True)

    for spec in sector_specs:
        t0 = time.perf_counter()
        sx, sy = parse_sector_id(spec, cfg)
        sid = sector_id_str(sx, sy)
        sec_cfg = resolve_sector_config(cfg, sx, sy)
        cells = sector_cell_coords(sx, sy, sector_cells=sector_cells, grid_n=grid_n)
        bx0 = sx * sector_cells * cell_px
        by0 = sy * sector_cells * cell_px
        bx1 = min(canvas_px, (sx + 1) * sector_cells * cell_px)
        by1 = min(canvas_px, (sy + 1) * sector_cells * cell_px)
        bounds_px = (float(bx0), float(by0), float(bx1), float(by1))

        depth_16_path = depth_sec_dir / f"{sid}_depth_16.png"
        depth_rg_path = depth_sec_dir / f"{sid}_depth_rg.png"
        if not skip_depth:
            print(f"Building calibrated {depth_res}x{depth_res} depth map for sector {sid} ({len(cells)} cells)...", flush=True)
            _run_blender_sector_calibrated_depth(
                sec_cfg, cells, grid_n, sector_cells, sx, sy, style,
                world_span_m, depth_res, depth_16_path, workers, resume=resume,
                cells_dir=city_tiles_root / "_cells" / style,
            )
        elif not depth_16_path.exists():
            raise FileNotFoundError(f"--skip-depth passed but {depth_16_path} does not exist.")
        _pack_depth_16_to_rg(depth_16_path, depth_rg_path)

        # Compute metric clip bbox covering all cells in this sector
        halo_m = frame.cell_halo_m
        sec_z_min_rel, sec_z_max_rel = frame.z_min_rel_m, frame.z_max_rel_m
        minx = miny = float("inf")
        maxx = maxy = float("-inf")
        for tx, ty in cells:
            cx0, cy0, cx1, cy1 = _cell_clip_bbox_metric(
                tx,
                ty,
                grid_n,
                world_span_m,
                global_cx,
                global_cy,
                z_mean_rel,
                halo_m=halo_m,
                z_min_rel=sec_z_min_rel,
                z_max_rel=sec_z_max_rel,
            )
            minx, miny = min(minx, cx0), min(miny, cy0)
            maxx, maxy = max(maxx, cx1), max(maxy, cy1)

        tmp_scene = depth_sec_dir / f"tmp_traffic_{sid}.json"
        try:
            print(f"Exporting slim road/tram lanes for sector {sid}...", flush=True)
            exported_path = export_scene(
                sec_cfg,
                clip_bbox_metric=(minx, miny, maxx, maxy),
                origin_override=(global_cx, global_cy),
                z_min_override=z_min_m,
                z_mean_override=z_mean_rel,
                out_path_override=tmp_scene,
                layers={"roads", "local_roads", "tram_lines", "water"},
            )
            scene_data = json.loads(exported_path.read_text(encoding="utf-8"))
        finally:
            tmp_scene.unlink(missing_ok=True)

        lanes = _extract_lanes_from_scene(
            scene_data, basis, z_mean_rel, canvas_px,
            depth_mode="cell_local", depth_grid_n=grid_n,
            world_span_m=world_span_m, bounds_px=bounds_px,
        )
        depth_m = _unpack_rg_depth(depth_rg_path, DEPTH_MIN_M, DEPTH_MAX_M)
        core_size_m = list(scene_data.get("core_size_m") or [world_span_m, world_span_m])
        lanes, graph_stats = _build_and_prune_lane_graph(
            lanes, depth_m, canvas_px, DEPTH_BIAS_M, core_size_m, bounds_px=bounds_px
        )
        if graph_stats["open_dead_ends"] != 0:
            raise RuntimeError(f"Sector {sid} open dead ends remain: {graph_stats}")
        if graph_stats["open_orphans"] != 0:
            raise RuntimeError(f"Sector {sid} open orphans remain: {graph_stats}")

        shard_payload = {
            "sector_id": sid,
            "sx": sx,
            "sy": sy,
            "city_id": city_id,
            "canvas_px": canvas_px,
            "world_span_m": world_span_m,
            "bounds_px": [bx0, by0, bx1, by1],
            "depth_map": f"_depth/sectors/{sid}_depth_rg.png",
            "depth_res": depth_res,
            "depth_min_m": DEPTH_MIN_M,
            "depth_max_m": DEPTH_MAX_M,
            "depth_bias_m": DEPTH_BIAS_M,
            "depth_mode": "cell_local",
            "depth_grid_n": grid_n,
            "lanes": lanes,
        }
        shard_path = traffic_sec_dir / f"{sid}.json"
        atomic_write_json(shard_payload_path := shard_path, shard_payload, compact=True)
        by_kind: dict[str, int] = {}
        for ln in lanes:
            by_kind[ln["kind"]] = by_kind.get(ln["kind"], 0) + 1
        print(
            f"[SECTOR TRAFFIC OK] {shard_payload_path} ({len(lanes)} lanes: {by_kind}, graph={graph_stats}) in {time.perf_counter() - t0:.1f}s",
            flush=True,
        )

    # Rebuild manifest across all existing sector shards
    sectors_index: dict[str, dict] = {}
    for p in sorted(traffic_sec_dir.glob("s_*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            sid_k = d["sector_id"]
            sectors_index[sid_k] = {
                "id": sid_k,
                "sx": int(d["sx"]),
                "sy": int(d["sy"]),
                "bounds_px": d["bounds_px"],
                "traffic_file": f"traffic/{p.name}",
                "depth_map": d["depth_map"],
                "depth_res": int(d["depth_res"]),
                "depth_min_m": float(d["depth_min_m"]),
                "depth_max_m": float(d["depth_max_m"]),
                "depth_bias_m": float(d["depth_bias_m"]),
                "depth_mode": d.get("depth_mode", "cell_local"),
                "depth_grid_n": int(d.get("depth_grid_n", grid_n)),
                "lane_count": len(d.get("lanes", [])),
            }
        except Exception as exc:
            print(
                f"[warn] Skipping corrupt/unreadable traffic shard {p}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            continue

    manifest_path = city_tiles_root / "traffic_manifest.json"
    atomic_write_json(
        manifest_path,
        {
            "city_id": city_id,
            "mode": "sectored",
            "canvas_px": canvas_px,
            "world_span_m": world_span_m,
            "grid_n": grid_n,
            "sector_cells": sector_cells,
            "cell_px": cell_px,
            "depth_min_m": DEPTH_MIN_M,
            "depth_max_m": DEPTH_MAX_M,
            "depth_bias_m": DEPTH_BIAS_M,
            "depth_mode": "cell_local",
            "depth_grid_n": grid_n,
            "sectors": sectors_index,
        },
        indent=2,
    )
    print(f"[MANIFEST OK] {manifest_path} ({len(sectors_index)} sector(s))", flush=True)
    return manifest_path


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
    frame = get_chunk_frame(cfg)
    if frame.grid_n > 4 or (cfg.get("chunking") or {}).get("sector_cache_dir"):
        raise ValueError(
            f"Legacy non-sector traffic builder refused for grid_n={frame.grid_n} "
            "(pass --sector to use build_sector_traffic_layers)."
        )
    city_tiles_root = resolve_path(f"output/tiles/{city_id}")
    meta_path = city_tiles_root / "city_meta.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"Missing {meta_path}; bake base tiles before building traffic layer.")
    city_meta = json.loads(meta_path.read_text(encoding="utf-8"))

    canvas_px = int(city_meta["canvas_px"])
    world_span_m = float(city_meta["world_span_m"])
    basis = city_meta["camera_projection"]
    global_cx, global_cy = frame.origin_utm
    z_min_m, z_mean_rel = frame.z_min_m, frame.z_mean_rel_m

    depth_dir = city_tiles_root / "_depth"
    depth_dir.mkdir(parents=True, exist_ok=True)
    depth_16_path = depth_dir / "depth_calibrated_16.png"
    depth_rg_path = depth_dir / "cam_depth_rg.png"

    full_z_min_rel, full_z_max_rel = frame.z_min_rel_m, frame.z_max_rel_m
    full_clip = _cell_clip_bbox_metric(
        0,
        0,
        grid_n=1,
        world_span_m=world_span_m,
        global_cx=global_cx,
        global_cy=global_cy,
        z_mean_rel=z_mean_rel,
        halo_m=220.0,
        z_min_rel=full_z_min_rel,
        z_max_rel=full_z_max_rel,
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
    mway_main_segs = [
        {**r, "tier": "motorway"}
        for r in roads
        if str(r.get("road_class") or "").lower() == "motorway"
    ]
    mway_link_segs = [
        {**r, "tier": "motorway_link"}
        for r in roads
        if str(r.get("road_class") or "").lower() in {"motorway_link", "trunk_link"}
    ]
    surface_segs = [
        {**r, "tier": "arterial"}
        for r in roads
        if str(r.get("road_class") or "").lower() not in oneway_classes
    ] + [{**r, "tier": "local"} for r in local_segs]
    tram_segs = [{**r, "tier": "tram"} for r in (scene_data.get("tram_lines") or [])]

    depth_mode = "global" if world_span_m <= SINGLE_PASS_DEPTH_MAX_SPAN_M else "cell_local"
    depth_grid_n = 1 if depth_mode == "global" else int(cfg.get("chunking", {}).get("grid_n", 4))

    lanes: list[dict] = []
    lane_idx = 0

    for item in _merge_road_segments(mway_main_segs, directed_only=True, min_len_m=30.0):
        lvl = item["level"]
        coords = item["coords"]
        for off in (-1.8, 1.8):
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}",
                "motorway",
                lvl,
                coords,
                offset_right_m=off,
                speed_mps=19.0,
                basis=basis,
                z_mean_rel=z_mean_rel,
                canvas_px=canvas_px,
                depth_mode=depth_mode,
                grid_n=depth_grid_n,
                world_span_m=world_span_m,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(mway_link_segs, directed_only=True, min_len_m=30.0):
        lane = _build_directed_lane(
            f"lane_{lane_idx:04d}",
            "motorway",
            item["level"],
            item["coords"],
            offset_right_m=0.0,
            speed_mps=14.0,
            basis=basis,
            z_mean_rel=z_mean_rel,
            canvas_px=canvas_px,
            depth_mode=depth_mode,
            grid_n=depth_grid_n,
            world_span_m=world_span_m,
        )
        if lane:
            lanes.append(lane)
            lane_idx += 1

    for surf_i, item in enumerate(_merge_road_segments(surface_segs, directed_only=False, min_len_m=28.0)):
        lvl = item["level"]
        coords = item["coords"]
        kind = "arterial" if item["tier"] == "arterial" else "local"
        off_m = 2.0 if kind == "arterial" else 1.45
        spd = 9.5 if kind == "arterial" else 8.0
        pair_key = f"surf_{surf_i}"
        for direction_coords in (coords, list(reversed(coords))):
            lane = _build_directed_lane(
                f"lane_{lane_idx:04d}",
                kind,
                lvl,
                direction_coords,
                offset_right_m=off_m,
                speed_mps=spd,
                basis=basis,
                z_mean_rel=z_mean_rel,
                canvas_px=canvas_px,
                pair_key=pair_key,
                depth_mode=depth_mode,
                grid_n=depth_grid_n,
                world_span_m=world_span_m,
            )
            if lane:
                lanes.append(lane)
                lane_idx += 1

    for item in _merge_road_segments(tram_segs, directed_only=False, min_len_m=30.0):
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
            depth_mode=depth_mode,
            grid_n=depth_grid_n,
            world_span_m=world_span_m,
        )
        if lane:
            lanes.append(lane)
            lane_idx += 1

    depth_m = _unpack_rg_depth(depth_rg_path, DEPTH_MIN_M, DEPTH_MAX_M)
    core_size_m = list(scene_data.get("core_size_m") or [world_span_m, world_span_m])
    lanes, graph_stats = _build_and_prune_lane_graph(lanes, depth_m, canvas_px, DEPTH_BIAS_M, core_size_m)
    if graph_stats["open_dead_ends"] != 0:
        raise RuntimeError(f"Open dead ends remain: {graph_stats}")
    if graph_stats["open_orphans"] != 0:
        raise RuntimeError(f"Open orphans remain: {graph_stats}")

    traffic_payload = {
        "city_id": city_id,
        "canvas_px": canvas_px,
        "world_span_m": world_span_m,
        "depth_map": "_depth/cam_depth_rg.png",
        "depth_res": depth_res,
        "depth_min_m": DEPTH_MIN_M,
        "depth_max_m": DEPTH_MAX_M,
        "depth_bias_m": DEPTH_BIAS_M,
        "depth_mode": depth_mode,
        "depth_grid_n": depth_grid_n,
        "lanes": lanes,
    }
    out_json = city_tiles_root / "traffic.json"
    atomic_write_json(out_json, traffic_payload, compact=True)

    by_kind = {}
    for ln in lanes:
        by_kind[ln["kind"]] = by_kind.get(ln["kind"], 0) + 1
    print(
        f"[TRAFFIC OK] {out_json} ({len(lanes)} lanes: {by_kind}, graph={graph_stats}) + {depth_rg_path} in {time.perf_counter() - t0:.1f}s",
        flush=True,
    )
    return out_json


def main() -> None:
    parser = argparse.ArgumentParser(description="Build calibrated depth map and traffic.json for a Mini Cities city")
    parser.add_argument("--config", required=True)
    parser.add_argument("--city-id", required=True)
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--depth-res", type=int, default=1024)
    parser.add_argument("--skip-depth", action="store_true")
    parser.add_argument(
        "--depth-only",
        action="store_true",
        help="Re-stitch calibrated sector depth PNGs from existing cell_*_depth_cal.png without Blender or traffic graph rebuild",
    )
    parser.add_argument(
        "--only-stale",
        action="store_true",
        help="With --depth-only, skip sectors whose _depth_rg.png is newer than all source depth PNGs",
    )
    parser.add_argument("--dry-run", action="store_true", help="With --depth-only, print plan without writing PNGs")
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--sector", nargs="*", default=[], help="Optional sector IDs (e.g. s_3_4) for chunked R11+W6 mode")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    if args.depth_only:
        cfg = load_config(args.config)
        summary = stitch_sector_calibrated_depths(
            cfg,
            args.city_id,
            sector_specs=args.sector or None,
            style=args.style,
            depth_res=args.depth_res,
            only_stale=args.only_stale,
            dry_run=args.dry_run,
        )
        if args.dry_run:
            stale_n = sum(1 for item in summary["dry_run_plan"] if item["stale"])
            print(
                f"[DEPTH-ONLY DRY RUN] {len(summary['dry_run_plan'])} sector(s) would be re-stitched "
                f"({stale_n} stale), fresh_skipped={len(summary['skipped_fresh'])}, "
                f"empty_skipped={len(summary['skipped_empty'])} in {summary['elapsed_s']:.2f}s",
                flush=True,
            )
            for item in summary["dry_run_plan"]:
                print(
                    f"  {item['sector_id']}: stale={item['stale']} "
                    f"primary={item['primary_cells']} fallback={item['fallback_cells']} preserved={item['preserved_cells']}",
                    flush=True,
                )
        else:
            print(
                f"[DEPTH-ONLY OK] updated={len(summary['updated'])} sector(s), "
                f"fresh_skipped={len(summary['skipped_fresh'])}, "
                f"empty_skipped={len(summary['skipped_empty'])} in {summary['elapsed_s']:.2f}s",
                flush=True,
            )
        return
    if args.sector:
        build_sector_traffic_layers(
            config_path=args.config,
            city_id=args.city_id,
            sector_specs=args.sector,
            style=args.style,
            depth_res=args.depth_res,
            skip_depth=args.skip_depth,
            workers=args.workers,
            resume=not args.no_resume,
        )
        return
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
