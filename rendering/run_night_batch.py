"""Unattended overnight batch render queue runner for Mini Cities."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from engine.io_utils import atomic_write_json, replace_with_retry
from engine.sectors import (
    cell_to_sector,
    filter_cells_by_mask,
    load_mask_polygon_metric,
    parse_sector_id,
    sector_cell_coords,
    sector_id_str,
)
from rendering.build_city_chunks import _cell_is_complete
from rendering.common.blender_runner import terminate_blender_by_substring
from rendering.common.projection import get_chunk_frame

DEFAULT_CUTOFF = "06:30"
DEFAULT_EVENING_WINDOW_START = "18:00"
CITY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
LEGACY_ATLANTA_STATE_PATH = REPO_ROOT / ".gemini" / "night_batch_state.json"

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


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_uint32),
        ("dwHighDateTime", ctypes.c_uint32),
    ]


def _configure_kernel32() -> object | None:
    if os.name != "nt":
        return None
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


_KERNEL32 = _configure_kernel32()


def _validate_city_id(city_id: str) -> str:
    cleaned = str(city_id or "").strip()
    if not CITY_ID_RE.match(cleaned):
        raise ValueError(
            f"Invalid city_id {city_id!r}: must match {CITY_ID_RE.pattern}"
        )
    return cleaned


def _city_runtime_paths(city_id: str) -> tuple[Path, Path, Path]:
    safe_city = _validate_city_id(city_id)
    base = REPO_ROOT / ".gemini"
    return (
        base / f"night_batch_{safe_city}_state.json",
        base / f"night_batch_{safe_city}.log",
        base / f"night_batch_{safe_city}.lock",
    )


def _log(msg: str, log_path: Path) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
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
    if os.name == "nt" and _KERNEL32 is not None:
        handle = _KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD(0)
            if _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            _KERNEL32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _get_process_create_time(pid: int) -> int | None:
    if pid <= 0 or os.name != "nt" or _KERNEL32 is None:
        return None
    is_self = pid == os.getpid()
    handle = (
        _KERNEL32.GetCurrentProcess()
        if is_self
        else _KERNEL32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    )
    if not handle:
        return None
    try:
        if not is_self:
            code = wintypes.DWORD(0)
            if not _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != STILL_ACTIVE:
                return None
        creation = _FILETIME()
        exit_t = _FILETIME()
        kernel_t = _FILETIME()
        user_t = _FILETIME()
        if _KERNEL32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_t),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        ):
            return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        return None
    finally:
        if not is_self:
            _KERNEL32.CloseHandle(handle)


def _read_lock_payload(lock_path: Path) -> tuple[int, int | None]:
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return 0, None
    if not raw:
        return 0, None
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            pid = int(data.get("pid") or 0)
            raw_ct = data.get("create_time_100ns")
            ctime = int(raw_ct) if raw_ct is not None else None
            return pid, ctime
    except (ValueError, TypeError):
        pass
    try:
        return int(raw), None
    except ValueError:
        return 0, None


def _acquire_lock(
    lock_path: Path,
    city_id: str,
    log_fn: Callable[[str], None],
) -> tuple[bool, int | None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    own_pid = os.getpid()
    own_ctime = _get_process_create_time(own_pid)
    payload = json.dumps(
        {
            "pid": own_pid,
            "create_time_100ns": own_ctime,
            "city_id": city_id,
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }
    ).encode("utf-8")

    for _attempt in range(4):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            old_pid, old_ctime = _read_lock_payload(lock_path)
            if old_pid == 0 and lock_path.exists():
                try:
                    age_s = time.time() - lock_path.stat().st_mtime
                except OSError:
                    age_s = 999.0
                if age_s < 2.0:
                    time.sleep(0.15)
                    old_pid, old_ctime = _read_lock_payload(lock_path)

            if old_pid == own_pid and (old_ctime is None or old_ctime == own_ctime):
                return True, own_ctime

            stale_reason = ""
            is_live = False
            if old_pid > 0:
                if os.name == "nt" and old_ctime is not None:
                    cur_ctime = _get_process_create_time(old_pid)
                    is_live = cur_ctime is not None and cur_ctime == old_ctime
                    if not is_live:
                        stale_reason = (
                            f"PID {old_pid} create_time mismatch (reused or exited)"
                            if cur_ctime is not None
                            else f"PID {old_pid} not running"
                        )
                else:
                    is_live = _pid_is_running(old_pid)
                    if not is_live:
                        stale_reason = f"PID {old_pid} not running"
            else:
                stale_reason = "empty/corrupt lock payload"

            if is_live:
                log_fn(
                    f"Another night batch instance for '{city_id}' is already running (PID {old_pid}) — exiting."
                )
                return False, None

            log_fn(f"Reclaiming stale lock {lock_path.name}: {stale_reason}.")
            try:
                lock_path.unlink(missing_ok=True)
            except OSError as exc:
                log_fn(f"Warning: could not remove stale lock {lock_path.name}: {exc}")
                return False, None
            continue

        try:
            view = memoryview(payload)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        except Exception:
            os.close(fd)
            lock_path.unlink(missing_ok=True)
            raise
        os.close(fd)
        return True, own_ctime

    log_fn(f"Failed to acquire lock {lock_path.name} after retries — exiting.")
    return False, None


def _release_lock(lock_path: Path, own_pid: int, own_ctime: int | None) -> None:
    try:
        if not lock_path.exists():
            return
        old_pid, old_ctime = _read_lock_payload(lock_path)
        if old_pid == own_pid and (own_ctime is None or old_ctime == own_ctime):
            lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def _parse_hhmm(raw: str) -> tuple[int, int]:
    parts = raw.strip().split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"Invalid HH:MM time value: {raw!r}")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"HH:MM time out of range: {raw!r}")
    return hh, mm


def _evaluate_cutoff_window(
    now: datetime,
    cutoff_str: str | None,
    window_start_str: str | None = None,
    early_grace_min: int = 5,
) -> tuple[datetime | None, bool, str]:
    """Return (cutoff_dt, is_active, reason) without rolling missed cutoffs to tomorrow."""
    if not cutoff_str or cutoff_str.strip().lower() == "none":
        return None, True, "disabled"

    ch, cm = _parse_hhmm(cutoff_str)
    if window_start_str and window_start_str.strip().lower() != "none":
        effective_start: tuple[int, int] | None = _parse_hhmm(window_start_str)
    elif ch < 12:
        effective_start = _parse_hhmm(DEFAULT_EVENING_WINDOW_START)
    else:
        effective_start = None

    cutoff_today = now.replace(hour=ch, minute=cm, second=0, microsecond=0)
    if effective_start is None:
        if now < cutoff_today:
            return cutoff_today, True, "same-day-cutoff"
        return cutoff_today, False, f"past cutoff {ch:02d}:{cm:02d}"

    sh, sm = effective_start
    if (sh, sm) == (ch, cm):
        raise ValueError("window_start and cutoff cannot be identical")

    start_today = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
    grace = timedelta(minutes=max(0, int(early_grace_min)))
    if (sh, sm) > (ch, cm):
        # Overnight window crossing midnight (e.g., 23:00 -> 06:30)
        if now >= start_today - grace:
            return cutoff_today + timedelta(days=1), True, "overnight"
        if now < cutoff_today:
            return cutoff_today, True, "overnight-morning"
        return (
            cutoff_today,
            False,
            f"outside overnight window {sh:02d}:{sm:02d}-{ch:02d}:{cm:02d} (past cutoff {ch:02d}:{cm:02d})",
        )

    # Same-day window (e.g., 01:00 -> 06:30)
    if start_today - grace <= now < cutoff_today:
        return cutoff_today, True, "same-day-window"
    return (
        cutoff_today,
        False,
        f"outside window {sh:02d}:{sm:02d}-{ch:02d}:{cm:02d}",
    )


def _load_state(state_path: Path, city_id: str, log_fn: Callable[[str], None]) -> dict:
    load_path = state_path
    if not state_path.exists() and city_id == "atlanta" and LEGACY_ATLANTA_STATE_PATH.exists():
        load_path = LEGACY_ATLANTA_STATE_PATH
        log_fn(f"Seeding Atlanta state from legacy {LEGACY_ATLANTA_STATE_PATH.name}.")
    if not load_path.exists():
        return {"jobs": {}}
    try:
        data = json.loads(load_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
            return data
    except Exception as exc:
        log_fn(f"Warning: could not parse state file {load_path.name} ({exc}); starting fresh state.")
    return {"jobs": {}}


def _save_state(state_path: Path, state: dict) -> None:
    atomic_write_json(state_path, state, indent=2)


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


def _cell_all_verified(cells_dir: Path, cell_str: str) -> bool:
    c_png, c_depth, c_cal, c_log = _cell_paths(cells_dir, cell_str)
    return _cell_is_complete(c_png, c_depth, c_log) and _cell_has_cal_depth(c_cal)


def _swap_cell_from_stage(stage_dir: Path, live_dir: Path, cell_str: str) -> None:
    """Verify staged cell artifacts and atomically swap them into live_dir (log last)."""
    s_png, s_depth, s_cal, s_log = _cell_paths(stage_dir, cell_str)
    if not (_cell_is_complete(s_png, s_depth, s_log) and _cell_has_cal_depth(s_cal)):
        raise RuntimeError(f"Staged cell {cell_str} failed verification in {stage_dir}")
    l_png, l_depth, l_cal, l_log = _cell_paths(live_dir, cell_str)
    live_dir.mkdir(parents=True, exist_ok=True)
    # Swap log last so _cell_is_complete only flips true once all images are in place.
    for src, dst in ((s_png, l_png), (s_depth, l_depth), (s_cal, l_cal), (s_log, l_log)):
        replace_with_retry(src, dst)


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
    frame = get_chunk_frame(cfg)
    global_cx, global_cy = frame.origin_utm
    mask_poly = load_mask_polygon_metric(cfg)
    raw_cells: list[tuple[int, int]] = []
    seen_xy: set[tuple[int, int]] = set()
    for spec in sectors:
        sx, sy = parse_sector_id(spec, cfg)
        for xy in sector_cell_coords(sx, sy, sector_cells=frame.sector_cells, grid_n=frame.grid_n):
            if xy not in seen_xy:
                seen_xy.add(xy)
                raw_cells.append(xy)
    active, _ = filter_cells_by_mask(raw_cells, frame.grid_n, frame.world_span_m, global_cx, global_cy, mask_poly)
    return [f"{tx},{ty}" for tx, ty in active]


def _resolve_job_depth_sectors(job: dict, jcells: list[str], cfg: dict) -> list[str]:
    explicit = job.get("depth_sectors")
    if explicit:
        return [str(s).strip() for s in explicit if str(s).strip()]
    traffic_secs = job.get("traffic_sectors")
    if traffic_secs:
        return [str(s).strip() for s in traffic_secs if str(s).strip()]
    if not jcells:
        return []
    frame = get_chunk_frame(cfg)
    seen: set[str] = set()
    for c in jcells:
        tx_s, ty_s = c.split(",")
        sx, sy = cell_to_sector(int(tx_s), int(ty_s), sector_cells=frame.sector_cells)
        seen.add(sector_id_str(sx, sy))
    return sorted(seen)


def _job_wants_depth_only(job: dict) -> bool:
    if job.get("rebuild_traffic"):
        return False
    if "rebuild_depth" in job or "depth_only" in job:
        return bool(job.get("rebuild_depth") or job.get("depth_only"))
    return job.get("mode", "resume") == "rerender"


def _kill_process_tree(pid: int) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception:
            pass
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _run_subprocess(
    cmd: list[str],
    label: str,
    *,
    log_path: Path,
    log_fn: Callable[[str], None],
    step_timeout_s: float,
    cutoff_dt: datetime | None = None,
    blender_match_dir: Path | None = None,
) -> tuple[int, bool]:
    """Run a subprocess bounded by min(step_timeout_s, remaining_until_cutoff).

    Returns (returncode, cutoff_hit).
    """
    if cutoff_dt is not None:
        remaining = (cutoff_dt - datetime.now()).total_seconds()
        if remaining <= 0:
            log_fn(f"Cutoff reached before {label} — pausing cleanly.")
            return 0, True
        effective_timeout = min(float(step_timeout_s), remaining)
    else:
        effective_timeout = float(step_timeout_s)

    log_fn(f"Running {label} (timeout={effective_timeout:.0f}s): {' '.join(cmd)}")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
        )
        try:
            proc.wait(timeout=max(1.0, effective_timeout))
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc.pid)
            killed_blender = (
                terminate_blender_by_substring(str(blender_match_dir))
                if blender_match_dir is not None
                else []
            )
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            hit_cutoff = cutoff_dt is not None and datetime.now() >= cutoff_dt - timedelta(seconds=2)
            if hit_cutoff:
                log_fn(
                    f"Cutoff reached during {label} — terminated PID {proc.pid} "
                    f"(blender PIDs: {killed_blender}) and pausing cleanly."
                )
                return 0, True
            log_fn(
                f"ERROR: {label} timed out after {effective_timeout:.0f}s — terminated PID {proc.pid} "
                f"(blender PIDs: {killed_blender})."
            )
            return 124, False
        except KeyboardInterrupt:
            _kill_process_tree(proc.pid)
            if blender_match_dir is not None:
                terminate_blender_by_substring(str(blender_match_dir))
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            raise

    log_fn(f"{label} exited with code {proc.returncode}")
    return int(proc.returncode), False


def _save_verified_batch_progress(
    batch: list[str],
    *,
    mode: str,
    cells_dir: Path,
    stage_dir: Path | None,
    done_set: set[str],
    jstate: dict,
    state_path: Path,
    state: dict,
) -> int:
    saved = 0
    for c in batch:
        if c in done_set:
            continue
        if mode == "rerender" and stage_dir is not None:
            if _cell_all_verified(stage_dir, c):
                _swap_cell_from_stage(stage_dir, cells_dir, c)
                done_set.add(c)
                saved += 1
        elif _cell_all_verified(cells_dir, c):
            done_set.add(c)
            saved += 1
    if saved:
        jstate["completed_cells"] = sorted(done_set)
        jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
        _save_state(state_path, state)
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Mini Cities unattended overnight batch renderer")
    parser.add_argument("--queue", required=True, help="Queue JSON path (relative to repo root)")
    parser.add_argument("--window-start", default=None, help="24h local window start HH:MM (optional; passed by register_night_task.ps1)")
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

    config_rel = str(queue.get("config") or "").strip()
    if not config_rel:
        raise ValueError(f"Queue file missing required 'config' field: {queue_path}")
    raw_city_id = queue.get("city_id")
    if not raw_city_id:
        raise ValueError(f"Queue file missing required 'city_id' field: {queue_path}")
    city_id = _validate_city_id(str(raw_city_id))
    style = str(queue.get("style") or "ligne_claire").strip()
    workers = args.workers or int(queue.get("workers", 3))
    batch_size = max(1, args.batch_size or int(queue.get("batch_size", 6)))
    timeout_s = args.timeout or int(queue.get("timeout_s", 900))
    stitch_timeout_s = int(queue.get("stitch_timeout_s", 7200))
    traffic_timeout_s = int(queue.get("traffic_timeout_s", 3600))
    cutoff_str = args.cutoff if args.cutoff is not None else queue.get("default_cutoff", DEFAULT_CUTOFF)
    window_start_str = args.window_start if args.window_start is not None else queue.get("window_start")
    require_ac = bool(queue.get("require_ac_power", True)) and not args.allow_battery

    state_path, log_path, lock_path = _city_runtime_paths(city_id)
    log_fn = lambda msg: _log(msg, log_path)

    now = datetime.now()
    cutoff_dt, window_active, window_reason = _evaluate_cutoff_window(
        now, cutoff_str, window_start_str=window_start_str
    )
    ac_status = _is_on_ac_power()

    cfg = load_config(config_rel)
    cells_dir = resolve_path(f"output/tiles/{city_id}/_cells/{style}")
    state = _load_state(state_path, city_id, log_fn if not args.dry_run else (lambda _m: None))

    if args.dry_run:
        print(f"=== Night Batch Dry Run ({queue_path.name}) ===")
        print(f"Config / City:   {config_rel} -> {city_id} / {style}")
        print(f"Runtime paths:   state={state_path.name} | log={log_path.name} | lock={lock_path.name}")
        print(f"Workers/Batch:   workers={workers}, batch_size={batch_size}, timeout={timeout_s}s")
        print(f"AC Power:        {ac_status} (required={require_ac})")
        if cutoff_dt is None:
            cutoff_summary = "disabled"
        elif window_active:
            cutoff_summary = f"ACTIVE ({window_reason}) -> {cutoff_dt.strftime('%Y-%m-%d %H:%M:%S')}"
        else:
            cutoff_summary = f"PAST CUTOFF / OUTSIDE WINDOW (would exit immediately): {window_reason}"
        print(f"Now / Cutoff:    {now.strftime('%Y-%m-%d %H:%M:%S')} | {cutoff_summary}")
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
                    if c not in done_set and not _cell_all_verified(cells_dir, c)
                ]
            d_sectors = _resolve_job_depth_sectors(job, jcells, cfg)
            wants_depth = _job_wants_depth_only(job)
            print(
                f"  Job {jid} (mode={mode}): {len(pending)}/{len(jcells)} pending | "
                f"auto_stitch={bool(job.get('auto_stitch'))} | "
                f"rebuild_depth={wants_depth} ({len(d_sectors)} sec) | "
                f"rebuild_traffic={bool(job.get('rebuild_traffic'))}"
            )
        return

    acquired, own_ctime = _acquire_lock(lock_path, city_id, log_fn)
    if not acquired:
        return
    try:
        if not window_active:
            log_fn(
                f"Not starting run: {window_reason}. Exiting cleanly "
                "(use --cutoff none or a future --cutoff HH:MM for manual daytime runs)."
            )
            return

        if require_ac and ac_status is False:
            log_fn("Laptop is on battery power (require_ac_power=true) — skipping overnight run.")
            return

        _set_keep_awake(True)
        log_fn(
            f"=== Starting night batch: {city_id}/{style} | workers={workers} batch_size={batch_size} "
            f"timeout={timeout_s}s | AC={ac_status} | "
            f"cutoff={cutoff_dt.strftime('%Y-%m-%d %H:%M') if cutoff_dt else 'none'} ({window_reason}) ==="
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
                    "depth_built": False,
                    "traffic_built": False,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                },
            )
            if jstate.get("status") == "done":
                log_fn(f"Job '{jid}' already marked done — skipping.")
                continue

            jcells = _resolve_job_cells(job, cfg)
            done_set = set(jstate.get("completed_cells", []))
            stage_dir: Path | None = None
            if mode == "rerender":
                safe_jid = re.sub(r"[^a-zA-Z0-9_-]+", "_", jid)
                stage_dir = cells_dir / f"_rerender_stage_{safe_jid}"
                stage_dir.mkdir(parents=True, exist_ok=True)
                pending = [c for c in jcells if c not in done_set]
            else:
                pending = []
                for c in jcells:
                    if c in done_set:
                        continue
                    if _cell_all_verified(cells_dir, c):
                        done_set.add(c)
                    else:
                        pending.append(c)
                jstate["completed_cells"] = sorted(done_set)
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state_path, state)

            log_fn(f"Job '{jid}' (mode={mode}): {len(pending)}/{len(jcells)} pending cells.")
            target_dir = stage_dir if stage_dir is not None else cells_dir

            for i in range(0, len(pending), batch_size):
                if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                    log_fn(f"Cutoff reached ({cutoff_dt.strftime('%Y-%m-%d %H:%M')}) — pausing cleanly until next night.")
                    return

                batch = pending[i : i + batch_size]
                if mode == "rerender" and stage_dir is not None:
                    # Stage-then-swap: never delete live cells before re-render completes.
                    for c in batch:
                        for p in _cell_paths(stage_dir, c):
                            p.unlink(missing_ok=True)

                batch_timeout_s = math.ceil(len(batch) / max(1, workers)) * (timeout_s + 120) + 120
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
                if stage_dir is not None:
                    cmd.extend(["--cells-dir", str(stage_dir)])

                rc, cutoff_hit = _run_subprocess(
                    cmd,
                    f"job={jid} batch {i + 1}..{i + len(batch)}/{len(pending)}",
                    log_path=log_path,
                    log_fn=log_fn,
                    step_timeout_s=batch_timeout_s,
                    cutoff_dt=cutoff_dt,
                    blender_match_dir=target_dir,
                )
                if cutoff_hit:
                    saved = _save_verified_batch_progress(
                        batch,
                        mode=mode,
                        cells_dir=cells_dir,
                        stage_dir=stage_dir,
                        done_set=done_set,
                        jstate=jstate,
                        state_path=state_path,
                        state=state,
                    )
                    log_fn(f"Paused cleanly at cutoff (preserved {saved} completed cell(s) from active batch).")
                    return

                if rc != 0:
                    failed_cells = []
                    for c in batch:
                        if not _cell_all_verified(target_dir, c):
                            failed_cells.append(c)
                            for p in _cell_paths(target_dir, c):
                                p.unlink(missing_ok=True)
                    retry_targets = failed_cells or batch
                    log_fn(
                        f"WARN: job '{jid}' batch failed (rc={rc}); waiting 5s then retrying "
                        f"{len(retry_targets)} cell(s) sequentially (--workers 1): {' '.join(retry_targets)}"
                    )
                    time.sleep(5.0)
                    retry_timeout_s = len(retry_targets) * (timeout_s + 120) + 120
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
                    if stage_dir is not None:
                        retry_cmd.extend(["--cells-dir", str(stage_dir)])
                    rc, cutoff_hit = _run_subprocess(
                        retry_cmd,
                        f"job={jid} retry {i + 1}..{i + len(batch)}/{len(pending)} (w=1)",
                        log_path=log_path,
                        log_fn=log_fn,
                        step_timeout_s=retry_timeout_s,
                        cutoff_dt=cutoff_dt,
                        blender_match_dir=target_dir,
                    )
                    if cutoff_hit:
                        saved = _save_verified_batch_progress(
                            batch,
                            mode=mode,
                            cells_dir=cells_dir,
                            stage_dir=stage_dir,
                            done_set=done_set,
                            jstate=jstate,
                            state_path=state_path,
                            state=state,
                        )
                        log_fn(f"Paused cleanly at cutoff during retry (preserved {saved} completed cell(s)).")
                        return
                    if rc != 0:
                        log_fn(
                            f"ERROR: job '{jid}' batch failed after sequential retry (rc={rc}). "
                            "Completed micro-batches are preserved in state; live cells were not wiped."
                        )
                        raise SystemExit(rc)

                for c in batch:
                    if not _cell_all_verified(target_dir, c):
                        log_fn(f"ERROR: cell {c} failed post-batch integrity check in {target_dir}.")
                        raise SystemExit(1)

                if mode == "rerender" and stage_dir is not None:
                    for c in batch:
                        _swap_cell_from_stage(stage_dir, cells_dir, c)

                for c in batch:
                    done_set.add(c)

                jstate["completed_cells"] = sorted(done_set)
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state_path, state)
                log_fn(f"Job '{jid}' progress: {len(done_set)}/{len(jcells)} cells verified.")

            if stage_dir is not None and stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)

            if job.get("auto_stitch") and not jstate.get("stitched"):
                if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                    log_fn("Cutoff reached before auto_stitch — pausing cleanly until next night.")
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
                if job.get("full_stitch"):
                    stitch_cmd.append("--full-stitch")
                rc, cutoff_hit = _run_subprocess(
                    stitch_cmd,
                    f"job={jid} auto_stitch",
                    log_path=log_path,
                    log_fn=log_fn,
                    step_timeout_s=stitch_timeout_s,
                    cutoff_dt=cutoff_dt,
                )
                if cutoff_hit:
                    log_fn("Cutoff reached during auto_stitch — pausing cleanly until next night.")
                    return
                if rc != 0:
                    log_fn(f"ERROR: auto_stitch failed for job '{jid}' (rc={rc}).")
                    raise SystemExit(rc)
                jstate["stitched"] = True
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state_path, state)

            if _job_wants_depth_only(job) and not jstate.get("depth_built"):
                d_sectors = _resolve_job_depth_sectors(job, jcells, cfg)
                if d_sectors:
                    if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                        log_fn("Cutoff reached before rebuild_depth — pausing cleanly until next night.")
                        return
                    depth_cmd = [
                        sys.executable,
                        "-u",
                        chunk_script,
                        "--config", config_rel,
                        "--city-id", city_id,
                        "--style", style,
                        "--depth-only",
                        "--sector", *d_sectors,
                    ]
                    rc, cutoff_hit = _run_subprocess(
                        depth_cmd,
                        f"job={jid} rebuild_depth ({len(d_sectors)} sector(s))",
                        log_path=log_path,
                        log_fn=log_fn,
                        step_timeout_s=min(stitch_timeout_s, 600),
                        cutoff_dt=cutoff_dt,
                    )
                    if cutoff_hit:
                        log_fn("Cutoff reached during rebuild_depth — pausing cleanly until next night.")
                        return
                    if rc != 0:
                        log_fn(f"ERROR: rebuild_depth failed for job '{jid}' (rc={rc}).")
                        raise SystemExit(rc)
                    jstate["depth_built"] = True
                    jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                    _save_state(state_path, state)

            t_sectors = job.get("traffic_sectors") or []
            if job.get("rebuild_traffic") and not jstate.get("traffic_built") and t_sectors:
                if cutoff_dt is not None and datetime.now() >= cutoff_dt:
                    log_fn("Cutoff reached before rebuild_traffic — pausing cleanly until next night.")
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
                rc, cutoff_hit = _run_subprocess(
                    tr_cmd,
                    f"job={jid} rebuild_traffic",
                    log_path=log_path,
                    log_fn=log_fn,
                    step_timeout_s=traffic_timeout_s,
                    cutoff_dt=cutoff_dt,
                    blender_match_dir=resolve_path(f"output/tiles/{city_id}/_depth"),
                )
                if cutoff_hit:
                    log_fn("Cutoff reached during rebuild_traffic — pausing cleanly until next night.")
                    return
                if rc != 0:
                    log_fn(f"ERROR: rebuild_traffic failed for job '{jid}' (rc={rc}).")
                    raise SystemExit(rc)
                jstate["traffic_built"] = True
                jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
                _save_state(state_path, state)

            jstate["status"] = "done"
            jstate["updated_at"] = datetime.now().isoformat(timespec="seconds")
            _save_state(state_path, state)
            log_fn(f"Job '{jid}' COMPLETE.")

        log_fn("All queued jobs complete.")
    finally:
        _set_keep_awake(False)
        _release_lock(lock_path, os.getpid(), own_ctime)


if __name__ == "__main__":
    main()
