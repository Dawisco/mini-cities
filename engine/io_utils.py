"""Shared atomic file writes and streaming download helpers for Tiny World."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

import requests


def atomic_write_json(
    path: Path,
    payload: Any,
    *,
    indent: int | None = 2,
    compact: bool = False,
) -> None:
    """Atomically write JSON to `path` via a unique temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    text = (
        json.dumps(payload, separators=(",", ":"))
        if compact
        else json.dumps(payload, indent=indent)
    )
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def stream_download(
    url: str,
    dest: Path,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: tuple[float, float] = (15.0, 120.0),
    reject_html_json: bool = False,
    min_bytes: int = 1,
    validator: Callable[[Path], Any] | None = None,
) -> tuple[Path, str]:
    """Stream `url` to a unique temp file, validate size/format, and atomically replace `dest`.

    Returns (dest, sha256_hex).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    hasher = hashlib.sha256()
    written = 0
    try:
        with requests.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout,
            stream=True,
        ) as resp:
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "").lower()
            if reject_html_json and ("json" in ctype or "html" in ctype):
                snippet = resp.text[:300]
                raise RuntimeError(f"Unexpected response ({ctype}): {snippet}")

            with tmp.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    hasher.update(chunk)
                    written += len(chunk)
                fh.flush()
                os.fsync(fh.fileno())

            if written < min_bytes:
                raise RuntimeError(
                    f"Download too small from {url}: {written} bytes (< {min_bytes})"
                )

            content_encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
            raw_len = resp.headers.get("Content-Length")
            if raw_len and content_encoding in ("", "identity"):
                try:
                    expected_len = int(raw_len)
                except ValueError:
                    expected_len = -1
                if expected_len >= 0 and written != expected_len:
                    raise RuntimeError(
                        f"Incomplete download from {url}: got {written} bytes, expected {expected_len}"
                    )

        if validator is not None:
            validator(tmp)

        os.replace(tmp, dest)
        return dest, hasher.hexdigest()
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
