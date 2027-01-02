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

  const IMPORTANT_BUILDING_CLASSES = new Set([
    "civic",
    "hotel",
    "museum",
    "stadium",
    "cathedral",
    "church",
    "religious",
    "university",
    "hospital",
    "train_station",
    "government",
    "public",
    "theatre",
    "arena",
    "library"
  ]);

  function isValidName(val) {
    if (val == null) return false;
    const s = String(val).trim();
    if (!s) return false;
    return !/^(nan|none|null|n\/a|<na>)$/i.test(s);
  }

  function isCompactHudViewport() {
    return window.innerWidth < 1100;
  }

  const state = {
    citiesConfig: null,
    activeCity: null,
    activeBaseUrl: "",
    activeAssetsBaseUrl: "",
    cityLoadSeq: 0,
    cityAbortController: null,
    isSwitchingCity: false,
    uiEventsBound: false,
    userLayerPrefs: {
      landmarks: true,
      parks: true,
      neighborhoods: true,
      highways: true,
      traffic: true,
      transit: true,
      railStations: true,
      aircraft: false,
      ambient: true,
      majorRoads: false,
      buildingLabels: true,
      allBuildings: false
    },
    lastAtmosphere: {
      timeMode: "day",
      weatherMode: "clear"
    },
    cityMeta: null,
    stylesData: null,
    activeStyleId: "ligne_claire",
    places: [],
    cityFlagshipIds: new Set(),
    hasExplicitFlagships: false,
    neighborhoods: [],
    highways: [],
    highwayRoutes: [],
    railStations: [],
    railLineCount: 0,
    stationSuppressedPlaceIds: new Set(),
    buildings: [],
    majorRoads: [],
    placesSharded: false,
    sectorShardsIndex: null,
    searchIndexFile: null,
    globalSearchRoads: null,
    globalSearchBuildings: null,
    searchIndexPromise: null,
    searchIndexFailed: false,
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
    railStationMarkers: new Map(),
    highwayMarkers: new Map(),
    placedOverlayBoxes: [],
    visiblePointAnchors: [],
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
    showRailStations: true,
    showAircraft: false,
    showAmbient: true,
    showMajorRoads: false,
    showBuildingLabels: true,
    showAllBuildings: false,
    geoProjector: null,
    trafficController: null,
    transitController: null,
    aircraftController: null,
    weatherController: null,
    ambientController: null,
    hudHidden: false,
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
    toggleRailStations: document.getElementById("toggle-rail-stations"),
    railStationsCount: document.getElementById("rail-stations-count"),
    toggleAircraft: document.getElementById("toggle-aircraft"),
    toggleAmbient: document.getElementById("toggle-ambient"),
    ambientCount: document.getElementById("ambient-count"),
    toggleRoads: document.getElementById("toggle-roads"),
    toggleBuildingLabels: document.getElementById("toggle-building-labels"),
    buildingLabelsCount: document.getElementById("building-labels-count"),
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
    selectedLinks: document.getElementById("selected-links"),
    selectedClose: document.getElementById("selected-close"),
    selectedCenter: document.getElementById("selected-center"),
    selectedCopy: document.getElementById("selected-copy"),
    btnPostcard: document.getElementById("btn-postcard"),
    btnHideHud: document.getElementById("btn-hide-hud"),
    btnShowHud: document.getElementById("btn-show-hud"),
    statusText: document.getElementById("status-text"),
    zoomBadge: document.getElementById("zoom-badge"),
    minimapCard: document.getElementById("minimap-card"),
    minimapImg: document.getElementById("minimap-img"),
    minimapViewport: document.getElementById("minimap-viewport"),
    attributionBar: document.getElementById("attribution-bar"),
    compassCopy: document.getElementById("compass-copy"),
    aboutTitle: document.getElementById("about-title"),
    aboutBody: document.getElementById("about-body"),
    aboutLiveFeeds: document.getElementById("about-live-feeds"),
    aboutBldgCount: document.getElementById("about-bldg-count"),
    aboutTileStats: document.getElementById("about-tile-stats"),
    aboutUpdates: document.getElementById("about-updates"),
    aboutUpdatesList: document.getElementById("about-updates-list"),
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
      : "0";
  }

  async function fetchJson(url, opts) {
    const cacheMode = opts && opts.immutable ? "default" : "no-cache";
    const fetchOpts = { cache: cacheMode };
    if (opts && opts.signal) {
      fetchOpts.signal = opts.signal;
    }
    const res = await fetch(url, fetchOpts);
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
    const signal = opts && opts.signal ? opts.signal : undefined;
    const fetchOpts = signal ? { immutable: versionedAssets, signal } : { immutable: versionedAssets };
    let destroyed = false;
    const spriteMeta = fetchJson(`/sprites/vehicles_meta.json?v=${assetVer}`, signal ? { signal } : undefined);
    const spriteSheet = loadImage(`/sprites/vehicles_sheet.png?v=${assetVer}`);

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
      if (destroyed) return;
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
      if (destroyed) return;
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
      if (destroyed || loadedSectors.has(sid) || pendingSectors.has(sid)) return;
      pendingSectors.add(sid);
      try {
        const [tData, depthImg] = await Promise.all([
          fetchJson(`${assetsBase}/${secMeta.traffic_file}${verSuffix}`, fetchOpts),
          loadImage(`${assetsBase}/${secMeta.depth_map}${verSuffix}`)
        ]);
        if (destroyed || !desiredSectorIds.has(sid)) return;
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
        if (!destroyed) {
          failedSectors.set(sid, performance.now() + FAILURE_COOLDOWN_MS);
        }
      } finally {
        pendingSectors.delete(sid);
        if (!destroyed) pumpLoadQueue();
      }
    }

    function updateViewport(bx0, by0, bx1, by1, zoom) {
      if (destroyed) return;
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
        if (destroyed) return null;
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
      if (destroyed || m) return null;
      return fetchJson(`${assetsBase}/traffic.json${verSuffix}`, fetchOpts).catch(() => null);
    });

    const depth = trafficData.then(async (tData) => {
      if (destroyed || !tData || !tData.depth_map) return null;
      try {
        const depthImg = await loadImage(`${assetsBase}/${tData.depth_map}${verSuffix}`);
        if (destroyed) return null;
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
      },
      destroy() {
        destroyed = true;
        listeners.clear();
        loadedSectors.clear();
        pendingSectors.clear();
        failedSectors.clear();
        desiredSectorIds = new Set();
        loadQueue = [];
        manifestObj = null;
        legacyDepthObj = null;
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
    state.buildings = [...bMap.values()].sort((a, b) => {
      const ia = IMPORTANT_BUILDING_CLASSES.has(a.class) ? 1 : 0;
      const ib = IMPORTANT_BUILDING_CLASSES.has(b.class) ? 1 : 0;
      if (ib !== ia) return ib - ia;
      const ha = Number(a.height_m) || 0;
      const hb = Number(b.height_m) || 0;
      if (hb !== ha) return hb - ha;
      return String(a.name || "").localeCompare(String(b.name || ""));
    });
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
    const loadSeq = state.cityLoadSeq;
    const signal = state.cityAbortController ? state.cityAbortController.signal : undefined;
    const vp = getViewportPixelBounds();
    if (!vp) return;
    const [bx0, by0, bx1, by1] = vp;
    const assetsBase = state.activeAssetsBaseUrl || state.activeBaseUrl || state.activeCity.baseUrl;
    const versionedAssets = Boolean(state.activeAssetsBaseUrl && state.activeAssetsBaseUrl !== state.activeBaseUrl);
    const tileVer = encodeURIComponent((state.cityMeta && state.cityMeta.tiles_version) || getAssetVersion());
    const shardSuffix = versionedAssets ? "" : `?v=${tileVer}`;
    const shardFetchOpts = signal ? { immutable: versionedAssets, signal } : { immutable: versionedAssets };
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
            if (loadSeq !== state.cityLoadSeq) return false;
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
            if (loadSeq !== state.cityLoadSeq) return false;
            state.failedPlaceShards.set(meta.id, performance.now() + PLACE_SHARD_COOLDOWN_MS);
            return false;
          })
          .finally(() => {
            if (loadSeq === state.cityLoadSeq) {
              state.pendingPlaceShards.delete(meta.id);
            }
          })
      );
    });

    let changed = false;
    if (loads.length > 0) {
      const results = await Promise.all(loads);
      if (loadSeq !== state.cityLoadSeq) return;
      changed = results.some(Boolean);
    }
    if (loadSeq !== state.cityLoadSeq) return;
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

  function ensureGlobalSearchIndex() {
    if (!state.placesSharded || !state.searchIndexFile || state.searchIndexFailed) {
      return Promise.resolve(false);
    }
    if (state.globalSearchRoads && state.globalSearchBuildings) {
      return Promise.resolve(true);
    }
    if (state.searchIndexPromise) {
      return state.searchIndexPromise;
    }
    const loadSeq = state.cityLoadSeq;
    const signal = state.cityAbortController ? state.cityAbortController.signal : undefined;
    const assetsBase = state.activeAssetsBaseUrl || state.activeBaseUrl || (state.activeCity && state.activeCity.baseUrl) || "";
    const versionedAssets = Boolean(state.activeAssetsBaseUrl && state.activeAssetsBaseUrl !== state.activeBaseUrl);
    const tileVer = encodeURIComponent((state.cityMeta && state.cityMeta.tiles_version) || getAssetVersion());
    const suffix = versionedAssets ? "" : `?v=${tileVer}`;
    const opts = signal ? { immutable: versionedAssets, signal } : { immutable: versionedAssets };

    state.searchIndexPromise = fetchJson(`${assetsBase}/${state.searchIndexFile}${suffix}`, opts)
      .then((payload) => {
        if (loadSeq !== state.cityLoadSeq) return false;
        const items = payload && Array.isArray(payload.items) ? payload.items : [];
        const roads = [];
        const buildings = [];
        for (let i = 0; i < items.length; i++) {
          const row = items[i];
          if (!Array.isArray(row) || row.length < 7) continue;
          const name = row[0];
          if (!isValidName(name)) continue;
          const kindCode = row[1];
          const px = Number(row[2]);
          const py = Number(row[3]);
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          const sector = row[4] ? String(row[4]) : "";
          const id = row[5] ? String(row[5]) : "";
          const cls = isValidName(row[6]) ? String(row[6]).trim().toLowerCase() : (kindCode === "r" ? "secondary" : "building");
          if (kindCode === "r") {
            const label = isValidName(row[8]) ? String(row[8]).trim() : String(name).trim();
            roads.push({
              id,
              name: String(name).trim(),
              label,
              road_class: cls,
              label_point: [px, py],
              px,
              py,
              sector
            });
          } else if (kindCode === "b") {
            const hVal = Number(row[7]);
            buildings.push({
              id,
              name: String(name).trim(),
              class: cls,
              height_m: Number.isFinite(hVal) && hVal > 0 ? hVal : 0,
              px,
              py,
              sector
            });
          }
        }
        buildings.sort((a, b) => {
          const ia = IMPORTANT_BUILDING_CLASSES.has(a.class) ? 1 : 0;
          const ib = IMPORTANT_BUILDING_CLASSES.has(b.class) ? 1 : 0;
          if (ib !== ia) return ib - ia;
          if (b.height_m !== a.height_m) return b.height_m - a.height_m;
          return a.name.localeCompare(b.name);
        });
        state.globalSearchRoads = roads;
        state.globalSearchBuildings = buildings;
        const panelSearch = document.getElementById("panel-search");
        if (panelSearch && !panelSearch.hidden) {
          renderSearchResults(dom.searchInput.value);
        }
        return true;
      })
      .catch(() => {
        if (loadSeq !== state.cityLoadSeq) return false;
        state.searchIndexFailed = true;
        return false;
      })
      .finally(() => {
        if (loadSeq === state.cityLoadSeq) {
          state.searchIndexPromise = null;
        }
      });
    return state.searchIndexPromise;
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

  function formatStoriesEstimate(item) {
    if (!item) return null;
    if (typeof item.floors === "number" && Number.isFinite(item.floors) && item.floors >= 1) {
      const f = Math.round(item.floors);
      return `${f} ${f === 1 ? "story" : "stories"}`;
    }
    const hm = Number(item.height_m);
    if (!Number.isFinite(hm) || hm < 3.0) return null;
    const est = Math.max(1, Math.round(hm / 3.4));
    return `~${est} ${est === 1 ? "story" : "stories"}`;
  }

  function formatBuildingClassLabel(cls) {
    if (cls == null) return null;
    const raw = String(cls).trim().toLowerCase();
    if (!raw || raw === "building" || raw === "yes" || raw === "structure") {
      return null;
    }
    return raw
      .replace(/_/g, " ")
      .replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function computeBuildingHeightRank(heightM) {
    const hm = Number(heightM);
    if (!Number.isFinite(hm) || hm <= 0) return null;
    let pool = null;
    if (state.placesSharded) {
      if (!Array.isArray(state.globalSearchBuildings) || state.globalSearchBuildings.length === 0) {
        return null;
      }
      pool = state.globalSearchBuildings;
    } else {
      pool = state.buildings;
    }
    if (!Array.isArray(pool) || pool.length < 5) return null;
    let taller = 0;
    let totalWithHeight = 0;
    for (let i = 0; i < pool.length; i++) {
      const h = Number(pool[i] && pool[i].height_m);
      if (!Number.isFinite(h) || h <= 0) continue;
      totalWithHeight += 1;
      if (h > hm + 0.05) taller += 1;
    }
    if (totalWithHeight < 5) return null;
    return {
      rank: taller + 1,
      total: totalWithHeight
    };
  }

  function buildSelectedMetaParts(item) {
    const isTransit = item.kind === "transit";
    const isAircraft = item.kind === "aircraft";
    const isStation = item.kind === "station";
    const isRoad = item.category === "road" || item.kind === "road";
    const isPark = item.category === "park";
    const metaParts = [];

    if ((isTransit || isAircraft) && item.metaLine) {
      metaParts.push(item.metaLine);
    } else if (isStation) {
      if (Array.isArray(item.lines) && item.lines.length) {
        metaParts.push(`${item.lines.join(" / ")} ${item.lines.length === 1 ? "Line" : "Lines"}`);
      }
      metaParts.push(item.underground ? "Underground" : "Surface / Elevated");
    } else if (isRoad) {
      const roadMeta = ROAD_CLASS_META[item.road_class] || ROAD_CLASS_META.secondary;
      metaParts.push(roadMeta.label);
    } else if (item.height_ft) {
      const stories = formatStoriesEstimate(item);
      metaParts.push(stories ? `${item.height_ft} ft (${stories})` : `${item.height_ft} ft`);
    } else if (item.height_m) {
      const dim = formatMetersFeet(item.height_m);
      const stories = formatStoriesEstimate(item);
      if (dim) metaParts.push(stories ? `${dim} · ${stories}` : `Est. height ${dim}`);
    }

    if (!isRoad && !isTransit && !isAircraft && !isStation && item.class) {
      const clsLabel = formatBuildingClassLabel(item.class);
      if (clsLabel) metaParts.push(clsLabel);
    }
    if (!isTransit && !isAircraft && !isStation && !isRoad && item.neighborhood) {
      metaParts.push(String(item.neighborhood).trim());
    }
    const rankHeightM = Number(item.height_m) || (item.height_ft ? Number(item.height_ft) / 3.28084 : 0);
    if (!isTransit && !isAircraft && !isStation && !isRoad && !isPark && rankHeightM > 0) {
      const rankInfo = computeBuildingHeightRank(rankHeightM);
      if (rankInfo) {
        metaParts.push(`#${rankInfo.rank} tallest`);
      }
    }
    return metaParts;
  }

  function resolveItemReferenceLinks(item) {
    const links = [];
    if (!item) return links;
    if (typeof item.wikipedia === "string" && item.wikipedia.trim()) {
      const raw = item.wikipedia.trim();
      let href = "";
      if (/^https?:\/\//i.test(raw)) {
        href = raw;
      } else {
        const idx = raw.indexOf(":");
        if (idx > 0 && idx < 6) {
          const lang = raw.slice(0, idx).toLowerCase();
          const title = raw.slice(idx + 1).trim().replace(/\s+/g, "_");
          href = `https://${lang}.wikipedia.org/wiki/${encodeURIComponent(title)}`;
        } else {
          href = `https://en.wikipedia.org/wiki/${encodeURIComponent(raw.replace(/\s+/g, "_"))}`;
        }
      }
      links.push({ label: "Wikipedia ↗", href });
    }
    if (typeof item.wikidata === "string" && /^Q\d+$/i.test(item.wikidata.trim())) {
      const qid = item.wikidata.trim().toUpperCase();
      links.push({ label: `Wikidata (${qid}) ↗`, href: `https://www.wikidata.org/wiki/${qid}` });
    }
    return links;
  }

  function setHudHidden(hidden) {
    state.hudHidden = Boolean(hidden);
    document.documentElement.classList.toggle("hud-hidden", state.hudHidden);
    if (dom.btnShowHud) {
      dom.btnShowHud.hidden = !state.hudHidden;
    }
    if (state.hudHidden) {
      closeAllPopovers(null);
      if (dom.modalAbout) dom.modalAbout.hidden = true;
    }
  }

  async function savePostcardPng() {
    if (!state.map || !state.cityMeta) return;
    const mapEl = state.map.getContainer();
    const mapRect = mapEl.getBoundingClientRect();
    const w = Math.max(1, Math.round(mapRect.width));
    const h = Math.max(1, Math.round(mapRect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    const out = document.createElement("canvas");
    out.width = Math.round(w * dpr);
    out.height = Math.round(h * dpr);
    const ctx = out.getContext("2d");
    if (!ctx) return;

    ctx.save();
    ctx.scale(dpr, dpr);

    // 1. Background fill
    const bg = getComputedStyle(document.documentElement).getPropertyValue("--canvas-bg").trim() || "#1c2026";
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    // 2. Visible tile images (apply live Dusk/Night/Weather CSS filter)
    const tilePane = state.map.getPane("tilePane");
    const tileFilter = tilePane && tilePane.style.filter ? tilePane.style.filter : "none";
    const tileImgs = tilePane ? tilePane.querySelectorAll("img.leaflet-tile") : [];
    ctx.save();
    ctx.filter = tileFilter;
    let drewAnyTile = false;
    tileImgs.forEach((img) => {
      if (!img.complete || img.naturalWidth === 0) return;
      const r = img.getBoundingClientRect();
      if (r.right <= mapRect.left || r.left >= mapRect.right || r.bottom <= mapRect.top || r.top >= mapRect.bottom) return;
      try {
        ctx.drawImage(img, r.left - mapRect.left, r.top - mapRect.top, r.width, r.height);
        drewAnyTile = true;
      } catch (_) {}
    });
    ctx.restore();

    // 3. Overlay canvases (traffic, transit, aircraft, buildings, ambient, weather)
    const canvases = mapEl.querySelectorAll("canvas");
    canvases.forEach((c) => {
      if (c === out || c.width === 0 || c.height === 0) return;
      const r = c.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return;
      try {
        ctx.drawImage(c, r.left - mapRect.left, r.top - mapRect.top, r.width, r.height);
      } catch (_) {}
    });

    // 4. Subtle Dusk/Night mood tint
    const wState = state.weatherController && typeof state.weatherController.getState === "function"
      ? state.weatherController.getState()
      : null;
    if (wState && wState.resolvedPhase === "dusk") {
      const grad = ctx.createLinearGradient(0, 0, 0, h);
      grad.addColorStop(0, "rgba(88, 28, 135, 0.14)");
      grad.addColorStop(0.55, "rgba(234, 88, 12, 0.12)");
      grad.addColorStop(1, "rgba(30, 41, 59, 0.20)");
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, w, h);
    } else if (wState && wState.resolvedPhase === "night") {
      ctx.fillStyle = "rgba(15, 23, 42, 0.30)";
      ctx.fillRect(0, 0, w, h);
    }

    // 5. Tasteful Ligne Claire Postcard Frame & Caption Strip
    const barH = 44;
    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    ctx.fillStyle = isLight ? "rgba(252, 249, 244, 0.94)" : "rgba(18, 22, 28, 0.90)";
    ctx.fillRect(0, h - barH, w, barH);
    ctx.strokeStyle = isLight ? "rgba(25, 32, 42, 0.18)" : "rgba(255, 255, 255, 0.18)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, h - barH + 0.5);
    ctx.lineTo(w, h - barH + 0.5);
    ctx.stroke();

    const cityTitle = (state.cityMeta && state.cityMeta.title) || (state.activeCity && state.activeCity.title) || "Mini Cities";
    const placeSuffix = state.selectedItem && state.selectedItem.name ? ` · ${state.selectedItem.name}` : "";
    const leftText = `${cityTitle}${placeSuffix}`;

    const [cpx, cpy] = latLngToPx(state.map.getCenter());
    let coordStr = `z${Number(state.map.getZoom().toFixed(1))}`;
    if (state.geoProjector && typeof state.geoProjector.canvasToLatLon === "function") {
      const ll = state.geoProjector.canvasToLatLon(cpx, cpy);
      if (ll && Number.isFinite(ll.lat) && Number.isFinite(ll.lon)) {
        const ns = ll.lat >= 0 ? "N" : "S";
        const ew = ll.lon >= 0 ? "E" : "W";
        coordStr = `${Math.abs(ll.lat).toFixed(4)}°${ns}, ${Math.abs(ll.lon).toFixed(4)}°${ew} · z${Number(state.map.getZoom().toFixed(1))}`;
      }
    }

    ctx.textBaseline = "middle";
    ctx.font = '700 13px "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
    ctx.fillStyle = isLight ? "#1b222c" : "#f4f6f8";
    ctx.textAlign = "left";
    ctx.fillText(leftText, 16, h - barH * 0.5, Math.max(80, w - 240));

    ctx.font = '500 11px "JetBrains Mono", Consolas, monospace';
    ctx.fillStyle = isLight ? "#4e5968" : "#a8b2c1";
    ctx.textAlign = "right";
    ctx.fillText(`${coordStr} · minicities.net`, w - 16, h - barH * 0.5);
    ctx.restore();

    if (!drewAnyTile) {
      showToast("No tiles visible to capture yet");
      return;
    }
    try {
      out.toBlob((blob) => {
        if (!blob) {
          showToast("Could not encode postcard image");
          return;
        }
        const slug = (state.activeCity && state.activeCity.id) || "city";
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `minicities-${slug}-postcard.png`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        window.setTimeout(() => URL.revokeObjectURL(url), 1500);
        showToast("Postcard PNG saved");
      }, "image/png");
    } catch (_) {
      showToast("Browser blocked snapshot export (CORS)");
    }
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
    if (state.buildingsController) {
      state.buildingsController.refresh();
    }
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
      ensureGlobalSearchIndex();
      window.setTimeout(() => {
        dom.searchInput.focus();
        dom.searchInput.select();
      }, 20);
    }
  }

  function parseInitialUrlState() {
    const params = new URLSearchParams(window.location.search);
    const pathMatch = /^\/([a-z0-9-]{1,32})\/?$/i.exec(window.location.pathname || "");
    const pathCityId = pathMatch ? pathMatch[1].toLowerCase() : null;
    const queryCityRaw = params.get("city");
    const queryCityId = queryCityRaw ? queryCityRaw.trim().toLowerCase() : null;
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
      cityId: pathCityId || queryCityId,
      fromPath: Boolean(pathCityId),
      styleId: params.get("style"),
      at,
      hashId
    };
  }

  function applyCleanCityPath(url, cityId) {
    const defaultCity = state.citiesConfig && state.citiesConfig.defaultCity;
    const hasCityPath = /^\/([a-z0-9-]{1,32})\/?$/i.test(url.pathname || "");
    if (cityId && (cityId !== defaultCity || hasCityPath)) {
      url.pathname = `/${encodeURIComponent(cityId)}`;
    } else {
      url.pathname = "/";
    }
    url.searchParams.delete("city");
  }

  function syncUrlState() {
    if (state.urlSyncTimer) {
      window.clearTimeout(state.urlSyncTimer);
      state.urlSyncTimer = null;
    }
    if (state.isSwitchingCity || !state.map || !state.cityMeta) return;
    const [px, py] = latLngToPx(state.map.getCenter());
    const z = Number(state.map.getZoom().toFixed(2));
    const url = new URL(window.location.href);
    url.searchParams.set("at", `${px},${py},${z}`);
    applyCleanCityPath(url, state.activeCity ? state.activeCity.id : "");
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
    if (params.get("prodTiles") === "1" && city.prodBaseUrl) {
      return city.prodBaseUrl;
    }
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
      let layerDestroyed = false;
      const activeObjUrls = new Set();

      const SectorAwarePMTilesLayer = L.TileLayer.extend({
        createTile(coords, done) {
          const tile = document.createElement("img");
          tile.alt = "";
          tile.setAttribute("role", "presentation");
          tile.decoding = "async";
          tile._pmCanceled = false;

          const z = this._getZoomForUrl();
          if (layerDestroyed || !tileInBoundsAndSectors(coords, z)) {
            tile.onload = () => done(null, tile);
            tile.onerror = () => done(null, tile);
            tile.src = emptyTileUrl;
            return tile;
          }

          archive
            .getZxy(z, coords.x, coords.y)
            .then((res) => {
              if (tile._pmCanceled || layerDestroyed) return;
              if (!res || !res.data || res.data.byteLength === 0) {
                tile.onload = () => done(null, tile);
                tile.onerror = () => done(null, tile);
                tile.src = emptyTileUrl;
                return;
              }
              const blob = new Blob([res.data], { type: "image/jpeg" });
              const objUrl = URL.createObjectURL(blob);
              activeObjUrls.add(objUrl);
              tile._pmObjUrl = objUrl;
              const cleanup = () => {
                if (tile._pmObjUrl) {
                  activeObjUrls.delete(tile._pmObjUrl);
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
              if (tile._pmCanceled || layerDestroyed) return;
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
            activeObjUrls.delete(evt.tile._pmObjUrl);
            URL.revokeObjectURL(evt.tile._pmObjUrl);
            evt.tile._pmObjUrl = null;
          }
        }
      });
      layer.on("remove", () => {
        layerDestroyed = true;
        activeObjUrls.forEach((u) => {
          try { URL.revokeObjectURL(u); } catch (_) {}
        });
        activeObjUrls.clear();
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
        closeAllPopovers(null);
        if (id && (!state.activeCity || id !== state.activeCity.id)) {
          loadCity(id, { pushHistory: true }).catch((err) => {
            console.error(err);
            showToast(`Could not switch to ${id}`);
          });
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

  function formatStationCardText(station) {
    const arrivals =
      state.transitController && typeof state.transitController.getStationArrivals === "function"
        ? state.transitController.getStationArrivals(station)
        : [];
    const lines = [];
    if (arrivals.length > 0) {
      const demoTag = arrivals.some((a) => a.isDemo) ? " (demo)" : "";
      lines.push(`Next arrivals${demoTag}:`);
      arrivals.slice(0, 5).forEach((arr) => {
        const dir = arr.direction ? ` ${arr.direction}` : "";
        const dest = arr.destination ? ` → ${arr.destination}` : "";
        const delay = arr.scheduleStatus && arr.scheduleStatus !== "On time" ? ` (${arr.scheduleStatus})` : "";
        lines.push(`• ${arr.line}${dir}${dest} · ${arr.waitingTime}${delay}`);
      });
    } else if (state.transitController && typeof state.transitController.getStats === "function") {
      const st = state.transitController.getStats();
      if (!st.railConfigured && !st.railDemo) {
        lines.push("Live rail arrivals require an agency API key.");
      } else {
        lines.push("No imminent live rail arrivals reported at this station.");
      }
    }
    if (station.curatedDescription) {
      if (lines.length) lines.push("");
      lines.push(station.curatedDescription);
    }
    return lines.join("\n");
  }

  function refreshSelectedStationCard() {
    if (!state.selectedItem || state.selectedItem.kind !== "station" || dom.selectedCard.hidden) return;
    const text = formatStationCardText(state.selectedItem);
    dom.selectedDesc.textContent = text;
    dom.selectedDesc.hidden = !text;
  }

  function selectItem(item, options) {
    const opts = options || {};
    state.selectedItem = item;
    if (!item) {
      dom.selectedCard.hidden = true;
      dom.selectedCategory.style.background = "";
      dom.selectedCategory.style.color = "";
      if (dom.selectedLinks) {
        dom.selectedLinks.hidden = true;
        dom.selectedLinks.innerHTML = "";
      }
      if (state.transitController) {
        state.transitController.clearSelection();
      }
      if (state.aircraftController) {
        state.aircraftController.clearSelection();
      }
      updateMapLabelLayout();
      updatePlacesListSelection();
      if (state.buildingsController) {
        state.buildingsController.refresh();
      }
      syncUrlState();
      return;
    }

    const isTransit = item.kind === "transit";
    const isAircraft = item.kind === "aircraft";
    const isStation = item.kind === "station";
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

    const railLabel =
      (state.activeCity && state.activeCity.transit && state.activeCity.transit.railLabel) || "Rail";
    dom.selectedCategory.textContent = isTransit
      ? (item.category || "Live Transit")
      : isStation
      ? (item.underground ? `${railLabel} Station · Underground` : `${railLabel} Station`)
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
    dom.selectedCategory.classList.toggle("is-underground", (isTransit || isStation) && Boolean(item.underground));
    dom.selectedCategory.classList.toggle("is-station", isStation && !item.underground);
    dom.selectedCategory.classList.toggle("is-aircraft", isAircraft);
    if (isTransit && item.lineColor && !item.underground) {
      dom.selectedCategory.style.background = item.lineColor;
      dom.selectedCategory.style.color = isLightHexColor(item.lineColor) ? "#111827" : "#ffffff";
    } else {
      dom.selectedCategory.style.background = "";
      dom.selectedCategory.style.color = "";
    }
    dom.selectedTitle.textContent = item.name;

    const metaParts = buildSelectedMetaParts(item);
    dom.selectedMeta.textContent = metaParts.join(" · ");
    dom.selectedMeta.hidden = metaParts.length === 0;

    if (
      state.placesSharded &&
      !state.globalSearchBuildings &&
      !isTransit &&
      !isAircraft &&
      !isStation &&
      !isRoad &&
      !isPark &&
      (item.height_m || item.height_ft)
    ) {
      const loadSeq = state.cityLoadSeq;
      const selectedId = item.id;
      ensureGlobalSearchIndex().then((loaded) => {
        if (!loaded || loadSeq !== state.cityLoadSeq) return;
        if (!state.selectedItem || state.selectedItem.id !== selectedId || dom.selectedCard.hidden) return;
        const nextParts = buildSelectedMetaParts(state.selectedItem);
        dom.selectedMeta.textContent = nextParts.join(" · ");
        dom.selectedMeta.hidden = nextParts.length === 0;
      });
    }

    if (dom.selectedLinks) {
      const extLinks = resolveItemReferenceLinks(item);
      dom.selectedLinks.innerHTML = extLinks
        .map(
          (l) =>
            `<a class="selected-ext-link" href="${escapeHtml(l.href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(l.label)}</a>`
        )
        .join("");
      dom.selectedLinks.hidden = extLinks.length === 0;
    }

    if (isStation) {
      const desc = formatStationCardText(item);
      dom.selectedDesc.textContent = desc;
      dom.selectedDesc.hidden = !desc;
    } else if (item.description) {
      dom.selectedDesc.textContent = item.description;
      dom.selectedDesc.hidden = false;
    } else {
      dom.selectedDesc.textContent = "";
      dom.selectedDesc.hidden = true;
    }

    dom.selectedCard.hidden = false;
    updateMapLabelLayout();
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

  function updateStationPillSelection() {
    const activeId = state.selectedItem ? state.selectedItem.id : null;
    state.railStationMarkers.forEach(({ item, marker }) => {
      const isSelected = item.id === activeId;
      if (typeof marker.setZIndexOffset === "function") {
        marker.setZIndexOffset(isSelected ? 520 : 140);
      }
      const el = marker.getElement();
      if (!el) return;
      const pill = el.querySelector(".tw-station-pill");
      if (!pill) return;
      pill.classList.toggle("is-selected", isSelected);
      const angleDeg = Number.isFinite(item.angleDeg) ? item.angleDeg : 0;
      pill.style.setProperty("--station-angle", `${angleDeg}deg`);
      const dots = pill.querySelectorAll(".tw-station-dot");
      dots.forEach((dot, idx) => {
        const ln = dot.getAttribute("data-line") || (item.lines && item.lines[idx]) || "";
        const color =
          (item.lineColorMap && item.lineColorMap[ln]) ||
          (item.lineColors && item.lineColors[idx]) ||
          "#38bdf8";
        dot.style.backgroundColor = color;
      });
    });
  }

  function isFlagshipPlace(place, idx) {
    if (place && place.flagship) return true;
    if (place && state.cityFlagshipIds.has(place.id)) return true;
    if (!state.hasExplicitFlagships && idx < 12) return true;
    return false;
  }

  const _measureCanvas = document.createElement("canvas");
  const _measureCtx = _measureCanvas.getContext("2d");
  const _textWidthCache = new Map();

  function measureLabelWidthPx(text, font) {
    const key = `${font}\0${text}`;
    if (_textWidthCache.has(key)) return _textWidthCache.get(key);
    if (_measureCtx) {
      _measureCtx.font = font;
      const w = _measureCtx.measureText(String(text || "")).width;
      if (_textWidthCache.size > 4000) _textWidthCache.clear();
      _textWidthCache.set(key, w);
      return w;
    }
    return String(text || "").length * 6.8;
  }

  function boxesOverlap(a, b) {
    return a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];
  }

  function getStationPillBox(st, sx, sy, pad) {
    const dotsW = Math.max(1, st.lines.length) * 8.5;
    const ugW = st.underground ? 17 : 0;
    const w = measureLabelWidthPx(st.shortName, '600 11px "Inter", sans-serif') + dotsW + ugW + 20;
    const h = 22;
    const angleDeg = Number.isFinite(st.angleDeg) ? st.angleDeg : 0;
    let boxW = w;
    let boxH = h;
    if (angleDeg) {
      const rad = (angleDeg * Math.PI) / 180;
      const c = Math.abs(Math.cos(rad));
      const s = Math.abs(Math.sin(rad));
      boxW = w * c + h * s;
      boxH = w * s + h * c;
    }
    const p = typeof pad === "number" ? pad : 3;
    return [sx - boxW * 0.5 - p, sy - boxH * 0.5 - p, sx + boxW * 0.5 + p, sy + boxH * 0.5 + p];
  }

  function foldStationAngleDeg(deg) {
    return ((((deg + 90) % 180) + 180) % 180) - 90;
  }

  function sampleProjectedPolyline(poly, s) {
    const { pts, cum, total } = poly;
    if (s <= 0) return pts[0];
    if (s >= total) return pts[pts.length - 1];
    let lo = 0;
    let hi = cum.length - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (cum[mid] <= s) lo = mid;
      else hi = mid;
    }
    const segLen = cum[lo + 1] - cum[lo];
    const t = segLen > 0 ? (s - cum[lo]) / segLen : 0;
    return [
      pts[lo][0] + (pts[lo + 1][0] - pts[lo][0]) * t,
      pts[lo][1] + (pts[lo + 1][1] - pts[lo][1]) * t
    ];
  }

  function computeStationAngles(stations, routesData, projector) {
    if (!Array.isArray(stations) || !stations.length) return;
    stations.forEach((st) => {
      st.angleDeg = 0;
    });
    const shapeSets = routesData && routesData.shapes && routesData.shapes.rail;
    if (!shapeSets || !projector) return;

    let pxPerM = 3.464;
    if (typeof projector.relToCanvas === "function") {
      const p0 = projector.relToCanvas(0, 0, 0);
      const p1 = projector.relToCanvas(1000, 0, 0);
      const d = Math.hypot(p1.px - p0.px, p1.py - p0.py) / 1000;
      if (Number.isFinite(d) && d > 0) pxPerM = d;
    }
    const maxDistancePx = 250 * pxPerM;
    const halfWindowPx = 150 * pxPerM;

    const projectedByLine = new Map();
    Object.keys(shapeSets).forEach((lineKey) => {
      const rawPolys = shapeSets[lineKey];
      if (!Array.isArray(rawPolys)) return;
      const polys = [];
      for (let pIdx = 0; pIdx < rawPolys.length; pIdx++) {
        const rawPoly = rawPolys[pIdx];
        if (!Array.isArray(rawPoly) || rawPoly.length < 2) continue;
        const pts = [];
        for (let i = 0; i < rawPoly.length; i++) {
          const pair = rawPoly[i];
          if (!Array.isArray(pair) || pair.length < 2) continue;
          const pr = projector.projectLatLon(pair[0], pair[1]);
          if (!pr || !Number.isFinite(pr.px) || !Number.isFinite(pr.py)) continue;
          pts.push([pr.px, pr.py]);
        }
        if (pts.length < 2) continue;
        const cum = [0];
        for (let i = 1; i < pts.length; i++) {
          cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
        }
        polys.push({ pts, cum, total: cum[cum.length - 1] });
      }
      if (polys.length) projectedByLine.set(String(lineKey).toUpperCase(), polys);
    });

    const explicitHorizontal = new Set(["FIVE POINTS"]);
    stations.forEach((st) => {
      if (explicitHorizontal.has(normalizeMatchName(st.name))) {
        st.angleDeg = 0;
        return;
      }
      const angles = [];
      (st.lines || []).forEach((ln) => {
        const polys = projectedByLine.get(String(ln).toUpperCase());
        if (!polys) return;
        let best = null;
        for (let p = 0; p < polys.length; p++) {
          const poly = polys[p];
          const pts = poly.pts;
          for (let i = 0; i < pts.length - 1; i++) {
            const ax = pts[i][0];
            const ay = pts[i][1];
            const bx = pts[i + 1][0];
            const by = pts[i + 1][1];
            const vx = bx - ax;
            const vy = by - ay;
            const wx = st.px - ax;
            const wy = st.py - ay;
            const l2 = vx * vx + vy * vy;
            const t = l2 > 0 ? Math.max(0, Math.min(1, (wx * vx + wy * vy) / l2)) : 0;
            const qx = ax + vx * t;
            const qy = ay + vy * t;
            const dist = Math.hypot(st.px - qx, st.py - qy);
            if (!best || dist < best.dist) {
              best = { dist, poly, s: poly.cum[i] + (poly.cum[i + 1] - poly.cum[i]) * t };
            }
          }
        }
        if (!best || best.dist > maxDistancePx) return;
        const a = sampleProjectedPolyline(best.poly, best.s - halfWindowPx);
        const b = sampleProjectedPolyline(best.poly, best.s + halfWindowPx);
        const dx = b[0] - a[0];
        const dy = b[1] - a[1];
        if (Math.hypot(dx, dy) < 1e-3) return;
        angles.push(foldStationAngleDeg((Math.atan2(dy, dx) * 180) / Math.PI));
      });
      if (!angles.length) {
        st.angleDeg = 0;
        return;
      }
      let hasConflict = false;
      for (let i = 0; i < angles.length && !hasConflict; i++) {
        for (let j = i + 1; j < angles.length; j++) {
          if (Math.abs(foldStationAngleDeg(angles[i] - angles[j])) > 30) {
            hasConflict = true;
            break;
          }
        }
      }
      if (hasConflict) {
        st.angleDeg = 0;
        return;
      }
      let sinSum = 0;
      let cosSum = 0;
      angles.forEach((a) => {
        const doubledRad = (a * Math.PI) / 90;
        sinSum += Math.sin(doubledRad);
        cosSum += Math.cos(doubledRad);
      });
      let avg = foldStationAngleDeg((Math.atan2(sinSum, cosSum) * 90) / Math.PI);
      if (avg <= -60) avg += 180;
      st.angleDeg = Math.round(avg * 10) / 10;
    });
  }

  function normalizeMatchName(raw) {
    return String(raw || "")
      .toUpperCase()
      .replace(/[^A-Z0-9]+/g, " ")
      .replace(/\s+STATION$/, "")
      .trim();
  }

  function syncMarkerGroup(markerMap, desiredMap, createMarkerFn) {
    for (const [id, entry] of markerMap.entries()) {
      if (!desiredMap.has(id)) {
        state.map.removeLayer(entry.marker);
        markerMap.delete(id);
      }
    }
    for (const [id, item] of desiredMap.entries()) {
      if (markerMap.has(id)) {
        markerMap.get(id).item = item;
        continue;
      }
      const marker = createMarkerFn(item);
      marker.addTo(state.map);
      markerMap.set(id, { item, marker });
    }
  }

  function updateMapLabelLayout() {
    if (!state.map || !state.cityMeta) return;

    const zoom = state.map.getZoom();
    const maxZ = state.cityMeta.max_zoom;
    const scaleZ = Math.pow(2, zoom - maxZ);
    const activeId = state.selectedItem ? state.selectedItem.id : null;
    const activeKind = state.selectedItem ? state.selectedItem.kind : null;
    const placedBoxes = [];
    const pointAnchors = [];

    function tryPlaceBox(box, alwaysAllow) {
      if (!alwaysAllow) {
        for (let i = 0; i < placedBoxes.length; i++) {
          if (boxesOverlap(box, placedBoxes[i])) return false;
        }
      }
      placedBoxes.push(box);
      return true;
    }

    const desiredNeighborhoods = new Map();
    const desiredLandmarks = new Map();
    const desiredStations = new Map();
    const desiredHighways = new Map();

    // 1. Always reserve & show currently selected landmark/park/station pin first
    if (activeId && activeKind === "curated") {
      const p = state.places.find((x) => x.id === activeId);
      if (p && ((p.category === "park" && state.showParks) || (p.category !== "park" && state.showLandmarks))) {
        if (!(state.showRailStations && state.stationSuppressedPlaceIds.has(p.id))) {
          const sx = p.px * scaleZ;
          const sy = p.py * scaleZ;
          const w = measureLabelWidthPx(p.name, '600 11.5px "Inter", sans-serif') + 28;
          tryPlaceBox([sx - w * 0.5 - 3, sy - 27, sx + w * 0.5 + 3, sy + 3], true);
          desiredLandmarks.set(p.id, p);
          pointAnchors.push({ px: p.px, py: p.py, norm: normalizeMatchName(p.name) });
        }
      }
    } else if (activeId && activeKind === "station" && state.showRailStations) {
      const st = state.railStations.find((x) => x.id === activeId);
      if (st) {
        const sx = st.px * scaleZ;
        const sy = st.py * scaleZ;
        const box = getStationPillBox(st, sx, sy, 3);
        tryPlaceBox(box, true);
        desiredStations.set(st.id, st);
        pointAnchors.push({ px: st.px, py: st.py, norm: normalizeMatchName(st.name) });
      }
    }

    // 2. Neighborhood titles (major before district) — keep DOWNTOWN/MIDTOWN legible at overview zooms
    if (state.showNeighborhoods && state.neighborhoods.length) {
      const majorMaxZ = getZoomFromMax(1);
      const districtMinZ = getZoomFromMax(2);
      const nCandidates = [];
      for (let i = 0; i < state.neighborhoods.length; i++) {
        const nbhd = state.neighborhoods[i];
        const isMajor = nbhd.tier === "major";
        if (isMajor && zoom > majorMaxZ) continue;
        if (!isMajor && zoom < districtMinZ) continue;
        nCandidates.push({ nbhd, isMajor, idx: i });
      }
      nCandidates.sort((a, b) => (b.isMajor ? 1 : 0) - (a.isMajor ? 1 : 0) || a.idx - b.idx);
      for (let i = 0; i < nCandidates.length; i++) {
        const { nbhd, isMajor } = nCandidates[i];
        const sx = nbhd.px * scaleZ;
        const sy = nbhd.py * scaleZ;
        const upperName = String(nbhd.name || "").toUpperCase();
        const font = isMajor ? '700 13px "Inter", sans-serif' : '700 10.5px "Inter", sans-serif';
        const tracking = isMajor ? 13 * 0.22 : 10.5 * 0.16;
        const w = measureLabelWidthPx(upperName, font) + Math.max(0, upperName.length - 1) * tracking;
        const h = isMajor ? 18 : 15;
        const pad = isMajor ? 8 : 6;
        const box = [sx - w * 0.5 - pad, sy - h * 0.5 - pad, sx + w * 0.5 + pad, sy + h * 0.5 + pad];
        if (!tryPlaceBox(box, false)) continue;
        desiredNeighborhoods.set(nbhd.id || nbhd.name, nbhd);
      }
    }

    // 3. Curated landmarks & parks (flagships first; suppress overlapping MARTA pins while Rail Stations ON)
    const lmCandidates = [];
    for (let idx = 0; idx < state.places.length; idx++) {
      const p = state.places[idx];
      if (desiredLandmarks.has(p.id)) continue;
      if (p.category === "park" && !state.showParks) continue;
      if (p.category !== "park" && !state.showLandmarks) continue;
      if (state.showRailStations && state.stationSuppressedPlaceIds.has(p.id)) continue;
      const isFlagship = isFlagshipPlace(p, idx);
      if (zoom < getZoomFromMax(2) && !isFlagship) continue;
      lmCandidates.push({ place: p, isFlagship, idx });
    }
    lmCandidates.sort((a, b) => (b.isFlagship ? 1 : 0) - (a.isFlagship ? 1 : 0) || a.idx - b.idx);
    const lmPad = zoom >= maxZ - 0.5 ? 2 : 4;
    for (let i = 0; i < lmCandidates.length; i++) {
      const p = lmCandidates[i].place;
      const sx = p.px * scaleZ;
      const sy = p.py * scaleZ;
      const w = measureLabelWidthPx(p.name, '600 11.5px "Inter", sans-serif') + 28;
      const h = 24;
      const box = [sx - w * 0.5 - lmPad, sy - h - lmPad, sx + w * 0.5 + lmPad, sy + lmPad];
      if (!tryPlaceBox(box, false)) continue;
      desiredLandmarks.set(p.id, p);
      pointAnchors.push({ px: p.px, py: p.py, norm: normalizeMatchName(p.name) });
    }

    // 4. Transit rail station pills (transfer/terminal hubs at z6+, all stations at z7+)
    if (state.showRailStations && state.railStations.length) {
      const hubMinZ = getZoomFromMax(3);
      const allMinZ = getZoomFromMax(2);
      const stCandidates = [];
      for (let i = 0; i < state.railStations.length; i++) {
        const st = state.railStations[i];
        if (desiredStations.has(st.id)) continue;
        const isHub = st.lines.length >= 2 || st.isTerminal;
        if (zoom < hubMinZ) continue;
        if (zoom < allMinZ && !isHub) continue;
        stCandidates.push(st);
      }
      stCandidates.sort((a, b) => b.lines.length - a.lines.length || (b.isTerminal ? 1 : 0) - (a.isTerminal ? 1 : 0) || a.name.localeCompare(b.name));
      for (let i = 0; i < stCandidates.length; i++) {
        const st = stCandidates[i];
        const sx = st.px * scaleZ;
        const sy = st.py * scaleZ;
        const box = getStationPillBox(st, sx, sy, 3);
        if (!tryPlaceBox(box, false)) continue;
        desiredStations.set(st.id, st);
        pointAnchors.push({ px: st.px, py: st.py, norm: normalizeMatchName(st.name) });
      }
    }

    // 5. Permanent highway shields (major before detail)
    if (state.showHighways && state.highways.length) {
      const majorMinZ = Math.max(state.cityMeta.min_zoom, maxZ - 7);
      const detailMinZ = getZoomFromMax(3);
      const hwCandidates = [];
      for (let i = 0; i < state.highways.length; i++) {
        const sh = state.highways[i];
        const isMajor = sh.tier === "major";
        if (isMajor && zoom < majorMinZ) continue;
        if (!isMajor && zoom < detailMinZ) continue;
        hwCandidates.push({ sh, isMajor, idx: i });
      }
      hwCandidates.sort((a, b) => (b.isMajor ? 1 : 0) - (a.isMajor ? 1 : 0) || a.idx - b.idx);
      for (let i = 0; i < hwCandidates.length; i++) {
        const sh = hwCandidates[i].sh;
        const sx = sh.px * scaleZ;
        const sy = sh.py * scaleZ;
        const txt = sh.kind === "interstate" ? sh.ref : sh.label;
        const w = Math.max(28, measureLabelWidthPx(txt, '800 10px "Inter", sans-serif') + 14);
        const h = 22;
        const box = [sx - w * 0.5 - 4, sy - h * 0.5 - 4, sx + w * 0.5 + 4, sy + h * 0.5 + 4];
        if (!tryPlaceBox(box, false)) continue;
        desiredHighways.set(sh.id, sh);
      }
    }

    syncMarkerGroup(state.neighborhoodMarkers, desiredNeighborhoods, (nbhd) => {
      const isMajor = nbhd.tier === "major";
      const icon = L.divIcon({
        className: "tw-nbhd-marker",
        iconSize: null,
        html: `<span class="tw-nbhd-label ${isMajor ? "is-major" : "is-district"}">${escapeHtml(nbhd.name)}</span>`
      });
      return L.marker(pxToLatLng(nbhd.px, nbhd.py), {
        icon,
        interactive: false,
        keyboard: false,
        zIndexOffset: -50
      });
    });

    syncMarkerGroup(state.landmarkMarkers, desiredLandmarks, (place) => {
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
      return marker;
    });

    syncMarkerGroup(state.railStationMarkers, desiredStations, (st) => {
      const isSelected = activeId === st.id;
      const dotsHtml = st.lines
        .map((ln) => {
          const lineName = ln ? `${ln.charAt(0)}${ln.slice(1).toLowerCase()} Line` : "Line";
          return `<span class="tw-station-dot" data-line="${escapeHtml(ln)}" title="${escapeHtml(lineName)}"></span>`;
        })
        .join("");
      const ugHtml = st.underground ? `<span class="tw-station-ug" title="Underground station">U</span>` : "";
      const icon = L.divIcon({
        className: "tw-station-marker",
        iconSize: null,
        html: `<button type="button" class="tw-station-pill ${st.underground ? "is-underground" : ""} ${isSelected ? "is-selected" : ""}" aria-label="${escapeHtml(st.name)}"><span class="tw-station-dots">${dotsHtml}</span><span>${escapeHtml(st.shortName)}</span>${ugHtml}</button>`
      });
      const marker = L.marker(pxToLatLng(st.px, st.py), {
        icon,
        keyboard: false,
        zIndexOffset: isSelected ? 520 : 140
      });
      marker.on("click", (evt) => {
        L.DomEvent.stopPropagation(evt);
        closeAllPopovers(null);
        selectItem({ ...st, kind: "station", category: "station" }, { pan: true, minZoom: getFocusZoom(false) });
      });
      return marker;
    });

    syncMarkerGroup(state.highwayMarkers, desiredHighways, (sh) => {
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
      return L.marker(pxToLatLng(sh.px, sh.py), {
        icon,
        interactive: false,
        keyboard: false,
        zIndexOffset: -20
      });
    });

    state.placedOverlayBoxes = placedBoxes;
    state.visiblePointAnchors = pointAnchors;
    updateLandmarkPillSelection();
    updateStationPillSelection();
    if (state.buildingsController) {
      state.buildingsController.refresh();
    }
  }

  function rebuildLandmarkMarkers() {
    updateMapLabelLayout();
  }

  function rebuildNeighborhoodMarkers() {
    updateMapLabelLayout();
  }

  function rebuildHighwayShields() {
    updateMapLabelLayout();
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

    let showDots = false;
    let showLabels = true;
    let isZooming = false;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let viewW = 0;
    let viewH = 0;
    let lastStyleW = 0;
    let lastStyleH = 0;
    let visibleHits = [];
    let visibleLabelCount = 0;
    let hoveredId = null;
    let tooltipOpen = false;
    let mapCursorActive = false;

    function setMapCursor(active) {
      if (mapCursorActive === active) return;
      mapCursorActive = active;
      const el = map.getContainer();
      if (el) el.style.cursor = active ? "pointer" : "";
    }

    function closeTooltip() {
      if (tooltipOpen) {
        map.closeTooltip(tooltip);
        tooltipOpen = false;
      }
      if (hoveredId !== null) {
        hoveredId = null;
      }
      setMapCursor(false);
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

    function formatBuildingLabel(name) {
      const s = String(name || "").trim();
      return s.length > 30 ? `${s.slice(0, 29).trimEnd()}…` : s;
    }

    function qualifiesForAutoLabel(b, zFromMax) {
      if (zFromMax > 2.0) return false;
      const h = Number(b.height_m) || 0;
      const imp = IMPORTANT_BUILDING_CLASSES.has(b.class);
      if (zFromMax <= 0.25) {
        return h >= 22 || (imp && h >= 12);
      }
      if (zFromMax <= 1.25) {
        return h >= 45 || (imp && h >= 18);
      }
      return h >= 95;
    }

    function isNearLandmarkOrStation(b, scaleZ, anchors) {
      const bNorm = normalizeMatchName(b.name);
      for (let i = 0; i < anchors.length; i++) {
        const a = anchors[i];
        const dx = (b.px - a.px) * scaleZ;
        const dy = (b.py - a.py) * scaleZ;
        const dist = Math.hypot(dx, dy);
        if (dist < 44) return true;
        if (dist < 130 && bNorm && a.norm && bNorm.length >= 4 && a.norm.length >= 4) {
          if (bNorm.includes(a.norm) || a.norm.includes(bNorm)) return true;
        }
      }
      return false;
    }

    function draw() {
      const inspectZoom =
        state.cityMeta && map.getZoom() >= state.cityMeta.max_zoom - 1.25 && state.buildings.length > 0;
      if ((!showDots && !showLabels && !inspectZoom) || isZooming || !state.cityMeta) {
        visibleHits = [];
        visibleLabelCount = 0;
        clearCanvas();
        return;
      }
      syncLayout();
      clearCanvas();

      const maxZ = state.cityMeta.max_zoom;
      const z = map.getZoom();
      const zFromMax = maxZ - z;
      const scaleZ = Math.pow(2, z - maxZ);
      const originPt = map.latLngToContainerPoint(map.unproject([0, 0], maxZ));
      const pad = 24 / scaleZ;
      const minPx = -originPt.x / scaleZ - pad;
      const maxPx = (viewW - originPt.x) / scaleZ + pad;
      const minPy = -originPt.y / scaleZ - pad;
      const maxPy = (viewH - originPt.y) / scaleZ + pad;

      const selectedId =
        state.selectedItem && state.selectedItem.kind === "building" ? state.selectedItem.id : null;
      const list = state.buildings;
      const nextHits = [];
      let hoveredHit = null;
      let selectedHit = null;

      ctx.save();
      ctx.scale(dpr, dpr);

      if (showDots) {
        ctx.beginPath();
        for (let i = 0; i < list.length; i++) {
          const b = list[i];
          if (b.px < minPx || b.px > maxPx || b.py < minPy || b.py > maxPy) continue;
          const sx = originPt.x + b.px * scaleZ;
          const sy = originPt.y + b.py * scaleZ;
          const hit = { b, sx, sy, labelBox: null };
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
      } else if (inspectZoom) {
        for (let i = 0; i < list.length; i++) {
          const b = list[i];
          if (b.px < minPx || b.px > maxPx || b.py < minPy || b.py > maxPy) continue;
          const sx = originPt.x + b.px * scaleZ;
          const sy = originPt.y + b.py * scaleZ;
          const hit = { b, sx, sy, labelBox: null };
          nextHits.push(hit);
          if (b.id === hoveredId) hoveredHit = hit;
          if (b.id === selectedId) selectedHit = hit;
        }
      }

      const drawnLabels = [];
      if (showLabels && zFromMax <= 2.0 && list.length > 0) {
        const isLight = document.documentElement.getAttribute("data-theme") === "light";
        const labelFont = '600 11px "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
        const overlayBoxes = state.placedOverlayBoxes || [];
        const anchors = state.visiblePointAnchors || [];
        const placedBldgBoxes = [];
        const hitById = new Map();
        for (let i = 0; i < nextHits.length; i++) {
          hitById.set(nextHits[i].b.id, nextHits[i]);
        }

        // Collision check runs over all loaded buildings in zoom-scaled space (zero pan flicker)
        for (let i = 0; i < list.length; i++) {
          const b = list[i];
          const isSelected = b.id === selectedId;
          if (!isSelected && !qualifiesForAutoLabel(b, zFromMax)) continue;
          if (!isSelected && isNearLandmarkOrStation(b, scaleZ, anchors)) continue;

          const text = formatBuildingLabel(b.name);
          const gx = b.px * scaleZ;
          const gy = b.py * scaleZ;
          const tw = measureLabelWidthPx(text, labelFont);
          const w = tw + 10;
          const h = 15;
          const zBox = [gx - w * 0.5 - 4, gy - h - 5, gx + w * 0.5 + 4, gy + 5];

          if (!isSelected) {
            let collides = false;
            for (let j = 0; j < overlayBoxes.length; j++) {
              if (boxesOverlap(zBox, overlayBoxes[j])) {
                collides = true;
                break;
              }
            }
            if (!collides) {
              for (let j = 0; j < placedBldgBoxes.length; j++) {
                if (boxesOverlap(zBox, placedBldgBoxes[j])) {
                  collides = true;
                  break;
                }
              }
            }
            if (collides) continue;
          }
          placedBldgBoxes.push(zBox);

          const sx = originPt.x + gx;
          const sy = originPt.y + gy;
          if (sx + tw * 0.5 + 10 < 0 || sx - tw * 0.5 - 10 > viewW || sy + 12 < 0 || sy - 26 > viewH) {
            continue;
          }
          const labelBox = {
            x0: sx - tw * 0.5 - 4,
            y0: sy - 20,
            x1: sx + tw * 0.5 + 4,
            y1: sy + 4
          };
          drawnLabels.push({ b, text, sx, sy, isSelected, isHovered: b.id === hoveredId });
          if (hitById.has(b.id)) {
            hitById.get(b.id).labelBox = labelBox;
          } else {
            const hit = { b, sx, sy, labelBox };
            nextHits.push(hit);
            if (b.id === hoveredId) hoveredHit = hit;
            if (isSelected) selectedHit = hit;
          }
        }

        if (drawnLabels.length > 0) {
          ctx.font = labelFont;
          ctx.textAlign = "center";
          ctx.textBaseline = "bottom";
          ctx.lineJoin = "round";
          ctx.miterLimit = 2;

          for (let i = 0; i < drawnLabels.length; i++) {
            const lbl = drawnLabels[i];
            const active = lbl.isSelected || lbl.isHovered;
            ctx.beginPath();
            ctx.arc(lbl.sx, lbl.sy, active ? 3.2 : 2.2, 0, Math.PI * 2);
            ctx.fillStyle = active ? "#fde047" : (isLight ? "rgba(30, 41, 59, 0.72)" : "rgba(241, 245, 249, 0.78)");
            ctx.fill();
            ctx.lineWidth = 1;
            ctx.strokeStyle = isLight ? "rgba(255, 255, 255, 0.92)" : "rgba(15, 23, 42, 0.85)";
            ctx.stroke();

            ctx.lineWidth = 3.2;
            ctx.strokeStyle = isLight ? "rgba(255, 253, 249, 0.95)" : "rgba(15, 23, 42, 0.88)";
            ctx.strokeText(lbl.text, lbl.sx, lbl.sy - 5);
            ctx.fillStyle = active
              ? (isLight ? "#b45309" : "#fde047")
              : (isLight ? "rgba(15, 23, 42, 0.92)" : "rgba(248, 250, 252, 0.92)");
            ctx.fillText(lbl.text, lbl.sx, lbl.sy - 5);
          }
        }
      }

      const drawHighlight = (hit) => {
        ctx.beginPath();
        ctx.arc(hit.sx, hit.sy, 6, 0, Math.PI * 2);
        ctx.fillStyle = "#e59a47";
        ctx.fill();
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 2;
        ctx.stroke();
      };
      if (showDots && selectedHit) drawHighlight(selectedHit);
      if (showDots && hoveredHit && (!selectedHit || hoveredHit.b.id !== selectedHit.b.id)) {
        drawHighlight(hoveredHit);
      }

      ctx.restore();
      visibleHits = nextHits;
      visibleLabelCount = drawnLabels.length;
    }

    function findClosestHit(containerPt) {
      if (!visibleHits.length) return null;
      let best = null;
      let bestDist = showDots ? 10 : 18;
      for (let i = 0; i < visibleHits.length; i++) {
        const h = visibleHits[i];
        const lb = h.labelBox;
        if (lb && containerPt.x >= lb.x0 && containerPt.x <= lb.x1 && containerPt.y >= lb.y0 && containerPt.y <= lb.y1) {
          return h;
        }
        const d = Math.hypot(containerPt.x - h.sx, containerPt.y - h.sy);
        if (d <= bestDist) {
          bestDist = d;
          best = h;
        }
      }
      return best;
    }

    function formatHoverTooltipHtml(b) {
      const parts = [`<strong>${escapeHtml(b.name)}</strong>`];
      if (b.height_m) {
        const ft = Math.round(Number(b.height_m) * 3.28084);
        const st = formatStoriesEstimate(b);
        parts.push(st ? `${ft} ft · ${st}` : `${ft} ft`);
      }
      return parts.join(" · ");
    }

    function onMouseMove(evt) {
      if (isZooming || !visibleHits.length) {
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
        setMapCursor(true);
        tooltip.setContent(formatHoverTooltipHtml(best.b));
        tooltip.setLatLng(pxToLatLng(best.b.px, best.b.py));
        if (!tooltipOpen) {
          tooltip.openOn(map);
          tooltipOpen = true;
        }
        if (changed) draw();
      } else if (hoveredId !== null || tooltipOpen || mapCursorActive) {
        closeTooltip();
        draw();
      }
    }

    function onMouseOut() {
      if (hoveredId !== null || tooltipOpen || mapCursorActive) {
        closeTooltip();
        draw();
      }
    }

    function onMapClick(evt) {
      if (isZooming || !visibleHits.length) return;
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
      setShowDots(flag) {
        showDots = Boolean(flag);
        if (!showDots && !showLabels) {
          closeTooltip();
          visibleHits = [];
          visibleLabelCount = 0;
          clearCanvas();
        } else {
          draw();
        }
      },
      setShowLabels(flag) {
        showLabels = Boolean(flag);
        if (!showDots && !showLabels) {
          closeTooltip();
          visibleHits = [];
          visibleLabelCount = 0;
          clearCanvas();
        } else {
          draw();
        }
      },
      setEnabled(flag) {
        api.setShowDots(flag);
      },
      refresh() {
        draw();
      },
      getStats() {
        const first = visibleHits.length ? visibleHits[0] : null;
        return {
          showDots,
          showLabels,
          enabled: showDots || showLabels,
          totalBuildings: state.buildings.length,
          visibleCount: visibleHits.length,
          visibleLabelCount,
          hoveredId,
          sampleHit: first
            ? { id: first.b.id, name: first.b.name, sx: Math.round(first.sx), sy: Math.round(first.sy) }
            : null
        };
      },
      destroy() {
        closeTooltip();
        visibleHits = [];
        visibleLabelCount = 0;
        clearCanvas();
        map.off("zoomstart", onZoomStart);
        map.off("zoomend", onZoomEnd);
        map.off("move", onMoveOrResize);
        map.off("viewreset", onMoveOrResize);
        map.off("resize", onMoveOrResize);
        map.off("mousemove", onMouseMove);
        map.off("mouseout", onMouseOut);
        map.off("click", onMapClick);
        if (canvas.parentNode) {
          canvas.parentNode.removeChild(canvas);
        }
      }
    };

    if (window.MiniCitiesGeo && typeof window.MiniCitiesGeo.isDebugEnabled === "function" && window.MiniCitiesGeo.isDebugEnabled()) {
      window.__miniCitiesBuildingsStats = () => api.getStats();
    }
    return api;
  }

  function toggleAllBuildingsLayer() {
    if (!state.map || !state.buildingsController) return;
    state.buildingsController.setShowDots(state.showAllBuildings);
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
              <span class="item-title" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</span>
              <span class="item-sub" title="${escapeHtml(p.description || "")}">${escapeHtml(p.description || "")}</span>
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
          if (isCompactHudViewport()) {
            closeAllPopovers(null);
          }
          selectItem({ ...target, kind: "curated" }, { pan: true, minZoom: getFocusZoom(false) });
        }
      });
    });
  }

  function scoreSearchMatch(nameLower, hayLower, query) {
    if (!query) return 5;
    if (nameLower === query) return 0;
    if (nameLower.startsWith(query)) return 1;
    const words = nameLower.split(/[^a-z0-9]+/);
    if (words.some((w) => w && w.startsWith(query))) return 2;
    if (nameLower.includes(query)) return 3;
    if (hayLower.includes(query)) return 4;
    return -1;
  }

  function renderSearchResults(queryRaw) {
    const query = queryRaw.trim().toLowerCase();
    const curatedHits = [];
    const stationHits = [];
    const roadHits = [];
    const buildingHits = [];
    const seenCuratedNames = new Set();

    state.places.forEach((p, idx) => {
      const nameLower = String(p.name || "").toLowerCase();
      const hay = `${nameLower} ${p.category || ""} ${p.description || ""}`.toLowerCase();
      const rank = scoreSearchMatch(nameLower, hay, query);
      if (rank >= 0) {
        curatedHits.push({ ...p, kind: "curated", _rank: rank, _group: 0, _idx: idx });
        seenCuratedNames.add(nameLower);
      }
    });

    if (query) {
      state.railStations.forEach((st, idx) => {
        const nameLower = String(st.name || "").toLowerCase();
        const aliasStr = Array.isArray(st.aliases) ? st.aliases.join(" ") : "";
        const lineStr = Array.isArray(st.lines) ? st.lines.join(" ") : "";
        const hay = `${nameLower} ${aliasStr} ${lineStr} station rail transit`.toLowerCase();
        const rank = scoreSearchMatch(nameLower, hay, query);
        if (rank >= 0) {
          stationHits.push({
            ...st,
            kind: "station",
            category: "station",
            _rank: rank,
            _group: 1,
            _idx: idx
          });
        }
      });

      const roadSource = state.globalSearchRoads || state.majorRoads;
      for (let i = 0; i < roadSource.length; i++) {
        const r = roadSource[i];
        const nameLower = String(r.name || "").toLowerCase();
        const hay = `${nameLower} ${r.label || ""} ${r.road_class || ""}`.toLowerCase();
        const rank = scoreSearchMatch(nameLower, hay, query);
        if (rank >= 0) {
          const [cx, cy] = getCanvasCenterPx();
          const px = r.label_point ? r.label_point[0] : (typeof r.px === "number" ? r.px : cx);
          const py = r.label_point ? r.label_point[1] : (typeof r.py === "number" ? r.py : cy);
          roadHits.push({ ...r, kind: "road", category: "road", px, py, _rank: rank, _group: 2, _idx: i });
        }
      }

      const bldgSource = state.globalSearchBuildings || state.buildings;
      for (let i = 0; i < bldgSource.length; i++) {
        const b = bldgSource[i];
        const nameLower = String(b.name || "").toLowerCase();
        if (seenCuratedNames.has(nameLower)) continue;
        const hay = `${nameLower} ${b.class || ""}`.toLowerCase();
        const rank = scoreSearchMatch(nameLower, hay, query);
        if (rank >= 0) {
          buildingHits.push({ ...b, kind: "building", category: "building", _rank: rank, _group: 3, _idx: i });
        }
      }
    }

    const totalRoads = state.globalSearchRoads
      ? state.globalSearchRoads.length
      : (state.majorRoadsTotal || state.majorRoads.length);
    const totalBuildings = state.globalSearchBuildings
      ? state.globalSearchBuildings.length
      : (state.buildingsTotal || state.buildings.length);

    let combined;
    if (query) {
      combined = [...curatedHits, ...stationHits, ...roadHits, ...buildingHits]
        .sort((a, b) => (a._rank - b._rank) || (a._group - b._group) || ((Number(b.height_m) || 0) - (Number(a.height_m) || 0)) || (a._idx - b._idx))
        .slice(0, 35);
    } else {
      combined = curatedHits;
    }

    const indexingNote = state.searchIndexPromise ? " (loading full index…)" : "";
    const stationNote = state.railStations.length ? `, ${state.railStations.length} stations` : "";
    dom.searchMeta.textContent = query
      ? `${combined.length} matching place${combined.length === 1 ? "" : "s"}${indexingNote}`
      : `Showing ${curatedHits.length} curated places — search ${totalRoads.toLocaleString()} roads, ${totalBuildings.toLocaleString()} buildings${stationNote}${indexingNote}`;

    if (!combined.length) {
      state.lastSearchResults = [];
      dom.searchResults.innerHTML = `<div class="panel-submeta">No landmarks, stations, roads, or buildings matched "${escapeHtml(queryRaw)}".</div>`;
      return;
    }

    state.lastSearchResults = combined;
    dom.searchResults.innerHTML = combined
      .map((item, idx) => {
        const isPark = item.category === "park";
        const isRoad = item.kind === "road";
        const isStation = item.kind === "station";
        const isCurated = item.kind === "curated";
        const pillClass = isPark ? "pill-park" : isRoad ? "pill-road" : isStation ? "pill-station" : isCurated ? "pill-landmark" : "";
        const pillLabel = isCurated
          ? item.category
          : isStation
          ? "station"
          : isRoad
          ? (ROAD_CLASS_META[item.road_class] || ROAD_CLASS_META.secondary).label
          : (item.class || "building");
        const subText = item.description
          || (isStation
            ? `${(item.lines || []).join(" / ")} · ${item.underground ? "Underground" : "Surface"}`
            : isRoad
            ? `Major ${getAreaLabel()} corridor`
            : item.height_m
            ? `Est. height ${Math.round(item.height_m)} m`
            : "Named building");
        return `
          <button class="list-item" type="button" data-search-idx="${idx}">
            <span class="item-main">
              <span class="item-title" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</span>
              <span class="item-sub" title="${escapeHtml(subText)}">${escapeHtml(subText)}</span>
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
    if (!state.map || !state.cityMeta) return;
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
    if (!state.map || !state.activeCity) return;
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
    if (state.uiEventsBound) return;
    state.uiEventsBound = true;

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
    document.getElementById("btn-zoom-in").addEventListener("click", () => {
      if (state.map) state.map.zoomIn();
    });
    document.getElementById("btn-zoom-out").addEventListener("click", () => {
      if (state.map) state.map.zoomOut();
    });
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
      if (state.map && state.selectedItem) {
        const [cx, cy] = getCanvasCenterPx();
        const px = typeof state.selectedItem.px === "number" ? state.selectedItem.px : (state.selectedItem.label_point ? state.selectedItem.label_point[0] : cx);
        const py = typeof state.selectedItem.py === "number" ? state.selectedItem.py : (state.selectedItem.label_point ? state.selectedItem.label_point[1] : cy);
        state.map.setView(pxToLatLng(px, py), Math.max(state.map.getZoom(), getFocusZoom(state.selectedItem.kind === "road")), { animate: true, duration: 0.4 });
      }
    });
    dom.selectedCopy.addEventListener("click", copyShareUrl);

    dom.searchInput.addEventListener("focus", () => {
      ensureGlobalSearchIndex();
    });
    dom.searchInput.addEventListener("input", (evt) => {
      const value = evt.target.value;
      ensureGlobalSearchIndex();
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
      if (chosen.kind === "station" && !state.showRailStations && dom.toggleRailStations && !dom.toggleRailStations.disabled) {
        state.showRailStations = true;
        dom.toggleRailStations.checked = true;
        updateMapLabelLayout();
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

    if (dom.btnPostcard) {
      dom.btnPostcard.addEventListener("click", () => {
        savePostcardPng();
      });
    }
    if (dom.btnHideHud) {
      dom.btnHideHud.addEventListener("click", () => {
        setHudHidden(!state.hudHidden);
      });
    }
    if (dom.btnShowHud) {
      dom.btnShowHud.addEventListener("click", () => {
        setHudHidden(false);
      });
    }

    document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((tab) => {
      tab.addEventListener("click", () => {
        const mode = tab.getAttribute("data-weather") || "clear";
        document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((t) => {
          t.classList.toggle("active", t === tab);
        });
        document.querySelectorAll("#panel-style .seg-tab[data-weather-preview]").forEach((t) => {
          t.classList.remove("active");
        });
        if (state.weatherController) {
          state.weatherController.setWeatherMode(mode);
        }
      });
    });

    document.querySelectorAll("#panel-style .seg-tab[data-weather-preview]").forEach((tab) => {
      tab.addEventListener("click", () => {
        const cat = tab.getAttribute("data-weather-preview") || "";
        document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((t) => {
          t.classList.remove("active");
        });
        document.querySelectorAll("#panel-style .seg-tab[data-weather-preview]").forEach((t) => {
          t.classList.toggle("active", t === tab);
        });
        if (state.weatherController && typeof state.weatherController.setPreviewCategory === "function") {
          state.weatherController.setPreviewCategory(cat);
        }
      });
    });

    if (dom.weatherPill) {
      dom.weatherPill.addEventListener("click", () => togglePopover("panel-style"));
    }

    dom.toggleLandmarks.addEventListener("change", () => {
      state.showLandmarks = dom.toggleLandmarks.checked;
      state.userLayerPrefs.landmarks = state.showLandmarks;
      updateMapLabelLayout();
    });
    dom.toggleParks.addEventListener("change", () => {
      state.showParks = dom.toggleParks.checked;
      state.userLayerPrefs.parks = state.showParks;
      updateMapLabelLayout();
    });
    if (dom.toggleNeighborhoods) {
      dom.toggleNeighborhoods.addEventListener("change", () => {
        state.showNeighborhoods = dom.toggleNeighborhoods.checked;
        state.userLayerPrefs.neighborhoods = state.showNeighborhoods;
        updateMapLabelLayout();
      });
    }
    if (dom.toggleHighways) {
      dom.toggleHighways.addEventListener("change", () => {
        state.showHighways = dom.toggleHighways.checked;
        state.userLayerPrefs.highways = state.showHighways;
        updateMapLabelLayout();
      });
    }
    if (dom.toggleTraffic) {
      dom.toggleTraffic.addEventListener("change", () => {
        state.showTraffic = dom.toggleTraffic.checked;
        state.userLayerPrefs.traffic = state.showTraffic;
        if (state.trafficController) {
          state.trafficController.setEnabled(state.showTraffic);
        }
      });
    }
    if (dom.toggleTransit) {
      dom.toggleTransit.addEventListener("change", () => {
        state.showTransit = dom.toggleTransit.checked;
        state.userLayerPrefs.transit = state.showTransit;
        if (state.transitController) {
          state.transitController.setEnabled(state.showTransit);
        }
      });
    }
    if (dom.toggleRailStations) {
      dom.toggleRailStations.addEventListener("change", () => {
        state.showRailStations = dom.toggleRailStations.checked;
        state.userLayerPrefs.railStations = state.showRailStations;
        updateMapLabelLayout();
      });
    }
    if (dom.toggleAircraft) {
      dom.toggleAircraft.addEventListener("change", () => {
        state.showAircraft = dom.toggleAircraft.checked;
        state.userLayerPrefs.aircraft = state.showAircraft;
        if (dom.aircraftCount) {
          dom.aircraftCount.textContent = state.showAircraft
            ? "Connecting to live ADS-B…"
            : "ADS-B flights & ground shadows";
        }
        if (state.aircraftController) {
          state.aircraftController.setEnabled(state.showAircraft);
        }
      });
    }
    if (dom.toggleAmbient) {
      dom.toggleAmbient.addEventListener("change", () => {
        state.showAmbient = dom.toggleAmbient.checked;
        state.userLayerPrefs.ambient = state.showAmbient;
        if (state.ambientController) {
          state.ambientController.setEnabled(state.showAmbient);
        }
      });
    }
    dom.toggleRoads.addEventListener("change", () => {
      state.showMajorRoads = dom.toggleRoads.checked;
      state.userLayerPrefs.majorRoads = state.showMajorRoads;
      toggleMajorRoadsLayer();
    });
    if (dom.toggleBuildingLabels) {
      dom.toggleBuildingLabels.addEventListener("change", () => {
        state.showBuildingLabels = dom.toggleBuildingLabels.checked;
        state.userLayerPrefs.buildingLabels = state.showBuildingLabels;
        if (state.buildingsController) {
          state.buildingsController.setShowLabels(state.showBuildingLabels);
        }
      });
    }
    dom.toggleBuildings.addEventListener("change", () => {
      state.showAllBuildings = dom.toggleBuildings.checked;
      state.userLayerPrefs.allBuildings = state.showAllBuildings;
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
        if (state.hudHidden) {
          setHudHidden(false);
        }
        dom.modalAbout.hidden = true;
        closeAllPopovers(null);
        return;
      }
      if (typing) return;
      if (evt.key === "/") {
        evt.preventDefault();
        togglePopover("panel-search");
      } else if (evt.key === "h" || evt.key === "H") {
        evt.preventDefault();
        setHudHidden(!state.hudHidden);
      } else if (evt.key === "+" || evt.key === "=") {
        if (state.map) state.map.zoomIn();
      } else if (evt.key === "-") {
        if (state.map) state.map.zoomOut();
      }
    });

    window.addEventListener("popstate", () => {
      if (!state.citiesConfig) return;
      const nextUrl = parseInitialUrlState();
      const targetId = nextUrl.cityId || state.citiesConfig.defaultCity;
      if (!state.activeCity || targetId !== state.activeCity.id) {
        loadCity(targetId, {
          at: nextUrl.at,
          styleId: nextUrl.styleId,
          hashId: nextUrl.hashId,
          replaceHistory: true
        }).catch((err) => {
          console.error(err);
          showToast("Could not restore city view");
        });
      }
    });
  }

  function resolveInitialHash(hashId, allowPan) {
    if (!hashId) return false;
    const placeMatch = state.places.find((p) => p.id === hashId);
    const stationMatch = !placeMatch ? state.railStations.find((s) => s.id === hashId) : null;
    const roadList = state.globalSearchRoads || state.majorRoads;
    const bldgList = state.globalSearchBuildings || state.buildings;
    const roadMatch = !placeMatch && !stationMatch ? roadList.find((r) => r.id === hashId) : null;
    const bldgMatch = !placeMatch && !stationMatch && !roadMatch ? bldgList.find((b) => b.id === hashId) : null;
    const match = placeMatch || stationMatch || roadMatch || bldgMatch;
    if (!match) return false;
    if (roadMatch) {
      state.showMajorRoads = true;
      dom.toggleRoads.checked = true;
      toggleMajorRoadsLayer();
    }
    selectItem(
      {
        ...match,
        kind: placeMatch ? "curated" : stationMatch ? "station" : roadMatch ? "road" : "building",
        category: stationMatch ? "station" : roadMatch ? "road" : match.category || "building",
        px: roadMatch && match.label_point ? match.label_point[0] : match.px,
        py: roadMatch && match.label_point ? match.label_point[1] : match.py
      },
      { pan: allowPan, minZoom: getFocusZoom(Boolean(roadMatch)) }
    );
    return true;
  }

  function restoreLayerTogglesFromPrefs() {
    const p = state.userLayerPrefs;
    const sync = (el, key) => {
      if (!el) return;
      el.disabled = false;
      el.checked = Boolean(p[key]);
    };
    sync(dom.toggleLandmarks, "landmarks");
    sync(dom.toggleParks, "parks");
    sync(dom.toggleNeighborhoods, "neighborhoods");
    sync(dom.toggleHighways, "highways");
    sync(dom.toggleTraffic, "traffic");
    sync(dom.toggleTransit, "transit");
    sync(dom.toggleRailStations, "railStations");
    sync(dom.toggleAircraft, "aircraft");
    sync(dom.toggleAmbient, "ambient");
    sync(dom.toggleRoads, "majorRoads");
    sync(dom.toggleBuildingLabels, "buildingLabels");
    sync(dom.toggleBuildings, "allBuildings");

    state.showLandmarks = Boolean(p.landmarks);
    state.showParks = Boolean(p.parks);
    state.showNeighborhoods = Boolean(p.neighborhoods);
    state.showHighways = Boolean(p.highways);
    state.showTraffic = Boolean(p.traffic);
    state.showTransit = Boolean(p.transit);
    state.showRailStations = Boolean(p.railStations);
    state.showAircraft = Boolean(p.aircraft);
    state.showAmbient = p.ambient !== false;
    state.showMajorRoads = Boolean(p.majorRoads);
    state.showBuildingLabels = Boolean(p.buildingLabels);
    state.showAllBuildings = Boolean(p.allBuildings);
  }

  function teardownCity() {
    if (state.weatherController && typeof state.weatherController.getState === "function") {
      try {
        const ws = state.weatherController.getState();
        if (ws && ws.timeMode && ws.weatherMode) {
          state.lastAtmosphere = { timeMode: ws.timeMode, weatherMode: ws.weatherMode };
        }
      } catch (_) {}
    }

    state.cityLoadSeq += 1;
    if (state.cityAbortController) {
      try { state.cityAbortController.abort(); } catch (_) {}
      state.cityAbortController = null;
    }

    if (state.urlSyncTimer) {
      window.clearTimeout(state.urlSyncTimer);
      state.urlSyncTimer = null;
    }
    if (state.searchTimer) {
      window.clearTimeout(state.searchTimer);
      state.searchTimer = null;
    }

    const destroyCtrl = (ctrl) => {
      if (ctrl && typeof ctrl.destroy === "function") {
        try { ctrl.destroy(); } catch (_) {}
      }
    };
    destroyCtrl(state.weatherController);
    state.weatherController = null;
    destroyCtrl(state.ambientController);
    state.ambientController = null;
    destroyCtrl(state.aircraftController);
    state.aircraftController = null;
    destroyCtrl(state.transitController);
    state.transitController = null;
    destroyCtrl(state.trafficController);
    state.trafficController = null;
    destroyCtrl(state.buildingsController);
    state.buildingsController = null;
    destroyCtrl(state.sharedMotion);
    state.sharedMotion = null;

    if (state.map) {
      if (state.tileLayer) {
        try { state.map.removeLayer(state.tileLayer); } catch (_) {}
      }
      if (state.roadsLayer) {
        try { state.map.removeLayer(state.roadsLayer); } catch (_) {}
      }
      [
        state.landmarkMarkers,
        state.neighborhoodMarkers,
        state.railStationMarkers,
        state.highwayMarkers
      ].forEach((mMap) => {
        mMap.forEach((entry) => {
          try { state.map.removeLayer(entry.marker); } catch (_) {}
        });
        mMap.clear();
      });
      try { state.map.remove(); } catch (_) {}
      state.map = null;
    } else {
      state.landmarkMarkers.clear();
      state.neighborhoodMarkers.clear();
      state.railStationMarkers.clear();
      state.highwayMarkers.clear();
    }

    state.activeCity = null;
    state.activeBaseUrl = "";
    state.activeAssetsBaseUrl = "";
    state.cityMeta = null;
    state.stylesData = null;
    state.geoProjector = null;
    state.tileLayer = null;
    state.roadsLayer = null;
    state.roadsRenderer = null;
    state.selectedItem = null;
    state.places = [];
    state.cityFlagshipIds.clear();
    state.hasExplicitFlagships = false;
    state.neighborhoods = [];
    state.highways = [];
    state.highwayRoutes = [];
    state.railStations = [];
    state.railLineCount = 0;
    state.stationSuppressedPlaceIds.clear();
    state.buildings = [];
    state.majorRoads = [];
    state.placesSharded = false;
    state.sectorShardsIndex = null;
    state.searchIndexFile = null;
    state.globalSearchRoads = null;
    state.globalSearchBuildings = null;
    state.searchIndexPromise = null;
    state.searchIndexFailed = false;
    state.buildingsTotal = 0;
    state.majorRoadsTotal = 0;
    state.loadedPlaceShards.clear();
    state.pendingPlaceShards.clear();
    state.failedPlaceShards.clear();
    state.pendingHashId = null;
    state.placedOverlayBoxes = [];
    state.visiblePointAnchors = [];
    state.lastSearchResults = [];
    state.placesFilter = "all";
    state.placesQuery = "";
    state.minimapDragging = false;
    state.isSwitchingCity = false;

    if (dom.selectedCard) dom.selectedCard.hidden = true;
    if (dom.selectedCategory) {
      dom.selectedCategory.style.background = "";
      dom.selectedCategory.style.color = "";
    }
    closeAllPopovers(null);
    if (dom.modalAbout) dom.modalAbout.hidden = true;
    if (dom.searchInput) dom.searchInput.value = "";
    if (dom.placesFilterInput) dom.placesFilterInput.value = "";
    document.querySelectorAll("#panel-places .seg-tab[data-filter]").forEach((t) => {
      t.classList.toggle("active", t.getAttribute("data-filter") === "all");
    });
    if (dom.weatherPill) dom.weatherPill.hidden = false;
    if (dom.weatherPillText) dom.weatherPillText.textContent = "☀ Day · Clear";
    if (dom.weatherSummary) dom.weatherSummary.textContent = "Fetching live NWS conditions…";
    if (dom.minimapImg) dom.minimapImg.removeAttribute("src");
  }

  function registerAppApi() {
    window.MiniCitiesApp = {
      getProjector: () => state.geoProjector,
      getActiveCityId: () => (state.activeCity ? state.activeCity.id : null),
      loadCity: (cityId, opts) => loadCity(cityId, opts),
      teardownCity: () => teardownCity(),
      getLifecycleStats: () => ({
        cityId: state.activeCity ? state.activeCity.id : null,
        loadSeq: state.cityLoadSeq,
        isSwitchingCity: state.isSwitchingCity,
        hasMap: Boolean(state.map),
        controllers: {
          buildings: Boolean(state.buildingsController),
          traffic: Boolean(state.trafficController),
          transit: Boolean(state.transitController),
          aircraft: Boolean(state.aircraftController),
          weather: Boolean(state.weatherController),
          ambient: Boolean(state.ambientController),
          sharedMotion: Boolean(state.sharedMotion)
        },
        markers: {
          landmarks: state.landmarkMarkers.size,
          neighborhoods: state.neighborhoodMarkers.size,
          railStations: state.railStationMarkers.size,
          highways: state.highwayMarkers.size
        }
      })
    };
  }

  async function loadCity(cityId, options) {
    const opts = options || {};
    const allCities = Array.isArray(state.citiesConfig && state.citiesConfig.cities)
      ? state.citiesConfig.cities
      : [];
    const readyCities = allCities.filter((c) => c && c.status === "ready");
    if (!readyCities.length) {
      throw new Error("No ready cities configured in cities.json");
    }

    let targetCity = null;
    if (cityId) {
      targetCity = readyCities.find((c) => c.id === cityId) || null;
      if (!targetCity) {
        showToast(`City "${cityId}" is not available`);
        return false;
      }
    } else {
      targetCity =
        readyCities.find((c) => c.id === state.citiesConfig.defaultCity) ||
        readyCities[0];
    }

    teardownCity();
    state.isSwitchingCity = true;
    const loadSeq = state.cityLoadSeq;
    const abortCtrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    state.cityAbortController = abortCtrl;
    const signal = abortCtrl ? abortCtrl.signal : undefined;
    const baseFetchOpts = signal ? { signal } : undefined;

    dom.statusText.textContent = `Loading ${targetCity.name}…`;
    restoreLayerTogglesFromPrefs();

    const base = resolveTileBaseUrl(targetCity);
    const initTransitCfg = targetCity && targetCity.transit;
    const initTransitEnabled = Boolean(initTransitCfg && typeof initTransitCfg === "object" && initTransitCfg.enabled !== false);
    const assetVer = encodeURIComponent(getAssetVersion());
    const transitStaticUrl = initTransitEnabled
      ? (typeof initTransitCfg.staticFile === "string" && initTransitCfg.staticFile.trim()
          ? `${base}/${initTransitCfg.staticFile.trim().replace(/^\/+/, "")}?v=${assetVer}`
          : (typeof initTransitCfg.routesUrl === "string" && initTransitCfg.routesUrl.trim()
              ? `${initTransitCfg.routesUrl.trim()}?v=${assetVer}`
              : null))
      : null;

    let cityMeta;
    let highwaysData;
    let transitStaticData;
    try {
      [cityMeta, highwaysData, transitStaticData] = await Promise.all([
        fetchJson(`${base}/city_meta.json`, baseFetchOpts),
        fetchJson(`/data/${encodeURIComponent(targetCity.id)}_highways.json?v=${assetVer}`, baseFetchOpts).catch(() => null),
        transitStaticUrl ? fetchJson(transitStaticUrl, baseFetchOpts).catch(() => null) : Promise.resolve(null)
      ]);
    } catch (err) {
      if (loadSeq !== state.cityLoadSeq || (signal && signal.aborted)) return false;
      state.isSwitchingCity = false;
      throw err;
    }
    if (loadSeq !== state.cityLoadSeq) return false;
    const routesData = transitStaticData;

    const assetsBase = resolveAssetsBaseUrl(base, cityMeta);
    const versionedAssets = assetsBase !== base;
    const tileVer = encodeURIComponent((cityMeta && cityMeta.tiles_version) || getAssetVersion());
    const manifestSuffix = versionedAssets ? "" : `?v=${tileVer}`;
    const manifestFetchOpts = signal ? { immutable: versionedAssets, signal } : { immutable: versionedAssets };

    let stylesData;
    let placesData;
    try {
      [stylesData, placesData] = await Promise.all([
        fetchJson(`${assetsBase}/styles.json${manifestSuffix}`, manifestFetchOpts),
        fetchJson(`${assetsBase}/places.json${manifestSuffix}`, manifestFetchOpts)
      ]);
    } catch (err) {
      if (loadSeq !== state.cityLoadSeq || (signal && signal.aborted)) return false;
      state.isSwitchingCity = false;
      throw err;
    }
    if (loadSeq !== state.cityLoadSeq) return false;

    state.activeCity = targetCity;
    state.activeBaseUrl = base;
    state.activeAssetsBaseUrl = assetsBase;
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
    state.searchIndexFile =
      typeof placesData.search_index === "string" && placesData.search_index.trim()
        ? placesData.search_index.trim()
        : (state.placesSharded ? "search_index.json" : null);
    state.globalSearchRoads = null;
    state.globalSearchBuildings = null;
    state.searchIndexPromise = null;
    state.searchIndexFailed = false;

    // Build deduplicated rail stations from routesData.rail_corridors (city-agnostic)
    state.railStations = [];
    state.railLineCount = 0;
    state.stationSuppressedPlaceIds = new Set();
    if (routesData && routesData.rail_corridors && state.geoProjector) {
      const corridors = routesData.rail_corridors;
      const lineColorsRaw = routesData.line_colors || {};
      const lineColorMap = {};
      Object.keys(lineColorsRaw).forEach((k) => {
        lineColorMap[String(k).toUpperCase()] = String(lineColorsRaw[k]);
      });
      const stationAcronyms =
        (initTransitCfg && Array.isArray(initTransitCfg.stationAcronyms) && initTransitCfg.stationAcronyms) || [];
      const formatStName = (raw) => {
        let out = String(raw || "")
          .toLowerCase()
          .replace(/\b\w/g, (c) => c.toUpperCase());
        stationAcronyms.forEach((acr) => {
          const clean = String(acr || "").trim();
          if (!clean) return;
          out = out.replace(new RegExp(`\\b${clean.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "gi"), clean.toUpperCase());
        });
        return out;
      };
      const boxes = getRenderedSectorBoxesForShields(cityMeta);
      const stMap = new Map();
      const corridorKeys = Object.keys(corridors);
      state.railLineCount = corridorKeys.length;
      corridorKeys.forEach((lineKey) => {
        const lineUp = String(lineKey).toUpperCase();
        const lineColor = lineColorMap[lineUp] || "#38bdf8";
        const corr = corridors[lineKey];
        const stList = (corr && Array.isArray(corr.stations)) ? corr.stations : [];
        stList.forEach((st, idx) => {
          if (!st || typeof st.lat !== "number" || typeof st.lon !== "number" || !st.name) return;
          const key = normalizeMatchName(st.name);
          if (!key) return;
          const isTerm = idx === 0 || idx === stList.length - 1;
          let rec = stMap.get(key);
          if (!rec) {
            const proj = state.geoProjector.projectLatLon(st.lat, st.lon, { zAboveMeanM: 0 });
            if (!proj) return;
            const inRendered = boxes.some((b) => proj.px >= b[0] && proj.px <= b[2] && proj.py >= b[1] && proj.py <= b[3]);
            if (!inRendered) return;
            const fullName = formatStName(st.name);
            const shortName = fullName.replace(/\s+Station$/i, "").trim() || fullName;
            const slug = key.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
            rec = {
              id: `station-${slug}`,
              name: fullName,
              shortName,
              lat: st.lat,
              lon: st.lon,
              px: proj.px,
              py: proj.py,
              underground: Boolean(st.underground),
              lines: [],
              lineColors: [],
              lineColorMap,
              aliases: [],
              matchKeys: [key],
              isTerminal: isTerm,
              curatedDescription: ""
            };
            stMap.set(key, rec);
          } else {
            if (st.underground) rec.underground = true;
            if (isTerm) rec.isTerminal = true;
          }
          if (!rec.lines.includes(lineUp)) {
            rec.lines.push(lineUp);
            rec.lineColors.push(lineColor);
          }
          if (Array.isArray(st.aliases)) {
            st.aliases.forEach((a) => {
              const aTrim = String(a || "").trim();
              const aKey = normalizeMatchName(aTrim);
              if (aTrim && !rec.aliases.includes(aTrim)) rec.aliases.push(aTrim);
              if (aKey && !rec.matchKeys.includes(aKey)) rec.matchKeys.push(aKey);
            });
          }
        });
      });

      const agencyWord = (initTransitCfg && initTransitCfg.agency ? String(initTransitCfg.agency) : "").toLowerCase();
      const stationArr = [...stMap.values()];
      stationArr.forEach((st) => {
        for (let i = 0; i < state.places.length; i++) {
          const p = state.places[i];
          if (!p || p.category === "park") continue;
          const pNameLow = String(p.name || "").toLowerCase();
          const looksTransit =
            pNameLow.includes("station") ||
            pNameLow.includes(" hub") ||
            (agencyWord && pNameLow.includes(agencyWord));
          if (!looksTransit) continue;
          const dist = Math.hypot((p.px || 0) - st.px, (p.py || 0) - st.py);
          const pNorm = normalizeMatchName(pNameLow.replace(agencyWord, "").replace(/\bhub\b/g, ""));
          const exactAlias = st.matchKeys.some(
            (mk) => mk.length >= 4 && pNorm.length >= 4 && (pNorm === mk || pNorm.includes(mk) || mk.includes(pNorm))
          );
          if (dist <= 90 || (exactAlias && dist <= 700)) {
            state.stationSuppressedPlaceIds.add(p.id);
            if (!st.curatedDescription && p.description) {
              st.curatedDescription = p.description;
            }
          }
        }
      });
      computeStationAngles(stationArr, routesData, state.geoProjector);
      state.railStations = stationArr;
    }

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
        }))
        .sort((a, b) => {
          const ia = IMPORTANT_BUILDING_CLASSES.has(a.class) ? 1 : 0;
          const ib = IMPORTANT_BUILDING_CLASSES.has(b.class) ? 1 : 0;
          if (ib !== ia) return ib - ia;
          return (Number(b.height_m) || 0) - (Number(a.height_m) || 0);
        });
      state.majorRoads = (placesData.major_roads || []).filter((r) => isValidName(r.name));
      state.buildingsTotal = state.buildings.length;
      state.majorRoadsTotal = state.majorRoads.length;
    }

    const availableStyles = Array.isArray(stylesData && stylesData.styles) ? stylesData.styles : [];
    if (!availableStyles.length) {
      state.isSwitchingCity = false;
      throw new Error("No map styles configured in styles.json");
    }
    const validStyles = new Set(availableStyles.map((s) => s.id));
    state.activeStyleId =
      opts.styleId && validStyles.has(opts.styleId)
        ? opts.styleId
        : stylesData.defaultStyle || availableStyles[0].id;

    dom.cityTitleLabel.textContent = cityMeta.title || state.activeCity.title;
    dom.aboutTitle.textContent = cityMeta.title || state.activeCity.title;
    if (dom.aboutBody && state.activeCity.aboutDescription) {
      dom.aboutBody.textContent = state.activeCity.aboutDescription;
    }
    if (dom.aboutLiveFeeds) {
      const liveFeedsText =
        state.activeCity.liveFeedsLabel ||
        (state.activeCity.transit && state.activeCity.transit.enabled !== false && state.activeCity.transit.feedLabel
          ? `${state.activeCity.transit.feedLabel} · NOAA / NWS Weather`
          : "NOAA / NWS Weather");
      dom.aboutLiveFeeds.textContent = liveFeedsText;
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
    if (dom.buildingLabelsCount) {
      dom.buildingLabelsCount.textContent =
        state.buildingsTotal > 0 ? "Towers & civic buildings at z7–z9" : "Not available for this city";
    }
    if (dom.toggleRailStations) {
      if (state.railStations.length > 0) {
        state.showRailStations = dom.toggleRailStations.checked;
        if (dom.railStationsCount) {
          dom.railStationsCount.textContent = `${state.railStations.length} stations across ${state.railLineCount} ${state.railLineCount === 1 ? "line" : "lines"}`;
        }
      } else {
        state.showRailStations = false;
        dom.toggleRailStations.checked = false;
        dom.toggleRailStations.disabled = true;
        if (dom.railStationsCount) {
          dom.railStationsCount.textContent = "Not available for this city";
        }
      }
    }
    dom.attributionBar.textContent = cityMeta.attribution || "Overture Maps · USGS 3DEP";
    dom.aboutTileStats.textContent = `${cityMeta.canvas_px} × ${cityMeta.canvas_px} px (z${cityMeta.min_zoom}–z${cityMeta.max_zoom})`;
    if (cityMeta.camera_orientation) {
      dom.compassCopy.textContent = `${cityMeta.camera_orientation}. North points up-left (45°).`;
    }
    dom.minimapImg.alt = `${state.activeCity.name} overview minimap`;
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

    const startCenter = opts.at
      ? [
          Math.max(0, Math.min(canvasPx, opts.at.px)),
          Math.max(0, Math.min(canvasPx, opts.at.py))
        ]
      : state.activeCity.defaultCenterPx || getCanvasCenterPx();
    const rbSpan = Math.max(rb[2] - rb[0], rb[3] - rb[1]);
    const autoStartZoom = Math.max(
      initialMinZoom,
      Math.min(maxZ, maxZ - Math.max(1, Math.round(Math.log2(Math.max(1, rbSpan / 2048))) - 1))
    );
    const startZoom = opts.at
      ? Math.max(initialMinZoom, Math.min(maxZ, opts.at.z))
      : (typeof state.activeCity.defaultZoom === "number"
          ? Math.max(initialMinZoom, state.activeCity.defaultZoom)
          : autoStartZoom);

    map.setView(pxToLatLng(startCenter[0], startCenter[1]), startZoom);
    map.on("resize", () => {
      if (loadSeq !== state.cityLoadSeq || state.map !== map) return;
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
      ? createSharedMotionAssets(assetsBase, cityMeta, { versionedAssets, signal })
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
    state.showBuildingLabels = dom.toggleBuildingLabels ? dom.toggleBuildingLabels.checked : true;
    state.buildingsController.setShowLabels(state.showBuildingLabels);
    state.showAllBuildings = dom.toggleBuildings ? dom.toggleBuildings.checked : false;
    state.buildingsController.setShowDots(state.showAllBuildings);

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
          if (loadSeq !== state.cityLoadSeq) return;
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
          if (loadSeq !== state.cityLoadSeq) return;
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
        tileBaseUrl: base,
        cityId: state.activeCity.id,
        transitConfig: transitCfg,
        transitStatic: transitStaticData,
        sharedAssets,
        enabled: state.showTransit,
        onUpdate(stats) {
          if (loadSeq !== state.cityLoadSeq || !dom.transitCount) return;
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
        onArrivals() {
          if (loadSeq !== state.cityLoadSeq) return;
          refreshSelectedStationCard();
        },
        onSelect(item) {
          if (loadSeq !== state.cityLoadSeq) return;
          closeAllPopovers(null);
          selectItem(item, { pan: false });
        },
        onUnavailable() {
          if (loadSeq !== state.cityLoadSeq) return;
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
      state.showAircraft = Boolean(dom.toggleAircraft.checked);
      if (!state.showAircraft && dom.aircraftCount) {
        dom.aircraftCount.textContent = "ADS-B flights & ground shadows";
      }
      state.aircraftController = window.MiniCitiesAircraft.create({
        map,
        cityMeta,
        projector: state.geoProjector,
        cityId: state.activeCity.id,
        groundMslM: typeof state.activeCity.groundMslM === "number" ? state.activeCity.groundMslM : undefined,
        radiusNm: 15,
        enabled: state.showAircraft,
        onUpdate(stats) {
          if (loadSeq !== state.cityLoadSeq || !dom.aircraftCount || !state.showAircraft) return;
          if (stats.unavailable && stats.metroCount === 0) {
            dom.aircraftCount.textContent = "Live ADS-B unavailable right now";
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
          if (loadSeq !== state.cityLoadSeq) return;
          closeAllPopovers(null);
          selectItem(item, { pan: false });
        },
        onUnavailable() {
          if (loadSeq !== state.cityLoadSeq) return;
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
        initialTimeMode: state.lastAtmosphere.timeMode || "day",
        initialWeatherMode: state.lastAtmosphere.weatherMode || "clear",
        onUpdate(wState) {
          if (loadSeq !== state.cityLoadSeq) return;
          if (state.ambientController && typeof state.ambientController.setAtmosphere === "function") {
            state.ambientController.setAtmosphere(wState);
          }
          document.querySelectorAll("#panel-style .seg-tab[data-time]").forEach((t) => {
            t.classList.toggle("active", t.getAttribute("data-time") === wState.timeMode);
          });
          document.querySelectorAll("#panel-style .seg-tab[data-weather]").forEach((t) => {
            t.classList.toggle("active", !wState.previewCategory && t.getAttribute("data-weather") === wState.weatherMode);
          });
          document.querySelectorAll("#panel-style .seg-tab[data-weather-preview]").forEach((t) => {
            t.classList.toggle("active", Boolean(wState.previewCategory) && t.getAttribute("data-weather-preview") === wState.previewCategory);
          });
          const live = wState.live;
          const phaseLabel =
            wState.resolvedPhase === "night"
              ? "Night"
              : wState.resolvedPhase === "dusk"
              ? "Dusk"
              : "Day";
          const activeCat = wState.previewCategory || (live && live.category) || "clear";
          const icon =
            wState.resolvedPhase === "night" && activeCat === "clear"
              ? "🌙"
              : wState.resolvedPhase === "dusk" && activeCat === "clear"
              ? "🌇"
              : weatherIcon[activeCat] || "☀";
          const condLabel = wState.previewCategory
            ? `${wState.previewCategory.replace("_", " ")} (preview)`
            : live && live.condition
            ? live.condition
            : "Clear";
          const tempStr = live && typeof live.temp_f === "number" ? `${Math.round(live.temp_f)}°F` : "";
          const windStr = live && typeof live.wind_mph === "number" ? `${Math.round(live.wind_mph)} mph` : "";

          const fullSummaryParts = live
            ? [live.station || "NWS", tempStr, condLabel]
            : [phaseLabel, condLabel];
          if (windStr) fullSummaryParts.push(`Wind ${windStr}`);
          const fullSummary = fullSummaryParts.filter(Boolean).join(" · ");
          if (dom.weatherSummary) {
            dom.weatherSummary.textContent = fullSummary;
          }
          if (dom.weatherPill && dom.weatherPillText) {
            let pillCond = condLabel;
            if (window.innerWidth <= 640) {
              pillCond = String(condLabel)
                .replace(/\s*\(preview\)/i, "*")
                .split(/\s*(?:\/|\band\b)\s*/i)[0]
                .trim();
              if (pillCond.length > 18) {
                pillCond = `${pillCond.slice(0, 17).trimEnd()}…`;
              }
            }
            const pillParts = tempStr
              ? [`${icon} ${tempStr}`.trim(), pillCond]
              : [`${icon} ${phaseLabel}`, pillCond];
            dom.weatherPillText.textContent = pillParts.filter(Boolean).join(" · ");
            dom.weatherPill.title = fullSummary;
            dom.weatherPill.hidden = false;
          }
        }
      });
    }

    if (window.MiniCitiesAmbient && typeof window.MiniCitiesAmbient.create === "function") {
      state.ambientController = window.MiniCitiesAmbient.create({
        map,
        cityMeta,
        assetsBase,
        versionedAssets,
        enabled: state.showAmbient,
        initialAtmosphere: state.weatherController && typeof state.weatherController.getState === "function"
          ? state.weatherController.getState()
          : null,
        onUpdate(st) {
          if (loadSeq !== state.cityLoadSeq || !dom.ambientCount) return;
          if (!st.available) {
            state.showAmbient = false;
            if (dom.toggleAmbient) {
              dom.toggleAmbient.checked = false;
              dom.toggleAmbient.disabled = true;
            }
            dom.ambientCount.textContent = "Not available for this city";
          } else if (st.reducedMotion) {
            dom.ambientCount.textContent = "Paused (reduced motion)";
          } else {
            dom.ambientCount.textContent = "Ghosts, ducks, kites & trail life";
          }
        }
      });
    }

    map.on("click", () => closeAllPopovers(null));
    map.on("zoomend", () => {
      if (loadSeq !== state.cityLoadSeq || state.map !== map) return;
      updateZoomReadout();
      updateMapLabelLayout();
      updateMinimapViewport();
      const vp = getViewportPixelBounds();
      if (vp && state.sharedMotion) state.sharedMotion.updateViewport(vp[0], vp[1], vp[2], vp[3], map.getZoom());
      if (state.placesSharded) syncPlaceShardsForViewport();
      scheduleUrlSync();
    });
    map.on("moveend", () => {
      if (loadSeq !== state.cityLoadSeq || state.map !== map) return;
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
    updateMapLabelLayout();
    updateMinimapViewport();

    state.isSwitchingCity = false;
    if (opts.pushHistory) {
      const nextUrl = new URL(window.location.href);
      nextUrl.pathname = `/${encodeURIComponent(state.activeCity.id)}`;
      nextUrl.searchParams.delete("city");
      nextUrl.searchParams.delete("at");
      nextUrl.searchParams.delete("style");
      nextUrl.hash = "";
      try {
        window.history.pushState({ cityId: state.activeCity.id }, "", nextUrl.toString());
      } catch (_) {}
      syncUrlState();
    } else if (opts.replaceHistory) {
      syncUrlState();
    }

    if (opts.hashId) {
      const resolved = resolveInitialHash(opts.hashId, !opts.at);
      if (!resolved && state.placesSharded) {
        state.pendingHashId = opts.hashId;
        state.pendingHashPan = !opts.at;
        ensureGlobalSearchIndex().then((loaded) => {
          if (loadSeq !== state.cityLoadSeq) return;
          if (loaded && state.pendingHashId) {
            const hid = state.pendingHashId;
            const pan = state.pendingHashPan;
            if (resolveInitialHash(hid, pan)) {
              state.pendingHashId = null;
            }
          }
        });
      }
    }
    return true;
  }

  function renderAboutUpdates() {
    if (!dom.aboutUpdates || !dom.aboutUpdatesList) return;
    const list = state.citiesConfig && Array.isArray(state.citiesConfig.recentUpdates)
      ? state.citiesConfig.recentUpdates
      : [];
    while (dom.aboutUpdatesList.firstChild) {
      dom.aboutUpdatesList.removeChild(dom.aboutUpdatesList.firstChild);
    }
    if (!list.length) {
      dom.aboutUpdates.hidden = true;
      return;
    }
    list.forEach((entry) => {
      if (!entry || !entry.title) return;
      const li = document.createElement("li");
      li.className = "about-update-item";
      const top = document.createElement("div");
      top.className = "about-update-top";
      const title = document.createElement("span");
      title.className = "about-update-title";
      title.textContent = String(entry.title);
      const dt = document.createElement("span");
      dt.className = "about-update-date";
      dt.textContent = String(entry.date || "");
      top.appendChild(title);
      top.appendChild(dt);
      const p = document.createElement("p");
      p.className = "about-update-summary";
      p.textContent = String(entry.summary || "");
      li.appendChild(top);
      li.appendChild(p);
      dom.aboutUpdatesList.appendChild(li);
    });
    dom.aboutUpdates.hidden = false;
  }

  async function init() {
    applyTheme(safeStorageGet("minicities_theme", "dark"));
    const initialUrl = parseInitialUrlState();

    state.citiesConfig = await fetchJson("/cities.json");
    renderAboutUpdates();
    registerAppApi();

    const allCities = Array.isArray(state.citiesConfig && state.citiesConfig.cities)
      ? state.citiesConfig.cities
      : [];
    const readyCities = allCities.filter((c) => c && c.status === "ready");
    const requestedMeta = initialUrl.cityId
      ? allCities.find((c) => c && c.id === initialUrl.cityId) || null
      : null;
    const initialCity =
      readyCities.find((c) => c.id === initialUrl.cityId) ||
      readyCities.find((c) => c.id === state.citiesConfig.defaultCity) ||
      readyCities[0];
    if (!initialCity) {
      throw new Error("No ready cities configured in cities.json");
    }

    const fellBackFromComingSoon = Boolean(requestedMeta && requestedMeta.status !== "ready");
    await loadCity(initialCity.id, {
      at: fellBackFromComingSoon ? null : initialUrl.at,
      styleId: fellBackFromComingSoon ? null : initialUrl.styleId,
      hashId: fellBackFromComingSoon ? null : initialUrl.hashId,
      replaceHistory: fellBackFromComingSoon || Boolean(new URLSearchParams(window.location.search).get("city"))
    });
    if (fellBackFromComingSoon) {
      showToast(`${requestedMeta.name} is coming soon — showing ${initialCity.name}`);
    }
  }

  init().catch((err) => {
    console.error(err);
    dom.statusText.textContent = `Error loading map: ${err.message}`;
  });
})();
