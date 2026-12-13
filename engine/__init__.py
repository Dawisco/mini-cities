"""Tiny World reusable geographic engine."""

from pathlib import Path
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_config(config_path: str | Path) -> dict:
    """Load a city/pilot YAML configuration file."""
    path = Path(config_path)
    if not path.is_absolute():
        path = REPO_ROOT / path
    with path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    cfg["_config_path"] = str(path)
    return cfg


def resolve_path(rel_or_abs: str | Path) -> Path:
    """Resolve a project path relative to the Tiny World repository root."""
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (REPO_ROOT / p)


def compute_bboxes(cfg: dict) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    """Return (core_bbox, buffered_bbox) as (west, south, east, north) tuples."""
    b = cfg["bbox"]
    buf = float(b.get("buffer_deg", 0.0))
    core = (float(b["west"]), float(b["south"]), float(b["east"]), float(b["north"]))
    buffered = (core[0] - buf, core[1] - buf, core[2] + buf, core[3] + buf)
    return core, buffered
