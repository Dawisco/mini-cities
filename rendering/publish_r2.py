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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.io_utils import parse_env_line
from rendering.pack_pmtiles import pack_pmtiles

DEFAULT_BUCKET = "minicities-tiles"
ENV_CANDIDATES = (
    REPO_ROOT / ".env",
    REPO_ROOT / ".env.local",
)


@dataclass(frozen=True)
class UploadItem:
    local_path: Path | None
    r2_key: str
    content_type: str
    cache_control: str
    phase: int  # 1 = versioned/immutable assets first, 2 = short-TTL manifests last
    size_bytes: int
    immutable: bool
    phase_order: int = 0
    body_bytes: bytes | None = None


def _load_env_file() -> dict[str, str]:
    loaded: dict[str, str] = {}
    for env_path in ENV_CANDIDATES:
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            parsed = parse_env_line(raw_line)
            if parsed is None:
                continue
            key, val = parsed
            if key not in loaded:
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


def _sha256_hex(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _iter_bundle_files(city_dir: Path) -> list[tuple[str, Path]]:
    """Return sorted (posix_rel_path, local_path) for non-PMTiles versioned bundle assets."""
    found: list[tuple[str, Path]] = []

    depth_sectors_dir = city_dir / "_depth" / "sectors"
    if depth_sectors_dir.is_dir():
        for png_path in sorted(depth_sectors_dir.glob("*.png")):
            if png_path.is_file():
                found.append((f"_depth/sectors/{png_path.name}", png_path))

    traffic_dir = city_dir / "traffic"
    if traffic_dir.is_dir():
        for json_path in sorted(traffic_dir.glob("*.json")):
            if json_path.is_file():
                found.append((f"traffic/{json_path.name}", json_path))

    places_dir = city_dir / "places"
    if places_dir.is_dir():
        for json_path in sorted(places_dir.glob("*.json")):
            if json_path.is_file():
                found.append((f"places/{json_path.name}", json_path))

    for single_name in ("minimap.png", "styles.json", "places.json", "search_index.json", "ambient.json", "traffic_manifest.json"):
        p = city_dir / single_name
        if p.is_file():
            found.append((single_name, p))

    found.sort(key=lambda item: item[0])
    return found


def _compute_release_id(city_dir: Path, tiles_version: str) -> str:
    """Compute a deterministic release ID from tiles_version + bundle file contents."""
    h = hashlib.sha256()
    for rel_key, path in _iter_bundle_files(city_dir):
        size = path.stat().st_size
        h.update(f"{rel_key}\0{size}\0{_sha256_hex(path)}\n".encode("utf-8"))
    return f"{tiles_version}-{h.hexdigest()[:10]}"


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _collect_upload_items(
    city_id: str,
    style: str,
    tiles_version: str,
    release_id: str,
    city_meta: dict[str, Any],
    *,
    allow_missing_pmtiles: bool = False,
) -> list[UploadItem]:
    city_dir = REPO_ROOT / "output" / "tiles" / city_id
    if not city_dir.is_dir():
        raise FileNotFoundError(f"City tiles directory not found: {city_dir}")

    items: list[UploadItem] = []
    seen_keys: set[str] = set()

    def add_file(
        path: Path,
        rel_key: str,
        content_type: str,
        cache_control: str,
        phase: int,
        immutable: bool,
        phase_order: int = 0,
    ) -> None:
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
                phase_order=phase_order,
            )
        )

    def add_bytes(
        body: bytes,
        rel_key: str,
        content_type: str,
        cache_control: str,
        phase: int,
        immutable: bool,
        phase_order: int = 0,
        source_path: Path | None = None,
    ) -> None:
        r2_key = f"{city_id}/{rel_key.replace(os.sep, '/')}"
        if r2_key in seen_keys:
            return
        seen_keys.add(r2_key)
        items.append(
            UploadItem(
                local_path=source_path,
                r2_key=r2_key,
                content_type=content_type,
                cache_control=cache_control,
                phase=phase,
                size_bytes=len(body),
                immutable=immutable,
                phase_order=phase_order,
                body_bytes=body,
            )
        )

    immutable_cc = "public, max-age=31536000, immutable"
    manifest_cc = "public, max-age=300"
    assets_prefix = f"v/{release_id}"

    # Phase 1a: Versioned PMTiles archive (immutable, zero live keys overwritten)
    pmtiles_name = f"{style}.{tiles_version}.pmtiles"
    pmtiles_path = city_dir / pmtiles_name
    if pmtiles_path.is_file():
        add_file(pmtiles_path, pmtiles_name, "application/vnd.pmtiles", immutable_cc, phase=1, immutable=True, phase_order=0)
    elif allow_missing_pmtiles:
        r2_key = f"{city_id}/{pmtiles_name}"
        seen_keys.add(r2_key)
        items.append(
            UploadItem(
                local_path=pmtiles_path,
                r2_key=r2_key,
                content_type="application/vnd.pmtiles",
                cache_control=immutable_cc,
                phase=1,
                size_bytes=0,
                immutable=True,
                phase_order=0,
            )
        )
    else:
        raise FileNotFoundError(
            f"PMTiles archive missing: {pmtiles_path}. Run rendering/pack_pmtiles.py first or omit --skip-pack."
        )

    # Phase 1b: Immutable versioned bundle under {city}/v/{release_id}/...
    for rel_key, path in _iter_bundle_files(city_dir):
        ct = "image/png" if path.suffix.lower() == ".png" else "application/json; charset=utf-8"
        add_file(path, f"{assets_prefix}/{rel_key}", ct, immutable_cc, phase=1, immutable=True, phase_order=1)

    # Phase 2a: Atomic cutover pointer — patch city_meta.json in memory without modifying local disk
    remote_meta = dict(city_meta)
    remote_meta["assets_prefix"] = assets_prefix
    remote_meta_bytes = json.dumps(remote_meta, indent=2).encode("utf-8")
    add_bytes(
        remote_meta_bytes,
        "city_meta.json",
        "application/json; charset=utf-8",
        manifest_cc,
        phase=2,
        immutable=False,
        phase_order=0,
        source_path=city_dir / "city_meta.json",
    )

    # Phase 2b: Root compatibility mirrors uploaded AFTER city_meta.json
    for manifest_name in (
        "styles.json",
        "places.json",
        "search_index.json",
        "ambient.json",
        "traffic_manifest.json",
        "transit_static.json",
    ):
        add_file(
            city_dir / manifest_name,
            manifest_name,
            "application/json; charset=utf-8",
            manifest_cc,
            phase=2,
            immutable=False,
            phase_order=1,
        )

    items.sort(key=lambda it: (it.phase, it.phase_order, it.r2_key))
    return items


def _collect_transit_only_items(city_id: str) -> list[UploadItem]:
    """Collect only {city}/transit_static.json for standalone GTFS refreshes."""
    city_dir = REPO_ROOT / "output" / "tiles" / city_id
    transit_path = city_dir / "transit_static.json"
    if not transit_path.is_file():
        raise FileNotFoundError(
            f"Static transit file missing: {transit_path}. Run engine/acquisition/sync_marta_gtfs.py first."
        )
    return [
        UploadItem(
            local_path=transit_path,
            r2_key=f"{city_id}/transit_static.json",
            content_type="application/json; charset=utf-8",
            cache_control="public, max-age=300",
            phase=2,
            size_bytes=transit_path.stat().st_size,
            immutable=False,
            phase_order=0,
        )
    ]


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


def _to_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.fromtimestamp(0, tz=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _abort_stale_multipart_uploads(
    s3: Any,
    bucket: str,
    prefix: str,
    max_age_hours: float = 24.0,
) -> int:
    """Abort incomplete multipart uploads older than max_age_hours under prefix."""
    from botocore.exceptions import ClientError

    cutoff_utc = datetime.now(timezone.utc) - timedelta(hours=max(0.0, max_age_hours))
    aborted = 0
    key_marker: str | None = None
    upload_id_marker: str | None = None
    try:
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
            if key_marker:
                kwargs["KeyMarker"] = key_marker
            if upload_id_marker:
                kwargs["UploadIdMarker"] = upload_id_marker
            resp = s3.list_multipart_uploads(**kwargs)
            for u in resp.get("Uploads") or []:
                initiated = _to_utc(u.get("Initiated"))
                if initiated < cutoff_utc:
                    key = str(u["Key"])
                    upload_id = str(u["UploadId"])
                    s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
                    aborted += 1
                    print(
                        f"  [abort-mpu] {key} (initiated={initiated.isoformat()})",
                        flush=True,
                    )
            if not resp.get("IsTruncated"):
                break
            key_marker = resp.get("NextKeyMarker")
            upload_id_marker = resp.get("NextUploadIdMarker")
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in ("AccessDenied", "403", "NotImplemented", "MethodNotAllowed"):
            print(
                f"  [note] Skipping stale multipart upload cleanup ({code}).",
                flush=True,
            )
            return 0
        raise
    if aborted:
        print(f"  Aborted {aborted} stale multipart upload(s) under '{prefix}'.", flush=True)
    return aborted


def _ensure_abort_multipart_lifecycle(s3: Any, bucket: str, days: int = 7) -> bool:
    """Ensure R2 bucket lifecycle configuration aborts incomplete multipart uploads."""
    from botocore.exceptions import ClientError

    rules: list[dict[str, Any]] = []
    try:
        existing = s3.get_bucket_lifecycle_configuration(Bucket=bucket)
        raw_rules = existing.get("Rules")
        if isinstance(raw_rules, list):
            rules = list(raw_rules)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in ("AccessDenied", "403"):
            print(
                f"  [note] S3 token cannot manage lifecycle rules ({code}). Set manually in: "
                f"Cloudflare Dashboard -> R2 -> {bucket} -> Settings -> Object lifecycle rules -> "
                f"Abort incomplete multipart uploads after {int(days)} days",
                flush=True,
            )
            return False
        if code not in ("NoSuchLifecycleConfiguration", "404", "NotFound"):
            raise

    for rule in rules:
        if (
            isinstance(rule, dict)
            and rule.get("Status") == "Enabled"
            and isinstance(rule.get("AbortIncompleteMultipartUpload"), dict)
        ):
            cur_days = rule["AbortIncompleteMultipartUpload"].get("DaysAfterInitiation")
            print(
                f"  [lifecycle] Existing AbortIncompleteMultipartUpload rule enabled "
                f"(ID={rule.get('ID')}, days={cur_days}).",
                flush=True,
            )
            return True

    rules.append(
        {
            "ID": "abort-incomplete-multipart",
            "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": int(days)},
        }
    )
    try:
        s3.put_bucket_lifecycle_configuration(
            Bucket=bucket,
            LifecycleConfiguration={"Rules": rules},
        )
        print(
            f"  [lifecycle] Configured abort-incomplete-multipart rule ({int(days)} days) on '{bucket}'.",
            flush=True,
        )
        return True
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in ("AccessDenied", "403"):
            print(
                f"  [note] S3 token cannot write lifecycle rules ({code}). Set manually in: "
                f"Cloudflare Dashboard -> R2 -> {bucket} -> Settings -> Object lifecycle rules -> "
                f"Abort incomplete multipart uploads after {int(days)} days",
                flush=True,
            )
            return False
        raise


def _upload_items(
    items: list[UploadItem],
    bucket: str,
    account_id: str,
    access_key: str,
    secret_key: str,
    city_id: str,
    style: str,
    active_pmtiles_key: str,
    active_release_id: str,
    prune_old: bool,
    prune_grace_hours: float = 24.0,
    force_rehash_legacy: bool = False,
    abort_stale_mpu_hours: float = 24.0,
    ensure_lifecycle: bool = False,
    s3_client: Any = None,
) -> None:
    from boto3.s3.transfer import TransferConfig
    from botocore.exceptions import ClientError

    if s3_client is not None:
        s3 = s3_client
    else:
        import boto3
        from botocore.config import Config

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

    _abort_stale_multipart_uploads(s3, bucket, prefix=f"{city_id}/", max_age_hours=abort_stale_mpu_hours)
    if ensure_lifecycle:
        _ensure_abort_multipart_lifecycle(s3, bucket, days=7)

    for phase in (1, 2):
        phase_items = [it for it in items if it.phase == phase]
        phase_label = "Phase 1 (versioned assets)" if phase == 1 else "Phase 2 (short-TTL manifests)"
        print(f"\n=== {phase_label}: {len(phase_items)} file(s) ===", flush=True)

        for item in phase_items:
            should_skip = False
            needs_sha256 = item.body_bytes is None and (
                item.r2_key.endswith(".pmtiles") or item.size_bytes >= 64 * 1024 * 1024
            )
            local_sha256 = ""
            if needs_sha256:
                if item.local_path is None:
                    raise ValueError(f"Upload item missing local_path: {item.r2_key}")
                local_sha256 = _sha256_hex(item.local_path)

            try:
                head = s3.head_object(Bucket=bucket, Key=item.r2_key)
                remote_size = int(head.get("ContentLength", -1))
                remote_etag = str(head.get("ETag", "")).strip('"')
                if item.body_bytes is not None:
                    local_md5 = hashlib.md5(item.body_bytes).hexdigest()
                    if "-" not in remote_etag and remote_size == len(item.body_bytes) and remote_etag == local_md5:
                        should_skip = True
                elif needs_sha256:
                    remote_meta = head.get("Metadata") or {}
                    remote_sha256 = str(remote_meta.get("sha256") or "").strip().lower()
                    if remote_sha256:
                        if remote_size == item.size_bytes and remote_sha256 == local_sha256:
                            should_skip = True
                    elif not force_rehash_legacy and remote_size == item.size_bytes:
                        should_skip = True
                        print(
                            f"  [note] {item.r2_key}: legacy object has no sha256 metadata; matched size only",
                            flush=True,
                        )
                elif item.size_bytes < 64 * 1024 * 1024 and "-" not in remote_etag:
                    if item.local_path is None:
                        raise ValueError(f"Upload item missing local_path: {item.r2_key}")
                    local_md5 = _md5_hex(item.local_path)
                    if remote_size == item.size_bytes and remote_etag == local_md5:
                        should_skip = True
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code not in ("404", "NoSuchKey", "NotFound"):
                    raise

            if should_skip:
                skipped += 1
                print(f"  [skip] {item.r2_key} ({_format_mb(item.size_bytes)}, unchanged)", flush=True)
                continue

            if item.body_bytes is not None:
                s3.put_object(
                    Bucket=bucket,
                    Key=item.r2_key,
                    Body=item.body_bytes,
                    ContentType=item.content_type,
                    CacheControl=item.cache_control,
                )
                print(f"  [upload] {item.r2_key} ({_format_mb(item.size_bytes)})", flush=True)
            else:
                if item.local_path is None:
                    raise ValueError(f"Upload item missing local_path: {item.r2_key}")
                extra_args: dict[str, Any] = {
                    "ContentType": item.content_type,
                    "CacheControl": item.cache_control,
                }
                if needs_sha256 and local_sha256:
                    extra_args["Metadata"] = {"sha256": local_sha256}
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
        cutoff_utc = datetime.now(timezone.utc) - timedelta(hours=max(0.0, prune_grace_hours))
        paginator = s3.get_paginator("list_objects_v2")

        # 1) Prune expired PMTiles archives (always keep active + newest previous + anything within grace window)
        pmtiles_prefix = f"{city_id}/{style}."
        print(
            f"\n=== Pruning expired R2 PMTiles matching {pmtiles_prefix}*.pmtiles "
            f"(keeping active, newest previous, and <{prune_grace_hours:g}h old) ===",
            flush=True,
        )
        old_pmtiles: list[tuple[datetime, str]] = []
        for page in paginator.paginate(Bucket=bucket, Prefix=pmtiles_prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if key.endswith(".pmtiles") and key != active_pmtiles_key:
                    old_pmtiles.append((_to_utc(obj.get("LastModified")), key))
        old_pmtiles.sort(key=lambda pair: pair[0], reverse=True)
        deleted_pmtiles = 0
        for idx, (last_mod, key) in enumerate(old_pmtiles):
            if idx == 0 or last_mod >= cutoff_utc:
                print(f"  [keep]   {key} (LastModified={last_mod.isoformat()})", flush=True)
                continue
            s3.delete_object(Bucket=bucket, Key=key)
            deleted_pmtiles += 1
            print(f"  [delete] {key} (LastModified={last_mod.isoformat()})", flush=True)
        if deleted_pmtiles == 0:
            print("  No expired PMTiles archives to delete.", flush=True)

        # 2) Prune expired versioned bundle prefixes under {city_id}/v/
        bundles_prefix = f"{city_id}/v/"
        print(
            f"\n=== Pruning expired R2 bundles under {bundles_prefix} "
            f"(keeping active, newest previous, and <{prune_grace_hours:g}h old) ===",
            flush=True,
        )
        bundles: dict[str, tuple[datetime, list[str]]] = {}
        for page in paginator.paginate(Bucket=bucket, Prefix=bundles_prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                rest = key[len(bundles_prefix) :]
                if "/" not in rest:
                    continue
                rel_id = rest.split("/", 1)[0]
                if not rel_id or rel_id == active_release_id:
                    continue
                last_mod = _to_utc(obj.get("LastModified"))
                prev = bundles.get(rel_id)
                if prev is None:
                    bundles[rel_id] = (last_mod, [key])
                else:
                    bundles[rel_id] = (max(prev[0], last_mod), prev[1] + [key])

        sorted_bundles = sorted(bundles.items(), key=lambda item: item[1][0], reverse=True)
        deleted_bundle_keys = 0
        for idx, (rel_id, (max_mod, keys)) in enumerate(sorted_bundles):
            if idx == 0 or max_mod >= cutoff_utc:
                print(
                    f"  [keep]   {bundles_prefix}{rel_id}/ ({len(keys)} object(s), LastModified={max_mod.isoformat()})",
                    flush=True,
                )
                continue
            for start in range(0, len(keys), 1000):
                chunk = keys[start : start + 1000]
                s3.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True},
                )
                deleted_bundle_keys += len(chunk)
            print(
                f"  [delete] {bundles_prefix}{rel_id}/ ({len(keys)} object(s), LastModified={max_mod.isoformat()})",
                flush=True,
            )
        if deleted_bundle_keys == 0:
            print("  No expired versioned bundles to delete.", flush=True)

    elapsed = time.perf_counter() - t_all
    print(
        f"\nR2 publish complete in {elapsed:.1f}s: uploaded {uploaded} ({_format_mb(uploaded_bytes)}), skipped {skipped}.",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish Mini Cities PMTiles & metadata to Cloudflare R2")
    parser.add_argument("--city-id", required=True, help="City ID under output/tiles/ (e.g. atlanta)")
    parser.add_argument("--style", default="ligne_claire", help="Map style ID (default: ligne_claire)")
    parser.add_argument("--bucket", default="", help=f"Override R2 bucket name (default: R2_BUCKET or {DEFAULT_BUCKET})")
    parser.add_argument("--dry-run", action="store_true", help="Print upload plan without packing or connecting to R2")
    parser.add_argument("--skip-pack", action="store_true", help="Skip automatic PMTiles packing check")
    parser.add_argument("--repack", action="store_true", help="Force repacking PMTiles even if matching archive exists")
    parser.add_argument(
        "--prune-old",
        action="store_true",
        help="Delete expired older PMTiles and versioned bundles after upload (keeps newest previous + grace window)",
    )
    parser.add_argument(
        "--prune-grace-hours",
        type=float,
        default=24.0,
        help="Grace period in hours before older R2 PMTiles/bundles may be pruned (default: 24)",
    )
    parser.add_argument(
        "--ensure-lifecycle",
        action="store_true",
        help="Ensure R2 bucket lifecycle rule aborts incomplete multipart uploads after 7 days (requires admin token)",
    )
    parser.add_argument(
        "--transit-only",
        action="store_true",
        help="Publish only output/tiles/<city-id>/transit_static.json without packing PMTiles or pruning",
    )
    args = parser.parse_args()

    env_file = _load_env_file()
    bucket = args.bucket.strip() or _get_env("R2_BUCKET", env_file, DEFAULT_BUCKET)

    if args.transit_only:
        items = _collect_transit_only_items(args.city_id)
        total_bytes = sum(it.size_bytes for it in items)
        print(f"Transit-only publish plan for '{args.city_id}' -> r2://{bucket}/")
        for it in items:
            print(
                f"  [P{it.phase}] {it.r2_key:<68} {_format_mb(it.size_bytes):>10}  {it.content_type:<32}  {it.cache_control}"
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
        _upload_items(
            items=items,
            bucket=bucket,
            account_id=account_id,
            access_key=access_key,
            secret_key=secret_key,
            city_id=args.city_id,
            style=args.style,
            active_pmtiles_key="",
            active_release_id="",
            prune_old=False,
            ensure_lifecycle=False,
        )
        return

    city_dir = REPO_ROOT / "output" / "tiles" / args.city_id
    meta_path = city_dir / "city_meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing city_meta.json at {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    tiles_version = str(meta.get("tiles_version") or "").strip()
    if not tiles_version:
        raise ValueError(f"city_meta.json missing tiles_version: {meta_path}")

    pmtiles_path = city_dir / f"{args.style}.{tiles_version}.pmtiles"
    needs_pack = args.repack or (not args.skip_pack and not pmtiles_path.is_file())

    if args.dry_run:
        if needs_pack:
            print(f"[dry-run] Would pack PMTiles archive: {pmtiles_path} (repack={args.repack})")
            print("[dry-run] Note: release_id may change after packing updates styles.json.")
        release_id = _compute_release_id(city_dir, tiles_version)
        items = _collect_upload_items(
            args.city_id,
            args.style,
            tiles_version,
            release_id,
            meta,
            allow_missing_pmtiles=True,
        )
        total_bytes = sum(it.size_bytes for it in items)
        print(
            f"Publish plan for '{args.city_id}' ({args.style}, tiles_version={tiles_version}, "
            f"release_id={release_id}) -> r2://{bucket}/"
        )
        for it in items:
            print(
                f"  [P{it.phase}] {it.r2_key:<68} {_format_mb(it.size_bytes):>10}  {it.content_type:<32}  {it.cache_control}"
            )
        print(f"Total: {len(items)} file(s), {_format_mb(total_bytes)}")
        if args.prune_old:
            print(
                f"[dry-run] Would prune expired PMTiles ({args.city_id}/{args.style}.*.pmtiles) and bundles "
                f"({args.city_id}/v/*) older than {args.prune_grace_hours:g}h, keeping active + newest previous."
            )
        if args.ensure_lifecycle:
            print(
                f"[dry-run] Would ensure R2 bucket '{bucket}' lifecycle rule aborts incomplete multipart uploads after 7 days."
            )
        print("DRY RUN: No files packed, modified, or uploaded.")
        return

    if needs_pack:
        pack_pmtiles(city_id=args.city_id, style=args.style)

    release_id = _compute_release_id(city_dir, tiles_version)
    items = _collect_upload_items(args.city_id, args.style, tiles_version, release_id, meta)
    total_bytes = sum(it.size_bytes for it in items)

    print(
        f"Publish plan for '{args.city_id}' ({args.style}, tiles_version={tiles_version}, "
        f"release_id={release_id}) -> r2://{bucket}/"
    )
    for it in items:
        print(
            f"  [P{it.phase}] {it.r2_key:<68} {_format_mb(it.size_bytes):>10}  {it.content_type:<32}  {it.cache_control}"
        )
    print(f"Total: {len(items)} file(s), {_format_mb(total_bytes)}")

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
        active_release_id=release_id,
        prune_old=args.prune_old,
        prune_grace_hours=args.prune_grace_hours,
        force_rehash_legacy=args.repack,
        ensure_lifecycle=args.ensure_lifecycle,
    )


if __name__ == "__main__":
    main()
