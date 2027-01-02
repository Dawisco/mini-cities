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

  function utmToWgs84(easting, northing, zone, isSouth = false) {
    const e2 = WGS84_E2;
    const e4 = e2 * e2;
    const e6 = e4 * e2;
    const e1 = (1.0 - Math.sqrt(1.0 - e2)) / (1.0 + Math.sqrt(1.0 - e2));
    const e1_2 = e1 * e1;
    const e1_3 = e1_2 * e1;
    const e1_4 = e1_3 * e1;

    const x = Number(easting) - 500000.0;
    const y = isSouth ? Number(northing) - 10000000.0 : Number(northing);
    const lon0 = ((zone - 1) * 6 - 180 + 3) * DEG2RAD;

    const M = y / UTM_K0;
    const mu = M / (WGS84_A * (1.0 - e2 / 4.0 - (3.0 * e4) / 64.0 - (5.0 * e6) / 256.0));
    const phi1 =
      mu +
      ((3.0 * e1) / 2.0 - (27.0 * e1_3) / 32.0) * Math.sin(2.0 * mu) +
      ((21.0 * e1_2) / 16.0 - (55.0 * e1_4) / 32.0) * Math.sin(4.0 * mu) +
      ((151.0 * e1_3) / 96.0) * Math.sin(6.0 * mu) +
      ((1097.0 * e1_4) / 512.0) * Math.sin(8.0 * mu);

    const sinP = Math.sin(phi1);
    const cosP = Math.cos(phi1);
    const tanP = Math.tan(phi1);
    const N1 = WGS84_A / Math.sqrt(1.0 - e2 * sinP * sinP);
    const T1 = tanP * tanP;
    const C1 = WGS84_EP2 * cosP * cosP;
    const R1 = (WGS84_A * (1.0 - e2)) / Math.pow(1.0 - e2 * sinP * sinP, 1.5);
    const D = x / (N1 * UTM_K0);
    const D2 = D * D;
    const D3 = D2 * D;
    const D4 = D3 * D;
    const D5 = D4 * D;
    const D6 = D5 * D;

    const latRad =
      phi1 -
      ((N1 * tanP) / R1) *
        (D2 / 2.0 -
          ((5.0 + 3.0 * T1 + 10.0 * C1 - 4.0 * C1 * C1 - 9.0 * WGS84_EP2) * D4) / 24.0 +
          ((61.0 + 90.0 * T1 + 298.0 * C1 + 45.0 * T1 * T1 - 252.0 * WGS84_EP2 - 3.0 * C1 * C1) * D6) / 720.0);

    const lonRad =
      lon0 +
      (D -
        ((1.0 + 2.0 * T1 + C1) * D3) / 6.0 +
        ((5.0 - 2.0 * C1 + 28.0 * T1 - 3.0 * C1 * C1 + 8.0 * WGS84_EP2 + 24.0 * T1 * T1) * D5) / 120.0) /
        cosP;

    return {
      lat: latRad / DEG2RAD,
      lon: lonRad / DEG2RAD
    };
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

    function canvasToLatLon(px, py, zRel = zMeanRel) {
      const det = dx[0] * dy[1] - dx[1] * dy[0];
      if (!Number.isFinite(det) || Math.abs(det) < 1e-12) {
        return null;
      }
      const rx = Number(px) - originPx[0] - dz[0] * zRel;
      const ry = Number(py) - originPx[1] - dz[1] * zRel;
      const xRel = (rx * dy[1] - ry * dy[0]) / det;
      const yRel = (dx[0] * ry - dx[1] * rx) / det;
      return utmToWgs84(originUtm[0] + xRel, originUtm[1] + yRel, zone, isSouth);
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
      canvasToLatLon,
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
