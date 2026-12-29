"""Centralized Microsoft Store Blender launcher, log poller, and timeout cleanup."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any


def _find_blender_pids_by_substring(substr: str) -> list[int]:
    """Return PIDs of running blender.exe processes whose command line contains `substr`."""
    if os.name != "nt" or not substr:
        return []
    pids: list[int] = []
    try:
        env = os.environ.copy()
        env["TW_TARGET_MATCH"] = str(substr)
        ps_cmd = (
            "$t = $env:TW_TARGET_MATCH; "
            "if (-not $t) { exit 0 }; "
            "Get-CimInstance Win32_Process -Filter \"Name='blender.exe'\" | "
            "Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($t, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 } | "
            "ForEach-Object { $_.ProcessId }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
        )
        for line in proc.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                pids.append(int(line))
    except Exception:
        return []
    return pids


def terminate_blender_by_substring(substr: str) -> list[int]:
    """Best-effort termination of orphaned blender.exe processes matching `substr`."""
    if os.name != "nt" or not substr:
        return []
    killed: list[int] = []
    try:
        for pid in _find_blender_pids_by_substring(substr):
            res = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if res.returncode == 0:
                killed.append(pid)
    except Exception:
        return killed
    return killed


def _terminate_blender_by_log_path(log_path: Path) -> list[int]:
    """Best-effort termination of orphaned blender.exe processes matching `log_path`."""
    return terminate_blender_by_substring(str(log_path))


def run_blender_script(
    blender_script: Path,
    script_args: list[str],
    log_path: Path,
    *,
    timeout_s: float = 600.0,
    poll_interval_s: float = 0.5,
    launch: bool = True,
    error_label: str = "Blender render",
    liveness_check_interval_s: float = 5.0,
    startup_grace_s: float = 20.0,
    check_liveness: bool | None = None,
) -> dict[str, Any]:
    """Launch blender-launcher.exe, poll for atomic JSON log, and kill orphans on timeout."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if launch:
        log_path.unlink(missing_ok=True)
        cmd = [
            "blender-launcher.exe",
            "--background",
            "--python",
            str(blender_script),
            "--",
            *script_args,
            "--log-file",
            str(log_path),
        ]
        subprocess.run(cmd, check=True)

    effective_check_liveness = launch if check_liveness is None else check_liveness
    start_t = time.perf_counter()
    deadline = start_t + float(timeout_s)
    liveness_interval = max(0.5, float(liveness_check_interval_s))
    next_liveness_t = start_t + liveness_interval
    seen_blender = False
    consecutive_missing = 0

    while not log_path.exists():
        now_t = time.perf_counter()
        if now_t > deadline:
            killed = _terminate_blender_by_log_path(log_path)
            raise TimeoutError(
                f"Timed out waiting for {error_label} log: {log_path} (terminated PIDs: {killed})"
            )
        if effective_check_liveness and os.name == "nt" and now_t >= next_liveness_t:
            pids = _find_blender_pids_by_substring(str(log_path))
            next_liveness_t = time.perf_counter() + liveness_interval
            if pids:
                seen_blender = True
                consecutive_missing = 0
            else:
                if log_path.exists():
                    break
                if seen_blender:
                    flush_wait = min(1.0, max(0.0, deadline - time.perf_counter()))
                    if flush_wait > 0:
                        time.sleep(flush_wait)
                    if log_path.exists():
                        break
                    raise RuntimeError(
                        f"{error_label} process exited without writing log: {log_path}"
                    )
                if (time.perf_counter() - start_t) >= float(startup_grace_s):
                    consecutive_missing += 1
                    if consecutive_missing >= 2 and not log_path.exists():
                        raise RuntimeError(
                            f"{error_label} never appeared or exited early without writing log: {log_path}"
                        )
        time.sleep(poll_interval_s)

    res = json.loads(log_path.read_text(encoding="utf-8"))
    if res.get("status") != "ok":
        raise RuntimeError(
            f"{error_label} failed:\n{res.get('traceback') or res.get('error')}"
        )
    return res
