/**
 * The knowledge atlas: what The Watcher has read, as a map that stays readable at thousands of documents.
 *
 * Documents are grouped (by folder, or by meaning when the folders don't say much), each group is one circle
 * sized by how much it holds, and circles sit where their documents' meaning puts them. You open a circle to see
 * what is inside. Pure functions only: the component draws, this decides what and where.
 */
import type { BrainDoc } from "@/lib/api";

export type GroupBy = "folder" | "meaning";

export interface AtlasItem {
  key: string;            // path segment for a group, "doc:<id>" for a document
  kind: "group" | "doc";
  label: string;
  docs: BrainDoc[];       // every document inside (one for a doc item)
  chunks: number;
  sources: string[];
  x: number; y: number;   // meaning, roughly in [-1, 1]
}

const TOP_LEVEL = "Top level";

const fold = (s: string) => s.trim().toLocaleLowerCase();

/** The folder path a document sits at, from the top: its first folder, then the rest. Memory and
 *  documents at a source's root get one group per source so nothing lands in an unnamed bucket. */
export function folderPath(d: BrainDoc): string[] {
  if (d.doc_type === "memory" || d.source === "Team memory") return ["Team memory"];
  const f = (d.folders ?? []).filter(Boolean);
  if (f.length) return f;
  return [d.source ? `${d.source}` : TOP_LEVEL];
}

/* ------------------------------------------------------------ by meaning -- */

const STOP = new Set(["the", "and", "for", "with", "from", "into", "v1", "v2", "v3", "final", "draft", "copy", "new", "old", "doc", "docs", "document",
  "notes", "txt", "docx", "pptx", "pdf", "vsdx", "md", "של", "על", "עם", "את", "לא", "הנחיות"]);

/** Plain k-means on the documents' 3-D places; k grows slowly with the number of documents. */
export function meaningClusters(docs: BrainDoc[]): Map<number, string> {
  const placed = docs.filter((d) => d.xyz && d.xyz.length >= 3);
  const out = new Map<number, string>();
  if (placed.length < 6) { docs.forEach((d) => out.set(d.id, "All documents")); return out; }
  const k = Math.max(3, Math.min(12, Math.round(Math.sqrt(placed.length / 2))));
  // deterministic start: spread over the list sorted by the first coordinate
  const sorted = [...placed].sort((a, b) => a.xyz![0] - b.xyz![0]);
  let cents = Array.from({ length: k }, (_, i) => [...sorted[Math.floor(((i + 0.5) * sorted.length) / k)].xyz!]);
  const assign = new Map<number, number>();
  for (let it = 0; it < 25; it++) {
    let moved = false;
    for (const d of placed) {
      let best = 0, bd = Infinity;
      cents.forEach((c, j) => {
        const dd = (c[0] - d.xyz![0]) ** 2 + (c[1] - d.xyz![1]) ** 2 + (c[2] - d.xyz![2]) ** 2;
        if (dd < bd) { bd = dd; best = j; }
      });
      if (assign.get(d.id) !== best) { assign.set(d.id, best); moved = true; }
    }
    cents = cents.map((c, j) => {
      const m = placed.filter((d) => assign.get(d.id) === j);
      if (!m.length) return c;
      return [0, 1, 2].map((a) => m.reduce((s, d) => s + d.xyz![a], 0) / m.length);
    });
    if (!moved) break;
  }
  // name each cluster by the title word that is most typical of it (frequent inside, rare outside)
  const words = (t: string) => [...new Set(t.split(/[\s\-_.,()[\]/\\]+/).map(fold).filter((w) => w.length > 2 && !/^\d+$/.test(w) && !STOP.has(w)))];
  const df = new Map<string, number>();
  for (const d of placed) for (const w of words(d.title)) df.set(w, (df.get(w) ?? 0) + 1);
  const names = new Map<number, string>();
  const used = new Set<string>();
  for (let j = 0; j < k; j++) {
    const m = placed.filter((d) => assign.get(d.id) === j);
    const tf = new Map<string, number>();
    for (const d of m) for (const w of words(d.title)) tf.set(w, (tf.get(w) ?? 0) + 1);
    const ranked = [...tf.entries()].filter(([w]) => !used.has(w))
      .map(([w, n]) => [w, (n / m.length) * Math.log(1 + placed.length / (df.get(w) ?? 1))] as const)
      .sort((a, b) => b[1] - a[1]);
    const top = ranked.slice(0, 2).filter(([, sc], i) => i === 0 || sc > ranked[0][1] * 0.6).map(([w]) => w);
    top.forEach((w) => used.add(w));
    const pretty = (w: string) => (/[a-z]/.test(w) ? w[0].toUpperCase() + w.slice(1) : w);
    names.set(j, top.length ? top.map(pretty).join(" · ") : `Group ${j + 1}`);
  }
  for (const d of placed) out.set(d.id, names.get(assign.get(d.id)!)!);
  for (const d of docs) if (!out.has(d.id)) out.set(d.id, "Not placed yet");
  return out;
}

/** Folders are worth showing when they actually split the documents up; otherwise group by meaning. */
export function bestGrouping(docs: BrainDoc[]): GroupBy {
  if (docs.length < 12) return "folder";
  const tops = new Map<string, number>();
  for (const d of docs) { const k = fold(folderPath(d)[0]); tops.set(k, (tops.get(k) ?? 0) + 1); }
  const biggest = Math.max(...tops.values());
  return tops.size >= 2 && tops.size <= 40 && biggest <= docs.length * 0.8 ? "folder" : "meaning";
}

/**
 * A folder holding a very long flat list (a share dumped in one directory) is split by meaning into subjects one
 * level down, so opening it never shows hundreds of unnamed dots. Returns document id -> subject name.
 */
export const SPLIT_OVER = 80;
export function splitCrowded(docs: BrainDoc[]): Map<number, string> {
  const byFolder = new Map<string, BrainDoc[]>();
  for (const d of docs) {
    const k = folderPath(d).map(fold).join("/");
    byFolder.set(k, [...(byFolder.get(k) ?? []), d]);
  }
  const out = new Map<number, string>();
  for (const group of byFolder.values()) {
    if (group.length <= SPLIT_OVER) continue;
    for (const [id, name] of meaningClusters(group)) out.set(id, name);
  }
  return out;
}

/* -------------------------------------------------------------- one level -- */

/** What is visible at `path`: sub-groups and the documents that sit directly there. */
export function keyPath(d: BrainDoc, by: GroupBy, clusters: Map<number, string>): string[] {
  if (by === "meaning") return [clusters.get(d.id) ?? "Other"];
  const sub = clusters.get(d.id);   // in folder mode: the subject inside a crowded folder
  return sub ? [...folderPath(d), sub] : folderPath(d);
}

export function itemsAt(docs: BrainDoc[], path: string[], by: GroupBy, clusters: Map<number, string>): AtlasItem[] {
  const keyOf = (d: BrainDoc) => keyPath(d, by, clusters);
  const groups = new Map<string, { label: string; docs: BrainDoc[] }>();
  const leaves: BrainDoc[] = [];
  for (const d of docs) {
    const k = keyOf(d);
    if (k.length < path.length || path.some((p, i) => fold(p) !== fold(k[i]))) continue;
    if (k.length === path.length) { leaves.push(d); continue; }
    const id = fold(k[path.length]);
    const g = groups.get(id) ?? { label: k[path.length], docs: [] };
    g.docs.push(d);
    groups.set(id, g);
  }
  const mk = (key: string, kind: AtlasItem["kind"], label: string, ds: BrainDoc[]): AtlasItem => {
    const placed = ds.filter((d) => d.xyz && d.xyz.length >= 2);
    const w = (d: BrainDoc) => Math.max(1, d.chunks);
    const tw = placed.reduce((s, d) => s + w(d), 0) || 1;
    const h = hash(key);
    return {
      key, kind, label, docs: ds,
      chunks: ds.reduce((s, d) => s + d.chunks, 0),
      sources: [...new Set(ds.map((d) => d.source).filter(Boolean) as string[])],
      // not placed yet (older backend, or no chunks): a stable spot near the middle
      x: placed.length ? placed.reduce((s, d) => s + d.xyz![0] * w(d), 0) / tw : ((h % 200) - 100) / 400,
      y: placed.length ? placed.reduce((s, d) => s + d.xyz![1] * w(d), 0) / tw : (((h >> 8) % 200) - 100) / 400,
    };
  };
  return [
    ...[...groups.values()].map((g) => mk(g.label, "group", g.label, g.docs)),
    ...leaves.map((d) => mk(`doc:${d.id}`, "doc", d.title || `Document ${d.id}`, [d])),
  ];
}

function hash(s: string) {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}

/* ----------------------------------------------------------------- layout -- */

export interface Placed { item: AtlasItem; cx: number; cy: number; r: number }

/**
 * Circles where meaning puts them, sized by area, then nudged apart until none overlap.
 * Area ∝ chunks, so a folder with twice the material looks twice as big (not four times).
 */
export function layout(items: AtlasItem[], w: number, h: number, gap = 3): Placed[] {
  if (!items.length || w < 40 || h < 40) return [];
  const pad = 14;
  const fill = items.length === 1 ? 0.16 : items.length < 6 ? 0.22 : 0.28;   // share of the view the circles cover
  // documents: area ∝ length. Groups: a gentler curve, so a folder of 15 next to a dump of 900 stays readable
  const ex = items.some((i) => i.kind === "group") ? 0.4 : 0.5;
  const size = (it: AtlasItem) => Math.pow(Math.max(1, it.chunks), ex);
  const total = items.reduce((s, it) => s + size(it) ** 2, 0);
  const k = Math.sqrt((w * h * fill) / (Math.PI * total));
  const minR = items.length > 150 ? 4 : items.length > 60 ? 6 : 9;
  const maxR = Math.min(w, h) * (items.length === 1 ? 0.22 : 0.18);
  // spread the meaning coordinates over the view (rank-free min/max scaling, so one outlier can't squash the rest)
  const xs = items.map((i) => i.x), ys = items.map((i) => i.y);
  const span = (v: number[]) => { const a = Math.min(...v), b = Math.max(...v); return [a, b - a || 1] as const; };
  const [x0, xw] = span(xs), [y0, yh] = span(ys);
  const P = items.map((item) => {
    const r = Math.max(item.kind === "group" ? Math.max(minR, 22) : minR, Math.min(maxR, size(item) * k));
    // targets on the middle 70% of the view: collisions spread them out, then the whole picture is centred
    const tx = items.length === 1 ? w / 2 : w * 0.15 + ((item.x - x0) / xw) * w * 0.7;
    const ty = items.length === 1 ? h / 2 : h * 0.15 + (1 - (item.y - y0) / yh) * h * 0.7;
    return { item, cx: tx, cy: ty, r, tx, ty };
  });
  const iters = P.length > 400 ? 60 : P.length > 150 ? 120 : 220;
  for (let it = 0; it < iters; it++) {
    const pull = 0.02;
    for (const p of P) { p.cx += (p.tx - p.cx) * pull; p.cy += (p.ty - p.cy) * pull; }
    for (let i = 0; i < P.length; i++) {
      for (let j = i + 1; j < P.length; j++) {
        const a = P[i], b = P[j];
        let dx = b.cx - a.cx, dy = b.cy - a.cy;
        let d = Math.hypot(dx, dy);
        const min = a.r + b.r + gap;
        if (d >= min) continue;
        if (d < 0.01) { dx = Math.cos(i + j); dy = Math.sin(i + j); d = 1; }
        const push = (min - d) / 2;
        const ux = dx / d, uy = dy / d;
        a.cx -= ux * push; a.cy -= uy * push; b.cx += ux * push; b.cy += uy * push;
      }
    }
    for (const p of P) {
      p.cx = Math.max(pad + p.r, Math.min(w - pad - p.r, p.cx));
      p.cy = Math.max(pad + p.r, Math.min(h - pad - p.r, p.cy));
    }
  }
  // centre the picture (meaning decides the shape, not which corner it ends up in)
  const bx0 = Math.min(...P.map((p) => p.cx - p.r)), bx1 = Math.max(...P.map((p) => p.cx + p.r));
  const by0 = Math.min(...P.map((p) => p.cy - p.r)), by1 = Math.max(...P.map((p) => p.cy + p.r));
  const dx = w / 2 - (bx0 + bx1) / 2, dy = h / 2 - (by0 + by1) / 2;
  return P.map(({ item, cx, cy, r }) => ({ item, cx: cx + dx, cy: cy + dy, r }));
}

/* ----------------------------------------------------------------- labels -- */

export interface Label { key: string; lines: string[]; x: number; y: number; inside: boolean; w: number; h: number; size: number }

const CHAR_W = 6.2;   // ≈ width of one 12px character (system sans)
const LINE_H = 15;

/** Break a name into at most two lines of `max` characters, on spaces, dashes and underscores. Never cut a word
 *  with "…": a name that doesn't fit is simply not drawn (the tooltip and the list show it in full). */
export function wrap(text: string, max: number): string[] | null {
  const parts = text.replace(/[_]+/g, " ").split(/(?<=[\s\-])/);
  const lines: string[] = [];
  let cur = "";
  for (const p of parts) {
    if ((cur + p).trim().length <= max) cur += p;
    else { if (cur.trim()) lines.push(cur.trim()); cur = p; }
  }
  if (cur.trim()) lines.push(cur.trim());
  if (lines.length > 2 || lines.some((l) => l.length > max)) return null;
  return lines;
}

/**
 * Which names to draw, most important first, skipping any that would collide with one already drawn.
 * Big groups carry their name inside; others get it underneath. Anything left out shows on hover.
 */
export function placeLabels(placed: Placed[], w: number, h: number, priority: (p: Placed) => number, force: Set<string>): Label[] {
  const order = [...placed].sort((a, b) => (force.has(b.item.key) ? 1e9 : 0) + priority(b) - ((force.has(a.item.key) ? 1e9 : 0) + priority(a)));
  const boxes: { x0: number; y0: number; x1: number; y1: number }[] = [];
  const hit = (b: { x0: number; y0: number; x1: number; y1: number }) => boxes.some((o) => b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0);
  const out: Label[] = [];
  for (const p of order) {
    // inside the circle at 12px, else at 10.5px for a small circle with a longer name
    let inside: string[] | null = null, size = 12;
    if (p.item.kind === "group" && p.r >= 22) {
      for (const [fs, cw] of [[12, CHAR_W], [10.5, 5.4]] as const) {
        inside = wrap(p.item.label, Math.floor((p.r * 1.85) / cw));
        if (inside) { size = fs; break; }
      }
    }
    if (inside) {
      const lw = Math.max(...inside.map((l) => l.length)) * CHAR_W;
      out.push({ key: p.item.key, lines: inside, x: p.cx, y: p.cy, inside: true, w: lw, h: inside.length * LINE_H, size });
      continue;   // inside its own circle: collides with nothing
    }
    const lines = wrap(p.item.label, 26);
    if (!lines) continue;
    const lw = Math.max(...lines.map((l) => l.length)) * CHAR_W + 8;
    const lh = lines.length * LINE_H + 2;
    let box = { x0: p.cx - lw / 2, y0: p.cy + p.r + 3, x1: p.cx + lw / 2, y1: p.cy + p.r + 3 + lh };
    if (box.y1 > h - 2) box = { ...box, y0: p.cy - p.r - 3 - lh, y1: p.cy - p.r - 3 };   // no room below: above
    if (box.x0 < 2) box = { ...box, x0: 2, x1: 2 + lw };
    if (box.x1 > w - 2) box = { ...box, x0: w - 2 - lw, x1: w - 2 };
    // labels must not sit on other circles either
    const onCircle = placed.some((q) => q !== p && q.cx + q.r > box.x0 && q.cx - q.r < box.x1 && q.cy + q.r > box.y0 && q.cy - q.r < box.y1
      && Math.hypot(Math.max(box.x0 - q.cx, 0, q.cx - box.x1), Math.max(box.y0 - q.cy, 0, q.cy - box.y1)) < q.r);
    if (!force.has(p.item.key) && (hit(box) || onCircle)) continue;
    boxes.push(box);
    out.push({ key: p.item.key, lines, x: (box.x0 + box.x1) / 2, y: box.y0, inside: false, w: lw, h: lh, size: 12 });
  }
  return out;
}

/** Does a document match the search? Title, folder and source, any language, case-insensitive. */
export function matches(d: BrainDoc, q: string): boolean {
  if (!q.trim()) return false;
  const hay = fold([d.title, ...(d.folders ?? []), d.source ?? "", d.doc_type].join(" "));
  return fold(q).split(/\s+/).filter(Boolean).every((t) => hay.includes(t));
}

/* ---------------------------------------------------------------- network -- */

export interface Dot { x: number; y: number; r: number; doc: number; group: string }
export interface Link { x1: number; y1: number; x2: number; y2: number; group: string | null }   // null: between groups

/**
 * The brain look: every document is a dot, joined to its nearest neighbours, so each group reads as a cluster
 * of connected neurons. Groups are joined to each other along a minimum spanning tree of their centres (closest
 * pair of dots), so the whole map is one connected network without a hairball of crossing lines.
 */
export function network(placed: Placed[]): { dots: Dot[]; links: Link[] } {
  const dots: Dot[] = [];
  const links: Link[] = [];
  const byGroup = new Map<string, Dot[]>();
  for (const p of placed) {
    if (p.item.kind === "doc") {
      const d = { x: p.cx, y: p.cy, r: p.r, doc: p.item.docs[0].id, group: p.item.key };
      dots.push(d); byGroup.set(p.item.key, [d]);
      continue;
    }
    const ds = p.item.docs;
    const n = ds.length;
    const R = p.r * 0.95;
    const r = Math.max(1.5, Math.min(3.2, (R / Math.sqrt(n)) * 0.26));
    // An even sunflower of places fills the disc like a mesh; documents take them in the order of their own
    // meaning (by direction from the group's centre), so related documents still sit side by side.
    const xs = ds.map((d, i) => d.xyz?.[0] ?? Math.cos(i * 2.4)), ys = ds.map((d, i) => d.xyz?.[1] ?? Math.sin(i * 2.4));
    const mx = xs.reduce((u, v) => u + v, 0) / n, my = ys.reduce((u, v) => u + v, 0) / n;
    const byMeaning = ds.map((d, i) => ({ d, a: Math.atan2(ys[i] - my, xs[i] - mx), m: Math.hypot(xs[i] - mx, ys[i] - my) }));
    const step = R / Math.sqrt(n);   // ≈ distance between neighbouring spots
    const spots = Array.from({ length: n }, (_, i) => {
      // a sunflower, nudged by a stable per-document wobble so it looks grown rather than drawn
      const h = hash(`${p.item.key}:${i}`);
      const rr = Math.min(R, R * Math.sqrt((i + 0.5) / n) + (((h & 255) / 255) - 0.5) * step * 0.7);
      const t = i * 2.39996 + ((((h >> 8) & 255) / 255) - 0.5) * (step / Math.max(rr, step)) * 0.9;
      return { x: Math.cos(t) * rr, y: Math.sin(t) * rr };
    });
    // inner spots to the documents nearest the middle, then each ring by direction
    byMeaning.sort((u, v) => u.m - v.m);
    const pts: Dot[] = [];
    const ring = Math.max(6, Math.round(Math.sqrt(n) * 2));
    for (let s0 = 0; s0 < n; s0 += ring) {
      const docsRing = byMeaning.slice(s0, s0 + ring).sort((u, v) => u.a - v.a);
      const spotsRing = spots.slice(s0, s0 + ring).sort((u, v) => Math.atan2(-u.y, u.x) - Math.atan2(-v.y, v.x));
      docsRing.forEach((e, i) => pts.push({ x: p.cx + spotsRing[i].x, y: p.cy + spotsRing[i].y, r, doc: e.d.id, group: p.item.key }));
    }
    links.push(...nearest(pts, 2).map(([u, v]) => ({ x1: u.x, y1: u.y, x2: v.x, y2: v.y, group: p.item.key })));
    dots.push(...pts); byGroup.set(p.item.key, pts);
  }
  // groups (and loose documents) joined into one network
  const nodes = placed.map((p) => ({ key: p.item.key, x: p.cx, y: p.cy }));
  for (const [i, j] of spanningTree(nodes)) {
    const A = byGroup.get(nodes[i].key)!, B = byGroup.get(nodes[j].key)!;
    let best: [Dot, Dot] = [A[0], B[0]], bd = Infinity;
    for (const a of A) for (const b of B) { const d = (a.x - b.x) ** 2 + (a.y - b.y) ** 2; if (d < bd) { bd = d; best = [a, b]; } }
    links.push({ x1: best[0].x, y1: best[0].y, x2: best[1].x, y2: best[1].y, group: null });
  }
  // loose documents at one level also get a second neighbour, so they read as a web rather than a chain
  const loose = dots.filter((d) => d.doc && byGroup.get(d.group)?.length === 1 && d.group.startsWith("doc:"));
  if (loose.length > 2) links.push(...nearest(loose, 1).map(([a, b]) => ({ x1: a.x, y1: a.y, x2: b.x, y2: b.y, group: null })));
  return { dots, links };
}

function nearest<T extends { x: number; y: number }>(pts: T[], k: number): [T, T][] {
  const out: [T, T][] = [];
  const seen = new Set<string>();
  pts.forEach((a, i) => {
    const order = pts.map((b, j) => [j, (a.x - b.x) ** 2 + (a.y - b.y) ** 2] as const).filter(([j]) => j !== i).sort((x, y) => x[1] - y[1]);
    for (const [j] of order.slice(0, k)) {
      const key = i < j ? `${i}-${j}` : `${j}-${i}`;
      if (!seen.has(key)) { seen.add(key); out.push([a, pts[j]]); }
    }
  });
  return out;
}

function spanningTree(nodes: { x: number; y: number }[]): [number, number][] {
  if (nodes.length < 2) return [];
  const inTree = new Set([0]);
  const edges: [number, number][] = [];
  while (inTree.size < nodes.length) {
    let best: [number, number] = [0, 0], bd = Infinity;
    for (const i of inTree) nodes.forEach((b, j) => {
      if (inTree.has(j)) return;
      const d = (nodes[i].x - b.x) ** 2 + (nodes[i].y - b.y) ** 2;
      if (d < bd) { bd = d; best = [i, j]; }
    });
    inTree.add(best[1]); edges.push(best);
  }
  return edges;
}
