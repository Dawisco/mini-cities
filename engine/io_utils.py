"""Shared atomic file writes and streaming download helpers for Tiny World."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_SESSION_LOCAL = threading.local()
_RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def get_http_session() -> requests.Session:
    """Return a thread-local requests.Session configured with exponential backoff."""
    sess = getattr(_SESSION_LOCAL, "session", None)
    if sess is not None:
        return sess
    retry = Retry(
        total=4,
        connect=4,
        read=4,
        status=4,
        backoff_factor=1.0,
        status_forcelist=_RETRY_STATUS_CODES,
        allowed_methods=frozenset({"GET", "HEAD"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
    sess = requests.Session()
    sess.headers.update({"User-Agent": "TinyWorldMap/1.0"})
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    _SESSION_LOCAL.session = sess
    return sess


def http_get_json(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: tuple[float, float] = (15.0, 30.0),
) -> Any:
    """Fetch JSON via the shared retrying HTTP session."""
    resp = get_http_session().get(url, params=params, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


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


def bbox_fingerprint(bbox: tuple[float, float, float, float]) -> str:
    """Return a short deterministic SHA-256 fingerprint for a geographic bbox."""
    canon = [round(float(v), 6) for v in bbox]
    raw = json.dumps(canon, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def cache_manifest_path(asset_path: Path) -> Path:
    """Return sidecar cache manifest path for an asset file."""
    return asset_path.with_name(f"{asset_path.name}.cache.json")


def read_cache_manifest(asset_path: Path) -> dict[str, Any] | None:
    """Read and parse sidecar cache manifest JSON, returning None if missing/corrupt."""
    mpath = cache_manifest_path(asset_path)
    if not mpath.exists():
        return None
    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_cache_manifest(asset_path: Path, meta: dict[str, Any]) -> None:
    """Atomically write sidecar cache manifest JSON for `asset_path`."""
    atomic_write_json(cache_manifest_path(asset_path), meta, indent=2)


def cache_matches(
    asset_path: Path,
    expected: dict[str, Any],
    *,
    sources_json: Path | None = None,
    repo_root: Path | None = None,
) -> bool:
    """Verify cached asset exists and matches `expected` keys (adopting legacy sources.json once)."""
    if not asset_path.exists():
        return False
    manifest = read_cache_manifest(asset_path)
    if manifest is not None:
        return all(manifest.get(k) == v for k, v in expected.items())

    if sources_json is None or not sources_json.exists() or repo_root is None:
        return False
    try:
        rel_path = str(asset_path.resolve().relative_to(repo_root.resolve())).replace("\\", "/")
        sources_data = json.loads(sources_json.read_text(encoding="utf-8"))
    except Exception:
        return False

    for rec in sources_data.get("datasets", []):
        if rec.get("local_path") != rel_path:
            continue
        if expected.get("project_id") and rec.get("project_id") != expected.get("project_id"):
            continue
        rec_bbox = rec.get("bbox_buffered")
        if "bbox_hash" in expected:
            if not isinstance(rec_bbox, list) or len(rec_bbox) != 4:
                return False
            if bbox_fingerprint(tuple(rec_bbox)) != expected["bbox_hash"]:
                return False
        if "release" in expected and rec.get("release") != expected["release"]:
            return False
        adopted = {**expected, "adopted_from_sources": True}
        for extra_k in ("tile_count", "coverage_pct", "max_ndsm_m"):
            if extra_k in rec:
                adopted[extra_k] = rec[extra_k]
        write_cache_manifest(asset_path, adopted)
        return True
    return False


def _is_retryable_download_error(exc: Exception) -> bool:
    if isinstance(exc, requests.HTTPError):
        resp = exc.response
        if resp is not None and 400 <= resp.status_code < 500 and resp.status_code != 429:
            return False
        return True
    if isinstance(exc, requests.RequestException):
        return True
    msg = str(exc).lower()
    return "incomplete download" in msg or "download too small" in msg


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
    attempts: int = 3,
    backoff_base_s: float = 1.0,
) -> tuple[Path, str]:
    """Stream `url` to a unique temp file with retries, validate, and replace `dest`.

    Returns (dest, sha256_hex).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    max_attempts = max(1, int(attempts))
    last_err: Exception | None = None

    for attempt in range(max_attempts):
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        hasher = hashlib.sha256()
        written = 0
        try:
            with get_http_session().get(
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
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            last_err = exc
            if attempt + 1 >= max_attempts or not _is_retryable_download_error(exc):
                raise
            time.sleep(backoff_base_s * (2**attempt))

    raise RuntimeError(f"Download failed for {url}: {last_err}") from last_err
