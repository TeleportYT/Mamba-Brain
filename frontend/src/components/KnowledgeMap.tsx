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

export function KnowledgeMap({ points, docOrder, highlight, pulse, className }: {
  points: MapPoint[];
  docOrder: number[];          // document ids in display order (sets the colour)
  highlight: number | null;    // document id to emphasise
  pulse: number;               // bump to flash the map (a retrieval just happened)
  className?: string;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useRef({ points, docOrder, highlight, flash: 0 });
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
      const R = Math.min(w, h) * 0.38;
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
      ctx.lineWidth = dpr;
      for (const [rr, a] of [[1.08, 0.10], [0.72, 0.07]] as const) {
        ctx.strokeStyle = `rgba(90,170,255,${a})`;
        ctx.beginPath(); ctx.ellipse(cx, cy, R * rr, R * rr * 0.32, 0, 0, Math.PI * 2); ctx.stroke();
      }

      ctx.globalCompositeOperation = "lighter";
      for (const [x, y, z, b] of dust) {
        const [px, py, d] = project(x * 1.5, y * 1.5, z * 1.5);
        ctx.fillStyle = `rgba(120,170,255,${(0.04 + d * 0.12) * b})`;
        ctx.fillRect(px, py, dpr, dpr);
      }

      // group by document → centroid, for constellation lines
      const groups = new Map<number, { pts: (readonly [number, number, number])[]; sx: number; sy: number; sz: number }>();
      for (const p of st.points) {
        const g = groups.get(p.doc) ?? { pts: [], sx: 0, sy: 0, sz: 0 };
        g.pts.push(project(p.x, p.y, p.z)); g.sx += p.x; g.sy += p.y; g.sz += p.z;
        groups.set(p.doc, g);
      }
      for (const [doc, g] of groups) {
        const i = st.docOrder.indexOf(doc);
        const [r, gg, b] = rgb(docColor(i < 0 ? doc : i));
        const dim = st.highlight !== null && st.highlight !== doc;
        const n = g.pts.length;
        const [ccx, ccy, cd] = project(g.sx / n, g.sy / n, g.sz / n);
        ctx.lineWidth = dpr * 0.8;
        ctx.strokeStyle = `rgba(${r},${gg},${b},${dim ? 0.04 : 0.16 + cd * 0.28})`;
        ctx.beginPath();
        for (const [px, py] of g.pts) { ctx.moveTo(ccx, ccy); ctx.lineTo(px, py); }
        ctx.stroke();
        for (const [px, py, d] of g.pts) {
          const a = dim ? 0.12 : 0.45 + d * 0.55;
          const s = (2.4 + d * 3.4 + (st.highlight === doc ? 1.6 : 0) + st.flash * 2) * dpr;
          const glow = ctx.createRadialGradient(px, py, 0, px, py, s * 3.2);
          glow.addColorStop(0, `rgba(${r},${gg},${b},${a})`);
          glow.addColorStop(1, `rgba(${r},${gg},${b},0)`);
          ctx.fillStyle = glow;
          ctx.fillRect(px - s * 3.2, py - s * 3.2, s * 6.4, s * 6.4);
          ctx.fillStyle = `rgba(235,248,255,${a})`;
          ctx.fillRect(px - s * 0.3, py - s * 0.3, s * 0.6, s * 0.6);
        }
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
