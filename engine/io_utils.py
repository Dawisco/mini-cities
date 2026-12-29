"""Shared atomic file writes and streaming download helpers for Mini Cities."""

from __future__ import annotations

import ctypes
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

if os.name == "nt":
    from ctypes import wintypes

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_SESSION_LOCAL = threading.local()
_RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_DEFAULT_PROVENANCE_PACKAGES = (
    "overturemaps",
    "geopandas",
    "pyarrow",
    "rasterio",
    "shapely",
    "pyproj",
    "laspy",
    "numpy",
)


_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_EXPORT_RE = re.compile(r"^export\s+")
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _configure_io_kernel32() -> Any | None:
    if os.name != "nt":
        return None
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


_IO_KERNEL32 = _configure_io_kernel32()


def pid_is_running(pid: int) -> bool:
    """Return True if process `pid` is currently running."""
    if pid <= 0:
        return False
    if os.name == "nt" and _IO_KERNEL32 is not None:
        handle = _IO_KERNEL32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD(0)
            if _IO_KERNEL32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == _STILL_ACTIVE
            return False
        finally:
            _IO_KERNEL32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def parse_env_line(raw_line: str) -> tuple[str, str] | None:
    """Parse one .env line, handling quotes, optional `export`, and inline `# comments`."""
    line = raw_line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    line = _ENV_EXPORT_RE.sub("", line, count=1)
    k, v = line.split("=", 1)
    key = k.strip()
    if not _ENV_KEY_RE.match(key):
        return None
    raw_val = v.strip()
    if not raw_val:
        return None
    if raw_val[0] in ('"', "'"):
        quote = raw_val[0]
        if quote == '"':
            chars: list[str] = []
            i = 1
            closed = False
            while i < len(raw_val):
                ch = raw_val[i]
                if ch == "\\" and i + 1 < len(raw_val) and raw_val[i + 1] in ('"', "\\"):
                    chars.append(raw_val[i + 1])
                    i += 2
                    continue
                if ch == quote:
                    closed = True
                    break
                chars.append(ch)
                i += 1
            val = "".join(chars) if closed else raw_val[1:].strip()
        else:
            end_idx = raw_val.find("'", 1)
            val = raw_val[1:end_idx] if end_idx != -1 else raw_val[1:].strip()
    else:
        if raw_val.startswith("#"):
            return None
        val = re.split(r"\s+#", raw_val, maxsplit=1)[0].strip()
    return (key, val) if val else None


def get_provenance_versions(
    packages: tuple[str, ...] = _DEFAULT_PROVENANCE_PACKAGES,
) -> dict[str, str]:
    """Return Python version plus installed versions for provenance logging."""
    versions: dict[str, str] = {"python": platform.python_version()}
    for pkg in packages:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            continue
    return versions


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
    sess.headers.update({"User-Agent": "MiniCitiesMap/1.0"})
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


def _is_transient_windows_lock_error(exc: OSError) -> bool:
    """Return True for transient Windows/OneDrive file-lock errors (WinError 5 / 32)."""
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in (5, 32)


def replace_with_retry(
    src: Path | str,
    dst: Path | str,
    *,
    attempts: int = 8,
    initial_delay_s: float = 0.05,
    max_delay_s: float = 1.0,
) -> None:
    """Atomically replace `dst` with `src`, retrying transient PermissionError/WinError 5/32."""
    max_attempts = max(1, int(attempts))
    for attempt in range(max_attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if attempt + 1 >= max_attempts or not _is_transient_windows_lock_error(exc):
                raise
            time.sleep(min(max_delay_s, initial_delay_s * (2**attempt)))


def rename_with_retry(
    src: Path | str,
    dst: Path | str,
    *,
    attempts: int = 8,
    initial_delay_s: float = 0.05,
    max_delay_s: float = 1.0,
) -> None:
    """Rename `src` to `dst`, retrying transient PermissionError/WinError 5/32."""
    max_attempts = max(1, int(attempts))
    for attempt in range(max_attempts):
        try:
            os.rename(src, dst)
            return
        except OSError as exc:
            if attempt + 1 >= max_attempts or not _is_transient_windows_lock_error(exc):
                raise
            time.sleep(min(max_delay_s, initial_delay_s * (2**attempt)))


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
        replace_with_retry(tmp, path)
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
    meta_out: dict[str, Any] | None = None,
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

                if meta_out is not None:
                    etag = (resp.headers.get("ETag") or "").strip()
                    last_mod = (resp.headers.get("Last-Modified") or "").strip()
                    if etag:
                        meta_out["http_etag"] = etag
                    if last_mod:
                        meta_out["http_last_modified"] = last_mod
                    if ctype:
                        meta_out["http_content_type"] = ctype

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

            replace_with_retry(tmp, dest)
            return dest, hasher.hexdigest()
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            last_err = exc
            if attempt + 1 >= max_attempts or not _is_retryable_download_error(exc):
                raise
            time.sleep(backoff_base_s * (2**attempt))

    raise RuntimeError(f"Download failed for {url}: {last_err}") from last_err


def download_arcgis_image_tiled(
    url: str,
    dest: Path,
    *,
    x_min: float,
    y_min: float,
    x_max: float,
    y_max: float,
    width_px: int,
    height_px: int,
    epsg: int | str,
    pixel_type: str = "F32",
    interpolation: str = "RSP_BilinearInterpolation",
    max_tile_px: int = 1536,
    workers: int = 2,
    timeout: tuple[float, float] = (15.0, 120.0),
    validator: Callable[[Path], Any] | None = None,
    attempts: int = 3,
    meta_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """Download an ArcGIS ImageServer GeoTIFF, tiling into <=max_tile_px sub-requests when large."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds

    base_params = {
        "bboxSR": str(epsg),
        "imageSR": str(epsg),
        "format": "tiff",
        "pixelType": pixel_type,
        "interpolation": interpolation,
        "f": "image",
    }
    if width_px <= max_tile_px and height_px <= max_tile_px:
        params = {
            **base_params,
            "bbox": f"{x_min:.3f},{y_min:.3f},{x_max:.3f},{y_max:.3f}",
            "size": f"{width_px},{height_px}",
        }
        return stream_download(
            url,
            dest,
            params=params,
            timeout=timeout,
            reject_html_json=True,
            validator=validator,
            attempts=attempts,
            meta_out=meta_out,
        )

    nx = max(1, math.ceil(width_px / max_tile_px))
    ny = max(1, math.ceil(height_px / max_tile_px))
    col_edges = [round(i * width_px / nx) for i in range(nx + 1)]
    row_edges = [round(j * height_px / ny) for j in range(ny + 1)]
    span_x = x_max - x_min
    span_y = y_max - y_min

    dest.parent.mkdir(parents=True, exist_ok=True)
    sub_jobs: list[tuple[int, int, int, int, Path, dict[str, str]]] = []
    for jy in range(ny):
        r0, r1 = row_edges[jy], row_edges[jy + 1]
        sub_ymax = y_max - (r0 / height_px) * span_y
        sub_ymin = y_max - (r1 / height_px) * span_y
        for ix in range(nx):
            c0, c1 = col_edges[ix], col_edges[ix + 1]
            sub_xmin = x_min + (c0 / width_px) * span_x
            sub_xmax = x_min + (c1 / width_px) * span_x
            sub_tmp = dest.with_name(f".{dest.name}.tile_{ix}_{jy}.{os.getpid()}.tmp.tif")
            sub_params = {
                **base_params,
                "bbox": f"{sub_xmin:.3f},{sub_ymin:.3f},{sub_xmax:.3f},{sub_ymax:.3f}",
                "size": f"{c1 - c0},{r1 - r0}",
            }
            sub_jobs.append((c0, c1, r0, r1, sub_tmp, sub_params))

    meta_lock = threading.Lock()

    def _fetch_sub(job: tuple[int, int, int, int, Path, dict[str, str]]):
        c0, c1, r0, r1, sub_tmp, sub_params = job

        def _check_sub(p: Path) -> None:
            with rasterio.open(p) as s:
                if s.width != (c1 - c0) or s.height != (r1 - r0):
                    raise RuntimeError(
                        f"Sub-tile size mismatch: got {s.width}x{s.height}, expected {c1 - c0}x{r1 - r0}"
                    )

        sub_meta: dict[str, Any] = {}
        stream_download(
            url,
            sub_tmp,
            params=sub_params,
            timeout=timeout,
            reject_html_json=True,
            validator=_check_sub,
            attempts=attempts,
            meta_out=sub_meta if meta_out is not None else None,
        )
        if meta_out is not None and sub_meta:
            with meta_lock:
                for k in ("http_etag", "http_last_modified", "http_content_type"):
                    if k not in meta_out and k in sub_meta:
                        meta_out[k] = sub_meta[k]
        return job

    tmp_merged = dest.with_name(f".{dest.name}.merged.{os.getpid()}.tmp.tif")
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(sub_jobs)))) as pool:
            futs = [pool.submit(_fetch_sub, job) for job in sub_jobs]
            for fut in as_completed(futs):
                fut.result()

        first_tmp = sub_jobs[0][4]
        with rasterio.open(first_tmp) as first_src:
            band_count = first_src.count
            dtype = first_src.dtypes[0]
            nodata = first_src.nodata
            crs_out = first_src.crs or f"EPSG:{epsg}"

        mosaic = np.zeros((band_count, height_px, width_px), dtype=dtype)
        for c0, c1, r0, r1, sub_tmp, _ in sub_jobs:
            with rasterio.open(sub_tmp) as s:
                mosaic[:, r0:r1, c0:c1] = s.read()

        profile = {
            "driver": "GTiff",
            "width": width_px,
            "height": height_px,
            "count": band_count,
            "dtype": dtype,
            "crs": crs_out,
            "transform": from_bounds(x_min, y_min, x_max, y_max, width_px, height_px),
            "compress": "deflate",
        }
        if nodata is not None:
            profile["nodata"] = nodata

        with rasterio.open(tmp_merged, "w", **profile) as dst:
            dst.write(mosaic)

        if validator is not None:
            validator(tmp_merged)

        hasher = hashlib.sha256()
        with tmp_merged.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
        replace_with_retry(tmp_merged, dest)
        return dest, hasher.hexdigest()
    finally:
        tmp_merged.unlink(missing_ok=True)
        for _, _, _, _, sub_tmp, _ in sub_jobs:
            sub_tmp.unlink(missing_ok=True)

