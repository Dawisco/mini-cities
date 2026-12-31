/**
 * Mini Cities — All-in-One Cloudflare Worker + Static Assets API proxy.
 *
 * Mirrors web/live_feeds.py for production:
 *   GET /api/health
 *   GET /api/transit?city=atlanta&scope=bbox
 *   GET /api/aircraft?city=atlanta&radius_nm=15
 *   GET /api/weather?city=atlanta
 *
 * All non-/api/* requests are served directly from Cloudflare Static Assets (./web).
 * Heavy map assets (PMTiles, depth maps, traffic/places shards) live on R2 (tiles.minicities.net).
 */

import cityManifest from "./cities_manifest.json";

const CITIES = Object.assign(
  Object.create(null),
  (cityManifest && cityManifest.cities) || {}
);

const DEFAULT_TILES_ORIGIN = String(
  (cityManifest && cityManifest.tilesOrigin) || "https://tiles.minicities.net"
).replace(/\/+$/, "");

const TRANSIT_STATIC_MEM = new Map();
const TRANSIT_STATIC_MEM_TTL_MS = 300_000;
const TRANSIT_STATIC_MEM_MAX = 16;

const CITY_ID_RE = /^[a-z0-9-]{1,32}$/;

function getCityConfig(cityId) {
  if (!CITY_ID_RE.test(cityId) || !Object.hasOwn(CITIES, cityId)) {
    return null;
  }
  return CITIES[cityId];
}

const TTL = {
  transit: 15,
  transitNegative: 30,
  transitStatic: 3600,
  transitStaticNegative: 60,
  rail: 10,
  railNegative: 30,
  aircraft: 30,
  aircraftUnavailable: 120,
  weather: 300,
  weatherNegative: 60,
  nwsPoints: 86400,
};

const MAX_STALE = {
  transit: 300,
  transitStatic: 86400 * 7,
  rail: 300,
  aircraft: 600,
  weather: 3600,
  nwsPoints: 86400 * 7,
};

const MAX_UPSTREAM_BYTES = 5 * 1024 * 1024;

const DEFAULT_NWS_UA = String(
  (cityManifest && cityManifest.nwsUserAgent) ||
    "MiniCitiesMap/1.0 (https://minicities.net; dawisco@proton.me)"
);
const DEFAULT_SITE_ORIGIN = String(
  (cityManifest && cityManifest.siteOrigin) || "https://minicities.net"
).replace(/\/+$/, "");
const DEFAULT_CITY_ID = String((cityManifest && cityManifest.defaultCity) || "atlanta");
const CACHE_BASE = "https://cache.minicities.internal";

const textDecoder = new TextDecoder("utf-8", { fatal: false });

function sanitizeErrorText(text) {
  return String(text || "")
    .replace(/(https?:\/\/[^\s?]+)\?[^\s"'<>]+/g, "$1?[redacted]")
    .replace(/(api[_-]?key|token|secret|password)\s*=\s*[^\s&"',;]+/gi, "$1=[redacted]");
}

function logError(context, err) {
  console.error(
    JSON.stringify({
      level: "error",
      context,
      errorType: err && err.name ? err.name : "Error",
      message: sanitizeErrorText(err && err.message ? err.message : String(err)),
    })
  );
}

function toFiniteFloat(val) {
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (typeof val === "string" && val.trim() !== "") {
    const num = Number(val);
    return Number.isFinite(num) ? num : null;
  }
  return null;
}

function buildApiHeaders(request, env, contentType = "application/json; charset=utf-8") {
  const allowedOrigin = (env && env.SITE_ORIGIN ? String(env.SITE_ORIGIN) : DEFAULT_SITE_ORIGIN).trim();
  const reqOrigin = (request.headers.get("Origin") || "").trim();
  const headers = new Headers({
    "Content-Type": contentType,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cache-Control": "no-store",
    Vary: "Origin",
  });
  if (reqOrigin && reqOrigin === allowedOrigin) {
    headers.set("Access-Control-Allow-Origin", allowedOrigin);
    headers.set("Access-Control-Allow-Methods", "GET, OPTIONS");
    headers.set("Access-Control-Allow-Headers", "Content-Type");
  }
  return headers;
}

function jsonResponse(request, env, status, payload) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: buildApiHeaders(request, env),
  });
}

function assertNwsUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(String(rawUrl));
  } catch (_) {
    throw new Error("Upstream invalid NWS URL");
  }
  if (parsed.protocol !== "https:" || parsed.hostname !== "api.weather.gov") {
    throw new Error("Upstream rejected non-NWS URL host");
  }
  return parsed.toString();
}

async function readResponseBytesWithLimit(resp, url, maxBytes = MAX_UPSTREAM_BYTES) {
  const clRaw = resp.headers.get("Content-Length");
  if (clRaw !== null && clRaw.trim() !== "") {
    const cl = Number(clRaw);
    if (Number.isFinite(cl) && cl > maxBytes) {
      if (resp.body) {
        try {
          await resp.body.cancel();
        } catch (_) {}
      }
      throw new Error(`Upstream response too large for ${sanitizeErrorText(url)}`);
    }
  }
  if (!resp.body) {
    const ab = await resp.arrayBuffer();
    if (ab.byteLength > maxBytes) {
      throw new Error(`Upstream response too large for ${sanitizeErrorText(url)}`);
    }
    return new Uint8Array(ab);
  }
  const reader = resp.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        try {
          await reader.cancel();
        } catch (_) {}
        throw new Error(`Upstream response exceeded size limit for ${sanitizeErrorText(url)}`);
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

async function cachedFetch(ctx, cacheKey, ttlSec, maxStaleSec, fetcher, opts = {}) {
  const cache = caches.default;
  const negTtlSec = opts && typeof opts.negTtlSec === "number" ? opts.negTtlSec : 0;
  const syntheticReq = new Request(`${CACHE_BASE}/${encodeURIComponent(cacheKey)}`, {
    method: "GET",
  });
  const negReq =
    negTtlSec > 0
      ? new Request(`${CACHE_BASE}/${encodeURIComponent(`neg:${cacheKey}`)}`, {
          method: "GET",
        })
      : null;
  const nowSec = Date.now() / 1000;

  async function readNegativeHit() {
    if (!negReq) return null;
    try {
      const hit = await cache.match(negReq);
      if (!hit) return null;
      const entry = await hit.json();
      if (entry && typeof entry.fetchedAt === "number" && nowSec - entry.fetchedAt < negTtlSec) {
        return entry;
      }
    } catch (err) {
      logError(`cache.match(neg:${cacheKey})`, err);
    }
    return null;
  }

  async function putNegativeCache(awaitPut) {
    if (!negReq) return;
    const negResp = new Response(JSON.stringify({ fetchedAt: Date.now() / 1000 }), {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": `public, max-age=${Math.max(1, Math.floor(negTtlSec))}`,
      },
    });
    const putPromise = cache.put(negReq, negResp).catch((err) => {
      logError(`cache.put(neg:${cacheKey})`, err);
    });
    if (awaitPut) {
      await putPromise;
    } else {
      ctx.waitUntil(putPromise);
    }
  }

  async function refreshAndStore(awaitPut) {
    const fresh = await fetcher();
    const fetchedAt = Date.now() / 1000;
    const envelope = JSON.stringify({ fetchedAt, payload: fresh });
    const cacheResp = new Response(envelope, {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": `public, max-age=${Math.max(ttlSec, Math.floor(maxStaleSec))}`,
      },
    });
    const putPromise = cache.put(syntheticReq, cacheResp).catch((err) => {
      logError(`cache.put(${cacheKey})`, err);
    });
    if (awaitPut) {
      await putPromise;
    } else {
      ctx.waitUntil(putPromise);
    }
    return { payload: fresh, fetchedAt };
  }

  let staleEntry = null;
  try {
    const hit = await cache.match(syntheticReq);
    if (hit) {
      const entry = await hit.json();
      if (entry && typeof entry.fetchedAt === "number" && entry.payload) {
        const age = nowSec - entry.fetchedAt;
        if (age < ttlSec) {
          return {
            payload: entry.payload,
            cached: true,
            stale: false,
            fetchedAt: entry.fetchedAt,
            warning: null,
          };
        }
        if (age <= maxStaleSec) {
          staleEntry = { entry, age };
        }
      }
    }
  } catch (err) {
    logError(`cache.match(${cacheKey})`, err);
  }

  if (staleEntry) {
    const negHit = await readNegativeHit();
    if (negHit) {
      return {
        payload: staleEntry.entry.payload,
        cached: true,
        stale: true,
        fetchedAt: staleEntry.entry.fetchedAt,
        warning: "Upstream feed temporarily unavailable; showing cached data",
      };
    }
    ctx.waitUntil(
      refreshAndStore(true).catch(async (err) => {
        logError(`cachedFetch.swr(${cacheKey})`, err);
        await putNegativeCache(true);
      })
    );
    const isVisiblyStale = staleEntry.age > Math.max(ttlSec * 2, ttlSec + 30);
    return {
      payload: staleEntry.entry.payload,
      cached: true,
      stale: isVisiblyStale,
      fetchedAt: staleEntry.entry.fetchedAt,
      warning: null,
    };
  }

  const negHit = await readNegativeHit();
  if (negHit) {
    const negErr = new Error("Upstream feed temporarily unavailable (cached)");
    negErr.fromNegativeCache = true;
    negErr.fetchedAt = negHit.fetchedAt;
    throw negErr;
  }

  try {
    const result = await refreshAndStore(false);
    return {
      payload: result.payload,
      cached: false,
      stale: false,
      fetchedAt: result.fetchedAt,
      warning: null,
    };
  } catch (err) {
    logError(`cachedFetch(${cacheKey})`, err);
    await putNegativeCache(false);
    throw err;
  }
}

async function fetchBytes(url, headers = {}, timeoutMs = 8000, maxBytes = MAX_UPSTREAM_BYTES) {
  const resp = await fetch(url, {
    method: "GET",
    headers,
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!resp.ok) {
    throw new Error(`Upstream HTTP ${resp.status} for ${sanitizeErrorText(url)}`);
  }
  return await readResponseBytesWithLimit(resp, url, maxBytes);
}

async function fetchJson(url, headers = {}, timeoutMs = 8000, maxBytes = MAX_UPSTREAM_BYTES) {
  const resp = await fetch(url, {
    method: "GET",
    headers,
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!resp.ok) {
    throw new Error(`Upstream HTTP ${resp.status} for ${sanitizeErrorText(url)}`);
  }
  const bytes = await readResponseBytesWithLimit(resp, url, maxBytes);
  return JSON.parse(textDecoder.decode(bytes));
}

/* ---------------- Zero-dependency Protobuf wire decoder ---------------- */

function readVarint(buf, pos) {
  let val = 0n;
  let shift = 0n;
  const n = buf.length;
  while (pos < n) {
    const b = buf[pos++];
    val |= BigInt(b & 0x7f) << shift;
    if ((b & 0x80) === 0) {
      return [Number(val), pos];
    }
    shift += 7n;
    if (shift > 70n) {
      throw new Error("Malformed protobuf varint");
    }
  }
  throw new Error("Truncated protobuf varint");
}

function iterFields(buf) {
  let pos = 0;
  const n = buf.length;
  const fields = [];
  while (pos < n) {
    const [tag, nextPos] = readVarint(buf, pos);
    pos = nextPos;
    const fieldNum = tag >>> 3;
    const wireType = tag & 0x07;
    if (wireType === 0) {
      const [val, p2] = readVarint(buf, pos);
      pos = p2;
      fields.push([fieldNum, wireType, val]);
    } else if (wireType === 1) {
      if (pos + 8 > n) throw new Error("Truncated 64-bit protobuf field");
      fields.push([fieldNum, wireType, buf.subarray(pos, pos + 8)]);
      pos += 8;
    } else if (wireType === 2) {
      const [len, p2] = readVarint(buf, pos);
      pos = p2;
      if (pos + len > n) throw new Error("Truncated length-delimited protobuf field");
      fields.push([fieldNum, wireType, buf.subarray(pos, pos + len)]);
      pos += len;
    } else if (wireType === 5) {
      if (pos + 4 > n) throw new Error("Truncated 32-bit protobuf field");
      fields.push([fieldNum, wireType, buf.subarray(pos, pos + 4)]);
      pos += 4;
    } else {
      throw new Error(`Unsupported protobuf wire type ${wireType}`);
    }
  }
  return fields;
}

function decodeUtf8(raw) {
  return textDecoder.decode(raw).trim();
}

function decodeF32(raw) {
  if (raw.length !== 4) return null;
  const dv = new DataView(raw.buffer, raw.byteOffset, 4);
  const val = dv.getFloat32(0, true);
  return Number.isFinite(val) ? val : null;
}

function decodeI32(val) {
  const v32 = Number(val) >>> 0;
  return v32 >= 0x80000000 ? v32 - 0x100000000 : v32;
}

function decodeGtfsRtTripUpdates(rawBytes) {
  const byTrip = Object.create(null);
  const byVehicle = Object.create(null);
  const nowTs = Math.floor(Date.now() / 1000);

  for (const [fn, wt, val] of iterFields(rawBytes)) {
    if (fn !== 2 || wt !== 2) continue;
    let tuBytes = null;
    for (const [eFn, eWt, eVal] of iterFields(val)) {
      if (eFn === 3 && eWt === 2) tuBytes = eVal;
    }
    if (!tuBytes) continue;

    let tripId = "";
    let vehicleId = "";
    let tripDelay = null;
    const stopUpdates = [];

    for (const [tFn, tWt, tVal] of iterFields(tuBytes)) {
      if (tFn === 1 && tWt === 2) {
        for (const [tdFn, tdWt, tdVal] of iterFields(tVal)) {
          if (tdFn === 1 && tdWt === 2) tripId = decodeUtf8(tdVal);
        }
      } else if (tFn === 2 && tWt === 2) {
        let stopSeq = null;
        let stopId = "";
        let evDelay = null;
        let evTime = null;
        for (const [stFn, stWt, stVal] of iterFields(tVal)) {
          if (stFn === 1 && stWt === 0) {
            stopSeq = stVal;
          } else if (stFn === 4 && stWt === 2) {
            stopId = decodeUtf8(stVal);
          } else if ((stFn === 2 || stFn === 3) && stWt === 2) {
            let dTmp = null;
            let tTmp = null;
            for (const [evFn, evWt, evVal] of iterFields(stVal)) {
              if (evFn === 1 && evWt === 0) dTmp = decodeI32(evVal);
              else if (evFn === 2 && evWt === 0) tTmp = evVal;
            }
            if (evDelay === null && dTmp !== null) evDelay = dTmp;
            if (evTime === null && tTmp !== null) evTime = tTmp;
          }
        }
        if (stopId || evDelay !== null || evTime !== null) {
          stopUpdates.push([stopSeq, stopId, evDelay, evTime]);
        }
      } else if (tFn === 3 && tWt === 2) {
        for (const [vFn, vWt, vVal] of iterFields(tVal)) {
          if (vFn === 1 && vWt === 2) vehicleId = decodeUtf8(vVal);
        }
      } else if (tFn === 5 && tWt === 0) {
        tripDelay = decodeI32(tVal);
      }
    }

    let chosen = null;
    for (const su of stopUpdates) {
      if (su[3] !== null && su[3] >= nowTs - 30) {
        chosen = su;
        break;
      }
    }
    if (!chosen && stopUpdates.length > 0) chosen = stopUpdates[0];

    let nextStopId = "";
    let nextStopTime = null;
    let nextDelay = tripDelay;
    if (chosen) {
      nextStopId = chosen[1];
      if (nextDelay === null && chosen[2] !== null) nextDelay = chosen[2];
      nextStopTime = chosen[3];
    }
    if (nextDelay !== null && Math.abs(nextDelay) > 10800) {
      nextDelay = null;
    }

    const rec = {
      delay_sec: nextDelay,
      next_stop_id: nextStopId || null,
      next_stop_time: nextStopTime,
    };
    if (tripId) byTrip[tripId] = rec;
    if (vehicleId) byVehicle[vehicleId] = rec;
  }

  return { by_trip: byTrip, by_vehicle: byVehicle };
}

function decodeGtfsRtVehicles(rawBytes) {
  let feedTs = null;
  const vehicles = [];

  for (const [fn, wt, val] of iterFields(rawBytes)) {
    if (fn === 1 && wt === 2) {
      for (const [hFn, hWt, hVal] of iterFields(val)) {
        if (hFn === 3 && hWt === 0) feedTs = hVal;
      }
    } else if (fn === 2 && wt === 2) {
      let entityId = "";
      let vpBytes = null;
      for (const [eFn, eWt, eVal] of iterFields(val)) {
        if (eFn === 1 && eWt === 2) entityId = decodeUtf8(eVal);
        else if (eFn === 4 && eWt === 2) vpBytes = eVal;
      }
      if (!vpBytes) continue;

      let tripId = "";
      let routeId = "";
      let directionId = null;
      let lat = null;
      let lon = null;
      let bearingDeg = null;
      let speedMps = null;
      let vpTs = null;
      let vehicleId = "";
      let label = "";
      let occupancyStatus = null;

      for (const [vFn, vWt, vVal] of iterFields(vpBytes)) {
        if (vFn === 1 && vWt === 2) {
          for (const [tFn, tWt, tVal] of iterFields(vVal)) {
            if (tFn === 1 && tWt === 2) tripId = decodeUtf8(tVal);
            else if (tFn === 5 && tWt === 2) routeId = decodeUtf8(tVal);
            else if (tFn === 6 && tWt === 0) directionId = tVal;
          }
        } else if (vFn === 2 && vWt === 2) {
          for (const [pFn, pWt, pVal] of iterFields(vVal)) {
            if (pFn === 1 && pWt === 5) lat = decodeF32(pVal);
            else if (pFn === 2 && pWt === 5) lon = decodeF32(pVal);
            else if (pFn === 3 && pWt === 5) bearingDeg = decodeF32(pVal);
            else if (pFn === 5 && pWt === 5) speedMps = decodeF32(pVal);
          }
        } else if (vFn === 5 && vWt === 0) {
          vpTs = vVal;
        } else if (vFn === 8 && vWt === 2) {
          for (const [dFn, dWt, dVal] of iterFields(vVal)) {
            if (dFn === 1 && dWt === 2) vehicleId = decodeUtf8(dVal);
            else if (dFn === 2 && dWt === 2) label = decodeUtf8(dVal);
          }
        } else if (vFn === 9 && vWt === 0) {
          occupancyStatus = vVal;
        }
      }

      if (lat === null || lon === null) continue;
      if (lat < -90 || lat > 90 || lon < -180 || lon > 180) continue;

      const modeHint = `${routeId} ${label}`.toLowerCase();
      const mode = modeHint.includes("streetcar") ? "streetcar" : "bus";
      vehicles.push({
        id: entityId || vehicleId || tripId,
        vehicle_id: vehicleId,
        label: label || vehicleId,
        route_id: routeId,
        trip_id: tripId,
        direction_id: directionId,
        mode,
        lat: Number(lat.toFixed(6)),
        lon: Number(lon.toFixed(6)),
        bearing_deg: bearingDeg !== null ? Number(bearingDeg.toFixed(1)) : null,
        speed_mps: speedMps !== null ? Number(speedMps.toFixed(2)) : null,
        timestamp: vpTs || feedTs,
        occupancy_status: occupancyStatus,
      });
    }
  }

  return { feed_timestamp: feedTs, all_vehicles: vehicles };
}

function formatScheduleStatus(delaySec) {
  if (delaySec === null || delaySec === undefined) return null;
  if (delaySec >= -60 && delaySec <= 90) return "On time";
  const mins = Math.max(1, Math.round(Math.abs(delaySec) / 60));
  return delaySec > 0 ? `+${mins} min late` : `${mins} min early`;
}

/* ---------------- MARTA Rail helpers & polyline snapping ---------------- */

function parseRailDelaySeconds(delayRaw) {
  const txt = String(delayRaw || "").trim().toUpperCase();
  if (!txt) return null;
  const m = /^(-?)T(-?\d+)S$/.exec(txt);
  if (m) {
    return (m[1] === "-" ? -1 : 1) * parseInt(m[2], 10);
  }
  const n = parseInt(txt, 10);
  return Number.isFinite(n) && String(n) === txt ? n : null;
}

function parseWaitingSeconds(waitingTime, waitingSecondsRaw = "") {
  if (waitingSecondsRaw) {
    const f = Number(waitingSecondsRaw);
    if (Number.isFinite(f)) return Math.max(0, Math.floor(f));
  }
  const txt = String(waitingTime || "").trim().toLowerCase();
  if (!txt || txt.includes("arriving") || txt.includes("boarding")) return 0;
  const m = /(\d+)/.exec(txt);
  if (!m) return 90;
  const val = parseInt(m[1], 10);
  if (txt.includes("sec")) return val;
  if (txt.includes("min") || val <= 30) return val * 60;
  return val;
}

function compassBearingDeg(lat1, lon1, lat2, lon2) {
  const dlat = lat2 - lat1;
  const dlon = (lon2 - lon1) * Math.cos((((lat1 + lat2) * 0.5) * Math.PI) / 180);
  if (Math.abs(dlat) < 1e-9 && Math.abs(dlon) < 1e-9) return 0;
  return ((Math.atan2(dlon, dlat) * 180) / Math.PI + 360) % 360;
}

function polyCumLengthsM(poly) {
  const cum = [0];
  for (let i = 1; i < poly.length; i++) {
    const [lat1, lon1] = poly[i - 1];
    const [lat2, lon2] = poly[i];
    const cosLat = Math.cos((((lat1 + lat2) * 0.5) * Math.PI) / 180);
    const dy = (lat2 - lat1) * 111320;
    const dx = (lon2 - lon1) * 111320 * cosLat;
    cum.push(cum[cum.length - 1] + Math.hypot(dx, dy));
  }
  return cum;
}

function projectPointToPolyS(poly, cum, lat, lon) {
  const cosLat = Math.cos((lat * Math.PI) / 180);
  let bestD2 = Infinity;
  let bestS = 0;
  for (let i = 0; i < poly.length - 1; i++) {
    const ax = poly[i][1] * cosLat;
    const ay = poly[i][0];
    const bx = poly[i + 1][1] * cosLat;
    const by = poly[i + 1][0];
    const px = lon * cosLat;
    const py = lat;
    const dx = bx - ax;
    const dy = by - ay;
    const seg2 = dx * dx + dy * dy;
    const t = seg2 <= 1e-18 ? 0 : Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / seg2));
    const cx = ax + t * dx;
    const cy = ay + t * dy;
    const d2 = (px - cx) ** 2 + (py - cy) ** 2;
    if (d2 < bestD2) {
      bestD2 = d2;
      bestS = cum[i] + t * (cum[i + 1] - cum[i]);
    }
  }
  return bestS;
}

function samplePolyAtS(poly, cum, s, reverseTangent) {
  const total = cum[cum.length - 1];
  const sc = Math.max(0, Math.min(total, s));
  let idx = 0;
  for (let i = 0; i < cum.length - 1; i++) {
    if (sc <= cum[i + 1] || i === cum.length - 2) {
      idx = i;
      break;
    }
  }
  const segLen = cum[idx + 1] - cum[idx];
  const t = segLen <= 1e-9 ? 0 : (sc - cum[idx]) / segLen;
  const [lat1, lon1] = poly[idx];
  const [lat2, lon2] = poly[idx + 1];
  const lat = lat1 + (lat2 - lat1) * t;
  const lon = lon1 + (lon2 - lon1) * t;
  const bearing = reverseTangent
    ? compassBearingDeg(lat2, lon2, lat1, lon1)
    : compassBearingDeg(lat1, lon1, lat2, lon2);
  return [lat, lon, bearing];
}

function longestPoly(polys) {
  if (!Array.isArray(polys) || polys.length === 0) return [];
  let best = polys[0];
  for (let i = 1; i < polys.length; i++) {
    if (polys[i].length > best.length) best = polys[i];
  }
  return best;
}

function interpolateAlongRailShape(railShapes, lineUp, lat1, lon1, lat2, lon2, frac) {
  const poly = longestPoly(railShapes[lineUp]);
  if (!poly || poly.length < 2) return null;
  const cum = polyCumLengthsM(poly);
  const s1 = projectPointToPolyS(poly, cum, lat1, lon1);
  const s2 = projectPointToPolyS(poly, cum, lat2, lon2);
  const s = s1 + (s2 - s1) * frac;
  return samplePolyAtS(poly, cum, s, s2 < s1);
}

async function fetchMartaRail(railUrl, apiKey) {
  const sep = railUrl.includes("?") ? "&" : "?";
  const url = `${railUrl}${sep}apiKey=${encodeURIComponent(apiKey)}`;
  const data = await fetchJson(
    url,
    { "User-Agent": "Mozilla/5.0", Accept: "application/json" },
    6000
  );
  if (!Array.isArray(data)) return [];
  const arrivals = [];
  for (const row of data) {
    if (!row || typeof row !== "object") continue;
    arrivals.push({
      train_id: String(row.TRAIN_ID || "").trim(),
      is_realtime: String(row.IS_REALTIME || "").trim().toLowerCase(),
      line: String(row.LINE || "").trim(),
      direction: String(row.DIRECTION || "").trim(),
      station: String(row.STATION || "").trim(),
      destination: String(row.DESTINATION || "").trim(),
      waiting_time: String(row.WAITING_TIME || "").trim(),
      waiting_seconds_raw: String(row.WAITING_SECONDS || "").trim(),
      delay_raw: String(row.DELAY || "").trim(),
      lat_raw: String(row.LATITUDE || "").trim(),
      lon_raw: String(row.LONGITUDE || "").trim(),
      next_arr: String(row.NEXT_ARR || "").trim(),
      event_time: String(row.EVENT_TIME || "").trim(),
    });
  }
  return arrivals;
}

function interpolateRailTrains(railArrivals, routesData, shapesData, gpsBox) {
  const corridors = (routesData && routesData.rail_corridors) || {};
  const railShapes = (shapesData && shapesData.rail) || {};
  const lineColors = (routesData && routesData.line_colors) || {};

  const corridorIndex = [];
  for (const cdata of Object.values(corridors)) {
    const linesSet = new Set((cdata.lines || []).map((ln) => String(ln).toUpperCase()));
    const stMap = new Map();
    const stations = cdata.stations || [];
    for (let idx = 0; idx < stations.length; idx++) {
      const st = stations[idx];
      stMap.set(String(st.name).toUpperCase().trim(), idx);
      for (const al of st.aliases || []) {
        stMap.set(String(al).toUpperCase().trim(), idx);
      }
    }
    corridorIndex.push([cdata, linesSet, stMap]);
  }

  const bestByTrain = new Map();
  for (const row of railArrivals) {
    const lineUp = String(row.line || "").toUpperCase().trim();
    const dirUp = String(row.direction || "").toUpperCase().trim().slice(0, 1);
    const stUp = String(row.station || "").toUpperCase().trim();
    const trainId = String(row.train_id || "").trim();
    const isRt = String(row.is_realtime || "true").toLowerCase();
    if (!trainId || isRt === "false" || !lineUp || !stUp) continue;

    let matchedC = null;
    let matchedIdx = -1;
    for (const [cdata, linesSet, stMap] of corridorIndex) {
      if (linesSet.has(lineUp) && stMap.has(stUp)) {
        matchedC = cdata;
        matchedIdx = stMap.get(stUp);
        break;
      }
    }
    if (!matchedC) continue;

    const waitS = parseWaitingSeconds(row.waiting_time, row.waiting_seconds_raw);
    const key = `${trainId}|${lineUp}|${dirUp}`;
    const prev = bestByTrain.get(key);
    if (!prev || waitS < prev.waitS) {
      bestByTrain.set(key, { trainId, lineUp, dirUp, waitS, row, cdata: matchedC, targetIdx: matchedIdx });
    }
  }

  const trains = [];
  const segTravelS = 110;
  for (const { trainId, lineUp, dirUp, waitS, row, cdata, targetIdx } of bestByTrain.values()) {
    const stations = cdata.stations || [];
    const segUg = cdata.segment_underground || [];
    if (stations.length === 0) continue;

    const fwd = String(cdata.forward_dir || "").toUpperCase();
    const rev = String(cdata.reverse_dir || "").toUpperCase();
    const prevIdx =
      dirUp === fwd
        ? Math.max(0, targetIdx - 1)
        : dirUp === rev
        ? Math.min(stations.length - 1, targetIdx + 1)
        : targetIdx;

    const stPrev = stations[prevIdx];
    const stTarg = stations[targetIdx];
    const frac = Math.max(0, Math.min(1, 1 - waitS / segTravelS));

    const gpsLat = toFiniteFloat(row.lat_raw);
    const gpsLon = toFiniteFloat(row.lon_raw);
    const hasLiveGps =
      Array.isArray(gpsBox) &&
      gpsBox.length === 4 &&
      gpsLat !== null &&
      gpsLon !== null &&
      gpsLat >= gpsBox[0] &&
      gpsLon >= gpsBox[1] &&
      gpsLat <= gpsBox[2] &&
      gpsLon <= gpsBox[3];

    const bestPoly = longestPoly(railShapes[lineUp]);
    let lat;
    let lon;
    let bearingDeg;

    if (hasLiveGps && bestPoly.length >= 2) {
      const cum = polyCumLengthsM(bestPoly);
      const sGps = projectPointToPolyS(bestPoly, cum, gpsLat, gpsLon);
      const aI = dirUp !== rev ? Math.max(0, targetIdx - 1) : Math.min(stations.length - 1, targetIdx + 1);
      let bI = targetIdx;
      if (aI === bI) {
        bI = dirUp !== rev ? Math.min(stations.length - 1, targetIdx + 1) : Math.max(0, targetIdx - 1);
      }
      const sA = projectPointToPolyS(bestPoly, cum, Number(stations[aI].lat), Number(stations[aI].lon));
      const sB = projectPointToPolyS(bestPoly, cum, Number(stations[bI].lat), Number(stations[bI].lon));
      [lat, lon, bearingDeg] = samplePolyAtS(bestPoly, cum, sGps, sB < sA);
    } else if (prevIdx !== targetIdx) {
      const latA = Number(stPrev.lat);
      const lonA = Number(stPrev.lon);
      const latB = Number(stTarg.lat);
      const lonB = Number(stTarg.lon);
      const snapped = interpolateAlongRailShape(railShapes, lineUp, latA, lonA, latB, lonB, frac);
      if (snapped) {
        [lat, lon, bearingDeg] = snapped;
      } else {
        lat = latA + (latB - latA) * frac;
        lon = lonA + (lonB - lonA) * frac;
        bearingDeg = compassBearingDeg(latA, lonA, latB, lonB);
      }
    } else {
      let aI = Math.max(0, targetIdx - 1);
      let bI = Math.min(stations.length - 1, targetIdx + 1);
      if (dirUp === rev) [aI, bI] = [bI, aI];
      const snapped = interpolateAlongRailShape(
        railShapes,
        lineUp,
        Number(stations[aI].lat),
        Number(stations[aI].lon),
        Number(stations[bI].lat),
        Number(stations[bI].lon),
        targetIdx === bI ? 1 : 0
      );
      if (snapped) {
        [lat, lon, bearingDeg] = snapped;
      } else {
        lat = Number(stTarg.lat);
        lon = Number(stTarg.lon);
        bearingDeg = compassBearingDeg(
          Number(stations[aI].lat),
          Number(stations[aI].lon),
          Number(stations[bI].lat),
          Number(stations[bI].lon)
        );
      }
    }

    let bestStI = targetIdx;
    let bestStD2 = Infinity;
    for (let sIdx = 0; sIdx < stations.length; sIdx++) {
      const stCand = stations[sIdx];
      const d2 = (lat - Number(stCand.lat)) ** 2 + (lon - Number(stCand.lon)) ** 2;
      if (d2 < bestStD2) {
        bestStD2 = d2;
        bestStI = sIdx;
      }
    }
    let isUnderground;
    if (bestStD2 <= 0.0012 ** 2) {
      isUnderground = Boolean(stations[bestStI].underground);
    } else {
      const segI = Math.min(
        Math.max(0, bestStI - (dirUp === fwd ? 1 : 0)),
        Math.max(0, segUg.length - 1)
      );
      isUnderground = segI < segUg.length ? Boolean(segUg[segI]) : Boolean(stTarg.underground);
    }

    const delaySec = parseRailDelaySeconds(row.delay_raw);
    trains.push({
      id: `rail_${trainId}`,
      train_id: trainId,
      mode: "rail",
      line: lineUp,
      line_color: lineColors[lineUp] || "#38BDF8",
      direction: dirUp,
      station: String(stTarg.name),
      destination: String(row.destination || "").trim(),
      waiting_time: String(row.waiting_time || "").trim() || "Arriving",
      waiting_seconds: waitS,
      delay_sec: delaySec,
      schedule_status: formatScheduleStatus(delaySec),
      has_live_gps: hasLiveGps,
      underground: isUnderground,
      lat: Number(lat.toFixed(6)),
      lon: Number(lon.toFixed(6)),
      bearing_deg: Number(bearingDeg.toFixed(1)),
      speed_mps: waitS <= 8 ? 0 : 6.5,
      event_time: String(row.event_time || "").trim(),
    });
  }

  return trains;
}

async function loadTransitStatic(ctx, env, cityId, transitCfg) {
  const tilesOrigin = (
    env && env.TILES_ORIGIN ? String(env.TILES_ORIGIN) : DEFAULT_TILES_ORIGIN
  )
    .trim()
    .replace(/\/+$/, "");
  const staticPath = String(
    (transitCfg && transitCfg.staticPath) || `${cityId}/transit_static.json`
  ).replace(/^\/+/, "");
  const url = `${tilesOrigin}/${staticPath}`;
  const memKey = `${cityId}:${url}`;
  const nowMs = Date.now();
  const memHit = TRANSIT_STATIC_MEM.get(memKey);
  if (memHit && nowMs - memHit.fetchedAtMs < TRANSIT_STATIC_MEM_TTL_MS) {
    TRANSIT_STATIC_MEM.delete(memKey);
    TRANSIT_STATIC_MEM.set(memKey, memHit);
    return memHit.payload;
  }
  try {
    const res = await cachedFetch(
      ctx,
      `transit_static:${cityId}`,
      TTL.transitStatic,
      MAX_STALE.transitStatic,
      () => fetchJson(url, { "User-Agent": DEFAULT_NWS_UA, Accept: "application/json" }, 8000),
      { negTtlSec: TTL.transitStaticNegative }
    );
    if (res && res.payload && typeof res.payload === "object") {
      if (TRANSIT_STATIC_MEM.size >= TRANSIT_STATIC_MEM_MAX) {
        const oldestKey = TRANSIT_STATIC_MEM.keys().next().value;
        TRANSIT_STATIC_MEM.delete(oldestKey);
      }
      TRANSIT_STATIC_MEM.set(memKey, { fetchedAtMs: nowMs, payload: res.payload });
      return res.payload;
    }
    return null;
  } catch (err) {
    logError(`transitStatic(${cityId})`, err);
    return null;
  }
}

/* ---------------- Endpoint handlers ---------------- */

async function handleTransit(ctx, env, cityId, scope) {
  const city = getCityConfig(cityId);
  if (!city) {
    return [400, { ok: false, error: `Unsupported city: ${CITY_ID_RE.test(cityId) ? cityId : "invalid"}` }];
  }
  if (scope !== "bbox") {
    return [400, { ok: false, error: "Invalid scope; only 'bbox' is allowed" }];
  }

  const transitCfg = city.transit;
  if (!transitCfg || !transitCfg.vehiclesUrl) {
    return [
      200,
      {
        ok: true,
        city: cityId,
        unsupported: true,
        source: null,
        fetched_at: Math.floor(Date.now() / 1000),
        cached: false,
        stale: false,
        scope,
        total_metro_count: 0,
        in_area_count: 0,
        rail_configured: false,
        rail_status: "unsupported",
        rail_demo: false,
        vehicles: [],
        rail_arrivals: [],
        trains: [],
      },
    ];
  }

  const staticPromise = loadTransitStatic(ctx, env, cityId, transitCfg);

  const vehiclesPromise = cachedFetch(
    ctx,
    `transit:${cityId}`,
    TTL.transit,
    MAX_STALE.transit,
    async () => {
      const rawPb = await fetchBytes(transitCfg.vehiclesUrl, {}, 8000);
      return decodeGtfsRtVehicles(rawPb);
    },
    { negTtlSec: TTL.transitNegative }
  );

  const tripUpdatesPromise = transitCfg.tripUpdatesUrl
    ? cachedFetch(
        ctx,
        `tripupdates:${cityId}`,
        TTL.transit,
        MAX_STALE.transit,
        async () => {
          const rawTu = await fetchBytes(transitCfg.tripUpdatesUrl, {}, 8000);
          return decodeGtfsRtTripUpdates(rawTu);
        },
        { negTtlSec: TTL.transitNegative }
      ).catch(() => null)
    : Promise.resolve(null);

  const railCfg = transitCfg.rail || null;
  const apiKeyEnv = railCfg && railCfg.apiKeyEnv ? String(railCfg.apiKeyEnv) : "";
  const apiKey = apiKeyEnv && env && env[apiKeyEnv] ? String(env[apiKeyEnv]).trim() : "";
  const railConfigured = Boolean(railCfg && railCfg.url && apiKey);
  const railPromise = railConfigured
    ? cachedFetch(
        ctx,
        `rail:${cityId}`,
        TTL.rail,
        MAX_STALE.rail,
        async () => {
          const arrivals = await fetchMartaRail(railCfg.url, apiKey);
          return { arrivals };
        },
        { negTtlSec: TTL.railNegative }
      ).catch((err) => {
        logError(`rail(${cityId})`, err);
        return { error: true };
      })
    : Promise.resolve(null);

  const [staticData, vRes, tuRes, railRes] = await Promise.all([
    staticPromise,
    vehiclesPromise,
    tripUpdatesPromise,
    railPromise,
  ]);
  const routesData = staticData || null;
  const shapesData = (staticData && staticData.shapes) || null;
  let warning = vRes.warning;

  const routesMap = (routesData && routesData.routes) || {};
  const stopsMap = (routesData && routesData.stops) || {};
  const tuByTrip = (tuRes && tuRes.payload && tuRes.payload.by_trip) || {};
  const tuByVehicle = (tuRes && tuRes.payload && tuRes.payload.by_vehicle) || {};

  const [minLat, minLon, maxLat, maxLon] = city.bbox;
  const nowTs = Math.floor(Date.now() / 1000);
  const allVehicles = vRes.payload.all_vehicles || [];

  const inArea = [];
  for (const v of allVehicles) {
    if (v.lat < minLat || v.lat > maxLat || v.lon < minLon || v.lon > maxLon) continue;
    const rid = String(v.route_id || "");
    const rmeta = routesMap[rid] || {};
    const tu = tuByTrip[v.trip_id] || tuByVehicle[v.vehicle_id] || {};
    const delaySec = tu.delay_sec ?? null;
    const nextStopId = tu.next_stop_id || null;
    const nextStopName = nextStopId ? stopsMap[nextStopId] || null : null;
    const nextStopTime = tu.next_stop_time;
    let nextStopEtaMin = null;
    if (typeof nextStopTime === "number" && nextStopTime >= nowTs - 60 && nextStopTime <= nowTs + 5400) {
      nextStopEtaMin = Math.max(0, Math.round((nextStopTime - nowTs) / 60));
    }
    inArea.push({
      ...v,
      route_short_name: rmeta.short_name || rid || "BUS",
      route_long_name: rmeta.long_name || "",
      route_color: rmeta.color || (v.mode === "streetcar" ? "#F59E0B" : "#38BDF8"),
      mode: rmeta.mode || v.mode || "bus",
      delay_sec: delaySec,
      schedule_status: formatScheduleStatus(delaySec),
      next_stop_id: nextStopId,
      next_stop_name: nextStopName,
      next_stop_eta_min: nextStopEtaMin,
    });
  }

  let railStatus = "unconfigured";
  let railArrivals = [];
  if (railConfigured) {
    if (railRes && !railRes.error && railRes.payload) {
      railArrivals = railRes.payload.arrivals || [];
      railStatus = railArrivals.length > 0 ? "active" : "active_empty";
    } else {
      railStatus = "pending_or_error";
      warning = warning || "Live rail feed temporarily unavailable";
    }
  }

  const trains =
    railArrivals.length > 0
      ? interpolateRailTrains(railArrivals, routesData, shapesData, railCfg ? railCfg.gpsBox : null)
      : [];
  const payload = {
    ok: true,
    city: cityId,
    source: transitCfg.sourceLabel || "GTFS-RT",
    fetched_at: Math.floor(vRes.fetchedAt),
    feed_timestamp: vRes.payload.feed_timestamp ?? null,
    cached: vRes.cached,
    stale: vRes.stale,
    scope,
    total_metro_count: allVehicles.length,
    in_area_count: inArea.length,
    rail_configured: railConfigured,
    rail_status: railStatus,
    rail_demo: false,
    vehicles: inArea,
    rail_arrivals: railArrivals,
    trains,
  };
  if (warning) payload.warning = warning;
  return [200, payload];
}

const BROWSER_UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

const OPENSKY_CAT_MAP = {
  2: "A1",
  3: "A2",
  4: "A3",
  5: "A4",
  6: "A5",
  8: "A7",
};

function parseReadsbAircraft(raw) {
  const acList = [];
  for (const ac of (raw && raw.ac) || []) {
    if (!ac || typeof ac !== "object") continue;
    const lat = toFiniteFloat(ac.lat);
    const lon = toFiniteFloat(ac.lon);
    if (lat === null || lon === null) continue;

    const onGround = ac.alt_baro === "ground";
    const altBaroFt = onGround ? 0 : toFiniteFloat(ac.alt_baro);
    const altGeomFt = toFiniteFloat(ac.alt_geom);
    const altM = onGround
      ? 0
      : Number(((altGeomFt !== null ? altGeomFt : altBaroFt || 0) * 0.3048).toFixed(1));
    const gsKt = toFiniteFloat(ac.gs);
    const speedMps = gsKt !== null ? Number((gsKt * 0.514444).toFixed(2)) : null;
    const trackDeg = toFiniteFloat(ac.track);
    const baroRateFpm = toFiniteFloat(ac.baro_rate ?? ac.geom_rate);
    const callsign = String(ac.flight || ac.r || ac.hex || "").trim();

    acList.push({
      hex: String(ac.hex || "").trim(),
      callsign,
      registration: String(ac.r || "").trim(),
      type: String(ac.t || "").trim(),
      category: String(ac.category || "").trim(),
      lat: Number(lat.toFixed(6)),
      lon: Number(lon.toFixed(6)),
      on_ground: onGround,
      alt_baro_ft: altBaroFt !== null ? Math.round(altBaroFt) : null,
      alt_geom_ft: altGeomFt !== null ? Math.round(altGeomFt) : null,
      alt_m: altM,
      gs_kt: gsKt !== null ? Number(gsKt.toFixed(1)) : null,
      speed_mps: speedMps,
      track_deg: trackDeg !== null ? Number(trackDeg.toFixed(1)) : null,
      baro_rate_fpm: baroRateFpm !== null ? Math.round(baroRateFpm) : null,
    });
  }
  return acList;
}

function parseOpenSkyAircraft(raw) {
  const acList = [];
  for (const st of (raw && raw.states) || []) {
    if (!Array.isArray(st) || st.length < 12) continue;
    const lon = toFiniteFloat(st[5]);
    const lat = toFiniteFloat(st[6]);
    if (lat === null || lon === null) continue;

    const hex = String(st[0] || "").trim();
    const callsign = String(st[1] || hex || "").trim();
    const baroAltM = toFiniteFloat(st[7]);
    const onGround = Boolean(st[8]);
    const velMps = toFiniteFloat(st[9]);
    const trackDeg = toFiniteFloat(st[10]);
    const vertRateMps = toFiniteFloat(st[11]);
    const geoAltM = toFiniteFloat(st[13]);
    const catInt = typeof st[17] === "number" ? st[17] : null;
    let category = (catInt !== null && OPENSKY_CAT_MAP[catInt]) || "";
    if (!category && /^[A-Z]{3}\d/.test(callsign)) {
      category = "A3";
    }

    const altBaroFt = onGround ? 0 : baroAltM !== null ? Math.round(baroAltM * 3.28084) : null;
    const altGeomFt = onGround ? 0 : geoAltM !== null ? Math.round(geoAltM * 3.28084) : null;
    const altM = onGround
      ? 0
      : Number((geoAltM !== null ? geoAltM : baroAltM !== null ? baroAltM : 0).toFixed(1));
    const gsKt = velMps !== null ? Number((velMps * 1.94384).toFixed(1)) : null;
    const speedMps = velMps !== null ? Number(velMps.toFixed(2)) : null;
    const baroRateFpm = vertRateMps !== null ? Math.round(vertRateMps * 196.8504) : null;

    acList.push({
      hex,
      callsign,
      registration: "",
      type: "",
      category,
      lat: Number(lat.toFixed(6)),
      lon: Number(lon.toFixed(6)),
      on_ground: onGround,
      alt_baro_ft: altBaroFt,
      alt_geom_ft: altGeomFt,
      alt_m: altM,
      gs_kt: gsKt,
      speed_mps: speedMps,
      track_deg: trackDeg !== null ? Number(trackDeg.toFixed(1)) : null,
      baro_rate_fpm: baroRateFpm,
    });
  }
  return acList;
}

async function handleAircraft(ctx, env, cityId, rawRadiusNm) {
  const city = getCityConfig(cityId);
  if (!city) {
    return [400, { ok: false, error: `Unsupported city: ${CITY_ID_RE.test(cityId) ? cityId : "invalid"}` }];
  }

  let rad = city.defaultAircraftRadiusNm;
  if (rawRadiusNm !== null && rawRadiusNm !== undefined && rawRadiusNm !== "") {
    const parsed = Number(rawRadiusNm);
    if (!Number.isFinite(parsed)) {
      return [400, { ok: false, error: "Invalid request parameters" }];
    }
    rad = parsed;
  }
  const radInt = Math.round(Math.max(1, Math.min(25, rad)));
  const [lat0, lon0] = city.center;
  const dLat = radInt / 60;
  const dLon = radInt / (60 * Math.max(0.2, Math.cos((lat0 * Math.PI) / 180)));
  const lamin = (lat0 - dLat).toFixed(4);
  const lamax = (lat0 + dLat).toFixed(4);
  const lomin = (lon0 - dLon).toFixed(4);
  const lomax = (lon0 + dLon).toFixed(4);

  const openSkyUa = (env && env.NWS_USER_AGENT ? String(env.NWS_USER_AGENT) : DEFAULT_NWS_UA).trim();
  const providers = [];

  const relayBase = env && env.AIRCRAFT_RELAY_URL ? String(env.AIRCRAFT_RELAY_URL).trim() : "";
  if (relayBase) {
    const sep = relayBase.includes("?") ? "&" : "?";
    const relayUrl = `${relayBase}${sep}city=${encodeURIComponent(cityId)}&lat=${lat0.toFixed(4)}&lon=${lon0.toFixed(4)}&radius_nm=${radInt}`;
    const relayHeaders = { "User-Agent": openSkyUa, Accept: "application/json" };
    const relayToken = env && env.AIRCRAFT_RELAY_TOKEN ? String(env.AIRCRAFT_RELAY_TOKEN).trim() : "";
    if (relayToken) {
      relayHeaders.Authorization = `Bearer ${relayToken}`;
    }
    providers.push({
      source: "relay",
      url: relayUrl,
      headers: relayHeaders,
      parse(raw) {
        if (raw && Array.isArray(raw.aircraft)) {
          return raw.aircraft;
        }
        return parseReadsbAircraft(raw);
      },
    });
  }

  const adsbApiTpl = env && env.ADSB_API_URL ? String(env.ADSB_API_URL).trim() : "";
  if (adsbApiTpl) {
    const apiUrl = adsbApiTpl
      .replaceAll("{lat}", lat0.toFixed(4))
      .replaceAll("{lon}", lon0.toFixed(4))
      .replaceAll("{dist}", String(radInt));
    const apiHeaders = { "User-Agent": openSkyUa, Accept: "application/json" };
    const apiKey = env && env.ADSB_API_KEY ? String(env.ADSB_API_KEY).trim() : "";
    if (apiKey) {
      const apiHeaderName =
        env && env.ADSB_API_HEADER ? String(env.ADSB_API_HEADER).trim() : "X-API-Key";
      apiHeaders[apiHeaderName || "X-API-Key"] = apiKey;
    }
    providers.push({
      source: "adsb_api",
      url: apiUrl,
      headers: apiHeaders,
      parse: parseReadsbAircraft,
    });
  }

  providers.push(
    {
      source: "adsb.fi",
      url: `https://opendata.adsb.fi/api/v3/lat/${lat0.toFixed(4)}/lon/${lon0.toFixed(4)}/dist/${radInt}`,
      headers: { "User-Agent": BROWSER_UA, Accept: "application/json" },
      parse: parseReadsbAircraft,
    },
    {
      source: "adsb.lol",
      url: `https://api.adsb.lol/v2/point/${lat0.toFixed(4)}/${lon0.toFixed(4)}/${radInt}`,
      headers: { "User-Agent": BROWSER_UA, Accept: "application/json" },
      parse: parseReadsbAircraft,
    },
    {
      source: "opensky",
      url: `https://opensky-network.org/api/states/all?lamin=${lamin}&lomin=${lomin}&lamax=${lamax}&lomax=${lomax}&extended=1`,
      headers: { "User-Agent": openSkyUa, Accept: "application/json" },
      parse: parseOpenSkyAircraft,
    }
  );

  let res;
  try {
    res = await cachedFetch(
      ctx,
      `aircraft:${cityId}:${radInt}`,
      TTL.aircraft,
      MAX_STALE.aircraft,
      async () => {
        let lastErr = null;
        for (const prov of providers) {
          try {
            const raw = await fetchJson(prov.url, prov.headers, 4500);
            return { source: prov.source, aircraft: prov.parse(raw) };
          } catch (err) {
            lastErr = err;
            logError(`aircraft:${prov.source}`, err);
          }
        }
        throw lastErr || new Error("Upstream aircraft providers unavailable");
      },
      { negTtlSec: TTL.aircraftUnavailable }
    );
  } catch (err) {
    const fromNeg = Boolean(err && err.fromNegativeCache);
    const fetchedAt =
      fromNeg && typeof err.fetchedAt === "number" ? err.fetchedAt : Date.now() / 1000;
    return [
      200,
      {
        ok: true,
        city: cityId,
        source: "unavailable",
        unavailable: true,
        fetched_at: Math.floor(fetchedAt),
        cached: fromNeg,
        stale: false,
        radius_nm: radInt,
        count: 0,
        aircraft: [],
        warning: "Live ADS-B feed temporarily unavailable",
      },
    ];
  }

  const acOut = res.payload.aircraft || [];
  const payload = {
    ok: true,
    city: cityId,
    source: res.payload.source || "adsb.fi",
    unavailable: false,
    fetched_at: Math.floor(res.fetchedAt),
    cached: res.cached,
    stale: res.stale,
    radius_nm: radInt,
    count: acOut.length,
    aircraft: acOut,
  };
  if (res.warning) payload.warning = res.warning;
  return [200, payload];
}

function classifyWeatherCategory(text) {
  const t = String(text || "").toLowerCase();
  if (["thunder", "storm", "lightning"].some((k) => t.includes(k))) return "storm";
  if (["snow", "sleet", "ice", "freezing", "flurr"].some((k) => t.includes(k))) return "snow";
  if (["rain", "shower", "drizzle", "sprinkle"].some((k) => t.includes(k))) return "rain";
  if (["fog", "mist", "haze", "smoke"].some((k) => t.includes(k))) return "fog";
  if (["overcast", "mostly cloudy", "cloudy"].some((k) => t.includes(k))) return "cloudy";
  if (["partly", "mostly clear", "mostly sunny", "few clouds", "scattered"].some((k) => t.includes(k))) {
    return "partly_cloudy";
  }
  return "clear";
}

function parseWindMphStr(windStr) {
  if (!windStr) return null;
  const nums = String(windStr).match(/\d+(?:\.\d+)?/g);
  if (!nums || nums.length === 0) return null;
  const avg = nums.reduce((acc, s) => acc + Number(s), 0) / nums.length;
  return Number(avg.toFixed(1));
}

async function handleWeather(ctx, env, cityId) {
  const city = getCityConfig(cityId);
  if (!city) {
    return [400, { ok: false, error: `Unsupported city: ${CITY_ID_RE.test(cityId) ? cityId : "invalid"}` }];
  }

  const [lat0, lon0] = city.center;
  const nwsHeaders = {
    "User-Agent": (env && env.NWS_USER_AGENT ? String(env.NWS_USER_AGENT) : DEFAULT_NWS_UA).trim(),
    Accept: "application/geo+json",
  };

  const ptsRes = await cachedFetch(
    ctx,
    `nws_points:${cityId}`,
    TTL.nwsPoints,
    MAX_STALE.nwsPoints,
    async () => {
      const pts = await fetchJson(
        `https://api.weather.gov/points/${lat0.toFixed(4)},${lon0.toFixed(4)}`,
        nwsHeaders,
        8000
      );
      const props = pts.properties || {};
      const stations = [];
      if (props.observationStations) {
        const stJson = await fetchJson(assertNwsUrl(props.observationStations), nwsHeaders, 8000);
        for (const feat of (stJson.features || []).slice(0, 3)) {
          const sp = feat.properties || {};
          const sid = String(sp.stationIdentifier || "").trim();
          if (sid) {
            stations.push({ id: sid, name: String(sp.name || sid).trim() });
          }
        }
      }
      return {
        forecast_hourly_url: props.forecastHourly ? assertNwsUrl(props.forecastHourly) : null,
        stations,
      };
    },
    { negTtlSec: TTL.weatherNegative }
  );

  const ptsMeta = ptsRes.payload;
  const wRes = await cachedFetch(
    ctx,
    `weather:${cityId}`,
    TTL.weather,
    MAX_STALE.weather,
    async () => {
      const hourlyPromise = ptsMeta.forecast_hourly_url
        ? fetchJson(assertNwsUrl(ptsMeta.forecast_hourly_url), nwsHeaders, 8000)
        : Promise.resolve(null);
      const stationList = ptsMeta.stations || [];
      const stationPromises = stationList.map((st) =>
        fetchJson(
          `https://api.weather.gov/stations/${encodeURIComponent(st.id)}/observations/latest`,
          nwsHeaders,
          6000
        ).then((obsJson) => ({ st, obsJson }))
      );
      const [hourlyOutcome, ...stationOutcomes] = await Promise.allSettled([
        hourlyPromise,
        ...stationPromises,
      ]);

      let hourlyPeriod = {};
      if (hourlyOutcome.status === "fulfilled" && hourlyOutcome.value) {
        const periods = (hourlyOutcome.value.properties && hourlyOutcome.value.properties.periods) || [];
        if (periods.length > 0) hourlyPeriod = periods[0];
      }
      const hourlyOk = Boolean(
        hourlyOutcome.status === "fulfilled" &&
          hourlyPeriod &&
          Object.keys(hourlyPeriod).length > 0
      );

      let chosenStation = null;
      let chosenObs = null;
      let fallbackStation = null;
      let fallbackObs = null;

      for (const outcome of stationOutcomes) {
        if (outcome.status !== "fulfilled" || !outcome.value) continue;
        const { st, obsJson } = outcome.value;
        const oprops = (obsJson && obsJson.properties) || {};
        const tempVal = toFiniteFloat(oprops.temperature && oprops.temperature.value);
        const desc = String(oprops.textDescription || "").trim();
        if (tempVal !== null && desc) {
          chosenStation = st;
          chosenObs = oprops;
          break;
        }
        if (tempVal !== null && !fallbackObs) {
          fallbackStation = st;
          fallbackObs = oprops;
        }
      }

      if (!chosenObs && fallbackObs) {
        chosenStation = fallbackStation;
        chosenObs = fallbackObs;
      }

      if (!chosenObs && !hourlyOk) {
        throw new Error("Upstream NWS weather observations and forecast unavailable");
      }

      let tempC = null;
      let tempF = null;
      const obsTempC = toFiniteFloat(chosenObs && chosenObs.temperature && chosenObs.temperature.value);
      if (obsTempC !== null) {
        tempC = Number(obsTempC.toFixed(1));
        tempF = Number(((obsTempC * 9) / 5 + 32).toFixed(1));
      } else {
        const ht = toFiniteFloat(hourlyPeriod.temperature);
        const hUnit = String(hourlyPeriod.temperatureUnit || "F").toUpperCase();
        if (ht !== null && hUnit === "C") {
          tempC = Number(ht.toFixed(1));
          tempF = Number(((ht * 9) / 5 + 32).toFixed(1));
        } else if (ht !== null) {
          tempF = Number(ht.toFixed(1));
          tempC = Number((((ht - 32) * 5) / 9).toFixed(1));
        }
      }

      const obsDesc = String((chosenObs && chosenObs.textDescription) || "").trim();
      const hourlyDesc = String(hourlyPeriod.shortForecast || "").trim();
      const condition = obsDesc || hourlyDesc || "Clear";
      const category = classifyWeatherCategory(condition);

      const obsWindKmh = toFiniteFloat(chosenObs && chosenObs.windSpeed && chosenObs.windSpeed.value);
      const windMph =
        obsWindKmh !== null ? Number((obsWindKmh * 0.621371).toFixed(1)) : parseWindMphStr(hourlyPeriod.windSpeed);

      const obsWindDeg = toFiniteFloat(chosenObs && chosenObs.windDirection && chosenObs.windDirection.value);
      const windDir = obsWindDeg !== null ? Math.round(obsWindDeg) : hourlyPeriod.windDirection || null;

      const precipProb = toFiniteFloat(
        hourlyPeriod.probabilityOfPrecipitation && hourlyPeriod.probabilityOfPrecipitation.value
      );
      const isDaytime = hourlyPeriod.isDaytime;
      const observedAt = (chosenObs && chosenObs.timestamp) || hourlyPeriod.startTime || null;

      return {
        station: chosenStation ? chosenStation.id : null,
        station_name: chosenStation ? chosenStation.name : null,
        condition,
        category,
        temp_f: tempF,
        temp_c: tempC,
        wind_mph: windMph,
        wind_dir: windDir,
        precip_prob: precipProb !== null ? Math.round(precipProb) : null,
        is_daytime: typeof isDaytime === "boolean" ? isDaytime : null,
        observed_at: observedAt,
      };
    },
    { negTtlSec: TTL.weatherNegative }
  );

  const payload = {
    ok: true,
    city: cityId,
    source: "NOAA / National Weather Service",
    fetched_at: Math.floor(wRes.fetchedAt),
    cached: wRes.cached,
    stale: wRes.stale,
    ...wRes.payload,
  };
  if (wRes.warning) payload.warning = wRes.warning;
  return [200, payload];
}

function resolveCityPageRoute(url, env) {
  const siteOrigin = (env && env.SITE_ORIGIN ? String(env.SITE_ORIGIN) : DEFAULT_SITE_ORIGIN)
    .trim()
    .replace(/\/+$/, "");
  const rawPath = url.pathname || "/";
  if (rawPath === "/") {
    const qCity = (url.searchParams.get("city") || "").trim().toLowerCase();
    const chosenId = qCity && getCityConfig(qCity) ? qCity : DEFAULT_CITY_ID;
    const city = getCityConfig(chosenId);
    if (!city) return null;
    return {
      city,
      cityId: chosenId,
      isRoot: true,
      needsTrailingSlashRedirect: false,
      canonicalUrl:
        qCity && qCity !== DEFAULT_CITY_ID
          ? `${siteOrigin}/${encodeURIComponent(chosenId)}`
          : `${siteOrigin}/`,
    };
  }
  const m = /^\/([a-z0-9-]{1,32})(\/?)$/i.exec(rawPath);
  if (!m) return null;
  const slug = m[1].toLowerCase();
  const city = getCityConfig(slug);
  if (!city) return null;
  return {
    city,
    cityId: slug,
    isRoot: false,
    needsTrailingSlashRedirect: m[2] === "/",
    canonicalUrl: `${siteOrigin}/${encodeURIComponent(slug)}`,
  };
}

async function renderCityHtml(request, env, routeInfo) {
  const indexUrl = new URL("/index.html", request.url);
  const assetReq = new Request(indexUrl.toString(), {
    method: request.method,
    headers: request.headers,
  });
  const baseResp = await env.ASSETS.fetch(assetReq);
  if (!baseResp.ok || request.method === "HEAD" || typeof HTMLRewriter === "undefined") {
    const headers = new Headers(baseResp.headers);
    headers.set("Cache-Control", "no-cache");
    return new Response(baseResp.body, {
      status: baseResp.status,
      statusText: baseResp.statusText,
      headers,
    });
  }

  const city = routeInfo.city;
  const siteOrigin = (env && env.SITE_ORIGIN ? String(env.SITE_ORIGIN) : DEFAULT_SITE_ORIGIN)
    .trim()
    .replace(/\/+$/, "");
  const pageTitle = `${city.title} — Interactive Isometric City Map`;
  const desc = String(city.ogDescription || city.aboutDescription || "");
  const ogImg = String(city.ogImage || `${siteOrigin}/og-preview.jpg`);
  const ogAlt = String(city.ogImageAlt || pageTitle);
  const canonical = routeInfo.canonicalUrl;
  const liveFeedsLabel = String(city.liveFeedsLabel || "NOAA / NWS Weather");

  const rewriter = new HTMLRewriter()
    .on("title", {
      element(el) {
        el.setInnerContent(pageTitle);
      },
    })
    .on('meta[name="description"]', {
      element(el) {
        el.setAttribute("content", desc);
      },
    })
    .on('link[rel="canonical"]', {
      element(el) {
        el.setAttribute("href", canonical);
      },
    })
    .on('meta[property="og:url"]', {
      element(el) {
        el.setAttribute("content", canonical);
      },
    })
    .on('meta[property="og:title"], meta[name="twitter:title"]', {
      element(el) {
        el.setAttribute("content", pageTitle);
      },
    })
    .on('meta[property="og:description"], meta[name="twitter:description"]', {
      element(el) {
        el.setAttribute("content", desc);
      },
    })
    .on('meta[property="og:image"], meta[name="twitter:image"]', {
      element(el) {
        el.setAttribute("content", ogImg);
      },
    })
    .on('meta[property="og:image:alt"], meta[name="twitter:image:alt"]', {
      element(el) {
        el.setAttribute("content", ogAlt);
      },
    })
    .on("#city-title-label", {
      element(el) {
        el.setInnerContent(city.title);
      },
    })
    .on("#status-text", {
      element(el) {
        el.setInnerContent(`Loading ${city.name}…`);
      },
    })
    .on("#about-title", {
      element(el) {
        el.setInnerContent(city.title);
      },
    })
    .on("#about-body", {
      element(el) {
        el.setInnerContent(String(city.aboutDescription || desc));
      },
    })
    .on("#about-live-feeds", {
      element(el) {
        el.setInnerContent(liveFeedsLabel);
      },
    });

  const rewritten = rewriter.transform(baseResp);
  const headers = new Headers(rewritten.headers);
  headers.set("Cache-Control", "no-cache");
  headers.set("Vary", "Accept-Encoding");
  return new Response(rewritten.body, {
    status: rewritten.status,
    statusText: rewritten.statusText,
    headers,
  });
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (!path.startsWith("/api/") && path !== "/api") {
      if (request.method === "GET" || request.method === "HEAD") {
        const routeInfo = resolveCityPageRoute(url, env);
        if (routeInfo) {
          if (routeInfo.needsTrailingSlashRedirect) {
            const dest = new URL(`/${encodeURIComponent(routeInfo.cityId)}${url.search}`, url.origin);
            return Response.redirect(dest.toString(), 301);
          }
          return await renderCityHtml(request, env, routeInfo);
        }
      }
      return env.ASSETS.fetch(request);
    }

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: buildApiHeaders(request, env) });
    }
    if (request.method !== "GET") {
      return jsonResponse(request, env, 405, { ok: false, error: "Method not allowed" });
    }

    const cityId = (url.searchParams.get("city") || "atlanta").trim().toLowerCase();

    try {
      if (path === "/api/health") {
        return jsonResponse(request, env, 200, {
          ok: true,
          endpoints: ["/api/health", "/api/transit", "/api/aircraft", "/api/weather"],
          cities: Object.keys(CITIES).sort(),
        });
      }
      if (path === "/api/transit") {
        const scope = (url.searchParams.get("scope") || "bbox").trim().toLowerCase();
        const [status, payload] = await handleTransit(ctx, env, cityId, scope);
        return jsonResponse(request, env, status, payload);
      }
      if (path === "/api/aircraft") {
        const rawRad = url.searchParams.get("radius_nm");
        const [status, payload] = await handleAircraft(ctx, env, cityId, rawRad);
        return jsonResponse(request, env, status, payload);
      }
      if (path === "/api/weather") {
        const [status, payload] = await handleWeather(ctx, env, cityId);
        return jsonResponse(request, env, status, payload);
      }
      return jsonResponse(request, env, 404, { ok: false, error: `Unknown API endpoint: ${path}` });
    } catch (err) {
      logError(path, err);
      const isUpstream = err && /Upstream HTTP|TimeoutError|AbortError|fetch/i.test(`${err.name} ${err.message}`);
      return jsonResponse(
        request,
        env,
        isUpstream ? 502 : 500,
        {
          ok: false,
          error: isUpstream ? "Upstream feed temporarily unavailable" : "Internal proxy error",
        }
      );
    }
  },
};
