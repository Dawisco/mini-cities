(function () {
  "use strict";

  const POLL_INTERVAL_MS = 300000; // 5 minutes
  const FETCH_TIMEOUT_MS = 8000;
  const DAYLIGHT_TICK_MS = 60000;
  const RAIN_BAND_ALPHAS = [0.22, 0.32, 0.44];
  const VALID_CATEGORIES = new Set([
    "clear",
    "partly_cloudy",
    "cloudy",
    "fog",
    "rain",
    "snow",
    "storm"
  ]);
  const CARDINAL_TO_DEG = {
    N: 0,
    NNE: 22.5,
    NE: 45,
    ENE: 67.5,
    E: 90,
    ESE: 112.5,
    SE: 135,
    SSE: 157.5,
    S: 180,
    SSW: 202.5,
    SW: 225,
    WSW: 247.5,
    W: 270,
    WNW: 292.5,
    NW: 315,
    NNW: 337.5
  };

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

  function createRadialSprite(size, innerRgba, outerRgba) {
    const off = document.createElement("canvas");
    off.width = size;
    off.height = size;
    const octx = off.getContext("2d");
    const r = size * 0.5;
    const grad = octx.createRadialGradient(r, r, r * 0.15, r, r, r);
    grad.addColorStop(0, innerRgba);
    grad.addColorStop(1, outerRgba);
    octx.fillStyle = grad;
    octx.fillRect(0, 0, size, size);
    return off;
  }

  function computeSolarElevationDeg(date, latDeg, lonDeg) {
    const rad = Math.PI / 180;
    const start = Date.UTC(date.getUTCFullYear(), 0, 0);
    const dayOfYear = Math.floor((date.getTime() - start) / 86400000);
    const utcHours =
      date.getUTCHours() +
      date.getUTCMinutes() / 60 +
      date.getUTCSeconds() / 3600;
    const gamma = ((2 * Math.PI) / 365) * (dayOfYear - 1 + (utcHours - 12) / 24);

    const eqTime =
      229.18 *
      (0.000075 +
        0.001868 * Math.cos(gamma) -
        0.032077 * Math.sin(gamma) -
        0.014615 * Math.cos(2 * gamma) -
        0.040849 * Math.sin(2 * gamma));

    const decl =
      0.006918 -
      0.399912 * Math.cos(gamma) +
      0.070257 * Math.sin(gamma) -
      0.006758 * Math.cos(2 * gamma) +
      0.000907 * Math.sin(2 * gamma) -
      0.002697 * Math.cos(3 * gamma) +
      0.00148 * Math.sin(3 * gamma);

    const timeOffset = eqTime + 4 * lonDeg;
    const tst = utcHours * 60 + timeOffset;
    const haDeg = tst / 4 - 180;
    const haRad = haDeg * rad;
    const latRad = latDeg * rad;

    const sinElev =
      Math.sin(latRad) * Math.sin(decl) +
      Math.cos(latRad) * Math.cos(decl) * Math.cos(haRad);
    return Math.asin(Math.max(-1, Math.min(1, sinElev))) / rad;
  }

  function parseWindDeg(windDir) {
    if (typeof windDir === "number" && Number.isFinite(windDir)) {
      return windDir;
    }
    const key = String(windDir || "").trim().toUpperCase();
    if (key in CARDINAL_TO_DEG) {
      return CARDINAL_TO_DEG[key];
    }
    const num = Number(key);
    return Number.isFinite(num) ? num : 250;
  }

  function create(options) {
    const {
      map,
      cityId,
      cityCenter = null,
      initialTimeMode = "day",
      initialWeatherMode = "clear",
      onUpdate = null
    } = options;

    if (!map || !cityId) return null;

    const urlParams = new URLSearchParams(window.location.search);
    const urlWeatherOverride = (urlParams.get("weather") || "").trim().toLowerCase();
    const urlTimeOverride = (urlParams.get("time") || "").trim().toLowerCase();

    let destroyed = false;
    const lifecycleAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    const lifecycleSignal = lifecycleAbort ? lifecycleAbort.signal : null;
    let timeMode = ["day", "dusk", "night", "live"].includes(urlTimeOverride)
      ? urlTimeOverride
      : initialTimeMode;
    let weatherMode = VALID_CATEGORIES.has(urlWeatherOverride)
      ? "live"
      : initialWeatherMode;
    let previewCategory = VALID_CATEGORIES.has(urlWeatherOverride) ? urlWeatherOverride : null;

    let liveWeather = null;
    let pollTimer = 0;
    let daylightTimer = 0;
    let pollInFlight = false;
    let lastResolvedPhase = null;
    let rafId = 0;
    let lastFrameMs = performance.now();
    let lightningAlpha = 0;
    let nextLightningMs = performance.now() + 7000;

    // Dedicated full-viewport overlay container inside the map element (above tiles/traffic/transit/aircraft, below HUD)
    const mapEl = map.getContainer();
    const atmoLayer = document.createElement("div");
    atmoLayer.className = "tw-atmosphere-layer";
    atmoLayer.setAttribute("aria-hidden", "true");

    const tintEl = document.createElement("div");
    tintEl.className = "tw-daylight-tint";
    atmoLayer.appendChild(tintEl);

    const canvas = document.createElement("canvas");
    canvas.className = "tw-weather-canvas";
    atmoLayer.appendChild(canvas);
    mapEl.appendChild(atmoLayer);

    const ctx = canvas.getContext("2d");
    const cloudSprite = createRadialSprite(128, "rgba(15, 23, 42, 1)", "rgba(15, 23, 42, 0)");
    const fogSprite = createRadialSprite(128, "rgba(241, 245, 249, 0.22)", "rgba(241, 245, 249, 0)");
    let fogGrad = null;
    let fogGradW = 0;
    let fogGradH = 0;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let viewW = 0;
    let viewH = 0;

    const clouds = [];
    const drops = [];
    const flakes = [];

    function seedParticles() {
      clouds.length = 0;
      for (let i = 0; i < 9; i++) {
        clouds.push({
          x: Math.random() * Math.max(800, viewW),
          y: Math.random() * Math.max(600, viewH),
          rx: 130 + Math.random() * 190,
          ry: 70 + Math.random() * 110,
          speed: 10 + Math.random() * 14,
          alpha: 0.45 + Math.random() * 0.45
        });
      }
      drops.length = 0;
      for (let i = 0; i < 190; i++) {
        drops.push({
          x: Math.random() * Math.max(800, viewW),
          y: Math.random() * Math.max(600, viewH),
          len: 12 + Math.random() * 16,
          speed: 440 + Math.random() * 240,
          band: i % 3
        });
      }
      flakes.length = 0;
      for (let i = 0; i < 140; i++) {
        flakes.push({
          x: Math.random() * Math.max(800, viewW),
          y: Math.random() * Math.max(600, viewH),
          r: 1.5 + Math.random() * 2.4,
          speed: 38 + Math.random() * 44,
          phase: Math.random() * Math.PI * 2,
          alpha: 0.45 + Math.random() * 0.4
        });
      }
    }

    function syncCanvasSize() {
      if (destroyed) return;
      const size = map.getSize();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      const changed = size.x !== viewW || size.y !== viewH;
      viewW = size.x;
      viewH = size.y;
      const targetW = Math.max(1, Math.round(viewW * dpr));
      const targetH = Math.max(1, Math.round(viewH * dpr));
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      canvas.style.width = `${viewW}px`;
      canvas.style.height = `${viewH}px`;
      if (changed && (clouds.length === 0 || drops.length === 0)) {
        seedParticles();
      }
    }

    function getEffectiveCategory() {
      if (weatherMode !== "live") return "clear";
      if (previewCategory) return previewCategory;
      return (liveWeather && liveWeather.category) || "clear";
    }

    function resolveDaylightPhase() {
      if (timeMode === "day") return { phase: "day", solarElevDeg: null };
      if (timeMode === "dusk") return { phase: "dusk", solarElevDeg: null };
      if (timeMode === "night") return { phase: "night", solarElevDeg: null };

      if (
        !Array.isArray(cityCenter) ||
        cityCenter.length !== 2 ||
        !Number.isFinite(cityCenter[0]) ||
        !Number.isFinite(cityCenter[1])
      ) {
        if (liveWeather && typeof liveWeather.is_daytime === "boolean") {
          return { phase: liveWeather.is_daytime ? "day" : "night", solarElevDeg: null };
        }
        return { phase: "day", solarElevDeg: null };
      }
      const elev = computeSolarElevationDeg(new Date(), cityCenter[0], cityCenter[1]);
      if (elev >= 8) {
        return { phase: "day", solarElevDeg: elev };
      }
      if (elev >= -6) {
        return { phase: "dusk", solarElevDeg: elev };
      }
      return { phase: "night", solarElevDeg: elev };
    }

    function applyDaylightVisuals() {
      const { phase } = resolveDaylightPhase();
      lastResolvedPhase = phase;
      const cat = getEffectiveCategory();
      tintEl.dataset.phase = phase;
      tintEl.dataset.weather = cat;

      const tilePane = map.getPane("tilePane");
      if (tilePane) {
        if (phase === "night") {
          tilePane.style.filter = "brightness(0.62) contrast(1.08) saturate(0.82) hue-rotate(-8deg)";
        } else if (phase === "dusk") {
          tilePane.style.filter = "brightness(0.86) contrast(1.04) saturate(1.08) sepia(0.16)";
        } else if (cat === "storm" || cat === "rain") {
          tilePane.style.filter = "brightness(0.88) contrast(1.03) saturate(0.88)";
        } else if (cat === "cloudy" || cat === "fog") {
          tilePane.style.filter = "brightness(0.94) saturate(0.92)";
        } else {
          tilePane.style.filter = "";
        }
      }
    }

    function drawWeatherFrame(dtSec, nowMs) {
      if (destroyed) return;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      const cat = getEffectiveCategory();
      if (cat === "clear") return;

      const windMph = Number.isFinite(liveWeather && liveWeather.wind_mph)
        ? liveWeather.wind_mph
        : 8;
      const windDeg = parseWindDeg(liveWeather && liveWeather.wind_dir);
      const windFactor = Math.max(0.5, Math.min(2.4, windMph / 10));
      const slantX = Math.sin((windDeg * Math.PI) / 180) * 0.28 * windFactor;

      ctx.save();
      ctx.scale(dpr, dpr);

      // 1. Drifting cloud shadows for partly_cloudy / cloudy / rain / storm
      if (cat === "partly_cloudy" || cat === "cloudy" || cat === "rain" || cat === "storm") {
        const cloudStrength =
          cat === "storm" ? 0.24 : cat === "rain" ? 0.18 : cat === "cloudy" ? 0.15 : 0.10;
        const count = cat === "partly_cloudy" ? 5 : clouds.length;
        for (let i = 0; i < count; i++) {
          const c = clouds[i];
          c.x += c.speed * windFactor * dtSec;
          c.y += c.speed * 0.22 * windFactor * dtSec;
          if (c.x - c.rx > viewW + 40) c.x = -c.rx - 40;
          if (c.y - c.ry > viewH + 40) c.y = -c.ry - 40;

          ctx.save();
          ctx.globalAlpha = cloudStrength * c.alpha;
          ctx.translate(c.x, c.y);
          ctx.rotate(-0.25);
          ctx.drawImage(cloudSprite, -c.rx, -c.ry, c.rx * 2, c.ry * 2);
          ctx.restore();
        }
      }

      // 2. Fog / haze veil
      if (cat === "fog") {
        if (!fogGrad || fogGradW !== viewW || fogGradH !== viewH) {
          fogGrad = ctx.createLinearGradient(0, 0, viewW, viewH);
          fogGrad.addColorStop(0, "rgba(226, 232, 240, 0.28)");
          fogGrad.addColorStop(0.5, "rgba(203, 213, 225, 0.20)");
          fogGrad.addColorStop(1, "rgba(226, 232, 240, 0.30)");
          fogGradW = viewW;
          fogGradH = viewH;
        }
        const drift = Math.sin(nowMs * 0.00035) * 30;
        ctx.fillStyle = fogGrad;
        ctx.fillRect(0, 0, viewW, viewH);

        for (let i = 0; i < 4; i++) {
          const fx = ((i * 0.32 * viewW + drift) % (viewW + 240)) - 120;
          const fy = (i + 0.5) * (viewH / 4);
          ctx.drawImage(fogSprite, fx - 260, fy - 260, 520, 520);
        }
      }

      // 3. Rain / Storm streaks
      if (cat === "rain" || cat === "storm") {
        const activeDrops = cat === "storm" ? drops.length : Math.floor(drops.length * 0.65);
        const speedMult = cat === "storm" ? 1.25 : 1.0;
        const slantFactor = 0.22 + slantX;
        for (let i = 0; i < activeDrops; i++) {
          const d = drops[i];
          const dy = d.speed * speedMult * dtSec;
          d.x += dy * slantFactor;
          d.y += dy;
          if (d.y > viewH + 24) {
            d.y = -20 - Math.random() * 40;
            d.x = Math.random() * (viewW + 120) - 60;
          }
          if (d.x > viewW + 40) d.x -= viewW + 80;
          if (d.x < -40) d.x += viewW + 80;
        }

        ctx.lineCap = "round";
        ctx.strokeStyle = "#dbeafe";
        ctx.lineWidth = cat === "storm" ? 1.35 : 1.1;
        for (let b = 0; b < RAIN_BAND_ALPHAS.length; b++) {
          ctx.globalAlpha = RAIN_BAND_ALPHAS[b];
          ctx.beginPath();
          for (let i = 0; i < activeDrops; i++) {
            const d = drops[i];
            if (d.band !== b) continue;
            ctx.moveTo(d.x, d.y);
            ctx.lineTo(d.x + d.len * slantFactor, d.y + d.len);
          }
          ctx.stroke();
        }
        ctx.globalAlpha = 1.0;

        // Gentle occasional lightning sheet flash on storm
        if (cat === "storm") {
          if (nowMs >= nextLightningMs) {
            lightningAlpha = 0.26;
            nextLightningMs = nowMs + 6500 + Math.random() * 7500;
          }
          if (lightningAlpha > 0.005) {
            ctx.fillStyle = "#e0f2fe";
            ctx.globalAlpha = lightningAlpha;
            ctx.fillRect(0, 0, viewW, viewH);
            ctx.globalAlpha = 1.0;
            lightningAlpha *= Math.pow(0.06, dtSec);
          }
        }
      }

      // 4. Snowflakes
      if (cat === "snow") {
        ctx.fillStyle = "#f1f5f9";
        ctx.globalAlpha = 0.1;
        ctx.fillRect(0, 0, viewW, viewH);
        ctx.fillStyle = "#f8fafc";
        for (let i = 0; i < flakes.length; i++) {
          const f = flakes[i];
          f.y += f.speed * dtSec;
          f.x += (Math.sin(nowMs * 0.0014 + f.phase) * 18 + slantX * 40) * dtSec;
          if (f.y > viewH + 10) {
            f.y = -10;
            f.x = Math.random() * viewW;
          }
          if (f.x > viewW + 10) f.x = -10;
          if (f.x < -10) f.x = viewW + 10;

          ctx.globalAlpha = f.alpha;
          ctx.beginPath();
          ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.globalAlpha = 1.0;
      }

      ctx.restore();
    }

    function clearCanvas() {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }

    function shouldAnimate() {
      return !destroyed && !document.hidden && getEffectiveCategory() !== "clear";
    }

    function stopLoop() {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }

    function startLoop() {
      if (!rafId && shouldAnimate()) {
        lastFrameMs = performance.now();
        rafId = window.requestAnimationFrame(tick);
      }
    }

    function syncLoop() {
      if (shouldAnimate()) {
        startLoop();
      } else {
        stopLoop();
        clearCanvas();
      }
    }

    function notifyUpdate() {
      applyDaylightVisuals();
      syncLoop();
      if (typeof onUpdate === "function") {
        onUpdate(getState());
      }
    }

    async function pollWeather() {
      if (destroyed || pollInFlight) return;
      pollInFlight = true;
      try {
        const payload = await fetchJson(`/api/weather?city=${encodeURIComponent(cityId)}`, FETCH_TIMEOUT_MS, lifecycleSignal);
        if (destroyed || !payload || !payload.ok) return;
        liveWeather = payload;
        notifyUpdate();
      } catch (_) {
        if (destroyed) return;
        // Keep last known weather state on transient fetch error
      } finally {
        pollInFlight = false;
      }
    }

    function checkDaylightTransition() {
      if (destroyed || document.hidden || timeMode !== "live") return;
      const { phase } = resolveDaylightPhase();
      if (phase !== lastResolvedPhase) {
        notifyUpdate();
      }
    }

    function tick(nowMs) {
      rafId = 0;
      if (!shouldAnimate()) {
        clearCanvas();
        return;
      }
      const dtSec = Math.min(0.08, Math.max(0.001, (nowMs - lastFrameMs) / 1000));
      lastFrameMs = nowMs;
      drawWeatherFrame(dtSec, nowMs);
      if (shouldAnimate()) {
        rafId = window.requestAnimationFrame(tick);
      }
    }

    function getState() {
      const { phase, solarElevDeg } = resolveDaylightPhase();
      return {
        timeMode,
        weatherMode,
        resolvedPhase: phase,
        solarElevDeg,
        effectiveCategory: getEffectiveCategory(),
        previewCategory,
        live: liveWeather
      };
    }

    function onResize() {
      syncCanvasSize();
    }

    function onVisibilityChange() {
      syncLoop();
      if (!document.hidden) {
        checkDaylightTransition();
      }
    }

    map.on("resize", onResize);
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", onVisibilityChange);

    if (window.MiniCitiesGeo && typeof window.MiniCitiesGeo.isDebugEnabled === "function" && window.MiniCitiesGeo.isDebugEnabled()) {
      window.__miniCitiesWeatherState = getState;
    }

    syncCanvasSize();
    seedParticles();
    applyDaylightVisuals();
    syncLoop();
    pollWeather();

    pollTimer = window.setInterval(() => {
      if (!document.hidden) {
        pollWeather();
      }
    }, POLL_INTERVAL_MS);

    daylightTimer = window.setInterval(checkDaylightTransition, DAYLIGHT_TICK_MS);

    return {
      setTimeMode(mode) {
        if (!["day", "dusk", "night", "live"].includes(mode)) return;
        timeMode = mode;
        notifyUpdate();
      },
      setWeatherMode(mode) {
        if (mode !== "clear" && mode !== "live") return;
        weatherMode = mode;
        if (mode === "clear") {
          previewCategory = null;
        }
        notifyUpdate();
      },
      setPreviewCategory(cat) {
        const clean = String(cat || "").trim().toLowerCase();
        if (!clean || clean === "live") {
          weatherMode = "live";
          previewCategory = null;
        } else if (clean === "clear") {
          weatherMode = "clear";
          previewCategory = null;
        } else if (VALID_CATEGORIES.has(clean)) {
          weatherMode = "live";
          previewCategory = clean;
        } else {
          return;
        }
        notifyUpdate();
      },
      getState,
      destroy() {
        destroyed = true;
        if (lifecycleAbort) lifecycleAbort.abort();
        stopLoop();
        if (pollTimer) {
          window.clearInterval(pollTimer);
          pollTimer = 0;
        }
        if (daylightTimer) {
          window.clearInterval(daylightTimer);
          daylightTimer = 0;
        }
        map.off("resize", onResize);
        window.removeEventListener("resize", onResize);
        document.removeEventListener("visibilitychange", onVisibilityChange);
        const tilePane = map.getPane("tilePane");
        if (tilePane) tilePane.style.filter = "";
        if (atmoLayer.parentNode) {
          atmoLayer.parentNode.removeChild(atmoLayer);
        }
      }
    };
  }

  window.MiniCitiesWeather = { create };
})();
