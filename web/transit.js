(function () {
  "use strict";

  const POLL_INTERVAL_MS = 15000;
  const FETCH_TIMEOUT_MS = 8000;
  const MAX_BACKOFF_MS = 120000;
  const BLEND_MS = 1800;
  const STALE_DROP_MS = 60000;
  const DEPTH_BIAS_GPS_M = 4.2;
  const MAX_PROJECTED_SHAPES_CACHE = 64;
  const MAX_RAIL_TRACK_CACHE = 16;

  function compareTransitDrawDesc(a, b) {
    return b.proj.camD - a.proj.camD;
  }

  function cacheGetLru(map, key) {
    const val = map.get(key);
    map.delete(key);
    map.set(key, val);
    return val;
  }

  function cacheSetBounded(map, key, value, maxSize) {
    if (map.has(key)) {
      map.delete(key);
    } else if (map.size >= maxSize) {
      const oldestKey = map.keys().next().value;
      map.delete(oldestKey);
    }
    map.set(key, value);
  }

  function loadImage(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.decoding = "async";
      if (/^https?:\/\//i.test(url)) {
        img.crossOrigin = "anonymous";
      }
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error(`Failed to load image: ${url}`));
      img.src = url;
    });
  }

  async function fetchJson(url, timeoutMs = FETCH_TIMEOUT_MS, externalSignal = null) {
    let timerId = 0;
    let signal = null;
    let onExtAbort = null;
    if (typeof AbortController !== "undefined") {
      const controller = new AbortController();
      signal = controller.signal;
      if (externalSignal) {
        if (externalSignal.aborted) {
          controller.abort();
        } else {
          onExtAbort = () => controller.abort();
          externalSignal.addEventListener("abort", onExtAbort, { once: true });
        }
      }
      timerId = window.setTimeout(() => controller.abort(), timeoutMs);
    } else if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
      signal = AbortSignal.timeout(timeoutMs);
    }
    try {
      const opts = signal ? { cache: "no-cache", signal } : { cache: "no-cache" };
      const res = await fetch(url, opts);
      if (!res.ok) {
        throw new Error(`HTTP ${res.status} loading ${url}`);
      }
      return await res.json();
    } finally {
      if (timerId) window.clearTimeout(timerId);
      if (externalSignal && onExtAbort) {
        externalSignal.removeEventListener("abort", onExtAbort);
      }
    }
  }

  function decodeDepthRg(img, depthRes, dMin, dMax) {
    const off = document.createElement("canvas");
    off.width = depthRes;
    off.height = depthRes;
    const octx = off.getContext("2d", { willReadFrequently: true });
    octx.drawImage(img, 0, 0, depthRes, depthRes);
    const data = octx.getImageData(0, 0, depthRes, depthRes).data;
    const depths = new Float32Array(depthRes * depthRes);
    const span = dMax - dMin;
    for (let i = 0, p = 0; i < depths.length; i++, p += 4) {
      const u16 = (data[p] << 8) | data[p + 1];
      depths[i] = dMin + (u16 / 65535.0) * span;
    }
    return depths;
  }

  function roundedRectPath(ctx, x, y, w, h, r) {
    const rad = Math.min(r, w * 0.5, h * 0.5);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.lineTo(x + w - rad, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
    ctx.lineTo(x + w, y + h - rad);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
    ctx.lineTo(x + rad, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
    ctx.lineTo(x, y + rad);
    ctx.quadraticCurveTo(x, y, x + rad, y);
    ctx.closePath();
  }

  function advanceLatLon(lat, lon, bearingDeg, distM) {
    if (!Number.isFinite(bearingDeg) || distM <= 0.1) {
      return { lat, lon };
    }
    const rad = (bearingDeg * Math.PI) / 180.0;
    const dNorth = Math.cos(rad) * distM;
    const dEast = Math.sin(rad) * distM;
    const cosLat = Math.max(0.2, Math.cos((lat * Math.PI) / 180.0));
    return {
      lat: lat + dNorth / 111320.0,
      lon: lon + dEast / (111320.0 * cosLat)
    };
  }

  function escapeRegex(str) {
    return String(str).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function formatStationName(raw, stationAcronyms) {
    let out = String(raw || "")
      .toLowerCase()
      .replace(/\b\w/g, (c) => c.toUpperCase());
    if (Array.isArray(stationAcronyms)) {
      for (let i = 0; i < stationAcronyms.length; i++) {
        const acr = String(stationAcronyms[i] || "").trim();
        if (!acr) continue;
        out = out.replace(new RegExp(`\\b${escapeRegex(acr)}\\b`, "gi"), acr.toUpperCase());
      }
    }
    return out;
  }

  function getRenderedSectorBoxes(cityMeta, padPx) {
    const pad = Number.isFinite(padPx) ? padPx : 0;
    if (
      cityMeta &&
      Array.isArray(cityMeta.rendered_sectors) &&
      cityMeta.rendered_sectors.length > 0 &&
      Number(cityMeta.sector_cells) > 0 &&
      Number(cityMeta.cell_px) > 0
    ) {
      const sectorPx = Number(cityMeta.sector_cells) * Number(cityMeta.cell_px);
      const boxes = [];
      for (let i = 0; i < cityMeta.rendered_sectors.length; i++) {
        const m = /^s_(\d+)_(\d+)$/.exec(String(cityMeta.rendered_sectors[i]));
        if (!m) continue;
        const sx = Number(m[1]);
        const sy = Number(m[2]);
        boxes.push([sx * sectorPx - pad, sy * sectorPx - pad, (sx + 1) * sectorPx + pad, (sy + 1) * sectorPx + pad]);
      }
      if (boxes.length) {
        if (Array.isArray(cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4) {
          const rb = cityMeta.rendered_bounds_px;
          const clipped = [];
          for (let i = 0; i < boxes.length; i++) {
            const b = boxes[i];
            const cx0 = Math.max(b[0], rb[0] - pad);
            const cy0 = Math.max(b[1], rb[1] - pad);
            const cx1 = Math.min(b[2], rb[2] + pad);
            const cy1 = Math.min(b[3], rb[3] + pad);
            if (cx1 > cx0 && cy1 > cy0) clipped.push([cx0, cy0, cx1, cy1]);
          }
          return clipped;
        }
        return boxes;
      }
    }
    if (cityMeta && Array.isArray(cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4) {
      const b = cityMeta.rendered_bounds_px;
      return [[b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad]];
    }
    const c = (cityMeta && cityMeta.canvas_px) || 0;
    return [[0 - pad, 0 - pad, c + pad, c + pad]];
  }

  function pointInAnyBox(px, py, boxes) {
    for (let i = 0; i < boxes.length; i++) {
      const b = boxes[i];
      if (px >= b[0] && px <= b[2] && py >= b[1] && py <= b[3]) return true;
    }
    return false;
  }

  function create(options) {
    const {
      map,
      cityMeta,
      projector,
      baseUrl,
      tileBaseUrl = "",
      cityId,
      transitConfig = null,
      transitStatic = null,
      sharedAssets = null,
      enabled = true,
      onUpdate = null,
      onArrivals = null,
      onSelect = null,
      onUnavailable = null
    } = options;

    if (!map || !cityMeta || !projector || !cityId || (transitConfig && transitConfig.enabled === false)) {
      if (typeof onUnavailable === "function") onUnavailable();
      return null;
    }

    const tc = transitConfig && typeof transitConfig === "object" ? transitConfig : {};
    const agencyLabel = String(tc.agency || "Transit").trim() || "Transit";
    const busLabel = String(tc.busLabel || `${agencyLabel} Bus`).trim();
    const routePrefix = String(tc.routePrefix || `${agencyLabel} Route`).trim();
    const railLabel = String(tc.railLabel || `${agencyLabel} Rail`).trim();
    const streetcarLabel = String(tc.streetcarLabel || "Streetcar").trim();
    const streetcarLoopLabel = String(tc.streetcarLoopLabel || "Streetcar Loop").trim();
    const feedLabel = String(tc.feedLabel || `${agencyLabel} GTFS-Realtime`).trim();
    const shapesUrl = typeof tc.shapesUrl === "string" && tc.shapesUrl.trim() ? tc.shapesUrl.trim() : null;
    const stationAcronyms = Array.isArray(tc.stationAcronyms) ? tc.stationAcronyms : [];

    const renderedSectorBoxes = getRenderedSectorBoxes(cityMeta, 160);
    const clipBoxes = getRenderedSectorBoxes(cityMeta, 0);

    let destroyed = false;
    const lifecycleAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    const lifecycleSignal = lifecycleAbort ? lifecycleAbort.signal : null;
    let isEnabled = Boolean(enabled);
    let isZooming = false;
    let rafId = 0;
    let pollTimer = 0;
    let pollInFlight = false;
    let consecutiveErrors = 0;
    let selectedId = null;

    let spriteSheet = null;
    let spriteMeta = null;
    let depthMeta = null;
    let depthArray = null;
    let routeShapes = null;
    const projectedShapesCache = new Map();
    const railTrackCache = new Map();
    let lastRailArrivals = [];
    let lastTrainLineColors = {};
    let assetsReady = false;
    let hasEverLoaded = false;

    let lastPayloadMeta = {
      busCount: 0,
      streetcarCount: 0,
      railCount: 0,
      railConfigured: false,
      railDemo: false,
      stale: false,
      fetchedAt: null,
      staleAgeS: null
    };

    const tracked = new Map();
    const drawPool = [];
    const drawList = [];
    const hitPool = [];
    const hitTargets = [];

    const pane = map.getPane("transitPane") || map.createPane("transitPane");
    pane.style.zIndex = "365";
    pane.style.pointerEvents = "none";

    const canvas = document.createElement("canvas");
    canvas.className = "tw-transit-canvas";
    pane.appendChild(canvas);
    const ctx = canvas.getContext("2d");

    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let viewW = 0;
    let viewH = 0;
    let lastStyleW = 0;
    let lastStyleH = 0;
    let layoutDirty = true;

    function syncCanvasLayout() {
      if (destroyed) return;
      const size = map.getSize();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      viewW = size.x;
      viewH = size.y;
      const targetW = Math.max(1, Math.round(viewW * dpr));
      const targetH = Math.max(1, Math.round(viewH * dpr));
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      if (viewW !== lastStyleW || viewH !== lastStyleH) {
        canvas.style.width = `${viewW}px`;
        canvas.style.height = `${viewH}px`;
        lastStyleW = viewW;
        lastStyleH = viewH;
      }
      const topLeft = map.containerPointToLayerPoint([0, 0]);
      L.DomUtil.setPosition(canvas, topLeft);
    }

    function clearCanvas() {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }

    function sampleDepth(px, py) {
      if (sharedAssets && typeof sharedAssets.sampleDepth === "function") {
        const d = sharedAssets.sampleDepth(px, py);
        if (d !== null && d !== undefined) return d;
      }
      if (!depthArray || !depthMeta) return Infinity;
      const dRes = depthMeta.depth_res;
      const scale = dRes / depthMeta.canvas_px;
      const ix = Math.min(dRes - 1, Math.max(0, Math.round(px * scale)));
      const iy = Math.min(dRes - 1, Math.max(0, Math.round(py * scale)));
      return depthArray[iy * dRes + ix];
    }

    function getRailTrack(line) {
      if (!routeShapes || !routeShapes.rail) return null;
      const key = String(line || "").toUpperCase();
      if (railTrackCache.has(key)) return cacheGetLru(railTrackCache, key);
      const polys = routeShapes.rail[key];
      if (!Array.isArray(polys) || !polys.length) {
        cacheSetBounded(railTrackCache, key, null, MAX_RAIL_TRACK_CACHE);
        return null;
      }
      let poly = polys[0];
      for (let i = 1; i < polys.length; i++) {
        if (polys[i].length > poly.length) poly = polys[i];
      }
      if (!poly || poly.length < 2) {
        cacheSetBounded(railTrackCache, key, null, MAX_RAIL_TRACK_CACHE);
        return null;
      }
      const cum = [0];
      for (let i = 1; i < poly.length; i++) {
        const lat1 = poly[i - 1][0];
        const lon1 = poly[i - 1][1];
        const lat2 = poly[i][0];
        const lon2 = poly[i][1];
        const cosLat = Math.max(0.2, Math.cos(((lat1 + lat2) * 0.5 * Math.PI) / 180.0));
        const dy = (lat2 - lat1) * 111320.0;
        const dx = (lon2 - lon1) * 111320.0 * cosLat;
        cum.push(cum[i - 1] + Math.hypot(dx, dy));
      }
      const track = { poly, cum, total: cum[cum.length - 1] };
      cacheSetBounded(railTrackCache, key, track, MAX_RAIL_TRACK_CACHE);
      return track;
    }

    function projectToRailS(track, lat, lon, fallbackBearing) {
      const { poly, cum } = track;
      const cosLat = Math.max(0.2, Math.cos((lat * Math.PI) / 180.0));
      const px = lon * cosLat;
      const py = lat;
      let bestD2 = Infinity;
      let bestS = 0;
      let bestIdx = 0;

      for (let i = 0; i < poly.length - 1; i++) {
        const ax = poly[i][1] * cosLat;
        const ay = poly[i][0];
        const bx = poly[i + 1][1] * cosLat;
        const by = poly[i + 1][0];
        const dx = bx - ax;
        const dy = by - ay;
        const seg2 = dx * dx + dy * dy;
        const t = seg2 <= 1e-18 ? 0 : Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / seg2));
        const cx = ax + t * dx;
        const cy = ay + t * dy;
        const d2 = (px - cx) * (px - cx) + (py - cy) * (py - cy);
        if (d2 < bestD2) {
          bestD2 = d2;
          bestS = cum[i] + t * (cum[i + 1] - cum[i]);
          bestIdx = i;
        }
      }

      const dLat = poly[bestIdx + 1][0] - poly[bestIdx][0];
      const dLon = (poly[bestIdx + 1][1] - poly[bestIdx][1]) * cosLat;
      let dirSign = 1;
      if (Number.isFinite(fallbackBearing) && (Math.abs(dLat) > 1e-9 || Math.abs(dLon) > 1e-9)) {
        const fwd = ((Math.atan2(dLon, dLat) * 180) / Math.PI + 360) % 360;
        const diff = Math.abs((((fwd - fallbackBearing) + 540) % 360) - 180);
        dirSign = diff <= 90 ? 1 : -1;
      }
      return { s: bestS, dirSign };
    }

    function sampleRailAtS(track, s, dirSign) {
      const { poly, cum, total } = track;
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
      const aLat = poly[idx][0];
      const aLon = poly[idx][1];
      const bLat = poly[idx + 1][0];
      const bLon = poly[idx + 1][1];
      const lat = aLat + (bLat - aLat) * t;
      const lon = aLon + (bLon - aLon) * t;
      const cosLat = Math.max(0.2, Math.cos((lat * Math.PI) / 180.0));
      const dLat = (bLat - aLat) * (dirSign >= 0 ? 1 : -1);
      const dLon = (bLon - aLon) * cosLat * (dirSign >= 0 ? 1 : -1);
      const bearingDeg = ((Math.atan2(dLon, dLat) * 180) / Math.PI + 360) % 360;
      return { lat, lon, bearingDeg };
    }

    function getCurrentRailS(entry, nowMs) {
      const RAIL_BLEND_MS = 2400;
      const elapsed = Math.max(0, nowMs - entry.updateTs);
      const tBlend = Math.min(1.0, elapsed / RAIL_BLEND_MS);
      const smooth = tBlend * tBlend * (3.0 - 2.0 * tBlend);
      const baseS = entry.prevS + (entry.targetS - entry.prevS) * smooth;
      if (tBlend < 1.0 || !entry.railSpeedMps || entry.railSpeedMps <= 0.2) {
        return baseS;
      }
      const drSec = Math.max(0, (elapsed - RAIL_BLEND_MS) / 1000.0);
      const maxGlide = 95.0;
      const glide = maxGlide * (1.0 - Math.exp(-(drSec * entry.railSpeedMps) / maxGlide));
      return baseS + entry.dirSign * glide;
    }

    function getInterpolatedLatLon(entry, nowMs) {
      if (entry.kind === "rail" && entry.railTrack && Number.isFinite(entry.targetS)) {
        const s = getCurrentRailS(entry, nowMs);
        return sampleRailAtS(entry.railTrack, s, entry.dirSign);
      }

      const elapsed = Math.max(0, nowMs - entry.updateTs);
      const tBlend = Math.min(1.0, elapsed / BLEND_MS);
      const smooth = tBlend * tBlend * (3.0 - 2.0 * tBlend);
      const baseLat = entry.prevLat + (entry.targetLat - entry.prevLat) * smooth;
      const baseLon = entry.prevLon + (entry.targetLon - entry.prevLon) * smooth;

      let pos = { lat: baseLat, lon: baseLon };
      if (tBlend >= 1.0 && Number.isFinite(entry.speedMps) && entry.speedMps > 0.4) {
        const drSec = Math.min(14.0, (elapsed - BLEND_MS) / 1000.0);
        const drDist = Math.min(90.0, entry.speedMps * drSec);
        pos = advanceLatLon(baseLat, baseLon, entry.bearingDeg, drDist);
      }
      return { lat: pos.lat, lon: pos.lon, bearingDeg: entry.bearingDeg };
    }

    function upsertTrackedItem(id, kind, raw, nowMs) {
      const existing = tracked.get(id);
      if (kind === "rail") {
        const track = getRailTrack(raw.line);
        const bearing = Number.isFinite(raw.bearing_deg) ? raw.bearing_deg : 0;
        if (track) {
          const projS = projectToRailS(track, raw.lat, raw.lon, bearing);
          if (existing && existing.railTrack === track && existing.railDirection === raw.direction) {
            const curS = getCurrentRailS(existing, nowMs);
            existing.lastSeenTs = nowMs;
            existing.data = raw;
            // Ignore unchanged track-circuit coordinate so train doesn't reset/rewind
            if (Math.abs(projS.s - existing.lastRawS) < 1.5) {
              if (raw.waiting_seconds <= 8) {
                existing.prevS = curS;
                existing.targetS = curS;
                existing.railSpeedMps = 0;
                existing.updateTs = nowMs;
              }
              return;
            }
            const dtSec = Math.max(5.0, (nowMs - existing.lastRawTs) / 1000.0);
            const obsSpeed = Math.min(16.0, Math.abs(projS.s - existing.lastRawS) / dtSec);
            const forwardDelta = (projS.s - curS) * projS.dirSign;
            existing.lastRawS = projS.s;
            existing.lastRawTs = nowMs;
            existing.dirSign = projS.dirSign;
            existing.bearingDeg = bearing;

            if (forwardDelta < 0 && forwardDelta > -220.0) {
              // Never reverse backward if optimistic glide slightly led the track circuit
              existing.prevS = curS;
              existing.targetS = curS;
              existing.railSpeedMps = 0;
              existing.updateTs = nowMs;
            } else {
              existing.prevS = curS;
              existing.targetS = projS.s;
              existing.railSpeedMps =
                raw.waiting_seconds <= 8
                  ? 0
                  : Math.max(4.5, Math.min(11.5, obsSpeed * 0.75 || 6.0));
              existing.updateTs = nowMs;
            }
            return;
          }

          tracked.set(id, {
            id,
            kind,
            data: raw,
            railTrack: track,
            railDirection: raw.direction,
            prevS: projS.s,
            targetS: projS.s,
            lastRawS: projS.s,
            lastRawTs: nowMs,
            dirSign: projS.dirSign,
            railSpeedMps: raw.waiting_seconds <= 8 ? 0 : 6.0,
            prevLat: raw.lat,
            prevLon: raw.lon,
            targetLat: raw.lat,
            targetLon: raw.lon,
            updateTs: nowMs,
            lastSeenTs: nowMs,
            bearingDeg: bearing,
            speedMps: Number.isFinite(raw.speed_mps) ? raw.speed_mps : 0
          });
          return;
        }
      }

      if (existing) {
        const cur = getInterpolatedLatLon(existing, nowMs);
        existing.prevLat = cur.lat;
        existing.prevLon = cur.lon;
        existing.targetLat = raw.lat;
        existing.targetLon = raw.lon;
        existing.updateTs = nowMs;
        existing.lastSeenTs = nowMs;
        if (Number.isFinite(raw.bearing_deg)) {
          existing.bearingDeg = raw.bearing_deg;
        }
        existing.speedMps = Number.isFinite(raw.speed_mps) ? raw.speed_mps : 0;
        existing.data = raw;
      } else {
        tracked.set(id, {
          id,
          kind,
          data: raw,
          prevLat: raw.lat,
          prevLon: raw.lon,
          targetLat: raw.lat,
          targetLon: raw.lon,
          updateTs: nowMs,
          lastSeenTs: nowMs,
          bearingDeg: Number.isFinite(raw.bearing_deg) ? raw.bearing_deg : 0,
          speedMps: Number.isFinite(raw.speed_mps) ? raw.speed_mps : 0
        });
      }
    }

    function clearPollTimer() {
      if (pollTimer) {
        window.clearTimeout(pollTimer);
        pollTimer = 0;
      }
    }

    function scheduleNextPoll() {
      clearPollTimer();
      if (destroyed || !isEnabled || document.hidden) return;
      const delayMs =
        consecutiveErrors > 0
          ? Math.min(MAX_BACKOFF_MS, POLL_INTERVAL_MS * Math.pow(2, consecutiveErrors))
          : POLL_INTERVAL_MS;
      pollTimer = window.setTimeout(() => {
        pollTimer = 0;
        pollTransit();
      }, delayMs);
    }

    async function pollTransit() {
      if (destroyed || !isEnabled || document.hidden || pollInFlight) return;
      clearPollTimer();
      pollInFlight = true;
      const params = new URLSearchParams(window.location.search);
      const demoParam = params.get("demo_rail") === "1" ? "&demo_rail=1" : "";
      const url = `/api/transit?city=${encodeURIComponent(cityId)}${demoParam}`;
      try {
        const payload = await fetchJson(url, FETCH_TIMEOUT_MS, lifecycleSignal);
        if (destroyed) return;
        if (!payload || !payload.ok) {
          throw new Error("Upstream transit feed returned ok=false");
        }
        if (payload.unsupported) {
          isEnabled = false;
          stopLoop();
          clearPollTimer();
          clearCanvas();
          if (typeof onUnavailable === "function") {
            onUnavailable();
          }
          return;
        }
        hasEverLoaded = true;
        consecutiveErrors = 0;
        const nowMs = performance.now();

        let busCount = 0;
        let streetcarCount = 0;
        const vehicles = payload.vehicles || [];
        for (let i = 0; i < vehicles.length; i++) {
          const v = vehicles[i];
          const id = `v_${v.id || v.vehicle_id || i}`;
          const mode = v.mode === "streetcar" ? "streetcar" : "bus";
          if (mode === "streetcar") streetcarCount++;
          else busCount++;
          upsertTrackedItem(id, mode, v, nowMs);
        }

        const trains = payload.trains || [];
        const lineColorMap = {};
        for (let i = 0; i < trains.length; i++) {
          const tr = trains[i];
          const id = tr.id || `rail_${tr.train_id || i}`;
          if (tr.line && tr.line_color) {
            lineColorMap[String(tr.line).toUpperCase()] = String(tr.line_color);
          }
          upsertTrackedItem(id, "rail", tr, nowMs);
        }
        lastRailArrivals = Array.isArray(payload.rail_arrivals) ? payload.rail_arrivals : [];
        lastTrainLineColors = lineColorMap;

        tracked.forEach((entry, key) => {
          if (nowMs - entry.lastSeenTs > STALE_DROP_MS) {
            tracked.delete(key);
          }
        });

        if (tracked.size > 0) {
          startLoop();
        } else {
          stopLoop();
          clearCanvas();
          hitTargets.length = 0;
        }

        const fetchedAt = Number.isFinite(payload.fetched_at) ? payload.fetched_at : null;
        const isStale = Boolean(payload.stale);
        lastPayloadMeta = {
          busCount,
          streetcarCount,
          railCount: trains.length,
          railConfigured: Boolean(payload.rail_configured),
          railDemo: Boolean(payload.rail_demo),
          stale: isStale,
          fetchedAt,
          staleAgeS:
            isStale && fetchedAt !== null ? Math.max(0, Math.round(Date.now() / 1000 - fetchedAt)) : null
        };

        if (typeof onUpdate === "function") {
          onUpdate(getStats());
        }
        if (typeof onArrivals === "function") {
          onArrivals(lastRailArrivals, lastPayloadMeta);
        }
      } catch (_) {
        if (destroyed) return;
        consecutiveErrors = Math.min(consecutiveErrors + 1, 5);
        if (!hasEverLoaded && consecutiveErrors >= 5) {
          isEnabled = false;
          stopLoop();
          clearPollTimer();
          clearCanvas();
          if (typeof onUnavailable === "function") {
            onUnavailable();
          }
          return;
        }
        // Keep previously cached positions on transient network hiccup
      } finally {
        pollInFlight = false;
        scheduleNextPoll();
      }
    }

    function worldAngleToScreenUnit(worldRad) {
      const proj = cityMeta.camera_projection;
      const dx = proj.dx_per_m;
      const dy = proj.dy_per_m;
      const vx = dx[0] * Math.cos(worldRad) + dy[0] * Math.sin(worldRad);
      const vy = dx[1] * Math.cos(worldRad) + dy[1] * Math.sin(worldRad);
      const mag = Math.hypot(vx, vy) || 1;
      return { ux: vx / mag, uy: vy / mag };
    }

    function drawTrainGraphic(sx, sy, worldRad, scaleZ, lineColor, underground, isSelected) {
      const { ux, uy } = worldAngleToScreenUnit(worldRad);
      const nx = -uy;
      const ny = ux;
      const carLen = Math.max(11, 14.0 * scaleZ);
      const carWid = Math.max(4.5, 4.6 * scaleZ);
      const gap = Math.max(1.8, 2.2 * scaleZ);
      const halfSpan = carLen + gap * 0.5;

      ctx.save();
      ctx.globalAlpha = underground ? 0.72 : 1.0;

      if (isSelected) {
        ctx.beginPath();
        ctx.arc(sx, sy, halfSpan + 6, 0, Math.PI * 2);
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 2.4;
        ctx.stroke();
      }

      const angle = Math.atan2(uy, ux);
      ctx.translate(sx, sy);
      ctx.rotate(angle);

      const offsets = [-(carLen * 0.5 + gap * 0.5), carLen * 0.5 + gap * 0.5];
      for (let i = 0; i < offsets.length; i++) {
        const cx = offsets[i];
        const x0 = cx - carLen * 0.5;
        const y0 = -carWid * 0.5;

        if (!underground) {
          ctx.fillStyle = "rgba(15, 23, 42, 0.35)";
          roundedRectPath(ctx, x0 + 1.5, y0 + 2.5, carLen, carWid, 2.2);
          ctx.fill();
        }

        roundedRectPath(ctx, x0, y0, carLen, carWid, 2.2);
        ctx.fillStyle = underground ? "#cbd5e1" : "#e2e8f0";
        ctx.fill();

        ctx.strokeStyle = underground ? "#818cf8" : "#0f172a";
        ctx.lineWidth = underground ? 1.5 : 1.4;
        if (underground) ctx.setLineDash([3, 2]);
        ctx.stroke();
        ctx.setLineDash([]);

        // Line-color roof & side stripe
        ctx.fillStyle = lineColor;
        ctx.fillRect(x0 + 1.4, -carWid * 0.24, carLen - 2.8, carWid * 0.48);
      }

      // Connector coupler
      ctx.fillStyle = "#334155";
      ctx.fillRect(-gap * 0.6, -carWid * 0.2, gap * 1.2, carWid * 0.4);
      ctx.restore();
      void nx;
      void ny;
    }

    function drawBusCallout(sx, sy, label, accentColor, isSelected, compact, outBox) {
      ctx.save();
      ctx.font = compact ? "700 9.5px ui-monospace, SFMono-Regular, Menlo, monospace" : "700 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      const padX = compact ? 4.5 : 6;
      const h = compact ? 15 : 18;
      const textW = ctx.measureText(label).width;
      const w = Math.max(compact ? 18 : 22, textW + padX * 2);
      const x = sx - w * 0.5;
      const y = sy - h;

      // Shadow
      ctx.fillStyle = "rgba(2, 6, 23, 0.45)";
      roundedRectPath(ctx, x, y + 1.5, w, h, 4.5);
      ctx.fill();

      // Pill body
      roundedRectPath(ctx, x, y, w, h, 4.5);
      ctx.fillStyle = "rgba(15, 23, 42, 0.94)";
      ctx.fill();
      ctx.lineWidth = isSelected ? 2.0 : 1.4;
      ctx.strokeStyle = isSelected ? "#fde047" : accentColor;
      ctx.stroke();

      // Tiny downward pointer
      ctx.beginPath();
      ctx.moveTo(sx - 3.5, y + h);
      ctx.lineTo(sx + 3.5, y + h);
      ctx.lineTo(sx, y + h + 4);
      ctx.closePath();
      ctx.fillStyle = isSelected ? "#fde047" : accentColor;
      ctx.fill();

      ctx.fillStyle = "#f8fafc";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, sx, y + h * 0.5 + 0.5);
      ctx.restore();

      const box = outBox || { x: 0, y: 0, w: 0, h: 0 };
      box.x = x;
      box.y = y;
      box.w = w;
      box.h = h + 4;
      return box;
    }

    function drawRailCallout(sx, sy, line, lineColor, underground, isSelected, compact, outBox) {
      ctx.save();
      const lineText = compact ? line[0] : line;
      const ugText = compact ? "UG" : "Underground";
      ctx.font = compact ? "700 9.5px ui-monospace, SFMono-Regular, Menlo, monospace" : "700 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";

      const padX = compact ? 5 : 6.5;
      const h = compact ? 16 : 19;
      const lineW = ctx.measureText(lineText).width + padX * 2;
      let ugW = 0;
      if (underground) {
        ctx.font = compact ? "600 9px ui-sans-serif, system-ui, sans-serif" : "600 10px ui-sans-serif, system-ui, sans-serif";
        ugW = ctx.measureText(ugText).width + (compact ? 7 : 10);
      }
      const totalW = lineW + ugW;
      const x = sx - totalW * 0.5;
      const y = sy - h;

      // Shadow
      ctx.fillStyle = "rgba(2, 6, 23, 0.48)";
      roundedRectPath(ctx, x, y + 1.5, totalW, h, 5);
      ctx.fill();

      // Clip unified pill
      ctx.save();
      roundedRectPath(ctx, x, y, totalW, h, 5);
      ctx.clip();

      ctx.fillStyle = lineColor;
      ctx.fillRect(x, y, lineW, h);

      if (underground) {
        ctx.fillStyle = "rgba(23, 22, 54, 0.96)";
        ctx.fillRect(x + lineW, y, ugW, h);
      }
      ctx.restore();

      // Outer border
      roundedRectPath(ctx, x, y, totalW, h, 5);
      ctx.lineWidth = isSelected ? 2.1 : 1.4;
      ctx.strokeStyle = isSelected ? "#fde047" : underground ? "#818cf8" : "rgba(255,255,255,0.65)";
      ctx.stroke();

      // Pointer
      ctx.beginPath();
      ctx.moveTo(sx - 3.5, y + h);
      ctx.lineTo(sx + 3.5, y + h);
      ctx.lineTo(sx, y + h + 4);
      ctx.closePath();
      ctx.fillStyle = isSelected ? "#fde047" : underground ? "#818cf8" : lineColor;
      ctx.fill();

      // Text
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.font = compact ? "700 9.5px ui-monospace, SFMono-Regular, Menlo, monospace" : "700 10.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillStyle = line === "GOLD" ? "#111827" : "#ffffff";
      ctx.fillText(lineText, x + lineW * 0.5, y + h * 0.5 + 0.5);

      if (underground) {
        ctx.font = compact ? "600 9px ui-sans-serif, system-ui, sans-serif" : "600 10px ui-sans-serif, system-ui, sans-serif";
        ctx.fillStyle = "#c7d2fe";
        ctx.fillText(ugText, x + lineW + ugW * 0.5, y + h * 0.5 + 0.5);
      }
      ctx.restore();

      const box = outBox || { x: 0, y: 0, w: 0, h: 0 };
      box.x = x;
      box.y = y;
      box.w = totalW;
      box.h = h + 4;
      return box;
    }

    function buildSelectPayload(entry, proj) {
      const d = entry.data;
      if (entry.kind === "rail") {
        const lineName = `${d.line.charAt(0)}${d.line.slice(1).toLowerCase()} Line`;
        const dirWord = { N: "Northbound", S: "Southbound", E: "Eastbound", W: "Westbound" }[d.direction] || d.direction;
        const stFmt = formatStationName(d.station, stationAcronyms);
        const ugTag = d.underground ? "Underground tunnel" : "Above-ground corridor";
        const eta = d.waiting_time || "Live";
        const schedPart = d.schedule_status ? ` · ${d.schedule_status}` : "";
        return {
          id: entry.id,
          kind: "transit",
          transitMode: "rail",
          underground: Boolean(d.underground),
          lineColor: d.line_color,
          name: `${lineName} · Train ${d.train_id}`,
          category: d.underground ? `${railLabel} · Underground` : railLabel,
          metaLine: `${dirWord}${d.destination ? ` to ${d.destination}` : ""}${schedPart} · ${eta} @ ${stFmt}`,
          description: `Live ${railLabel} ${lineName} track-circuit telemetry (${ugTag}).`,
          px: proj.px,
          py: proj.py
        };
      }

      const isSc = entry.kind === "streetcar";
      const routeNum = d.route_short_name || d.route_id || "Bus";
      const routeTitle = isSc ? streetcarLabel : `${routePrefix} ${routeNum}`;
      const spdMph = Number.isFinite(d.speed_mps) ? `${Math.round(d.speed_mps * 2.23694)} mph` : null;
      const metaParts = [isSc ? streetcarLoopLabel : `Bus #${d.label || d.vehicle_id || d.id}`];
      if (d.schedule_status) metaParts.push(d.schedule_status);
      if (spdMph) metaParts.push(spdMph);
      if (d.route_long_name && !isSc) metaParts.push(d.route_long_name);

      let nextStopPhrase = "";
      if (d.next_stop_name) {
        const etaTag =
          typeof d.next_stop_eta_min === "number"
            ? d.next_stop_eta_min <= 0
              ? "Due"
              : `${d.next_stop_eta_min} min`
            : "";
        nextStopPhrase = `Next stop: ${d.next_stop_name}${etaTag ? ` (${etaTag})` : ""}. `;
      }

      return {
        id: entry.id,
        kind: "transit",
        transitMode: entry.kind,
        underground: false,
        lineColor: d.route_color || (isSc ? "#f59e0b" : "#38bdf8"),
        name: routeTitle,
        category: isSc ? streetcarLabel : busLabel,
        metaLine: metaParts.join(" · "),
        description: isSc
          ? `${nextStopPhrase}Live ${streetcarLabel} GPS position via ${feedLabel} feed.`
          : `${nextStopPhrase}Live ${busLabel} GPS position${d.route_long_name ? ` along ${d.route_long_name}` : ""} (${feedLabel}).`,
        px: proj.px,
        py: proj.py
      };
    }

    function getProjectedRoutePolys(entry) {
      if (!routeShapes || !entry || !entry.data) return null;
      const d = entry.data;
      const cacheKey =
        entry.kind === "rail"
          ? `rail:${String(d.line || "").toUpperCase()}`
          : `route:${String(d.route_id || "")}`;
      if (projectedShapesCache.has(cacheKey)) {
        return cacheGetLru(projectedShapesCache, cacheKey);
      }

      const rawPolys =
        entry.kind === "rail"
          ? (routeShapes.rail || {})[String(d.line || "").toUpperCase()]
          : (routeShapes.routes || {})[String(d.route_id || "")];

      if (!Array.isArray(rawPolys) || !rawPolys.length) {
        cacheSetBounded(projectedShapesCache, cacheKey, null, MAX_PROJECTED_SHAPES_CACHE);
        return null;
      }

      const projected = [];
      for (let i = 0; i < rawPolys.length; i++) {
        const poly = rawPolys[i];
        if (!Array.isArray(poly) || poly.length < 2) continue;
        const pts = [];
        for (let j = 0; j < poly.length; j++) {
          const p = projector.projectLatLon(poly[j][0], poly[j][1]);
          pts.push([p.px, p.py]);
        }
        projected.push(pts);
      }
      const res = projected.length ? projected : null;
      cacheSetBounded(projectedShapesCache, cacheKey, res, MAX_PROJECTED_SHAPES_CACHE);
      return res;
    }

    function drawSelectedRouteHighlight(selectedEntry, originPt, scaleZ, nowMs) {
      const polys = getProjectedRoutePolys(selectedEntry);
      if (!polys || !polys.length) return;
      const d = selectedEntry.data || {};
      const accent =
        selectedEntry.kind === "rail"
          ? d.line_color || "#38bdf8"
          : d.route_color || (selectedEntry.kind === "streetcar" ? "#f59e0b" : "#38bdf8");

      const haloW = Math.max(5.5, Math.min(9.5, 7.2 * Math.sqrt(scaleZ * 2)));
      const coreW = Math.max(2.6, Math.min(4.8, 3.6 * Math.sqrt(scaleZ * 2)));

      ctx.save();
      // Clip route ribbon cleanly to the rendered sector bounds
      ctx.beginPath();
      for (let i = 0; i < clipBoxes.length; i++) {
        const cb = clipBoxes[i];
        ctx.rect(
          originPt.x + cb[0] * scaleZ,
          originPt.y + cb[1] * scaleZ,
          (cb[2] - cb[0]) * scaleZ,
          (cb[3] - cb[1]) * scaleZ
        );
      }
      ctx.clip();

      ctx.lineJoin = "round";
      ctx.lineCap = "round";

      // Pass A: Dark contrast halo
      ctx.strokeStyle = "rgba(15, 23, 42, 0.72)";
      ctx.lineWidth = haloW;
      ctx.beginPath();
      for (let i = 0; i < polys.length; i++) {
        const pts = polys[i];
        for (let j = 0; j < pts.length; j++) {
          const sx = originPt.x + pts[j][0] * scaleZ;
          const sy = originPt.y + pts[j][1] * scaleZ;
          if (j === 0) ctx.moveTo(sx, sy);
          else ctx.lineTo(sx, sy);
        }
      }
      ctx.stroke();

      // Pass B: Route-colored core ribbon
      ctx.strokeStyle = accent;
      ctx.lineWidth = coreW;
      ctx.globalAlpha = 0.92;
      ctx.stroke();

      // Pass C: Subtle animated highlight dashes
      ctx.strokeStyle = "rgba(255, 255, 255, 0.55)";
      ctx.lineWidth = Math.max(1.2, coreW * 0.42);
      ctx.setLineDash([7, 11]);
      ctx.lineDashOffset = -(nowMs * 0.02);
      ctx.stroke();
      ctx.restore();
    }

    function drawFrame() {
      if (!assetsReady) return;
      if (layoutDirty) {
        syncCanvasLayout();
        layoutDirty = false;
      }
      clearCanvas();
      hitTargets.length = 0;

      if (!isEnabled || isZooming) return;

      const nowMs = performance.now();
      const maxZ = cityMeta.max_zoom;
      const z = map.getZoom();
      const scaleZ = Math.pow(2, z - maxZ);
      const originPt = map.latLngToContainerPoint(map.unproject([0, 0], maxZ));

      const zOff = maxZ - z;
      const baseDraw = spriteMeta.ortho_scale_m * (cityMeta.canvas_px / cityMeta.world_span_m) * scaleZ;
      const zoomBoost = zOff >= 3 ? 1.68 : zOff >= 2 ? 1.48 : 1.35;
      const drawPx = Math.max(12, baseDraw * zoomBoost * 1.15);
      const halfDraw = drawPx * 0.5;
      const cullMargin = Math.max(64, drawPx + 32);
      const compactLabels = zOff >= 3;

      const cols = spriteMeta.cols;
      const cellPx = spriteMeta.cell_px;
      const angleStep = spriteMeta.angle_step_rad || (Math.PI * 2) / cols;

      const hasDepth = Boolean(depthArray || (sharedAssets && typeof sharedAssets.sampleDepth === "function"));
      drawList.length = 0;
      let drawCount = 0;
      tracked.forEach((entry) => {
        const pos = getInterpolatedLatLon(entry, nowMs);
        const proj = projector.projectLatLon(pos.lat, pos.lon);
        if (!pointInAnyBox(proj.px, proj.py, renderedSectorBoxes)) {
          return;
        }
        const sx = originPt.x + proj.px * scaleZ;
        const sy = originPt.y + proj.py * scaleZ;
        if (sx < -cullMargin || sx > viewW + cullMargin || sy < -cullMargin || sy > viewH + cullMargin) {
          return;
        }

        let occluded = false;
        if (entry.kind !== "rail" && hasDepth) {
          const dVal = sampleDepth(proj.px, proj.py);
          if (Number.isFinite(dVal)) {
            const cmpD = projector.camDepthForMeta
              ? projector.camDepthForMeta(proj.camD, proj.py, depthMeta)
              : proj.camD;
            occluded = cmpD > dVal + DEPTH_BIAS_GPS_M;
          }
        }

        const worldRad = projector.bearingDegToWorldRad(
          Number.isFinite(pos.bearingDeg) ? pos.bearingDeg : entry.bearingDeg
        );
        let slot = drawPool[drawCount];
        if (!slot) {
          slot = { entry: null, proj: null, sx: 0, sy: 0, worldRad: 0, occluded: false };
          drawPool.push(slot);
        }
        slot.entry = entry;
        slot.proj = proj;
        slot.sx = sx;
        slot.sy = sy;
        slot.worldRad = worldRad;
        slot.occluded = occluded;
        drawList.push(slot);
        drawCount++;
      });

      drawList.sort(compareTransitDrawDesc);

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.imageSmoothingEnabled = true;

      // Pass 0: Selected route highlight polyline (drawn beneath vehicles)
      if (selectedId && tracked.has(selectedId)) {
        drawSelectedRouteHighlight(tracked.get(selectedId), originPt, scaleZ, nowMs);
      }

      // Pass 1: Vehicles & trains
      for (let i = 0; i < drawList.length; i++) {
        const item = drawList[i];
        const isSel = item.entry.id === selectedId;
        if (item.entry.kind === "rail") {
          drawTrainGraphic(
            item.sx,
            item.sy,
            item.worldRad,
            scaleZ,
            item.entry.data.line_color || "#38bdf8",
            Boolean(item.entry.data.underground),
            isSel
          );
          continue;
        }

        const row = item.entry.kind === "streetcar" ? 7 : 6;
        const col = ((Math.round(item.worldRad / angleStep) % cols) + cols) % cols;
        ctx.save();
        ctx.globalAlpha = item.occluded ? 0.28 : 1.0;

        if (!item.occluded || isSel) {
          ctx.beginPath();
          ctx.arc(item.sx, item.sy + 1, Math.max(5, drawPx * 0.26), 0, Math.PI * 2);
          ctx.strokeStyle = isSel
            ? "#fde047"
            : item.entry.kind === "streetcar"
            ? "rgba(245, 158, 11, 0.85)"
            : "rgba(56, 189, 248, 0.85)";
          ctx.lineWidth = isSel ? 2.2 : 1.5;
          ctx.stroke();
        }

        ctx.drawImage(
          spriteSheet,
          col * cellPx,
          row * cellPx,
          cellPx,
          cellPx,
          item.sx - halfDraw,
          item.sy - halfDraw,
          drawPx,
          drawPx
        );
        ctx.restore();
      }

      // Pass 2: Callout pills (drawn above sprites for readability)
      let hitCount = 0;
      for (let i = 0; i < drawList.length; i++) {
        const item = drawList[i];
        const isSel = item.entry.id === selectedId;
        if (item.occluded && !isSel) continue;

        let h = hitPool[hitCount];
        if (!h) {
          h = { id: "", sx: 0, sy: 0, pillBox: { x: 0, y: 0, w: 0, h: 0 }, entry: null, proj: null };
          hitPool.push(h);
        }

        if (item.entry.kind === "rail") {
          const d = item.entry.data;
          drawRailCallout(
            item.sx,
            item.sy - Math.max(9, 10 * scaleZ),
            d.line || "RAIL",
            d.line_color || "#38bdf8",
            Boolean(d.underground),
            isSel,
            compactLabels,
            h.pillBox
          );
        } else {
          const d = item.entry.data;
          const label = d.route_short_name || d.route_id || "BUS";
          const accent = item.entry.kind === "streetcar" ? "#f59e0b" : "#38bdf8";
          drawBusCallout(
            item.sx,
            item.sy - Math.max(8, drawPx * 0.34),
            label,
            accent,
            isSel,
            compactLabels,
            h.pillBox
          );
        }

        h.id = item.entry.id;
        h.sx = item.sx;
        h.sy = item.sy;
        h.entry = item.entry;
        h.proj = item.proj;
        hitTargets.push(h);
        hitCount++;
      }
    }

    function shouldAnimate() {
      return !destroyed && isEnabled && !isZooming && !document.hidden && assetsReady && tracked.size > 0;
    }

    function stopLoop() {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }

    function startLoop() {
      if (!rafId && shouldAnimate()) {
        rafId = window.requestAnimationFrame(tick);
      }
    }

    function tick() {
      rafId = 0;
      if (!shouldAnimate()) return;
      drawFrame();
      if (shouldAnimate()) {
        rafId = window.requestAnimationFrame(tick);
      }
    }

    function onMapClick(evt) {
      if (!isEnabled || !hitTargets.length) return;
      const pt = evt.containerPoint;
      let best = null;
      let bestDist = Infinity;

      for (let i = hitTargets.length - 1; i >= 0; i--) {
        const h = hitTargets[i];
        const pb = h.pillBox;
        const inPill =
          pb &&
          pt.x >= pb.x - 6 &&
          pt.x <= pb.x + pb.w + 6 &&
          pt.y >= pb.y - 6 &&
          pt.y <= pb.y + pb.h + 6;
        const dSprite = Math.hypot(pt.x - h.sx, pt.y - h.sy);
        if (inPill || dSprite <= 16) {
          const score = inPill ? 0 : dSprite;
          if (score < bestDist) {
            bestDist = score;
            best = h;
          }
        }
      }

      if (best) {
        selectedId = best.id;
        drawFrame();
        if (typeof onSelect === "function") {
          onSelect(buildSelectPayload(best.entry, best.proj));
        }
      }
    }

    function onZoomStart() {
      isZooming = true;
      stopLoop();
      clearCanvas();
    }

    function onZoomEnd() {
      isZooming = false;
      layoutDirty = true;
      if (isEnabled) {
        drawFrame();
        startLoop();
      }
    }

    function onMoveOrResize() {
      layoutDirty = true;
      if (!isZooming) {
        startLoop();
      }
    }

    function onVisibilityChange() {
      if (document.hidden) {
        stopLoop();
        clearPollTimer();
      } else if (isEnabled) {
        consecutiveErrors = 0;
        pollTransit();
        startLoop();
      }
    }

    function getStats() {
      return {
        enabled: isEnabled,
        assetsReady,
        shapesLoaded: Boolean(routeShapes),
        inFlight: pollInFlight,
        consecutiveErrors,
        pollTimerActive: Boolean(pollTimer),
        ...lastPayloadMeta
      };
    }

    map.on("zoomstart", onZoomStart);
    map.on("zoomend", onZoomEnd);
    map.on("move", onMoveOrResize);
    map.on("viewreset", onMoveOrResize);
    map.on("resize", onMoveOrResize);
    map.on("click", onMapClick);
    document.addEventListener("visibilitychange", onVisibilityChange);

    if (window.MiniCitiesGeo && typeof window.MiniCitiesGeo.isDebugEnabled === "function" && window.MiniCitiesGeo.isDebugEnabled()) {
      window.__miniCitiesTransitStats = getStats;
    }

    const v = encodeURIComponent(
      window.MiniCitiesGeo && typeof window.MiniCitiesGeo.getAssetVersion === "function"
        ? window.MiniCitiesGeo.getAssetVersion()
        : "0"
    );
    const tv = encodeURIComponent((cityMeta && cityMeta.tiles_version) || v);

    const shapesPromise =
      transitStatic && typeof transitStatic === "object" && transitStatic.shapes
        ? Promise.resolve(transitStatic.shapes)
        : typeof tc.staticFile === "string" && tc.staticFile.trim()
        ? fetchJson(
            `${String(tileBaseUrl || baseUrl || "").replace(/\/+$/, "")}/${tc.staticFile
              .trim()
              .replace(/^\/+/, "")}?v=${v}`,
            FETCH_TIMEOUT_MS,
            lifecycleSignal
          )
            .then((d) => (d && d.shapes ? d.shapes : null))
            .catch(() => null)
        : shapesUrl
        ? fetchJson(`${shapesUrl}?v=${v}`, FETCH_TIMEOUT_MS, lifecycleSignal).catch(() => null)
        : Promise.resolve(null);

    const loadAssetsPromise = sharedAssets
      ? Promise.all([
          sharedAssets.spriteMeta,
          sharedAssets.spriteSheet,
          sharedAssets.depth,
          sharedAssets.manifest ? sharedAssets.manifest.catch(() => null) : Promise.resolve(null),
          shapesPromise
        ]).then(([sMeta, sheetImg, depthObj, manifestObj, shapesData]) => [
          sMeta,
          sheetImg,
          depthObj || (manifestObj ? { meta: manifestObj, array: null } : null),
          shapesData
        ])
      : Promise.all([
          fetchJson(`/sprites/vehicles_meta.json?v=${v}`, FETCH_TIMEOUT_MS, lifecycleSignal),
          loadImage(`/sprites/vehicles_sheet.png?v=${v}`),
          fetchJson(`${baseUrl}/traffic.json?v=${tv}`, FETCH_TIMEOUT_MS, lifecycleSignal).catch(() => null),
          shapesPromise
        ]).then(async ([sMeta, sheetImg, tData, shapesData]) => {
          let depthObj = null;
          if (tData && tData.depth_map) {
            try {
              const depthImg = await loadImage(`${baseUrl}/${tData.depth_map}?v=${tv}`);
              depthObj = {
                meta: tData,
                array: decodeDepthRg(
                  depthImg,
                  tData.depth_res,
                  tData.depth_min_m,
                  tData.depth_max_m
                )
              };
            } catch (_) {
              depthObj = null;
            }
          }
          return [sMeta, sheetImg, depthObj, shapesData];
        });

    loadAssetsPromise
      .then(async ([sMeta, sheetImg, depthObj, shapesData]) => {
        if (destroyed) return;
        spriteMeta = sMeta;
        spriteSheet = sheetImg;
        routeShapes = shapesData;
        if (depthObj && depthObj.meta) {
          depthMeta = depthObj.meta;
          depthArray = depthObj.array || null;
        }
        assetsReady = true;
        layoutDirty = true;
        if (isEnabled && !document.hidden) {
          await pollTransit();
          drawFrame();
          startLoop();
        }
      })
      .catch(() => {
        if (destroyed) return;
        isEnabled = false;
        stopLoop();
        clearCanvas();
        if (typeof onUnavailable === "function") {
          onUnavailable();
        }
      });

    return {
      setEnabled(flag) {
        isEnabled = Boolean(flag);
        if (!isEnabled) {
          stopLoop();
          clearPollTimer();
          clearCanvas();
        } else {
          layoutDirty = true;
          consecutiveErrors = 0;
          pollTransit();
          drawFrame();
          startLoop();
        }
      },
      isEnabled() {
        return isEnabled;
      },
      clearSelection() {
        selectedId = null;
        drawFrame();
      },
      getStationArrivals(stationRecord) {
        if (!stationRecord || !lastRailArrivals.length) return [];
        const normKey = (raw) =>
          String(raw || "")
            .toUpperCase()
            .replace(/[^A-Z0-9]+/g, " ")
            .replace(/\s+STATION$/, "")
            .trim();
        const keys = new Set();
        if (Array.isArray(stationRecord.matchKeys)) {
          stationRecord.matchKeys.forEach((k) => {
            const nk = normKey(k);
            if (nk) keys.add(nk);
          });
        }
        if (stationRecord.name) keys.add(normKey(stationRecord.name));
        if (Array.isArray(stationRecord.aliases)) {
          stationRecord.aliases.forEach((a) => {
            const nk = normKey(a);
            if (nk) keys.add(nk);
          });
        }
        if (!keys.size) return [];

        const lineColorLookup =
          stationRecord.lineColorMap && typeof stationRecord.lineColorMap === "object"
            ? stationRecord.lineColorMap
            : {};

        const parseWaitSec = (row) => {
          const rawS = row.waiting_seconds_raw;
          if (rawS !== undefined && rawS !== null && rawS !== "") {
            const n = Number(rawS);
            if (Number.isFinite(n)) return Math.max(0, Math.round(n));
          }
          const wt = String(row.waiting_time || "").trim().toLowerCase();
          if (!wt || wt.includes("board") || wt.includes("arriv")) return 0;
          const m = /(\d+)\s*min/.exec(wt);
          if (m) return Number(m[1]) * 60;
          const s = /(\d+)\s*s/.exec(wt);
          if (s) return Number(s[1]);
          return 9999;
        };

        const parseDelayStatus = (rawDelay) => {
          const text = String(rawDelay || "").trim();
          const m = /^T(-?\d+)S$/i.exec(text);
          if (!m) return null;
          const sec = Number(m[1]);
          if (!Number.isFinite(sec) || sec <= 90) return "On time";
          return `+${Math.round(sec / 60)} min late`;
        };

        const seen = new Set();
        const matched = [];
        for (let i = 0; i < lastRailArrivals.length; i++) {
          const row = lastRailArrivals[i];
          if (!row || String(row.is_realtime || "").trim().toLowerCase() === "false") continue;
          const stKey = normKey(row.station);
          if (!stKey || !keys.has(stKey)) continue;
          const line = String(row.line || "").trim().toUpperCase();
          const dir = String(row.direction || "").trim().toUpperCase();
          const dest = String(row.destination || "").trim();
          const wtLabel = String(row.waiting_time || "").trim() || "Arriving";
          const waitSec = parseWaitSec(row);
          const dedupeKey = `${line}|${dir}|${row.train_id || dest}|${wtLabel}`;
          if (seen.has(dedupeKey)) continue;
          seen.add(dedupeKey);
          matched.push({
            line,
            lineColor: lineColorLookup[line] || lastTrainLineColors[line] || "#38bdf8",
            direction: dir,
            destination: dest ? formatStationName(dest, stationAcronyms) : "",
            waitingTime: wtLabel,
            waitingSeconds: waitSec,
            scheduleStatus: parseDelayStatus(row.delay_raw),
            isDemo: Boolean(lastPayloadMeta.railDemo)
          });
        }
        matched.sort((a, b) => a.waitingSeconds - b.waitingSeconds || a.line.localeCompare(b.line));
        return matched.slice(0, 6);
      },
      formatStationName(raw) {
        return formatStationName(raw, stationAcronyms);
      },
      getStats,
      destroy() {
        destroyed = true;
        if (lifecycleAbort) lifecycleAbort.abort();
        stopLoop();
        clearPollTimer();
        tracked.clear();
        hitTargets.length = 0;
        drawList.length = 0;
        projectedShapesCache.clear();
        railTrackCache.clear();
        map.off("zoomstart", onZoomStart);
        map.off("zoomend", onZoomEnd);
        map.off("move", onMoveOrResize);
        map.off("viewreset", onMoveOrResize);
        map.off("resize", onMoveOrResize);
        map.off("click", onMapClick);
        document.removeEventListener("visibilitychange", onVisibilityChange);
        if (canvas.parentNode) {
          canvas.parentNode.removeChild(canvas);
        }
      }
    };
  }

  window.MiniCitiesTransit = { create };
})();
