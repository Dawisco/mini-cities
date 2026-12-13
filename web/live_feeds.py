"""Stdlib-only live transit, aircraft, and weather feed proxy for Tiny World.

Designed with a clean JSON contract and zero third-party dependencies so it can
run inside web/serve_local.py locally and mirror a Cloudflare Worker in prod.
"""

from __future__ import annotations

import json
import math
import os
import re
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote
from urllib.request import Request, urlopen

CITIES: dict[str, dict[str, Any]] = {
    "atlanta": {
        "center": (33.7565, -84.3930),
        # (min_lat, min_lon, max_lat, max_lon) covering Downtown + generous halo
        "bbox": (33.7420, -84.4100, 33.7720, -84.3760),
        "default_aircraft_radius_nm": 10,
        "marta_gtfs_rt_vehicles_url": "https://gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/vehicle/vehiclepositions.pb",
        "marta_rail_url": "https://developerservices.itsmarta.com/mcsmrail/itsmarta/railrealtimearrivals/developerservices/traindata",
        "nws_user_agent": "TinyWorldMap/1.0 (local-dev; contact@tinyworldmap.local)",
    }
}

TRANSIT_TTL_S = 15.0
TRANSIT_MAX_STALE_S = 300.0
RAIL_TTL_S = 20.0
AIRCRAFT_TTL_S = 8.0
AIRCRAFT_MAX_STALE_S = 120.0
WEATHER_TTL_S = 300.0
WEATHER_MAX_STALE_S = 3600.0
NWS_POINTS_TTL_S = 86400.0


@dataclass
class _CacheEntry:
    fetched_at: float
    payload: dict[str, Any]


_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, _CacheEntry] = {}


def _cached_fetch(
    cache_key: str,
    ttl_s: float,
    max_stale_s: float,
    fetcher: Callable[[], dict[str, Any]],
) -> tuple[dict[str, Any], bool, bool, float, str | None]:
    """Return (payload, cached, stale, fetched_at, warning) with stale-on-error fallback."""
    now = time.time()
    with _CACHE_LOCK:
        entry = _CACHE.get(cache_key)
        if entry is not None and (now - entry.fetched_at) < ttl_s:
            return dict(entry.payload), True, False, entry.fetched_at, None

    try:
        fresh = fetcher()
        fetched_at = time.time()
        with _CACHE_LOCK:
            _CACHE[cache_key] = _CacheEntry(fetched_at=fetched_at, payload=dict(fresh))
        return dict(fresh), False, False, fetched_at, None
    except Exception as exc:
        with _CACHE_LOCK:
            entry = _CACHE.get(cache_key)
            if entry is not None and (now - entry.fetched_at) <= max_stale_s:
                return dict(entry.payload), True, True, entry.fetched_at, str(exc)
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
    data = _http_get_json(url, timeout_s=6.0)
    if not isinstance(data, list):
        return []
    arrivals: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        arrivals.append(
            {
                "train_id": str(row.get("TRAIN_ID") or "").strip(),
                "line": str(row.get("LINE") or "").strip(),
                "direction": str(row.get("DIRECTION") or "").strip(),
                "station": str(row.get("STATION") or "").strip(),
                "destination": str(row.get("DESTINATION") or "").strip(),
                "waiting_time": str(row.get("WAITING_TIME") or "").strip(),
                "next_arr": str(row.get("NEXT_ARR") or "").strip(),
                "event_time": str(row.get("EVENT_TIME") or "").strip(),
            }
        )
    return arrivals


def get_health() -> tuple[int, dict[str, Any]]:
    return (
        200,
        {
            "ok": True,
            "endpoints": ["/api/health", "/api/transit", "/api/aircraft", "/api/weather"],
            "cities": sorted(CITIES.keys()),
        },
    )


def get_transit(city_id: str, scope: str = "bbox") -> tuple[int, dict[str, Any]]:
    city = CITIES.get(city_id)
    if city is None:
        return 400, {"ok": False, "error": f"Unsupported city: {city_id}"}
    if scope not in ("bbox", "all"):
        return 400, {"ok": False, "error": f"Invalid scope '{scope}'; expected 'bbox' or 'all'"}

    def _fetch() -> dict[str, Any]:
        raw_pb = _http_get_bytes(city["marta_gtfs_rt_vehicles_url"], timeout_s=8.0)
        feed_ts, all_vehicles = _decode_gtfs_rt_vehicles(raw_pb)
        return {"feed_timestamp": feed_ts, "all_vehicles": all_vehicles}

    data, cached, stale, fetched_at, warning = _cached_fetch(
        f"transit:{city_id}", TRANSIT_TTL_S, TRANSIT_MAX_STALE_S, _fetch
    )

    all_vehicles: list[dict[str, Any]] = data["all_vehicles"]
    min_lat, min_lon, max_lat, max_lon = city["bbox"]
    in_area = [
        v
        for v in all_vehicles
        if min_lat <= v["lat"] <= max_lat and min_lon <= v["lon"] <= max_lon
    ]
    vehicles = in_area if scope == "bbox" else all_vehicles

    api_key = os.environ.get("MARTA_API_KEY", "").strip()
    rail_configured = bool(api_key)
    rail_arrivals: list[dict[str, Any]] = []
    if rail_configured:
        try:
            rail_data, _, _, _, _ = _cached_fetch(
                f"rail:{city_id}",
                RAIL_TTL_S,
                TRANSIT_MAX_STALE_S,
                lambda: {"arrivals": _fetch_marta_rail(city["marta_rail_url"], api_key)},
            )
            rail_arrivals = rail_data["arrivals"]
        except Exception as exc:
            warning = warning or f"Rail feed error: {exc}"

    payload: dict[str, Any] = {
        "ok": True,
        "city": city_id,
        "source": "MARTA GTFS-RT",
        "fetched_at": int(fetched_at),
        "feed_timestamp": data.get("feed_timestamp"),
        "cached": cached,
        "stale": stale,
        "scope": scope,
        "total_metro_count": len(all_vehicles),
        "in_area_count": len(in_area),
        "rail_configured": rail_configured,
        "vehicles": vehicles,
        "rail_arrivals": rail_arrivals,
    }
    if warning:
        payload["warning"] = warning
    return 200, payload


def _to_float(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
        return f if math.isfinite(f) else None
    return None


def get_aircraft(city_id: str, radius_nm: float | None = None) -> tuple[int, dict[str, Any]]:
    city = CITIES.get(city_id)
    if city is None:
        return 400, {"ok": False, "error": f"Unsupported city: {city_id}"}

    rad = float(city["default_aircraft_radius_nm"]) if radius_nm is None else float(radius_nm)
    rad = max(1.0, min(25.0, rad))
    rad_int = int(round(rad))
    lat0, lon0 = city["center"]

    def _fetch() -> dict[str, Any]:
        url = f"https://api.adsb.lol/v2/point/{lat0:.4f}/{lon0:.4f}/{rad_int}"
        raw = _http_get_json(url, headers={"Accept": "application/json"}, timeout_s=8.0)
        ac_list: list[dict[str, Any]] = []
        for ac in raw.get("ac") or []:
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
            baro_rate_fpm = _to_float(ac.get("baro_rate"))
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
        return {"aircraft": ac_list}

    data, cached, stale, fetched_at, warning = _cached_fetch(
        f"aircraft:{city_id}:{rad_int}", AIRCRAFT_TTL_S, AIRCRAFT_MAX_STALE_S, _fetch
    )
    ac_out = data["aircraft"]
    payload: dict[str, Any] = {
        "ok": True,
        "city": city_id,
        "source": "adsb.lol",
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
            return get_transit(city_id=city_id, scope=scope)
        if clean_path == "/api/aircraft":
            raw_rad = params.get("radius_nm", [None])[0]
            rad_val = float(raw_rad) if raw_rad is not None else None
            return get_aircraft(city_id=city_id, radius_nm=rad_val)
        if clean_path == "/api/weather":
            return get_weather(city_id=city_id)
        return 404, {"ok": False, "error": f"Unknown API endpoint: {clean_path}"}
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        return 502, {"ok": False, "error": f"Upstream feed error: {exc}"}
    except Exception as exc:
        return 502, {"ok": False, "error": f"Unexpected proxy error: {exc}"}
