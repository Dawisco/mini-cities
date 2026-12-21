"""Shared string normalization and line densification helpers."""

from __future__ import annotations

import numpy as np
from shapely.geometry import LineString

_NULL_PLACEHOLDERS = frozenset({"nan", "none", "null", "n/a", "<na>"})


def clean_str(val) -> str | None:
    """Return stripped string or None when value is null/NaN/empty placeholder."""
    if val is None:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    s = str(val).strip()
    if not s or s.lower() in _NULL_PLACEHOLDERS:
        return None
    return s


def densify_line(line: LineString, step_m: float = 15.0) -> list[tuple[float, float]]:
    """Sample vertices along a LineString at most step_m apart so ribbons hug terrain."""
    length = line.length
    if length <= step_m or length == 0.0:
        return [(float(x), float(y)) for x, y in line.coords]
    n_steps = max(2, int(np.ceil(length / step_m)) + 1)
    dists = np.linspace(0.0, length, n_steps)
    return [(float(pt.x), float(pt.y)) for pt in (line.interpolate(d) for d in dists)]


def densify_line_arrays(line: LineString, step_m: float = 15.0) -> tuple[np.ndarray, np.ndarray]:
    """Sample a LineString at most step_m apart and return (xs, ys) float arrays."""
    arr = np.asarray(densify_line(line, step_m=step_m), dtype=float)
    return arr[:, 0], arr[:, 1]
