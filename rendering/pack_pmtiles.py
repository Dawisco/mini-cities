"""Pack rendered Leaflet JPEG tile pyramid into a single PMTiles v3 archive.

Usage:
    python rendering/pack_pmtiles.py --city-id atlanta --style ligne_claire
"""

from __future__ import annotations

import argparse
import json
import mmap
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from pmtiles.reader import Reader
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.io_utils import atomic_write_json, pid_is_running, replace_with_retry


_PMTILES_TMP_PID_RE = re.compile(r"^\..*\.pmtiles\.(\d+)\.tmp$")


def _cleanup_orphan_pmtiles_tmps(city_dir: Path, style: str) -> int:
    """Remove orphaned PMTiles .tmp files left behind by dead PIDs."""
    removed = 0
    reclaimed = 0
    own_pid = os.getpid()
    for candidate in city_dir.glob(f".{style}.*.pmtiles.*.tmp"):
        if not candidate.is_file():
            continue
        m = _PMTILES_TMP_PID_RE.match(candidate.name)
        if not m:
            continue
        pid = int(m.group(1))
        if pid == own_pid or pid_is_running(pid):
            continue
        try:
            reclaimed += candidate.stat().st_size
            candidate.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    if removed:
        print(
            f"Cleaned up {removed} orphaned PMTiles temp file(s) "
            f"({reclaimed / (1024 * 1024):.2f} MB reclaimed).",
            flush=True,
        )
    return removed


def _collect_tiles(style_dir: Path, min_zoom: int, max_zoom: int) -> list[tuple[int, int, int, int, Path]]:
    """Return sorted list of (tile_id, z, x, y, path) for all .jpg tiles in zoom range."""
    tiles: list[tuple[int, int, int, int, Path]] = []
    for z in range(min_zoom, max_zoom + 1):
        z_dir = style_dir / str(z)
        if not z_dir.is_dir():
            continue
        for x_dir in z_dir.iterdir():
            if not x_dir.is_dir():
                continue
            try:
                x = int(x_dir.name)
            except ValueError:
                continue
            for y_file in x_dir.iterdir():
                if not y_file.is_file() or y_file.suffix.lower() not in (".jpg", ".jpeg"):
                    continue
                try:
                    y = int(y_file.stem)
                except ValueError:
                    continue
                tid = zxy_to_tileid(z, x, y)
                tiles.append((tid, z, x, y, y_file))
    tiles.sort(key=lambda item: item[0])
    return tiles


def _pick_sample_tiles(
    tiles: list[tuple[int, int, int, int, Path]],
    min_zoom: int,
    max_zoom: int,
    count: int = 5,
) -> list[tuple[int, int, int, int, Path]]:
    """Pick representative sample tiles spanning z=min_zoom, mid-zoom, and max_zoom."""
    by_z: dict[int, list[tuple[int, int, int, int, Path]]] = {}
    for item in tiles:
        by_z.setdefault(item[1], []).append(item)

    samples: list[tuple[int, int, int, int, Path]] = []
    seen_ids: set[int] = set()

    def _add(item: tuple[int, int, int, int, Path]) -> None:
        if item[0] not in seen_ids:
            seen_ids.add(item[0])
            samples.append(item)

    if min_zoom in by_z:
        _add(by_z[min_zoom][0])

    mid_z = (min_zoom + max_zoom) // 2
    for candidate_z in (mid_z, max(min_zoom, mid_z - 1), min(max_zoom, mid_z + 1)):
        if candidate_z in by_z and len(samples) < count:
            arr = by_z[candidate_z]
            _add(arr[len(arr) // 2])
            break

    if max_zoom in by_z:
        arr = by_z[max_zoom]
        for idx in (0, len(arr) // 2, len(arr) - 1):
            if len(samples) >= count:
                break
            _add(arr[idx])

    # Fill up to count if needed
    step = max(1, len(tiles) // max(1, count))
    for item in tiles[::step]:
        if len(samples) >= count:
            break
        _add(item)

    return samples


def _verify_archive(
    archive_path: Path,
    expected_min_zoom: int,
    expected_max_zoom: int,
    expected_count: int,
    samples: list[tuple[int, int, int, int, Path]],
) -> None:
    """Validate PMTiles header and compare sample tiles byte-for-byte against source JPGs."""
    with archive_path.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        reader = Reader(lambda offset, length: mm[offset : offset + length])
        hdr = reader.header()
        if hdr["version"] != 3:
            raise RuntimeError(f"Unexpected PMTiles version: {hdr['version']}")
        if hdr["tile_type"] != TileType.JPEG:
            raise RuntimeError(f"Unexpected PMTiles tile_type: {hdr['tile_type']}")
        if hdr["tile_compression"] != Compression.NONE:
            raise RuntimeError(f"Unexpected PMTiles tile_compression: {hdr['tile_compression']}")
        if hdr["min_zoom"] != expected_min_zoom or hdr["max_zoom"] != expected_max_zoom:
            raise RuntimeError(
                f"Zoom mismatch in PMTiles header: got {hdr['min_zoom']}..{hdr['max_zoom']}, "
                f"expected {expected_min_zoom}..{expected_max_zoom}"
            )
        if hdr["addressed_tiles_count"] != expected_count:
            raise RuntimeError(
                f"Tile count mismatch in PMTiles header: got {hdr['addressed_tiles_count']}, "
                f"expected {expected_count}"
            )
        for _, z, x, y, src_path in samples:
            actual = reader.get(z, x, y)
            expected = src_path.read_bytes()
            if actual is None:
                raise RuntimeError(f"Sample tile missing from PMTiles: {z}/{x}/{y}")
            if bytes(actual) != expected:
                raise RuntimeError(f"Byte mismatch for sample tile {z}/{x}/{y} ({src_path})")
        meta = reader.metadata()
        print(
            f"Verified PMTiles v3: {hdr['addressed_tiles_count']:,} addressed / "
            f"{hdr['tile_contents_count']:,} unique tiles, z{hdr['min_zoom']}..z{hdr['max_zoom']}, "
            f"clustered={hdr['clustered']}, {len(samples)} sample tiles byte-identical "
            f"(tiles_version={meta.get('tiles_version')}).",
            flush=True,
        )


def _update_styles_json(city_dir: Path, style: str, pmtiles_filename: str) -> None:
    styles_path = city_dir / "styles.json"
    if not styles_path.is_file():
        return
    data = json.loads(styles_path.read_text(encoding="utf-8"))
    styles = data.get("styles")
    if not isinstance(styles, list):
        return
    updated = False
    for entry in styles:
        if isinstance(entry, dict) and entry.get("id") == style:
            entry["pmtilesPath"] = pmtiles_filename
            entry.setdefault("tilePath", f"{style}/{{z}}/{{x}}/{{y}}.jpg")
            updated = True
    if updated:
        atomic_write_json(styles_path, data, indent=2)
        print(f"Updated {styles_path.name} with pmtilesPath='{pmtiles_filename}'.", flush=True)


def pack_pmtiles(city_id: str, style: str = "ligne_claire") -> Path:
    t0 = time.perf_counter()
    city_dir = REPO_ROOT / "output" / "tiles" / city_id
    meta_path = city_dir / "city_meta.json"
    style_dir = city_dir / style

    if not meta_path.is_file():
        raise FileNotFoundError(f"Missing city_meta.json: {meta_path}")
    if not style_dir.is_dir():
        raise FileNotFoundError(f"Missing style tile directory: {style_dir}")

    _cleanup_orphan_pmtiles_tmps(city_dir, style)

    city_meta: dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8"))
    tiles_version = str(city_meta.get("tiles_version") or "").strip()
    if not tiles_version:
        raise ValueError(f"city_meta.json missing tiles_version: {meta_path}")

    min_zoom = int(city_meta.get("min_zoom", 0))
    max_zoom = int(city_meta.get("max_zoom", 9))
    tile_px = int(city_meta.get("tile_px", 256))

    print(f"Scanning JPEG tiles in {style_dir} (z{min_zoom}..z{max_zoom})...", flush=True)
    tiles = _collect_tiles(style_dir, min_zoom, max_zoom)
    if not tiles:
        raise RuntimeError(f"No JPEG tiles found under {style_dir}")

    actual_min_z = min(t[1] for t in tiles)
    actual_max_z = max(t[1] for t in tiles)
    print(f"Found {len(tiles):,} JPEG tiles (z{actual_min_z}..z{actual_max_z}). Packing PMTiles v3...", flush=True)

    out_name = f"{style}.{tiles_version}.pmtiles"
    out_path = city_dir / out_name
    tmp_path = city_dir / f".{out_name}.{os.getpid()}.tmp"

    metadata: dict[str, Any] = {
        "name": str(city_meta.get("title") or f"Mini Cities: {city_id}"),
        "description": str(city_meta.get("subtitle") or ""),
        "city_id": city_id,
        "style": style,
        "tiles_version": tiles_version,
        "min_zoom": actual_min_z,
        "max_zoom": actual_max_z,
        "tile_px": tile_px,
        "format": "jpg",
        "rendered_sectors": list(city_meta.get("rendered_sectors") or []),
        "attribution": str(city_meta.get("attribution") or ""),
    }

    # CRS.Simple pixel pyramid uses neutral valid geographic bounds in PMTiles header
    header: dict[str, Any] = {
        "tile_type": TileType.JPEG,
        "tile_compression": Compression.NONE,
        "internal_compression": Compression.GZIP,
        "min_zoom": actual_min_z,
        "max_zoom": actual_max_z,
        "min_lon_e7": -1800000000,
        "min_lat_e7": -850000000,
        "max_lon_e7": 1800000000,
        "max_lat_e7": 850000000,
        "center_zoom": min(actual_max_z, max(actual_min_z, actual_max_z - 2)),
        "center_lon_e7": 0,
        "center_lat_e7": 0,
    }

    samples = _pick_sample_tiles(tiles, actual_min_z, actual_max_z, count=5)
    try:
        with tmp_path.open("wb") as fh:
            writer = Writer(fh)
            for idx, (tid, _z, _x, _y, path) in enumerate(tiles, start=1):
                writer.write_tile(tid, path.read_bytes())
                if idx % 10000 == 0 or idx == len(tiles):
                    print(f"  packed {idx:,}/{len(tiles):,} tiles...", flush=True)
            writer.finalize(header, metadata)
        _verify_archive(tmp_path, actual_min_z, actual_max_z, len(tiles), samples)
        replace_with_retry(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    _update_styles_json(city_dir, style, out_name)

    # Remove older versioned archives for this style on local disk only after verify + swap + manifest update
    removed_old = 0
    for stale in city_dir.glob(f"{style}.*.pmtiles"):
        if stale.resolve() != out_path.resolve():
            stale.unlink(missing_ok=True)
            removed_old += 1

    size_mb = out_path.stat().st_size / (1024 * 1024)
    elapsed = time.perf_counter() - t0
    extra = f", removed {removed_old} old archive(s)" if removed_old else ""
    print(f"Done: {out_path} ({size_mb:.2f} MB in {elapsed:.1f}s{extra}).", flush=True)
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Pack city JPEG tiles into a PMTiles v3 archive")
    parser.add_argument("--city-id", required=True, help="City ID under output/tiles/ (e.g. atlanta)")
    parser.add_argument("--style", default="ligne_claire", help="Map style ID (default: ligne_claire)")
    args = parser.parse_args()
    pack_pmtiles(city_id=args.city_id, style=args.style)


if __name__ == "__main__":
    main()
