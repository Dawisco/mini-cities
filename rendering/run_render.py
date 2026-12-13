"""Stage B orchestrator: export scene JSON -> run headless Blender 5.3 -> verify PNGs."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import load_config, resolve_path
from rendering.geometry.export_scene import export_scene

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _verify_png(path: Path) -> tuple[bool, float]:
    if not path.exists():
        return False, 0.0
    with path.open("rb") as fh:
        header = fh.read(8)
    return header == PNG_MAGIC, round(path.stat().st_size / (1024 * 1024), 2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Tiny World Stage B Blender render runner")
    parser.add_argument("--config", required=True, help="Path to city YAML config")
    parser.add_argument("--style", default="normal")
    parser.add_argument("--res", default="1920x1440")
    parser.add_argument("--closeup-res", default="1600x1200")
    parser.add_argument("--closeup-scale", type=float, default=380.0)
    parser.add_argument("--prefix", default="")
    parser.add_argument("--skip-export", action="store_true")
    parser.add_argument("--no-depth", action="store_true")
    parser.add_argument("--save-blend", action="store_true")
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()

    cfg = load_config(args.config)
    project_id = cfg["project_id"]
    prefix = args.prefix or project_id

    scene_path = resolve_path(f"rendering/geometry/{project_id}_scene.json")
    if not args.skip_export or not scene_path.exists():
        t_exp0 = time.perf_counter()
        scene_path = export_scene(cfg)
        print(f"Scene JSON ready in {time.perf_counter() - t_exp0:.1f}s")

    out_dir = resolve_path("output/previews")
    depth_dir = resolve_path("output/tiles/_depth")
    log_path = out_dir / f"{prefix}_{args.style}_render_log.json"
    if log_path.exists():
        log_path.unlink()

    blender_script = resolve_path("rendering/blender/render_city.py")
    cmd = [
        "blender-launcher.exe",
        "--background",
        "--python",
        str(blender_script),
        "--",
        "--scene",
        str(scene_path),
        "--style",
        args.style,
        "--out-dir",
        str(out_dir),
        "--prefix",
        prefix,
        "--res",
        args.res,
        "--closeup-res",
        args.closeup_res,
        "--closeup-scale",
        str(args.closeup_scale),
        "--log-file",
        str(log_path),
    ]
    if not args.no_depth:
        cmd.extend(["--export-depth", "--depth-dir", str(depth_dir)])
    if args.save_blend:
        blend_path = resolve_path(f"rendering/blender/{project_id}_{args.style}.blend")
        cmd.extend(["--save-blend", str(blend_path)])

    print(f"Launching Blender 5.3.1 ({args.style} style)...")
    t0 = time.perf_counter()
    subprocess.run(cmd, check=True)

    deadline = time.perf_counter() + args.timeout
    while not log_path.exists():
        if time.perf_counter() > deadline:
            raise TimeoutError(f"Timed out waiting for Blender log: {log_path}")
        time.sleep(1.0)

    result = json.loads(log_path.read_text(encoding="utf-8"))
    if result.get("status") != "ok":
        raise RuntimeError(f"Blender render failed:\n{result.get('traceback') or result.get('error')}")

    wall_s = time.perf_counter() - t0
    print(f"\n=== Blender Render Complete ({result['blender_version']}, {result['engine']}) ===")
    print(f"Counts: buildings={result['counts']['buildings']}, parts={result['counts']['building_parts']}, trees={result['counts']['trees']}")
    print(f"Timings: full={result['timings_s']['render_full']}s | closeup={result['timings_s']['render_closeup']}s | depth={result['timings_s']['render_depth']}s | wall={wall_s:.1f}s")

    for label, p_str in result["outputs"].items():
        if not p_str:
            continue
        p = Path(p_str)
        ok, mb = _verify_png(p)
        if not ok:
            raise RuntimeError(f"Output PNG verification failed for {label}: {p}")
        print(f"  [PNG OK {mb} MB] {label}: {p}")


if __name__ == "__main__":
    main()
