(function () {
  "use strict";

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0;
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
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

  async function fetchJson(url) {
    const res = await fetch(url, { cache: "no-cache" });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} loading ${url}`);
    }
    return res.json();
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

  function sampleLane(lane, dist, out) {
    const pts = lane.pts;
    const n = pts.length;
    if (dist <= 0) {
      const p = pts[0];
      out[0] = p[0];
      out[1] = p[1];
      out[2] = p[2];
      out[3] = p[3];
      return out;
    }
    if (dist >= lane.length_m) {
      const p = pts[n - 1];
      out[0] = p[0];
      out[1] = p[1];
      out[2] = p[2];
      out[3] = p[3];
      return out;
    }
    let lo = 0;
    let hi = n - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (pts[mid][4] <= dist) {
        lo = mid;
      } else {
        hi = mid;
      }
    }
    const a = pts[lo];
    const b = pts[hi];
    const segLen = b[4] - a[4];
    const t = segLen > 1e-4 ? (dist - a[4]) / segLen : 0;
    const px = a[0] + (b[0] - a[0]) * t;
    const py = a[1] + (b[1] - a[1]) * t;
    const camD = a[2] + (b[2] - a[2]) * t;

    // Shortest angular interpolation on [0, 2pi)
    let da = b[3] - a[3];
    if (da > Math.PI) da -= Math.PI * 2;
    if (da < -Math.PI) da += Math.PI * 2;
    const ang = a[3] + da * t;
    out[0] = px;
    out[1] = py;
    out[2] = camD;
    out[3] = ang;
    return out;
  }

  function compareDrawDesc(a, b) {
    return b.camD - a.camD;
  }

  function laneTierSpeed(kind) {
    if (kind === "motorway") return 24.0;
    if (kind === "tram") return 11.5;
    return 16.0;
  }

  function buildFleet(lanes, types, maxTotalVehicles) {
    const rng = mulberry32(20261213);
    const typeById = new Map(types.map((t) => [t.id, t]));
    const carTypes = types.filter((t) => t.kind === "car");
    const busType = typeById.get("bus") || carTypes[0];
    const tramType = typeById.get("streetcar") || busType || carTypes[0];

    const carPaletteWeights = [0, 0, 1, 2, 2, 3, 4, 4, 5, 5];

    const byKind = { motorway: [], arterial: [], local: [], tram: [] };
    for (let li = 0; li < lanes.length; li++) {
      const lane = lanes[li];
      const L = lane.length_m;
      if (L < 30 || !lane.pts || lane.pts.length < 2) continue;

      if (lane.kind === "tram") {
        const count = 3;
        for (let i = 0; i < count; i++) {
          const dist = ((i + 0.15 + rng() * 0.25) / count) * L;
          byKind.tram.push({
            laneIdx: li,
            type: tramType,
            dist: dist % L,
            speed: lane.speed_mps * 1.55
          });
        }
        continue;
      }

      const kind = lane.kind === "motorway" || lane.kind === "local" ? lane.kind : "arterial";
      const spacing = kind === "motorway" ? 70 : kind === "arterial" ? 75 : 95;
      const minLen = kind === "motorway" ? 35 : kind === "arterial" ? 40 : 35;
      const count = L >= minLen ? Math.max(1, Math.floor(L / spacing)) : 0;

      for (let i = 0; i < count; i++) {
        const slot = (i + 0.15 + rng() * 0.7) / count;
        const wIdx = carPaletteWeights[Math.floor(rng() * carPaletteWeights.length)] % carTypes.length;
        const spType = carTypes[wIdx];
        const speedFactor =
          kind === "motorway"
            ? 1.55 + rng() * 0.3
            : kind === "arterial"
            ? 1.65 + rng() * 0.4
            : 1.45 + rng() * 0.35;
        byKind[kind].push({
          laneIdx: li,
          type: spType,
          dist: (slot * L) % L,
          speed: lane.speed_mps * speedFactor
        });
      }
    }

    const totalRaw =
      byKind.tram.length + byKind.motorway.length + byKind.arterial.length + byKind.local.length;
    if (totalRaw <= maxTotalVehicles) {
      return [...byKind.tram, ...byKind.motorway, ...byKind.arterial, ...byKind.local];
    }

    // Keep all trams, then thin each road tier proportionally so local streets stay populated.
    const kept = [...byKind.tram];
    const roadRaw = byKind.motorway.length + byKind.arterial.length + byKind.local.length;
    const roadBudget = Math.max(0, maxTotalVehicles - byKind.tram.length);
    for (const tier of [byKind.motorway, byKind.arterial, byKind.local]) {
      if (!tier.length || roadRaw === 0) continue;
      const tierKeep = Math.min(tier.length, Math.max(1, Math.round((tier.length / roadRaw) * roadBudget)));
      const step = tier.length / tierKeep;
      for (let i = 0; i < tierKeep && kept.length < maxTotalVehicles; i++) {
        kept.push(tier[Math.min(tier.length - 1, Math.floor(i * step))]);
      }
    }
    return kept;
  }

  function create(options) {
    const {
      map,
      cityMeta,
      baseUrl,
      sharedAssets = null,
      enabled = true,
      maxVehicles = 1400,
      minZoom,
      onReady,
      onUnavailable
    } = options;

    const minTrafficZoom =
      typeof minZoom === "number" && Number.isFinite(minZoom)
        ? minZoom
        : Math.max(Number(cityMeta && cityMeta.min_zoom) || 0, (Number(cityMeta && cityMeta.max_zoom) || 0) - 4);

    function isZoomSufficient() {
      return !map || map.getZoom() >= minTrafficZoom;
    }

    const renderBounds =
      Array.isArray(cityMeta && cityMeta.rendered_bounds_px) && cityMeta.rendered_bounds_px.length === 4
        ? cityMeta.rendered_bounds_px
        : null;

    let destroyed = false;
    let isEnabled = Boolean(enabled);
    const reducedMotionQuery = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)");
    if (reducedMotionQuery && reducedMotionQuery.matches) {
      isEnabled = false;
    }

    let isZooming = false;
    let rafId = 0;
    let lastTs = 0;
    let frameCount = 0;
    let visibleLastFrame = 0;

    let trafficData = null;
    let spriteMeta = null;
    let spriteSheet = null;
    let depthArray = null;
    let vehicles = [];
    let entryLanes = { motorway: [], surface: [], all: [] };
    const turnRng = mulberry32(99173);

    const sampleCenter = new Float64Array(4);
    const sampleBack = new Float64Array(4);
    const sampleFront = new Float64Array(4);
    let laneBuckets = [];
    const touchedLanes = [];
    let drawPool = [];
    const drawList = [];

    const pane = map.getPane("trafficPane") || map.createPane("trafficPane");
    pane.style.zIndex = "360";
    pane.style.pointerEvents = "none";

    const canvas = document.createElement("canvas");
    canvas.className = "tw-traffic-canvas";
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

    let sectoredMode = false;
    let sectorFleets = new Map();
    let unsubscribeSectors = null;

    function sampleDepth(px, py) {
      if (sectoredMode && sharedAssets && typeof sharedAssets.sampleDepth === "function") {
        const d = sharedAssets.sampleDepth(px, py);
        return d === null || d === undefined ? Infinity : d;
      }
      const dRes = trafficData.depth_res;
      const scale = dRes / trafficData.canvas_px;
      const ix = Math.min(dRes - 1, Math.max(0, Math.round(px * scale)));
      const iy = Math.min(dRes - 1, Math.max(0, Math.round(py * scale)));
      return depthArray[iy * dRes + ix];
    }

    function getStats() {
      return {
        vehicleCount: vehicles.length,
        laneCount: trafficData ? trafficData.lanes.length : 0,
        sectorCount: sectoredMode ? sectorFleets.size : (trafficData ? 1 : 0),
        zoomGated: !isZoomSufficient(),
        minZoom: minTrafficZoom,
        visibleLastFrame,
        frameCount,
        enabled: isEnabled
      };
    }

    function drawFrame(dtSec) {
      if (!trafficData || !depthArray || !spriteSheet || !spriteMeta) return;

      if (layoutDirty) {
        syncCanvasLayout();
        layoutDirty = false;
      }
      clearCanvas();
      if (!isEnabled || isZooming || !isZoomSufficient()) {
        visibleLastFrame = 0;
        return;
      }

      const maxZ = cityMeta.max_zoom;
      const z = map.getZoom();
      const scaleZ = Math.pow(2, z - maxZ);
      const originPt = map.latLngToContainerPoint(map.unproject([0, 0], maxZ));

      const baseDraw =
        spriteMeta.ortho_scale_m *
        (trafficData.canvas_px / trafficData.world_span_m) *
        scaleZ;
      const zOff = maxZ - z;
      const zoomBoost = zOff >= 3 ? 1.65 : zOff >= 2 ? 1.45 : 1.32;
      const drawPx = Math.max(10, baseDraw * zoomBoost);
      const halfDraw = drawPx * 0.5;
      const cullMargin = Math.max(48, drawPx);

      const lanes = trafficData.lanes;
      const dBias = trafficData.depth_bias_m;
      const cols = spriteMeta.cols;
      const cellPx = spriteMeta.cell_px;
      const angleStep = spriteMeta.angle_step_rad || (Math.PI * 2) / cols;

      if (dtSec > 0) {
        for (let i = 0; i < vehicles.length; i++) {
          const v = vehicles[i];
          let lane = lanes[v.laneIdx];
          v.dist += laneTierSpeed(lane.kind) * dtSec;

          let hops = 0;
          while (v.dist >= lane.length_m && hops < 6) {
            const excess = v.dist - lane.length_m;
            const nextList = lane.next;
            if (nextList && nextList.length > 0) {
              let chosen;
              if (nextList.length === 1) {
                chosen = nextList[0];
              } else if (nextList[0][2] >= 0.75) {
                chosen =
                  turnRng() < 0.68
                    ? nextList[0]
                    : nextList[1 + Math.floor(turnRng() * (nextList.length - 1))];
              } else {
                chosen = nextList[Math.floor(turnRng() * nextList.length)];
              }
              v.laneIdx = chosen[0];
              lane = lanes[v.laneIdx];
              v.dist = Math.min(Math.max(0, lane.length_m - 0.1), chosen[1] + excess);
              hops++;
            } else {
              const bucket =
                lane.kind === "motorway" && entryLanes.motorway.length
                  ? entryLanes.motorway
                  : entryLanes.surface.length
                  ? entryLanes.surface
                  : entryLanes.all;
              if (bucket.length > 0) {
                v.laneIdx = bucket[Math.floor(turnRng() * bucket.length)];
                lane = lanes[v.laneIdx];
              }
              v.dist = 0;
              break;
            }
          }
          const L = lane.length_m;
          if (v.dist >= L) {
            v.dist = v.dist % L;
          }
        }

        // Same-lane minimum-headway guard so merging vehicles never overtake or clip through each other.
        for (let i = 0; i < vehicles.length; i++) {
          const v = vehicles[i];
          const b = laneBuckets[v.laneIdx];
          if (b.length === 0) {
            touchedLanes.push(v.laneIdx);
          }
          b.push(v);
        }
        for (let ti = 0; ti < touchedLanes.length; ti++) {
          const arr = laneBuckets[touchedLanes[ti]];
          if (arr.length >= 2) {
            for (let k = 1; k < arr.length; k++) {
              const cur = arr[k];
              let j = k - 1;
              while (j >= 0 && arr[j].dist < cur.dist) {
                arr[j + 1] = arr[j];
                j--;
              }
              arr[j + 1] = cur;
            }
            for (let k = 1; k < arr.length; k++) {
              const lead = arr[k - 1];
              const trail = arr[k];
              const minGap =
                lead.type && (lead.type.kind === "bus" || lead.type.kind === "streetcar")
                  ? 22.0
                  : 15.0;
              const maxTrailDist = lead.dist - minGap;
              if (trail.dist > maxTrailDist) {
                trail.dist = Math.max(0, maxTrailDist);
              }
            }
          }
          arr.length = 0;
        }
        touchedLanes.length = 0;
      }

      drawList.length = 0;
      let drawCount = 0;
      for (let i = 0; i < vehicles.length; i++) {
        const v = vehicles[i];
        const lane = lanes[v.laneIdx];
        const L = lane.length_m;

        sampleLane(lane, v.dist, sampleCenter);
        if (
          renderBounds &&
          (sampleCenter[0] < renderBounds[0] ||
            sampleCenter[0] > renderBounds[2] ||
            sampleCenter[1] < renderBounds[1] ||
            sampleCenter[1] > renderBounds[3])
        ) {
          continue;
        }
        const sx = originPt.x + sampleCenter[0] * scaleZ;
        const sy = originPt.y + sampleCenter[1] * scaleZ;
        if (
          sx < -cullMargin ||
          sx > viewW + cullMargin ||
          sy < -cullMargin ||
          sy > viewH + cullMargin
        ) {
          continue;
        }

        // Only fade gently at the outer diorama border; interior vehicles stay 100% solid until occluded behind buildings.
        let perimFade = 1.0;
        if (lane.start_perimeter && v.dist < 25.0) {
          perimFade = Math.min(perimFade, v.dist / 25.0);
        }
        if (lane.end_perimeter && L - v.dist < 25.0) {
          perimFade = Math.min(perimFade, (L - v.dist) / 25.0);
        }
        if (perimFade <= 0.02) continue;

        const probeHalf = Math.max(1.2, (v.type.length_m || 4.2) * 0.45 * 0.5);
        const dBack = Math.max(0, v.dist - probeHalf);
        const dFront = Math.min(L, v.dist + probeHalf);
        sampleLane(lane, dBack, sampleBack);
        sampleLane(lane, dFront, sampleFront);

        let visCount = 0;
        if (sampleBack[2] <= sampleDepth(sampleBack[0], sampleBack[1]) + dBias) visCount++;
        if (sampleCenter[2] <= sampleDepth(sampleCenter[0], sampleCenter[1]) + dBias) visCount++;
        if (sampleFront[2] <= sampleDepth(sampleFront[0], sampleFront[1]) + dBias) visCount++;

        if (visCount === 0) continue;
        const occAlpha = visCount === 3 ? 1.0 : visCount === 2 ? 0.72 : 0.35;
        const alpha = occAlpha * perimFade;

        const normAng = ((sampleCenter[3] % (Math.PI * 2)) + Math.PI * 2) % (Math.PI * 2);
        const col = ((Math.round(normAng / angleStep) % cols) + cols) % cols;

        const item = drawPool[drawCount++];
        item.sx = sx;
        item.sy = sy;
        item.camD = sampleCenter[2];
        item.row = v.type.row;
        item.col = col;
        item.alpha = alpha;
        drawList.push(item);
      }

      drawList.sort(compareDrawDesc);

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.imageSmoothingEnabled = true;
      for (let i = 0; i < drawList.length; i++) {
        const d = drawList[i];
        ctx.globalAlpha = d.alpha;
        ctx.drawImage(
          spriteSheet,
          d.col * cellPx,
          d.row * cellPx,
          cellPx,
          cellPx,
          d.sx - halfDraw,
          d.sy - halfDraw,
          drawPx,
          drawPx
        );
      }
      ctx.globalAlpha = 1.0;

      visibleLastFrame = drawCount;
      frameCount++;
    }

    function shouldAnimate() {
      if (destroyed || !isEnabled || isZooming || !isZoomSufficient() || document.hidden || !spriteSheet || !spriteMeta) {
        return false;
      }
      if (sectoredMode) {
        return sectorFleets.size > 0;
      }
      return Boolean(trafficData && depthArray);
    }

    function stopLoop() {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }

    function startLoop() {
      if (!rafId && shouldAnimate()) {
        lastTs = performance.now();
        rafId = window.requestAnimationFrame(tick);
      }
    }

    function tick(now) {
      rafId = 0;
      if (!shouldAnimate()) {
        lastTs = now;
        return;
      }
      const dtSec = lastTs > 0 ? Math.min(0.1, Math.max(0.0, (now - lastTs) / 1000.0)) : 0.016;
      lastTs = now;
      drawFrame(dtSec);
      if (shouldAnimate()) {
        rafId = window.requestAnimationFrame(tick);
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
      lastTs = performance.now();
      if (isEnabled && isZoomSufficient()) {
        drawFrame(0);
        startLoop();
      } else {
        stopLoop();
        clearCanvas();
        visibleLastFrame = 0;
      }
      if (typeof onReady === "function" && spriteMeta) {
        onReady(getStats());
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
      } else {
        lastTs = performance.now();
        startLoop();
      }
    }

    map.on("zoomstart", onZoomStart);
    map.on("zoomend", onZoomEnd);
    map.on("move", onMoveOrResize);
    map.on("viewreset", onMoveOrResize);
    map.on("resize", onMoveOrResize);
    document.addEventListener("visibilitychange", onVisibilityChange);

    if (window.MiniCitiesGeo && typeof window.MiniCitiesGeo.isDebugEnabled === "function" && window.MiniCitiesGeo.isDebugEnabled()) {
      window.__miniCitiesTrafficStats = getStats;
    }

    const v = encodeURIComponent(
      window.MiniCitiesGeo && typeof window.MiniCitiesGeo.getAssetVersion === "function"
        ? window.MiniCitiesGeo.getAssetVersion()
        : "0"
    );
    const tv = encodeURIComponent((cityMeta && cityMeta.tiles_version) || v);

    function syncSectoredFleets() {
      if (!sectoredMode || !sharedAssets || !spriteMeta) return;
      const active = sharedAssets.getLoadedSectors();
      const activeIds = new Set();
      let changed = false;
      for (const entry of active) {
        activeIds.add(entry.id);
        if (!sectorFleets.has(entry.id)) changed = true;
      }
      if (!changed) {
        for (const sid of sectorFleets.keys()) {
          if (!activeIds.has(sid)) {
            changed = true;
            break;
          }
        }
      }
      if (!changed) return;

      // Return live vehicles in surviving sectors back to sector-local lane indices before rebuilding.
      const prevRanges = [];
      sectorFleets.forEach((f) => {
        if (f.laneOffset >= 0 && f.lanes.length > 0) {
          prevRanges.push({ f, start: f.laneOffset, end: f.laneOffset + f.lanes.length });
        }
      });
      const liveBySector = new Map();
      for (let i = 0; i < vehicles.length; i++) {
        const vObj = vehicles[i];
        let owner = null;
        for (let r = 0; r < prevRanges.length; r++) {
          const rng = prevRanges[r];
          if (vObj.laneIdx >= rng.start && vObj.laneIdx < rng.end) {
            owner = rng;
            break;
          }
        }
        if (!owner || !activeIds.has(owner.f.id)) continue;
        vObj.laneIdx = Math.max(0, Math.min(owner.f.lanes.length - 1, vObj.laneIdx - owner.start));
        let bucket = liveBySector.get(owner.f.id);
        if (!bucket) {
          bucket = [];
          liveBySector.set(owner.f.id, bucket);
        }
        bucket.push(vObj);
      }

      for (const entry of active) {
        if (sectorFleets.has(entry.id)) continue;
        const tData = entry.trafficData;
        const lanesArr = tData.lanes || [];
        const eLanes = { motorway: [], surface: [], all: [] };
        for (let li = 0; li < lanesArr.length; li++) {
          const ln = lanesArr[li];
          if (!ln.start_hidden || ln.kind === "tram") continue;
          eLanes.all.push(li);
          if (ln.kind === "motorway") eLanes.motorway.push(li);
          else eLanes.surface.push(li);
        }
        const fVehicles = buildFleet(lanesArr, spriteMeta.types || [], maxVehicles);
        sectorFleets.set(entry.id, {
          id: entry.id,
          trafficData: tData,
          lanes: lanesArr,
          entryLanes: eLanes,
          vehicles: fVehicles,
          reserve: [],
          laneOffset: -1,
          everMerged: false
        });
      }
      for (const sid of [...sectorFleets.keys()]) {
        if (!activeIds.has(sid)) {
          sectorFleets.delete(sid);
        }
      }

      // Merge loaded sectors with a global vehicle budget while preserving live positions.
      const globalBudget = Math.max(1, maxVehicles);
      let totalRawVehicles = 0;
      sectorFleets.forEach((f) => {
        if (!f.everMerged) {
          totalRawVehicles += f.vehicles ? f.vehicles.length : 0;
        } else {
          const live = liveBySector.get(f.id);
          totalRawVehicles += (live ? live.length : 0) + f.reserve.length;
        }
      });
      const scaleRatio = totalRawVehicles > globalBudget ? globalBudget / totalRawVehicles : 1.0;

      const mergedLanes = [];
      const mergedVehicles = [];
      const mergedEntries = { motorway: [], surface: [], all: [] };
      let firstMeta = null;
      sectorFleets.forEach((f) => {
        if (!firstMeta) firstMeta = f.trafficData;
        const base = mergedLanes.length;
        f.laneOffset = base;
        for (let i = 0; i < f.lanes.length; i++) {
          const ln = f.lanes[i];
          mergedLanes.push({
            ...ln,
            next: (ln.next || []).map((e) => [e[0] + base, e[1], e[2]])
          });
        }
        for (let i = 0; i < f.entryLanes.all.length; i++) mergedEntries.all.push(f.entryLanes.all[i] + base);
        for (let i = 0; i < f.entryLanes.motorway.length; i++) mergedEntries.motorway.push(f.entryLanes.motorway[i] + base);
        for (let i = 0; i < f.entryLanes.surface.length; i++) mergedEntries.surface.push(f.entryLanes.surface[i] + base);

        const remaining = globalBudget - mergedVehicles.length;
        if (remaining <= 0) {
          if (!f.everMerged) {
            if (f.vehicles) {
              for (let i = 0; i < f.vehicles.length; i++) f.reserve.push(f.vehicles[i]);
            }
            f.vehicles = null;
            f.everMerged = true;
          } else {
            const live = liveBySector.get(f.id);
            if (live) {
              for (let i = 0; i < live.length; i++) f.reserve.push(live[i]);
            }
          }
          return;
        }

        let chosen = [];
        if (!f.everMerged) {
          const fv = f.vehicles || [];
          const poolSize = fv.length;
          const quota =
            scaleRatio >= 1.0
              ? Math.min(poolSize, remaining)
              : Math.min(poolSize, remaining, Math.max(1, Math.round(poolSize * scaleRatio)));
          if (quota >= poolSize) {
            for (let i = 0; i < poolSize; i++) chosen.push(fv[i]);
          } else {
            const step = poolSize / quota;
            const picked = new Set();
            for (let i = 0; i < quota; i++) {
              const idx = Math.min(poolSize - 1, Math.floor(i * step));
              if (!picked.has(idx)) {
                picked.add(idx);
                chosen.push(fv[idx]);
              }
            }
            for (let i = 0; i < poolSize; i++) {
              if (!picked.has(i)) f.reserve.push(fv[i]);
            }
          }
          f.vehicles = null;
          f.everMerged = true;
        } else {
          const live = liveBySector.get(f.id) || [];
          const poolSize = live.length + f.reserve.length;
          if (poolSize === 0) return;
          const quota =
            scaleRatio >= 1.0
              ? Math.min(poolSize, remaining)
              : Math.min(poolSize, remaining, Math.max(1, Math.round(poolSize * scaleRatio)));
          if (quota <= live.length) {
            chosen = live.slice(0, quota);
            for (let i = quota; i < live.length; i++) {
              f.reserve.push(live[i]);
            }
          } else {
            chosen = live;
            const need = Math.min(f.reserve.length, quota - live.length);
            if (need > 0) {
              const resumed = f.reserve.splice(0, need);
              for (let i = 0; i < resumed.length; i++) chosen.push(resumed[i]);
            }
          }
        }

        for (let i = 0; i < chosen.length; i++) {
          const vObj = chosen[i];
          vObj.laneIdx += base;
          mergedVehicles.push(vObj);
        }
      });

      trafficData = firstMeta ? { ...firstMeta, lanes: mergedLanes } : null;
      depthArray = firstMeta ? true : null;
      entryLanes = mergedEntries;
      vehicles = mergedVehicles;
      laneBuckets = new Array(mergedLanes.length);
      for (let i = 0; i < mergedLanes.length; i++) laneBuckets[i] = [];
      while (drawPool.length < vehicles.length) {
        drawPool.push({ sx: 0, sy: 0, camD: 0, row: 0, col: 0, alpha: 0 });
      }
      layoutDirty = true;
      if (isEnabled && vehicles.length > 0 && isZoomSufficient()) {
        drawFrame(0);
        startLoop();
      } else {
        stopLoop();
        clearCanvas();
        visibleLastFrame = 0;
      }
      if (typeof onReady === "function") {
        onReady(getStats());
      }
    }

    const loadAssetsPromise = sharedAssets
      ? Promise.all([
          sharedAssets.manifest ? sharedAssets.manifest.catch(() => null) : Promise.resolve(null),
          sharedAssets.spriteMeta,
          sharedAssets.spriteSheet
        ]).then(async ([manifestObj, sMeta, sheetImg]) => {
          if (manifestObj && manifestObj.mode === "sectored") {
            return { mode: "sectored", sMeta, sheetImg };
          }
          const [tData, depthObj] = await Promise.all([sharedAssets.trafficData, sharedAssets.depth]);
          if (!tData || !depthObj || !depthObj.array) {
            throw new Error("Traffic assets unavailable");
          }
          return { mode: "legacy", tData, sMeta, sheetImg, decodedDepth: depthObj.array };
        })
      : Promise.all([
          fetchJson(`${baseUrl}/traffic.json?v=${tv}`),
          fetchJson(`/sprites/vehicles_meta.json?v=${v}`),
          loadImage(`/sprites/vehicles_sheet.png?v=${v}`)
        ]).then(async ([tData, sMeta, sheetImg]) => {
          const depthImg = await loadImage(`${baseUrl}/${tData.depth_map}?v=${tv}`);
          return {
            mode: "legacy",
            tData,
            sMeta,
            sheetImg,
            decodedDepth: decodeDepthRg(depthImg, tData.depth_res, tData.depth_min_m, tData.depth_max_m)
          };
        });

    loadAssetsPromise
      .then((res) => {
        if (destroyed) return;
        spriteMeta = res.sMeta;
        spriteSheet = res.sheetImg;

        if (res.mode === "sectored") {
          sectoredMode = true;
          unsubscribeSectors = sharedAssets.onSectorsChanged(syncSectoredFleets);
          syncSectoredFleets();
          if (typeof onReady === "function") {
            onReady(getStats());
          }
          return;
        }

        const tData = res.tData;
        trafficData = tData;
        depthArray = res.decodedDepth;
        const lanesArr = tData.lanes || [];
        entryLanes = { motorway: [], surface: [], all: [] };
        for (let li = 0; li < lanesArr.length; li++) {
          const ln = lanesArr[li];
          if (!ln.start_hidden || ln.kind === "tram") continue;
          entryLanes.all.push(li);
          if (ln.kind === "motorway") {
            entryLanes.motorway.push(li);
          } else {
            entryLanes.surface.push(li);
          }
        }
        vehicles = buildFleet(lanesArr, spriteMeta.types || [], maxVehicles);
        laneBuckets = new Array(lanesArr.length);
        for (let i = 0; i < lanesArr.length; i++) {
          laneBuckets[i] = [];
        }
        drawPool = new Array(vehicles.length);
        for (let i = 0; i < vehicles.length; i++) {
          drawPool[i] = { sx: 0, sy: 0, camD: 0, row: 0, col: 0, alpha: 0 };
        }
        layoutDirty = true;
        if (isEnabled) {
          drawFrame(0);
          startLoop();
        }
        if (typeof onReady === "function") {
          onReady(getStats());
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
          clearCanvas();
          visibleLastFrame = 0;
        } else {
          layoutDirty = true;
          lastTs = performance.now();
          drawFrame(0);
          startLoop();
        }
      },
      isEnabled() {
        return isEnabled;
      },
      getStats,
      destroy() {
        destroyed = true;
        stopLoop();
        if (unsubscribeSectors) unsubscribeSectors();
        map.off("zoomstart", onZoomStart);
        map.off("zoomend", onZoomEnd);
        map.off("move", onMoveOrResize);
        map.off("viewreset", onMoveOrResize);
        map.off("resize", onMoveOrResize);
        document.removeEventListener("visibilitychange", onVisibilityChange);
        if (canvas.parentNode) {
          canvas.parentNode.removeChild(canvas);
        }
      }
    };
  }

  window.MiniCitiesTraffic = { create };
})();
