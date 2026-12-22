"""Generate social preview card (og-preview.jpg) and PNG favicons from rendered tiles."""

from __future__ import annotations

from pathlib import Path
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
TILES_Z7_DIR = REPO_ROOT / "output" / "tiles" / "atlanta" / "ligne_claire" / "7"
WEB_DIR = REPO_ROOT / "web"

FULL_CANVAS_PX = 131072
Z7_SCALE = 4  # 131072 / (2^7 * 256) = 131072 / 32768 = 4
TILE_PX = 256


def stitch_crop_z7(px0: int, py0: int, px1: int, py1: int) -> Image.Image:
    """Stitch z=7 tiles covering full-canvas pixel box [px0, py0, px1, py1)."""
    x0 = px0 // Z7_SCALE
    y0 = py0 // Z7_SCALE
    x1 = px1 // Z7_SCALE
    y1 = py1 // Z7_SCALE

    tx0 = x0 // TILE_PX
    ty0 = y0 // TILE_PX
    tx1 = (x1 - 1) // TILE_PX
    ty1 = (y1 - 1) // TILE_PX

    mosaic_w = (tx1 - tx0 + 1) * TILE_PX
    mosaic_h = (ty1 - ty0 + 1) * TILE_PX
    mosaic = Image.new("RGB", (mosaic_w, mosaic_h), (23, 30, 42))

    missing: list[str] = []
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            tile_path = TILES_Z7_DIR / str(tx) / f"{ty}.jpg"
            if not tile_path.exists():
                missing.append(str(tile_path))
                continue
            with Image.open(tile_path) as tile:
                mosaic.paste(tile.convert("RGB"), ((tx - tx0) * TILE_PX, (ty - ty0) * TILE_PX))

    if missing:
        raise FileNotFoundError(
            f"Missing {len(missing)} z=7 tile(s) for crop box; first missing: {missing[0]}"
        )

    left = x0 - tx0 * TILE_PX
    top = y0 - ty0 * TILE_PX
    right = x1 - tx0 * TILE_PX
    bottom = y1 - ty0 * TILE_PX
    return mosaic.crop((left, top, right, bottom))


def main() -> None:
    WEB_DIR.mkdir(parents=True, exist_ok=True)

    # Hero social card: Downtown Atlanta framing Mercedes-Benz Stadium,
    # Centennial Olympic Park, SkyView, Aquarium, Peachtree skyline & Capitol dome.
    og_cx, og_cy = 62100, 78050
    og_w, og_h = 11200, 5880  # exact 1200:630 aspect ratio
    og_crop = stitch_crop_z7(
        og_cx - og_w // 2,
        og_cy - og_h // 2,
        og_cx + og_w // 2,
        og_cy + og_h // 2,
    )
    og_img = og_crop.resize((1200, 630), Image.Resampling.LANCZOS)
    og_path = WEB_DIR / "og-preview.jpg"
    og_img.save(og_path, format="JPEG", quality=88, optimize=True, progressive=True)

    # Square icons centered on Centennial Olympic Park & Downtown skyline.
    icon_crop = stitch_crop_z7(60200, 75600, 63800, 79200)
    favicon_path = WEB_DIR / "favicon.png"
    icon_crop.resize((64, 64), Image.Resampling.LANCZOS).save(
        favicon_path, format="PNG", optimize=True
    )
    apple_icon_path = WEB_DIR / "apple-touch-icon.png"
    icon_crop.resize((180, 180), Image.Resampling.LANCZOS).save(
        apple_icon_path, format="PNG", optimize=True
    )

    print(f"Wrote {og_path} ({og_img.size[0]}x{og_img.size[1]}, {og_path.stat().st_size / 1024:.1f} KB)")
    print(f"Wrote {favicon_path} (64x64, {favicon_path.stat().st_size / 1024:.1f} KB)")
    print(f"Wrote {apple_icon_path} (180x180, {apple_icon_path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
