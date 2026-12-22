"""Unattended overnight batch render queue runner for Mini Cities."""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json
from engine.sectors import filter_cells_by_mask, load_mask_polygon_metric, parse_sector_id, sector_cell_coords
from rendering.build_city_chunks import _cell_is_complete, _compute_global_frame

STATE_PATH = REPO_ROOT / ".gemini" / "night_batch_state.json"
LOG_PATH = REPO_ROOT / ".gemini" / "night_batch.log"
LOCK_PATH = REPO_ROOT / ".gemini" / "night_batch.lock"

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _is_on_ac_power() -> bool | None:
    if os.name != "nt":
        return None
    status = _SYSTEM_POWER_STATUS()
    if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        if status.ACLineStatus == 1:
            return True
        if status.ACLineStatus == 0:
            return False
    return None


def _set_keep_awake(enable: bool) -> None:
    if os.name != "nt":
        return
    flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if enable else ES_CONTINUOUS
    ctypes.windll.kernel32.SetThreadExecutionState(flags)


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _acquire_lock() -> bool:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.exists():
        try:
            old_pid = int(LOCK_PATH.read_text(encoding="utf-8").strip())
        except Exception:
            old_pid = 0
        if old_pid and old_pid != os.getpid() and _pid_is_running(old_pid):
            _log(f"Another night batch instance is already running (PID {old_pid}) — exiting.")
            return False
    LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    return True


def _release_lock() -> None:
    try:
        if LOCK_PATH.exists() and LOCK_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
            LOCK_PATH.unlink(missing_ok=True)
    except Exception:
        pass


def _compute_cutoff_dt(now: datetime, cutoff_str: str | None) -> datetime | None:
    if not cutoff_str or cutoff_str.strip().lower() == "none":
        return None
    hh_s, mm_s = cutoff_str.strip().split(":")
    target = now.replace(hour=int(hh_s), minute=int(mm_s), second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _load_state() -> dict:
    if not STATE_PATH.exists():
        return {"jobs": {}}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
            return data
    except Exception as exc:
        _log(f"Warning: could not parse state file ({exc}); starting fresh state.")
    return {"jobs": {}}


def _save_state(state: dict) -> None:
    atomic_write_json(STATE_PATH, state, indent=2)


def _cell_paths(cells_dir: Path, cell_str: str) -> tuple[Path, Path, Path, Path]:
    tx_s, ty_s = cell_str.split(",")
    tx, ty = int(tx_s), int(ty_s)
    return (
        cells_dir / f"cell_{tx}_{ty}.png",
        cells_dir / f"cell_{tx}_{ty}_depth.png",
        cells_dir / f"cell_{tx}_{ty}_depth_cal.png",
        cells_dir / f"cell_{tx}_{ty}_log.json",
    )


def _cell_has_cal_depth(cell_cal: Path) -> bool:
    return cell_cal.exists() and cell_cal.stat().st_size > 100


def _resolve_job_cells(job: dict, cfg: dict) -> list[str]:
    if job.get("cells"):
        seen: set[str] = set()
        out: list[str] = []
        for c in job["cells"]:
            key = c.strip()
            if key and key not in seen:
                seen.add(key)
                out.append(key)
        return out
    sectors = job.get("sectors") or []
    if not sectors:
        return []
    chunk_cfg = cfg.get("chunking") or {}
    grid_n = int(chunk_cfg.get("grid_n", 64))
    sector_cells = int(chunk_cfg.get("sector_cells", 8))
    world_span_m = float(chunk_cfg.get("world_span_m", 32768.0))
    global_cx, global_cy, _, _ = _compute_global_frame(cfg)
    mask_poly = load_mask_polygon_metric(cfg)
    raw_cells: list[tuple[int, int]] = []
    seen_xy: set[tuple[int, int]] = set()
    for spec in sectors:
        sx, sy = parse_sector_id(spec, cfg)
        for xy in sector_cell_coords(sx, sy, sector_cells=sector_cells, grid_n=grid_n):
            if xy not in seen_xy:
                seen_xy.add(xy)
                raw_cells.append(xy)
    active, _ = filter_cells_by_mask(raw_cells, grid_n, world_span_m, global_cx, global_cy, mask_poly)
    return [f"{tx},{ty}" for tx, ty in active]


def _run_subprocess(cmd: list[str], label: str) -> int:
    _log(f"Running {label}: {' '.join(cmd)}")
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as log_fh:
        proc = subprocess.run(cmd, cwd=str(REPO_ROOT), stdout=log_fh, stderr=subprocess.STDOUT)
    _log(f"{label} exited with code {proc.returncode}")
    return int(proc.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description="Mini Cities unattended overnight batch renderer")
    parser.add_argument("--queue", default="projects/atlanta_itp/night_queue.json", help="Queue JSON path (relative to repo root)")
    parser.add_argument("--cutoff", default=None, help="24h local stop time HH:MM (or 'none' to disable)")
    parser.add_argument("--workers", type=int, default=0, help="Override queue workers")
    parser.add_argument("--batch-size", type=int, default=0, help="Override micro-batch size")
    parser.add_argument("--timeout", type=int, default=0, help="Override per-cell timeout (seconds)")
    parser.add_argument("--allow-battery", action="store_true", help="Allow running even when not on AC power")
    parser.add_argument("--dry-run", action="store_true", help="Print plan without deleting or rendering")
    args = parser.parse_args()

    queue_path = resolve_path(args.queue)
    if not queue_path.exists():
        raise FileNotFoundError(f"Queue file not found: {queue_path}")
    queue = json.loads(queue_path.read_text(encoding="utf-8"))

    config_rel = queue.get("config", "projects/atlanta_itp/itp.yaml")
    city_id = queue.get("city_id", "atlanta")
    style = queue.get("style", "ligne_claire")
    workers = args.workers or int(queue.get("workers", 3))
    batch_size = max(1, args.batch_size or int(queue.get("batch_size", 6)))
    timeout_s = args.timeout or int(queue.get("timeout_s", 900))
    cutoff_str = args.cutoff if args.cutoff is not None else queue.get("default_cutoff", "06:30")
    require_ac = bool(queue.get("require_ac_power", True)) and not args.allow_battery

    now = datetime.now()
    cutoff_dt = _compute_cutoff_dt(now, cutoff_str)
    ac_status = _is_on_ac_power()

    cfg = load_config(config_rel)
    cells_dir = resolve_path(f"output/tiles/{city_id}/_cells/{style}")
    state = _load_state()

    if args.dry_run:
        print(f"=== Night Batch Dry Run ({queue_path.name}) ===")
        print(f"Config / City:   {config_rel} -> {city_id} / {style}")
        print(f"Workers/Batch:   workers={workers}, batch_size={batch_size}, timeout={timeout_s}s")
        print(f"AC Power:        {ac_status} (required={require_ac})")
        print(f"Now / Cutoff:    {now.strftime('%Y-%m-%d %H:%M:%S')} -> {cutoff_dt.strftime('%Y-%m-%d %H:%M:%S') if cutoff_dt else 'disabled'}")
        for job in queue.get("jobs", []):
            jid = job["id"]
            mode = job.get("mode", "resume")
            jstate = state["jobs"].get(jid, {})
            if jstate.get("status") == "done":
                print(f"  Job {jid}: DONE (skipping)")
                continue
            jcells = _resolve_job_cells(job, cfg)
            done_set = set(jstate.get("completed_cells", []))
            if mode == "rerender":
                pending = [c for c in jcells if c not in done_set]
            else:
                pending = [
                    c for c in jcells
                    if c not in done_set and not (_cell_is_complete(_cell_paths(cells_dir, c)[0], _cell_paths(cells_dir, c)[1], _cell_paths(cells_dir, c)[3]) and _cell_has_cal_depth(_cell_paths(cells_dir, c)[2]))
                ]
            print(
                f"  Job {jid} (mode={mode}): {len(pending)}/{len(jcells)} pending | "
                f"auto_stitch={bool(job.get('auto_stitch'))} | rebuild_traffic={bool(job.get('rebuild_traffic'))}"
            )
        return

    if not _acquire_lock():
        return
    try:
        if require_ac and ac_status is False:
            _log("Laptop is on battery power (require_ac_power=true) — skipping overnight run.")
            return

        _set_keep_awake(True)
        _log(
            f"=== Starting night batch: {city_id}/{style} | workers={workers} batch_size={batch_size} "
            f"timeout={timeout_s}s | AC={ac_status} | cutoff={cutoff_dt.strftime('%Y-%m-%d %H:%M') if cutoff_dt else 'none'} ==="
        )

        chunk_script = str(REPO_ROOT / "rendering" / "build_city_chunks.py")
        traffic_script = str(REPO_ROOT / "rendering" / "build_traffic_layer.py")

        for job in queue.get("jobs", []):
            jid = job["id"]
            mode = job.get("mode", "resume")
            jstate = state["jobs"].setdefault(
                jid,
                {
                    "status": "in_progress",
                    "completed_cells": [],
                    "stitched": False,
                    "traffic_built": False,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                },
            )
            if jstate.get("status") == "done":
                _log(f"Job '{jid}' already marked done — skipping.")
                continue

            jcells = _resolve_job_cells(job, cfg)
            done_set = set(jstate.get("completed_cells", []))
            if mode == "rerender":
                pending = [c for c in jcells if c not in done_set]
            else:
                pending = []
                for c in jcells:
                    if c in done_set:
                        continue
                    c_png, c_depth, c_cal, c_log = _cell_paths(cells_dir, c)
                    if _cell_is_complete(c_png, c_depth, c_log) and _cell_has_cal_depth(c_cal):
                        done_set.add(c)
                    else:
                        pending.append(c)
                jstate["completed_cells"] = sorted(done_set)
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state)

            _log(f"Job '{jid}' (mode={mode}): {len(pending)}/{len(jcells)} pending cells.")

            for i in range(0, len(pending), batch_size):
                if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                    _log(f"Cutoff reached ({cutoff_dt.strftime('%Y-%m-%d %H:%M')}) — pausing cleanly until next night.")
                    return

                batch = pending[i : i + batch_size]
                if mode == "rerender":
                    for c in batch:
                        for p in _cell_paths(cells_dir, c):
                            p.unlink(missing_ok=True)

                cmd = [
                    sys.executable,
                    "-u",
                    chunk_script,
                    "--config", config_rel,
                    "--city-id", city_id,
                    "--style", style,
                    "--cells", *batch,
                    "--workers", str(workers),
                    "--no-stitch",
                    "--timeout", str(timeout_s),
                    "--resume",
                ]
                rc = _run_subprocess(cmd, f"job={jid} batch {i + 1}..{i + len(batch)}/{len(pending)}")
                if rc != 0:
                    failed_cells = []
                    for c in batch:
                        c_png, c_depth, c_cal, c_log = _cell_paths(cells_dir, c)
                        if not (_cell_is_complete(c_png, c_depth, c_log) and _cell_has_cal_depth(c_cal)):
                            failed_cells.append(c)
                            for p in (c_png, c_depth, c_cal, c_log):
                                p.unlink(missing_ok=True)
                    retry_targets = failed_cells or batch
                    _log(
                        f"WARN: job '{jid}' batch failed (rc={rc}); waiting 5s then retrying "
                        f"{len(retry_targets)} cell(s) sequentially (--workers 1): {' '.join(retry_targets)}"
                    )
                    time.sleep(5.0)
                    retry_cmd = [
                        sys.executable,
                        "-u",
                        chunk_script,
                        "--config", config_rel,
                        "--city-id", city_id,
                        "--style", style,
                        "--cells", *retry_targets,
                        "--workers", "1",
                        "--no-stitch",
                        "--timeout", str(timeout_s),
                        "--resume",
                    ]
                    rc = _run_subprocess(
                        retry_cmd,
                        f"job={jid} retry {i + 1}..{i + len(batch)}/{len(pending)} (w=1)",
                    )
                    if rc != 0:
                        _log(f"ERROR: job '{jid}' batch failed after sequential retry (rc={rc}). Completed micro-batches are preserved in state.")
                        raise SystemExit(rc)

                for c in batch:
                    c_png, c_depth, c_cal, c_log = _cell_paths(cells_dir, c)
                    if not (_cell_is_complete(c_png, c_depth, c_log) and _cell_has_cal_depth(c_cal)):
                        _log(f"ERROR: cell {c} failed post-batch integrity check.")
                        raise SystemExit(1)
                    done_set.add(c)

                jstate["completed_cells"] = sorted(done_set)
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state)
                _log(f"Job '{jid}' progress: {len(done_set)}/{len(jcells)} cells verified.")

            if job.get("auto_stitch") and not jstate.get("stitched"):
                if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                    _log("Cutoff reached before auto_stitch — pausing cleanly until next night.")
                    return
                stitch_cmd = [
                    sys.executable,
                    "-u",
                    chunk_script,
                    "--config", config_rel,
                    "--city-id", city_id,
                    "--style", style,
                    "--stitch-only",
                ]
                rc = _run_subprocess(stitch_cmd, f"job={jid} auto_stitch")
                if rc != 0:
                    _log(f"ERROR: auto_stitch failed for job '{jid}' (rc={rc}).")
                    raise SystemExit(rc)
                jstate["stitched"] = True
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state)

            t_sectors = job.get("traffic_sectors") or []
            if job.get("rebuild_traffic") and not jstate.get("traffic_built") and t_sectors:
                if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                    _log("Cutoff reached before rebuild_traffic — pausing cleanly until next night.")
                    return
                tr_cmd = [
                    sys.executable,
                    "-u",
                    traffic_script,
                    "--config", config_rel,
                    "--city-id", city_id,
                    "--style", style,
                    "--sector", *t_sectors,
                ]
                rc = _run_subprocess(tr_cmd, f"job={jid} rebuild_traffic")
                if rc != 0:
                    _log(f"ERROR: rebuild_traffic failed for job '{jid}' (rc={rc}).")
                    raise SystemExit(rc)
                jstate["traffic_built"] = True
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state)

            jstate["status"] = "done"
            jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
            _save_state(state)
            _log(f"Job '{jid}' COMPLETE.")

        _log("All queued jobs complete.")
    finally:
        _set_keep_awake(False)
        _release_lock()


if __name__ == "__main__":
    main()
