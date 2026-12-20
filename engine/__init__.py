"""Mini Cities reusable geographic engine."""

from pathlib import Path
from pyproj import Geod
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
_WGS84_GEOD = Geod(ellps="WGS84")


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
    """Resolve a project path relative to the Mini Cities repository root."""
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (REPO_ROOT / p)


def compute_bboxes(cfg: dict) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    """Return (core_bbox, buffered_bbox) as (west, south, east, north) tuples."""
    b = cfg["bbox"]
    core = (float(b["west"]), float(b["south"]), float(b["east"]), float(b["north"]))
    if "buffer_m" in b and b["buffer_m"] is not None:
        buf_m = float(b["buffer_m"])
        if buf_m <= 0.0:
            return core, core
        mid_lon = (core[0] + core[2]) * 0.5
        mid_lat = (core[1] + core[3]) * 0.5
        lon_e, _, _ = _WGS84_GEOD.fwd(mid_lon, mid_lat, 90.0, buf_m)
        _, lat_n, _ = _WGS84_GEOD.fwd(mid_lon, mid_lat, 0.0, buf_m)
        dlon = abs(lon_e - mid_lon)
        dlat = abs(lat_n - mid_lat)
        buffered = (core[0] - dlon, core[1] - dlat, core[2] + dlon, core[3] + dlat)
        return core, buffered

    buf = float(b.get("buffer_deg", 0.0))
    buffered = (core[0] - buf, core[1] - buf, core[2] + buf, core[3] + buf)
    return core, buffered
