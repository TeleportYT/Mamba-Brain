"use client";
import { useEffect, useRef } from "react";

/**
 * A heart-monitor line under the globe. It scrolls slowly and draws a beat on a quiet rhythm;
 * every live event (`beat`) adds an extra beat, and `busy` makes the rhythm faster and taller.
 * Canvas only, nothing fetched.
 */
export function Heartbeat({ beat = 0, busy = false, alert = false, className }: { beat?: number; busy?: boolean; alert?: boolean; className?: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const st = useRef({ busy, alert, queue: 0 });
  st.current.busy = busy;
  st.current.alert = alert;
  useEffect(() => { if (beat) st.current.queue = Math.min(3, st.current.queue + 1); }, [beat]);

  useEffect(() => {
    const cv = canvas.current;
    const ctx = cv?.getContext("2d");
    if (!cv || !ctx) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const COLS = 240;
    const ys = new Float32Array(COLS);   // ring buffer of samples, newest at `head`
    let head = 0, phase = -1, amp = 1, nextBeat = 0.6, raf = 0, last = performance.now(), acc = 0, dpr = 1;
    // one beat: small bump, sharp spike, dip, small tail (sampled over 22 columns)
    const SHAPE = [0, .06, .14, .06, 0, -.1, .35, 1, -.7, .2, 0, 0, .08, .16, .2, .16, .08, 0, 0, 0, 0, 0];

    const resize = () => {
      const r = cv.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      cv.width = Math.round(r.width * dpr); cv.height = Math.round(r.height * dpr);
    };
    const ro = new ResizeObserver(resize); ro.observe(cv); resize();

    const step = () => {
      let y = (Math.random() - 0.5) * 0.025;
      if (phase >= 0) {
        y += SHAPE[phase] * amp;
        phase = phase + 1 >= SHAPE.length ? -1 : phase + 1;
      }
      ys[head] = y; head = (head + 1) % COLS;
    };

    const frame = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000); last = now;
      const s = st.current;
      acc += dt * (s.busy ? 75 : 50);
      nextBeat -= dt;
      if (phase < 0 && (nextBeat <= 0 || s.queue > 0)) {
        if (s.queue > 0) s.queue--;
        phase = 0;
        amp = s.busy ? 1 : 0.6 + Math.random() * 0.4;
        nextBeat = s.busy ? 0.7 + Math.random() * 0.4 : 1.6 + Math.random() * 1.2;
      }
      while (acc >= 1) { step(); acc -= 1; }

      const w = cv.width, h = cv.height, mid = h * 0.6;
      ctx.clearRect(0, 0, w, h);
      const color = s.alert ? [120, 205, 255] : [90, 200, 255];
      const grad = ctx.createLinearGradient(0, 0, w, 0);
      grad.addColorStop(0, `rgba(${color},0)`);
      grad.addColorStop(0.2, `rgba(${color},.55)`);
      grad.addColorStop(0.8, `rgba(${color},.55)`);
      grad.addColorStop(1, `rgba(${color},0)`);
      ctx.lineJoin = "round";
      for (const pass of [0, 1]) {
        ctx.strokeStyle = pass ? grad : `rgba(${color},.12)`;
        ctx.lineWidth = (pass ? 1.6 : 5) * dpr;
        ctx.beginPath();
        for (let i = 0; i < COLS; i++) {
          const v = ys[(head + i) % COLS];
          const x = (i / (COLS - 1)) * w, y = mid - v * h * 0.5;
          if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
        }
        ctx.stroke();
      }
      if (!still) raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => { cancelAnimationFrame(raf); ro.disconnect(); };
  }, []);

  return <canvas ref={canvas} className={className} aria-hidden />;
}
