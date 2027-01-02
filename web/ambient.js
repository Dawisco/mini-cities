/* Mini Cities — Ambient Map Life & Easter Eggs (Ligne Claire Canvas 2D)
 * Phase 1 (Revision 3): Pure Canvas 2D renderer, 14 approved sprites, locked z7–z9 curve.
 * All drawers use signature: (ctx, x, y, scale, t, opts)
 *   - scale = 1 corresponds to locked z7–z9 size (z6 = 0.78×).
 *   - t = elapsed time in seconds.
 *   - opts = { mode: "day" | "dusk" | "night", poofT?: number, scatterT?: number, seed?: number }
 */
(function (root) {
  "use strict";

  const PALETTE = {
    ink: "#1C1A26",
    inkSoft: "rgba(28, 26, 38, 0.72)",
    shadow: "rgba(28, 26, 38, 0.22)",
    shadowSoft: "rgba(28, 26, 38, 0.14)",
    cream: "#FFF4DD",
    creamWarm: "#F4E7CF",
    parchment: "#F0E2C6",
    stone: "#EAD8BC",
    sand: "#E3D3B5",
    coral: "#E05A4F",
    terracotta: "#DE6C4B",
    brick: "#C95D55",
    marigold: "#ECA93A",
    ochre: "#E6AD47",
    gold: "#FACC15",
    teal: "#3D9DB0",
    skyBlue: "#4B8FC4",
    coastalBlue: "#7393BA",
    navy: "#1E3A8A",
    slate: "#5E6C84",
    slateLight: "#9BA3BC",
    emerald: "#34D399",
    mallard: "#2E6E3E",
    sage: "#7C9666",
    brown: "#8B5E3C",
    brownDark: "#5A3D28",
    white: "#FFFFFF"
  };

  // Delight-first zoom curve: locked 1.00× across z7–z9, stepping down to 0.78× at z6.
  function zoomScale(z) {
    const num = Number(z);
    if (!Number.isFinite(num) || num >= 7) return 1.0;
    if (num <= 6) return 0.78;
    return 0.78 + 0.22 * (num - 6);
  }

  // Approximate traffic.js car scale curve normalized to z9 = 1.0 (for preview comparison).
  const CAR_ZOOM_ANCHORS = { 6: 0.156, 7: 0.275, 8: 0.50, 9: 1.0 };
  function carZoomScale(z) {
    const num = Number(z);
    if (!Number.isFinite(num)) return 1.0;
    if (num >= 9) return 1.0;
    if (num <= 6) return CAR_ZOOM_ANCHORS[6];
    const lo = Math.floor(num);
    const hi = Math.ceil(num);
    if (lo === hi) return CAR_ZOOM_ANCHORS[lo] || 1.0;
    const f = num - lo;
    return CAR_ZOOM_ANCHORS[lo] + (CAR_ZOOM_ANCHORS[hi] - CAR_ZOOM_ANCHORS[lo]) * f;
  }

  const PREVIEW_ITEMS = [
    // Universal GIS-Driven (8 sprites)
    {
      id: "ghost",
      section: "Universal",
      title: "Cemetery Ghosts",
      subtitle: "Translucent wisps inside cemeteries; brighter at Dusk/Night. Click to poof!",
      backdrop: "cemetery",
      minZoom: 7,
      zoomNote: "z7–z9",
      rarity: "common",
      interactive: "poof",
      drawer: "ghost"
    },
    {
      id: "ducks",
      section: "Universal",
      title: "Park Pond Ducks",
      subtitle: "3/4-profile mallard & cream ducks (+10%) gliding calmly across ponds. Click to nudge!",
      backdrop: "pond",
      minZoom: 7,
      zoomNote: "z7–z9",
      rarity: "common",
      interactive: "scatter",
      drawer: "ducks"
    },
    {
      id: "kite",
      section: "Universal",
      title: "Park Kites",
      subtitle: "Swaying diamond kite (+21%) with bow tail, string & ground shadow on open lawns.",
      backdrop: "lawn",
      minZoom: 7,
      zoomNote: "z7–z9",
      rarity: "common",
      drawer: "kite"
    },
    {
      id: "birdFlock",
      section: "Universal",
      title: "Wheeling Bird Flocks",
      subtitle: "Loose V-formation (+10%) of ink-outlined birds with staggered wingbeats & shadows.",
      backdrop: "parkCanopy",
      minZoom: 6,
      zoomNote: "z6–z9",
      rarity: "common",
      drawer: "birdFlock"
    },
    {
      id: "fountainShimmer",
      section: "Universal",
      title: "Fountain Shimmer",
      subtitle: "Delicate spray arcs, splash rings & sun glint over mapped OSM fountains.",
      backdrop: "fountain",
      minZoom: 8,
      zoomNote: "z8–z9",
      rarity: "common",
      drawer: "fountainShimmer"
    },
    {
      id: "hotAirBalloon",
      section: "Universal",
      title: "Hot-Air Balloon",
      subtitle: "Rare clear Day & Dusk striped balloon (+21%) with wicker basket & ground shadow.",
      backdrop: "parkCanopy",
      minZoom: 6,
      zoomNote: "z6–z9",
      detailScale: 3,
      rarity: "rare",
      drawer: "hotAirBalloon"
    },
    {
      id: "cyclist",
      section: "Universal",
      title: "BeltLine / Path Cyclists",
      subtitle: "Stylized diorama cyclists (~15 px) — clearly distinct beside 22 px cars.",
      backdrop: "trail",
      minZoom: 8,
      zoomNote: "z8–z9",
      rarity: "common",
      showCarRefDefault: true,
      drawer: "cyclist"
    },
    {
      id: "jogger",
      section: "Universal",
      title: "BeltLine / Path Joggers",
      subtitle: "Animated-stride diorama runners (~11–12 px) shown beside 22 px car ref.",
      backdrop: "trail",
      minZoom: 8,
      zoomNote: "z8–z9",
      rarity: "common",
      showCarRefDefault: true,
      drawer: "jogger"
    },
    // Coastal & Waterfront (4 sprites)
    {
      id: "coastalBirds",
      section: "Coastal & Waterfront",
      title: "Coastal Seagulls",
      subtitle: "Banking coastal seagulls (+21%) with dark wingtips & shoreline shadows.",
      backdrop: "shoreline",
      minZoom: 6,
      zoomNote: "z6–z9",
      rarity: "common",
      drawer: "coastalBirds"
    },
    {
      id: "dolphin",
      section: "Coastal & Waterfront",
      title: "Bay Dolphins",
      subtitle: "Surfacing dorsal fin (+21%) with arcing back, foam rings & tiny splash droplets.",
      backdrop: "bay",
      minZoom: 7,
      zoomNote: "z7–z9",
      rarity: "common",
      drawer: "dolphin"
    },
    {
      id: "coastalBoats",
      section: "Coastal & Waterfront",
      title: "Tiny Sailboats & Kayaks",
      subtitle: "Miniature tacking sloop & touring kayak (+21%), distinct from live AIS vessels.",
      backdrop: "bay",
      minZoom: 6,
      zoomNote: "z6–z9",
      detailScale: 3,
      rarity: "common",
      drawer: "coastalBoats"
    },
    {
      id: "blueAngels",
      section: "Coastal & Waterfront",
      title: "Blue Angels Flyover",
      subtitle: "Rare Pensacola signature: 6-jet navy & gold diamond (+26.5%) with smoke trails.",
      backdrop: "shoreline",
      minZoom: 6,
      zoomNote: "z6–z9",
      detailScale: 3,
      rarity: "rare",
      drawer: "blueAngels"
    },
    // Riverfront (1 sprite)
    {
      id: "paddlewheeler",
      section: "Riverfront",
      title: "Riverfront Paddlewheeler & Kayak",
      subtitle: "Sternwheel boat & river kayak (+21%) with smokestacks, steam puffs & wake.",
      backdrop: "river",
      minZoom: 6,
      zoomNote: "z6–z9",
      detailScale: 3,
      rarity: "common",
      drawer: "paddlewheeler"
    },
    // Atlanta Signature (1 sprite)
    {
      id: "cableCar",
      section: "Atlanta Signature",
      title: "Stone Mountain Summit Cable Car",
      subtitle: "Counter-moving red & cream gondolas on steel cables (awaits park expansion).",
      backdrop: "granite",
      minZoom: 6,
      zoomNote: "z6–z9",
      detailScale: 3,
      rarity: "common",
      drawer: "cableCar"
    }
  ];

  function _mode(opts) {
    const m = opts && opts.mode;
    return m === "night" || m === "dusk" ? m : "day";
  }

  function _isLowLight(opts) {
    const m = _mode(opts);
    return m === "dusk" || m === "night";
  }

  function _lw(s, base) {
    return Math.max(0.45, base * s);
  }

  // Soft reference car matching z9 traffic.js scale (~22 px long).
  function drawReferenceCar(ctx, x, y, scale) {
    const s = scale || 1;
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);
    // Isometric tilt matching ~45° map feel
    ctx.rotate(-0.22);

    // Ground shadow
    ctx.fillStyle = "rgba(28, 26, 38, 0.25)";
    ctx.beginPath();
    ctx.ellipse(1.5, 3.2, 11.4, 4.8, 0, 0, Math.PI * 2);
    ctx.fill();

    // Lower chassis (22 px long × ~9.5 px wide)
    ctx.fillStyle = "#E05A4F";
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.85;
    _roundRect(ctx, -11, -4.6, 22, 9.2, 2.8);
    ctx.fill();
    ctx.stroke();

    // Cabin / roof
    ctx.fillStyle = "#F4E7CF";
    _roundRect(ctx, -5.6, -3.5, 10.6, 7.0, 2.1);
    ctx.fill();
    ctx.stroke();

    // Windshield & rear glass
    ctx.fillStyle = "#354965";
    ctx.fillRect(2.8, -2.7, 2.4, 5.4);
    ctx.fillRect(-5.0, -2.4, 1.5, 4.8);

    // Tiny headlights
    ctx.fillStyle = "#FFF4DD";
    ctx.fillRect(10.1, -3.0, 1.0, 1.8);
    ctx.fillRect(10.1, 1.2, 1.0, 1.8);

    ctx.restore();
  }

  function _roundRect(ctx, x, y, w, h, r) {
    const rr = Math.min(r, w * 0.5, h * 0.5);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h - rr);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
    ctx.lineTo(x + rr, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rr);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.closePath();
  }

  function _drawSparkle(ctx, x, y, r, color, alpha) {
    ctx.save();
    ctx.translate(x, y);
    ctx.globalAlpha = Math.max(0, Math.min(1, alpha));
    ctx.fillStyle = color;
    ctx.beginPath();
    for (let i = 0; i < 8; i++) {
      const ang = (i * Math.PI) / 4;
      const rad = i % 2 === 0 ? r : r * 0.28;
      const px = Math.cos(ang) * rad;
      const py = Math.sin(ang) * rad;
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  // -------------------------------------------------------------------------
  // 1. UNIVERSAL DRAWERS
  // -------------------------------------------------------------------------

  function drawGhost(ctx, x, y, scale, t, opts) {
    const s = scale || 1;
    const mode = _mode(opts);
    const poofT = opts && typeof opts.poofT === "number" ? opts.poofT : -1;
    const baseAlpha = mode === "night" ? 0.90 : mode === "dusk" ? 0.80 : 0.68;

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    if (poofT >= 0 && poofT < 1.15) {
      // Expanding sparkle poof animation
      const p = poofT / 1.15;
      const ringR = 2 + p * 12;
      ctx.strokeStyle = mode === "day" ? PALETTE.cream : "#E0F2FE";
      ctx.globalAlpha = (1 - p) * 0.9;
      ctx.lineWidth = Math.max(0.5, 1.3 * (1 - p));
      ctx.beginPath();
      ctx.arc(0, -1, ringR, 0, Math.PI * 2);
      ctx.stroke();

      for (let i = 0; i < 7; i++) {
        const ang = (i / 7) * Math.PI * 2 + p * 0.7;
        const dist = 3 + p * 11;
        const sx = Math.cos(ang) * dist;
        const sy = Math.sin(ang) * dist - 1;
        _drawSparkle(
          ctx,
          sx,
          sy,
          (i % 2 === 0 ? 2.4 : 1.7) * (1 - p * 0.6),
          i % 3 === 0 ? PALETTE.gold : PALETTE.cream,
          1 - p
        );
      }

      if (p < 0.35) {
        // Quick puff-fade body
        ctx.globalAlpha = (1 - p / 0.35) * baseAlpha;
        ctx.scale(1 + p * 0.5, 1 - p * 0.4);
      } else {
        ctx.restore();
        return;
      }
    }

    const driftX = Math.sin(t * 0.85) * 4.2;
    const bobY = Math.sin(t * 2.2) * 1.6;
    const wave = Math.sin(t * 4.4);
    const tilt = Math.cos(t * 0.85) * 0.08;

    // Soft faint ground shadow (keeps it floating above grass)
    ctx.fillStyle = mode === "night" ? "rgba(186, 230, 253, 0.14)" : "rgba(28, 26, 38, 0.13)";
    ctx.beginPath();
    ctx.ellipse(driftX + 0.6, 7.6, 4.1 - bobY * 0.25, 1.5, 0, 0, Math.PI * 2);
    ctx.fill();

    ctx.translate(driftX, bobY);
    ctx.rotate(tilt);

    // Subtle spectral halo (stronger in dusk/night)
    const haloR = mode === "night" ? 12.5 : mode === "dusk" ? 10.5 : 8.5;
    const haloAlpha = mode === "night" ? 0.38 : mode === "dusk" ? 0.28 : 0.18;
    const grad = ctx.createRadialGradient(0, -1, 1.5, 0, -1, haloR);
    grad.addColorStop(0, `rgba(224, 242, 254, ${haloAlpha})`);
    grad.addColorStop(1, "rgba(224, 242, 254, 0)");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(0, -1, haloR, 0, Math.PI * 2);
    ctx.fill();

    // Ghost body (~13 px tall, Tintin-clean curved silhouette)
    ctx.globalAlpha = baseAlpha;
    const bodyGrad = ctx.createLinearGradient(0, -7, 0, 6);
    bodyGrad.addColorStop(0, "#FFFFFF");
    bodyGrad.addColorStop(0.65, "#EEF6FC");
    bodyGrad.addColorStop(1, "rgba(219, 234, 254, 0.55)");

    ctx.fillStyle = bodyGrad;
    ctx.strokeStyle = mode === "night" ? "#93C5FD" : PALETTE.ink;
    ctx.lineWidth = mode === "night" ? 0.72 : 0.78;
    ctx.beginPath();
    ctx.moveTo(-4.3, 4.8);
    ctx.quadraticCurveTo(-4.8, -0.5, -3.7, -4.1);
    ctx.bezierCurveTo(-2.6, -7.2, 2.6, -7.2, 3.7, -4.1);
    ctx.quadraticCurveTo(4.8, -0.5, 4.3, 4.8);
    // Wavy translucent hem
    ctx.quadraticCurveTo(2.9, 6.2 + wave * 0.75, 1.5, 4.5 - wave * 0.45);
    ctx.quadraticCurveTo(0, 6.3 - wave * 0.75, -1.5, 4.5 + wave * 0.45);
    ctx.quadraticCurveTo(-2.9, 6.1 + wave * 0.6, -4.3, 4.8);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // Tiny wispy arms
    ctx.beginPath();
    ctx.moveTo(-3.9, -0.8);
    ctx.quadraticCurveTo(-6.2, -1.5 + wave * 0.4, -5.6, 0.5);
    ctx.moveTo(3.9, -0.8);
    ctx.quadraticCurveTo(6.2, -1.5 - wave * 0.4, 5.6, 0.5);
    ctx.stroke();

    // Tiny ink eyes + surprised O mouth
    ctx.globalAlpha = Math.min(1, baseAlpha + 0.16);
    ctx.fillStyle = PALETTE.ink;
    ctx.beginPath();
    ctx.ellipse(-1.4, -2.5, 0.72, 0.95, 0, 0, Math.PI * 2);
    ctx.ellipse(1.4, -2.5, 0.72, 0.95, 0, 0, Math.PI * 2);
    ctx.fill();

    ctx.beginPath();
    ctx.ellipse(0, -0.4, 0.75, 0.95, 0, 0, Math.PI * 2);
    ctx.fill();

    // Faint floating dust motes
    if (mode !== "day") {
      _drawSparkle(ctx, -6.5, -5.5 + Math.sin(t * 1.9) * 1.1, 1.2, "#E0F2FE", 0.55 + Math.sin(t * 3.1) * 0.25);
      _drawSparkle(ctx, 6.2, -3.2 + Math.cos(t * 1.7) * 1.0, 0.95, PALETTE.cream, 0.5 + Math.cos(t * 2.7) * 0.25);
    }

    ctx.restore();
  }

  // Calm 3/4 side-profile Tintin-style duck floating upright (zero ripples / V-wakes).
  function _drawSingleDuck(ctx, x, y, facing, variant, phase, duckScale) {
    const bob = Math.sin(phase * 2.2) * 0.25;
    ctx.save();
    ctx.translate(x, y + bob);
    ctx.scale(facing * (duckScale || 1), duckScale || 1);

    // Subtle soft water-contact shadow directly underneath (no ripples)
    ctx.fillStyle = "rgba(28, 26, 38, 0.20)";
    ctx.beginPath();
    ctx.ellipse(-0.2, 2.05, 4.1, 0.9, 0, 0, Math.PI * 2);
    ctx.fill();

    // Boat-shaped duck body with tucked pointed tail at rear
    const isMallard = variant === "mallard";
    ctx.fillStyle = isMallard ? "#B8A99A" : PALETTE.cream;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.65;
    ctx.beginPath();
    ctx.moveTo(-4.8, -0.8); // Rear tail tip
    ctx.quadraticCurveTo(-3.2, 0.2, -1.5, 0.0);
    ctx.quadraticCurveTo(0.8, -0.2, 1.9, -0.4); // Chest rise
    ctx.quadraticCurveTo(3.4, -0.2, 3.6, 1.1);  // Breast curve down to waterline
    ctx.quadraticCurveTo(1.2, 2.2, -2.2, 2.0);  // Belly sitting on water
    ctx.quadraticCurveTo(-4.0, 1.7, -4.1, 0.5);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // Mallard chestnut breast accent
    if (isMallard) {
      ctx.fillStyle = PALETTE.brown;
      ctx.beginPath();
      ctx.moveTo(1.3, -0.2);
      ctx.quadraticCurveTo(3.2, -0.1, 3.5, 1.1);
      ctx.quadraticCurveTo(2.4, 1.9, 1.0, 1.8);
      ctx.quadraticCurveTo(1.6, 0.8, 1.3, -0.2);
      ctx.closePath();
      ctx.fill();

      // Tiny dark curled drake tail feather
      ctx.fillStyle = "#353B48";
      ctx.beginPath();
      ctx.moveTo(-3.6, 0.0);
      ctx.quadraticCurveTo(-5.0, -0.6, -4.7, -1.7);
      ctx.quadraticCurveTo(-3.9, -1.2, -3.1, -0.1);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }

    // Folded wing arc on side
    ctx.fillStyle = isMallard ? "#8C8278" : PALETTE.stone;
    ctx.beginPath();
    ctx.moveTo(-2.7, 0.3);
    ctx.quadraticCurveTo(-0.3, -0.4, 1.1, 0.55);
    ctx.quadraticCurveTo(-0.2, 1.55, -2.4, 1.25);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // Graceful upright neck
    ctx.fillStyle = isMallard ? PALETTE.mallard : PALETTE.cream;
    ctx.beginPath();
    ctx.moveTo(1.2, -0.1);
    ctx.quadraticCurveTo(1.4, -2.1, 1.5, -2.8);
    ctx.lineTo(3.0, -2.6);
    ctx.quadraticCurveTo(3.1, -1.6, 3.2, -0.1);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // Mallard crisp white neck ring
    if (isMallard) {
      ctx.strokeStyle = PALETTE.cream;
      ctx.lineWidth = 0.82;
      ctx.beginPath();
      ctx.moveTo(1.4, -0.65);
      ctx.lineTo(3.05, -0.65);
      ctx.stroke();
    }

    // Rounded head
    ctx.fillStyle = isMallard ? PALETTE.mallard : PALETTE.cream;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.65;
    ctx.beginPath();
    ctx.arc(2.45, -3.25, 1.65, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // Projecting marigold bill
    ctx.fillStyle = PALETTE.marigold;
    ctx.beginPath();
    ctx.moveTo(3.75, -3.35);
    ctx.quadraticCurveTo(5.2, -3.2, 5.55, -2.65);
    ctx.quadraticCurveTo(5.1, -2.25, 3.65, -2.45);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // Tiny ink eye with pinpoint glint
    ctx.fillStyle = PALETTE.ink;
    ctx.beginPath();
    ctx.arc(3.05, -3.5, 0.36, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = PALETTE.white;
    ctx.beginPath();
    ctx.arc(3.16, -3.62, 0.14, 0, Math.PI * 2);
    ctx.fill();

    ctx.restore();
  }

  function drawDucks(ctx, x, y, scale, t, opts) {
    const s = (scale || 1) * 1.10;
    const scatterT = opts && typeof opts.scatterT === "number" ? opts.scatterT : -1;
    const sc = scatterT >= 0 && scatterT < 1.6 ? Math.sin((scatterT / 1.6) * Math.PI) : 0;

    ctx.save();
    ctx.translate(x, y + 1.0 * s);
    ctx.scale(s, s);

    // Calm gliding trio facing swim direction
    const a1 = t * 0.42;
    const d1x = Math.cos(a1) * (5.0 + sc * 5.2) - 1.5;
    const d1y = Math.sin(a1) * (2.6 + sc * 2.8) + 2.2;
    const f1 = Math.sin(a1) <= 0 ? 1 : -1;

    const a2 = t * 0.42 - 1.15;
    const d2x = Math.cos(a2) * (6.0 + sc * 6.0) + 1.8;
    const d2y = Math.sin(a2) * (2.9 + sc * 3.0) - 2.4;
    const f2 = Math.sin(a2) <= 0 ? 1 : -1;

    const a3 = t * 0.42 - 2.15;
    const d3x = Math.cos(a3) * (4.4 + sc * 4.6) + 0.5;
    const d3y = Math.sin(a3) * (2.3 + sc * 2.4) - 4.4;
    const f3 = Math.sin(a3) <= 0 ? 1 : -1;

    // Back-to-front painter's order by Y so overlapping ducks look natural
    const list = [
      { x: d1x, y: d1y, f: f1, v: "mallard", ph: t, sc: 1.05 },
      { x: d2x, y: d2y, f: f2, v: "cream", ph: t + 0.7, sc: 0.94 },
      { x: d3x, y: d3y, f: f3, v: "cream", ph: t + 1.4, sc: 0.86 }
    ].sort(function (a, b) { return a.y - b.y; });

    for (let i = 0; i < list.length; i++) {
      const d = list[i];
      _drawSingleDuck(ctx, d.x, d.y, d.f, d.v, d.ph, d.sc);
    }

    ctx.restore();
  }

  function drawKite(ctx, x, y, scale, t, opts) {
    const s = (scale || 1) * 1.21;
    const sway = Math.sin(t * 1.45) * 3.2;
    const bob = Math.cos(t * 2.1) * 1.5;
    const tilt = Math.sin(t * 1.45) * 0.22 - 0.18;

    const anchorX = -8.5;
    const anchorY = 10.5;
    const kx = 1.5 + sway;
    const ky = -5.5 + bob;

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // Far-offset ground shadow
    ctx.save();
    ctx.translate(kx + 8.5, ky + 12.8);
    ctx.rotate(tilt);
    ctx.scale(0.85, 0.55);
    ctx.fillStyle = "rgba(28, 26, 38, 0.18)";
    ctx.beginPath();
    ctx.moveTo(0, -5.2);
    ctx.lineTo(4.0, -0.5);
    ctx.lineTo(0, 5.2);
    ctx.lineTo(-4.0, -0.5);
    ctx.closePath();
    ctx.fill();
    ctx.restore();

    // Taut string to ground anchor
    ctx.strokeStyle = _isLowLight(opts) ? "rgba(244, 231, 207, 0.65)" : "rgba(28, 26, 38, 0.48)";
    ctx.lineWidth = 0.48;
    ctx.beginPath();
    ctx.moveTo(anchorX, anchorY);
    ctx.quadraticCurveTo(anchorX + 3.5, anchorY - 4.0, kx, ky + 1.0);
    ctx.stroke();

    // Tiny ground anchor peg / flyer dot
    ctx.fillStyle = PALETTE.coral;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.55;
    ctx.beginPath();
    ctx.arc(anchorX, anchorY, 1.3, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // Sinuous bow tail
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.52;
    const tailPts = [];
    for (let i = 0; i <= 5; i++) {
      const f = i / 5;
      const tx = kx - Math.sin(tilt) * 4.8 - f * 4.2 + Math.sin(t * 4.6 - f * 3.8) * (1.2 + f * 1.4);
      const ty = ky + Math.cos(tilt) * 4.8 + f * 9.5 + Math.cos(t * 3.2 - f * 2.8) * 0.5;
      tailPts.push([tx, ty]);
    }
    ctx.beginPath();
    ctx.moveTo(tailPts[0][0], tailPts[0][1]);
    for (let i = 1; i < tailPts.length; i++) {
      ctx.lineTo(tailPts[i][0], tailPts[i][1]);
    }
    ctx.stroke();

    // Colorful tail bows
    const bowCols = [PALETTE.marigold, PALETTE.teal, PALETTE.cream, PALETTE.coral];
    for (let i = 1; i < tailPts.length; i++) {
      const [bx, by] = tailPts[i];
      ctx.fillStyle = bowCols[i % bowCols.length];
      ctx.strokeStyle = PALETTE.ink;
      ctx.lineWidth = 0.42;
      ctx.beginPath();
      ctx.moveTo(bx, by);
      ctx.lineTo(bx - 1.5, by - 0.8);
      ctx.lineTo(bx - 1.5, by + 0.8);
      ctx.closePath();
      ctx.moveTo(bx, by);
      ctx.lineTo(bx + 1.5, by - 0.8);
      ctx.lineTo(bx + 1.5, by + 0.8);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
    }

    // Kite diamond (~9 px span × 11 px tall)
    ctx.save();
    ctx.translate(kx, ky);
    ctx.rotate(tilt);

    const panels = [
      { pts: [[0, -5.6], [4.3, -0.8], [0, -0.8]], fill: PALETTE.coral },
      { pts: [[0, -5.6], [-4.3, -0.8], [0, -0.8]], fill: PALETTE.marigold },
      { pts: [[0, 5.4], [4.3, -0.8], [0, -0.8]], fill: PALETTE.cream },
      { pts: [[0, 5.4], [-4.3, -0.8], [0, -0.8]], fill: PALETTE.teal }
    ];
    for (let i = 0; i < panels.length; i++) {
      const p = panels[i].pts;
      ctx.fillStyle = panels[i].fill;
      ctx.beginPath();
      ctx.moveTo(p[0][0], p[0][1]);
      ctx.lineTo(p[1][0], p[1][1]);
      ctx.lineTo(p[2][0], p[2][1]);
      ctx.closePath();
      ctx.fill();
    }

    // Outer ink + cross-spars
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.68;
    ctx.beginPath();
    ctx.moveTo(0, -5.6);
    ctx.lineTo(4.3, -0.8);
    ctx.lineTo(0, 5.4);
    ctx.lineTo(-4.3, -0.8);
    ctx.closePath();
    ctx.moveTo(0, -5.6);
    ctx.lineTo(0, 5.4);
    ctx.moveTo(-4.3, -0.8);
    ctx.lineTo(4.3, -0.8);
    ctx.stroke();

    ctx.restore();
    ctx.restore();
  }

  function _drawFlappingBird(ctx, x, y, span, flap, inkCol, fillCol, isShadow) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(-0.18);
    const wingY = Math.sin(flap) * span * 0.42;
    const sweep = span * 0.22;

    if (isShadow) {
      ctx.strokeStyle = "rgba(28, 26, 38, 0.20)";
      ctx.lineWidth = Math.max(0.55, span * 0.16);
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(-span * 0.5, wingY + sweep);
      ctx.quadraticCurveTo(-span * 0.18, wingY * 0.2, 0, 0);
      ctx.quadraticCurveTo(span * 0.18, wingY * 0.2, span * 0.5, wingY + sweep);
      ctx.stroke();
    } else {
      ctx.strokeStyle = inkCol;
      ctx.lineWidth = Math.max(0.65, span * 0.19);
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.beginPath();
      ctx.moveTo(-span * 0.5, wingY + sweep);
      ctx.quadraticCurveTo(-span * 0.18, -0.5 + wingY * 0.18, 0, -0.2);
      ctx.quadraticCurveTo(span * 0.18, -0.5 + wingY * 0.18, span * 0.5, wingY + sweep);
      ctx.stroke();

      if (fillCol) {
        ctx.strokeStyle = fillCol;
        ctx.lineWidth = Math.max(0.35, span * 0.08);
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  function drawBirdFlock(ctx, x, y, scale, t, opts) {
    const s = (scale || 1) * 1.10;
    const birds = [
      { ox: 6.5, oy: -0.5, span: 6.8, ph: 0.0 },
      { ox: 0.5, oy: -5.4, span: 6.0, ph: 1.1 },
      { ox: -5.8, oy: -8.6, span: 5.5, ph: 2.3 },
      { ox: 1.2, oy: 4.9, span: 6.2, ph: 0.7 },
      { ox: -4.8, oy: 8.2, span: 5.4, ph: 1.9 },
      { ox: -9.8, oy: -1.8, span: 5.2, ph: 3.1 }
    ];
    const mode = _mode(opts);
    const ink = mode === "night" ? "#CBD5E1" : PALETTE.ink;
    const glideX = Math.sin(t * 0.7) * 2.5;
    const glideY = Math.cos(t * 0.7) * 1.4;

    ctx.save();
    ctx.translate(x + glideX * s, y + glideY * s);
    ctx.scale(s, s);

    // Offset ground shadows first
    for (let i = 0; i < birds.length; i++) {
      const b = birds[i];
      _drawFlappingBird(
        ctx,
        b.ox + 5.2,
        b.oy + 6.4,
        b.span * 0.92,
        t * 5.2 + b.ph,
        ink,
        null,
        true
      );
    }
    // Birds
    for (let i = 0; i < birds.length; i++) {
      const b = birds[i];
      const by = b.oy + Math.sin(t * 2.2 + b.ph) * 0.8;
      _drawFlappingBird(
        ctx,
        b.ox,
        by,
        b.span,
        t * 5.2 + b.ph,
        ink,
        PALETTE.cream,
        false
      );
    }

    ctx.restore();
  }

  function drawFountainShimmer(ctx, x, y, scale, t, opts) {
    const s = scale || 1;
    const mode = _mode(opts);

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // 3 staggered concentric splash rings
    for (let i = 0; i < 3; i++) {
      const p = (t * 0.85 + i / 3) % 1;
      const rx = 2.5 + p * 10.5;
      const ry = 1.9 + p * 7.8;
      ctx.strokeStyle = `rgba(255, 250, 240, ${(1 - p) * 0.65})`;
      ctx.lineWidth = Math.max(0.4, 0.72 * (1 - p * 0.4));
      ctx.beginPath();
      ctx.ellipse(0, 0.8, rx, ry, 0, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Center white foam cushion
    const pulse = 1 + Math.sin(t * 5.0) * 0.08;
    ctx.fillStyle = "rgba(255, 255, 255, 0.55)";
    ctx.beginPath();
    ctx.ellipse(0, 0.2, 3.3 * pulse, 2.3 * pulse, 0, 0, Math.PI * 2);
    ctx.fill();

    // 6 graceful parabolic water spray arcs + rising droplets
    for (let i = 0; i < 6; i++) {
      const ang = (i / 6) * Math.PI * 2 + 0.25;
      const endX = Math.cos(ang) * 7.8;
      const endY = Math.sin(ang) * 5.2 + 1.0;
      const midX = endX * 0.5;
      const midY = Math.sin(ang) * 2.2 - 6.8;

      ctx.strokeStyle = mode === "night" ? "rgba(186, 230, 253, 0.78)" : "rgba(255, 255, 255, 0.85)";
      ctx.lineWidth = 0.68;
      ctx.beginPath();
      ctx.moveTo(0, -1.2);
      ctx.quadraticCurveTo(midX, midY, endX, endY);
      ctx.stroke();

      // Animated droplet traveling along each arc
      const u = (t * 1.45 + i * 0.17) % 1;
      const iu = 1 - u;
      const dx = iu * iu * 0 + 2 * iu * u * midX + u * u * endX;
      const dy = iu * iu * -1.2 + 2 * iu * u * midY + u * u * endY;
      ctx.fillStyle = PALETTE.white;
      ctx.beginPath();
      ctx.arc(dx, dy, 0.75, 0, Math.PI * 2);
      ctx.fill();
    }

    // Center plume jet
    const jetH = 6.2 + Math.sin(t * 7.2) * 1.2;
    ctx.strokeStyle = PALETTE.white;
    ctx.lineWidth = 1.0;
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(0, -jetH);
    ctx.stroke();

    // Prism / sunlight sparkles
    const sparkles = [
      { sx: -6.2, sy: -2.0, ph: 0.0 },
      { sx: 5.8, sy: -3.2, ph: 1.5 },
      { sx: 0.5, sy: -jetH - 0.8, ph: 0.7 },
      { sx: -2.8, sy: 4.5, ph: 2.3 },
      { sx: 4.2, sy: 3.4, ph: 3.0 }
    ];
    for (let i = 0; i < sparkles.length; i++) {
      const sp = sparkles[i];
      const a = 0.25 + 0.75 * Math.pow(0.5 + 0.5 * Math.sin(t * 4.2 + sp.ph), 2);
      const col = i === 1 && mode === "day" ? "#BAE6FD" : i === 2 ? PALETTE.cream : PALETTE.white;
      _drawSparkle(ctx, sp.sx, sp.sy, 1.55 * (0.65 + 0.35 * a), col, a);
    }

    ctx.restore();
  }

  function drawHotAirBalloon(ctx, x, y, scale, t, opts) {
    const s = (scale || 1) * 1.21;
    const mode = _mode(opts);
    const bob = Math.sin(t * 0.9) * 1.6;
    const sway = Math.sin(t * 0.55) * 0.05;

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // Far-offset ground shadow (slight drift opposite sun)
    ctx.fillStyle = "rgba(28, 26, 38, 0.16)";
    ctx.beginPath();
    ctx.ellipse(9.0, 10.6, 5.8, 3.3, -0.15, 0, Math.PI * 2);
    ctx.fill();

    ctx.translate(-1.2, bob - 0.8);
    ctx.rotate(sway);

    // Rigging cables to wicker basket
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.48;
    ctx.beginPath();
    ctx.moveTo(-2.0, 4.9);
    ctx.lineTo(-1.5, 8.0);
    ctx.moveTo(2.0, 4.9);
    ctx.lineTo(1.5, 8.0);
    ctx.stroke();

    // Tiny wicker basket
    ctx.fillStyle = PALETTE.brown;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.6;
    _roundRect(ctx, -2.1, 7.8, 4.2, 3.0, 0.7);
    ctx.fill();
    ctx.stroke();
    // Basket rim band
    ctx.fillStyle = PALETTE.brownDark;
    ctx.fillRect(-2.1, 7.8, 4.2, 0.72);

    // Teardrop envelope clip path (~15.5 px wide × 17 px tall)
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(-2.5, 5.1);
    ctx.bezierCurveTo(-5.0, 2.2, -8.2, -0.5, -7.8, -4.6);
    ctx.bezierCurveTo(-7.3, -9.8, -3.5, -12.0, 0, -12.0);
    ctx.bezierCurveTo(3.5, -12.0, 7.3, -9.8, 7.8, -4.6);
    ctx.bezierCurveTo(8.2, -0.5, 5.0, 2.2, 2.5, 5.1);
    ctx.closePath();
    ctx.clip();

    // Base cream fill
    ctx.fillStyle = PALETTE.parchment;
    ctx.fillRect(-9, -13, 18, 19);

    // Colored vertical gores
    const gores = [
      { cx: -6.2, rx: 2.2, col: PALETTE.teal },
      { cx: -3.2, rx: 2.0, col: PALETTE.coral },
      { cx: 0.0, rx: 2.1, col: PALETTE.marigold },
      { cx: 3.2, rx: 2.0, col: PALETTE.coral },
      { cx: 6.2, rx: 2.2, col: PALETTE.teal }
    ];
    for (let i = 0; i < gores.length; i++) {
      const g = gores[i];
      ctx.fillStyle = g.col;
      ctx.beginPath();
      ctx.ellipse(g.cx, -3.2, g.rx, 10.6, 0, 0, Math.PI * 2);
      ctx.fill();
    }

    // Center cream accent belly band
    ctx.fillStyle = "rgba(255, 244, 221, 0.85)";
    ctx.fillRect(-9, -3.8, 18, 2.4);

    // Ink gore seams
    ctx.strokeStyle = "rgba(28, 26, 38, 0.42)";
    ctx.lineWidth = 0.42;
    for (let i = -2; i <= 2; i++) {
      ctx.beginPath();
      ctx.moveTo(0, -12.0);
      ctx.quadraticCurveTo(i * 3.1, -3.6, i * 1.15, 5.2);
      ctx.stroke();
    }

    // Subtle cel highlight on sunlit left side (no burner glow)
    ctx.fillStyle = mode === "night" ? "rgba(255,255,255,0.08)" : "rgba(255,255,255,0.20)";
    ctx.beginPath();
    ctx.ellipse(-3.6, -5.8, 1.9, 4.0, -0.35, 0, Math.PI * 2);
    ctx.fill();

    ctx.restore();

    // Crisp outer ink outline
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.75;
    ctx.beginPath();
    ctx.moveTo(-2.5, 5.1);
    ctx.bezierCurveTo(-5.0, 2.2, -8.2, -0.5, -7.8, -4.6);
    ctx.bezierCurveTo(-7.3, -9.8, -3.5, -12.0, 0, -12.0);
    ctx.bezierCurveTo(3.5, -12.0, 7.3, -9.8, 7.8, -4.6);
    ctx.bezierCurveTo(8.2, -0.5, 5.0, 2.2, 2.5, 5.1);
    ctx.closePath();
    ctx.stroke();

    ctx.restore();
  }

  function drawCyclist(ctx, x, y, scale, t, opts) {
    const s = scale || 1;
    const pedal = t * 7.2;
    const bob = Math.abs(Math.sin(pedal)) * 0.45;

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // Angled soft ground shadow (~15 px long)
    ctx.fillStyle = "rgba(28, 26, 38, 0.24)";
    ctx.beginPath();
    ctx.ellipse(1.2, 4.4, 7.4, 2.2, 0.08, 0, Math.PI * 2);
    ctx.fill();

    // Rear & front wheels
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.95;
    ctx.beginPath();
    ctx.arc(-4.7, 2.4, 2.65, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(4.7, 2.4, 2.65, 0, Math.PI * 2);
    ctx.stroke();

    // Subtle wheel rim highlight
    ctx.strokeStyle = PALETTE.cream;
    ctx.lineWidth = 0.35;
    ctx.beginPath();
    ctx.arc(-4.7, 2.4, 1.8, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(4.7, 2.4, 1.8, 0, Math.PI * 2);
    ctx.stroke();

    // Bicycle frame (bright coastal teal)
    ctx.strokeStyle = PALETTE.teal;
    ctx.lineWidth = 1.05;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.moveTo(-4.7, 2.4);
    ctx.lineTo(-0.5, 2.4);
    ctx.lineTo(3.4, -1.3);
    ctx.lineTo(-1.8, -1.3);
    ctx.closePath();
    ctx.moveTo(4.7, 2.4);
    ctx.lineTo(3.2, -2.5);
    ctx.lineTo(4.5, -2.9);
    ctx.stroke();

    // Pedaling leg
    const px = -0.3 + Math.cos(pedal) * 1.4;
    const py = 2.0 + Math.sin(pedal) * 1.4;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 1.15;
    ctx.beginPath();
    ctx.moveTo(-2.1, -2.2 - bob);
    ctx.lineTo(0.2, 0.2 - bob * 0.5);
    ctx.lineTo(px, py);
    ctx.stroke();

    // Leaning rider torso (bright coral jersey)
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 2.9;
    ctx.beginPath();
    ctx.moveTo(-2.1, -2.3 - bob);
    ctx.lineTo(1.1, -4.9 - bob);
    ctx.stroke();
    ctx.strokeStyle = PALETTE.coral;
    ctx.lineWidth = 1.9;
    ctx.stroke();

    // Arms reaching handlebars
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.9;
    ctx.beginPath();
    ctx.moveTo(1.0, -4.7 - bob);
    ctx.lineTo(4.0, -2.7);
    ctx.stroke();

    // Head + bright marigold helmet
    ctx.fillStyle = "#F5D0A9";
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.55;
    ctx.beginPath();
    ctx.arc(1.9, -6.1 - bob, 1.45, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = PALETTE.marigold;
    ctx.beginPath();
    ctx.arc(1.85, -6.45 - bob, 1.65, Math.PI, Math.PI * 2.05);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // tiny front headlamp dot at dusk/night
    if (_isLowLight(opts)) {
      ctx.fillStyle = PALETTE.cream;
      ctx.beginPath();
      ctx.arc(5.1, -1.6, 0.85, 0, Math.PI * 2);
      ctx.fill();
      const hg = ctx.createLinearGradient(5.2, -1.6, 13, -1.6);
      hg.addColorStop(0, "rgba(255,244,221,0.55)");
      hg.addColorStop(1, "rgba(255,244,221,0)");
      ctx.fillStyle = hg;
      ctx.beginPath();
      ctx.moveTo(5.1, -1.6);
      ctx.lineTo(13.2, -4.2);
      ctx.lineTo(13.2, 1.0);
      ctx.closePath();
      ctx.fill();
    }

    ctx.restore();
  }

  function drawJogger(ctx, x, y, scale, t, opts) {
    const s = scale || 1;
    const stride = t * 7.8;
    const swing = Math.sin(stride);
    const bounce = Math.abs(Math.cos(stride)) * 1.1;

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // Soft ground shadow
    ctx.fillStyle = "rgba(28, 26, 38, 0.24)";
    ctx.beginPath();
    ctx.ellipse(0.9, 5.2, 4.1 - bounce * 0.4, 1.5, 0.08, 0, Math.PI * 2);
    ctx.fill();

    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    // Back arm (drawn BEHIND torso, shaded slightly darker, opposite swing)
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 1.65;
    ctx.beginPath();
    ctx.moveTo(0.65, -2.6 - bounce);
    ctx.lineTo(0.65 - swing * 1.4, -1.2 - bounce);
    ctx.lineTo(1.45 - swing * 2.2, -1.5 - bounce);
    ctx.stroke();
    ctx.strokeStyle = "#DCA97C";
    ctx.lineWidth = 0.95;
    ctx.stroke();

    // Back leg
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 1.45;
    ctx.beginPath();
    ctx.moveTo(-0.2, 0.2 - bounce);
    ctx.lineTo(-0.4 - swing * 2.1, 2.8 - bounce * 0.4);
    ctx.lineTo(-1.3 - swing * 3.1, 4.6);
    ctx.stroke();

    // Back shoe
    ctx.fillStyle = PALETTE.cream;
    ctx.fillRect(-1.8 - swing * 3.1, 4.1, 1.6, 0.9);

    // Front leg
    ctx.strokeStyle = PALETTE.navy;
    ctx.lineWidth = 1.35;
    ctx.beginPath();
    ctx.moveTo(0.1, 0.2 - bounce);
    ctx.lineTo(0.9 + swing * 2.2, 2.7 - bounce * 0.4);
    ctx.lineTo(0.4 + swing * 3.2, 4.6);
    ctx.stroke();

    // Front shoe
    ctx.fillStyle = PALETTE.cream;
    ctx.fillRect(0.0 + swing * 3.2, 4.1, 1.6, 0.9);

    // Forward-leaning torso (bright marigold/teal shirt)
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 3.2;
    ctx.beginPath();
    ctx.moveTo(-0.2, 0.1 - bounce);
    ctx.lineTo(1.0, -3.2 - bounce);
    ctx.stroke();
    ctx.strokeStyle = _isLowLight(opts) ? PALETTE.gold : PALETTE.teal;
    ctx.lineWidth = 2.2;
    ctx.stroke();

    // Front arm (drawn IN FRONT of torso, bent runner elbow, opposite back arm)
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 1.7;
    ctx.beginPath();
    ctx.moveTo(0.45, -2.5 - bounce);
    ctx.lineTo(0.45 + swing * 1.4, -1.1 - bounce);
    ctx.lineTo(1.55 + swing * 2.2, -1.4 - bounce);
    ctx.stroke();
    ctx.strokeStyle = "#F5D0A9";
    ctx.lineWidth = 1.0;
    ctx.stroke();

    // Head + coral cap visor
    ctx.fillStyle = "#F5D0A9";
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.58;
    ctx.beginPath();
    ctx.arc(1.5, -4.9 - bounce, 1.65, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // Coral headband / cap visor
    ctx.fillStyle = PALETTE.coral;
    ctx.beginPath();
    ctx.arc(1.45, -5.2 - bounce, 1.7, Math.PI * 1.05, Math.PI * 2.02);
    ctx.lineTo(3.4, -5.0 - bounce);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    ctx.restore();
  }

  // -------------------------------------------------------------------------
  // 2. COASTAL & WATERFRONT DRAWERS (Pensacola-Ready)
  // -------------------------------------------------------------------------

  function _drawGull(ctx, x, y, span, angle, isShadow) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    if (isShadow) {
      ctx.strokeStyle = "rgba(28, 26, 38, 0.16)";
      ctx.lineWidth = 0.9;
      ctx.beginPath();
      ctx.moveTo(-span * 0.5, 1.6);
      ctx.quadraticCurveTo(-span * 0.2, -1.4, 0, 0);
      ctx.quadraticCurveTo(span * 0.2, -1.4, span * 0.5, 1.6);
      ctx.stroke();
    } else {
      // Ink wing silhouette
      ctx.strokeStyle = PALETTE.ink;
      ctx.lineWidth = 1.65;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(-span * 0.5, 1.6);
      ctx.quadraticCurveTo(-span * 0.22, -1.8, 0, -0.2);
      ctx.quadraticCurveTo(span * 0.22, -1.8, span * 0.5, 1.6);
      ctx.stroke();

      // White inner wings
      ctx.strokeStyle = PALETTE.white;
      ctx.lineWidth = 1.0;
      ctx.beginPath();
      ctx.moveTo(-span * 0.36, 0.7);
      ctx.quadraticCurveTo(-span * 0.18, -1.45, 0, -0.2);
      ctx.quadraticCurveTo(span * 0.18, -1.45, span * 0.36, 0.7);
      ctx.stroke();
    }
    ctx.restore();
  }

  // 3 banking coastal seagulls with crisp ink outlines, white inner wings & shoreline shadows.
  function drawCoastalBirds(ctx, x, y, scale, t, _opts) {
    const s = (scale || 1) * 1.21;
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    const gulls = [
      { ox: -5.8, oy: -4.4, span: 9.2, rx: 3.1, ry: 1.9, sp: 0.90, ph: 0.0 },
      { ox: 6.4, oy: -1.6, span: 7.8, rx: 2.8, ry: 1.7, sp: 0.80, ph: 2.1 },
      { ox: -0.6, oy: 5.2, span: 8.4, rx: 2.6, ry: 1.6, sp: 0.95, ph: 4.0 }
    ];

    // Far-offset shadows on shoreline/water
    for (let i = 0; i < gulls.length; i++) {
      const g = gulls[i];
      const gx = g.ox + Math.cos(t * g.sp + g.ph) * g.rx;
      const gy = g.oy + Math.sin(t * g.sp + g.ph) * g.ry;
      const tilt = Math.sin(t * g.sp + g.ph) * 0.24;
      _drawGull(ctx, gx + 4.4, gy + 6.2, g.span * 0.92, tilt, true);
    }

    // Gulls
    for (let i = 0; i < gulls.length; i++) {
      const g = gulls[i];
      const gx = g.ox + Math.cos(t * g.sp + g.ph) * g.rx;
      const gy = g.oy + Math.sin(t * g.sp + g.ph) * g.ry;
      const tilt = Math.sin(t * g.sp + g.ph) * 0.24;
      _drawGull(ctx, gx, gy, g.span, tilt, false);
    }

    ctx.restore();
  }

  function drawDolphin(ctx, x, y, scale, t, _opts) {
    const s = (scale || 1) * 1.21;
    // Smooth surfacing cycle: 0..0.62 arc above water, 0.62..1.0 ring fade
    const cycle = (t * 0.48) % 1;
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // Concentric foam rings
    for (let i = 0; i < 2; i++) {
      const rp = (cycle + i * 0.22) % 1;
      ctx.strokeStyle = `rgba(255, 250, 240, ${(1 - rp) * 0.72})`;
      ctx.lineWidth = 0.75 * (1 - rp * 0.35);
      ctx.beginPath();
      ctx.ellipse(-2 + rp * 5, 1.8, 3.0 + rp * 9.5, 1.8 + rp * 5.2, 0, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Subtle underwater shadow silhouette
    const subX = -7 + cycle * 15;
    ctx.fillStyle = "rgba(28, 26, 38, 0.22)";
    ctx.beginPath();
    ctx.ellipse(subX, 3.6, 5.2, 1.6, -0.1, 0, Math.PI * 2);
    ctx.fill();

    if (cycle < 0.72) {
      const p = cycle / 0.72;
      const arch = Math.sin(p * Math.PI);
      const dx = -5.5 + p * 11.0;
      const dy = 2.0 - arch * 4.0;
      const rot = (p - 0.5) * 0.9;

      ctx.save();
      ctx.beginPath();
      ctx.rect(-18, -14, 36, 16.4); // Clip cleanly at waterline
      ctx.clip();

      ctx.translate(dx, dy);
      ctx.rotate(rot);

      // Arcing slate-blue back
      ctx.fillStyle = "#4A6FA5";
      ctx.strokeStyle = PALETTE.ink;
      ctx.lineWidth = 0.68;
      ctx.beginPath();
      ctx.moveTo(-6.2, 3.0);
      ctx.quadraticCurveTo(-1.5, -2.5, 6.2, 1.4);
      ctx.quadraticCurveTo(0.8, 1.8, -6.2, 3.0);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // Highlight stripe along back
      ctx.strokeStyle = "rgba(219, 234, 254, 0.75)";
      ctx.lineWidth = 0.65;
      ctx.beginPath();
      ctx.moveTo(-3.8, 0.4);
      ctx.quadraticCurveTo(0.2, -0.9, 3.8, 0.6);
      ctx.stroke();

      // Curved dorsal fin
      ctx.fillStyle = "#3B5998";
      ctx.strokeStyle = PALETTE.ink;
      ctx.lineWidth = 0.65;
      ctx.beginPath();
      ctx.moveTo(-1.5, -0.6);
      ctx.quadraticCurveTo(-2.2, -4.6, -4.2, -4.0);
      ctx.quadraticCurveTo(-2.0, -2.0, 0.9, -0.6);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      ctx.restore();

      // Waterline foam splash & tiny droplets at entry/exit
      if (p < 0.28 || p > 0.72) {
        const sp = p < 0.28 ? p / 0.28 : (1 - p) / 0.28;
        ctx.fillStyle = `rgba(255, 255, 255, ${0.85 * sp})`;
        for (let i = 0; i < 4; i++) {
          const sx = dx + (i - 1.5) * 2.2;
          const sy = 1.6 - Math.sin(i * 1.4 + sp * 3) * 2.2 * sp;
          ctx.beginPath();
          ctx.arc(sx, sy, 0.75, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }

    ctx.restore();
  }

  function drawCoastalBoats(ctx, x, y, scale, t, _opts) {
    const s = (scale || 1) * 1.21;
    const bob1 = Math.sin(t * 1.8) * 0.5;
    const bob2 = Math.sin(t * 2.2 + 1.4) * 0.4;
    const wp = (t * 0.6) % 1;

    ctx.save();
    // Slight downward shift keeps the sloop mast clear of the 4× canvas top edge
    ctx.translate(x, y + 2.2 * s);
    ctx.scale(s, s);

    // 1. Miniature triangular-sail sloop (upper-left)
    ctx.save();
    ctx.translate(-5.5, -1.5 + bob1);
    ctx.rotate(-0.18 + Math.sin(t * 1.2) * 0.04);

    // V-wake
    ctx.strokeStyle = `rgba(255, 250, 240, ${0.68 * (1 - wp * 0.5)})`;
    ctx.lineWidth = 0.62;
    ctx.beginPath();
    ctx.moveTo(-6.2, 1.5);
    ctx.lineTo(-12.5 - wp * 2.5, -1.8);
    ctx.moveTo(-6.2, 1.5);
    ctx.lineTo(-12.5 - wp * 2.5, 4.8);
    ctx.stroke();

    // Hull shadow
    ctx.fillStyle = "rgba(28, 26, 38, 0.22)";
    ctx.beginPath();
    ctx.ellipse(0.6, 3.0, 6.2, 2.0, 0, 0, Math.PI * 2);
    ctx.fill();

    // Hull (cream with terracotta stripe)
    ctx.fillStyle = PALETTE.cream;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.72;
    ctx.beginPath();
    ctx.moveTo(-6.0, 1.0);
    ctx.lineTo(5.8, 1.0);
    ctx.lineTo(7.4, -0.5);
    ctx.lineTo(-5.0, -0.5);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = PALETTE.terracotta;
    ctx.fillRect(-5.0, 0.2, 10.6, 0.7);

    // Mast & billowing triangular mainsail + jib
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.68;
    ctx.beginPath();
    ctx.moveTo(0.2, -0.4);
    ctx.lineTo(0.2, -12.2);
    ctx.stroke();

    ctx.fillStyle = PALETTE.white;
    ctx.beginPath();
    ctx.moveTo(0.2, -11.8);
    ctx.quadraticCurveTo(-5.6, -6.2, -5.0, -1.2);
    ctx.lineTo(0.2, -1.2);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = PALETTE.parchment;
    ctx.beginPath();
    ctx.moveTo(0.4, -10.0);
    ctx.lineTo(5.4, -1.2);
    ctx.lineTo(0.4, -1.2);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    ctx.restore();

    // 2. Touring kayak (lower-right) with alternating paddle dip ripples
    ctx.save();
    ctx.translate(7.5, 6.2 + bob2);
    ctx.rotate(-0.26);

    const padSide = Math.sin(t * 4.4);
    const pr = (t * 1.4) % 1;
    // Paddle dip ripple
    ctx.strokeStyle = `rgba(255, 250, 240, ${0.72 * (1 - pr)})`;
    ctx.lineWidth = 0.5;
    ctx.beginPath();
    ctx.ellipse(0.4, padSide > 0 ? 3.2 : -3.2, 1.0 + pr * 2.4, 0.7 + pr * 1.5, 0, 0, Math.PI * 2);
    ctx.stroke();

    // Kayak hull
    ctx.fillStyle = PALETTE.marigold;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.68;
    ctx.beginPath();
    ctx.moveTo(-6.6, 0);
    ctx.quadraticCurveTo(0, -2.0, 6.6, 0);
    ctx.quadraticCurveTo(0, 2.0, -6.6, 0);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // Paddler helmet & double-blade paddle
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.65;
    ctx.beginPath();
    ctx.moveTo(-0.3, -3.5 + padSide * 0.8);
    ctx.lineTo(0.5, 3.5 + padSide * 0.8);
    ctx.stroke();

    ctx.fillStyle = PALETTE.coral;
    ctx.beginPath();
    ctx.arc(0, 0, 1.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    ctx.restore();
    ctx.restore();
  }

  function _drawDeltaJet(ctx, x, y, jetScale, isShadow) {
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(jetScale, jetScale);
    if (isShadow) {
      ctx.fillStyle = "rgba(28, 26, 38, 0.16)";
      ctx.beginPath();
      ctx.moveTo(4.6, 0);
      ctx.lineTo(-2.6, -3.2);
      ctx.lineTo(-1.4, -0.8);
      ctx.lineTo(-3.4, -1.5);
      ctx.lineTo(-3.4, 1.5);
      ctx.lineTo(-1.4, 0.8);
      ctx.lineTo(-2.6, 3.2);
      ctx.closePath();
      ctx.fill();
    } else {
      // Swept navy body & wings
      ctx.fillStyle = PALETTE.navy;
      ctx.strokeStyle = PALETTE.ink;
      ctx.lineWidth = 0.55;
      ctx.beginPath();
      ctx.moveTo(4.8, 0);
      ctx.lineTo(1.2, -0.9);
      ctx.lineTo(-2.3, -3.3);
      ctx.lineTo(-3.0, -3.0);
      ctx.lineTo(-1.8, -0.9);
      ctx.lineTo(-3.5, -1.4);
      ctx.lineTo(-3.5, 1.4);
      ctx.lineTo(-1.8, 0.9);
      ctx.lineTo(-3.0, 3.0);
      ctx.lineTo(-2.3, 3.3);
      ctx.lineTo(1.2, 0.9);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      // Gold wingtips & fuselage stripe
      ctx.strokeStyle = PALETTE.gold;
      ctx.lineWidth = 0.65;
      ctx.beginPath();
      ctx.moveTo(-2.5, -3.0);
      ctx.lineTo(-1.9, -2.5);
      ctx.moveTo(-2.5, 3.0);
      ctx.lineTo(-1.9, 2.5);
      ctx.moveTo(-2.0, 0);
      ctx.lineTo(2.4, 0);
      ctx.stroke();

      // Crisp bright canopy
      ctx.fillStyle = "#BAE6FD";
      ctx.beginPath();
      ctx.ellipse(1.5, 0, 1.0, 0.42, 0, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function drawBlueAngels(ctx, x, y, scale, t, _opts) {
    const s = (scale || 1) * 1.265;
    // Tight 6-jet diamond/delta formation
    const formation = [
      { ox: 10.5, oy: 0.0 },   // Lead
      { ox: 5.2, oy: -4.2 },   // Left wing
      { ox: 5.2, oy: 4.2 },    // Right wing
      { ox: -0.2, oy: -8.1 },  // Outer left
      { ox: -0.2, oy: 0.0 },   // Slot
      { ox: -0.2, oy: 8.1 }    // Outer right
    ];
    const bank = Math.sin(t * 1.1) * 0.05;
    const shiftX = Math.sin(t * 1.3) * 1.8;

    ctx.save();
    ctx.translate(x + shiftX * s, y);
    ctx.rotate(-0.22 + bank);
    ctx.scale(s, s);

    // Tapered white smoke trails behind every jet
    for (let i = 0; i < formation.length; i++) {
      const f = formation[i];
      const len = 18 + (i === 0 ? 4 : 0);
      const sg = ctx.createLinearGradient(f.ox - 3.2, f.oy, f.ox - len, f.oy);
      sg.addColorStop(0, "rgba(255, 255, 255, 0.85)");
      sg.addColorStop(0.5, "rgba(255, 255, 255, 0.35)");
      sg.addColorStop(1, "rgba(255, 255, 255, 0)");
      ctx.fillStyle = sg;
      ctx.beginPath();
      ctx.moveTo(f.ox - 3.0, f.oy - 0.55);
      ctx.lineTo(f.ox - len, f.oy - 1.9);
      ctx.lineTo(f.ox - len, f.oy + 1.9);
      ctx.lineTo(f.ox - 3.0, f.oy + 0.55);
      ctx.closePath();
      ctx.fill();
    }

    // Far-offset ground shadows
    for (let i = 0; i < formation.length; i++) {
      const f = formation[i];
      _drawDeltaJet(ctx, f.ox + 4.8, f.oy + 6.5, 0.92, true);
    }

    // Jets
    for (let i = 0; i < formation.length; i++) {
      const f = formation[i];
      _drawDeltaJet(ctx, f.ox, f.oy, 0.96, false);
    }

    ctx.restore();
  }

  // -------------------------------------------------------------------------
  // 3. RIVERFRONT DRAWER (Chattanooga-Ready)
  // -------------------------------------------------------------------------

  function drawPaddlewheeler(ctx, x, y, scale, t, _opts) {
    const s = (scale || 1) * 1.21;
    const wheelAng = t * 4.5;
    const bob = Math.sin(t * 1.5) * 0.45;

    ctx.save();
    ctx.translate(x, y);
    ctx.scale(s, s);

    // Boat
    ctx.save();
    ctx.translate(-1.2, -1.5 + bob);
    ctx.rotate(-0.14);

    // Frothy stern wake
    const wp = (t * 0.85) % 1;
    ctx.fillStyle = `rgba(255, 250, 240, ${0.58 * (1 - wp * 0.5)})`;
    ctx.beginPath();
    ctx.ellipse(-13.8 - wp * 3.5, 0.2, 4.2 + wp * 2.0, 2.2 + wp * 1.0, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "rgba(255, 250, 240, 0.48)";
    ctx.lineWidth = 0.55;
    ctx.beginPath();
    ctx.moveTo(-10.5, -2.5);
    ctx.lineTo(-18.5, -5.2);
    ctx.moveTo(-10.5, 2.8);
    ctx.lineTo(-18.5, 5.4);
    ctx.stroke();

    // Shadow
    ctx.fillStyle = "rgba(28, 26, 38, 0.24)";
    ctx.beginPath();
    ctx.ellipse(0.5, 4.4, 12.2, 3.6, 0, 0, Math.PI * 2);
    ctx.fill();

    // Hull (cream with coral lower trim)
    ctx.fillStyle = PALETTE.cream;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.72;
    ctx.beginPath();
    ctx.moveTo(-10.2, 3.2);
    ctx.lineTo(9.4, 3.2);
    ctx.lineTo(12.2, 0.4);
    ctx.lineTo(-10.2, 0.4);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = PALETTE.coral;
    ctx.fillRect(-10.0, 2.0, 19.6, 1.0);

    // Upper passenger deck
    ctx.fillStyle = PALETTE.white;
    _roundRect(ctx, -7.8, -2.9, 14.5, 3.3, 0.6);
    ctx.fill();
    ctx.stroke();

    // Tiny cabin windows
    ctx.fillStyle = PALETTE.slate;
    for (let i = 0; i < 6; i++) {
      ctx.fillRect(-6.6 + i * 2.1, -1.9, 1.2, 1.3);
    }

    // Pilothouse
    ctx.fillStyle = PALETTE.parchment;
    _roundRect(ctx, 1.8, -5.2, 3.5, 2.3, 0.4);
    ctx.fill();
    ctx.stroke();

    // Twin dark smokestacks
    ctx.fillStyle = PALETTE.ink;
    ctx.fillRect(-0.8, -7.6, 1.4, 4.8);
    ctx.fillRect(5.2, -7.2, 1.3, 4.4);

    // Drifting white steam puffs
    for (let i = 0; i < 4; i++) {
      const p = (t * 0.62 + i / 4) % 1;
      const sx = -0.1 - p * 11.5;
      const sy = -8.2 - p * 3.8 + Math.sin(t * 2 + i) * 0.5;
      ctx.fillStyle = `rgba(255, 255, 255, ${(1 - p) * 0.72})`;
      ctx.beginPath();
      ctx.arc(sx, sy, 1.1 + p * 2.4, 0, Math.PI * 2);
      ctx.fill();
    }

    // Animated red stern paddlewheel
    ctx.save();
    ctx.translate(-11.2, 0.8);
    ctx.fillStyle = PALETTE.coral;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.62;
    ctx.beginPath();
    ctx.arc(0, 0, 2.9, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    ctx.strokeStyle = PALETTE.cream;
    ctx.lineWidth = 0.52;
    for (let i = 0; i < 6; i++) {
      const a = wheelAng + (i * Math.PI) / 3;
      ctx.beginPath();
      ctx.moveTo(0, 0);
      ctx.lineTo(Math.cos(a) * 2.6, Math.sin(a) * 2.6);
      ctx.stroke();
    }
    ctx.restore();
    ctx.restore();

    // Small nearby river kayak (lower right)
    ctx.save();
    ctx.translate(10.5, 8.8 - bob * 0.8);
    ctx.rotate(-0.2);
    ctx.fillStyle = PALETTE.teal;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.6;
    ctx.beginPath();
    ctx.moveTo(-5.0, 0);
    ctx.quadraticCurveTo(0, -1.6, 5.0, 0);
    ctx.quadraticCurveTo(0, 1.6, -5.0, 0);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = PALETTE.marigold;
    ctx.beginPath();
    ctx.arc(0, 0, 1.0, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    ctx.restore();
  }

  // -------------------------------------------------------------------------
  // 4. ATLANTA SIGNATURE DRAWER (Ready for Stone Mountain Park Expansion)
  // -------------------------------------------------------------------------

  function _drawGondolaCabin(ctx, cx, cy, accentCol) {
    // Slope shadow
    ctx.fillStyle = "rgba(28, 26, 38, 0.18)";
    ctx.beginPath();
    ctx.ellipse(cx + 3.2, cy + 7.2, 4.4, 2.0, 0, 0, Math.PI * 2);
    ctx.fill();

    // Hanger arm from cable down to cabin roof
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.7;
    ctx.beginPath();
    ctx.moveTo(cx, cy - 2.6);
    ctx.lineTo(cx, cy + 0.6);
    ctx.stroke();

    // Trolley pulley wheel
    ctx.fillStyle = PALETTE.slate;
    ctx.beginPath();
    ctx.arc(cx, cy - 2.6, 1.0, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // Cabin body (~10.5 px wide × 6.6 px tall)
    ctx.fillStyle = PALETTE.cream;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.72;
    _roundRect(ctx, cx - 5.2, cy + 0.4, 10.4, 6.4, 1.2);
    ctx.fill();
    ctx.stroke();

    // Colored lower livery band
    ctx.fillStyle = accentCol;
    ctx.fillRect(cx - 4.8, cy + 4.1, 9.6, 2.3);

    // Panoramic window band
    ctx.fillStyle = "#354965";
    ctx.fillRect(cx - 4.4, cy + 1.3, 8.8, 2.2);
    ctx.strokeStyle = PALETTE.cream;
    ctx.lineWidth = 0.45;
    ctx.beginPath();
    ctx.moveTo(cx - 1.5, cy + 1.3);
    ctx.lineTo(cx - 1.5, cy + 3.5);
    ctx.moveTo(cx + 1.5, cy + 1.3);
    ctx.lineTo(cx + 1.5, cy + 3.5);
    ctx.stroke();
  }

  function drawCableCar(ctx, x, y, scale, t, _opts) {
    const s = scale || 1;
    // Counter-moving gondola progress (0..1 back and forth smoothly)
    const p = 0.5 + 0.42 * Math.sin(t * 0.55);

    const x0 = -17.5;
    const y0 = 9.0;
    const x1 = 17.5;
    const y1 = -11.0;

    ctx.save();
    // Slight upward shift keeps the lower red gondola clear of the 4× canvas bottom edge
    ctx.translate(x, y - 2.8 * s);
    ctx.scale(s, s);

    // Support pylons at ends (subtle stone + steel caps)
    ctx.fillStyle = PALETTE.slate;
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.65;
    ctx.beginPath();
    ctx.arc(x0, y0, 1.6, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x1, y1, 1.6, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // Twin taut steel cables
    ctx.strokeStyle = PALETTE.ink;
    ctx.lineWidth = 0.68;
    ctx.beginPath();
    ctx.moveTo(x0, y0 - 1.4);
    ctx.lineTo(x1, y1 - 1.4);
    ctx.moveTo(x0, y0 + 1.4);
    ctx.lineTo(x1, y1 + 1.4);
    ctx.stroke();

    // Gondola 1 (coral/red ascending)
    const c1x = x0 + (x1 - x0) * p;
    const c1y = y0 - 1.4 + (y1 - y0) * p + 2.6;
    // Gondola 2 (gold/cream descending)
    const p2 = 1 - p;
    const c2x = x0 + (x1 - x0) * p2;
    const c2y = y0 + 1.4 + (y1 - y0) * p2 + 2.6;

    _drawGondolaCabin(ctx, c2x, c2y, PALETTE.marigold);
    _drawGondolaCabin(ctx, c1x, c1y, PALETTE.coral);

    ctx.restore();
  }

  const drawers = {
    ghost: drawGhost,
    ducks: drawDucks,
    kite: drawKite,
    birdFlock: drawBirdFlock,
    fountainShimmer: drawFountainShimmer,
    hotAirBalloon: drawHotAirBalloon,
    cyclist: drawCyclist,
    jogger: drawJogger,
    coastalBirds: drawCoastalBirds,
    dolphin: drawDolphin,
    coastalBoats: drawCoastalBoats,
    blueAngels: drawBlueAngels,
    paddlewheeler: drawPaddlewheeler,
    cableCar: drawCableCar
  };

  const FETCH_TIMEOUT_MS = 10000;
  const MAX_VIEWPORT_SPRITES = 16;
  const MAX_VIEWPORT_SPRITES_CLOSE = 28;
  const FAIR_WEATHER_SKIP = new Set(["rain", "storm", "snow"]);

  function pointInRing(px, py, ring) {
    if (!Array.isArray(ring) || ring.length < 3) return true;
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = ring[i][0], yi = ring[i][1];
      const xj = ring[j][0], yj = ring[j][1];
      const hit = ((yi > py) !== (yj > py)) &&
        (px < ((xj - xi) * (py - yi)) / ((yj - yi) || 1e-9) + xi);
      if (hit) inside = !inside;
    }
    return inside;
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
      const opts = signal ? { cache: "default", signal } : { cache: "default" };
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

  function hashSeed(str) {
    let h = 2166136261;
    const s = String(str || "");
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0) / 4294967295;
  }

  function buildPolylineMeta(pts) {
    const segs = [];
    let total = 0;
    for (let i = 1; i < pts.length; i++) {
      const dx = pts[i][0] - pts[i - 1][0];
      const dy = pts[i][1] - pts[i - 1][1];
      const len = Math.hypot(dx, dy);
      if (len > 0.5) {
        segs.push({ x0: pts[i - 1][0], y0: pts[i - 1][1], x1: pts[i][0], y1: pts[i][1], len, acc: total });
        total += len;
      }
    }
    return total > 20 ? { segs, total } : null;
  }

  function samplePolyline(meta, dist) {
    let d = dist % meta.total;
    if (d < 0) d += meta.total;
    for (let i = 0; i < meta.segs.length; i++) {
      const sg = meta.segs[i];
      if (d <= sg.acc + sg.len || i === meta.segs.length - 1) {
        const f = sg.len > 0 ? Math.max(0, Math.min(1, (d - sg.acc) / sg.len)) : 0;
        return {
          px: sg.x0 + (sg.x1 - sg.x0) * f,
          py: sg.y0 + (sg.y1 - sg.y0) * f,
          dx: sg.x1 - sg.x0
        };
      }
    }
    const first = meta.segs[0];
    return { px: first.x0, py: first.y0, dx: first.x1 - first.x0 };
  }

  function spacingOk(placed, sx, sy, minDist) {
    const md2 = minDist * minDist;
    for (let i = 0; i < placed.length; i++) {
      const dx = placed[i][0] - sx;
      const dy = placed[i][1] - sy;
      if (dx * dx + dy * dy < md2) return false;
    }
    return true;
  }

  // Full production GIS-driven ambient life & Easter eggs Leaflet canvas controller.
  function create(options) {
    const opts = options || {};
    const map = opts.map;
    const cityMeta = opts.cityMeta || {};
    const assetsBase = String(opts.assetsBase || "").replace(/\/+$/, "");
    const versionedAssets = Boolean(opts.versionedAssets);
    const onUpdate = typeof opts.onUpdate === "function" ? opts.onUpdate : null;
    if (!map || !assetsBase) return null;

    const maxZ = Number(cityMeta.max_zoom) || 9;
    let enabled = opts.enabled !== false;
    let destroyed = false;
    let isZooming = false;
    let ambientData = null;
    let available = true;
    let phase = (opts.initialAtmosphere && opts.initialAtmosphere.resolvedPhase) || "day";
    let weatherCat = (opts.initialAtmosphere && opts.initialAtmosphere.effectiveCategory) || "clear";
    let rafId = 0;
    let lastTs = 0;
    let elapsed = 0;
    let viewW = 0;
    let viewH = 0;
    let lastRenderedCount = 0;
    let trailActors = [];
    let activeInteractiveTargets = []; // [{ kind, id, sx, sy }]
    const poofTimes = new Map();       // ghost id -> elapsed when clicked
    const scatterTimes = new Map();    // pond id -> elapsed when clicked

    const lifecycleAbort = typeof AbortController !== "undefined" ? new AbortController() : null;
    const lifecycleSignal = lifecycleAbort ? lifecycleAbort.signal : null;

    // Respect user reduced-motion preference
    const motionMq =
      typeof window !== "undefined" && typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)")
        : null;
    let reducedMotion = Boolean(motionMq && motionMq.matches);

    const canvas = document.createElement("canvas");
    canvas.className = "tw-ambient-canvas";
    canvas.setAttribute("aria-hidden", "true");
    const container = map.getContainer();
    container.appendChild(canvas);
    const ctx = canvas.getContext("2d");

    function syncSize() {
      const sz = map.getSize();
      viewW = Math.max(1, sz.x || container.clientWidth || 1);
      viewH = Math.max(1, sz.y || container.clientHeight || 1);
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.round(viewW * dpr);
      canvas.height = Math.round(viewH * dpr);
      canvas.style.width = `${viewW}px`;
      canvas.style.height = `${viewH}px`;
      if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function clearCanvas() {
      if (ctx) ctx.clearRect(0, 0, viewW, viewH);
      activeInteractiveTargets = [];
      lastRenderedCount = 0;
    }

    function toScreen(px, py) {
      const ll = map.unproject([px, py], maxZ);
      const pt = map.latLngToContainerPoint(ll);
      return [pt.x, pt.y];
    }

    function notify(extra) {
      if (!onUpdate) return;
      onUpdate(Object.assign({
        available: available,
        enabled: enabled,
        reducedMotion: reducedMotion,
        renderedCount: lastRenderedCount,
        zoom: map.getZoom(),
        counts: ambientData ? {
          cemeteries: (ambientData.cemeteries || []).length,
          ponds: (ambientData.ponds || []).length,
          parks: (ambientData.parks || []).length,
          fountains: (ambientData.fountains || []).length,
          trails: (ambientData.trails || []).length
        } : null
      }, extra || {}));
    }

    function shouldAnimate() {
      return (
        !destroyed &&
        enabled &&
        available &&
        Boolean(ambientData) &&
        !isZooming &&
        !reducedMotion &&
        !document.hidden &&
        map.getZoom() >= 6
      );
    }

    function stopLoop() {
      if (rafId) {
        window.cancelAnimationFrame(rafId);
        rafId = 0;
      }
      lastTs = 0;
    }

    function syncLoop() {
      if (shouldAnimate()) {
        if (!rafId) {
          lastTs = 0;
          rafId = window.requestAnimationFrame(tick);
        }
      } else {
        stopLoop();
        clearCanvas();
      }
    }

    function buildTrailActors(data) {
      const out = [];
      const trails = Array.isArray(data && data.trails) ? data.trails : [];
      for (let i = 0; i < trails.length; i++) {
        const tr = trails[i];
        if (!tr || !Array.isArray(tr.pts) || tr.pts.length < 2) continue;
        const meta = buildPolylineMeta(tr.pts);
        if (!meta) continue;
        const n = meta.total >= 1400 ? 3 : meta.total >= 650 ? 2 : 1;
        for (let k = 0; k < n; k++) {
          const seed = hashSeed(`${tr.name || "trail"}:${i}:${k}`);
          const isCyclist = (k + i) % 3 !== 2; // Lean 2:1 toward cyclists for unmistakable readability
          out.push({
            id: `t_${i}_${k}`,
            meta: meta,
            kind: isCyclist ? "cyclist" : "jogger",
            dir: seed > 0.5 ? 1 : -1,
            offset: seed * meta.total,
            speedPxPerSec: isCyclist ? (26 + seed * 14) : (12 + seed * 6),
            seed: seed
          });
        }
      }
      return out;
    }

    function drawFrame(t) {
      if (!ctx || !ambientData) return;
      ctx.clearRect(0, 0, viewW, viewH);

      const z = map.getZoom();
      if (z < 6) {
        lastRenderedCount = 0;
        activeInteractiveTargets = [];
        return;
      }

      const scaleZ = zoomScale(z);
      const isFairWeather = !FAIR_WEATHER_SKIP.has(weatherCat);
      const isDayOrDusk = phase === "day" || phase === "dusk";
      const isLowLight = phase === "dusk" || phase === "night";
      const margin = 64;
      const inView = (sx, sy) => sx >= -margin && sx <= viewW + margin && sy >= -margin && sy <= viewH + margin;

      let totalCount = 0;
      const spriteCap = z >= 8 ? MAX_VIEWPORT_SPRITES_CLOSE : MAX_VIEWPORT_SPRITES;
      const hitList = [];

      const byTypePlaced = Object.create(null);
      const canPlace = (type, sx, sy, minDist) => {
        if (totalCount >= spriteCap) return false;
        let arr = byTypePlaced[type];
        if (!arr) {
          arr = [];
          byTypePlaced[type] = arr;
        }
        if (!spacingOk(arr, sx, sy, minDist)) return false;
        arr.push([sx, sy]);
        return true;
      };

      // 1. Fountain Shimmer (z8+)
      if (z >= 8) {
        const fountains = ambientData.fountains || [];
        for (let i = 0; i < fountains.length; i++) {
          const f = fountains[i];
          const [sx, sy] = toScreen(f.px, f.py);
          if (!inView(sx, sy) || !canPlace("fountain", sx, sy, 60)) continue;
          drawFountainShimmer(ctx, sx, sy, scaleZ, t + i * 0.7, { mode: phase });
          totalCount += 1;
        }
      }

      // 2. Cemetery Ghosts (z7+, area-scaled interior anchors + wide polygon-clamped wandering)
      if (z >= 7) {
        const cems = ambientData.cemeteries || [];
        for (let i = 0; i < cems.length; i++) {
          const c = cems[i];
          const area = Number(c.area_m2) || 0;
          const minArea = z >= 8 ? 2500 : 30000;
          if (area < minArea) continue;
          const anchors = Array.isArray(c.anchors) && c.anchors.length > 0
            ? c.anchors
            : [[c.cx, c.cy, 45]];
          const baseCount = z >= 8
            ? anchors.length
            : Math.min(anchors.length, area >= 100000 ? 2 : 1);
          const extraNight = z >= 8 && isLowLight && area >= 45000 ? 1 : 0;
          const maxGhosts = baseCount + extraNight;
          for (let g = 0; g < maxGhosts; g++) {
            const anc = anchors[g % anchors.length];
            const ax = anc[0];
            const ay = anc[1];
            const safeR = Math.min(Math.max((anc[2] || 45) * 0.85, 36), 150);
            const ph = i * 1.7 + g * 2.3;
            const candX = ax + Math.sin(t * (0.09 + (g % 3) * 0.025) + ph) * safeR;
            const candY = ay + Math.cos(t * (0.07 + (g % 2) * 0.03) + ph * 1.3) * (safeR * 0.72);
            // Keep wandering ghosts strictly inside the cemetery polygon ring
            let wx = candX;
            let wy = candY;
            if (Array.isArray(c.ring) && c.ring.length >= 3 && !pointInRing(wx, wy, c.ring)) {
              wx = ax + (candX - ax) * 0.45;
              wy = ay + (candY - ay) * 0.45;
              if (!pointInRing(wx, wy, c.ring)) {
                wx = ax;
                wy = ay;
              }
            }
            const [sx, sy] = toScreen(wx, wy);
            if (!inView(sx, sy) || !canPlace("ghost", sx, sy, 64)) continue;
            const gid = `g_${i}_${g}`;
            let poofT = -1;
            if (poofTimes.has(gid)) {
              const dt = t - poofTimes.get(gid);
              if (dt >= 0 && dt < 1.15) {
                poofT = dt;
              } else if (dt >= 1.15 && dt < 10.5) {
                continue; // Temporarily vanished after click-to-poof
              } else if (dt >= 10.5) {
                poofTimes.delete(gid);
              }
            }
            drawGhost(ctx, sx, sy, scaleZ, t + i * 1.3 + g * 2.1, { mode: phase, poofT: poofT });
            hitList.push({ kind: "ghost", id: gid, sx: sx, sy: sy });
            totalCount += 1;
          }
        }
      }

      // 3. Park Pond Ducks (z7+, area-scaled cove groups cruising smoothly inside pond water)
      if (z >= 7) {
        const ponds = ambientData.ponds || [];
        for (let i = 0; i < ponds.length; i++) {
          const p = ponds[i];
          const area = Number(p.area_m2) || 0;
          const minArea = z >= 8 ? 1200 : 12000;
          if (area < minArea) continue;
          const anchors = Array.isArray(p.anchors) && p.anchors.length > 0
            ? p.anchors
            : [[p.cx, p.cy, Math.min(p.rx || 24, p.ry || 20)]];
          const maxGroups = z >= 8
            ? anchors.length
            : Math.min(anchors.length, area >= 30000 ? 2 : 1);
          for (let a = 0; a < maxGroups; a++) {
            const anc = anchors[a];
            const ax = anc[0];
            const ay = anc[1];
            const wanderR = Math.min(Math.max((anc[2] || 20) * 0.65, 10), 95);
            const ph = i * 1.3 + a * 2.05;
            const wx = ax + Math.cos(t * (0.14 + (a % 3) * 0.025) + ph) * wanderR;
            const wy = ay + Math.sin(t * (0.11 + (a % 2) * 0.02) + ph) * (wanderR * 0.72);
            const [sx, sy] = toScreen(wx, wy);
            if (!inView(sx, sy) || !canPlace("ducks", sx, sy, 58)) continue;
            const pid = `p_${i}_${a}`;
            let scatterT = -1;
            if (scatterTimes.has(pid)) {
              const dt = t - scatterTimes.get(pid);
              if (dt >= 0 && dt < 1.6) scatterT = dt;
              else if (dt >= 1.6) scatterTimes.delete(pid);
            }
            drawDucks(ctx, sx, sy, scaleZ, t + i * 0.9 + a * 1.7, { mode: phase, scatterT: scatterT });
            hitList.push({ kind: "ducks", id: pid, sx: sx, sy: sy });
            totalCount += 1;
          }
        }
      }

      // 4. BeltLine / Path Cyclists & Joggers (z8+, fair weather)
      if (z >= 8 && isFairWeather && trailActors.length > 0) {
        for (let i = 0; i < trailActors.length; i++) {
          const a = trailActors[i];
          const dist = a.offset + a.dir * t * a.speedPxPerSec;
          const sample = samplePolyline(a.meta, dist);
          const [sx, sy] = toScreen(sample.px, sample.py);
          if (!inView(sx, sy) || !canPlace("trail", sx, sy, 105)) continue;
          const facing = sample.dx * a.dir >= 0 ? 1 : -1;
          ctx.save();
          ctx.translate(sx, sy);
          ctx.scale(facing, 1);
          if (a.kind === "cyclist") {
            drawCyclist(ctx, 0, 0, scaleZ, t + a.seed * 6, { mode: phase });
          } else {
            drawJogger(ctx, 0, 0, scaleZ, t + a.seed * 6, { mode: phase });
          }
          ctx.restore();
          totalCount += 1;
        }
      }

      // 5. Park Kites (z7+, fair weather, always on major parks >= 150k m²; curated on smaller lawns)
      if (z >= 7 && isFairWeather) {
        const parks = ambientData.parks || [];
        for (let i = 0; i < parks.length; i++) {
          const pk = parks[i];
          const pArea = Number(pk.area_m2) || 0;
          const minArea = z >= 8 ? 14000 : 35000;
          if (pArea < minArea) continue;
          if (pArea < 150000 && (i % 3) === 2) continue;
          const offScale = Math.min(1, (pk.r || 80) / 140);
          const [sx, sy] = toScreen(pk.cx + 64 * offScale, pk.cy - 36 * offScale);
          if (!inView(sx, sy) || !canPlace("kite", sx, sy, 130)) continue;
          drawKite(ctx, sx, sy, scaleZ, t + i * 1.1, { mode: phase });
          totalCount += 1;
        }
      }

      // 6. Wheeling Bird Flocks (z6+, fair weather, drifting over large parks)
      if (z >= 6 && isFairWeather) {
        const parks = ambientData.parks || [];
        for (let i = 0; i < Math.min(parks.length, 24); i += 3) {
          const pk = parks[i];
          const driftX = Math.cos(t * 0.14 + i) * 180;
          const driftY = Math.sin(t * 0.11 + i) * 110;
          const [sx, sy] = toScreen(pk.cx + driftX, pk.cy + driftY);
          if (!inView(sx, sy) || !canPlace("birdFlock", sx, sy, 150)) continue;
          drawBirdFlock(ctx, sx, sy, scaleZ, t + i * 0.8, { mode: phase });
          totalCount += 1;
        }
      }

      // 7. Coastal & Riverfront ambient life (activates automatically for coastal / riverfront cities)
      const biome = String(ambientData.biome || "").toLowerCase();
      const openWater = ambientData.water_open || [];
      if (openWater.length > 0 && biome === "coastal") {
        for (let i = 0; i < openWater.length; i++) {
          const ow = openWater[i];
          const [sx, sy] = toScreen(ow.cx, ow.cy);
          if (!inView(sx, sy)) continue;
          if (isFairWeather && canPlace("coastalBirds", sx - 36, sy - 22, 160)) {
            drawCoastalBirds(ctx, sx - 36, sy - 22, scaleZ, t + i, { mode: phase });
            totalCount += 1;
          }
          if (canPlace("coastalBoats", sx + 22, sy + 14, 150)) {
            drawCoastalBoats(ctx, sx + 22, sy + 14, scaleZ, t + i * 1.4, { mode: phase });
            totalCount += 1;
          }
          if (z >= 7 && canPlace("dolphin", sx - 12, sy + 36, 140)) {
            drawDolphin(ctx, sx - 12, sy + 36, scaleZ, t + i * 2.1, { mode: phase });
            totalCount += 1;
          }
        }
      } else if (openWater.length > 0 && biome === "riverfront") {
        for (let i = 0; i < openWater.length; i++) {
          const ow = openWater[i];
          const [sx, sy] = toScreen(ow.cx, ow.cy);
          if (!inView(sx, sy) || !canPlace("paddlewheeler", sx, sy, 180)) continue;
          drawPaddlewheeler(ctx, sx, sy, scaleZ, t + i * 1.7, { mode: phase });
          totalCount += 1;
        }
      }

      // 8. Rare Hot-Air Balloon (z6+, clear/partly_cloudy Day & Dusk, max 1 in viewport)
      if (z >= 6 && isFairWeather && isDayOrDusk && (weatherCat === "clear" || weatherCat === "partly_cloudy")) {
        const parks = ambientData.parks || [];
        if (parks.length > 0) {
          // Gentle periodic drift across the top major parks
          const idx = Math.floor(t / 120) % Math.min(parks.length, 6);
          const pk = parks[idx];
          const [sx, sy] = toScreen(pk.cx + Math.sin(t * 0.08) * 260, pk.cy + Math.cos(t * 0.06) * 160);
          if (inView(sx, sy) && totalCount < spriteCap) {
            drawHotAirBalloon(ctx, sx, sy, scaleZ, t, { mode: phase });
            totalCount += 1;
          }
        }
      }

      // 9. Optional city YAML signatures (Blue Angels, Stone Mountain cable car)
      const sigs = ambientData.signatures || [];
      for (let i = 0; i < sigs.length; i++) {
        const sg = sigs[i];
        if (sg.type === "blue_angels" && isFairWeather && Array.isArray(sg.pts) && sg.pts.length >= 2) {
          const p = (t * 0.03) % 1;
          if (p < 0.35) {
            const u = p / 0.35;
            const px = sg.pts[0][0] + (sg.pts[1][0] - sg.pts[0][0]) * u;
            const py = sg.pts[0][1] + (sg.pts[1][1] - sg.pts[0][1]) * u;
            const [sx, sy] = toScreen(px, py);
            if (inView(sx, sy)) {
              drawBlueAngels(ctx, sx, sy, scaleZ, t, { mode: phase });
              totalCount += 1;
            }
          }
        } else if (sg.type === "cable_car" && typeof sg.px === "number" && typeof sg.py === "number") {
          const [sx, sy] = toScreen(sg.px, sg.py);
          if (inView(sx, sy)) {
            drawCableCar(ctx, sx, sy, scaleZ, t, { mode: phase });
            totalCount += 1;
          }
        }
      }

      activeInteractiveTargets = hitList;
      lastRenderedCount = totalCount;
    }

    function tick(ts) {
      if (!shouldAnimate()) {
        stopLoop();
        clearCanvas();
        return;
      }
      if (!lastTs) lastTs = ts;
      const dt = Math.min(0.06, Math.max(0, (ts - lastTs) / 1000));
      lastTs = ts;
      elapsed += dt;
      drawFrame(elapsed);
      if (shouldAnimate()) {
        rafId = window.requestAnimationFrame(tick);
      } else {
        stopLoop();
      }
    }

    function onMapClick(evt) {
      if (!shouldAnimate() || !activeInteractiveTargets.length || !evt || !evt.containerPoint) return;
      const cx = evt.containerPoint.x;
      const cy = evt.containerPoint.y;
      const hitR2 = 26 * 26;
      for (let i = 0; i < activeInteractiveTargets.length; i++) {
        const hit = activeInteractiveTargets[i];
        const dx = hit.sx - cx;
        const dy = hit.sy - cy;
        if (dx * dx + dy * dy <= hitR2) {
          if (hit.kind === "ghost") {
            poofTimes.set(hit.id, elapsed);
          } else if (hit.kind === "ducks") {
            scatterTimes.set(hit.id, elapsed);
          }
          break;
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
      syncLoop();
    }

    function onMoveEnd() {
      if (shouldAnimate()) drawFrame(elapsed);
    }

    function onResize() {
      syncSize();
      if (shouldAnimate()) drawFrame(elapsed);
    }

    function onVisibilityChange() {
      syncLoop();
    }

    function onReducedMotionChange(ev) {
      reducedMotion = Boolean(ev && ev.matches);
      syncLoop();
      notify();
    }

    map.on("zoomstart", onZoomStart);
    map.on("zoomend", onZoomEnd);
    map.on("moveend", onMoveEnd);
    map.on("resize", onResize);
    map.on("click", onMapClick);
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", onVisibilityChange);
    if (motionMq) {
      if (typeof motionMq.addEventListener === "function") motionMq.addEventListener("change", onReducedMotionChange);
      else if (typeof motionMq.addListener === "function") motionMq.addListener(onReducedMotionChange);
    }

    syncSize();

    const suffix = versionedAssets ? "" : `?t=${Date.now()}`;
    fetchJson(`${assetsBase}/ambient.json${suffix}`, FETCH_TIMEOUT_MS, lifecycleSignal)
      .then((data) => {
        if (destroyed) return;
        if (!data || typeof data !== "object") {
          available = false;
          notify({ available: false });
          return;
        }
        ambientData = data;
        trailActors = buildTrailActors(data);
        available = true;
        syncLoop();
        notify();
      })
      .catch(() => {
        if (destroyed) return;
        available = false;
        syncLoop();
        notify({ available: false });
      });

    return {
      setEnabled(next) {
        enabled = Boolean(next);
        syncLoop();
        notify();
      },
      setAtmosphere(wState) {
        if (!wState || typeof wState !== "object") return;
        if (wState.resolvedPhase === "day" || wState.resolvedPhase === "dusk" || wState.resolvedPhase === "night") {
          phase = wState.resolvedPhase;
        }
        if (typeof wState.effectiveCategory === "string" && wState.effectiveCategory) {
          weatherCat = wState.effectiveCategory;
        }
        if (shouldAnimate()) drawFrame(elapsed);
      },
      getStats() {
        return {
          available: available,
          enabled: enabled,
          reducedMotion: reducedMotion,
          renderedCount: lastRenderedCount,
          loaded: Boolean(ambientData)
        };
      },
      destroy() {
        destroyed = true;
        if (lifecycleAbort) lifecycleAbort.abort();
        stopLoop();
        map.off("zoomstart", onZoomStart);
        map.off("zoomend", onZoomEnd);
        map.off("moveend", onMoveEnd);
        map.off("resize", onResize);
        map.off("click", onMapClick);
        window.removeEventListener("resize", onResize);
        document.removeEventListener("visibilitychange", onVisibilityChange);
        if (motionMq) {
          if (typeof motionMq.removeEventListener === "function") motionMq.removeEventListener("change", onReducedMotionChange);
          else if (typeof motionMq.removeListener === "function") motionMq.removeListener(onReducedMotionChange);
        }
        if (canvas.parentNode) {
          canvas.parentNode.removeChild(canvas);
        }
        ambientData = null;
        trailActors = [];
        activeInteractiveTargets = [];
      }
    };
  }

  root.MiniCitiesAmbient = {
    PALETTE: PALETTE,
    PREVIEW_ITEMS: PREVIEW_ITEMS,
    zoomScale: zoomScale,
    carZoomScale: carZoomScale,
    drawers: drawers,
    drawReferenceCar: drawReferenceCar,
    create: create
  };
})(typeof window !== "undefined" ? window : globalThis);
