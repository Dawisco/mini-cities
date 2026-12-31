"""Stdlib-only live transit, aircraft, and weather feed proxy for Mini Cities.

Designed with a clean JSON contract and zero third-party dependencies so it can
run inside web/serve_local.py locally and mirror a Cloudflare Worker in prod.
"""

from __future__ import annotations

import json
import math
import os
import re
import struct
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote
from urllib.request import Request, urlopen

_REPO_ROOT = Path(__file__).resolve().parents[1]
_WEB_ROOT = Path(__file__).resolve().parent
_TILES_ROOT = (_REPO_ROOT / "output" / "tiles").resolve()
_CITY_MANIFEST_PATH = _REPO_ROOT / "worker" / "cities_manifest.json"
_DEFAULT_TILES_ORIGIN = "https://tiles.minicities.net"
_DEFAULT_NWS_UA = "MiniCitiesMap/1.0 (https://minicities.net; dawisco@proton.me)"


def _load_cities_manifest() -> tuple[str, dict[str, dict[str, Any]]]:
    """Load unified city config from worker/cities_manifest.json (synced from projects/cities.yaml)."""
    raw = json.loads(_CITY_MANIFEST_PATH.read_text(encoding="utf-8"))
    tiles_origin = str(raw.get("tilesOrigin") or _DEFAULT_TILES_ORIGIN).strip().rstrip("/")
    default_ua = str(raw.get("nwsUserAgent") or _DEFAULT_NWS_UA).strip()
    cities: dict[str, dict[str, Any]] = {}
    for cid, entry in (raw.get("cities") or {}).items():
        if not isinstance(entry, dict):
            continue
        center_raw = entry.get("center") or (0.0, 0.0)
        bbox_raw = entry.get("bbox") or (0.0, 0.0, 0.0, 0.0)
        t_raw = entry.get("transit")
        transit_cfg: dict[str, Any] | None = None
        if isinstance(t_raw, dict) and t_raw.get("vehiclesUrl"):
            rail_raw = t_raw.get("rail")
            rail_cfg: dict[str, Any] | None = None
            if isinstance(rail_raw, dict) and rail_raw.get("url"):
                gps_box_raw = rail_raw.get("gpsBox")
                rail_cfg = {
                    "url": str(rail_raw["url"]).strip(),
                    "api_key_env": str(rail_raw.get("apiKeyEnv") or "").strip(),
                    "gps_box": tuple(float(x) for x in gps_box_raw) if isinstance(gps_box_raw, list) and len(gps_box_raw) == 4 else None,
                }
            transit_cfg = {
                "provider": str(t_raw.get("provider") or "gtfs-rt").strip(),
                "source_label": str(t_raw.get("sourceLabel") or "GTFS-RT").strip(),
                "static_path": str(t_raw.get("staticPath") or f"{cid}/transit_static.json").strip().lstrip("/"),
                "vehicles_url": str(t_raw["vehiclesUrl"]).strip(),
                "trip_updates_url": str(t_raw.get("tripUpdatesUrl") or "").strip() or None,
                "rail": rail_cfg,
            }
        cities[str(cid)] = {
            "center": (float(center_raw[0]), float(center_raw[1])),
            "bbox": (float(bbox_raw[0]), float(bbox_raw[1]), float(bbox_raw[2]), float(bbox_raw[3])),
            "default_aircraft_radius_nm": int(entry.get("defaultAircraftRadiusNm") or 15),
            "transit": transit_cfg,
            "nws_user_agent": default_ua,
        }
    return tiles_origin, cities


TILES_ORIGIN, CITIES = _load_cities_manifest()

TRANSIT_TTL_S = 15.0
TRANSIT_MAX_STALE_S = 300.0
TRANSIT_STATIC_TTL_S = 3600.0
TRANSIT_STATIC_MAX_STALE_S = 86400.0 * 7
RAIL_TTL_S = 10.0
AIRCRAFT_TTL_S = 30.0
AIRCRAFT_UNAVAILABLE_TTL_S = 120.0
AIRCRAFT_MAX_STALE_S = 600.0
WEATHER_TTL_S = 300.0
WEATHER_MAX_STALE_S = 3600.0
NWS_POINTS_TTL_S = 86400.0
MAX_CACHE_ENTRIES = 64
MAX_KEY_LOCKS = 128


@dataclass
class _CacheEntry:
    fetched_at: float
    payload: dict[str, Any]


_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[str, _CacheEntry] = OrderedDict()
_KEY_LOCKS: dict[str, threading.Lock] = {}
_ENV_LOCK = threading.Lock()
_ENV_FILE_CACHE: dict[str, str] | None = None
_TRANSIT_JSON_LOCK = threading.Lock()
_TRANSIT_JSON_CACHE: dict[str, tuple[int, dict[str, Any]]] = {}
_ENV_CANDIDATES = (
    Path(__file__).resolve().parents[1] / ".env",
    Path(__file__).resolve().parents[1] / ".env.local",
    Path(__file__).resolve().parent / ".env",
    Path(__file__).resolve().parent / ".env.local",
)


def _sanitize_error_text(text: str) -> str:
    """Redact URL query strings and secret key=value tokens from error messages."""
    cleaned = re.sub(r"(https?://[^\s?]+)\?[^\s\"'<>]+", r"\1?[redacted]", str(text or ""))
    cleaned = re.sub(
        r"(?i)(api[_-]?key|token|secret|password)\s*=\s*[^\s&\"',;]+",
        r"\1=[redacted]",
        cleaned,
    )
    return cleaned


def _log_proxy_error(context: str, exc: BaseException) -> None:
    msg = _sanitize_error_text(str(exc))
    print(f"[live_feeds] {context}: {type(exc).__name__}: {msg}", file=sys.stderr, flush=True)


def _load_env_file_cache() -> dict[str, str]:
    global _ENV_FILE_CACHE
    with _ENV_LOCK:
        if _ENV_FILE_CACHE is not None:
            return _ENV_FILE_CACHE
        loaded: dict[str, str] = {}
        key_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
        export_re = re.compile(r"^export\s+")
        for env_path in _ENV_CANDIDATES:
            if not env_path.is_file():
                continue
            try:
                for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    line = export_re.sub("", line, count=1)
                    k, v = line.split("=", 1)
                    k_clean = k.strip()
                    if not key_re.match(k_clean):
                        continue
                    raw_val = v.strip()
                    if not raw_val:
                        continue
                    if raw_val[0] in ('"', "'"):
                        quote = raw_val[0]
                        if quote == '"':
                            chars: list[str] = []
                            i = 1
                            closed = False
                            while i < len(raw_val):
                                ch = raw_val[i]
                                if ch == "\\" and i + 1 < len(raw_val) and raw_val[i + 1] in ('"', "\\"):
                                    chars.append(raw_val[i + 1])
                                    i += 2
                                    continue
                                if ch == quote:
                                    closed = True
                                    break
                                chars.append(ch)
                                i += 1
                            v_clean = "".join(chars) if closed else raw_val[1:].strip()
                        else:
                            end_idx = raw_val.find("'", 1)
                            v_clean = raw_val[1:end_idx] if end_idx != -1 else raw_val[1:].strip()
                    else:
                        if raw_val.startswith("#"):
                            continue
                        v_clean = re.split(r"\s+#", raw_val, maxsplit=1)[0].strip()
                    if k_clean and v_clean and k_clean not in loaded:
                        loaded[k_clean] = v_clean
            except Exception:
                continue
        _ENV_FILE_CACHE = loaded
        return _ENV_FILE_CACHE


def _get_env_secret(key: str) -> str:
    """Read secret from environment or cached gitignored local .env file."""
    val = os.environ.get(key, "").strip()
    if val:
        return val
    return _load_env_file_cache().get(key, "")


def _load_transit_static(city_id: str, transit_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Load unified transit_static.json from local output/tiles/ (mtime-cached), falling back to R2."""
    if not transit_cfg:
        return {}
    static_path = str(transit_cfg.get("static_path") or f"{city_id}/transit_static.json").strip().lstrip("/")
    full_path = (_TILES_ROOT / static_path).resolve()
    try:
        full_path.relative_to(_TILES_ROOT)
    except ValueError:
        return {}

    if full_path.is_file():
        try:
            mtime_ns = full_path.stat().st_mtime_ns
            cache_key = str(full_path)
            with _TRANSIT_JSON_LOCK:
                cached = _TRANSIT_JSON_CACHE.get(cache_key)
                if cached is not None and cached[0] == mtime_ns:
                    return cached[1]
            loaded = json.loads(full_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                with _TRANSIT_JSON_LOCK:
                    _TRANSIT_JSON_CACHE[cache_key] = (mtime_ns, loaded)
                return loaded
        except Exception as exc:
            _log_proxy_error(f"transit_static.disk({city_id})", exc)
            return {}

    url = f"{TILES_ORIGIN}/{static_path}"
    try:
        data, _, _, _, _ = _cached_fetch(
            f"transit_static:{city_id}",
            TRANSIT_STATIC_TTL_S,
            TRANSIT_STATIC_MAX_STALE_S,
            lambda: _http_get_json(url, headers={"User-Agent": _DEFAULT_NWS_UA, "Accept": "application/json"}, timeout_s=8.0),
        )
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        _log_proxy_error(f"transit_static.r2({city_id})", exc)
        return {}


def _prune_cache_locked() -> None:
    """Enforce bounded LRU size on _CACHE and prune idle _KEY_LOCKS."""
    while len(_CACHE) > MAX_CACHE_ENTRIES:
        _CACHE.popitem(last=False)
    if len(_KEY_LOCKS) > MAX_KEY_LOCKS:
        stale_keys = [
            k for k, lk in _KEY_LOCKS.items()
            if k not in _CACHE and not lk.locked()
        ]
        for k in stale_keys:
            _KEY_LOCKS.pop(k, None)
            if len(_KEY_LOCKS) <= MAX_KEY_LOCKS:
                break


def _cached_fetch(
    cache_key: str,
    ttl_s: float,
    max_stale_s: float,
    fetcher: Callable[[], dict[str, Any]],
) -> tuple[dict[str, Any], bool, bool, float, str | None]:
    """Return (payload, cached, stale, fetched_at, warning) with single-flight + stale fallback."""
    now = time.time()
    with _CACHE_LOCK:
        entry = _CACHE.get(cache_key)
        if entry is not None and (now - entry.fetched_at) < ttl_s:
            _CACHE.move_to_end(cache_key)
            return dict(entry.payload), True, False, entry.fetched_at, None
        key_lock = _KEY_LOCKS.setdefault(cache_key, threading.Lock())

    with key_lock:
        now = time.time()
        with _CACHE_LOCK:
            entry = _CACHE.get(cache_key)
            if entry is not None and (now - entry.fetched_at) < ttl_s:
                _CACHE.move_to_end(cache_key)
                return dict(entry.payload), True, False, entry.fetched_at, None

        try:
            fresh = fetcher()
            fetched_at = time.time()
            with _CACHE_LOCK:
                _CACHE[cache_key] = _CacheEntry(fetched_at=fetched_at, payload=dict(fresh))
                _CACHE.move_to_end(cache_key)
                _prune_cache_locked()
            return dict(fresh), False, False, fetched_at, None
        except Exception as exc:
            _log_proxy_error(f"cached_fetch({cache_key})", exc)
            err_now = time.time()
            with _CACHE_LOCK:
                entry = _CACHE.get(cache_key)
                if entry is not None and (err_now - entry.fetched_at) <= max_stale_s:
                    return (
                        dict(entry.payload),
                        True,
                        True,
                        entry.fetched_at,
                        "Upstream feed temporarily unavailable; showing cached data",
                    )
            raise


def _http_get_bytes(url: str, headers: dict[str, str] | None = None, timeout_s: float = 8.0) -> bytes:
    req = Request(url, headers=headers or {}, method="GET")
    with urlopen(req, timeout=timeout_s) as resp:
        return resp.read()


def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout_s: float = 8.0) -> Any:
    raw = _http_get_bytes(url, headers=headers, timeout_s=timeout_s)
    return json.loads(raw.decode("utf-8"))


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 70:
            raise ValueError("Malformed protobuf varint")
    raise ValueError("Truncated protobuf varint")


def _iter_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Decode protobuf wire fields into (field_number, wire_type, value)."""
    pos = 0
    n = len(buf)
    fields: list[tuple[int, int, Any]] = []
    while pos < n:
        tag, pos = _read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _read_varint(buf, pos)
            fields.append((field_num, wire_type, val))
        elif wire_type == 1:
            if pos + 8 > n:
                raise ValueError("Truncated 64-bit protobuf field")
            fields.append((field_num, wire_type, buf[pos : pos + 8]))
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(buf, pos)
            if pos + length > n:
                raise ValueError("Truncated length-delimited protobuf field")
            fields.append((field_num, wire_type, buf[pos : pos + length]))
            pos += length
        elif wire_type == 5:
            if pos + 4 > n:
                raise ValueError("Truncated 32-bit protobuf field")
            fields.append((field_num, wire_type, buf[pos : pos + 4]))
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type {wire_type}")
    return fields


def _decode_utf8(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").strip()


def _decode_f32(raw: bytes) -> float | None:
    if len(raw) != 4:
        return None
    val = struct.unpack("<f", raw)[0]
    return val if math.isfinite(val) else None


def _decode_i32(val: int) -> int:
    val32 = val & 0xFFFFFFFF
    return val32 - 0x100000000 if val32 >= 0x80000000 else val32


def _decode_gtfs_rt_trip_updates(raw_bytes: bytes) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Parse GTFS-RT TripUpdates protobuf into (by_trip_id, by_vehicle_id) dicts."""
    by_trip: dict[str, dict[str, Any]] = {}
    by_vehicle: dict[str, dict[str, Any]] = {}
    now_ts = int(time.time())

    for fn, wt, val in _iter_fields(raw_bytes):
        if fn != 2 or wt != 2:
            continue
        tu_bytes: bytes | None = None
        for e_fn, e_wt, e_val in _iter_fields(val):
            if e_fn == 3 and e_wt == 2:
                tu_bytes = e_val
        if tu_bytes is None:
            continue

        trip_id = ""
        vehicle_id = ""
        trip_delay: int | None = None
        stop_updates: list[tuple[int | None, str, int | None, int | None]] = []

        for t_fn, t_wt, t_val in _iter_fields(tu_bytes):
            if t_fn == 1 and t_wt == 2:
                for td_fn, td_wt, td_val in _iter_fields(t_val):
                    if td_fn == 1 and td_wt == 2:
                        trip_id = _decode_utf8(td_val)
            elif t_fn == 2 and t_wt == 2:
                stop_seq: int | None = None
                stop_id = ""
                ev_delay: int | None = None
                ev_time: int | None = None
                for st_fn, st_wt, st_val in _iter_fields(t_val):
                    if st_fn == 1 and st_wt == 0:
                        stop_seq = int(st_val)
                    elif st_fn == 4 and st_wt == 2:
                        stop_id = _decode_utf8(st_val)
                    elif st_fn in (2, 3) and st_wt == 2:
                        d_tmp: int | None = None
                        t_tmp: int | None = None
                        for ev_fn, ev_wt, ev_val in _iter_fields(st_val):
                            if ev_fn == 1 and ev_wt == 0:
                                d_tmp = _decode_i32(int(ev_val))
                            elif ev_fn == 2 and ev_wt == 0:
                                t_tmp = int(ev_val)
                        if ev_delay is None and d_tmp is not None:
                            ev_delay = d_tmp
                        if ev_time is None and t_tmp is not None:
                            ev_time = t_tmp
                if stop_id or ev_delay is not None or ev_time is not None:
                    stop_updates.append((stop_seq, stop_id, ev_delay, ev_time))
            elif t_fn == 3 and t_wt == 2:
                for v_fn, v_wt, v_val in _iter_fields(t_val):
                    if v_fn == 1 and v_wt == 2:
                        vehicle_id = _decode_utf8(v_val)
            elif t_fn == 5 and t_wt == 0:
                trip_delay = _decode_i32(int(t_val))

        next_stop_id = ""
        next_stop_time: int | None = None
        next_delay: int | None = trip_delay

        # Prefer first upcoming stop (arrival/departure >= now - 30s)
        chosen: tuple[int | None, str, int | None, int | None] | None = None
        for su in stop_updates:
            if su[3] is not None and su[3] >= now_ts - 30:
                chosen = su
                break
        if chosen is None and stop_updates:
            chosen = stop_updates[0]

        if chosen is not None:
            next_stop_id = chosen[1]
            if next_delay is None and chosen[2] is not None:
                next_delay = chosen[2]
            next_stop_time = chosen[3]

        # Clamp absurd sensor outliers (> 3 hours)
        if next_delay is not None and abs(next_delay) > 10800:
            next_delay = None

        rec = {
            "delay_sec": next_delay,
            "next_stop_id": next_stop_id or None,
            "next_stop_time": next_stop_time,
        }
        if trip_id:
            by_trip[trip_id] = rec
        if vehicle_id:
            by_vehicle[vehicle_id] = rec

    return by_trip, by_vehicle


def _format_schedule_status(delay_sec: int | None) -> str | None:
    if delay_sec is None:
        return None
    if -60 <= delay_sec <= 90:
        return "On time"
    mins = max(1, round(abs(delay_sec) / 60.0))
    return f"+{mins} min late" if delay_sec > 0 else f"{mins} min early"


def _decode_gtfs_rt_vehicles(raw_bytes: bytes) -> tuple[int | None, list[dict[str, Any]]]:
    """Parse GTFS-RT FeedMessage protobuf bytes into normalized vehicle dicts."""
    feed_ts: int | None = None
    vehicles: list[dict[str, Any]] = []

    for fn, wt, val in _iter_fields(raw_bytes):
        if fn == 1 and wt == 2:
            for h_fn, h_wt, h_val in _iter_fields(val):
                if h_fn == 3 and h_wt == 0:
                    feed_ts = int(h_val)
        elif fn == 2 and wt == 2:
            entity_id = ""
            vp_bytes: bytes | None = None
            for e_fn, e_wt, e_val in _iter_fields(val):
                if e_fn == 1 and e_wt == 2:
                    entity_id = _decode_utf8(e_val)
                elif e_fn == 4 and e_wt == 2:
                    vp_bytes = e_val
            if vp_bytes is None:
                continue

            trip_id = ""
            route_id = ""
            direction_id: int | None = None
            lat: float | None = None
            lon: float | None = None
            bearing_deg: float | None = None
            speed_mps: float | None = None
            vp_ts: int | None = None
            vehicle_id = ""
            label = ""
            occupancy_status: int | None = None

            for v_fn, v_wt, v_val in _iter_fields(vp_bytes):
                if v_fn == 1 and v_wt == 2:
                    for t_fn, t_wt, t_val in _iter_fields(v_val):
                        if t_fn == 1 and t_wt == 2:
                            trip_id = _decode_utf8(t_val)
                        elif t_fn == 5 and t_wt == 2:
                            route_id = _decode_utf8(t_val)
                        elif t_fn == 6 and t_wt == 0:
                            direction_id = int(t_val)
                elif v_fn == 2 and v_wt == 2:
                    for p_fn, p_wt, p_val in _iter_fields(v_val):
                        if p_fn == 1 and p_wt == 5:
                            lat = _decode_f32(p_val)
                        elif p_fn == 2 and p_wt == 5:
                            lon = _decode_f32(p_val)
                        elif p_fn == 3 and p_wt == 5:
                            bearing_deg = _decode_f32(p_val)
                        elif p_fn == 5 and p_wt == 5:
                            speed_mps = _decode_f32(p_val)
                elif v_fn == 5 and v_wt == 0:
                    vp_ts = int(v_val)
                elif v_fn == 8 and v_wt == 2:
                    for d_fn, d_wt, d_val in _iter_fields(v_val):
                        if d_fn == 1 and d_wt == 2:
                            vehicle_id = _decode_utf8(d_val)
                        elif d_fn == 2 and d_wt == 2:
                            label = _decode_utf8(d_val)
                elif v_fn == 9 and v_wt == 0:
                    occupancy_status = int(v_val)

            if lat is None or lon is None:
                continue
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                continue

            mode_hint = f"{route_id} {label}".lower()
            mode = "streetcar" if "streetcar" in mode_hint else "bus"

            vehicles.append(
                {
                    "id": entity_id or vehicle_id or trip_id,
                    "vehicle_id": vehicle_id,
                    "label": label or vehicle_id,
                    "route_id": route_id,
                    "trip_id": trip_id,
                    "direction_id": direction_id,
                    "mode": mode,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "bearing_deg": round(bearing_deg, 1) if bearing_deg is not None else None,
                    "speed_mps": round(speed_mps, 2) if speed_mps is not None else None,
                    "timestamp": vp_ts or feed_ts,
                    "occupancy_status": occupancy_status,
                }
            )

    return feed_ts, vehicles


def _fetch_marta_rail(rail_url: str, api_key: str) -> list[dict[str, Any]]:
    sep = "&" if "?" in rail_url else "?"
    url = f"{rail_url}{sep}apiKey={quote(api_key)}"
    data = _http_get_json(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json",
        },
        timeout_s=6.0,
    )
    if not isinstance(data, list):
        return []
    arrivals: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        arrivals.append(
            {
                "train_id": str(row.get("TRAIN_ID") or "").strip(),
                "is_realtime": str(row.get("IS_REALTIME") or "").strip().lower(),
                "line": str(row.get("LINE") or "").strip(),
                "direction": str(row.get("DIRECTION") or "").strip(),
                "station": str(row.get("STATION") or "").strip(),
                "destination": str(row.get("DESTINATION") or "").strip(),
                "waiting_time": str(row.get("WAITING_TIME") or "").strip(),
                "waiting_seconds_raw": str(row.get("WAITING_SECONDS") or "").strip(),
                "delay_raw": str(row.get("DELAY") or "").strip(),
                "lat_raw": str(row.get("LATITUDE") or "").strip(),
                "lon_raw": str(row.get("LONGITUDE") or "").strip(),
                "next_arr": str(row.get("NEXT_ARR") or "").strip(),
                "event_time": str(row.get("EVENT_TIME") or "").strip(),
            }
        )
    return arrivals


def _parse_rail_delay_seconds(delay_raw: str) -> int | None:
    txt = (delay_raw or "").strip().upper()
    if not txt:
        return None
    m = re.fullmatch(r"(-?)T(-?\d+)S", txt)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        return sign * int(m.group(2))
    try:
        return int(txt)
    except ValueError:
        return None


def _parse_waiting_seconds(waiting_time: str, waiting_seconds_raw: str = "") -> int:
    if waiting_seconds_raw:
        try:
            return max(0, int(float(waiting_seconds_raw)))
        except ValueError:
            pass
    txt = (waiting_time or "").strip().lower()
    if not txt or "arriving" in txt or "boarding" in txt:
        return 0
    m = re.search(r"(\d+)", txt)
    if not m:
        return 90
    val = int(m.group(1))
    if "sec" in txt:
        return val
    if "min" in txt or val <= 30:
        return val * 60
    return val


def _compass_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = lat2 - lat1
    dlon = (lon2 - lon1) * math.cos(math.radians(0.5 * (lat1 + lat2)))
    if abs(dlat) < 1e-9 and abs(dlon) < 1e-9:
        return 0.0
    ang = math.degrees(math.atan2(dlon, dlat))
    return (ang + 360.0) % 360.0


def _poly_cum_lengths_m(poly: list[list[float]]) -> list[float]:
    cum = [0.0]
    for i in range(1, len(poly)):
        lat1, lon1 = poly[i - 1]
        lat2, lon2 = poly[i]
        cos_lat = math.cos(math.radians(0.5 * (lat1 + lat2)))
        dy = (lat2 - lat1) * 111320.0
        dx = (lon2 - lon1) * 111320.0 * cos_lat
        cum.append(cum[-1] + math.hypot(dx, dy))
    return cum


def _project_point_to_poly_s(poly: list[list[float]], cum: list[float], lat: float, lon: float) -> float:
    cos_lat = math.cos(math.radians(lat))
    best_d2 = float("inf")
    best_s = 0.0
    for i in range(len(poly) - 1):
        ax, ay = poly[i][1] * cos_lat, poly[i][0]
        bx, by = poly[i + 1][1] * cos_lat, poly[i + 1][0]
        px, py = lon * cos_lat, lat
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 <= 1e-18 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
        cx, cy = ax + t * dx, ay + t * dy
        d2 = (px - cx) ** 2 + (py - cy) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_s = cum[i] + t * (cum[i + 1] - cum[i])
    return best_s


def _sample_poly_at_s(poly: list[list[float]], cum: list[float], s: float, reverse_tangent: bool) -> tuple[float, float, float]:
    total = cum[-1]
    s_clamped = max(0.0, min(total, s))
    seg_idx = 0
    for i in range(len(cum) - 1):
        if s_clamped <= cum[i + 1] or i == len(cum) - 2:
            seg_idx = i
            break
    seg_len = cum[seg_idx + 1] - cum[seg_idx]
    t = 0.0 if seg_len <= 1e-9 else (s_clamped - cum[seg_idx]) / seg_len
    lat1, lon1 = poly[seg_idx]
    lat2, lon2 = poly[seg_idx + 1]
    lat = lat1 + (lat2 - lat1) * t
    lon = lon1 + (lon2 - lon1) * t
    if reverse_tangent:
        bearing = _compass_bearing_deg(lat2, lon2, lat1, lon1)
    else:
        bearing = _compass_bearing_deg(lat1, lon1, lat2, lon2)
    return lat, lon, bearing


def _interpolate_along_rail_shape(
    rail_shapes: dict[str, Any],
    line_up: str,
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
    frac: float,
) -> tuple[float, float, float] | None:
    polys = rail_shapes.get(line_up) or []
    if not polys:
        return None
    poly = max(polys, key=len)
    if len(poly) < 2:
        return None
    cum = _poly_cum_lengths_m(poly)
    s1 = _project_point_to_poly_s(poly, cum, lat1, lon1)
    s2 = _project_point_to_poly_s(poly, cum, lat2, lon2)
    s = s1 + (s2 - s1) * frac
    return _sample_poly_at_s(poly, cum, s, reverse_tangent=(s2 < s1))


def _interpolate_rail_trains(
    rail_arrivals: list[dict[str, Any]],
    routes_lookup: dict[str, Any],
    route_shapes: dict[str, Any] | None = None,
    gps_box: tuple[float, float, float, float] | None = None,
) -> list[dict[str, Any]]:
    corridors = routes_lookup.get("rail_corridors") or {}
    rail_shapes = (route_shapes or {}).get("rail") or {}
    line_colors = routes_lookup.get("line_colors") or {}

    corridor_index: list[tuple[dict[str, Any], set[str], dict[str, int]]] = []
    for cdata in corridors.values():
        lines_set = {str(ln).upper() for ln in cdata.get("lines") or []}
        st_map: dict[str, int] = {}
        for idx, st in enumerate(cdata.get("stations") or []):
            st_map[str(st["name"]).upper().strip()] = idx
            for al in st.get("aliases") or []:
                st_map[str(al).upper().strip()] = idx
        corridor_index.append((cdata, lines_set, st_map))

    best_by_train: dict[tuple[str, str, str], tuple[int, dict[str, Any], dict[str, Any], int]] = {}
    for row in rail_arrivals:
        line_up = str(row.get("line") or "").upper().strip()
        dir_up = str(row.get("direction") or "").upper().strip()[:1]
        st_up = str(row.get("station") or "").upper().strip()
        train_id = str(row.get("train_id") or "").strip()
        is_rt = str(row.get("is_realtime") or "true").lower()
        # Skip static future timetable rows that have no live TRAIN_ID
        if not train_id or is_rt == "false":
            continue
        if not line_up or not st_up:
            continue

        matched_c = None
        matched_idx = -1
        for cdata, lines_set, st_map in corridor_index:
            if line_up in lines_set and st_up in st_map:
                matched_c = cdata
                matched_idx = st_map[st_up]
                break
        if matched_c is None:
            continue

        wait_s = _parse_waiting_seconds(
            str(row.get("waiting_time") or ""),
            str(row.get("waiting_seconds_raw") or ""),
        )
        key = (train_id, line_up, dir_up)
        prev_best = best_by_train.get(key)
        if prev_best is None or wait_s < prev_best[0]:
            best_by_train[key] = (wait_s, row, matched_c, matched_idx)

    trains: list[dict[str, Any]] = []
    seg_travel_s = 110.0
    for (train_id, line_up, dir_up), (wait_s, row, cdata, target_idx) in best_by_train.items():
        stations = cdata.get("stations") or []
        seg_ug = cdata.get("segment_underground") or []
        if not stations:
            continue

        fwd = str(cdata.get("forward_dir") or "").upper()
        rev = str(cdata.get("reverse_dir") or "").upper()
        if dir_up == fwd:
            prev_idx = max(0, target_idx - 1)
        elif dir_up == rev:
            prev_idx = min(len(stations) - 1, target_idx + 1)
        else:
            prev_idx = target_idx

        st_prev = stations[prev_idx]
        st_targ = stations[target_idx]
        frac = max(0.0, min(1.0, 1.0 - (wait_s / seg_travel_s)))

        # Prefer real rail track-circuit GPS telemetry snapped to the GTFS rail polyline
        gps_lat = _to_float(row.get("lat_raw"))
        gps_lon = _to_float(row.get("lon_raw"))
        has_live_gps = (
            gps_box is not None
            and len(gps_box) == 4
            and gps_lat is not None
            and gps_lon is not None
            and gps_box[0] <= gps_lat <= gps_box[2]
            and gps_box[1] <= gps_lon <= gps_box[3]
        )

        polys = rail_shapes.get(line_up) or []
        best_poly = max(polys, key=len) if polys else []

        if has_live_gps and len(best_poly) >= 2:
            cum = _poly_cum_lengths_m(best_poly)
            s_gps = _project_point_to_poly_s(best_poly, cum, gps_lat, gps_lon)
            a_i = max(0, target_idx - 1) if dir_up != rev else min(len(stations) - 1, target_idx + 1)
            b_i = target_idx
            if a_i == b_i:
                b_i = min(len(stations) - 1, target_idx + 1) if dir_up != rev else max(0, target_idx - 1)
            s_a = _project_point_to_poly_s(best_poly, cum, float(stations[a_i]["lat"]), float(stations[a_i]["lon"]))
            s_b = _project_point_to_poly_s(best_poly, cum, float(stations[b_i]["lat"]), float(stations[b_i]["lon"]))
            lat, lon, bearing_deg = _sample_poly_at_s(best_poly, cum, s_gps, reverse_tangent=(s_b < s_a))
        elif prev_idx != target_idx:
            lat_a, lon_a = float(st_prev["lat"]), float(st_prev["lon"])
            lat_b, lon_b = float(st_targ["lat"]), float(st_targ["lon"])
            snapped = _interpolate_along_rail_shape(rail_shapes, line_up, lat_a, lon_a, lat_b, lon_b, frac)
            if snapped is not None:
                lat, lon, bearing_deg = snapped
            else:
                lat = lat_a + (lat_b - lat_a) * frac
                lon = lon_a + (lon_b - lon_a) * frac
                bearing_deg = _compass_bearing_deg(lat_a, lon_a, lat_b, lon_b)
        else:
            a_i = max(0, target_idx - 1)
            b_i = min(len(stations) - 1, target_idx + 1)
            if dir_up == rev:
                a_i, b_i = b_i, a_i
            snapped = _interpolate_along_rail_shape(
                rail_shapes,
                line_up,
                float(stations[a_i]["lat"]),
                float(stations[a_i]["lon"]),
                float(stations[b_i]["lat"]),
                float(stations[b_i]["lon"]),
                1.0 if target_idx == b_i else 0.0,
            )
            if snapped is not None:
                lat, lon, bearing_deg = snapped
            else:
                lat = float(st_targ["lat"])
                lon = float(st_targ["lon"])
                bearing_deg = _compass_bearing_deg(
                    float(stations[a_i]["lat"]), float(stations[a_i]["lon"]),
                    float(stations[b_i]["lat"]), float(stations[b_i]["lon"]),
                )

        # Determine underground flag from nearest corridor segment to actual train position
        best_st_i = target_idx
        best_st_d2 = float("inf")
        for s_idx, st_cand in enumerate(stations):
            d2 = (lat - float(st_cand["lat"])) ** 2 + (lon - float(st_cand["lon"])) ** 2
            if d2 < best_st_d2:
                best_st_d2 = d2
                best_st_i = s_idx
        if best_st_d2 <= (0.0012 ** 2):
            is_underground = bool(stations[best_st_i].get("underground", False))
        else:
            seg_i = min(max(0, best_st_i - (1 if dir_up == fwd else 0)), max(0, len(seg_ug) - 1))
            is_underground = bool(seg_ug[seg_i]) if seg_i < len(seg_ug) else bool(st_targ.get("underground", False))

        delay_sec = _parse_rail_delay_seconds(str(row.get("delay_raw") or ""))

        trains.append(
            {
                "id": f"rail_{train_id}",
                "train_id": train_id,
                "mode": "rail",
                "line": line_up,
                "line_color": line_colors.get(line_up, "#38BDF8"),
                "direction": dir_up,
                "station": str(st_targ["name"]),
                "destination": str(row.get("destination") or "").strip(),
                "waiting_time": str(row.get("waiting_time") or "").strip() or "Arriving",
                "waiting_seconds": wait_s,
                "delay_sec": delay_sec,
                "schedule_status": _format_schedule_status(delay_sec),
                "has_live_gps": has_live_gps,
                "underground": is_underground,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "bearing_deg": round(bearing_deg, 1),
                "speed_mps": 0.0 if wait_s <= 8 else 6.5,
                "event_time": str(row.get("event_time") or "").strip(),
            }
        )
    return trains


def get_health() -> tuple[int, dict[str, Any]]:
    return (
        200,
        {
            "ok": True,
            "endpoints": ["/api/health", "/api/transit", "/api/aircraft", "/api/weather"],
            "cities": sorted(CITIES.keys()),
        },
    )


def _allowed_transit_scopes() -> tuple[str, ...]:
    if os.environ.get("MINICITIES_ALLOW_ALL_SCOPE", "").strip() == "1":
        return ("bbox", "all")
    return ("bbox",)


def get_transit(city_id: str, scope: str = "bbox", demo_rail: bool = False) -> tuple[int, dict[str, Any]]:
    city = CITIES.get(city_id)
    if city is None:
        return 400, {"ok": False, "error": f"Unsupported city: {city_id}"}
    allowed_scopes = _allowed_transit_scopes()
    if scope not in allowed_scopes:
        return 400, {"ok": False, "error": "Invalid scope; only 'bbox' is allowed"}

    transit_cfg = city.get("transit")
    if not transit_cfg or not transit_cfg.get("vehicles_url"):
        return (
            200,
            {
                "ok": True,
                "city": city_id,
                "unsupported": True,
                "source": None,
                "fetched_at": int(time.time()),
                "cached": False,
                "stale": False,
                "scope": scope,
                "total_metro_count": 0,
                "in_area_count": 0,
                "rail_configured": False,
                "rail_status": "unsupported",
                "rail_demo": False,
                "vehicles": [],
                "rail_arrivals": [],
                "trains": [],
            },
        )

    def _fetch() -> dict[str, Any]:
        raw_pb = _http_get_bytes(transit_cfg["vehicles_url"], timeout_s=8.0)
        feed_ts, all_vehicles = _decode_gtfs_rt_vehicles(raw_pb)
        return {"feed_timestamp": feed_ts, "all_vehicles": all_vehicles}

    data, cached, stale, fetched_at, warning = _cached_fetch(
        f"transit:{city_id}", TRANSIT_TTL_S, TRANSIT_MAX_STALE_S, _fetch
    )

    static_data = _load_transit_static(city_id, transit_cfg)
    routes_lookup = static_data
    route_shapes = static_data.get("shapes") if isinstance(static_data.get("shapes"), dict) else {}
    routes_map = routes_lookup.get("routes") or {}
    stops_map = routes_lookup.get("stops") or {}

    tu_by_trip: dict[str, dict[str, Any]] = {}
    tu_by_vehicle: dict[str, dict[str, Any]] = {}
    tu_url = transit_cfg.get("trip_updates_url")
    if tu_url:
        try:
            def _fetch_tu() -> dict[str, Any]:
                raw_tu = _http_get_bytes(tu_url, timeout_s=8.0)
                by_t, by_v = _decode_gtfs_rt_trip_updates(raw_tu)
                return {"by_trip": by_t, "by_vehicle": by_v}

            tu_data, _, _, _, _ = _cached_fetch(
                f"tripupdates:{city_id}", TRANSIT_TTL_S, TRANSIT_MAX_STALE_S, _fetch_tu
            )
            tu_by_trip = tu_data.get("by_trip") or {}
            tu_by_vehicle = tu_data.get("by_vehicle") or {}
        except Exception:
            pass

    all_vehicles: list[dict[str, Any]] = data["all_vehicles"]
    min_lat, min_lon, max_lat, max_lon = city["bbox"]
    now_ts = int(time.time())

    def _enrich_vehicle(v: dict[str, Any]) -> dict[str, Any]:
        rid = str(v.get("route_id") or "")
        rmeta = routes_map.get(rid) or {}
        tid = str(v.get("trip_id") or "")
        vid = str(v.get("vehicle_id") or "")
        tu = tu_by_trip.get(tid) or tu_by_vehicle.get(vid) or {}
        delay_sec = tu.get("delay_sec")
        next_stop_id = tu.get("next_stop_id")
        next_stop_name = stops_map.get(next_stop_id) if next_stop_id else None
        next_stop_time = tu.get("next_stop_time")
        next_stop_eta_min: int | None = None
        if isinstance(next_stop_time, int) and (now_ts - 60) <= next_stop_time <= (now_ts + 5400):
            next_stop_eta_min = max(0, round((next_stop_time - now_ts) / 60.0))
        return {
            **v,
            "route_short_name": rmeta.get("short_name") or rid or "BUS",
            "route_long_name": rmeta.get("long_name") or "",
            "route_color": rmeta.get("color") or ("#F59E0B" if v.get("mode") == "streetcar" else "#38BDF8"),
            "mode": rmeta.get("mode") or v.get("mode") or "bus",
            "delay_sec": delay_sec,
            "schedule_status": _format_schedule_status(delay_sec),
            "next_stop_id": next_stop_id,
            "next_stop_name": next_stop_name,
            "next_stop_eta_min": next_stop_eta_min,
        }

    in_area = [
        _enrich_vehicle(v)
        for v in all_vehicles
        if min_lat <= v["lat"] <= max_lat and min_lon <= v["lon"] <= max_lon
    ]
    vehicles = in_area if scope == "bbox" else [_enrich_vehicle(v) for v in all_vehicles]

    rail_cfg = transit_cfg.get("rail")
    api_key_env = str(rail_cfg.get("api_key_env") or "") if isinstance(rail_cfg, dict) else ""
    api_key = _get_env_secret(api_key_env) if api_key_env else ""
    rail_configured = bool(isinstance(rail_cfg, dict) and rail_cfg.get("url") and api_key)
    rail_status = "unconfigured"
    rail_arrivals: list[dict[str, Any]] = []
    if rail_configured:
        try:
            rail_data, _, _, _, _ = _cached_fetch(
                f"rail:{city_id}",
                RAIL_TTL_S,
                TRANSIT_MAX_STALE_S,
                lambda: {"arrivals": _fetch_marta_rail(rail_cfg["url"], api_key)},
            )
            rail_arrivals = rail_data["arrivals"]
            rail_status = "active" if rail_arrivals else "active_empty"
        except Exception as exc:
            rail_status = "pending_or_error"
            _log_proxy_error(f"rail({city_id})", exc)
            warning = warning or "Live rail feed temporarily unavailable"

    rail_demo = False
    if demo_rail and not rail_arrivals and city_id == "atlanta" and routes_lookup.get("rail_corridors"):
        rail_demo = True
        rail_arrivals = [
            {
                "train_id": "DEMO_RED_1",
                "line": "RED",
                "direction": "N",
                "station": "PEACHTREE CENTER STATION",
                "destination": "North Springs",
                "waiting_time": "1 min",
                "next_arr": "",
                "event_time": "Demo Rail Preview",
            },
            {
                "train_id": "DEMO_GOLD_2",
                "line": "GOLD",
                "direction": "S",
                "station": "GARNETT STATION",
                "destination": "Airport",
                "waiting_time": "1 min",
                "next_arr": "",
                "event_time": "Demo Rail Preview",
            },
            {
                "train_id": "DEMO_BLUE_3",
                "line": "BLUE",
                "direction": "E",
                "station": "GEORGIA STATE STATION",
                "destination": "Indian Creek",
                "waiting_time": "1 min",
                "next_arr": "",
                "event_time": "Demo Rail Preview",
            },
            {
                "train_id": "DEMO_GREEN_4",
                "line": "GREEN",
                "direction": "W",
                "station": "OMNI DOME STATION",
                "destination": "Bankhead",
                "waiting_time": "1 min",
                "next_arr": "",
                "event_time": "Demo Rail Preview",
            },
        ]

    trains = (
        _interpolate_rail_trains(
            rail_arrivals,
            routes_lookup,
            route_shapes,
            gps_box=rail_cfg.get("gps_box") if isinstance(rail_cfg, dict) else None,
        )
        if rail_arrivals
        else []
    )

    payload: dict[str, Any] = {
        "ok": True,
        "city": city_id,
        "source": transit_cfg.get("source_label") or "GTFS-RT",
        "fetched_at": int(fetched_at),
        "feed_timestamp": data.get("feed_timestamp"),
        "cached": cached,
        "stale": stale,
        "scope": scope,
        "total_metro_count": len(all_vehicles),
        "in_area_count": len(in_area),
        "rail_configured": rail_configured,
        "rail_status": rail_status,
        "rail_demo": rail_demo,
        "vehicles": vehicles,
        "rail_arrivals": rail_arrivals,
        "trains": trains,
    }
    if warning:
        payload["warning"] = warning
    return 200, payload


def _to_float(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        return f if math.isfinite(f) else None
    return None


_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_OPENSKY_CAT_MAP = {
    2: "A1",
    3: "A2",
    4: "A3",
    5: "A4",
    6: "A5",
    8: "A7",
}


def _parse_readsb_aircraft(raw: Any) -> list[dict[str, Any]]:
    ac_list: list[dict[str, Any]] = []
    for ac in (raw or {}).get("ac") or []:
        if not isinstance(ac, dict):
            continue
        lat = _to_float(ac.get("lat"))
        lon = _to_float(ac.get("lon"))
        if lat is None or lon is None:
            continue

        raw_baro = ac.get("alt_baro")
        on_ground = raw_baro == "ground"
        alt_baro_ft = 0.0 if on_ground else _to_float(raw_baro)
        alt_geom_ft = _to_float(ac.get("alt_geom"))
        if on_ground:
            alt_m = 0.0
        else:
            ref_ft = alt_geom_ft if alt_geom_ft is not None else (alt_baro_ft or 0.0)
            alt_m = round(ref_ft * 0.3048, 1)

        gs_kt = _to_float(ac.get("gs"))
        speed_mps = round(gs_kt * 0.514444, 2) if gs_kt is not None else None
        track_deg = _to_float(ac.get("track"))
        baro_rate_fpm = _to_float(
            ac.get("baro_rate") if ac.get("baro_rate") is not None else ac.get("geom_rate")
        )
        callsign = str(ac.get("flight") or ac.get("r") or ac.get("hex") or "").strip()

        ac_list.append(
            {
                "hex": str(ac.get("hex") or "").strip(),
                "callsign": callsign,
                "registration": str(ac.get("r") or "").strip(),
                "type": str(ac.get("t") or "").strip(),
                "category": str(ac.get("category") or "").strip(),
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "on_ground": on_ground,
                "alt_baro_ft": int(round(alt_baro_ft)) if alt_baro_ft is not None else None,
                "alt_geom_ft": int(round(alt_geom_ft)) if alt_geom_ft is not None else None,
                "alt_m": alt_m,
                "gs_kt": round(gs_kt, 1) if gs_kt is not None else None,
                "speed_mps": speed_mps,
                "track_deg": round(track_deg, 1) if track_deg is not None else None,
                "baro_rate_fpm": int(round(baro_rate_fpm)) if baro_rate_fpm is not None else None,
            }
        )
    return ac_list


def _parse_opensky_aircraft(raw: Any) -> list[dict[str, Any]]:
    ac_list: list[dict[str, Any]] = []
    for st in (raw or {}).get("states") or []:
        if not isinstance(st, list) or len(st) < 12:
            continue
        lon = _to_float(st[5])
        lat = _to_float(st[6])
        if lat is None or lon is None:
            continue

        hex_code = str(st[0] or "").strip()
        callsign = str(st[1] or hex_code or "").strip()
        baro_alt_m = _to_float(st[7])
        on_ground = bool(st[8])
        vel_mps = _to_float(st[9])
        track_deg = _to_float(st[10])
        vert_rate_mps = _to_float(st[11])
        geo_alt_m = _to_float(st[13]) if len(st) > 13 else None
        cat_int = st[17] if len(st) > 17 and isinstance(st[17], int) else None
        category = _OPENSKY_CAT_MAP.get(cat_int, "") if cat_int is not None else ""
        if not category and re.match(r"^[A-Z]{3}\d", callsign):
            category = "A3"

        alt_baro_ft = 0 if on_ground else (int(round(baro_alt_m * 3.28084)) if baro_alt_m is not None else None)
        alt_geom_ft = 0 if on_ground else (int(round(geo_alt_m * 3.28084)) if geo_alt_m is not None else None)
        if on_ground:
            alt_m = 0.0
        else:
            ref_m = geo_alt_m if geo_alt_m is not None else (baro_alt_m if baro_alt_m is not None else 0.0)
            alt_m = round(ref_m, 1)

        ac_list.append(
            {
                "hex": hex_code,
                "callsign": callsign,
                "registration": "",
                "type": "",
                "category": category,
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "on_ground": on_ground,
                "alt_baro_ft": alt_baro_ft,
                "alt_geom_ft": alt_geom_ft,
                "alt_m": alt_m,
                "gs_kt": round(vel_mps * 1.94384, 1) if vel_mps is not None else None,
                "speed_mps": round(vel_mps, 2) if vel_mps is not None else None,
                "track_deg": round(track_deg, 1) if track_deg is not None else None,
                "baro_rate_fpm": int(round(vert_rate_mps * 196.8504)) if vert_rate_mps is not None else None,
            }
        )
    return ac_list


def get_aircraft(city_id: str, radius_nm: float | None = None) -> tuple[int, dict[str, Any]]:
    city = CITIES.get(city_id)
    if city is None:
        return 400, {"ok": False, "error": f"Unsupported city: {city_id}"}

    rad = float(city["default_aircraft_radius_nm"]) if radius_nm is None else float(radius_nm)
    rad = max(1.0, min(25.0, rad))
    rad_int = int(round(rad))
    lat0, lon0 = city["center"]
    d_lat = rad_int / 60.0
    d_lon = rad_int / (60.0 * max(0.2, math.cos(math.radians(lat0))))
    lamin, lamax = f"{lat0 - d_lat:.4f}", f"{lat0 + d_lat:.4f}"
    lomin, lomax = f"{lon0 - d_lon:.4f}", f"{lon0 + d_lon:.4f}"

    def _fetch() -> dict[str, Any]:
        browser_headers = {"User-Agent": _BROWSER_UA, "Accept": "application/json"}
        opensky_headers = {"User-Agent": city["nws_user_agent"], "Accept": "application/json"}
        providers = (
            (
                "adsb.fi",
                f"https://opendata.adsb.fi/api/v3/lat/{lat0:.4f}/lon/{lon0:.4f}/dist/{rad_int}",
                browser_headers,
                _parse_readsb_aircraft,
            ),
            (
                "adsb.lol",
                f"https://api.adsb.lol/v2/point/{lat0:.4f}/{lon0:.4f}/{rad_int}",
                browser_headers,
                _parse_readsb_aircraft,
            ),
            (
                "opensky",
                f"https://opensky-network.org/api/states/all?lamin={lamin}&lomin={lomin}&lamax={lamax}&lomax={lomax}&extended=1",
                opensky_headers,
                _parse_opensky_aircraft,
            ),
        )
        last_exc: Exception | None = None
        for source_name, url, hdrs, parser in providers:
            try:
                raw = _http_get_json(url, headers=hdrs, timeout_s=4.5)
                return {"source": source_name, "aircraft": parser(raw)}
            except Exception as exc:
                last_exc = exc
                _log_proxy_error(f"aircraft:{source_name}", exc)
        raise last_exc or RuntimeError("Upstream aircraft providers unavailable")

    neg_key = f"aircraft_neg:{city_id}:{rad_int}"
    now_s = time.time()
    with _CACHE_LOCK:
        neg_entry = _CACHE.get(neg_key)
        if neg_entry is not None and (now_s - neg_entry.fetched_at) < AIRCRAFT_UNAVAILABLE_TTL_S:
            return 200, {
                "ok": True,
                "city": city_id,
                "source": "unavailable",
                "unavailable": True,
                "fetched_at": int(neg_entry.fetched_at),
                "cached": True,
                "stale": False,
                "radius_nm": rad_int,
                "count": 0,
                "aircraft": [],
                "warning": "Live ADS-B feed temporarily unavailable",
            }

    try:
        data, cached, stale, fetched_at, warning = _cached_fetch(
            f"aircraft:{city_id}:{rad_int}", AIRCRAFT_TTL_S, AIRCRAFT_MAX_STALE_S, _fetch
        )
    except Exception:
        neg_ts = time.time()
        with _CACHE_LOCK:
            _CACHE[neg_key] = _CacheEntry(fetched_at=neg_ts, payload={"unavailable": True})
            _CACHE.move_to_end(neg_key)
            while len(_CACHE) > MAX_CACHE_ENTRIES:
                _CACHE.popitem(last=False)
        return 200, {
            "ok": True,
            "city": city_id,
            "source": "unavailable",
            "unavailable": True,
            "fetched_at": int(neg_ts),
            "cached": False,
            "stale": False,
            "radius_nm": rad_int,
            "count": 0,
            "aircraft": [],
            "warning": "Live ADS-B feed temporarily unavailable",
        }

    ac_out = data["aircraft"]
    payload: dict[str, Any] = {
        "ok": True,
        "city": city_id,
        "source": data.get("source") or "adsb.fi",
        "unavailable": False,
        "fetched_at": int(fetched_at),
        "cached": cached,
        "stale": stale,
        "radius_nm": rad_int,
        "count": len(ac_out),
        "aircraft": ac_out,
    }
    if warning:
        payload["warning"] = warning
    return 200, payload


def _classify_weather_category(text: str) -> str:
    t = (text or "").lower()
    if any(k in t for k in ("thunder", "storm", "lightning")):
        return "storm"
    if any(k in t for k in ("snow", "sleet", "ice", "freezing", "flurr")):
        return "snow"
    if any(k in t for k in ("rain", "shower", "drizzle", "sprinkle")):
        return "rain"
    if any(k in t for k in ("fog", "mist", "haze", "smoke")):
        return "fog"
    if any(k in t for k in ("overcast", "mostly cloudy", "cloudy")):
        return "cloudy"
    if any(k in t for k in ("partly", "mostly clear", "mostly sunny", "few clouds", "scattered")):
        return "partly_cloudy"
    return "clear"


def _parse_wind_mph_str(wind_str: str | None) -> float | None:
    if not wind_str:
        return None
    nums = [float(m) for m in re.findall(r"\d+(?:\.\d+)?", str(wind_str))]
    if not nums:
        return None
    return round(sum(nums) / len(nums), 1)


def get_weather(city_id: str) -> tuple[int, dict[str, Any]]:
    city = CITIES.get(city_id)
    if city is None:
        return 400, {"ok": False, "error": f"Unsupported city: {city_id}"}

    lat0, lon0 = city["center"]
    nws_headers = {
        "User-Agent": city["nws_user_agent"],
        "Accept": "application/geo+json",
    }

    def _fetch_points() -> dict[str, Any]:
        pts = _http_get_json(
            f"https://api.weather.gov/points/{lat0:.4f},{lon0:.4f}",
            headers=nws_headers,
            timeout_s=8.0,
        )
        props = pts.get("properties") or {}
        stations_url = props.get("observationStations")
        stations: list[dict[str, str]] = []
        if stations_url:
            st_json = _http_get_json(stations_url, headers=nws_headers, timeout_s=8.0)
            for feat in (st_json.get("features") or [])[:3]:
                sprops = feat.get("properties") or {}
                sid = str(sprops.get("stationIdentifier") or "").strip()
                if sid:
                    stations.append(
                        {"id": sid, "name": str(sprops.get("name") or sid).strip()}
                    )
        return {
            "forecast_hourly_url": props.get("forecastHourly"),
            "stations": stations,
        }

    pts_meta, _, _, _, _ = _cached_fetch(
        f"nws_points:{city_id}", NWS_POINTS_TTL_S, NWS_POINTS_TTL_S * 7, _fetch_points
    )

    def _fetch_weather() -> dict[str, Any]:
        hourly_period: dict[str, Any] = {}
        fh_url = pts_meta.get("forecast_hourly_url")
        if fh_url:
            fh_json = _http_get_json(fh_url, headers=nws_headers, timeout_s=8.0)
            periods = (fh_json.get("properties") or {}).get("periods") or []
            if periods:
                hourly_period = periods[0]

        chosen_station = None
        chosen_obs: dict[str, Any] | None = None
        fallback_station = None
        fallback_obs: dict[str, Any] | None = None

        for st in pts_meta.get("stations") or []:
            sid = st["id"]
            try:
                obs_json = _http_get_json(
                    f"https://api.weather.gov/stations/{quote(sid)}/observations/latest",
                    headers=nws_headers,
                    timeout_s=6.0,
                )
                oprops = obs_json.get("properties") or {}
            except Exception:
                continue

            temp_val = _to_float((oprops.get("temperature") or {}).get("value"))
            desc = str(oprops.get("textDescription") or "").strip()
            if temp_val is not None and desc:
                chosen_station = st
                chosen_obs = oprops
                break
            if temp_val is not None and fallback_obs is None:
                fallback_station = st
                fallback_obs = oprops

        if chosen_obs is None and fallback_obs is not None:
            chosen_station = fallback_station
            chosen_obs = fallback_obs

        obs_temp_c = _to_float(((chosen_obs or {}).get("temperature") or {}).get("value"))
        if obs_temp_c is not None:
            temp_c = round(obs_temp_c, 1)
            temp_f = round(obs_temp_c * 9.0 / 5.0 + 32.0, 1)
        else:
            ht = _to_float(hourly_period.get("temperature"))
            h_unit = str(hourly_period.get("temperatureUnit") or "F").upper()
            if ht is not None and h_unit == "C":
                temp_c = round(ht, 1)
                temp_f = round(ht * 9.0 / 5.0 + 32.0, 1)
            elif ht is not None:
                temp_f = round(ht, 1)
                temp_c = round((ht - 32.0) * 5.0 / 9.0, 1)
            else:
                temp_c = None
                temp_f = None

        obs_desc = str((chosen_obs or {}).get("textDescription") or "").strip()
        hourly_desc = str(hourly_period.get("shortForecast") or "").strip()
        condition = obs_desc or hourly_desc or "Clear"
        category = _classify_weather_category(condition)

        obs_wind_kmh = _to_float(((chosen_obs or {}).get("windSpeed") or {}).get("value"))
        if obs_wind_kmh is not None:
            wind_mph = round(obs_wind_kmh * 0.621371, 1)
        else:
            wind_mph = _parse_wind_mph_str(hourly_period.get("windSpeed"))

        obs_wind_deg = _to_float(((chosen_obs or {}).get("windDirection") or {}).get("value"))
        wind_dir: Any = (
            int(round(obs_wind_deg))
            if obs_wind_deg is not None
            else (hourly_period.get("windDirection") or None)
        )

        precip_prob = _to_float(
            (hourly_period.get("probabilityOfPrecipitation") or {}).get("value")
        )
        is_daytime = hourly_period.get("isDaytime")
        observed_at = (chosen_obs or {}).get("timestamp") or hourly_period.get("startTime")

        return {
            "station": chosen_station["id"] if chosen_station else None,
            "station_name": chosen_station["name"] if chosen_station else None,
            "condition": condition,
            "category": category,
            "temp_f": temp_f,
            "temp_c": temp_c,
            "wind_mph": wind_mph,
            "wind_dir": wind_dir,
            "precip_prob": int(round(precip_prob)) if precip_prob is not None else None,
            "is_daytime": bool(is_daytime) if is_daytime is not None else None,
            "observed_at": observed_at,
        }

    data, cached, stale, fetched_at, warning = _cached_fetch(
        f"weather:{city_id}", WEATHER_TTL_S, WEATHER_MAX_STALE_S, _fetch_weather
    )
    payload: dict[str, Any] = {
        "ok": True,
        "city": city_id,
        "source": "NOAA / National Weather Service",
        "fetched_at": int(fetched_at),
        "cached": cached,
        "stale": stale,
        **data,
    }
    if warning:
        payload["warning"] = warning
    return 200, payload


def handle_api_request(path: str, query_string: str) -> tuple[int, dict[str, Any]]:
    """Route /api/* requests and convert upstream or validation errors into JSON."""
    clean_path = path.rstrip("/") or "/"
    params = parse_qs(query_string, keep_blank_values=False)
    city_id = (params.get("city", ["atlanta"])[0] or "atlanta").strip().lower()

    try:
        if clean_path == "/api/health":
            return get_health()
        if clean_path == "/api/transit":
            scope = (params.get("scope", ["bbox"])[0] or "bbox").strip().lower()
            demo_rail = (params.get("demo_rail", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
            return get_transit(city_id=city_id, scope=scope, demo_rail=demo_rail)
        if clean_path == "/api/aircraft":
            raw_rad = params.get("radius_nm", [None])[0]
            rad_val = float(raw_rad) if raw_rad is not None else None
            if rad_val is not None and not math.isfinite(rad_val):
                raise ValueError("radius_nm must be finite")
            return get_aircraft(city_id=city_id, radius_nm=rad_val)
        if clean_path == "/api/weather":
            return get_weather(city_id=city_id)
        return 404, {"ok": False, "error": f"Unknown API endpoint: {clean_path}"}
    except ValueError as exc:
        _log_proxy_error(clean_path, exc)
        return 400, {"ok": False, "error": "Invalid request parameters"}
    except (HTTPError, URLError, TimeoutError) as exc:
        _log_proxy_error(clean_path, exc)
        return 502, {"ok": False, "error": "Upstream feed temporarily unavailable"}
    except Exception as exc:
        _log_proxy_error(clean_path, exc)
        return 500, {"ok": False, "error": "Internal proxy error"}
