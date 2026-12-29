(function () {
  "use strict";

  const UPCOMING_STYLES = [
    { id: "cyber", label: "Cyber", description: "Neon circuit metropolis (Coming soon)" }
  ];
  const STYLE_ORDER = ["ligne_claire", "cyber"];

  const ROAD_CLASS_META = {
    motorway: { label: "Motorway", color: "#f59e0b", weight: 4, opacity: 0.78, priority: 3 },
    primary: { label: "Primary Artery", color: "#38bdf8", weight: 3, opacity: 0.72, priority: 2 },
    secondary: { label: "Secondary Artery", color: "#e2e8f0", weight: 2.2, opacity: 0.62, priority: 1 }
  };

  function isValidName(val) {
    if (val == null) return false;
    const s = String(val).trim();
    if (!s) return false;
    return !/^(nan|none|null|n\/a|<na>)$/i.test(s);
  }

  const state = {
    citiesConfig: null,
    activeCity: null,
    activeBaseUrl: "",
    activeAssetsBaseUrl: "",
    cityMeta: null,
    stylesData: null,
    activeStyleId: "ligne_claire",
    places: [],
    cityFlagshipIds: new Set(),
    hasExplicitFlagships: false,
    neighborhoods: [],
    highways: [],
    highwayRoutes: [],
    buildings: [],
    majorRoads: [],
    placesSharded: false,
    sectorShardsIndex: null,
    buildingsTotal: 0,
    majorRoadsTotal: 0,
    loadedPlaceShards: new Map(),
    pendingPlaceShards: new Set(),
    failedPlaceShards: new Map(),
    pendingHashId: null,
    pendingHashPan: true,
    sharedMotion: null,
    map: null,
    tileLayer: null,
    landmarkMarkers: new Map(),
    neighborhoodMarkers: new Map(),
    highwayMarkers: new Map(),
    roadsLayer: null,
    roadsRenderer: null,
    buildingsController: null,
    selectedItem: null,
    placesFilter: "all",
    placesQuery: "",
    showLandmarks: true,
    showParks: true,
    showNeighborhoods: true,
    showHighways: true,
    showTraffic: true,
    showTransit: true,
    showAircraft: true,
    showMajorRoads: false,
    showAllBuildings: false,
    geoProjector: null,
    trafficController: null,
    transitController: null,
    aircraftController: null,
    weatherController: null,
    minimapDragging: false,
    toastTimer: null,
    urlSyncTimer: null,
    searchTimer: null,
    lastSearchResults: []
  };

  const dom = {
    cityTitleLabel: document.getElementById("city-title-label"),
    cityList: document.getElementById("city-list"),
    searchInput: document.getElementById("search-input"),
    searchMeta: document.getElementById("search-meta"),
    searchResults: document.getElementById("search-results"),
    placesFilterInput: document.getElementById("places-filter-input"),
    placesMeta: document.getElementById("places-meta"),
    btnRandomPlace: document.getElementById("btn-random-place"),
    placesList: document.getElementById("places-list"),
    styleList: document.getElementById("style-list"),
    toggleLandmarks: document.getElementById("toggle-landmarks"),
    toggleParks: document.getElementById("toggle-parks"),
    toggleNeighborhoods: document.getElementById("toggle-neighborhoods"),
    neighborhoodsCount: document.getElementById("neighborhoods-count"),
    toggleHighways: document.getElementById("toggle-highways"),
    highwaysCount: document.getElementById("highways-count"),
    toggleTraffic: document.getElementById("toggle-traffic"),
    toggleTransit: document.getElementById("toggle-transit"),
    toggleAircraft: document.getElementById("toggle-aircraft"),
    toggleRoads: document.getElementById("toggle-roads"),
    toggleBuildings: document.getElementById("toggle-buildings"),
    trafficCount: document.getElementById("traffic-count"),
    transitCount: document.getElementById("transit-count"),
    aircraftCount: document.getElementById("aircraft-count"),
    weatherSummary: document.getElementById("weather-summary"),
    weatherPill: document.getElementById("weather-pill"),
    weatherPillText: document.getElementById("weather-pill-text"),
    majorRoadsCount: document.getElementById("major-roads-count"),
    namedBuildingsCount: document.getElementById("named-buildings-count"),
    selectedCard: document.getElementById("selected-card"),
    selectedCategory: document.getElementById("selected-category"),
    selectedTitle: document.getElementById("selected-title"),
    selectedMeta: document.getElementById("selected-meta"),
    selectedDesc: document.getElementById("selected-desc"),
    selectedClose: document.getElementById("selected-close"),
    selectedCenter: document.getElementById("selected-center"),
    selectedCopy: document.getElementById("selected-copy"),
    statusText: document.getElementById("status-text"),
    zoomBadge: document.getElementById("zoom-badge"),
    minimapCard: document.getElementById("minimap-card"),
    minimapImg: document.getElementById("minimap-img"),
    minimapViewport: document.getElementById("minimap-viewport"),
    attributionBar: document.getElementById("attribution-bar"),
    compassCopy: document.getElementById("compass-copy"),
    aboutTitle: document.getElementById("about-title"),
    aboutBody: document.getElementById("about-body"),
    aboutBldgCount: document.getElementById("about-bldg-count"),
    aboutTileStats: document.getElementById("about-tile-stats"),
    modalAbout: document.getElementById("modal-about"),
    toast: document.getElementById("toast"),
    btnTheme: document.getElementById("btn-theme"),
    iconSun: document.getElementById("icon-theme-sun"),
    iconMoon: document.getElementById("icon-theme-moon")
  };

  function getAreaLabel() {
    return (state.activeCity && (state.activeCity.areaLabel || state.activeCity.name)) || "Mini Cities";
  }

  function isLightHexColor(hex) {
    const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(String(hex || "").trim());
    if (!m) return false;
    const toLin = (v) => {
      const c = parseInt(v, 16) / 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    const lum = 0.2126 * toLin(m[1]) + 0.7152 * toLin(m[2]) + 0.0722 * toLin(m[3]);
    return lum > 0.35;
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getAssetVersion() {
    return window.MiniCitiesGeo && typeof window.MiniCitiesGeo.getAssetVersion === "function"
      ? window.MiniCitiesGeo.getAssetVersion()
      : "5.6";
  }

  async function fetchJson(url, opts) {
    const cacheMode = opts && opts.immutable ? "default" : "no-cache";
    const res = await fetch(url, { cache: cacheMode });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} loading ${url}`);
    }
    return res.json();
  }

  function resolveAssetsBaseUrl(base, cityMeta) {
    const rawPrefix = cityMeta && typeof cityMeta.assets_prefix === "string"
      ? cityMeta.assets_prefix.trim().replace(/^\/+|\/+$/g, "")
      : "";
    return rawPrefix ? `${base}/${rawPrefix}` : base;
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

  function createSharedMotionAssets(assetsBase, cityMeta, opts) {
    const assetVer = encodeURIComponent(getAssetVersion());
    const tileVer = encodeURIComponent((cityMeta && cityMeta.tiles_version) || assetVer);
    const versionedAssets = Boolean(opts && opts.versionedAssets);
    const verSuffix = versionedAssets ? "" : `?v=${tileVer}`;
    const fetchOpts = { immutable: versionedAssets };
    const spriteMeta = fetchJson(`sprites/vehicles_meta.json?v=${assetVer}`);
    const spriteSheet = loadImage(`sprites/vehicles_sheet.png?v=${assetVer}`);

    const loadedSectors = new Map();
    const pendingSectors = new Set();
    const failedSectors = new Map();
    const FAILURE_COOLDOWN_MS = 30000;
    const listeners = new Set();
    const MAX_LOADED_SECTORS = 6;
    const MAX_CONCURRENT_LOADS = 2;
    const MIN_SECTOR_ZOOM = Math.max(
      Number(cityMeta && cityMeta.min_zoom) || 0,
      (Number(cityMeta && cityMeta.max_zoom) || 0) - 4
    );
    let manifestObj = null;
    let legacyDepthObj = null;
    let lastBounds = null;
    let lastZoom = null;
    let desiredSectorIds = new Set();
    let loadQueue = [];

    function notifyChange() {
      listeners.forEach((cb) => {
        try { cb(); } catch (_) {}
      });
    }

    function evictIfNeeded(keepIds) {
      if (loadedSectors.size <= MAX_LOADED_SECTORS) return false;
      let evicted = false;
      const candidates = [...loadedSectors.values()]
        .filter((entry) => !keepIds.has(entry.id))
        .sort((a, b) => a.lastUsed - b.lastUsed);
      while (loadedSectors.size > MAX_LOADED_SECTORS && candidates.length > 0) {
        const drop = candidates.shift();
        loadedSectors.delete(drop.id);
        evicted = true;
      }
      return evicted;
    }

    function pumpLoadQueue() {
      while (pendingSectors.size < MAX_CONCURRENT_LOADS && loadQueue.length > 0) {
        const nextSec = loadQueue.shift();
        if (
          !nextSec ||
          !desiredSectorIds.has(nextSec.id) ||
          loadedSectors.has(nextSec.id) ||
          pendingSectors.has(nextSec.id) ||
          (failedSectors.get(nextSec.id) || 0) > performance.now()
        ) {
          continue;
        }
        loadSectorEntry(nextSec);
      }
    }

    async function loadSectorEntry(secMeta) {
      const sid = secMeta.id;
      if (loadedSectors.has(sid) || pendingSectors.has(sid)) return;
      pendingSectors.add(sid);
      try {
        const [tData, depthImg] = await Promise.all([
          fetchJson(`${assetsBase}/${secMeta.traffic_file}${verSuffix}`, fetchOpts),
          loadImage(`${assetsBase}/${secMeta.depth_map}${verSuffix}`)
        ]);
        if (!desiredSectorIds.has(sid)) return;
        const dRes = Number(tData.depth_res || secMeta.depth_res);
        const dMin = Number(tData.depth_min_m ?? secMeta.depth_min_m);
        const dMax = Number(tData.depth_max_m ?? secMeta.depth_max_m);
        failedSectors.delete(sid);
        loadedSectors.set(sid, {
          id: sid,
          bounds_px: secMeta.bounds_px,
          trafficData: tData,
          depthMeta: {
            canvas_px: tData.canvas_px,
            world_span_m: tData.world_span_m,
            depth_res: dRes,
            depth_min_m: dMin,
            depth_max_m: dMax,
            depth_bias_m: tData.depth_bias_m,
            depth_mode: tData.depth_mode || "cell_local",
            depth_grid_n: tData.depth_grid_n || 1,
            bounds_px: secMeta.bounds_px
          },
          depthArray: decodeDepthRg(depthImg, dRes, dMin, dMax),
          lastUsed: performance.now()
        });
        evictIfNeeded(desiredSectorIds);
        notifyChange();
      } catch (_) {
        failedSectors.set(sid, performance.now() + FAILURE_COOLDOWN_MS);
      } finally {
        pendingSectors.delete(sid);
        pumpLoadQueue();
      }
    }

    function updateViewport(bx0, by0, bx1, by1, zoom) {
      lastBounds = [bx0, by0, bx1, by1];
      if (typeof zoom === "number" && Number.isFinite(zoom)) {
        lastZoom = zoom;
      }
      if (!manifestObj || !manifestObj.sectors) return;
      const effectiveZoom = typeof zoom === "number" && Number.isFinite(zoom) ? zoom : lastZoom;
      if (typeof effectiveZoom === "number" && effectiveZoom < MIN_SECTOR_ZOOM) {
        desiredSectorIds = new Set();
        loadQueue = [];
        if (loadedSectors.size > 0) {
          loadedSectors.clear();
          notifyChange();
        }
        return;
      }
      const viewCx = (bx0 + bx1) * 0.5;
      const viewCy = (by0 + by1) * 0.5;
      const intersecting = [];
      Object.values(manifestObj.sectors).forEach((sec) => {
        const b = sec.bounds_px;
        if (!b || b.length !== 4) return;
        const intersects = !(b[2] < bx0 || b[0] > bx1 || b[3] < by0 || b[1] > by1);
        if (!intersects) return;
        const secCx = (b[0] + b[2]) * 0.5;
        const secCy = (b[1] + b[3]) * 0.5;
        const dx = secCx - viewCx;
        const dy = secCy - viewCy;
        intersecting.push({ sec, distSq: dx * dx + dy * dy });
      });
      intersecting.sort((a, b) => a.distSq - b.distSq);
      const selected = intersecting.slice(0, MAX_LOADED_SECTORS);
      const nextDesired = new Set();
      const nextQueue = [];
      const now = performance.now();
      for (let i = 0; i < selected.length; i++) {
        const sec = selected[i].sec;
        nextDesired.add(sec.id);
        const existing = loadedSectors.get(sec.id);
        if (existing) {
          existing.lastUsed = now;
        } else if ((failedSectors.get(sec.id) || 0) <= now) {
          nextQueue.push(sec);
        }
      }
      desiredSectorIds = nextDesired;
      loadQueue = nextQueue;
      if (evictIfNeeded(desiredSectorIds)) {
        notifyChange();
      }
      pumpLoadQueue();
    }

    function sampleDepth(px, py) {
      if (manifestObj && loadedSectors.size > 0) {
        for (const entry of loadedSectors.values()) {
          const b = entry.bounds_px;
          if (px >= b[0] && px <= b[2] && py >= b[1] && py <= b[3]) {
            const dRes = entry.depthMeta.depth_res;
            const ix = Math.min(dRes - 1, Math.max(0, Math.round(((px - b[0]) / Math.max(1, b[2] - b[0])) * dRes)));
            const iy = Math.min(dRes - 1, Math.max(0, Math.round(((py - b[1]) / Math.max(1, b[3] - b[1])) * dRes)));
            return entry.depthArray[iy * dRes + ix];
          }
        }
        return null;
      }
      if (legacyDepthObj && legacyDepthObj.array && legacyDepthObj.meta) {
        const dRes = legacyDepthObj.meta.depth_res;
        const scale = dRes / legacyDepthObj.meta.canvas_px;
        const ix = Math.min(dRes - 1, Math.max(0, Math.round(px * scale)));
        const iy = Math.min(dRes - 1, Math.max(0, Math.round(py * scale)));
        return legacyDepthObj.array[iy * dRes + ix];
      }
      return null;
    }

    const manifest = fetchJson(`${assetsBase}/traffic_manifest.json${verSuffix}`, fetchOpts)
      .then((m) => {
        if (m && m.mode === "sectored" && m.sectors) {
          manifestObj = m;
          if (lastBounds) {
            updateViewport(lastBounds[0], lastBounds[1], lastBounds[2], lastBounds[3], lastZoom);
          }
          return m;
        }
        return null;
      })
      .catch(() => null);

    const trafficData = manifest.then((m) => {
      if (m) return null;
      return fetchJson(`${assetsBase}/traffic.json${verSuffix}`, fetchOpts).catch(() => null);
    });

    const depth = trafficData.then(async (tData) => {
      if (!tData || !tData.depth_map) return null;
      try {
        const depthImg = await loadImage(`${assetsBase}/${tData.depth_map}${verSuffix}`);
        legacyDepthObj = {
          meta: {
            canvas_px: tData.canvas_px,
            world_span_m: tData.world_span_m,
            depth_res: tData.depth_res,
            depth_min_m: tData.depth_min_m,
            depth_max_m: tData.depth_max_m,
            depth_bias_m: tData.depth_bias_m,
            depth_mode: tData.depth_mode || "global",
            depth_grid_n: tData.depth_grid_n || 1
          },
          array: decodeDepthRg(depthImg, tData.depth_res, tData.depth_min_m, tData.depth_max_m)
        };
        return legacyDepthObj;
      } catch (_) {
        return null;
      }
    });

    return {
      spriteMeta,
      spriteSheet,
      manifest,
      trafficData,
      depth,
      sampleDepth,
      updateViewport,
      minSectorZoom: MIN_SECTOR_ZOOM,
      onSectorsChanged(cb) {
        listeners.add(cb);
        return () => listeners.delete(cb);
      },
      getLoadedSectors() {
        return [...loadedSectors.values()];
      },
      getManifestSync() {
        return manifestObj;
      }
    };
  }

  function getViewportPixelBounds() {
    if (!state.map || !state.cityMeta) return null;
    const maxZ = state.cityMeta.max_zoom;
    const bounds = state.map.getBounds();
    const nw = state.map.project(bounds.getNorthWest(), maxZ);
    const se = state.map.project(bounds.getSouthEast(), maxZ);
    return [nw.x, nw.y, se.x, se.y];
  }

  function rebuildMergedShardOverlays() {
    const bMap = new Map();
    const rMap = new Map();
    for (const shard of state.loadedPlaceShards.values()) {
      for (const b of shard.buildings || []) {
        if (!bMap.has(b.id)) bMap.set(b.id, b);
      }
      for (const r of shard.major_roads || []) {
        if (!rMap.has(r.id)) rMap.set(r.id, r);
      }
    }
    state.buildings = [...bMap.values()];
    state.majorRoads = [...rMap.values()];
    if (state.roadsLayer) {
      if (state.map && state.showMajorRoads) state.map.removeLayer(state.roadsLayer);
      state.roadsLayer = null;
      if (state.showMajorRoads) toggleMajorRoadsLayer();
    }
    if (state.buildingsController) {
      state.buildingsController.refresh();
    }
    if (state.pendingHashId) {
      const hashId = state.pendingHashId;
      const allowPan = state.pendingHashPan;
      state.pendingHashId = null;
      resolveInitialHash(hashId, allowPan);
    }
  }

  async function syncPlaceShardsForViewport() {
    if (!state.placesSharded || !state.sectorShardsIndex || !state.activeCity) return;
    const vp = getViewportPixelBounds();
    if (!vp) return;
    const [bx0, by0, bx1, by1] = vp;
    const assetsBase = state.activeAssetsBaseUrl || state.activeBaseUrl || state.activeCity.baseUrl;
    const versionedAssets = Boolean(state.activeAssetsBaseUrl && state.activeAssetsBaseUrl !== state.activeBaseUrl);
    const tileVer = encodeURIComponent((state.cityMeta && state.cityMeta.tiles_version) || getAssetVersion());
    const shardSuffix = versionedAssets ? "" : `?v=${tileVer}`;
    const shardFetchOpts = { immutable: versionedAssets };
    const PLACE_SHARD_COOLDOWN_MS = 30000;
    const visibleIds = new Set();
    const now = performance.now();
    const loads = [];

    Object.values(state.sectorShardsIndex).forEach((meta) => {
      const b = meta.bounds_px;
      if (!b || b.length !== 4) return;
      if (b[2] < bx0 || b[0] > bx1 || b[3] < by0 || b[1] > by1) return;
      visibleIds.add(meta.id);
      const existing = state.loadedPlaceShards.get(meta.id);
      if (existing) {
        existing.lastUsed = now;
        return;
      }
      if (state.pendingPlaceShards.has(meta.id)) return;
      if ((state.failedPlaceShards.get(meta.id) || 0) > now) return;
      state.pendingPlaceShards.add(meta.id);
      loads.push(
        fetchJson(`${assetsBase}/${meta.file}${shardSuffix}`, shardFetchOpts)
          .then((data) => {
            state.failedPlaceShards.delete(meta.id);
            state.loadedPlaceShards.set(meta.id, {
              id: meta.id,
              lastUsed: performance.now(),
              buildings: (data.buildings || [])
                .filter((x) => isValidName(x.name))
                .map((x) => ({
                  ...x,
                  name: String(x.name).trim(),
                  class: isValidName(x.class) ? String(x.class).trim().toLowerCase() : "building"
                })),
              major_roads: (data.major_roads || []).filter((r) => isValidName(r.name))
            });
            return true;
          })
          .catch(() => {
            state.failedPlaceShards.set(meta.id, performance.now() + PLACE_SHARD_COOLDOWN_MS);
            return false;
          })
          .finally(() => state.pendingPlaceShards.delete(meta.id))
      );
    });

    let changed = false;
    if (loads.length > 0) {
      const results = await Promise.all(loads);
      changed = results.some(Boolean);
    }
    if (state.loadedPlaceShards.size > 8) {
      const dropList = [...state.loadedPlaceShards.entries()]
        .filter(([id]) => !visibleIds.has(id))
        .sort((a, b) => a[1].lastUsed - b[1].lastUsed);
      while (state.loadedPlaceShards.size > 8 && dropList.length > 0) {
        const [dropId] = dropList.shift();
        state.loadedPlaceShards.delete(dropId);
        changed = true;
      }
    }
    if (changed) {
      rebuildMergedShardOverlays();
    }
  }

  function showToast(message) {
    dom.toast.textContent = message;
    dom.toast.hidden = false;
    window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(() => {
      dom.toast.hidden = true;
    }, 2400);
  }

  function pxToLatLng(px, py) {
    return state.map.unproject([px, py], state.cityMeta.max_zoom);
  }

  function latLngToPx(latLng) {
    const pt = state.map.project(latLng, state.cityMeta.max_zoom);
    return [Math.round(pt.x), Math.round(pt.y)];
  }

  function getCanvasCenterPx() {
    if (state.cityMeta && Array.isArray(state.cityMeta.rendered_bounds_px) && state.cityMeta.rendered_bounds_px.length === 4) {
      const [x0, y0, x1, y1] = state.cityMeta.rendered_bounds_px;
      return [(x0 + x1) * 0.5, (y0 + y1) * 0.5];
    }
    const half = state.cityMeta ? state.cityMeta.canvas_px * 0.5 : 0;
    return [half, half];
  }

  function getZoomFromMax(offset) {
    if (!state.cityMeta) return 0;
    return Math.max(state.cityMeta.min_zoom, state.cityMeta.max_zoom - offset);
  }

  function getDefaultZoom() {
    if (state.activeCity && typeof state.activeCity.defaultZoom === "number") {
      return state.activeCity.defaultZoom;
    }
    return getZoomFromMax(2);
  }

  function getFocusZoom(isRoad) {
    return isRoad ? getZoomFromMax(2) : getZoomFromMax(1);
  }

  function formatMetersFeet(meters) {
    if (typeof meters !== "number" || !Number.isFinite(meters) || meters <= 0) {
      return null;
    }
    const ft = Math.round(meters * 3.28084);
    return `${Math.round(meters)} m (${ft} ft)`;
  }

  function safeStorageGet(key, fallback) {
    try {
      const val = window.localStorage.getItem(key);
      return val !== null ? val : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function safeStorageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (_) {
      // Ignore private-browsing / quota errors
    }
  }

  function applyTheme(theme) {
    const next = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    safeStorageSet("minicities_theme", next);
    dom.iconSun.hidden = next === "light";
    dom.iconMoon.hidden = next !== "light";
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(cur === "dark" ? "light" : "dark");
  }

  function closeAllPopovers(exceptId) {
    document.querySelectorAll(".popover-panel").forEach((panel) => {
      if (panel.id !== exceptId) {
        panel.hidden = true;
      }
    });
    document.querySelectorAll("[aria-controls]").forEach((btn) => {
      const targetId = btn.getAttribute("aria-controls");
      if (targetId && targetId !== "modal-about") {
        btn.setAttribute("aria-expanded", String(targetId === exceptId));
      }
    });
  }

  function togglePopover(panelId) {
    const panel = document.getElementById(panelId);
    if (!panel) return;
    const willOpen = panel.hidden;
    closeAllPopovers(willOpen ? panelId : null);
    panel.hidden = !willOpen;
    if (willOpen && panelId === "panel-search") {
      window.setTimeout(() => {
        dom.searchInput.focus();
        dom.searchInput.select();
      }, 20);
    }
  }

  function parseInitialUrlState() {
    const params = new URLSearchParams(window.location.search);
    const atRaw = params.get("at");
    let hashId = null;
    if (window.location.hash && window.location.hash.length > 1) {
      try {
        hashId = decodeURIComponent(window.location.hash.slice(1));
      } catch (_) {
        hashId = null;
      }
    }
    let at = null;
    if (atRaw) {
      const parts = atRaw.split(",").map(Number);
      if (parts.length === 3 && parts.every(Number.isFinite)) {
        at = { px: parts[0], py: parts[1], z: parts[2] };
      }
    }
    return {
      cityId: params.get("city"),
      styleId: params.get("style"),
      at,
      hashId
    };
  }

  function syncUrlState() {
    if (state.urlSyncTimer) {
      window.clearTimeout(state.urlSyncTimer);
      state.urlSyncTimer = null;
    }
    if (!state.map || !state.cityMeta) return;
    const [px, py] = latLngToPx(state.map.getCenter());
    const z = Number(state.map.getZoom().toFixed(2));
    const url = new URL(window.location.href);
    url.searchParams.set("at", `${px},${py},${z}`);
    const defaultCity = state.citiesConfig && state.citiesConfig.defaultCity;
    if (state.activeCity && state.activeCity.id !== defaultCity) {
      url.searchParams.set("city", state.activeCity.id);
    } else {
      url.searchParams.delete("city");
    }
    const defaultStyle = state.stylesData && state.stylesData.defaultStyle;
    if (state.activeStyleId && state.activeStyleId !== defaultStyle) {
      url.searchParams.set("style", state.activeStyleId);
    } else {
      url.searchParams.delete("style");
    }
    if (state.selectedItem && state.selectedItem.id && state.selectedItem.kind !== "transit" && state.selectedItem.kind !== "aircraft") {
      url.hash = encodeURIComponent(state.selectedItem.id);
    } else {
      url.hash = "";
    }
    try {
      window.history.replaceState(null, "", url.toString());
    } catch (_) {
      // Ignore browser history rate-limiting / restricted context errors
    }
  }

  function scheduleUrlSync(delayMs = 300) {
    window.clearTimeout(state.urlSyncTimer);
    state.urlSyncTimer = window.setTimeout(() => {
      state.urlSyncTimer = null;
      syncUrlState();
    }, delayMs);
  }

  function getRenderedTileBoxes(cityMeta) {
    if (!cityMeta) return null;
    const sectorCells = Number(cityMeta.sector_cells);
    const cellPx = Number(cityMeta.cell_px);
    if (
      Array.isArray(cityMeta.rendered_sectors) &&
      cityMeta.rendered_sectors.length > 0 &&
      sectorCells > 0 &&
      cellPx > 0
    ) {
      const sectorPx = sectorCells * cellPx;
      const boxes = [];
      for (const sid of cityMeta.rendered_sectors) {
        const m = /^s_(\d+)_(\d+)$/.exec(String(sid));
        if (!m) continue;
        const sx = Number(m[1]);
        const sy = Number(m[2]);
        boxes.push([sx * sectorPx, sy * sectorPx, (sx + 1) * sectorPx, (sy + 1) * sectorPx]);
      }
      if (boxes.length > 0) return boxes;
    }
    if (Array.isArray(cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4) {
      return [cityMeta.rendered_bounds_px];
    }
    return null;
  }

  function resolveTileBaseUrl(city) {
    if (!city) return "";
    const params = new URLSearchParams(window.location.search);
    const host = (window.location.hostname || "").toLowerCase();
    const isLocal = host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "[::1]";
    if (isLocal || params.get("localTiles") === "1") {
      return city.baseUrl;
    }
    return city.prodBaseUrl || city.baseUrl;
  }

  function buildTileLayer(styleEntry) {
    const maxZ = state.cityMeta.max_zoom;
    const canvasPx = state.cityMeta.canvas_px;
    const tilePx = state.cityMeta.tile_px;
    const bounds = L.latLngBounds(
      state.map.unproject([0, canvasPx], maxZ),
      state.map.unproject([canvasPx, 0], maxZ)
    );
    const v = encodeURIComponent(state.cityMeta.tiles_version || getAssetVersion());
    const base = state.activeBaseUrl || state.activeCity.baseUrl;
    const tileUrl = `${base}/${styleEntry.tilePath}?v=${v}`;
    const emptyTileUrl =
      L.Util.emptyImageUrl ||
      "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
    const allowedBoxes = getRenderedTileBoxes(state.cityMeta);

    function tileInBoundsAndSectors(coords, z) {
      if (!Number.isInteger(z) || z < 0 || z > maxZ) return false;
      const maxTiles = Math.pow(2, z);
      if (coords.x < 0 || coords.y < 0 || coords.x >= maxTiles || coords.y >= maxTiles) {
        return false;
      }
      if (allowedBoxes) {
        const tileSpanPx = tilePx * Math.pow(2, maxZ - z);
        const tx0 = coords.x * tileSpanPx;
        const ty0 = coords.y * tileSpanPx;
        const tx1 = tx0 + tileSpanPx;
        const ty1 = ty0 + tileSpanPx;
        let intersects = false;
        for (let i = 0; i < allowedBoxes.length; i += 1) {
          const b = allowedBoxes[i];
          if (tx1 > b[0] && tx0 < b[2] && ty1 > b[1] && ty0 < b[3]) {
            intersects = true;
            break;
          }
        }
        if (!intersects) return false;
      }
      return true;
    }

    if (styleEntry.pmtilesPath && window.pmtiles && typeof window.pmtiles.PMTiles === "function") {
      const archiveUrl = `${base}/${styleEntry.pmtilesPath}`;
      const archive = new window.pmtiles.PMTiles(archiveUrl);

      const SectorAwarePMTilesLayer = L.TileLayer.extend({
        createTile(coords, done) {
          const tile = document.createElement("img");
          tile.alt = "";
          tile.setAttribute("role", "presentation");
          tile.decoding = "async";
          tile._pmCanceled = false;

          const z = this._getZoomForUrl();
          if (!tileInBoundsAndSectors(coords, z)) {
            tile.onload = () => done(null, tile);
            tile.onerror = () => done(null, tile);
            tile.src = emptyTileUrl;
            return tile;
          }

          archive
            .getZxy(z, coords.x, coords.y)
            .then((res) => {
              if (tile._pmCanceled) return;
              if (!res || !res.data || res.data.byteLength === 0) {
                tile.onload = () => done(null, tile);
                tile.onerror = () => done(null, tile);
                tile.src = emptyTileUrl;
                return;
              }
              const blob = new Blob([res.data], { type: "image/jpeg" });
              const objUrl = URL.createObjectURL(blob);
              tile._pmObjUrl = objUrl;
              const cleanup = () => {
                if (tile._pmObjUrl) {
                  URL.revokeObjectURL(tile._pmObjUrl);
                  tile._pmObjUrl = null;
                }
              };
              tile.onload = () => {
                cleanup();
                done(null, tile);
              };
              tile.onerror = () => {
                cleanup();
                tile.onload = () => done(null, tile);
                tile.onerror = () => done(null, tile);
                tile.src = emptyTileUrl;
              };
              tile.src = objUrl;
            })
            .catch(() => {
              if (tile._pmCanceled) return;
              tile.onload = () => done(null, tile);
              tile.onerror = () => done(null, tile);
              tile.src = emptyTileUrl;
            });

          return tile;
        }
      });

      const layer = new SectorAwarePMTilesLayer("", {
        tileSize: tilePx,
        minZoom: state.cityMeta.min_zoom,
        maxZoom: maxZ,
        minNativeZoom: state.cityMeta.min_zoom,
        maxNativeZoom: maxZ,
        noWrap: true,
        bounds,
        errorTileUrl: emptyTileUrl
      });
      layer.on("tileunload", (evt) => {
        if (evt && evt.tile) {
          evt.tile._pmCanceled = true;
          if (evt.tile._pmObjUrl) {
            URL.revokeObjectURL(evt.tile._pmObjUrl);
            evt.tile._pmObjUrl = null;
          }
        }
      });
      return layer;
    }

    const SectorAwareTileLayer = L.TileLayer.extend({
      getTileUrl(coords) {
        const z = this._getZoomForUrl();
        if (!tileInBoundsAndSectors(coords, z)) return emptyTileUrl;
        return L.TileLayer.prototype.getTileUrl.call(this, coords);
      }
    });

    return new SectorAwareTileLayer(tileUrl, {
      tileSize: tilePx,
      minZoom: state.cityMeta.min_zoom,
      maxZoom: maxZ,
      minNativeZoom: state.cityMeta.min_zoom,
      maxNativeZoom: maxZ,
      noWrap: true,
      bounds,
      errorTileUrl: emptyTileUrl
    });
  }

  function switchStyle(styleId) {
    const match = (state.stylesData.styles || []).find((s) => s.id === styleId);
    if (!match || !state.map) return;
    state.activeStyleId = match.id;
    if (state.tileLayer) {
      state.map.removeLayer(state.tileLayer);
    }
    state.tileLayer = buildTileLayer(match).addTo(state.map);
    renderStyleList();
    syncUrlState();
    showToast(`Style: ${match.label}`);
  }

  function renderCityList() {
    const cities = (state.citiesConfig && state.citiesConfig.cities) || [];
    dom.cityList.innerHTML = cities
      .map((city) => {
        const isCurrent = state.activeCity && city.id === state.activeCity.id;
        const isReady = city.status === "ready";
        const badgeText = isReady ? (isCurrent ? "Active" : "Switch") : (city.badge || "Coming soon");
        return `
          <button class="list-item ${isCurrent ? "is-selected" : ""}" type="button" data-city-id="${escapeHtml(city.id)}" ${isReady ? "" : "disabled"}>
            <span class="item-main">
              <span class="item-title">${escapeHtml(city.title || city.name)}</span>
              <span class="item-sub">${escapeHtml(city.areaLabel || "")}</span>
            </span>
            <span class="item-pill">${escapeHtml(badgeText)}</span>
          </button>
        `;
      })
      .join("");

    dom.cityList.querySelectorAll("[data-city-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-city-id");
        if (id && state.activeCity && id !== state.activeCity.id) {
          const url = new URL(window.location.href);
          url.searchParams.set("city", id);
          window.location.href = url.toString();
        } else {
          closeAllPopovers(null);
        }
      });
    });
  }

  function renderStyleList() {
    const activeStyles = (state.stylesData && state.stylesData.styles) || [];
    const availableIds = new Set(activeStyles.map((s) => s.id));
    const cards = [
      ...activeStyles.map((s) => ({ ...s, enabled: true })),
      ...UPCOMING_STYLES.filter((s) => !availableIds.has(s.id)).map((s) => ({ ...s, enabled: false }))
    ].sort((a, b) => {
      const ia = STYLE_ORDER.indexOf(a.id);
      const ib = STYLE_ORDER.indexOf(b.id);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });

    dom.styleList.innerHTML = cards
      .map((style) => {
        const isSelected = style.enabled && style.id === state.activeStyleId;
        const badge = !style.enabled ? "Coming soon" : isSelected ? "Active" : "Select";
        return `
          <button class="list-item ${isSelected ? "is-selected" : ""}" type="button" data-style-id="${escapeHtml(style.id)}" ${style.enabled ? "" : "disabled"}>
            <span class="item-main">
              <span class="item-title">${escapeHtml(style.label)}</span>
              <span class="item-sub">${escapeHtml(style.description || "")}</span>
            </span>
            <span class="item-pill">${escapeHtml(badge)}</span>
          </button>
        `;
      })
      .join("");

    dom.styleList.querySelectorAll("[data-style-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const styleId = btn.getAttribute("data-style-id");
        if (styleId) {
          switchStyle(styleId);
          closeAllPopovers(null);
        }
      });
    });
  }

  function selectItem(item, options) {
    const opts = options || {};
    state.selectedItem = item;
    if (!item) {
      dom.selectedCard.hidden = true;
      dom.selectedCategory.style.background = "";
      dom.selectedCategory.style.color = "";
      if (state.transitController) {
        state.transitController.clearSelection();
      }
      if (state.aircraftController) {
        state.aircraftController.clearSelection();
      }
      updateLandmarkPillSelection();
      updatePlacesListSelection();
      if (state.buildingsController) {
        state.buildingsController.refresh();
      }
      syncUrlState();
      return;
    }

    const isTransit = item.kind === "transit";
    const isAircraft = item.kind === "aircraft";
    if (!isTransit && state.transitController) {
      state.transitController.clearSelection();
    }
    if (!isAircraft && state.aircraftController) {
      state.aircraftController.clearSelection();
    }
    const isPark = item.category === "park";
    const isRoad = item.category === "road" || item.kind === "road";
    const pxVal = typeof item.px === "number" ? item.px : (item.label_point ? item.label_point[0] : null);
    const pyVal = typeof item.py === "number" ? item.py : (item.label_point ? item.label_point[1] : null);

    dom.selectedCategory.textContent = isTransit
      ? (item.category || "Live Transit")
      : isAircraft
      ? (item.category || "Live Aircraft")
      : isPark
      ? "Park"
      : isRoad
      ? "Major Road"
      : item.kind === "building"
      ? "Building"
      : "Landmark";
    dom.selectedCategory.classList.toggle("is-park", isPark);
    dom.selectedCategory.classList.toggle("is-road", isRoad);
    dom.selectedCategory.classList.toggle("is-transit", isTransit && !item.underground);
    dom.selectedCategory.classList.toggle("is-underground", isTransit && Boolean(item.underground));
    dom.selectedCategory.classList.toggle("is-aircraft", isAircraft);
    if (isTransit && item.lineColor && !item.underground) {
      dom.selectedCategory.style.background = item.lineColor;
      dom.selectedCategory.style.color = isLightHexColor(item.lineColor) ? "#111827" : "#ffffff";
    } else {
      dom.selectedCategory.style.background = "";
      dom.selectedCategory.style.color = "";
    }
    dom.selectedTitle.textContent = item.name;

    const metaParts = [];
    if ((isTransit || isAircraft) && item.metaLine) {
      metaParts.push(item.metaLine);
    } else if (isRoad) {
      const roadMeta = ROAD_CLASS_META[item.road_class] || ROAD_CLASS_META.secondary;
      metaParts.push(roadMeta.label);
    } else if (item.height_ft) {
      metaParts.push(`${item.height_ft} ft`);
    } else if (item.height_m) {
      const dim = formatMetersFeet(item.height_m);
      if (dim) metaParts.push(`Est. height ${dim}`);
    }
    if (!isRoad && !isTransit && !isAircraft && item.class) {
      metaParts.push(item.class);
    }
    if (typeof pxVal === "number" && typeof pyVal === "number") {
      metaParts.push(`${Math.round(pxVal)}, ${Math.round(pyVal)} px`);
    }
    dom.selectedMeta.textContent = metaParts.join(" · ");

    if (item.description) {
      dom.selectedDesc.textContent = item.description;
      dom.selectedDesc.hidden = false;
    } else if (isRoad) {
      const roadMeta = ROAD_CLASS_META[item.road_class] || ROAD_CLASS_META.secondary;
      dom.selectedDesc.textContent = `${roadMeta.label} corridor in ${getAreaLabel()} (Overture Maps transportation network).`;
      dom.selectedDesc.hidden = false;
    } else {
      dom.selectedDesc.textContent = `Overture named ${item.class || "structure"} mapped onto the ${getAreaLabel()} terrain canvas.`;
      dom.selectedDesc.hidden = false;
    }

    dom.selectedCard.hidden = false;
    updateLandmarkPillSelection();
    updatePlacesListSelection();
    if (state.buildingsController) {
      state.buildingsController.refresh();
    }

    if (opts.pan !== false && state.map && typeof pxVal === "number" && typeof pyVal === "number") {
      const targetZoom = Math.max(
        state.map.getZoom(),
        typeof opts.minZoom === "number" ? opts.minZoom : getFocusZoom(isRoad)
      );
      state.map.setView(pxToLatLng(pxVal, pyVal), targetZoom, { animate: true, duration: 0.45 });
    }
    syncUrlState();
  }

  function updatePlacesListSelection() {
    const activeId = state.selectedItem ? state.selectedItem.id : null;
    dom.placesList.querySelectorAll("[data-place-id]").forEach((btn) => {
      btn.classList.toggle("is-selected", btn.getAttribute("data-place-id") === activeId);
    });
  }

  function updateLandmarkPillSelection() {
    const activeId = state.selectedItem ? state.selectedItem.id : null;
    state.landmarkMarkers.forEach(({ item, marker }) => {
      const isSelected = item.id === activeId;
      const isPark = item.category === "park";
      if (typeof marker.setZIndexOffset === "function") {
        marker.setZIndexOffset(isSelected ? 500 : isPark ? 50 : 120);
      }
      const el = marker.getElement();
      if (!el) return;
      const pill = el.querySelector(".tw-pin-pill");
      if (pill) {
        pill.classList.toggle("is-selected", isSelected);
      }
    });
  }

  function isFlagshipPlace(place, idx) {
    if (place && place.flagship) return true;
    if (place && state.cityFlagshipIds.has(place.id)) return true;
    if (!state.hasExplicitFlagships && idx < 12) return true;
    return false;
  }

  function rebuildLandmarkMarkers() {
    if (!state.map) return;

    const zoom = state.map.getZoom();
    const desired = new Map();
    for (let idx = 0; idx < state.places.length; idx++) {
      const p = state.places[idx];
      if (p.category === "park" && !state.showParks) continue;
      if (p.category !== "park" && !state.showLandmarks) continue;
      if (zoom < getZoomFromMax(2) && !isFlagshipPlace(p, idx)) continue;
      desired.set(p.id, p);
    }

    for (const [id, entry] of state.landmarkMarkers.entries()) {
      if (!desired.has(id)) {
        state.map.removeLayer(entry.marker);
        state.landmarkMarkers.delete(id);
      }
    }

    const activeId = state.selectedItem ? state.selectedItem.id : null;
    for (const [id, place] of desired.entries()) {
      if (state.landmarkMarkers.has(id)) {
        state.landmarkMarkers.get(id).item = place;
        continue;
      }
      const isPark = place.category === "park";
      const isSelected = activeId === place.id;
      const icon = L.divIcon({
        className: "tw-pin-marker",
        iconSize: null,
        html: `<button type="button" class="tw-pin-pill ${isPark ? "is-park" : ""} ${isSelected ? "is-selected" : ""}"><span class="tw-pin-dot"></span><span>${escapeHtml(place.name)}</span></button>`
      });
      const marker = L.marker(pxToLatLng(place.px, place.py), {
        icon,
        keyboard: false,
        zIndexOffset: isSelected ? 500 : isPark ? 50 : 120
      });
      marker.on("click", (evt) => {
        L.DomEvent.stopPropagation(evt);
        closeAllPopovers(null);
        selectItem({ ...place, kind: "curated" }, { pan: true, minZoom: getFocusZoom(false) });
      });
      marker.addTo(state.map);
      state.landmarkMarkers.set(id, { item: place, marker });
    }

    updateLandmarkPillSelection();
  }

  function rebuildNeighborhoodMarkers() {
    if (!state.map) return;

    const desired = new Map();
    if (state.showNeighborhoods && state.neighborhoods.length) {
      const zoom = state.map.getZoom();
      const majorMaxZ = getZoomFromMax(1);
      const districtMinZ = getZoomFromMax(2);
      for (const nbhd of state.neighborhoods) {
        const isMajor = nbhd.tier === "major";
        if (isMajor && zoom > majorMaxZ) continue;
        if (!isMajor && zoom < districtMinZ) continue;
        desired.set(nbhd.id || nbhd.name, nbhd);
      }
    }

    for (const [id, entry] of state.neighborhoodMarkers.entries()) {
      if (!desired.has(id)) {
        state.map.removeLayer(entry.marker);
        state.neighborhoodMarkers.delete(id);
      }
    }

    for (const [id, nbhd] of desired.entries()) {
      if (state.neighborhoodMarkers.has(id)) {
        state.neighborhoodMarkers.get(id).item = nbhd;
        continue;
      }
      const isMajor = nbhd.tier === "major";
      const icon = L.divIcon({
        className: "tw-nbhd-marker",
        iconSize: null,
        html: `<span class="tw-nbhd-label ${isMajor ? "is-major" : "is-district"}">${escapeHtml(nbhd.name)}</span>`
      });
      const marker = L.marker(pxToLatLng(nbhd.px, nbhd.py), {
        icon,
        interactive: false,
        keyboard: false,
        zIndexOffset: -50
      });
      marker.addTo(state.map);
      state.neighborhoodMarkers.set(id, { item: nbhd, marker });
    }
  }

  function getRenderedSectorBoxesForShields(cityMeta) {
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
        boxes.push([sx * sectorPx, sy * sectorPx, (sx + 1) * sectorPx, (sy + 1) * sectorPx]);
      }
      if (boxes.length) {
        if (Array.isArray(cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4) {
          const rb = cityMeta.rendered_bounds_px;
          const clipped = [];
          for (let i = 0; i < boxes.length; i++) {
            const b = boxes[i];
            const cx0 = Math.max(b[0], rb[0]);
            const cy0 = Math.max(b[1], rb[1]);
            const cx1 = Math.min(b[2], rb[2]);
            const cy1 = Math.min(b[3], rb[3]);
            if (cx1 > cx0 && cy1 > cy0) clipped.push([cx0, cy0, cx1, cy1]);
          }
          return clipped;
        }
        return boxes;
      }
    }
    if (cityMeta && Array.isArray(cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4) {
      return [cityMeta.rendered_bounds_px];
    }
    const c = (cityMeta && cityMeta.canvas_px) || 0;
    return [[0, 0, c, c]];
  }

  function rebuildHighwayShields() {
    if (!state.map) return;

    const desired = new Map();
    if (state.showHighways && state.highways.length && state.cityMeta) {
      const zoom = state.map.getZoom();
      const maxZ = state.cityMeta.max_zoom;
      const majorMinZ = Math.max(state.cityMeta.min_zoom, maxZ - 7);
      const detailMinZ = getZoomFromMax(3);
      for (const sh of state.highways) {
        const isMajor = sh.tier === "major";
        if (isMajor && zoom < majorMinZ) continue;
        if (!isMajor && zoom < detailMinZ) continue;
        desired.set(sh.id, sh);
      }
    }

    for (const [id, entry] of state.highwayMarkers.entries()) {
      if (!desired.has(id)) {
        state.map.removeLayer(entry.marker);
        state.highwayMarkers.delete(id);
      }
    }

    for (const [id, sh] of desired.entries()) {
      if (state.highwayMarkers.has(id)) continue;
      const tierCls = sh.tier === "major" ? "is-major" : "is-detail";
      let html;
      if (sh.kind === "interstate") {
        html = `<span class="tw-hw-shield is-interstate ${tierCls}" aria-hidden="true"><span class="tw-hw-crown"></span><span class="tw-hw-num">${escapeHtml(sh.ref)}</span></span>`;
      } else if (sh.kind === "us") {
        html = `<span class="tw-hw-shield is-us ${tierCls}" aria-hidden="true"><span class="tw-hw-num">${escapeHtml(sh.label)}</span></span>`;
      } else {
        html = `<span class="tw-hw-shield is-state ${tierCls}" aria-hidden="true"><span class="tw-hw-num">${escapeHtml(sh.label)}</span></span>`;
      }
      const icon = L.divIcon({
        className: "tw-hw-marker",
        iconSize: null,
        html
      });
      const marker = L.marker(pxToLatLng(sh.px, sh.py), {
        icon,
        interactive: false,
        keyboard: false,
        zIndexOffset: -20
      });
      marker.addTo(state.map);
      state.highwayMarkers.set(id, { item: sh, marker });
    }
  }

  function toggleMajorRoadsLayer() {
    if (!state.map) return;
    if (!state.showMajorRoads) {
      if (state.roadsLayer) {
        state.map.removeLayer(state.roadsLayer);
      }
      return;
    }

    if (!state.roadsLayer) {
      state.roadsRenderer = L.canvas({ padding: 0.4 });
      state.roadsLayer = L.layerGroup();

      const sortedRoads = [...state.majorRoads].sort((a, b) => {
        const pa = (ROAD_CLASS_META[a.road_class] || ROAD_CLASS_META.secondary).priority;
        const pb = (ROAD_CLASS_META[b.road_class] || ROAD_CLASS_META.secondary).priority;
        if (pb !== pa) return pb - pa;
        return (b.length_px || 0) - (a.length_px || 0);
      });

      sortedRoads.forEach((road) => {
        const style = ROAD_CLASS_META[road.road_class] || ROAD_CLASS_META.secondary;
        const [cx, cy] = getCanvasCenterPx();
        const px = road.label_point ? road.label_point[0] : cx;
        const py = road.label_point ? road.label_point[1] : cy;
        const payload = { ...road, kind: "road", category: "road", px, py };

        (road.polylines || []).forEach((line) => {
          if (line.length < 2) return;
          const latLngs = line.map((pt) => pxToLatLng(pt[0], pt[1]));
          const poly = L.polyline(latLngs, {
            renderer: state.roadsRenderer,
            color: style.color,
            weight: style.weight,
            opacity: style.opacity,
            lineCap: "round",
            lineJoin: "round"
          });
          poly.bindTooltip(escapeHtml(road.label || road.name), { sticky: true });
          poly.on("click", (evt) => {
            L.DomEvent.stopPropagation(evt);
            closeAllPopovers(null);
            selectItem(payload, { pan: false });
          });
          poly.addTo(state.roadsLayer);
        });
      });

      const placedLabels = [];
      const minSpacingSq = 150 * 150;
      sortedRoads.forEach((road) => {
        if (!road.label_point || road.label_point.length !== 2) return;
        const lx = road.label_point[0];
        const ly = road.label_point[1];
        const tooClose = placedLabels.some((pt) => {
          const dx = pt[0] - lx;
          const dy = pt[1] - ly;
          return dx * dx + dy * dy < minSpacingSq;
        });
        if (tooClose) return;
        placedLabels.push([lx, ly]);

        const clsName = road.road_class || "secondary";
        const payload = { ...road, kind: "road", category: "road", px: lx, py: ly };
        const icon = L.divIcon({
          className: "tw-road-marker",
          iconSize: null,
          html: `<button type="button" class="tw-road-pill is-${escapeHtml(clsName)}"><span class="tw-road-pip"></span><span>${escapeHtml(road.label || road.name)}</span></button>`
        });
        const marker = L.marker(pxToLatLng(lx, ly), {
          icon,
          keyboard: false,
          zIndexOffset: clsName === "motorway" ? 90 : 40
        });
        marker.on("click", (evt) => {
          L.DomEvent.stopPropagation(evt);
          closeAllPopovers(null);
          selectItem(payload, { pan: true, minZoom: getFocusZoom(true) });
        });
        marker.addTo(state.roadsLayer);
      });
    }
    state.roadsLayer.addTo(state.map);
  }

  function createBuildingsCanvasLayer(map) {
    const pane = map.getPane("buildingsPane") || map.createPane("buildingsPane");
    pane.style.zIndex = "355";
    pane.style.pointerEvents = "none";

    const canvas = document.createElement("canvas");
    canvas.className = "tw-buildings-canvas";
    pane.appendChild(canvas);
    const ctx = canvas.getContext("2d");

    const tooltip = L.tooltip({
      direction: "top",
      offset: [0, -6],
      className: "tw-bldg-tooltip"
    });

    let isEnabled = false;
    let isZooming = false;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let viewW = 0;
    let viewH = 0;
    let lastStyleW = 0;
    let lastStyleH = 0;
    let visibleHits = [];
    let hoveredId = null;
    let tooltipOpen = false;

    function closeTooltip() {
      if (tooltipOpen) {
        map.closeTooltip(tooltip);
        tooltipOpen = false;
      }
      if (hoveredId !== null) {
        hoveredId = null;
      }
    }

    function syncLayout() {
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

    function draw() {
      if (!isEnabled || isZooming || !state.cityMeta) {
        visibleHits = [];
        clearCanvas();
        return;
      }
      syncLayout();
      clearCanvas();

      const maxZ = state.cityMeta.max_zoom;
      const z = map.getZoom();
      const scaleZ = Math.pow(2, z - maxZ);
      const originPt = map.latLngToContainerPoint(map.unproject([0, 0], maxZ));
      const pad = 24 / scaleZ;
      const minPx = -originPt.x / scaleZ - pad;
      const maxPx = (viewW - originPt.x) / scaleZ + pad;
      const minPy = -originPt.y / scaleZ - pad;
      const maxPy = (viewH - originPt.y) / scaleZ + pad;

      const selectedId =
        state.selectedItem && state.selectedItem.kind === "building" ? state.selectedItem.id : null;
      const nextHits = [];
      let hoveredHit = null;
      let selectedHit = null;

      ctx.save();
      ctx.scale(dpr, dpr);

      ctx.beginPath();
      const list = state.buildings;
      for (let i = 0; i < list.length; i++) {
        const b = list[i];
        if (b.px < minPx || b.px > maxPx || b.py < minPy || b.py > maxPy) continue;
        const sx = originPt.x + b.px * scaleZ;
        const sy = originPt.y + b.py * scaleZ;
        const hit = { b, sx, sy };
        nextHits.push(hit);
        if (b.id === hoveredId) hoveredHit = hit;
        if (b.id === selectedId) selectedHit = hit;
        ctx.moveTo(sx + 4.5, sy);
        ctx.arc(sx, sy, 4.5, 0, Math.PI * 2);
      }
      ctx.fillStyle = "rgba(229, 154, 71, 0.72)";
      ctx.fill();
      ctx.strokeStyle = "#f4f6f8";
      ctx.lineWidth = 1;
      ctx.stroke();

      const drawHighlight = (hit) => {
        ctx.beginPath();
        ctx.arc(hit.sx, hit.sy, 6, 0, Math.PI * 2);
        ctx.fillStyle = "#e59a47";
        ctx.fill();
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 2;
        ctx.stroke();
      };
      if (selectedHit) drawHighlight(selectedHit);
      if (hoveredHit && (!selectedHit || hoveredHit.b.id !== selectedHit.b.id)) {
        drawHighlight(hoveredHit);
      }

      ctx.restore();
      visibleHits = nextHits;
    }

    function findClosestHit(containerPt) {
      if (!isEnabled || !visibleHits.length) return null;
      let best = null;
      let bestDist = 10;
      for (let i = 0; i < visibleHits.length; i++) {
        const h = visibleHits[i];
        const d = Math.hypot(containerPt.x - h.sx, containerPt.y - h.sy);
        if (d <= bestDist) {
          bestDist = d;
          best = h;
        }
      }
      return best;
    }

    function onMouseMove(evt) {
      if (!isEnabled || isZooming || !visibleHits.length) {
        if (hoveredId !== null || tooltipOpen) {
          closeTooltip();
          draw();
        }
        return;
      }
      const best = findClosestHit(evt.containerPoint);
      if (best) {
        const changed = hoveredId !== best.b.id;
        hoveredId = best.b.id;
        tooltip.setContent(escapeHtml(best.b.name));
        tooltip.setLatLng(pxToLatLng(best.b.px, best.b.py));
        if (!tooltipOpen) {
          tooltip.openOn(map);
          tooltipOpen = true;
        }
        if (changed) draw();
      } else if (hoveredId !== null || tooltipOpen) {
        closeTooltip();
        draw();
      }
    }

    function onMouseOut() {
      if (hoveredId !== null || tooltipOpen) {
        closeTooltip();
        draw();
      }
    }

    function onMapClick(evt) {
      if (!isEnabled || isZooming || !visibleHits.length) return;
      const best = findClosestHit(evt.containerPoint);
      if (best) {
        closeAllPopovers(null);
        selectItem({ ...best.b, kind: "building", category: "building" }, { pan: true, minZoom: getFocusZoom(false) });
        draw();
      }
    }

    function onZoomStart() {
      isZooming = true;
      closeTooltip();
      visibleHits = [];
      clearCanvas();
    }

    function onZoomEnd() {
      isZooming = false;
      draw();
    }

    function onMoveOrResize() {
      if (!isZooming) {
        draw();
      }
    }

    map.on("zoomstart", onZoomStart);
    map.on("zoomend", onZoomEnd);
    map.on("move", onMoveOrResize);
    map.on("viewreset", onMoveOrResize);
    map.on("resize", onMoveOrResize);
    map.on("mousemove", onMouseMove);
    map.on("mouseout", onMouseOut);
    map.on("click", onMapClick);

    const api = {
      setEnabled(flag) {
        isEnabled = Boolean(flag);
        if (!isEnabled) {
          closeTooltip();
          visibleHits = [];
          clearCanvas();
        } else {
          draw();
        }
      },
      refresh() {
        draw();
      },
      getStats() {
        const first = visibleHits.length ? visibleHits[0] : null;
        return {
          enabled: isEnabled,
          totalBuildings: state.buildings.length,
          visibleCount: visibleHits.length,
          hoveredId,
          sampleHit: first
            ? { id: first.b.id, name: first.b.name, sx: Math.round(first.sx), sy: Math.round(first.sy) }
            : null
        };
      }
    };

    if (window.MiniCitiesGeo && typeof window.MiniCitiesGeo.isDebugEnabled === "function" && window.MiniCitiesGeo.isDebugEnabled()) {
      window.__miniCitiesBuildingsStats = () => api.getStats();
    }
    return api;
  }

  function toggleAllBuildingsLayer() {
    if (!state.map || !state.buildingsController) return;
    state.buildingsController.setEnabled(state.showAllBuildings);
  }

  function getFilteredPlaces() {
    const q = (state.placesQuery || "").trim().toLowerCase();
    return state.places.filter((p) => {
      if (state.placesFilter !== "all" && p.category !== state.placesFilter) {
        return false;
      }
      if (!q) return true;
      const hay = `${p.name || ""} ${p.category || ""} ${p.description || ""}`.toLowerCase();
      return hay.includes(q);
    });
  }

  function renderPlacesList() {
    const filtered = getFilteredPlaces();
    if (dom.placesMeta) {
      const total = state.places.length;
      dom.placesMeta.textContent =
        filtered.length === total
          ? `Showing ${total.toLocaleString()} curated places`
          : `Showing ${filtered.length.toLocaleString()} of ${total.toLocaleString()} places`;
    }

    if (!filtered.length) {
      dom.placesList.innerHTML = `<div class="panel-submeta">No places matched "${escapeHtml(state.placesQuery)}".</div>`;
      return;
    }

    dom.placesList.innerHTML = filtered
      .map((p) => {
        const pillClass = p.category === "park" ? "pill-park" : "pill-landmark";
        const isSelected = state.selectedItem && state.selectedItem.id === p.id;
        return `
          <button class="list-item ${isSelected ? "is-selected" : ""}" type="button" data-place-id="${escapeHtml(p.id)}">
            <span class="item-main">
              <span class="item-title">${escapeHtml(p.name)}</span>
              <span class="item-sub">${escapeHtml(p.description || "")}</span>
            </span>
            <span class="item-pill ${pillClass}">${escapeHtml(p.category)}</span>
          </button>
        `;
      })
      .join("");

    dom.placesList.querySelectorAll("[data-place-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-place-id");
        const target = state.places.find((p) => p.id === id);
        if (target) {
          selectItem({ ...target, kind: "curated" }, { pan: true, minZoom: getFocusZoom(false) });
        }
      });
    });
  }

  function renderSearchResults(queryRaw) {
    const query = queryRaw.trim().toLowerCase();
    const curatedHits = [];
    const roadHits = [];
    const buildingHits = [];
    const seenCuratedNames = new Set();

    state.places.forEach((p, idx) => {
      const nameLower = String(p.name || "").toLowerCase();
      const hay = `${nameLower} ${p.category || ""} ${p.description || ""}`.toLowerCase();
      if (!query || hay.includes(query)) {
        let rank = 3;
        if (query) {
          if (nameLower === query) rank = 0;
          else if (nameLower.startsWith(query)) rank = 1;
          else if (nameLower.includes(query)) rank = 2;
        }
        curatedHits.push({ ...p, kind: "curated", _rank: rank, _idx: idx });
        seenCuratedNames.add(nameLower);
      }
    });
    if (query) {
      curatedHits.sort((a, b) => (a._rank - b._rank) || (a._idx - b._idx));
    }

    if (query) {
      for (const r of state.majorRoads) {
        const hay = `${r.name} ${r.label || ""} ${r.road_class || ""}`.toLowerCase();
        if (hay.includes(query)) {
          const [cx, cy] = getCanvasCenterPx();
          const px = r.label_point ? r.label_point[0] : cx;
          const py = r.label_point ? r.label_point[1] : cy;
          roadHits.push({ ...r, kind: "road", category: "road", px, py });
          if (roadHits.length >= 12) break;
        }
      }
      for (const b of state.buildings) {
        const hay = `${b.name} ${b.class || ""}`.toLowerCase();
        if (hay.includes(query) && !seenCuratedNames.has(b.name.toLowerCase())) {
          buildingHits.push({ ...b, kind: "building", category: "building" });
          if (buildingHits.length >= 25) break;
        }
      }
    }

    const totalRoads = state.majorRoadsTotal || state.majorRoads.length;
    const totalBuildings = state.buildingsTotal || state.buildings.length;
    const combined = query ? [...curatedHits, ...roadHits, ...buildingHits].slice(0, 35) : curatedHits;
    dom.searchMeta.textContent = query
      ? `${combined.length} matching place${combined.length === 1 ? "" : "s"}`
      : `Showing ${curatedHits.length} curated landmarks & parks — type to search ${totalRoads.toLocaleString()} roads & ${totalBuildings.toLocaleString()} buildings`;

    if (!combined.length) {
      state.lastSearchResults = [];
      dom.searchResults.innerHTML = `<div class="panel-submeta">No landmarks, roads, or buildings matched "${escapeHtml(queryRaw)}".</div>`;
      return;
    }

    state.lastSearchResults = combined;
    dom.searchResults.innerHTML = combined
      .map((item, idx) => {
        const isPark = item.category === "park";
        const isRoad = item.kind === "road";
        const isCurated = item.kind === "curated";
        const pillClass = isPark ? "pill-park" : isRoad ? "pill-road" : isCurated ? "pill-landmark" : "";
        const pillLabel = isCurated
          ? item.category
          : isRoad
          ? (ROAD_CLASS_META[item.road_class] || ROAD_CLASS_META.secondary).label
          : (item.class || "building");
        const subText = item.description
          || (isRoad ? `Major ${getAreaLabel()} corridor` : item.height_m ? `Est. height ${Math.round(item.height_m)} m` : "Named building");
        return `
          <button class="list-item" type="button" data-search-idx="${idx}">
            <span class="item-main">
              <span class="item-title">${escapeHtml(item.name)}</span>
              <span class="item-sub">${escapeHtml(subText)}</span>
            </span>
            <span class="item-pill ${pillClass}">${escapeHtml(pillLabel)}</span>
          </button>
        `;
      })
      .join("");
  }

  function getMinimapBounds() {
    if (state.cityMeta && Array.isArray(state.cityMeta.minimap_bounds_px) && state.cityMeta.minimap_bounds_px.length === 4) {
      return state.cityMeta.minimap_bounds_px;
    }
    const c = state.cityMeta ? state.cityMeta.canvas_px : 1;
    return [0, 0, c, c];
  }

  function updateMinimapViewport() {
    if (!state.map || !state.cityMeta) return;
    const maxZ = state.cityMeta.max_zoom;
    const [mx0, my0, mx1, my1] = getMinimapBounds();
    const mw = Math.max(1, mx1 - mx0);
    const mh = Math.max(1, my1 - my0);
    const bounds = state.map.getBounds();
    const nw = state.map.project(bounds.getNorthWest(), maxZ);
    const se = state.map.project(bounds.getSouthEast(), maxZ);

    const leftPct = Math.max(0, Math.min(100, ((nw.x - mx0) / mw) * 100));
    const topPct = Math.max(0, Math.min(100, ((nw.y - my0) / mh) * 100));
    const rightPct = Math.max(0, Math.min(100, ((se.x - mx0) / mw) * 100));
    const bottomPct = Math.max(0, Math.min(100, ((se.y - my0) / mh) * 100));

    dom.minimapViewport.style.left = `${leftPct}%`;
    dom.minimapViewport.style.top = `${topPct}%`;
    dom.minimapViewport.style.width = `${Math.max(4, rightPct - leftPct)}%`;
    dom.minimapViewport.style.height = `${Math.max(4, bottomPct - topPct)}%`;
  }

  function panFromMinimapEvent(evt) {
    const rect = dom.minimapCard.getBoundingClientRect();
    const relX = Math.max(0, Math.min(1, (evt.clientX - rect.left) / rect.width));
    const relY = Math.max(0, Math.min(1, (evt.clientY - rect.top) / rect.height));
    const [mx0, my0, mx1, my1] = getMinimapBounds();
    const px = mx0 + relX * (mx1 - mx0);
    const py = my0 + relY * (my1 - my0);
    state.map.panTo(pxToLatLng(px, py), { animate: false });
  }

  function updateZoomReadout() {
    if (!state.map) return;
    dom.zoomBadge.textContent = `z${Number(state.map.getZoom().toFixed(2))}`;
  }

  function resetView() {
    const center = state.activeCity.defaultCenterPx || getCanvasCenterPx();
    const z = getDefaultZoom();
    state.map.setView(pxToLatLng(center[0], center[1]), z, { animate: true, duration: 0.45 });
  }

  async function copyShareUrl() {
    syncUrlState();
    const shareUrl = window.location.href;
    try {
      await navigator.clipboard.writeText(shareUrl);
      showToast("Link copied to clipboard");
    } catch (_) {
      window.prompt("Copy map link:", shareUrl);
    }
  }

  function bindUiEvents() {
    document.getElementById("btn-city").addEventListener("click", () => togglePopover("panel-city"));
    document.querySelectorAll(".nav-btn[data-panel]").forEach((btn) => {
      btn.addEventListener("click", () => togglePopover(btn.getAttribute("data-panel")));
    });
    document.getElementById("btn-compass").addEventListener("click", () => togglePopover("panel-compass"));
    document.getElementById("btn-share").addEventListener("click", copyShareUrl);

    document.getElementById("btn-about").addEventListener("click", () => {
      closeAllPopovers(null);
      dom.modalAbout.hidden = false;
    });
    document.getElementById("about-close").addEventListener("click", () => {
      dom.modalAbout.hidden = true;
    });
    dom.modalAbout.addEventListener("click", (evt) => {
      if (evt.target === dom.modalAbout) {
        dom.modalAbout.hidden = true;
      }
    });

    dom.btnTheme.addEventListener("click", toggleTheme);
    document.getElementById("btn-zoom-in").addEventListener("click", () => state.map.zoomIn());
    document.getElementById("btn-zoom-out").addEventListener("click", () => state.map.zoomOut());
    document.getElementById("btn-reset-view").addEventListener("click", () => {
      resetView();
      closeAllPopovers(null);
    });
    const btnFullscreen = document.getElementById("btn-fullscreen");
    if (btnFullscreen) {
      const canFullscreen =
        typeof document.documentElement.requestFullscreen === "function" &&
        document.fullscreenEnabled !== false;
      if (!canFullscreen) {
        btnFullscreen.hidden = true;
      } else {
        btnFullscreen.addEventListener("click", () => {
          if (!document.fullscreenElement) {
            document.documentElement.requestFullscreen().catch(() => {});
          } else if (typeof document.exitFullscreen === "function") {
            document.exitFullscreen().catch(() => {});
          }
        });
      }
    }

    dom.selectedClose.addEventListener("click", () => selectItem(null));
    dom.selectedCenter.addEventListener("click", () => {
      if (state.selectedItem) {
        const [cx, cy] = getCanvasCenterPx();
        const px = typeof state.selectedItem.px === "number" ? state.selectedItem.px : (state.selectedItem.label_point ? state.selectedItem.label_point[0] : cx);
        const py = typeof state.selectedItem.py === "number" ? state.selectedItem.py : (state.selectedItem.label_point ? state.selectedItem.label_point[1] : cy);
        state.map.setView(pxToLatLng(px, py), Math.max(state.map.getZoom(), getFocusZoom(state.selectedItem.kind === "road")), { animate: true, duration: 0.4 });
      }
    });
    dom.selectedCopy.addEventListener("click", copyShareUrl);

    dom.searchInput.addEventListener("input", (evt) => {
      const value = evt.target.value;
      window.clearTimeout(state.searchTimer);
      state.searchTimer = window.setTimeout(() => {
        state.searchTimer = null;
        renderSearchResults(value);
      }, 120);
    });

    if (dom.placesFilterInput) {
      dom.placesFilterInput.addEventListener("input", (evt) => {
        state.placesQuery = evt.target.value || "";
        renderPlacesList();
      });
    }

    if (dom.btnRandomPlace) {
      dom.btnRandomPlace.addEventListener("click", () => {
        const filtered = getFilteredPlaces();
        if (!filtered.length) return;
        const curId = state.selectedItem ? state.selectedItem.id : null;
        const pool = filtered.length > 1 ? filtered.filter((p) => p.id !== curId) : filtered;
        const pick = pool[Math.floor(Math.random() * pool.length)];
        closeAllPopovers(null);
        selectItem({ ...pick, kind: "curated" }, { pan: true, minZoom: getFocusZoom(false) });
      });
    }

    dom.searchResults.addEventListener("click", (evt) => {
      const btn = evt.target && evt.target.closest ? evt.target.closest("[data-search-idx]") : null;
      if (!btn || !dom.searchResults.contains(btn)) return;
      const idx = Number(btn.getAttribute("data-search-idx"));
      const chosen = state.lastSearchResults[idx];
      if (!chosen) return;
      if (chosen.kind === "road" && !state.showMajorRoads) {
        state.showMajorRoads = true;
        dom.toggleRoads.checked = true;
        toggleMajorRoadsLayer();
      }
      selectItem(chosen, { pan: true, minZoom: getFocusZoom(chosen.kind === "road") });
      closeAllPopovers(null);
    });

    document.querySelectorAll("#panel-places .seg-tab[data-filter]").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll("#panel-places .seg-tab[data-filter]").forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        state.placesFilter = tab.getAttribute("data-filter") || "all";
        renderPlacesList();
      });
    });

    document.querySelectorAll("#panel-style .seg-tab[data-time]").forEach((tab) => {
      tab.addEventListener("click", () => {
        const mode = tab.getAttribute("data-time") || "day";
        document.querySelectorAll("#panel-style .seg-tab[data-time]").forEach((t) => {
          t.classList.toggle("active", t === tab);
        });
        if (state.weatherController) {
          state.weatherController.setTimeMode(mode);
        }
      });
    });

    document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((tab) => {
      tab.addEventListener("click", () => {
        const mode = tab.getAttribute("data-weather") || "clear";
        document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((t) => {
          t.classList.toggle("active", t === tab);
        });
        if (state.weatherController) {
          state.weatherController.setWeatherMode(mode);
        }
      });
    });

    if (dom.weatherPill) {
      dom.weatherPill.addEventListener("click", () => togglePopover("panel-style"));
    }

    dom.toggleLandmarks.addEventListener("change", () => {
      state.showLandmarks = dom.toggleLandmarks.checked;
      rebuildLandmarkMarkers();
    });
    dom.toggleParks.addEventListener("change", () => {
      state.showParks = dom.toggleParks.checked;
      rebuildLandmarkMarkers();
    });
    if (dom.toggleNeighborhoods) {
      dom.toggleNeighborhoods.addEventListener("change", () => {
        state.showNeighborhoods = dom.toggleNeighborhoods.checked;
        rebuildNeighborhoodMarkers();
      });
    }
    if (dom.toggleHighways) {
      dom.toggleHighways.addEventListener("change", () => {
        state.showHighways = dom.toggleHighways.checked;
        rebuildHighwayShields();
      });
    }
    if (dom.toggleTraffic) {
      dom.toggleTraffic.addEventListener("change", () => {
        state.showTraffic = dom.toggleTraffic.checked;
        if (state.trafficController) {
          state.trafficController.setEnabled(state.showTraffic);
        }
      });
    }
    if (dom.toggleTransit) {
      dom.toggleTransit.addEventListener("change", () => {
        state.showTransit = dom.toggleTransit.checked;
        if (state.transitController) {
          state.transitController.setEnabled(state.showTransit);
        }
      });
    }
    if (dom.toggleAircraft) {
      dom.toggleAircraft.addEventListener("change", () => {
        state.showAircraft = dom.toggleAircraft.checked;
        if (state.aircraftController) {
          state.aircraftController.setEnabled(state.showAircraft);
        }
      });
    }
    dom.toggleRoads.addEventListener("change", () => {
      state.showMajorRoads = dom.toggleRoads.checked;
      toggleMajorRoadsLayer();
    });
    dom.toggleBuildings.addEventListener("change", () => {
      state.showAllBuildings = dom.toggleBuildings.checked;
      toggleAllBuildingsLayer();
    });

    dom.minimapCard.addEventListener("pointerdown", (evt) => {
      state.minimapDragging = true;
      dom.minimapCard.setPointerCapture(evt.pointerId);
      panFromMinimapEvent(evt);
    });
    dom.minimapCard.addEventListener("pointermove", (evt) => {
      if (state.minimapDragging) {
        panFromMinimapEvent(evt);
      }
    });
    dom.minimapCard.addEventListener("pointerup", () => {
      state.minimapDragging = false;
    });
    dom.minimapCard.addEventListener("pointercancel", () => {
      state.minimapDragging = false;
    });

    document.addEventListener("keydown", (evt) => {
      const tag = document.activeElement && document.activeElement.tagName;
      const typing = tag === "INPUT" || tag === "TEXTAREA";
      if (evt.key === "Escape") {
        dom.modalAbout.hidden = true;
        closeAllPopovers(null);
        return;
      }
      if (typing) return;
      if (evt.key === "/") {
        evt.preventDefault();
        togglePopover("panel-search");
      } else if (evt.key === "+" || evt.key === "=") {
        state.map.zoomIn();
      } else if (evt.key === "-") {
        state.map.zoomOut();
      }
    });
  }

  function resolveInitialHash(hashId, allowPan) {
    if (!hashId) return false;
    const placeMatch = state.places.find((p) => p.id === hashId);
    const roadMatch = !placeMatch ? state.majorRoads.find((r) => r.id === hashId) : null;
    const bldgMatch = !placeMatch && !roadMatch ? state.buildings.find((b) => b.id === hashId) : null;
    const match = placeMatch || roadMatch || bldgMatch;
    if (!match) return false;
    if (roadMatch) {
      state.showMajorRoads = true;
      dom.toggleRoads.checked = true;
      toggleMajorRoadsLayer();
    }
    selectItem(
      {
        ...match,
        kind: placeMatch ? "curated" : roadMatch ? "road" : "building",
        category: roadMatch ? "road" : match.category || "building",
        px: roadMatch && match.label_point ? match.label_point[0] : match.px,
        py: roadMatch && match.label_point ? match.label_point[1] : match.py
      },
      { pan: allowPan, minZoom: getFocusZoom(Boolean(roadMatch)) }
    );
    return true;
  }

  async function init() {
    applyTheme(safeStorageGet("minicities_theme", "dark"));
    const initialUrl = parseInitialUrlState();

    state.citiesConfig = await fetchJson("cities.json");
    const allCities = Array.isArray(state.citiesConfig && state.citiesConfig.cities)
      ? state.citiesConfig.cities
      : [];
    const readyCities = allCities.filter((c) => c && c.status === "ready");
    state.activeCity =
      readyCities.find((c) => c.id === initialUrl.cityId) ||
      readyCities.find((c) => c.id === state.citiesConfig.defaultCity) ||
      readyCities[0];
    if (!state.activeCity) {
      throw new Error("No ready cities configured in cities.json");
    }

    const base = resolveTileBaseUrl(state.activeCity);
    state.activeBaseUrl = base;
    const [cityMeta, highwaysData] = await Promise.all([
      fetchJson(`${base}/city_meta.json`),
      fetchJson(`data/${encodeURIComponent(state.activeCity.id)}_highways.json?v=${encodeURIComponent(getAssetVersion())}`).catch(() => null)
    ]);

    const assetsBase = resolveAssetsBaseUrl(base, cityMeta);
    state.activeAssetsBaseUrl = assetsBase;
    const versionedAssets = assetsBase !== base;
    const tileVer = encodeURIComponent((cityMeta && cityMeta.tiles_version) || getAssetVersion());
    const manifestSuffix = versionedAssets ? "" : `?v=${tileVer}`;
    const manifestFetchOpts = { immutable: versionedAssets };
    const [stylesData, placesData] = await Promise.all([
      fetchJson(`${assetsBase}/styles.json${manifestSuffix}`, manifestFetchOpts),
      fetchJson(`${assetsBase}/places.json${manifestSuffix}`, manifestFetchOpts)
    ]);

    state.cityMeta = cityMeta;
    state.geoProjector = window.MiniCitiesGeo ? window.MiniCitiesGeo.createProjector(cityMeta) : null;
    if (highwaysData && Array.isArray(highwaysData.shields) && state.geoProjector) {
      const boxes = getRenderedSectorBoxesForShields(cityMeta);
      const activeShields = [];
      const routeSet = new Set();
      for (const sh of highwaysData.shields) {
        if (typeof sh.lat !== "number" || typeof sh.lon !== "number") continue;
        const proj = state.geoProjector.projectLatLon(sh.lat, sh.lon, { zRel: sh.z_rel });
        if (!proj) continue;
        const inRendered = boxes.some((b) => proj.px >= b[0] && proj.px <= b[2] && proj.py >= b[1] && proj.py <= b[3]);
        if (!inRendered) continue;
        activeShields.push({ ...sh, px: proj.px, py: proj.py });
        routeSet.add(sh.label);
      }
      state.highways = activeShields;
      state.highwayRoutes = Array.from(routeSet);
    } else {
      state.highways = [];
      state.highwayRoutes = [];
    }
    window.MiniCitiesApp = {
      getProjector: () => state.geoProjector
    };
    state.stylesData = stylesData;
    state.places = placesData.landmarks || [];
    state.cityFlagshipIds = new Set(
      Array.isArray(state.activeCity.flagshipIds) ? state.activeCity.flagshipIds : []
    );
    state.hasExplicitFlagships =
      state.cityFlagshipIds.size > 0 || state.places.some((p) => Boolean(p && p.flagship));
    state.neighborhoods = (placesData.neighborhoods || []).filter((n) => isValidName(n.name));
    state.placesSharded = Boolean(placesData.sharded && placesData.sector_shards);
    state.sectorShardsIndex = state.placesSharded ? placesData.sector_shards : null;
    if (state.placesSharded) {
      state.buildings = [];
      state.majorRoads = [];
      state.buildingsTotal = Number(placesData.buildings_total || 0);
      state.majorRoadsTotal = Number(placesData.major_roads_total || 0);
    } else {
      state.buildings = (placesData.buildings || [])
        .filter((b) => isValidName(b.name))
        .map((b) => ({
          ...b,
          name: String(b.name).trim(),
          class: isValidName(b.class) ? String(b.class).trim().toLowerCase() : "building"
        }));
      state.majorRoads = (placesData.major_roads || []).filter((r) => isValidName(r.name));
      state.buildingsTotal = state.buildings.length;
      state.majorRoadsTotal = state.majorRoads.length;
    }

    const availableStyles = Array.isArray(stylesData && stylesData.styles) ? stylesData.styles : [];
    if (!availableStyles.length) {
      throw new Error("No map styles configured in styles.json");
    }
    const validStyles = new Set(availableStyles.map((s) => s.id));
    state.activeStyleId =
      initialUrl.styleId && validStyles.has(initialUrl.styleId)
        ? initialUrl.styleId
        : stylesData.defaultStyle || availableStyles[0].id;

    dom.cityTitleLabel.textContent = cityMeta.title || state.activeCity.title;
    dom.aboutTitle.textContent = cityMeta.title || state.activeCity.title;
    if (dom.aboutBody && state.activeCity.aboutDescription) {
      dom.aboutBody.textContent = state.activeCity.aboutDescription;
    }
    document.title = `${cityMeta.title || state.activeCity.title} — Interactive Isometric Map`;

    const counts = cityMeta.counts || {};
    const bldgCountStr = (counts.buildings || 0).toLocaleString();
    dom.statusText.innerHTML = `<span class="status-area">${escapeHtml(getAreaLabel())}</span><span class="status-sep" aria-hidden="true">&middot;</span><strong class="status-bldg-badge">${escapeHtml(bldgCountStr)} buildings</strong>`;
    if (dom.aboutBldgCount) {
      dom.aboutBldgCount.textContent = `${bldgCountStr} mapped buildings (Overture Maps)`;
    }
    dom.majorRoadsCount.textContent = `${state.majorRoadsTotal.toLocaleString()} highways & major arteries`;
    if (dom.neighborhoodsCount) {
      dom.neighborhoodsCount.textContent = `${state.neighborhoods.length.toLocaleString()} zoom-adaptive districts`;
    }
    if (dom.highwaysCount) {
      dom.highwaysCount.textContent = state.highways.length
        ? `${state.highways.length} markers across ${state.highwayRoutes.length} routes`
        : "Not available for this city";
    }
    dom.namedBuildingsCount.textContent = `${state.buildingsTotal.toLocaleString()} officially named buildings`;
    dom.attributionBar.textContent = cityMeta.attribution || "Overture Maps · USGS 3DEP";
    dom.aboutTileStats.textContent = `${cityMeta.canvas_px} × ${cityMeta.canvas_px} px (z${cityMeta.min_zoom}–z${cityMeta.max_zoom})`;
    if (cityMeta.camera_orientation) {
      dom.compassCopy.textContent = `${cityMeta.camera_orientation}. North points up-left (45°).`;
    }
    dom.minimapImg.src = `${assetsBase}/minimap.png${manifestSuffix}`;

    const maxZ = cityMeta.max_zoom;
    const canvasPx = cityMeta.canvas_px;
    const map = L.map("map", {
      crs: L.CRS.Simple,
      minZoom: cityMeta.min_zoom,
      maxZoom: maxZ,
      zoomControl: false,
      attributionControl: false,
      maxBoundsViscosity: 1.0,
      bounceAtZoomLimits: false,
      zoomSnap: 0.25,
      zoomDelta: 1,
      wheelPxPerZoomLevel: 90
    });
    state.map = map;

    const rb = Array.isArray(cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4
      ? cityMeta.rendered_bounds_px
      : [0, 0, canvasPx, canvasPx];
    const mapBounds = L.latLngBounds(
      map.unproject([rb[0], rb[3]], maxZ),
      map.unproject([rb[2], rb[1]], maxZ)
    );
    map.setMaxBounds(mapBounds);

    const rbW = Math.max(1, rb[2] - rb[0]);
    const rbH = Math.max(1, rb[3] - rb[1]);
    function computeCoverMinZoom() {
      const sz = map.getSize();
      if (!sz || sz.x <= 0 || sz.y <= 0) return cityMeta.min_zoom;
      const scaleNeeded = Math.max(sz.x / rbW, sz.y / rbH);
      const zExact = maxZ + Math.log2(Math.max(1e-6, scaleNeeded));
      return Math.min(maxZ, Math.max(cityMeta.min_zoom, Math.ceil(zExact * 4) / 4));
    }
    const initialMinZoom = computeCoverMinZoom();
    map.setMinZoom(initialMinZoom);

    const startCenter = initialUrl.at
      ? [
          Math.max(0, Math.min(canvasPx, initialUrl.at.px)),
          Math.max(0, Math.min(canvasPx, initialUrl.at.py))
        ]
      : state.activeCity.defaultCenterPx || getCanvasCenterPx();
    const rbSpan = Math.max(rb[2] - rb[0], rb[3] - rb[1]);
    const autoStartZoom = Math.max(
      initialMinZoom,
      Math.min(maxZ, maxZ - Math.max(1, Math.round(Math.log2(Math.max(1, rbSpan / 2048))) - 1))
    );
    const startZoom = initialUrl.at
      ? Math.max(initialMinZoom, Math.min(maxZ, initialUrl.at.z))
      : (typeof state.activeCity.defaultZoom === "number"
          ? Math.max(initialMinZoom, state.activeCity.defaultZoom)
          : autoStartZoom);

    map.setView(pxToLatLng(startCenter[0], startCenter[1]), startZoom);
    map.on("resize", () => {
      const nextMinZ = computeCoverMinZoom();
      map.setMinZoom(nextMinZ);
      if (map.getZoom() < nextMinZ) {
        map.setZoom(nextMinZ, { animate: false });
      }
      map.panInsideBounds(mapBounds, { animate: false });
    });

    const initialStyle =
      availableStyles.find((s) => s.id === state.activeStyleId) ||
      availableStyles[0];
    state.tileLayer = buildTileLayer(initialStyle).addTo(map);

    const transitCfg = state.activeCity && state.activeCity.transit;
    const transitEnabledForCity = Boolean(transitCfg && typeof transitCfg === "object" && transitCfg.enabled !== false);
    const needMotionAssets =
      (window.MiniCitiesTraffic && dom.toggleTraffic) ||
      (transitEnabledForCity && window.MiniCitiesTransit && dom.toggleTransit && state.geoProjector);
    const sharedAssets = needMotionAssets
      ? createSharedMotionAssets(assetsBase, cityMeta, { versionedAssets })
      : null;
    state.sharedMotion = sharedAssets;
    if (sharedAssets) {
      const vp0 = getViewportPixelBounds();
      if (vp0) sharedAssets.updateViewport(vp0[0], vp0[1], vp0[2], vp0[3], map.getZoom());
    }
    if (state.placesSharded) {
      syncPlaceShardsForViewport();
    }

    // Register buildings canvas click handler before transit/aircraft so live vehicles win overlaps
    state.buildingsController = createBuildingsCanvasLayer(map);
    if (dom.toggleBuildings) {
      state.showAllBuildings = dom.toggleBuildings.checked;
      state.buildingsController.setEnabled(state.showAllBuildings);
    }

    if (window.MiniCitiesTraffic && dom.toggleTraffic) {
      state.showTraffic = dom.toggleTraffic.checked;
      state.trafficController = window.MiniCitiesTraffic.create({
        map,
        cityMeta,
        baseUrl: assetsBase,
        sharedAssets,
        enabled: state.showTraffic,
        minZoom: sharedAssets ? sharedAssets.minSectorZoom : undefined,
        onReady(stats) {
          state.showTraffic = stats.enabled;
          dom.toggleTraffic.checked = stats.enabled;
          if (dom.trafficCount) {
            if (stats.zoomGated) {
              dom.trafficCount.textContent = `Zoom in to z${stats.minZoom}+ to view`;
            } else if (stats.laneCount === 0 && stats.sectorCount === 0) {
              dom.trafficCount.textContent = "Loading nearby sectors…";
            } else {
              dom.trafficCount.textContent = `${stats.vehicleCount.toLocaleString()} vehicles · ${stats.laneCount.toLocaleString()} lanes`;
            }
          }
        },
        onUnavailable() {
          state.showTraffic = false;
          dom.toggleTraffic.checked = false;
          dom.toggleTraffic.disabled = true;
          if (dom.trafficCount) {
            dom.trafficCount.textContent = "Not available for this city";
          }
        }
      });
    }

    if (dom.toggleTransit && !transitEnabledForCity) {
      state.showTransit = false;
      dom.toggleTransit.checked = false;
      dom.toggleTransit.disabled = true;
      if (dom.transitCount) {
        dom.transitCount.textContent = "Not available for this city";
      }
    } else if (window.MiniCitiesTransit && dom.toggleTransit && state.geoProjector) {
      if (dom.transitCount) {
        dom.transitCount.textContent = transitCfg.summaryLabel || "Live buses, streetcar & rail";
      }
      state.showTransit = dom.toggleTransit.checked;
      state.transitController = window.MiniCitiesTransit.create({
        map,
        cityMeta,
        projector: state.geoProjector,
        baseUrl: assetsBase,
        cityId: state.activeCity.id,
        transitConfig: transitCfg,
        sharedAssets,
        enabled: state.showTransit,
        onUpdate(stats) {
          if (!dom.transitCount) return;
          const parts = [];
          if (stats.busCount > 0) parts.push(`${stats.busCount} bus${stats.busCount === 1 ? "" : "es"}`);
          if (stats.streetcarCount > 0) parts.push(`${stats.streetcarCount} streetcar`);
          if (stats.railCount > 0) {
            parts.push(`${stats.railCount} rail${stats.railDemo ? " (demo)" : ""}`);
          }
          const summary = parts.length ? parts.join(" · ") : "0 active on map";
          const railNote = !stats.railConfigured && !stats.railDemo ? " · Rail needs API key" : "";
          const staleNote = stats.stale
            ? (typeof stats.staleAgeS === "number" ? ` · stale · ${stats.staleAgeS}s ago` : " · stale")
            : "";
          dom.transitCount.textContent = `${summary}${railNote}${staleNote}`;
        },
        onSelect(item) {
          closeAllPopovers(null);
          selectItem(item, { pan: false });
        },
        onUnavailable() {
          state.showTransit = false;
          dom.toggleTransit.checked = false;
          dom.toggleTransit.disabled = true;
          if (dom.transitCount) {
            dom.transitCount.textContent = "Not available for this city";
          }
        }
      });
    }

    if (window.MiniCitiesAircraft && dom.toggleAircraft && state.geoProjector) {
      state.showAircraft = dom.toggleAircraft.checked;
      state.aircraftController = window.MiniCitiesAircraft.create({
        map,
        cityMeta,
        projector: state.geoProjector,
        cityId: state.activeCity.id,
        groundMslM: typeof state.activeCity.groundMslM === "number" ? state.activeCity.groundMslM : undefined,
        radiusNm: 15,
        enabled: state.showAircraft,
        onUpdate(stats) {
          if (!dom.aircraftCount) return;
          if (stats.unavailable && stats.metroCount === 0) {
            dom.aircraftCount.textContent = "Feed temporarily offline";
            return;
          }
          const overTxt = `${stats.visibleCount} over map`;
          const metroTxt = `${stats.metroCount} within ${stats.radiusNm} nm`;
          const staleNote = stats.stale
            ? (typeof stats.staleAgeS === "number" ? ` · stale · ${stats.staleAgeS}s ago` : " · stale")
            : "";
          dom.aircraftCount.textContent = `${overTxt} · ${metroTxt}${staleNote}`;
        },
        onSelect(item) {
          closeAllPopovers(null);
          selectItem(item, { pan: false });
        },
        onUnavailable() {
          state.showAircraft = false;
          dom.toggleAircraft.checked = false;
          dom.toggleAircraft.disabled = true;
          if (dom.aircraftCount) {
            dom.aircraftCount.textContent = "Not available for this city";
          }
        }
      });
    }

    if (window.MiniCitiesWeather) {
      const weatherIcon = {
        clear: "☀",
        partly_cloudy: "⛅",
        cloudy: "☁",
        fog: "🌫",
        rain: "🌧",
        snow: "❄",
        storm: "⛈"
      };
      state.weatherController = window.MiniCitiesWeather.create({
        map,
        cityId: state.activeCity.id,
        cityCenter: Array.isArray(state.activeCity.centerLatLon) ? state.activeCity.centerLatLon : null,
        initialTimeMode: "day",
        initialWeatherMode: "clear",
        onUpdate(wState) {
          document.querySelectorAll("#panel-style .seg-tab[data-time]").forEach((t) => {
            t.classList.toggle("active", t.getAttribute("data-time") === wState.timeMode);
          });
          document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((t) => {
            t.classList.toggle("active", t.getAttribute("data-weather") === wState.weatherMode);
          });
          const live = wState.live;
          if (!live) return;
          const tempStr = typeof live.temp_f === "number" ? `${Math.round(live.temp_f)}°F` : "";
          const windStr = typeof live.wind_mph === "number" ? `${Math.round(live.wind_mph)} mph` : "";
          const icon =
            wState.resolvedPhase === "night" && live.category === "clear"
              ? "🌙"
              : weatherIcon[wState.previewCategory || live.category] || "☀";
          const condLabel = wState.previewCategory
            ? `${wState.previewCategory.replace("_", " ")} (preview)`
            : live.condition || "Clear";

          if (dom.weatherSummary) {
            const parts = [live.station || "NWS", tempStr, condLabel];
            if (windStr) parts.push(`Wind ${windStr}`);
            dom.weatherSummary.textContent = parts.filter(Boolean).join(" · ");
          }
          if (dom.weatherPill && dom.weatherPillText) {
            const pillParts = [`${icon} ${tempStr}`.trim(), condLabel];
            dom.weatherPillText.textContent = pillParts.filter(Boolean).join(" · ");
            dom.weatherPill.hidden = false;
          }
        }
      });
    }

    map.on("click", () => closeAllPopovers(null));
    map.on("zoomend", () => {
      updateZoomReadout();
      rebuildLandmarkMarkers();
      rebuildNeighborhoodMarkers();
      rebuildHighwayShields();
      updateMinimapViewport();
      const vp = getViewportPixelBounds();
      if (vp && state.sharedMotion) state.sharedMotion.updateViewport(vp[0], vp[1], vp[2], vp[3], map.getZoom());
      if (state.placesSharded) syncPlaceShardsForViewport();
      scheduleUrlSync();
    });
    map.on("moveend", () => {
      updateMinimapViewport();
      const vp = getViewportPixelBounds();
      if (vp && state.sharedMotion) state.sharedMotion.updateViewport(vp[0], vp[1], vp[2], vp[3], map.getZoom());
      if (state.placesSharded) syncPlaceShardsForViewport();
      scheduleUrlSync();
    });

    renderCityList();
    renderStyleList();
    renderPlacesList();
    renderSearchResults("");
    bindUiEvents();
    updateZoomReadout();
    rebuildLandmarkMarkers();
    rebuildNeighborhoodMarkers();
    rebuildHighwayShields();
    updateMinimapViewport();

    if (initialUrl.hashId) {
      const resolved = resolveInitialHash(initialUrl.hashId, !initialUrl.at);
      if (!resolved && state.placesSharded) {
        state.pendingHashId = initialUrl.hashId;
        state.pendingHashPan = !initialUrl.at;
      }
    }
  }

  init().catch((err) => {
    console.error(err);
    dom.statusText.textContent = `Error loading map: ${err.message}`;
  });
})();
