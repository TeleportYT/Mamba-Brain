"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { layout, placeLabels, type AtlasItem, type Placed } from "@/lib/atlas";
import { textDir } from "@/lib/bidi";
import { cn } from "@/lib/utils";

/**
 * The knowledge map: one circle per folder (or per document once you open a folder), sized by how much it holds
 * and placed by meaning. Names are drawn only where they fit without colliding; every circle has its full name
 * on hover and in the list beside the map. SVG, so it stays sharp and needs nothing fetched.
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

  const placed = useMemo(() => layout(items, size.w, size.h), [items, size.w, size.h]);
  const hits = (p: Placed) => (searching ? p.item.docs.filter((d) => matchIds.has(d.id)).length : 0);
  const selKey = selected !== null ? `doc:${selected}` : "";
  const labels = useMemo(() => {
    const force = new Set<string>([selKey].filter(Boolean));
    return placeLabels(placed, size.w, size.h, (p) => p.r + (searching && p.item.docs.some((d) => matchIds.has(d.id)) ? 1000 : 0), force);
  }, [placed, size.w, size.h, selKey, searching, matchIds]);
  const hov = placed.find((p) => p.item.key === hover);

  return (
    <div ref={box} className={cn("relative select-none", className)}>
      {size.w > 0 && (
        <svg key={levelKey} width={size.w} height={size.h} viewBox={`0 0 ${size.w} ${size.h}`} className="atlas-in block" role="list"
             aria-label="Knowledge map">
          {placed.map((p) => {
            const n = hits(p);
            const dim = searching && n === 0;
            const isGroup = p.item.kind === "group";
            const on = hover === p.item.key || selKey === p.item.key;
            const strong = on || (searching && n > 0);
            return (
              <g key={p.item.key} role="listitem" tabIndex={0}
                 aria-label={isGroup ? `${p.item.label}: ${p.item.docs.length} documents. Open` : p.item.label}
                 className="cursor-pointer outline-none [&:focus-visible>circle]:stroke-text"
                 style={{ opacity: dim ? 0.22 : 1, transition: "opacity .2s" }}
                 onMouseEnter={() => setHover(p.item.key)} onMouseLeave={() => setHover(null)}
                 onFocus={() => setHover(p.item.key)} onBlur={() => setHover(null)}
                 onClick={() => (isGroup ? onOpen(p.item.label) : onSelect(p.item.docs[0].id))}
                 onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); (isGroup ? onOpen(p.item.label) : onSelect(p.item.docs[0].id)); } }}>
                <circle cx={p.cx} cy={p.cy} r={p.r}
                        fill={selKey === p.item.key ? "color-mix(in srgb, var(--color-accent) 62%, var(--color-panel))"
                          : `color-mix(in srgb, var(--color-accent) ${isGroup ? (strong ? 20 : 11) : strong ? 45 : 26}%, var(--color-panel))`}
                        stroke={strong ? "var(--color-accent)" : `color-mix(in srgb, var(--color-accent) ${isGroup ? 34 : 40}%, var(--color-edge))`}
                        strokeWidth={strong ? 1.5 : 1} style={{ transition: "fill .15s, stroke .15s" }} />
                {searching && n > 0 && isGroup && (
                  <g>
                    <rect x={p.cx + p.r * 0.7 - (String(n).length * 3.3 + 5.5)} y={p.cy - p.r * 0.7 - 9} height={18} rx={9}
                          width={2 * (String(n).length * 3.3 + 5.5)} fill="var(--color-accent)" />
                    <text x={p.cx + p.r * 0.7} y={p.cy - p.r * 0.7 + 3.5} textAnchor="middle" fontSize={10} fontWeight={600} fill="#0d1015">{n}</text>
                  </g>
                )}
              </g>
            );
          })}
          {labels.map((l) => {
            const p = placed.find((q) => q.item.key === l.key)!;
            const isGroup = p.item.kind === "group";
            const count = isGroup ? `${p.item.docs.length} doc${p.item.docs.length === 1 ? "" : "s"}` : "";
            const showCount = l.inside && p.r >= 30 + l.lines.length * 6;
            const top = l.inside ? l.y - ((l.lines.length + (showCount ? 1 : 0)) * 15) / 2 + 11 : l.y + 11;
            return (
              <g key={`l-${l.key}`} pointerEvents="none" style={{ opacity: searching && hits(p) === 0 ? 0.3 : 1 }}>
                {!l.inside && <rect x={l.x - l.w / 2} y={l.y} width={l.w} height={l.h} rx={4} fill="var(--color-panel)" opacity={0.82} />}
                {l.lines.map((line, i) => (
                  <text key={i} x={l.x} y={top + i * 15} textAnchor="middle" fontSize={l.size} direction={textDir(line) === "rtl" ? "rtl" : "ltr"}
                        fill={l.inside ? "var(--color-text)" : "color-mix(in srgb, var(--color-text) 82%, transparent)"} fontWeight={l.inside ? 600 : 400}>
                    {line}
                  </text>
                ))}
                {showCount && (
                  <text x={l.x} y={top + l.lines.length * 15} textAnchor="middle" fontSize={11} fill="var(--color-muted)">{count}</text>
                )}
              </g>
            );
          })}
        </svg>
      )}
      {hov && (
        <Tip p={hov} w={size.w} hits={hits(hov)} searching={searching} />
      )}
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
