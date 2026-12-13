"use client";
import { useEffect, useRef } from "react";

/**
 * 3-D star map of the knowledge index. Each star is a real indexed chunk, placed by the PCA of
 * its embedding (related text lands close together) and coloured by its document. Chunks of the
 * same document are joined to their centroid, like constellations. Canvas only, offline.
 */

export interface MapPoint { doc: number; x: number; y: number; z: number }

// Blue/cyan-leaning palette that still separates documents; index = document order.
export const DOC_COLORS = ["#38c6ff", "#6d9bff", "#5eead4", "#a78bfa", "#7dd3fc", "#f0abfc", "#93c5fd", "#67e8f9", "#c4b5fd", "#99f6e4"];
export const docColor = (i: number) => DOC_COLORS[((i % DOC_COLORS.length) + DOC_COLORS.length) % DOC_COLORS.length];

function rgb(hex: string): [number, number, number] {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** Constellation lines: each chunk joins its nearest neighbour from the same document (in embedding space). */
function constellation(points: MapPoint[]): [number, number][] {
  const out: [number, number][] = [];
  const seen = new Set<string>();
  points.forEach((p, i) => {
    let best = -1, bd = Infinity;
    points.forEach((q, j) => {
      if (i === j || q.doc !== p.doc) return;
      const d = (p.x - q.x) ** 2 + (p.y - q.y) ** 2 + (p.z - q.z) ** 2;
      if (d < bd) { bd = d; best = j; }
    });
    if (best < 0) return;
    const k = i < best ? `${i}-${best}` : `${best}-${i}`;
    if (!seen.has(k)) { seen.add(k); out.push([i, best]); }
  });
  return out;
}

/** A four-point sparkle, the shape of each chunk-star. */
function sparkle(ctx: CanvasRenderingContext2D, x: number, y: number, r: number) {
  const k = r * 0.22;
  ctx.beginPath();
  ctx.moveTo(x, y - r);
  ctx.quadraticCurveTo(x + k, y - k, x + r, y);
  ctx.quadraticCurveTo(x + k, y + k, x, y + r);
  ctx.quadraticCurveTo(x - k, y + k, x - r, y);
  ctx.quadraticCurveTo(x - k, y - k, x, y - r);
  ctx.fill();
}

export function KnowledgeMap({ points, docOrder, labels = {}, highlight, pulse, className }: {
  points: MapPoint[];
  docOrder: number[];          // document ids in display order (sets the colour)
  labels?: Record<number, string>;   // document id -> title, drawn beside its cluster
  highlight: number | null;    // document id to emphasise
  pulse: number;               // bump to flash the map (a retrieval just happened)
  className?: string;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useRef({ points, docOrder, labels, highlight, flash: 0, links: [] as [number, number][], linksFor: null as MapPoint[] | null });
  if (state.current.linksFor !== points) { state.current.links = constellation(points); state.current.linksFor = points; }
  state.current.labels = labels;
  state.current.points = points;
  state.current.docOrder = docOrder;
  state.current.highlight = highlight;
  useEffect(() => { if (pulse) state.current.flash = 1; }, [pulse]);

  useEffect(() => {
    const cv = canvas.current;
    const ctx = cv?.getContext("2d");
    if (!cv || !ctx) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    // faint background dust: decoration only, clearly dimmer than real chunks
    let seed = 3;
    const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const dust = Array.from({ length: 260 }, () => [rnd() * 2 - 1, rnd() * 2 - 1, rnd() * 2 - 1, rnd()]);

    let raf = 0, angle = 0, last = performance.now(), dpr = 1;
    const resize = () => {
      const r = cv.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr);
    };
    const ro = new ResizeObserver(resize); ro.observe(cv); resize();

    const frame = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000); last = now;
      const st = state.current;
      if (!still) angle += dt * 0.12;
      st.flash = Math.max(0, st.flash - dt * 0.8);
      const w = cv.width, h = cv.height, cx = w / 2, cy = h / 2;
      const R = Math.min(w, h) * 0.36;
      const ca = Math.cos(angle), sa = Math.sin(angle), tilt = 0.35, ct = Math.cos(tilt), stl = Math.sin(tilt);
      const project = (x: number, y: number, z: number) => {
        const x1 = x * ca + z * sa, z1 = -x * sa + z * ca;
        const y2 = y * ct - z1 * stl, z2 = y * stl + z1 * ct;
        const p = 3 / (3 - z2);
        return [cx + x1 * R * p, cy + y2 * R * p, (z2 + 1) / 2] as const;
      };
      ctx.clearRect(0, 0, w, h);

      // core glow + orbit rings
      const halo = ctx.createRadialGradient(cx, cy, 0, cx, cy, R * 1.4);
      halo.addColorStop(0, `rgba(40,140,255,${0.10 + st.flash * 0.15})`);
      halo.addColorStop(1, "rgba(10,30,90,0)");
      ctx.fillStyle = halo; ctx.fillRect(0, 0, w, h);
      // holographic frame: a slowly turning wireframe sphere and faint axes, behind the stars
      const SR = R * 1.18;
      ctx.lineWidth = dpr;
      ctx.strokeStyle = "rgba(110,170,255,.13)";
      ctx.beginPath(); ctx.arc(cx, cy, SR, 0, Math.PI * 2); ctx.stroke();
      for (const lat of [-0.55, 0, 0.55]) {           // latitude rings, tilted like the stars
        const ry = Math.cos(Math.asin(lat)) * SR;
        ctx.strokeStyle = `rgba(110,170,255,${lat === 0 ? 0.16 : 0.08})`;
        ctx.beginPath(); ctx.ellipse(cx, cy - lat * SR * ct, ry, ry * stl, 0, 0, Math.PI * 2); ctx.stroke();
      }
      for (let m = 0; m < 4; m++) {                    // meridians turn with the map
        const a = angle + (m * Math.PI) / 4;
        ctx.strokeStyle = "rgba(110,170,255,.06)";
        ctx.beginPath(); ctx.ellipse(cx, cy, Math.abs(Math.cos(a)) * SR, SR, 0, 0, Math.PI * 2); ctx.stroke();
      }
      ctx.strokeStyle = "rgba(110,170,255,.10)";
      ctx.beginPath();
      ctx.moveTo(cx - SR * 1.05, cy); ctx.lineTo(cx + SR * 1.05, cy);
      ctx.moveTo(cx, cy - SR * 1.05); ctx.lineTo(cx, cy + SR * 1.05);
      for (let t = -4; t <= 4; t++) {                  // ruler ticks on the axes
        if (!t) continue;
        const o = (t / 4) * SR * 0.9;
        ctx.moveTo(cx + o, cy - 3 * dpr); ctx.lineTo(cx + o, cy + 3 * dpr);
        ctx.moveTo(cx - 3 * dpr, cy + o); ctx.lineTo(cx + 3 * dpr, cy + o);
      }
      ctx.stroke();

      ctx.globalCompositeOperation = "lighter";
      for (const [x, y, z, b] of dust) {
        const [px, py, d] = project(x * 1.5, y * 1.5, z * 1.5);
        ctx.fillStyle = `rgba(120,170,255,${(0.04 + d * 0.12) * b})`;
        ctx.fillRect(px, py, dpr, dpr);
      }

      const proj = st.points.map((p) => project(p.x, p.y, p.z));
      const colorOf = (doc: number) => { const i = st.docOrder.indexOf(doc); return rgb(docColor(i < 0 ? doc : i)); };
      const dimmed = (doc: number) => st.highlight !== null && st.highlight !== doc;

      // constellation lines between neighbouring chunks of one document
      ctx.lineWidth = 1.1 * dpr;
      for (const [a, b] of st.links) {
        const doc = st.points[a].doc;
        const [r, g, bl] = colorOf(doc);
        const d = (proj[a][2] + proj[b][2]) / 2;
        ctx.strokeStyle = `rgba(${r},${g},${bl},${dimmed(doc) ? 0.05 : 0.25 + d * 0.4})`;
        ctx.beginPath(); ctx.moveTo(proj[a][0], proj[a][1]); ctx.lineTo(proj[b][0], proj[b][1]); ctx.stroke();
      }

      // stars
      const cent = new Map<number, { x: number; y: number; z: number; n: number }>();
      st.points.forEach((p, i) => {
        const c = cent.get(p.doc) ?? { x: 0, y: 0, z: 0, n: 0 };
        c.x += p.x; c.y += p.y; c.z += p.z; c.n++; cent.set(p.doc, c);
        const [px, py, d] = proj[i];
        const [r, g, b] = colorOf(p.doc);
        const a = dimmed(p.doc) ? 0.12 : 0.5 + d * 0.5;
        const s = (3 + d * 3.5 + (st.highlight === p.doc ? 2 : 0) + st.flash * 2.5) * dpr;
        const glow = ctx.createRadialGradient(px, py, 0, px, py, s * 2.6);
        glow.addColorStop(0, `rgba(${r},${g},${b},${a * 0.8})`);
        glow.addColorStop(1, `rgba(${r},${g},${b},0)`);
        ctx.fillStyle = glow;
        ctx.fillRect(px - s * 2.6, py - s * 2.6, s * 5.2, s * 5.2);
        ctx.fillStyle = `rgba(${r},${g},${b},${a})`;
        sparkle(ctx, px, py, s * 1.5);
        ctx.fillStyle = `rgba(240,250,255,${a})`;
        sparkle(ctx, px, py, s * 0.7);
      });
      ctx.globalCompositeOperation = "source-over";

      // a label beside each document's cluster, nudged so labels don't sit on top of each other
      const fs = 13 * dpr, padX = 9 * dpr, lh = fs + 10 * dpr;
      ctx.font = `500 ${fs}px ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans Hebrew", Arial, sans-serif`;
      ctx.textBaseline = "middle";
      const placed: [number, number, number, number][] = [];
      const order = [...cent.entries()].map(([doc, c]) => ({ doc, p: project(c.x / c.n, c.y / c.n, c.z / c.n) })).sort((a, b) => a.p[1] - b.p[1]);
      for (const { doc, p } of order) {
        const title = st.labels[doc];
        if (!title) continue;
        const text = title.length > 30 ? `${title.slice(0, 29)}…` : title;
        const tw = ctx.measureText(text).width + padX * 2;
        let x = Math.min(w - tw - 6 * dpr, Math.max(6 * dpr, p[0] + 14 * dpr)), y = p[1] - lh - 6 * dpr;
        for (let tries = 0; tries < 8 && placed.some(([X, Y, W, H]) => x < X + W && x + tw > X && y < Y + H + 4 * dpr && y + lh + 4 * dpr > Y); tries++) y += lh + 6 * dpr;
        placed.push([x, y, tw, lh]);
        const [r, g, b] = colorOf(doc);
        const dim = dimmed(doc);
        ctx.globalAlpha = dim ? 0.25 : 1;
        ctx.fillStyle = `rgba(${r},${g},${b},.14)`;
        ctx.strokeStyle = `rgba(${r},${g},${b},.75)`;
        ctx.lineWidth = dpr;
        ctx.beginPath(); ctx.roundRect(x, y, tw, lh, 6 * dpr); ctx.fill(); ctx.stroke();
        ctx.fillStyle = "rgba(235,244,255,.95)";
        ctx.fillText(text, x + padX, y + lh / 2 + dpr);
        ctx.globalAlpha = 1;
      }
      ctx.globalCompositeOperation = "source-over";
      if (!still) raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    const redraw = still ? setInterval(() => requestAnimationFrame(frame), 1000) : null;
    return () => { cancelAnimationFrame(raf); ro.disconnect(); if (redraw) clearInterval(redraw); };
  }, []);

  return <canvas ref={canvas} className={className} aria-label="Knowledge map: indexed chunks placed by meaning" role="img" />;
}
