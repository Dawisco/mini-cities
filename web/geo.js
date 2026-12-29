(function () {
  "use strict";

  const DEG2RAD = Math.PI / 180.0;
  const WGS84_A = 6378137.0;
  const WGS84_F = 1.0 / 298.257223563;
  const WGS84_E2 = 2.0 * WGS84_F - WGS84_F * WGS84_F;
  const WGS84_EP2 = WGS84_E2 / (1.0 - WGS84_E2);
  const UTM_K0 = 0.9996;

  function parseUtmEpsg(crsMetric) {
    const match = /^EPSG:32([67])(\d{2})$/i.exec(String(crsMetric || "").trim());
    if (!match) {
      throw new Error(`Unsupported metric CRS for UTM projection: ${crsMetric}`);
    }
    return {
      zone: Number(match[2]),
      isSouth: match[1] === "7"
    };
  }

  function wgs84ToUtm(latDeg, lonDeg, zone, isSouth = false) {
    const lat = Number(latDeg) * DEG2RAD;
    const lon = Number(lonDeg) * DEG2RAD;
    const lon0 = (((zone - 1) * 6 - 180 + 3) * DEG2RAD);

    const sinLat = Math.sin(lat);
    const cosLat = Math.cos(lat);
    const tanLat = Math.tan(lat);

    const N = WGS84_A / Math.sqrt(1.0 - WGS84_E2 * sinLat * sinLat);
    const T = tanLat * tanLat;
    const C = WGS84_EP2 * cosLat * cosLat;
    const A = cosLat * (lon - lon0);

    const e2 = WGS84_E2;
    const e4 = e2 * e2;
    const e6 = e4 * e2;
    const M =
      WGS84_A *
      ((1.0 - e2 / 4.0 - (3.0 * e4) / 64.0 - (5.0 * e6) / 256.0) * lat -
        ((3.0 * e2) / 8.0 + (3.0 * e4) / 32.0 + (45.0 * e6) / 1024.0) * Math.sin(2.0 * lat) +
        ((15.0 * e4) / 256.0 + (45.0 * e6) / 1024.0) * Math.sin(4.0 * lat) -
        ((35.0 * e6) / 3072.0) * Math.sin(6.0 * lat));

    const A2 = A * A;
    const A3 = A2 * A;
    const A4 = A2 * A2;
    const A5 = A4 * A;
    const A6 = A4 * A2;

    const easting =
      500000.0 +
      UTM_K0 *
        N *
        (A +
          ((1.0 - T + C) * A3) / 6.0 +
          ((5.0 - 18.0 * T + T * T + 72.0 * C - 58.0 * WGS84_EP2) * A5) / 120.0);

    const northing =
      (isSouth ? 10000000.0 : 0.0) +
      UTM_K0 *
        (M +
          N *
            tanLat *
            (A2 / 2.0 +
              ((5.0 - T + 9.0 * C + 4.0 * C * C) * A4) / 24.0 +
              ((61.0 - 58.0 * T + T * T + 600.0 * C - 330.0 * WGS84_EP2) * A6) / 720.0));

    return { easting, northing, zone, isSouth };
  }

  function bearingDegToWorldRad(bearingDeg) {
    const raw = ((90.0 - Number(bearingDeg)) * DEG2RAD) % (2.0 * Math.PI);
    return raw < 0 ? raw + 2.0 * Math.PI : raw;
  }

  function createProjector(cityMeta) {
    if (!cityMeta || !cityMeta.camera_projection || !cityMeta.origin_utm) {
      throw new Error("cityMeta missing camera_projection or origin_utm");
    }
    const { zone, isSouth } = parseUtmEpsg(cityMeta.crs_metric);
    const originUtm = cityMeta.origin_utm;
    const proj = cityMeta.camera_projection;
    const originPx = proj.origin_px;
    const dx = proj.dx_per_m;
    const dy = proj.dy_per_m;
    const dz = proj.dz_per_m;
    const canvasPx = Number(cityMeta.canvas_px);
    const worldSpanM = Number(cityMeta.world_span_m);
    if (!Number.isFinite(canvasPx) || canvasPx <= 0 || !Number.isFinite(worldSpanM) || worldSpanM <= 0) {
      throw new Error("cityMeta missing valid canvas_px or world_span_m");
    }
    const rawZMean = cityMeta.z_mean_rel_m;
    const zMeanRel =
      rawZMean !== null && rawZMean !== undefined && Number.isFinite(Number(rawZMean))
        ? Number(rawZMean)
        : dz[1] !== 0
          ? (originPx[1] - canvasPx * 0.5) / -dz[1]
          : 0.0;
    const rawZMin = cityMeta.z_min_m;
    const zMinM =
      rawZMin !== null && rawZMin !== undefined && Number.isFinite(Number(rawZMin))
        ? Number(rawZMin)
        : null;
    const rawStandoff = cityMeta.iso_standoff_dist_m;
    const isoStandoffDistM =
      rawStandoff !== null && rawStandoff !== undefined && Number.isFinite(Number(rawStandoff)) && Number(rawStandoff) > 0
        ? Number(rawStandoff)
        : 3200.0;

    function latLonToRel(lat, lon) {
      const utm = wgs84ToUtm(lat, lon, zone, isSouth);
      return {
        xRel: utm.easting - originUtm[0],
        yRel: utm.northing - originUtm[1]
      };
    }

    function relToCanvas(xRel, yRel, zRel = zMeanRel) {
      const px = originPx[0] + dx[0] * xRel + dy[0] * yRel + dz[0] * zRel;
      const py = originPx[1] + dx[1] * xRel + dy[1] * yRel + dz[1] * zRel;
      const camD = isoStandoffDistM + 0.5 * (xRel + yRel) - (zRel - zMeanRel) * Math.SQRT1_2;
      const inCanvas = px >= 0 && px <= canvasPx && py >= 0 && py <= canvasPx;
      return { xRel, yRel, zRel, px, py, camD, inCanvas };
    }

    function projectLatLon(lat, lon, opts = {}) {
      const rel = latLonToRel(lat, lon);
      let zRel = zMeanRel;
      if (typeof opts.zRel === "number" && Number.isFinite(opts.zRel)) {
        zRel = opts.zRel;
      } else if (typeof opts.zAboveMeanM === "number" && Number.isFinite(opts.zAboveMeanM)) {
        zRel = zMeanRel + opts.zAboveMeanM;
      }
      return relToCanvas(rel.xRel, rel.yRel, zRel);
    }

    function camDepthForMeta(camDGlobal, py, depthMeta) {
      if (!depthMeta || depthMeta.depth_mode !== "cell_local") {
        return camDGlobal;
      }
      const gridN = Number(depthMeta.depth_grid_n || 1);
      if (!(gridN > 1)) {
        return camDGlobal;
      }
      const dCanvasPx = Number(depthMeta.canvas_px || canvasPx);
      const dWorldSpan = Number(depthMeta.world_span_m || worldSpanM);
      const ty = Math.max(0, Math.min(gridN - 1, Math.floor((py / dCanvasPx) * gridN)));
      const vCell = (0.5 - (ty + 0.5) / gridN) * dWorldSpan;
      return camDGlobal - vCell;
    }

    return {
      cityId: cityMeta.city_id || null,
      canvasPx,
      worldSpanM,
      zMinM,
      zMeanRel,
      isoStandoffDistM,
      utmZone: zone,
      isSouth,
      originUtm,
      latLonToRel,
      relToCanvas,
      projectLatLon,
      camDepthForMeta,
      bearingDegToWorldRad
    };
  }

  function isDebugEnabled() {
    try {
      if (typeof window !== "undefined") {
        const params = new URLSearchParams(window.location.search || "");
        const flag = (params.get("debug") || "").trim().toLowerCase();
        if (flag === "1" || flag === "true") {
          return true;
        }
        if (window.localStorage && window.localStorage.getItem("minicities_debug") === "1") {
          return true;
        }
      }
    } catch (_) {
      return false;
    }
    return false;
  }

  function getAssetVersion() {
    if (typeof document !== "undefined") {
      const meta = document.querySelector('meta[name="minicities-asset-version"]');
      const content = meta && meta.getAttribute("content");
      if (content && content.trim()) {
        return content.trim();
      }
    }
    return "0";
  }

  window.MiniCitiesGeo = {
    parseUtmEpsg,
    wgs84ToUtm,
    bearingDegToWorldRad,
    createProjector,
    isDebugEnabled,
    getAssetVersion
  };
})();
