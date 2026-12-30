"""Unit tests for incremental dirty-cell tile pyramid stitching."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rendering.build_city_tiles import (
    _STITCH_MANIFEST_NAME,
    _stream_leaflet_pyramid,
    seed_stitch_manifest,
)

BG_FILL = (203, 191, 169)


def _make_cell_png(path: Path, size: int, seed: int, solid_bg: bool = False) -> None:
    if solid_bg:
        img = Image.new("RGB", (size, size), BG_FILL)
    else:
        img = Image.new("RGB", (size, size), ((seed * 37) % 256, (seed * 73) % 256, (seed * 19) % 256))
        draw = ImageDraw.Draw(img)
        q = size // 4
        draw.rectangle([q // 2, q // 2, size - q // 2, size - q // 2], fill=((seed * 97 + 40) % 256, (seed * 53 + 90) % 256, (seed * 29 + 140) % 256))
        draw.line([0, 0, size, size], fill=(20, 30, 40), width=max(2, size // 64))
        draw.ellipse([q, q, size - q, size - q], fill=((seed * 13 + 200) % 256, (seed * 61 + 20) % 256, (seed * 101) % 256))
    img.save(path, format="PNG")
    img.close()


def _snapshot_pyramid_bytes(style_dir: Path, ext: str = "jpg") -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for p in sorted(style_dir.rglob(f"*.{ext}")):
        snap[p.relative_to(style_dir).as_posix()] = p.read_bytes()
    return snap


def _bump_mtime(path: Path, delta_ns: int = 2_000_000_000) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + delta_ns))


class TestIncrementalStitch(unittest.TestCase):
    def _build_grid(
        self,
        cells_dir: Path,
        coords: list[tuple[int, int]],
        cell_px: int = 512,
    ) -> dict[tuple[int, int], Path]:
        cells_dir.mkdir(parents=True, exist_ok=True)
        out: dict[tuple[int, int], Path] = {}
        for idx, (tx, ty) in enumerate(coords):
            p = cells_dir / f"cell_{tx}_{ty}.png"
            _make_cell_png(p, cell_px, seed=idx + 1 + tx * 7 + ty * 13)
            out[(tx, ty)] = p
        return out

    def _assert_matches_full(self, cell_paths: dict[tuple[int, int], Path], inc_dir: Path, *, grid_n: int = 4, cell_px: int = 512, tile_px: int = 256, skip_empty: bool = True) -> None:
        ref_dir = inc_dir.parent / "_ref_full"
        _stream_leaflet_pyramid(
            cell_paths=cell_paths,
            style_dir=ref_dir,
            grid_n=grid_n,
            cell_px=cell_px,
            tile_px=tile_px,
            tile_format="jpg",
            jpeg_quality=88,
            bg_fill=BG_FILL,
            skip_empty=skip_empty,
            force_full=True,
        )
        inc_snap = _snapshot_pyramid_bytes(inc_dir)
        ref_snap = _snapshot_pyramid_bytes(ref_dir)
        self.assertEqual(set(inc_snap.keys()), set(ref_snap.keys()))
        for rel in sorted(ref_snap.keys()):
            self.assertEqual(inc_snap[rel], ref_snap[rel], f"Byte mismatch at tile {rel}")

    def test_modify_single_cell_matches_full_stitch_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = [(tx, ty) for ty in range(4) for tx in range(4)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            res0 = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res0["mode"], "full")
            self.assertEqual(res0["max_zoom"], 3)

            target = cell_paths[(2, 1)]
            _make_cell_png(target, 512, seed=999)
            _bump_mtime(target)

            res1 = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res1["mode"], "incremental")
            self.assertEqual(res1["dirty_cells"], 1)
            # 4 tiles at z3 + 1 at z2 + 1 at z1 + 1 at z0 = 7 updated tiles
            self.assertEqual(res1["tiles_written"], 7)
            self.assertEqual(res1["tiles_removed"], 0)
            self._assert_matches_full(cell_paths, style_dir)

    def test_add_and_remove_cells_prunes_empty_parents_and_matches_full(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Initial sparse grid with an isolated cell in bottom-right quadrant (3,3)
            coords = [(0, 0), (1, 0), (0, 1), (3, 3)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            # Remove (3,3) so z=2 (3,3) and z=1 (1,1) become completely empty
            del cell_paths[(3, 3)]
            # Add (2,0) in a different quadrant
            new_p = root / "cells" / "cell_2_0.png"
            _make_cell_png(new_p, 512, seed=555)
            cell_paths[(2, 0)] = new_p

            res = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res["mode"], "incremental")
            self.assertEqual(res["dirty_cells"], 2)
            self.assertFalse((style_dir / "2" / "3" / "3.jpg").exists())
            self.assertFalse((style_dir / "1" / "1" / "1.jpg").exists())
            self.assertTrue((style_dir / "3" / "4" / "0.jpg").exists())
            self._assert_matches_full(cell_paths, style_dir)

    def test_uniform_background_transition_removes_skipped_tiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = [(0, 0), (1, 0), (0, 1), (1, 1), (2, 2)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL, skip_empty=True)
            self.assertTrue((style_dir / "3" / "4" / "4.jpg").exists())

            _make_cell_png(cell_paths[(2, 2)], 512, seed=0, solid_bg=True)
            _bump_mtime(cell_paths[(2, 2)])

            res = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL, skip_empty=True)
            self.assertEqual(res["mode"], "incremental")
            self.assertEqual(res["skipped_tiles"], 4)
            self.assertFalse((style_dir / "3" / "4" / "4.jpg").exists())
            self.assertFalse((style_dir / "2" / "2" / "2.jpg").exists())
            self.assertFalse((style_dir / "1" / "1" / "1.jpg").exists())
            self._assert_matches_full(cell_paths, style_dir, skip_empty=True)

    def test_zero_dirty_cells_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = [(0, 0), (1, 0), (0, 1), (1, 1)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            res0 = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            res1 = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res1["mode"], "incremental")
            self.assertEqual(res1["dirty_cells"], 0)
            self.assertEqual(res1["tiles_written"], 0)
            self.assertEqual(res1["tiles_removed"], 0)
            self.assertEqual(res1["total_tiles"], res0["total_tiles"])

    def test_crash_recovery_reprocesses_pending_dirty_cells(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = [(tx, ty) for ty in range(4) for tx in range(4)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            manifest_path = style_dir / _STITCH_MANIFEST_NAME
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["in_progress"] = True
            manifest["pending_dirty_cells"] = ["1,2"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            # Simulate half-written/corrupted tile from interrupted run for cell (1,2) -> base x=2, y=4
            corrupt_tile = style_dir / "3" / "2" / "4.jpg"
            corrupt_tile.write_bytes(b"CORRUPT")

            res = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res["mode"], "incremental")
            self.assertEqual(res["dirty_cells"], 1)
            repaired_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertFalse(repaired_manifest["in_progress"])
            self.assertEqual(repaired_manifest["pending_dirty_cells"], [])
            self._assert_matches_full(cell_paths, style_dir)

    def test_config_mismatch_and_force_full_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = [(0, 0), (1, 0), (0, 1), (1, 1)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            manifest_path = style_dir / _STITCH_MANIFEST_NAME
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["jpeg_quality"] = 75
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            res_mismatch = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res_mismatch["mode"], "full")

            res_forced = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL, force_full=True)
            self.assertEqual(res_forced["mode"], "full")

    def test_seed_stitch_manifest_enables_incremental(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = [(tx, ty) for ty in range(4) for tx in range(4)]
            cell_paths = self._build_grid(root / "cells", coords, cell_px=512)
            style_dir = root / "style"

            _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            manifest_path = style_dir / _STITCH_MANIFEST_NAME
            manifest_path.unlink()

            seeded = seed_stitch_manifest(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(seeded["cells"], 16)
            self.assertTrue(manifest_path.is_file())

            target = cell_paths[(0, 3)]
            _make_cell_png(target, 512, seed=777)
            _bump_mtime(target)

            res = _stream_leaflet_pyramid(cell_paths, style_dir, grid_n=4, cell_px=512, tile_px=256, bg_fill=BG_FILL)
            self.assertEqual(res["mode"], "incremental")
            self.assertEqual(res["dirty_cells"], 1)
            self.assertEqual(res["tiles_written"], 7)
            self._assert_matches_full(cell_paths, style_dir)


if __name__ == "__main__":
    unittest.main()
