"""Invoke Blender 5.3.1 to render 16-angle vehicle sprites and stitch web/sprites/vehicles_sheet.png."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import resolve_path


def build_vehicle_sprites(
    style: str = "ligne_claire",
    cell_px: int = 48,
    angles: int = 16,
    ortho_scale: float = 17.5,
    samples: int = 16,
    timeout_s: int = 300,
) -> Path:
    """Render vehicle angles in Blender and stitch them into web/sprites/vehicles_sheet.png."""
    sprites_dir = resolve_path("web/sprites")
    sprites_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = sprites_dir / "_tmp_frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)

    log_path = frames_dir / "sprite_render_log.json"
    blender_script = resolve_path("rendering/blender/render_vehicle_sprites.py")
    cmd = [
        "blender-launcher.exe",
        "--background",
        "--python",
        str(blender_script),
        "--",
        "--style",
        style,
        "--frames-dir",
        str(frames_dir),
        "--cell-px",
        str(cell_px),
        "--angles",
        str(angles),
        "--ortho-scale",
        str(ortho_scale),
        "--samples",
        str(samples),
        "--log-file",
        str(log_path),
    ]
    print(f"Rendering {angles}-angle vehicle sprite sheet ({cell_px}px cells)...", flush=True)
    subprocess.run(cmd, check=True)
    deadline = time.perf_counter() + timeout_s
    while not log_path.exists():
        if time.perf_counter() > deadline:
            raise TimeoutError(f"Timed out waiting for sprite render log: {log_path}")
        time.sleep(0.5)

    res = json.loads(log_path.read_text(encoding="utf-8"))
    if res.get("status") != "ok":
        raise RuntimeError(f"Sprite render failed:\n{res.get('traceback') or res.get('error')}")

    rows = int(res["rows"])
    cols = int(res["cols"])
    sheet = Image.new("RGBA", (cols * cell_px, rows * cell_px), (0, 0, 0, 0))
    for sp in res["types"]:
        r = int(sp["row"])
        for k in range(cols):
            fpath = frames_dir / f"r{r:02d}_c{k:02d}.png"
            with Image.open(fpath) as cell_img:
                sheet.paste(cell_img.convert("RGBA"), (k * cell_px, r * cell_px))

    sheet_path = sprites_dir / "vehicles_sheet.png"
    sheet.save(sheet_path, format="PNG")

    meta = {
        "sheet": "sprites/vehicles_sheet.png",
        "cell_px": cell_px,
        "cols": cols,
        "rows": rows,
        "ortho_scale_m": ortho_scale,
        "px_per_m_sprite": round(cell_px / ortho_scale, 6),
        "angle_zero_world_rad": 0.0,
        "angle_step_rad": round((2.0 * math.pi) / cols, 8),
        "types": res["types"],
    }
    meta_path = sprites_dir / "vehicles_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    shutil.rmtree(frames_dir, ignore_errors=True)
    print(f"[SPRITES OK] {sheet_path} ({sheet.width}x{sheet.height}, {rows}x{cols} cells) in {res['elapsed_s']}s")
    return sheet_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Ligne-Claire 16-angle vehicle sprite sheet")
    parser.add_argument("--style", default="ligne_claire")
    parser.add_argument("--cell-px", type=int, default=48)
    parser.add_argument("--angles", type=int, default=16)
    parser.add_argument("--ortho-scale", type=float, default=17.5)
    parser.add_argument("--samples", type=int, default=16)
    args = parser.parse_args()
    build_vehicle_sprites(
        style=args.style,
        cell_px=args.cell_px,
        angles=args.angles,
        ortho_scale=args.ortho_scale,
        samples=args.samples,
    )


if __name__ == "__main__":
    main()
