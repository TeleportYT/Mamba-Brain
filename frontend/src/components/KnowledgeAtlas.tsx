"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { layout, network, placeLabels, wrap, type AtlasItem, type Placed } from "@/lib/atlas";
import { textDir } from "@/lib/bidi";
import { cn } from "@/lib/utils";

/**
 * The knowledge map, drawn as a brain: every document is a dot joined to its nearest neighbours, each folder (or
 * subject) is a named cluster of them, and clusters are linked into one network. Clusters are placed by meaning
 * and sized by how much they hold; click one to open it. Names are drawn only where they fit; every cluster and
 * dot has its full name on hover and in the list beside the map. SVG, so it stays sharp and needs nothing fetched.
 */
export function KnowledgeAtlas({ items, matchIds, searching, selected, onOpen, onSelect, className, levelKey }: {
  items: AtlasItem[];
  matchIds: Set<number>;          // documents that match the search (empty when not searching)
  searching: boolean;
  selected: number | null;        // selected document id
  onOpen: (label: string) => void;
  onSelect: (id: number) => void;
  className?: string;
  levelKey: string;               // changes when the user opens a folder: replays the fade-in
}) {
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [hover, setHover] = useState<string | null>(null);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setSize({ w: Math.round(e.contentRect.width), h: Math.round(e.contentRect.height) }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const placed = useMemo(() => layout(items, size.w, size.h, items.some((i) => i.kind === "group") ? 40 : 3), [items, size.w, size.h]);
  const net = useMemo(() => network(placed), [placed]);
  const hits = (p: Placed) => (searching ? p.item.docs.filter((d) => matchIds.has(d.id)).length : 0);
  const selKey = selected !== null ? `doc:${selected}` : "";
  const hovP = placed.find((p) => p.item.key === hover);
  const hovGroup = hovP?.item.kind === "group" ? hovP.item.key : null;
  const hovDoc = hovP?.item.kind === "doc" ? hovP.item.docs[0].id : null;

  // a document on its own is a dot, not a disc: its circle from the layout only spaces it out
  const dotR = (p: Placed) => Math.max(3, Math.min(7, p.r * 0.4));

  // names of groups, centred on their cluster; biggest first, skipped if they would collide (hover shows them)
  const groupLabels = useMemo(() => {
    const boxes: { x0: number; y0: number; x1: number; y1: number }[] = [];
    const out: { key: string; lines: string[]; x: number; y: number; w: number; count: string }[] = [];
    for (const p of [...placed].filter((q) => q.item.kind === "group").sort((x, y) => y.r - x.r)) {
      const lines = wrap(p.item.label, Math.max(10, Math.floor((p.r * 2.2) / 7)));
      if (!lines) continue;
      const w = Math.max(...lines.map((l) => l.length), 7) * 7 + 16, h = lines.length * 15 + 19;
      // under the cluster, so the dots stay visible; above it when the bottom edge is too close
      const x0 = Math.max(2, Math.min(size.w - 2 - w, p.cx - w / 2));
      const tries = [p.cy + p.r * 0.95 + 6, p.cy - p.r * 0.95 - 6 - h, p.cy - h / 2]   // below, above, on top of it
        .filter((y) => y >= 2 && y + h <= size.h - 2)
        .map((y) => ({ x0, y0: y, x1: x0 + w, y1: y + h }));
      const box = tries.find((b) => !boxes.some((o) => b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0));
      if (!box) continue;
      boxes.push(box);
      out.push({ key: p.item.key, lines, x: (box.x0 + box.x1) / 2, y: box.y0, w, count: `${p.item.docs.length} doc${p.item.docs.length === 1 ? "" : "s"}` });
    }
    return out;
  }, [placed, size.w, size.h]);
  // names of single documents beside their dot, with the same collision rules as before
  const docLabels = useMemo(() => {
    const docsOnly = placed.filter((p) => p.item.kind === "doc").map((p) => ({ ...p, r: dotR(p) }));
    const force = new Set<string>([selKey].filter(Boolean));
    return placeLabels(docsOnly, size.w, size.h, (p) => p.r + (searching && matchIds.has(p.item.docs[0].id) ? 1000 : 0), force);
  }, [placed, size.w, size.h, selKey, searching, matchIds]);

  const dim = (group: string, doc: number) =>
    searching ? !matchIds.has(doc) : hovGroup ? group !== hovGroup : hovDoc !== null ? doc !== hovDoc : false;

  return (
    <div ref={box} className={cn("relative select-none", className)}>
      {size.w > 0 && (
        <svg key={levelKey} width={size.w} height={size.h} viewBox={`0 0 ${size.w} ${size.h}`} className="atlas-in block" role="list"
             aria-label="Knowledge map">
          {/* synapses */}
          <g stroke="var(--color-accent)" strokeLinecap="round">
            {net.links.map((l, i) => {
              const quiet = searching || (hovGroup !== null && l.group !== hovGroup) || (hovDoc !== null);
              return <line key={i} x1={l.x1} y1={l.y1} x2={l.x2} y2={l.y2} strokeWidth={l.group === null ? 0.9 : 0.8}
                           strokeOpacity={quiet ? 0.08 : l.group === null ? 0.22 : hovGroup === l.group ? 0.55 : 0.28}
                           style={{ transition: "stroke-opacity .2s" }} />;
            })}
          </g>
          {/* neurons */}
          <g>
            {net.dots.map((d) => {
              const p = placed.find((q) => q.item.key === d.group)!;
              const loose = p.item.kind === "doc";
              const r = loose ? dotR(p) : d.r;
              const hit = searching && matchIds.has(d.doc);
              const sel = selected === d.doc;
              return (
                <circle key={`${d.group}:${d.doc}`} cx={d.x} cy={d.y} r={hit ? r + 1.2 : r}
                        fill={sel || hit ? "var(--color-accent)" : "color-mix(in srgb, var(--color-accent) 78%, var(--color-text))"}
                        fillOpacity={dim(d.group, d.doc) ? 0.18 : sel || hit ? 1 : 0.72}
                        stroke={sel ? "var(--color-text)" : "none"} strokeWidth={1.5}
                        style={{ transition: "fill-opacity .2s" }} />
              );
            })}
          </g>
          {/* what you point at and click: a whole cluster, or one document */}
          <g>
            {placed.map((p) => {
              const isGroup = p.item.kind === "group";
              const open = () => (isGroup ? onOpen(p.item.label) : onSelect(p.item.docs[0].id));
              return (
                <circle key={`h-${p.item.key}`} cx={p.cx} cy={p.cy} r={isGroup ? p.r + 6 : Math.max(dotR(p) + 5, 9)} fill="transparent"
                        role="listitem" tabIndex={0} className="cursor-pointer outline-none focus-visible:stroke-text"
                        stroke={hover === p.item.key && isGroup ? "color-mix(in srgb, var(--color-accent) 35%, transparent)" : "none"}
                        strokeDasharray="3 4"
                        aria-label={isGroup ? `${p.item.label}: ${p.item.docs.length} documents. Open` : p.item.label}
                        onMouseEnter={() => setHover(p.item.key)} onMouseLeave={() => setHover(null)}
                        onFocus={() => setHover(p.item.key)} onBlur={() => setHover(null)} onClick={open}
                        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } }} />
              );
            })}
          </g>
          {groupLabels.map((l) => {
            const p = placed.find((q) => q.item.key === l.key)!;
            const n = hits(p);
            const faded = (searching && n === 0) || (hovGroup !== null && hovGroup !== l.key);
            return (
              <g key={`gl-${l.key}`} pointerEvents="none" style={{ opacity: faded ? 0.35 : 1, transition: "opacity .2s" }}>
                <rect x={l.x - l.w / 2} y={l.y} width={l.w} height={l.lines.length * 15 + 19} rx={6}
                      fill="var(--color-panel)" fillOpacity={0.88} stroke="var(--color-edge-2)" strokeWidth={1} />
                {l.lines.map((line, i) => (
                  <text key={i} x={l.x} y={l.y + 15 + i * 15} textAnchor="middle" fontSize={12.5} fontWeight={600} fill="var(--color-text)"
                        direction={textDir(line) === "rtl" ? "rtl" : "ltr"}>{line}</text>
                ))}
                <text x={l.x} y={l.y + 15 + l.lines.length * 15} textAnchor="middle" fontSize={11} fill={searching && n ? "var(--color-accent)" : "var(--color-muted)"}>
                  {searching && n ? `${n} of ${l.count}` : l.count}
                </text>
              </g>
            );
          })}
          {docLabels.map((l) => {
            const p = placed.find((q) => q.item.key === l.key)!;
            const faded = (searching && !matchIds.has(p.item.docs[0].id)) || (hovDoc !== null && hovDoc !== p.item.docs[0].id);
            return (
              <g key={`dl-${l.key}`} pointerEvents="none" style={{ opacity: faded ? 0.3 : 1 }}>
                <rect x={l.x - l.w / 2} y={l.y} width={l.w} height={l.h} rx={4} fill="var(--color-panel)" opacity={0.82} />
                {l.lines.map((line, i) => (
                  <text key={i} x={l.x} y={l.y + 11 + i * 15} textAnchor="middle" fontSize={12} direction={textDir(line) === "rtl" ? "rtl" : "ltr"}
                        fill="color-mix(in srgb, var(--color-text) 85%, transparent)">{line}</text>
                ))}
              </g>
            );
          })}
        </svg>
      )}
      {hovP && <Tip p={hovP} w={size.w} hits={hits(hovP)} searching={searching} />}
    </div>
  );
}

function Tip({ p, w, hits, searching }: { p: Placed; w: number; hits: number; searching: boolean }) {
  const isGroup = p.item.kind === "group";
  const d = p.item.docs[0];
  const left = Math.min(Math.max(8, p.cx - 130), w - 268);
  const above = p.cy - p.r > 110;
  return (
    <div className="pointer-events-none absolute z-10 w-[260px] rounded-md border border-edge-2 bg-panel-2 px-3 py-2 text-[12.5px] shadow-lg shadow-black/30"
         style={{ left, top: above ? p.cy - p.r - 8 : p.cy + p.r + 8, transform: above ? "translateY(-100%)" : undefined }}>
      <div className="wrap-break-word font-semibold text-text" dir={textDir(p.item.label)}>{p.item.label}</div>
      {isGroup ? (
        <div className="mt-0.5 text-muted">
          {p.item.docs.length} document{p.item.docs.length === 1 ? "" : "s"} · {p.item.chunks.toLocaleString()} passages
          {p.item.sources.length > 0 && <div className="wrap-break-word">{p.item.sources.join(", ")}</div>}
          {searching && hits > 0 && <div className="text-accent">{hits} match{hits === 1 ? "" : "es"} inside</div>}
          <div className="mt-1 text-text/70">Click to open</div>
        </div>
      ) : (
        <div className="mt-0.5 text-muted">
          {d.doc_type.toUpperCase()} · {d.chunks} passage{d.chunks === 1 ? "" : "s"}{d.source ? ` · ${d.source}` : ""}
          {d.error && <div className="text-crit">{d.error}</div>}
        </div>
      )}
    </div>
  );
}
