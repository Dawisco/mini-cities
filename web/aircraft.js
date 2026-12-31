(function () {
  "use strict";

  const POLL_INTERVAL_MS = 30000;
  const FETCH_TIMEOUT_MS = 16000;
  const MAX_BACKOFF_MS = 180000;
  const BLEND_MS = 1800;
  const STALE_DROP_MS = 120000;
  const CANVAS_HALO_PX = 260;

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

  function advanceLatLon(lat, lon, trackDeg, distM) {
    if (!Number.isFinite(trackDeg) || distM <= 0.1) {
      return { lat, lon };
    }
    const rad = (trackDeg * Math.PI) / 180.0;
    const dNorth = Math.cos(rad) * distM;
    const dEast = Math.sin(rad) * distM;
    const cosLat = Math.max(0.2, Math.cos((lat * Math.PI) / 180.0));
    return {
      lat: lat + dNorth / 111320.0,
      lon: lon + dEast / (111320.0 * cosLat)
    };
  }

  function compressVisualAltM(altM, onGround, groundMslM) {
    if (onGround || !Number.isFinite(altM)) return 0;
    const baseMsl = Number.isFinite(groundMslM) ? groundMslM : 0;
    const aglM = Math.max(0, altM - baseMsl);
    if (aglM <= 8) return 0;
    if (aglM <= 300) return aglM * 0.42;
    return Math.min(250, 126 + 44 * Math.log1p((aglM - 300) / 320));
  }

  function classifyAircraft(ac) {
    const cat = String(ac.category || "").toUpperCase();
    const type = String(ac.type || "").toUpperCase();
    if (cat === "A7" || /^(EC\d|H1\d|AS3|B06|B40|B42|B43|R22|R44|R66|S76|S92|UH\d|AW1|MD5|BELL)/.test(type)) {
      return "heli";
    }
    if (cat === "A3" || cat === "A4" || cat === "A5") {
      return "jet";
    }
    if (/^(B7|A3|B38|B39|A20|A21|E17|E19|E75|CRJ|MD8|MD9|DC|BCS)/.test(type)) {
      return "jet";
    }
    return "light";
  }

  function formatAltShort(ac) {
    if (ac.on_ground) return "GND";
    const ft = Number.isFinite(ac.alt_baro_ft)
      ? ac.alt_baro_ft
      : Number.isFinite(ac.alt_geom_ft)
      ? ac.alt_geom_ft
      : Number.isFinite(ac.alt_m)
      ? Math.round(ac.alt_m * 3.28084)
      : null;
    if (ft === null) return "";
    if (ft >= 1000) {
      return `${(ft / 1000).toFixed(1)}k ft`;
    }
    return `${Math.round(ft)} ft`;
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
      if (boxes.length) return boxes;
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
      cityId,
      groundMslM,
      radiusNm = 15,
      enabled = true,
      onUpdate = null,
      onSelect = null,
      onUnavailable = null
    } = options;

    if (!map || !cityMeta || !projector || !cityId) {
      if (typeof onUnavailable === "function") onUnavailable();
      return null;
    }

    const effectiveGroundMslM = Number.isFinite(groundMslM)
      ? groundMslM
      : Number.isFinite(cityMeta.ground_msl_m)
      ? cityMeta.ground_msl_m
      : Number.isFinite(cityMeta.z_min_m) && Number.isFinite(cityMeta.z_mean_rel_m)
      ? cityMeta.z_min_m + cityMeta.z_mean_rel_m
      : 0;

    const renderedSectorBoxes = getRenderedSectorBoxes(cityMeta, 600);

    let destroyed = false;
    const lifecycleAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    const lifecycleSignal = lifecycleAbort ? lifecycleAbort.signal : null;
    let isEnabled = Boolean(enabled);
    let isZooming = false;
    let rafId = 0;
    let pollTimer = 0;
    let pollInFlight = false;
    let consecutiveErrors = 0;
    let lastPollAtMs = 0;
    let selectedId = null;

    const tracked = new Map();
    let hitTargets = [];
    let lastStats = {
      visibleCount: 0,
      metroCount: 0,
      radiusNm,
      stale: false,
      unavailable: false,
      fetchedAt: null,
      staleAgeS: null
    };

    const pane = map.getPane("aircraftPane") || map.createPane("aircraftPane");
    pane.style.zIndex = "375";
    pane.style.pointerEvents = "none";

    const canvas = document.createElement("canvas");
    canvas.className = "tw-aircraft-canvas";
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

    function worldAngleToScreenUnit(worldRad) {
      const proj = cityMeta.camera_projection;
      const dx = proj.dx_per_m;
      const dy = proj.dy_per_m;
      const vx = dx[0] * Math.cos(worldRad) + dy[0] * Math.sin(worldRad);
      const vy = dx[1] * Math.cos(worldRad) + dy[1] * Math.sin(worldRad);
      const mag = Math.hypot(vx, vy) || 1;
      return { ux: vx / mag, uy: vy / mag };
    }

    function getInterpolatedState(entry, nowMs) {
      const elapsed = Math.max(0, nowMs - entry.updateTs);
      const tBlend = Math.min(1.0, elapsed / BLEND_MS);
      const smooth = tBlend * tBlend * (3.0 - 2.0 * tBlend);
      const baseLat = entry.prevLat + (entry.targetLat - entry.prevLat) * smooth;
      const baseLon = entry.prevLon + (entry.targetLon - entry.prevLon) * smooth;
      const altM = entry.prevAltM + (entry.targetAltM - entry.prevAltM) * smooth;

      if (tBlend < 1.0 || entry.data.on_ground || !Number.isFinite(entry.speedMps) || entry.speedMps <= 1.0) {
        return { lat: baseLat, lon: baseLon, altM };
      }
      const drSec = Math.min(14.0, (elapsed - BLEND_MS) / 1000.0);
      const drDist = Math.min(2400.0, entry.speedMps * drSec);
      const pos = advanceLatLon(baseLat, baseLon, entry.trackDeg, drDist);
      return { lat: pos.lat, lon: pos.lon, altM };
    }

    function upsertAircraft(ac, nowMs) {
      const id = `ac_${ac.hex || ac.callsign}`;
      const existing = tracked.get(id);
      const altM = Number.isFinite(ac.alt_m) ? ac.alt_m : effectiveGroundMslM;
      if (existing) {
        const cur = getInterpolatedState(existing, nowMs);
        existing.prevLat = cur.lat;
        existing.prevLon = cur.lon;
        existing.prevAltM = cur.altM;
        existing.targetLat = ac.lat;
        existing.targetLon = ac.lon;
        existing.targetAltM = altM;
        existing.updateTs = nowMs;
        existing.lastSeenTs = nowMs;
        if (Number.isFinite(ac.track_deg)) {
          existing.trackDeg = ac.track_deg;
        }
        existing.speedMps = Number.isFinite(ac.speed_mps) ? ac.speed_mps : 0;
        existing.data = ac;
        existing.airframe = classifyAircraft(ac);
      } else {
        tracked.set(id, {
          id,
          data: ac,
          airframe: classifyAircraft(ac),
          prevLat: ac.lat,
          prevLon: ac.lon,
          prevAltM: altM,
          targetLat: ac.lat,
          targetLon: ac.lon,
          targetAltM: altM,
          updateTs: nowMs,
          lastSeenTs: nowMs,
          trackDeg: Number.isFinite(ac.track_deg) ? ac.track_deg : 0,
          speedMps: Number.isFinite(ac.speed_mps) ? ac.speed_mps : 0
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
        pollAircraft();
      }, delayMs);
    }

    async function pollAircraft() {
      if (destroyed || !isEnabled || document.hidden || pollInFlight) return;
      clearPollTimer();
      pollInFlight = true;
      lastPollAtMs = performance.now();
      const url = `/api/aircraft?city=${encodeURIComponent(cityId)}&radius_nm=${encodeURIComponent(radiusNm)}`;
      try {
        const payload = await fetchJson(url, FETCH_TIMEOUT_MS, lifecycleSignal);
        if (destroyed) return;
        if (!payload || !payload.ok) {
          throw new Error("Upstream aircraft feed returned ok=false");
        }
        const nowMs = performance.now();
        if (payload.unavailable) {
          consecutiveErrors = Math.min(consecutiveErrors + 1, 5);
          tracked.forEach((entry, key) => {
            if (nowMs - entry.lastSeenTs > STALE_DROP_MS) {
              tracked.delete(key);
            }
          });
          if (tracked.size === 0) {
            lastStats.unavailable = true;
            lastStats.metroCount = 0;
            lastStats.visibleCount = 0;
            lastStats.stale = false;
            lastStats.staleAgeS = null;
            hitTargets = [];
            clearCanvas();
            stopLoop();
          }
          if (typeof onUpdate === "function") {
            onUpdate(getStats());
          }
          return;
        }
        consecutiveErrors = 0;
        lastStats.unavailable = false;
        const list = payload.aircraft || [];
        for (let i = 0; i < list.length; i++) {
          const ac = list[i];
          if (typeof ac.lat === "number" && typeof ac.lon === "number") {
            upsertAircraft(ac, nowMs);
          }
        }
        tracked.forEach((entry, key) => {
          if (nowMs - entry.lastSeenTs > STALE_DROP_MS) {
            tracked.delete(key);
          }
        });
        const fetchedAt = Number.isFinite(payload.fetched_at) ? payload.fetched_at : null;
        const isStale = Boolean(payload.stale);
        lastStats.metroCount = list.length;
        lastStats.stale = isStale;
        lastStats.fetchedAt = fetchedAt;
        lastStats.staleAgeS =
          isStale && fetchedAt !== null ? Math.max(0, Math.round(Date.now() / 1000 - fetchedAt)) : null;
        lastStats.radiusNm = payload.radius_nm || radiusNm;
        drawFrame();
        if (tracked.size > 0) {
          startLoop();
        } else {
          stopLoop();
        }
        if (typeof onUpdate === "function") {
          onUpdate(getStats());
        }
      } catch (_) {
        if (destroyed) return;
        consecutiveErrors = Math.min(consecutiveErrors + 1, 5);
        // Keep last known positions during transient errors; mark offline if none tracked
        if (tracked.size === 0) {
          lastStats.unavailable = true;
          lastStats.metroCount = 0;
          lastStats.visibleCount = 0;
          hitTargets = [];
          clearCanvas();
          stopLoop();
          if (typeof onUpdate === "function") {
            onUpdate(getStats());
          }
        }
      } finally {
        pollInFlight = false;
        scheduleNextPoll();
      }
    }

    function traceJetPath(ctx, s) {
      ctx.beginPath();
      // Nose
      ctx.moveTo(13.5 * s, 0);
      // Forward fuselage -> right wing
      ctx.lineTo(4.0 * s, 1.9 * s);
      ctx.lineTo(-2.5 * s, 12.2 * s);
      ctx.lineTo(-5.2 * s, 11.4 * s);
      ctx.lineTo(-1.8 * s, 2.0 * s);
      // Rear fuselage -> right tailplane
      ctx.lineTo(-8.8 * s, 1.4 * s);
      ctx.lineTo(-11.6 * s, 5.2 * s);
      ctx.lineTo(-13.2 * s, 4.6 * s);
      ctx.lineTo(-11.4 * s, 0.8 * s);
      ctx.lineTo(-13.0 * s, 0);
      // Mirror left side
      ctx.lineTo(-11.4 * s, -0.8 * s);
      ctx.lineTo(-13.2 * s, -4.6 * s);
      ctx.lineTo(-11.6 * s, -5.2 * s);
      ctx.lineTo(-8.8 * s, -1.4 * s);
      ctx.lineTo(-1.8 * s, -2.0 * s);
      ctx.lineTo(-5.2 * s, -11.4 * s);
      ctx.lineTo(-2.5 * s, -12.2 * s);
      ctx.lineTo(4.0 * s, -1.9 * s);
      ctx.closePath();
    }

    function traceLightPlanePath(ctx, s) {
      ctx.beginPath();
      ctx.moveTo(10.5 * s, 0);
      ctx.lineTo(3.2 * s, 1.4 * s);
      ctx.lineTo(1.2 * s, 10.0 * s);
      ctx.lineTo(-1.8 * s, 9.6 * s);
      ctx.lineTo(-1.2 * s, 1.4 * s);
      ctx.lineTo(-7.2 * s, 1.0 * s);
      ctx.lineTo(-9.2 * s, 4.0 * s);
      ctx.lineTo(-10.6 * s, 3.6 * s);
      ctx.lineTo(-9.5 * s, 0.6 * s);
      ctx.lineTo(-10.5 * s, 0);
      ctx.lineTo(-9.5 * s, -0.6 * s);
      ctx.lineTo(-10.6 * s, -3.6 * s);
      ctx.lineTo(-9.2 * s, -4.0 * s);
      ctx.lineTo(-7.2 * s, -1.0 * s);
      ctx.lineTo(-1.2 * s, -1.4 * s);
      ctx.lineTo(-1.8 * s, -9.6 * s);
      ctx.lineTo(1.2 * s, -10.0 * s);
      ctx.lineTo(3.2 * s, -1.4 * s);
      ctx.closePath();
    }

    function drawShadow(gx, gy, angle, airframe, scale, altRatio) {
      ctx.save();
      ctx.translate(gx, gy);
      ctx.rotate(angle);
      // Higher altitude = slightly smaller, softer shadow on the city below
      const s = scale * (0.95 - 0.25 * altRatio);
      const alpha = Math.max(0.11, 0.30 - 0.16 * altRatio);
      ctx.fillStyle = `rgba(15, 23, 42, ${alpha.toFixed(3)})`;
      if (airframe === "heli") {
        ctx.beginPath();
        ctx.ellipse(0, 0, 7.5 * s, 5.2 * s, 0, 0, Math.PI * 2);
        ctx.fill();
      } else if (airframe === "jet") {
        traceJetPath(ctx, s);
        ctx.fill();
      } else {
        traceLightPlanePath(ctx, s);
        ctx.fill();
      }
      ctx.restore();
    }

    function drawAircraftBody(ax, ay, angle, airframe, scale, isSelected, nowMs) {
      ctx.save();
      ctx.translate(ax, ay);

      if (isSelected) {
        ctx.beginPath();
        ctx.arc(0, 0, 17 * scale, 0, Math.PI * 2);
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 2.2;
        ctx.stroke();
      }

      ctx.rotate(angle);

      if (airframe === "heli") {
        // Tail boom + cabin
        ctx.fillStyle = "#f8fafc";
        ctx.strokeStyle = "#0f172a";
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(-10 * scale, -0.7 * scale);
        ctx.lineTo(-1 * scale, -1.3 * scale);
        ctx.lineTo(-1 * scale, 1.3 * scale);
        ctx.lineTo(-10 * scale, 0.7 * scale);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();

        ctx.beginPath();
        ctx.ellipse(2.5 * scale, 0, 5.2 * scale, 3.0 * scale, 0, 0, Math.PI * 2);
        ctx.fillStyle = "#fef3c7";
        ctx.fill();
        ctx.stroke();

        // Spinning rotor blur + blades
        const rotorAng = (nowMs * 0.018) % (Math.PI * 2);
        ctx.beginPath();
        ctx.arc(1.5 * scale, 0, 7.8 * scale, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(15, 23, 42, 0.14)";
        ctx.fill();
        ctx.strokeStyle = "rgba(15, 23, 42, 0.45)";
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.moveTo(1.5 * scale + Math.cos(rotorAng) * 7.8 * scale, Math.sin(rotorAng) * 7.8 * scale);
        ctx.lineTo(1.5 * scale - Math.cos(rotorAng) * 7.8 * scale, -Math.sin(rotorAng) * 7.8 * scale);
        ctx.moveTo(1.5 * scale - Math.sin(rotorAng) * 7.8 * scale, Math.cos(rotorAng) * 7.8 * scale);
        ctx.lineTo(1.5 * scale + Math.sin(rotorAng) * 7.8 * scale, -Math.cos(rotorAng) * 7.8 * scale);
        ctx.stroke();
      } else {
        // Subtle twin contrail ticks for airborne jets
        if (airframe === "jet") {
          ctx.strokeStyle = "rgba(248, 250, 252, 0.45)";
          ctx.lineWidth = Math.max(1.0, 1.3 * scale);
          ctx.beginPath();
          ctx.moveTo(-6 * scale, 4.2 * scale);
          ctx.lineTo(-22 * scale, 4.2 * scale);
          ctx.moveTo(-6 * scale, -4.2 * scale);
          ctx.lineTo(-22 * scale, -4.2 * scale);
          ctx.stroke();
          traceJetPath(ctx, scale);
        } else {
          traceLightPlanePath(ctx, scale);
        }

        // Ligne-claire crisp cream/white body + ink outline
        ctx.fillStyle = airframe === "jet" ? "#f8fafc" : "#fef9c3";
        ctx.fill();
        ctx.strokeStyle = "#0f172a";
        ctx.lineWidth = 1.45;
        ctx.lineJoin = "round";
        ctx.stroke();

        // Cockpit + tail accent
        ctx.fillStyle = "#38bdf8";
        ctx.fillRect(6.0 * scale, -1.0 * scale, 3.0 * scale, 2.0 * scale);
        ctx.fillStyle = airframe === "jet" ? "#ef4444" : "#f59e0b";
        ctx.fillRect(-11.4 * scale, -0.7 * scale, 2.6 * scale, 1.4 * scale);
      }

      ctx.restore();
    }

    function drawAircraftPill(ax, ay, ac, isSelected, compact) {
      const callsign = ac.callsign || ac.registration || ac.hex.toUpperCase() || "AIR";
      const altText = formatAltShort(ac);
      let climbGlyph = "";
      if (Number.isFinite(ac.baro_rate_fpm)) {
        if (ac.baro_rate_fpm >= 250) climbGlyph = " ▲";
        else if (ac.baro_rate_fpm <= -250) climbGlyph = " ▼";
      }
      const label = compact ? callsign : altText ? `${callsign} · ${altText}${climbGlyph}` : callsign;

      ctx.save();
      ctx.font = compact
        ? "700 9px ui-monospace, SFMono-Regular, Menlo, monospace"
        : "700 10px ui-monospace, SFMono-Regular, Menlo, monospace";
      const padX = compact ? 4.5 : 6;
      const h = compact ? 15 : 17;
      const w = Math.max(compact ? 26 : 38, ctx.measureText(label).width + padX * 2);
      const x = ax - w * 0.5;
      const y = ay - h - 13;

      ctx.fillStyle = "rgba(2, 6, 23, 0.45)";
      roundedRectPath(ctx, x, y + 1.5, w, h, 4.5);
      ctx.fill();

      roundedRectPath(ctx, x, y, w, h, 4.5);
      ctx.fillStyle = "rgba(15, 23, 42, 0.90)";
      ctx.fill();
      ctx.lineWidth = isSelected ? 2.0 : 1.25;
      ctx.strokeStyle = isSelected ? "#fde047" : "#38bdf8";
      ctx.stroke();

      ctx.fillStyle = "#f8fafc";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, ax, y + h * 0.5 + 0.5);
      ctx.restore();

      return { x, y, w, h };
    }

    function buildSelectPayload(entry, groundProj) {
      const ac = entry.data;
      const callsign = ac.callsign || ac.registration || ac.hex.toUpperCase() || "Aircraft";
      const altFt = Number.isFinite(ac.alt_baro_ft)
        ? ac.alt_baro_ft
        : Number.isFinite(ac.alt_geom_ft)
        ? ac.alt_geom_ft
        : null;
      const aglFt = altFt !== null ? Math.max(0, Math.round(altFt - effectiveGroundMslM * 3.28084)) : null;

      const metaParts = [];
      if (ac.type) metaParts.push(ac.type);
      if (ac.on_ground) {
        metaParts.push("On Ground");
      } else if (altFt !== null) {
        metaParts.push(`${altFt.toLocaleString()} ft MSL${aglFt !== null ? ` (~${aglFt.toLocaleString()} ft AGL)` : ""}`);
      }
      if (Number.isFinite(ac.gs_kt)) {
        metaParts.push(`${Math.round(ac.gs_kt)} kt`);
      }
      if (Number.isFinite(ac.track_deg)) {
        metaParts.push(`HDG ${Math.round(ac.track_deg)}°`);
      }

      const descParts = [];
      if (ac.registration) descParts.push(`Reg ${ac.registration}`);
      if (Number.isFinite(ac.baro_rate_fpm) && Math.abs(ac.baro_rate_fpm) >= 100) {
        const dir = ac.baro_rate_fpm > 0 ? "Climbing" : "Descending";
        descParts.push(`${dir} ${Math.abs(ac.baro_rate_fpm).toLocaleString()} ft/min`);
      } else if (!ac.on_ground) {
        descParts.push("Level flight");
      }
      descParts.push(`ICAO ${ac.hex.toUpperCase()}`);

      const airframeLabel =
        entry.airframe === "heli"
          ? "Live Helicopter"
          : entry.airframe === "jet"
          ? "Live Jet · ADS-B"
          : "Live Aircraft · ADS-B";

      return {
        id: entry.id,
        kind: "aircraft",
        name: callsign,
        category: airframeLabel,
        metaLine: metaParts.join(" · "),
        description: `${descParts.join(" · ")}. Live ADS-B telemetry.`,
        px: groundProj.px,
        py: groundProj.py
      };
    }

    function drawFrame() {
      if (destroyed || !isEnabled || isZooming) return;
      if (layoutDirty) {
        syncCanvasLayout();
        layoutDirty = false;
      }
      clearCanvas();

      const nowMs = performance.now();
      const maxZ = cityMeta.max_zoom;
      const canvasPx = cityMeta.canvas_px;
      const zoom = map.getZoom();
      const zOff = maxZ - zoom;
      const scaleZ = Math.pow(2, 2 - zOff);
      const compact = zOff >= 3;

      ctx.save();
      ctx.scale(dpr, dpr);

      const renderList = [];
      tracked.forEach((entry) => {
        const st = getInterpolatedState(entry, nowMs);
        const visAltM = compressVisualAltM(st.altM, entry.data.on_ground, effectiveGroundMslM);
        const groundProj = projector.projectLatLon(st.lat, st.lon, { zAboveMeanM: 0 });
        const airProj = projector.projectLatLon(st.lat, st.lon, { zAboveMeanM: visAltM });

        const inGround = pointInAnyBox(groundProj.px, groundProj.py, renderedSectorBoxes);
        const inAir = pointInAnyBox(airProj.px, airProj.py, renderedSectorBoxes);

        if (!inGround && !inAir) return;

        const gPt = map.latLngToContainerPoint(map.unproject([groundProj.px, groundProj.py], maxZ));
        const aPt = map.latLngToContainerPoint(map.unproject([airProj.px, airProj.py], maxZ));

        const inViewport =
          (gPt.x >= -80 && gPt.x <= viewW + 80 && gPt.y >= -80 && gPt.y <= viewH + 80) ||
          (aPt.x >= -80 && aPt.x <= viewW + 80 && aPt.y >= -80 && aPt.y <= viewH + 80);
        if (!inViewport) return;

        renderList.push({
          entry,
          groundProj,
          airProj,
          gx: gPt.x,
          gy: gPt.y,
          ax: aPt.x,
          ay: aPt.y,
          visAltM
        });
      });

      // Draw lower altitude aircraft first so higher ones fly visually above
      renderList.sort((a, b) => a.visAltM - b.visAltM);

      const nextHits = [];
      const iconScale = Math.max(0.72, Math.min(1.35, 0.85 * Math.sqrt(scaleZ)));

      for (let i = 0; i < renderList.length; i++) {
        const item = renderList[i];
        const { entry, gx, gy, ax, ay, visAltM, groundProj } = item;
        const worldRad = projector.bearingDegToWorldRad(entry.trackDeg);
        const { ux, uy } = worldAngleToScreenUnit(worldRad);
        const angle = Math.atan2(uy, ux);
        const altRatio = Math.min(1.0, visAltM / 250.0);
        const isSelected = entry.id === selectedId;

        // 1. Ground shadow
        drawShadow(gx, gy, angle, entry.airframe, iconScale, altRatio);

        // 2. Subtle altitude tether (dashed drop-line to ground shadow)
        if (visAltM > 6) {
          ctx.save();
          ctx.beginPath();
          ctx.moveTo(gx, gy);
          ctx.lineTo(ax, ay);
          ctx.strokeStyle = isSelected ? "rgba(253, 224, 71, 0.72)" : "rgba(56, 189, 248, 0.24)";
          ctx.lineWidth = isSelected ? 1.5 : 1.0;
          ctx.setLineDash(isSelected ? [4, 3] : [2, 4]);
          ctx.stroke();
          ctx.setLineDash([]);

          // Ground nadir dot
          ctx.beginPath();
          ctx.arc(gx, gy, isSelected ? 3.2 : 1.8, 0, Math.PI * 2);
          ctx.fillStyle = isSelected ? "#fde047" : "rgba(56, 189, 248, 0.45)";
          ctx.fill();
          ctx.restore();
        }

        // 3. Airborne aircraft body
        drawAircraftBody(ax, ay, angle, entry.airframe, iconScale, isSelected, nowMs);

        // 4. Callsign + altitude badge
        const pillBox = drawAircraftPill(ax, ay, entry.data, isSelected, compact);

        nextHits.push({
          id: entry.id,
          entry,
          groundProj,
          ax,
          ay,
          pillBox
        });
      }

      ctx.restore();
      hitTargets = nextHits;
      lastStats.visibleCount = renderList.length;
    }

    function shouldAnimate() {
      return !destroyed && isEnabled && !isZooming && !document.hidden && tracked.size > 0;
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

      for (let i = 0; i < hitTargets.length; i++) {
        const h = hitTargets[i];
        const pb = h.pillBox;
        const inPill =
          pb &&
          pt.x >= pb.x - 6 &&
          pt.x <= pb.x + pb.w + 6 &&
          pt.y >= pb.y - 6 &&
          pt.y <= pb.y + pb.h + 6;
        const dBody = Math.hypot(pt.x - h.ax, pt.y - h.ay);
        if (inPill || dBody <= 18) {
          const score = inPill ? 0 : dBody;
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
          onSelect(buildSelectPayload(best.entry, best.groundProj));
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
        if (consecutiveErrors > 0 && performance.now() - lastPollAtMs < POLL_INTERVAL_MS) {
          scheduleNextPoll();
        } else {
          consecutiveErrors = 0;
          pollAircraft();
        }
        startLoop();
      }
    }

    function getStats() {
      return {
        enabled: isEnabled,
        inFlight: pollInFlight,
        consecutiveErrors,
        pollTimerActive: Boolean(pollTimer),
        ...lastStats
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
      window.__miniCitiesAircraftStats = getStats;
    }

    layoutDirty = true;
    if (isEnabled && !document.hidden) {
      pollAircraft();
      startLoop();
    }

    return {
      setEnabled(flag) {
        isEnabled = Boolean(flag);
        if (!isEnabled) {
          stopLoop();
          clearPollTimer();
          selectedId = null;
          hitTargets = [];
          clearCanvas();
        } else {
          layoutDirty = true;
          consecutiveErrors = 0;
          pollAircraft();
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
      getStats,
      destroy() {
        destroyed = true;
        if (lifecycleAbort) lifecycleAbort.abort();
        stopLoop();
        clearPollTimer();
        tracked.clear();
        hitTargets = [];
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

  window.MiniCitiesAircraft = { create };
})();
