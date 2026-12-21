"""Publish a city's PMTiles archive and companion metadata/shards to Cloudflare R2.

Uses R2's S3-compatible endpoint via boto3 (no Node.js / Wrangler required).
Reads credentials from environment variables or gitignored Tiny World/.env:
  - R2_ACCOUNT_ID
  - R2_ACCESS_KEY_ID
  - R2_SECRET_ACCESS_KEY
  - R2_BUCKET (optional, defaults to "minicities-tiles")
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rendering.pack_pmtiles import pack_pmtiles

DEFAULT_BUCKET = "minicities-tiles"
ENV_CANDIDATES = (
    REPO_ROOT / ".env",
    REPO_ROOT / ".env.local",
)


@dataclass(frozen=True)
class UploadItem:
    local_path: Path
    r2_key: str
    content_type: str
    cache_control: str
    phase: int  # 1 = versioned/immutable assets first, 2 = short-TTL manifests last
    size_bytes: int
    immutable: bool


def _load_env_file() -> dict[str, str]:
    loaded: dict[str, str] = {}
    for env_path in ENV_CANDIDATES:
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip().strip('"').strip("'").strip()
            if key and val and key not in loaded:
                loaded[key] = val
    return loaded


def _get_env(key: str, env_file: dict[str, str], default: str = "") -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    return env_file.get(key, default).strip()


def _md5_hex(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _collect_upload_items(city_id: str, style: str, tiles_version: str) -> list[UploadItem]:
    city_dir = REPO_ROOT / "output" / "tiles" / city_id
    if not city_dir.is_dir():
        raise FileNotFoundError(f"City tiles directory not found: {city_dir}")

    items: list[UploadItem] = []
    seen_keys: set[str] = set()

    def add(path: Path, rel_key: str, content_type: str, cache_control: str, phase: int, immutable: bool) -> None:
        if not path.is_file():
            return
        r2_key = f"{city_id}/{rel_key.replace(os.sep, '/')}"
        if r2_key in seen_keys:
            return
        seen_keys.add(r2_key)
        items.append(
            UploadItem(
                local_path=path,
                r2_key=r2_key,
                content_type=content_type,
                cache_control=cache_control,
                phase=phase,
                size_bytes=path.stat().st_size,
                immutable=immutable,
            )
        )

    immutable_cc = "public, max-age=31536000, immutable"
    manifest_cc = "public, max-age=300"

    # Phase 1: Versioned PMTiles archive + sector shards + depth maps + minimap
    pmtiles_name = f"{style}.{tiles_version}.pmtiles"
    pmtiles_path = city_dir / pmtiles_name
    if not pmtiles_path.is_file():
        raise FileNotFoundError(
            f"PMTiles archive missing: {pmtiles_path}. Run rendering/pack_pmtiles.py first or omit --skip-pack."
        )
    add(pmtiles_path, pmtiles_name, "application/vnd.pmtiles", immutable_cc, phase=1, immutable=True)

    depth_sectors_dir = city_dir / "_depth" / "sectors"
    if depth_sectors_dir.is_dir():
        for png_path in sorted(depth_sectors_dir.glob("*.png")):
            add(
                png_path,
                f"_depth/sectors/{png_path.name}",
                "image/png",
                immutable_cc,
                phase=1,
                immutable=True,
            )

    traffic_dir = city_dir / "traffic"
    if traffic_dir.is_dir():
        for json_path in sorted(traffic_dir.glob("*.json")):
            add(
                json_path,
                f"traffic/{json_path.name}",
                "application/json; charset=utf-8",
                immutable_cc,
                phase=1,
                immutable=True,
            )

    places_dir = city_dir / "places"
    if places_dir.is_dir():
        for json_path in sorted(places_dir.glob("*.json")):
            add(
                json_path,
                f"places/{json_path.name}",
                "application/json; charset=utf-8",
                immutable_cc,
                phase=1,
                immutable=True,
            )

    add(city_dir / "minimap.png", "minimap.png", "image/png", manifest_cc, phase=1, immutable=False)

    # Phase 2: Short-TTL manifests uploaded last for atomic cutover
    for manifest_name in ("city_meta.json", "styles.json", "places.json", "traffic_manifest.json"):
        add(
            city_dir / manifest_name,
            manifest_name,
            "application/json; charset=utf-8",
            manifest_cc,
            phase=2,
            immutable=False,
        )

    items.sort(key=lambda it: (it.phase, it.r2_key))
    return items


class _ProgressPrinter:
    def __init__(self, label: str, total_bytes: int) -> None:
        self._label = label
        self._total = max(1, total_bytes)
        self._seen = 0
        self._last_pct = -10
        self._lock = threading.Lock()
        self._t0 = time.perf_counter()

    def __call__(self, bytes_amount: int) -> None:
        with self._lock:
            self._seen += bytes_amount
            pct = int(min(100, (self._seen * 100) // self._total))
            if pct >= self._last_pct + 10 or self._seen >= self._total:
                self._last_pct = pct
                elapsed = max(0.001, time.perf_counter() - self._t0)
                rate = (self._seen / (1024 * 1024)) / elapsed
                print(
                    f"  [{pct:3d}%] {self._label}: {_format_mb(self._seen)} / {_format_mb(self._total)} ({rate:.1f} MB/s)",
                    flush=True,
                )


def _normalize_account_id(raw: str) -> str:
    """Accept either a bare Cloudflare account ID or a full *.r2.cloudflarestorage.com URL."""
    val = raw.strip()
    if "://" in val:
        val = val.split("://", 1)[1]
    val = val.split("/", 1)[0].strip()
    suffix = ".r2.cloudflarestorage.com"
    if val.lower().endswith(suffix):
        val = val[: -len(suffix)]
    return val.strip()


def _upload_items(
    items: list[UploadItem],
    bucket: str,
    account_id: str,
    access_key: str,
    secret_key: str,
    city_id: str,
    style: str,
    active_pmtiles_key: str,
    prune_old: bool,
) -> None:
    import boto3
    from boto3.s3.transfer import TransferConfig
    from botocore.config import Config
    from botocore.exceptions import ClientError

    account_id = _normalize_account_id(account_id)
    endpoint_url = f"https://{account_id}.r2.cloudflarestorage.com"
    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(signature_version="s3v4", retries={"max_attempts": 4, "mode": "standard"}),
    )
    transfer_cfg = TransferConfig(
        multipart_threshold=64 * 1024 * 1024,
        multipart_chunksize=32 * 1024 * 1024,
        max_concurrency=4,
    )

    uploaded = 0
    skipped = 0
    uploaded_bytes = 0
    t_all = time.perf_counter()

    for phase in (1, 2):
        phase_items = [it for it in items if it.phase == phase]
        phase_label = "Phase 1 (versioned assets)" if phase == 1 else "Phase 2 (short-TTL manifests)"
        print(f"\n=== {phase_label}: {len(phase_items)} file(s) ===", flush=True)

        for item in phase_items:
            should_skip = False
            try:
                head = s3.head_object(Bucket=bucket, Key=item.r2_key)
                remote_size = int(head.get("ContentLength", -1))
                remote_etag = str(head.get("ETag", "")).strip('"')
                if item.size_bytes < 64 * 1024 * 1024 and "-" not in remote_etag:
                    local_md5 = _md5_hex(item.local_path)
                    if remote_size == item.size_bytes and remote_etag == local_md5:
                        should_skip = True
                elif item.immutable and remote_size == item.size_bytes and item.r2_key.endswith(".pmtiles"):
                    # Versioned PMTiles key with matching size is already uploaded
                    should_skip = True
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code not in ("404", "NoSuchKey", "NotFound"):
                    raise

            if should_skip:
                skipped += 1
                print(f"  [skip] {item.r2_key} ({_format_mb(item.size_bytes)}, unchanged)", flush=True)
                continue

            extra_args = {
                "ContentType": item.content_type,
                "CacheControl": item.cache_control,
            }
            if item.size_bytes >= 16 * 1024 * 1024:
                print(f"  [upload] {item.r2_key} ({_format_mb(item.size_bytes)}) ...", flush=True)
                progress = _ProgressPrinter(item.r2_key, item.size_bytes)
                s3.upload_file(
                    str(item.local_path),
                    bucket,
                    item.r2_key,
                    ExtraArgs=extra_args,
                    Config=transfer_cfg,
                    Callback=progress,
                )
            else:
                s3.upload_file(
                    str(item.local_path),
                    bucket,
                    item.r2_key,
                    ExtraArgs=extra_args,
                    Config=transfer_cfg,
                )
                print(f"  [upload] {item.r2_key} ({_format_mb(item.size_bytes)})", flush=True)

            uploaded += 1
            uploaded_bytes += item.size_bytes

    if prune_old:
        prefix = f"{city_id}/{style}."
        print(f"\n=== Pruning stale R2 PMTiles matching {prefix}*.pmtiles ===", flush=True)
        paginator = s3.get_paginator("list_objects_v2")
        deleted = 0
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if key.endswith(".pmtiles") and key != active_pmtiles_key:
                    s3.delete_object(Bucket=bucket, Key=key)
                    deleted += 1
                    print(f"  [delete] {key}", flush=True)
        if deleted == 0:
            print("  No stale PMTiles archives found.", flush=True)

    elapsed = time.perf_counter() - t_all
    print(
        f"\nR2 publish complete in {elapsed:.1f}s: uploaded {uploaded} ({_format_mb(uploaded_bytes)}), skipped {skipped}.",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish Mini Cities PMTiles & metadata to Cloudflare R2")
    parser.add_argument("--city-id", default="atlanta", help="City ID under output/tiles/ (default: atlanta)")
    parser.add_argument("--style", default="ligne_claire", help="Map style ID (default: ligne_claire)")
    parser.add_argument("--bucket", default="", help=f"Override R2 bucket name (default: R2_BUCKET or {DEFAULT_BUCKET})")
    parser.add_argument("--dry-run", action="store_true", help="Print upload plan without connecting to R2")
    parser.add_argument("--skip-pack", action="store_true", help="Skip automatic PMTiles packing check")
    parser.add_argument("--repack", action="store_true", help="Force repacking PMTiles even if matching archive exists")
    parser.add_argument("--prune-old", action="store_true", help="Delete older <city>/<style>.*.pmtiles keys in R2 after upload")
    args = parser.parse_args()

    city_dir = REPO_ROOT / "output" / "tiles" / args.city_id
    meta_path = city_dir / "city_meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing city_meta.json at {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    tiles_version = str(meta.get("tiles_version") or "").strip()
    if not tiles_version:
        raise ValueError(f"city_meta.json missing tiles_version: {meta_path}")

    pmtiles_path = city_dir / f"{args.style}.{tiles_version}.pmtiles"
    if args.repack or (not args.skip_pack and not pmtiles_path.is_file()):
        pack_pmtiles(city_id=args.city_id, style=args.style)

    items = _collect_upload_items(args.city_id, args.style, tiles_version)
    total_bytes = sum(it.size_bytes for it in items)

    env_file = _load_env_file()
    bucket = args.bucket.strip() or _get_env("R2_BUCKET", env_file, DEFAULT_BUCKET)

    print(f"Publish plan for '{args.city_id}' ({args.style}, tiles_version={tiles_version}) -> r2://{bucket}/")
    for it in items:
        print(
            f"  [P{it.phase}] {it.r2_key:<48} {_format_mb(it.size_bytes):>10}  {it.content_type:<32}  {it.cache_control}"
        )
    print(f"Total: {len(items)} file(s), {_format_mb(total_bytes)}")

    if args.dry_run:
        print("DRY RUN: No files uploaded.")
        return

    account_id = _get_env("R2_ACCOUNT_ID", env_file)
    access_key = _get_env("R2_ACCESS_KEY_ID", env_file)
    secret_key = _get_env("R2_SECRET_ACCESS_KEY", env_file)
    missing = [
        name
        for name, val in (
            ("R2_ACCOUNT_ID", account_id),
            ("R2_ACCESS_KEY_ID", access_key),
            ("R2_SECRET_ACCESS_KEY", secret_key),
        )
        if not val
    ]
    if missing:
        raise RuntimeError(
            f"Missing required R2 credentials in environment or Tiny World/.env: {', '.join(missing)}"
        )

    active_pmtiles_key = f"{args.city_id}/{args.style}.{tiles_version}.pmtiles"
    _upload_items(
        items=items,
        bucket=bucket,
        account_id=account_id,
        access_key=access_key,
        secret_key=secret_key,
        city_id=args.city_id,
        style=args.style,
        active_pmtiles_key=active_pmtiles_key,
        prune_old=args.prune_old,
    )


if __name__ == "__main__":
    main()
