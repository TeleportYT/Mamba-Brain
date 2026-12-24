"use client";
import { useMemo, useState } from "react";
import type { TopoRow } from "@/lib/api";
import { KIND, input, pathText } from "./common";

/** Pick a site, network or VRF by name. `none` adds a "nowhere" choice. */
export function PlacePicker({ items, onPick, onCancel, none, placeholder = "Type a name" }: {
  items: TopoRow[]; onPick: (r: TopoRow | null) => void; onCancel: () => void; none?: string; placeholder?: string;
}) {
  const [q, setQ] = useState("");
  const hits = useMemo(() => {
    const n = q.trim().toLowerCase();
    return items.filter((r) => !n || [r.name, ...r.aliases, pathText(r)].some((v) => v.toLowerCase().includes(n)));
  }, [items, q]);
  return (
    <div className="rounded-md border border-edge-2 bg-panel-2 p-2" onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } }}>
      <input autoFocus className={input} value={q} onChange={(e) => setQ(e.target.value)} placeholder={placeholder} aria-label={placeholder} />
      <ul className="mt-1.5 max-h-56 overflow-y-auto">
        {none && !q && (
          <li><button type="button" className="w-full rounded px-2 py-1.5 text-start text-[13px] text-text/85 hover:bg-panel" onClick={() => onPick(null)}>{none}</button></li>
        )}
        {hits.slice(0, 50).map((r) => (
          <li key={r.id}>
            <button type="button" className="w-full rounded px-2 py-1.5 text-start hover:bg-panel" onClick={() => onPick(r)}>
              <span className="text-[13px]"><bdi>{r.name}</bdi></span>
              <span className="ms-2 text-[12px] text-muted">{KIND[r.kind].label}{r.path.length ? <> in <bdi>{pathText(r)}</bdi></> : null}</span>
            </button>
          </li>
        ))}
        {hits.length > 50 && <li className="px-2 py-1 text-[12px] text-muted">{hits.length - 50} more. Type more of the name.</li>}
        {hits.length === 0 && <li className="px-2 py-1.5 text-[12.5px] text-muted">Nothing on the map fits.</li>}
      </ul>
      <button type="button" className="mt-1 px-2 text-[12px] text-muted hover:text-text" onClick={onCancel}>Cancel</button>
    </div>
  );
}
