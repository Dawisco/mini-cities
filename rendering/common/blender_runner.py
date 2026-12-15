"""Centralized Microsoft Store Blender launcher, log poller, and timeout cleanup."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any


def _terminate_blender_by_log_path(log_path: Path) -> list[int]:
    """Best-effort termination of orphaned blender.exe processes matching `log_path`."""
    if os.name != "nt":
        return []
    killed: list[int] = []
    try:
        env = os.environ.copy()
        env["TW_TARGET_LOG"] = str(log_path)
        ps_cmd = (
            "$t = $env:TW_TARGET_LOG; "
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
            if not line.isdigit():
                continue
            pid = int(line)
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


def run_blender_script(
    blender_script: Path,
    script_args: list[str],
    log_path: Path,
    *,
    timeout_s: float = 600.0,
    poll_interval_s: float = 0.5,
    launch: bool = True,
    error_label: str = "Blender render",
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

    deadline = time.perf_counter() + float(timeout_s)
    while not log_path.exists():
        if time.perf_counter() > deadline:
            killed = _terminate_blender_by_log_path(log_path)
            raise TimeoutError(
                f"Timed out waiting for {error_label} log: {log_path} (terminated PIDs: {killed})"
            )
        time.sleep(poll_interval_s)

    res = json.loads(log_path.read_text(encoding="utf-8"))
    if res.get("status") != "ok":
        raise RuntimeError(
            f"{error_label} failed:\n{res.get('traceback') or res.get('error')}"
        )
    return res
