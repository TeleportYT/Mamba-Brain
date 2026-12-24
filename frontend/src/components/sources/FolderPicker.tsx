"use client";
import { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Folder, FolderOpen, Loader2, RefreshCw } from "lucide-react";
import { api, type BrowseResult } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { errText, plural } from "./common";

/**
 * Browse a share or server folder and tick what The Watcher reads.
 *
 * Two modes: "everything" (include is empty; unticking a folder skips it) and "only ticked folders" (include
 * lists them; unticking a sub-folder of a ticked folder skips it). A folder under a skipped folder cannot be
 * ticked back on its own: tick its parent instead. Folders are listed one level at a time, on demand.
 */
export type Choice = { include: string[]; exclude: string[]; only?: boolean };

const fold = (s: string) => s.toLocaleLowerCase();
const under = (p: string, f: string) => fold(p) === fold(f) || fold(p).startsWith(fold(f) + "/");

export function effective(path: string, c: Choice): { on: boolean; locked: boolean } {
  const excludedAbove = c.exclude.some((e) => under(path, e) && fold(e) !== fold(path));
  if (excludedAbove) return { on: false, locked: true };
  if (c.exclude.some((e) => fold(e) === fold(path))) return { on: false, locked: false };
  if (!c.include.length) return { on: true, locked: false };
  return { on: c.include.some((i) => under(path, i)), locked: false };
}

export function toggle(path: string, c: Choice): Choice {
  const st = effective(path, c);
  if (st.locked) return c;
  const notBelow = (x: string) => !under(x, path) || fold(x) === fold(path);
  let include = c.include.filter(notBelow);
  let exclude = c.exclude.filter(notBelow);
  if (st.on) {
    if (include.some((i) => fold(i) === fold(path))) include = include.filter((i) => fold(i) !== fold(path));
    else exclude = [...exclude, path];
  } else if (exclude.some((e) => fold(e) === fold(path))) {
    exclude = exclude.filter((e) => fold(e) !== fold(path));
  } else {
    include = [...include, path];
  }
  return { include: [...new Set(include)].sort(), exclude: [...new Set(exclude)].sort(), only: c.only };
}

export function FolderPicker({ sourceId, value, onChange, rootLabel }: {
  sourceId: number; value: Choice; onChange: (c: Choice) => void; rootLabel: string;
}) {
  const [listing, setListing] = useState<Record<string, BrowseResult | "loading" | { error: string }>>({});
  const [open, setOpen] = useState<Set<string>>(new Set([""]));
  const mode: "all" | "some" = (value.only ?? value.include.length > 0) ? "some" : "all";

  const load = useCallback(async (path: string) => {
    setListing((l) => ({ ...l, [path]: "loading" }));
    try { const r = await api.browseSource(sourceId, path); setListing((l) => ({ ...l, [path]: r })); }
    catch (e) { setListing((l) => ({ ...l, [path]: { error: errText(e) } })); }
  }, [sourceId]);

  useEffect(() => { void load(""); }, [load]);

  const expand = (path: string) => {
    const next = new Set(open);
    if (next.has(path)) next.delete(path);
    else { next.add(path); if (!listing[path]) void load(path); }
    setOpen(next);
  };

  const switchMode = (m: "all" | "some") => {
    if (m === "all") onChange({ include: [], exclude: value.exclude, only: false });
    else onChange({ include: value.include, exclude: value.exclude, only: true });
  };

  const tick = (path: string) => {
    const next = toggle(path, value);
    if (mode === "all" && next.include.length) { // in "everything" mode a tick only ever removes a skip
      onChange({ include: [], exclude: next.exclude, only: false });
      return;
    }
    onChange({ ...next, only: mode === "some" });
  };

  const root = listing[""];
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[13px]">
        <label className="flex items-center gap-2">
          <input type="radio" checked={mode === "all"} onChange={() => switchMode("all")} className="accent-[var(--color-accent)]" />
          Everything in {rootLabel}
        </label>
        <label className="flex items-center gap-2">
          <input type="radio" checked={mode === "some"} onChange={() => switchMode("some")} className="accent-[var(--color-accent)]" />
          Only the folders I tick
        </label>
        <span className="flex-1" />
        <Button type="button" size="sm" variant="ghost" onClick={() => { setListing({}); setOpen(new Set([""])); void load(""); }}>
          <RefreshCw size={12} />Reload
        </Button>
      </div>
      <div className="max-h-[360px] overflow-y-auto rounded-md border border-edge bg-bg p-1.5">
        {root === "loading" || root === undefined ? <Busy /> : "error" in root ? <ErrorLine text={root.error} /> : (
          <>
            <FilesLine r={root} depth={0} />
            {root.folders.length === 0 && <p className="px-2 py-1.5 text-[12.5px] text-muted">No folders here.</p>}
            {root.folders.map((f) => (
              <Node key={f.path} name={f.name} path={f.path} depth={0} value={value} mode={mode} listing={listing}
                    open={open} onExpand={expand} onTick={tick} />
            ))}
          </>
        )}
      </div>
      <Summary value={value} mode={mode} />
    </div>
  );
}

function Node({ name, path, depth, value, mode, listing, open, onExpand, onTick }: {
  name: string; path: string; depth: number; value: Choice; mode: "all" | "some";
  listing: Record<string, BrowseResult | "loading" | { error: string }>; open: Set<string>;
  onExpand: (p: string) => void; onTick: (p: string) => void;
}) {
  const st = effective(path, value);
  const isOpen = open.has(path);
  const l = listing[path];
  const Icon = isOpen ? FolderOpen : Folder;
  return (
    <div>
      <div className="flex items-center gap-1.5 rounded px-1 py-1 hover:bg-panel-2" style={{ paddingInlineStart: 4 + depth * 18 }}>
        <button type="button" onClick={() => onExpand(path)} className="grid size-5 place-items-center rounded text-muted hover:text-text"
                aria-label={isOpen ? `Close ${name}` : `Open ${name}`}>
          {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <input type="checkbox" checked={st.on} disabled={st.locked} onChange={() => onTick(path)}
               className="size-4 accent-[var(--color-accent)]" aria-label={`Read ${name}`}
               title={st.locked ? "A folder above this one is skipped: tick that one instead" : undefined} />
        <Icon size={14} className={cn("shrink-0", st.on ? "text-accent" : "text-muted")} />
        <button type="button" onClick={() => onExpand(path)} className={cn("min-w-0 text-left text-[13px] wrap-break-word", !st.on && "text-text/55")}>
          {name}
        </button>
        {mode === "all" && !st.on && !st.locked && <span className="text-[11.5px] text-muted">skipped</span>}
      </div>
      {isOpen && (
        <div>
          {l === "loading" || l === undefined ? <Busy depth={depth + 1} /> : "error" in l ? <ErrorLine text={l.error} depth={depth + 1} /> : (
            <>
              <FilesLine r={l} depth={depth + 1} />
              {l.folders.map((f) => (
                <Node key={f.path} name={f.name} path={f.path} depth={depth + 1} value={value} mode={mode} listing={listing}
                      open={open} onExpand={onExpand} onTick={onTick} />
              ))}
            </>
          )}
        </div>
      )}
    </div>
  );
}

function FilesLine({ r, depth }: { r: BrowseResult; depth: number }) {
  if (!r.files && !r.other_files) return null;
  return (
    <p className="py-0.5 text-[12px] text-muted" style={{ paddingInlineStart: 34 + depth * 18 }}>
      {r.files ? `${plural(r.files, "readable file")} here` : "No readable files here"}
      {r.other_files ? ` · ${plural(r.other_files, "other file")} skipped (type not read)` : ""}
    </p>
  );
}

function Busy({ depth = 0 }: { depth?: number }) {
  return <p className="flex items-center gap-1.5 py-1 text-[12.5px] text-muted" style={{ paddingInlineStart: 10 + depth * 18 }}>
    <Loader2 size={13} className="animate-spin" />Listing…</p>;
}

function ErrorLine({ text, depth = 0 }: { text: string; depth?: number }) {
  return <p className="py-1 text-[12.5px] text-crit wrap-break-word" style={{ paddingInlineStart: 10 + depth * 18 }}>{text}</p>;
}

function Summary({ value, mode }: { value: Choice; mode: "all" | "some" }) {
  if (mode === "some" && !value.include.length)
    return <p className="text-[12.5px] text-major">Tick at least one folder, or choose “Everything”.</p>;
  return (
    <p className="text-[12.5px] text-text/80">
      {mode === "all" ? "Reads everything" : <>Reads <b className="font-medium">{value.include.join(", ")}</b></>}
      {value.exclude.length ? <>, except <b className="font-medium">{value.exclude.slice(0, 6).join(", ")}{value.exclude.length > 6 && ` and ${value.exclude.length - 6} more`}</b></> : null}.
    </p>
  );
}
