"use client";
import { useEffect, useRef } from "react";

/**
 * Holographic "brain" globe: a rotating network of points on a sphere, joined to their
 * nearest neighbours, drawn on a canvas. No dependencies, no assets, works offline.
 * `busy` speeds it up, brightens it and fires pulses along the links.
 */

const N_BASE = 380;     // points on the sphere (dense: 600)
const LINKS = 5;        // nearest neighbours each point links to
const TILT = 0.38;
const BUCKETS = 10;     // depth bands for batched line drawing      // radians, fixed tilt toward the viewer

interface Mesh { pts: Float32Array; edges: Uint16Array }

const MESH_CACHE = new Map<number, Mesh>();

/** Mesh is deterministic per N, so build it once per page load (keeps page switches smooth). */
function buildMesh(N: number): Mesh {
  const hit = MESH_CACHE.get(N);
  if (hit) return hit;
  const m = buildMeshRaw(N);
  MESH_CACHE.set(N, m);
  return m;
}

function buildMeshRaw(N: number): Mesh {
  // Fibonacci sphere with a little radial jitter so it reads as organic, not a lattice.
  const pts = new Float32Array(N * 3);
  const golden = Math.PI * (3 - Math.sqrt(5));
  let seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  for (let i = 0; i < N; i++) {
    const y = 1 - (i / (N - 1)) * 2;
    const r = Math.sqrt(1 - y * y);
    const th = golden * i + (rnd() - 0.5) * 0.35;
    const k = 0.9 + rnd() * 0.12;
    pts[i * 3] = Math.cos(th) * r * k;
    pts[i * 3 + 1] = y * k;
    pts[i * 3 + 2] = Math.sin(th) * r * k;
  }
  const seen = new Set<number>();
  const edges: number[] = [];
  for (let i = 0; i < N; i++) {
    const d: [number, number][] = [];
    for (let j = 0; j < N; j++) {
      if (i === j) continue;
      const dx = pts[i * 3] - pts[j * 3], dy = pts[i * 3 + 1] - pts[j * 3 + 1], dz = pts[i * 3 + 2] - pts[j * 3 + 2];
      d.push([dx * dx + dy * dy + dz * dz, j]);
    }
    d.sort((a, b) => a[0] - b[0]);
    // a couple of longer chords per point make the mesh look denser, like a plexus
    const pick = [...d.slice(0, LINKS), d[LINKS + 3 + Math.floor(rnd() * 6)]];
    for (const [, j] of pick) {
      const key = i < j ? i * N + j : j * N + i;
      if (!seen.has(key)) { seen.add(key); edges.push(i, j); }
    }
  }
  return { pts, edges: Uint16Array.from(edges) };
}

export function MambaGlobe({ busy, beat = 0, alert = false, flare = 0, dense = false, calm = false, className }: { busy: boolean; beat?: number; alert?: boolean; flare?: number; dense?: boolean; calm?: boolean; className?: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const alertRef = useRef(alert);
  alertRef.current = alert;
  const burst = useRef(0);   // pulses still to fire from live events
  useEffect(() => { if (beat) burst.current = Math.min(40, burst.current + 10); }, [beat]);
  // a new insight: a bright wave of pulses and a short halo flash, so a noticed thing is felt at a glance
  const flash = useRef(0);
  useEffect(() => { if (flare) { burst.current = 80; flash.current = 1; } }, [flare]);

  useEffect(() => {
    const cv = canvas.current;
    if (!cv) return;
    const ctx = cv.getContext("2d");
    if (!ctx) return;
    const N = dense ? 600 : N_BASE;
    const { pts, edges } = buildMesh(N);
    const E = edges.length / 2;
    const proj = new Float32Array(N * 3);
    const pulses: { e: number; t: number; hot: boolean }[] = [];
    const buckets: number[][] = Array.from({ length: BUCKETS }, () => []);
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let size = 0, dpr = 1, raf = 0, angle = 0.6, energy = busyRef.current ? 1 : 0, last = performance.now();

    const resize = () => {
      const r = cv.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      size = Math.max(40, Math.min(r.width, r.height));
      cv.width = Math.round(r.width * dpr);
      cv.height = Math.round(r.height * dpr);
    };
    const ro = new ResizeObserver(resize);
    ro.observe(cv);
    resize();

    const frame = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      // ease toward the target state so switching busy on/off is smooth
      energy += ((busyRef.current ? 1 : 0) - energy) * Math.min(1, dt * 3);
      flash.current = Math.max(0, flash.current - dt * 0.6);
      if (!still) angle += dt * (0.18 + energy * 0.9);

      const w = cv.width, h = cv.height, cx = w / 2, cy = h / 2;
      const breathe = still ? 1 : 1 + Math.sin(now / 1000 * (1.4 + energy * 2.2)) * (0.012 + energy * 0.018);
      const R = size * dpr * 0.36 * breathe;
      ctx.clearRect(0, 0, w, h);

      // soft halo behind the sphere (calm: none, just the wireframe)
      if (!calm) {
      const halo = ctx.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * 1.65);
      halo.addColorStop(0, `rgba(56,198,255,${0.22 + energy * 0.14 + flash.current * 0.35})`);
      halo.addColorStop(0.5, `rgba(40,120,255,${0.1 + energy * 0.08})`);
      halo.addColorStop(1, "rgba(10,40,120,0)");
      ctx.fillStyle = halo;
      ctx.fillRect(0, 0, w, h);
      }

      // rotate (Y then fixed X tilt) and project
      const ca = Math.cos(angle), sa = Math.sin(angle), ct = Math.cos(TILT), st = Math.sin(TILT);
      for (let i = 0; i < N; i++) {
        const x = pts[i * 3], y = pts[i * 3 + 1], z = pts[i * 3 + 2];
        const x1 = x * ca + z * sa, z1 = -x * sa + z * ca;
        const y2 = y * ct - z1 * st, z2 = y * st + z1 * ct;
        const p = 2.6 / (2.6 - z2);             // gentle perspective
        proj[i * 3] = cx + x1 * R * p;
        proj[i * 3 + 1] = cy + y2 * R * p;
        proj[i * 3 + 2] = (z2 + 1) / 2;        // 0 = back, 1 = front
      }

      // Edges are bucketed by depth so each bucket is one path: cheap enough for every frame.
      for (let k = 0; k < BUCKETS; k++) buckets[k].length = 0;
      for (let e = 0; e < E; e++) {
        const depth = (proj[edges[e * 2] * 3 + 2] + proj[edges[e * 2 + 1] * 3 + 2]) / 2;
        buckets[Math.min(BUCKETS - 1, (depth * BUCKETS) | 0)].push(e);
      }
      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round";
      for (const pass of calm ? [1] : [0, 1]) {  // 0 = wide soft glow, 1 = crisp line
        ctx.lineWidth = pass ? Math.max(0.6, dpr * 0.75) : 3.2 * dpr;
        for (let k = 0; k < BUCKETS; k++) {
          if (!buckets[k].length) continue;
          const depth = (k + 0.5) / BUCKETS;
          const base = (0.04 + depth * depth * 0.55) * (0.8 + energy * 0.4);
          ctx.strokeStyle = calm
            ? `rgba(150,170,205,${(base * 0.75).toFixed(3)})`
            : pass
            ? `rgba(${110 + depth * 70 | 0},${200 + depth * 40 | 0},255,${base.toFixed(3)})`
            : `rgba(40,150,255,${(base * 0.16).toFixed(3)})`;
          ctx.beginPath();
          for (const e of buckets[k]) {
            const a = edges[e * 2], b = edges[e * 2 + 1];
            ctx.moveTo(proj[a * 3], proj[a * 3 + 1]);
            ctx.lineTo(proj[b * 3], proj[b * 3 + 1]);
          }
          ctx.stroke();
        }
      }

      for (let i = 0; i < N; i++) {
        const d = proj[i * 3 + 2];
        ctx.fillStyle = calm ? `rgba(190,205,230,${(0.12 + d * 0.6).toFixed(3)})` : `rgba(170,230,255,${(0.15 + d * 0.8).toFixed(3)})`;
        const s = (0.6 + d * (dense ? 1.7 : 1.1)) * dpr;
        ctx.fillRect(proj[i * 3] - s / 2, proj[i * 3 + 1] - s / 2, s, s);
      }

      // pulses travel along links while Mamba is thinking
      // ambient pulses always, many more while thinking, a burst on each live event;
      // with a critical alert open some pulses run warm so the state is visible at a glance
      const spawn = (n: number) => { for (let q = 0; q < n; q++) pulses.push({ e: (Math.random() * E) | 0, t: 0, hot: alertRef.current && Math.random() < 0.35 }); };
      if (!still && Math.random() < dt * (calm ? 0.6 + energy * 10 : 1.5 + energy * 28)) spawn(1);
      if (!still && burst.current > 0) { const n = Math.min(burst.current, flash.current > 0 ? 6 : 3); spawn(n); burst.current -= n; }
      for (let k = pulses.length - 1; k >= 0; k--) {
        const pl = pulses[k];
        pl.t += dt * 1.6;
        if (pl.t >= 1) { pulses.splice(k, 1); continue; }
        const a = edges[pl.e * 2], b = edges[pl.e * 2 + 1];
        const x = proj[a * 3] + (proj[b * 3] - proj[a * 3]) * pl.t;
        const y = proj[a * 3 + 1] + (proj[b * 3 + 1] - proj[a * 3 + 1]) * pl.t;
        const d = (proj[a * 3 + 2] + proj[b * 3 + 2]) / 2;
        const g = ctx.createRadialGradient(x, y, 0, x, y, 6 * dpr);
        const a0 = (0.3 + d * 0.7) * Math.sin(pl.t * Math.PI);
        g.addColorStop(0, pl.hot ? `rgba(255,170,150,${a0 * (calm ? 0.6 : 1)})` : `rgba(220,235,255,${a0 * (calm ? 0.6 : 1)})`);
        g.addColorStop(1, pl.hot ? "rgba(255,80,90,0)" : "rgba(80,180,255,0)");
        ctx.fillStyle = g;
        ctx.fillRect(x - 6 * dpr, y - 6 * dpr, 12 * dpr, 12 * dpr);
      }

      // thin rim so the sphere edge reads even when the mesh is sparse there
      ctx.strokeStyle = calm ? "rgba(150,170,205,.10)" : `rgba(90,190,255,${0.12 + energy * 0.1})`;
      ctx.beginPath();
      ctx.arc(cx, cy, R * 1.04, 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalCompositeOperation = "source-over";

      if (!still) raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    // reduced motion: draw once, and again when the busy state flips
    const redraw = still ? setInterval(() => requestAnimationFrame(frame), 1000) : null;

    return () => { cancelAnimationFrame(raf); ro.disconnect(); if (redraw) clearInterval(redraw); };
  }, [dense, calm]);

  return <canvas ref={canvas} className={className} aria-hidden />;
}
