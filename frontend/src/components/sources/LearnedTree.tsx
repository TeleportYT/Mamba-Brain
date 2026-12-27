"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Folder, FolderOpen, Loader2, Search, Trash2 } from "lucide-react";
import { api, type LearnedFile, type LearnedFolder, type LearnedLevel, type SourceRow } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Ago } from "@/components/ui/ago";
import { textDir } from "@/lib/bidi";
import { cn } from "@/lib/utils";
import { DocIcon, errText, plural } from "./common";

type Picked = { path: string; label: string; documents: number; folder: boolean };
type Level = LearnedLevel | "loading" | { error: string };

/**
 * What The Watcher remembers from one source, as folders. Admins tick any number of folders and documents, at any
 * depth, and forget them in one go. It is read from the index, not the share, so it also shows material learned
 * long ago or whose file is gone. A tick on a folder covers everything under it.
 */
export function LearnedTree({ s, admin, onChanged }: { s: SourceRow; admin: boolean; onChanged: () => void }) {
  const conf = s.kind === "confluence";
  const what = conf ? "page" : "document";
  const key = useCallback((p: string) => (s.kind === "smb" ? p.toLowerCase() : p), [s.kind]);
  const [levels, setLevels] = useState<Record<string, Level>>({});
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [picked, setPicked] = useState<Map<string, Picked>>(new Map());
  const [q, setQ] = useState("");
  const [found, setFound] = useState<Level | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const needle = q.trim();

  const load = useCallback(async (path: string) => {
    setLevels((l) => ({ ...l, [path]: l[path] ?? "loading" }));
    try { const r = await api.learnedFolder(s.id, path); setLevels((l) => ({ ...l, [path]: r })); }
    catch (e) { setLevels((l) => ({ ...l, [path]: { error: errText(e) } })); }
  }, [s.id]);
  useEffect(() => { void load(""); }, [load]);

  useEffect(() => {
    if (!needle) { setFound(null); return; }
    let live = true;
    const t = setTimeout(() => {
      setFound((f) => f ?? "loading");
      api.learnedFolder(s.id, "", needle).then((r) => { if (live) setFound(r); })
        .catch((e) => { if (live) setFound({ error: errText(e) }); });
    }, 200);
    return () => { live = false; clearTimeout(t); };
  }, [needle, s.id]);

  const covered = (path: string, by = picked) => {
    const k = key(path);
    for (let i = k.indexOf("/"); i > 0; i = k.indexOf("/", i + 1)) if (by.get(k.slice(0, i))?.folder) return true;
    return false;
  };
  const isOn = (path: string) => picked.has(key(path)) || covered(path);

  const setMany = (items: Picked[], on: boolean) => {
    const next = new Map(picked);
    for (const it of items) {
      const k = key(it.path);
      if (!on) { next.delete(k); continue; }
      if (covered(it.path, next)) continue; // a search can list a folder and what is in it: count it once
      if (it.folder) for (const other of [...next.keys()]) if (other.startsWith(k + "/")) next.delete(other);
      next.set(k, it);
    }
    setPicked(next); setConfirm(false); setMsg(null);
  };

  const expand = (path: string) => {
    const next = new Set(open);
    if (next.has(path)) next.delete(path);
    else { next.add(path); if (!levels[path]) void load(path); }
    setOpen(next);
  };

  const sel = useMemo(() => {
    const all = [...picked.values()];
    const folders = all.filter((x) => x.folder), files = all.filter((x) => !x.folder);
    const docs = all.reduce((n, x) => n + x.documents, 0);
    const parts = [folders.length && plural(folders.length, "folder"), files.length && plural(files.length, `single ${what}`)].filter(Boolean);
    return { all, docs, text: `${parts.join(" and ")}${folders.length ? ` (${plural(docs, what)} in total)` : ""}` };
  }, [picked, what]);

  const forget = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await api.forget(s.id, sel.all.map((x) => x.path));
      setMsg({ text: `Forgot ${plural(r.forgotten, what)}. ${sel.all.length === 1 ? "It is" : "They are"} skipped from now on (undo under Edit, “Skipped”).` });
      setPicked(new Map()); setConfirm(false); setOpen(new Set()); setLevels({}); setQ("");
      await load("");
      onChanged();
    } catch (e) { setMsg({ text: errText(e), bad: true }); }
    finally { setBusy(false); }
  };

  const folderItem = (f: LearnedFolder): Picked => ({ path: f.path, label: f.path, documents: f.documents, folder: true });
  const fileItem = (d: LearnedFile): Picked => ({ path: d.rel, label: d.title || d.rel, documents: 1, folder: false });

  const tick = (it: Picked) => admin && (
    <input type="checkbox" checked={isOn(it.path)} disabled={covered(it.path)} onChange={(e) => setMany([it], e.target.checked)}
           className="size-4 shrink-0 accent-[var(--color-accent)]" aria-label={`Select ${it.label}`}
           title={covered(it.path) ? "The folder above is selected, so this is included" : undefined} />
  );

  const folderRow = (f: LearnedFolder, depth: number, fullPath: boolean) => {
    const isOpen = open.has(f.path);
    const Icon = isOpen ? FolderOpen : Folder;
    return (
      <div key={`d:${f.path}`}>
        <div className="flex items-center gap-1.5 rounded px-1 py-1 hover:bg-panel-2" style={{ paddingInlineStart: 4 + depth * 18 }}>
          <button type="button" onClick={() => expand(f.path)} className="grid size-5 shrink-0 place-items-center rounded text-muted hover:text-text"
                  aria-label={isOpen ? `Close ${f.name}` : `Open ${f.name}`} aria-expanded={isOpen}>
            {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          </button>
          {tick(folderItem(f))}
          <Icon size={14} className={cn("shrink-0", isOn(f.path) ? "text-accent" : "text-muted")} />
          <button type="button" onClick={() => expand(f.path)} className="min-w-0 flex-1 text-left text-[13px] wrap-break-word">
            {fullPath ? f.path : f.name}
          </button>
          <span className="shrink-0 text-[12px] tabular-nums text-muted">{plural(f.documents, what)}</span>
        </div>
        {isOpen && level(levels[f.path], depth + 1)}
      </div>
    );
  };

  const fileRow = (d: LearnedFile, depth: number, fullPath: boolean) => (
    <div key={`f:${d.id}`} className="flex items-start gap-1.5 rounded px-1 py-1 text-[12.5px] hover:bg-panel-2" style={{ paddingInlineStart: 30 + depth * 18 }}>
      <span className="flex h-5 shrink-0 items-center gap-1.5">{tick(fileItem(d))}<DocIcon /></span>
      <span className="min-w-0 flex-1 wrap-break-word" dir={textDir(d.title)}>
        {d.title || d.rel}
        <span className="text-muted" dir="ltr"> · {conf ? `page ${d.rel}` : fullPath ? d.rel : d.rel.split("/").pop()}</span>
        {d.error && <span className="block text-major">{d.error}</span>}
      </span>
      <span className="shrink-0 text-[12px] text-muted"><Ago iso={d.indexed_at} /></span>
    </div>
  );

  function level(l: Level | undefined, depth: number, fullPath = false): React.ReactNode {
    const pad = { paddingInlineStart: 10 + depth * 18 };
    if (l === undefined || l === "loading")
      return <p className="flex items-center gap-1.5 py-1 text-[12.5px] text-muted" style={pad}><Loader2 size={13} className="animate-spin" />Loading…</p>;
    if ("error" in l) return <p className="py-1 text-[12.5px] text-crit wrap-break-word" style={pad}>{l.error}</p>;
    return (
      <>
        {l.folders.map((f) => folderRow(f, depth, fullPath))}
        {l.files.map((d) => fileRow(d, depth, fullPath))}
        {(l.more_folders > 0 || l.more_files > 0) && (
          <p className="py-1 text-[12px] text-muted" style={pad}>
            And {[l.more_folders && plural(l.more_folders, "more folder"), l.more_files && `${l.more_files.toLocaleString()} more ${what}s`].filter(Boolean).join(" and ")}. Use the search box to find {conf ? "them" : "them, or select the whole folder"}.
          </p>
        )}
      </>
    );
  }

  const root = levels[""];
  const shown = needle ? (found ?? "loading") : root;
  const listed = shown && shown !== "loading" && !("error" in shown) ? shown : null;
  const items = listed ? [...listed.folders.map(folderItem), ...listed.files.map(fileItem)] : [];
  const allOn = items.length > 0 && items.every((x) => isOn(x.path));
  const total = root && root !== "loading" && !("error" in root) ? root.total : null;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-[12.5px] font-semibold">Learned from here{total !== null ? ` (${total.toLocaleString()})` : ""}</p>
        <span className="flex-1" />
        <div className="relative w-64">
          <Search size={13} className="pointer-events-none absolute start-2 top-2 text-muted" />
          <input className="h-7 w-full rounded-md border border-edge bg-bg ps-7 pe-2 text-[12.5px] outline-none focus:border-accent"
                 value={q} onChange={(e) => setQ(e.target.value)} placeholder={conf ? "Find a page" : "Find a folder or document"} />
        </div>
      </div>
      {total === 0 ? <p className="text-[12.5px] text-muted">Nothing learned from this source yet.</p> : (
        <>
          {admin && (
            <div className="flex min-h-8 flex-wrap items-center gap-2 text-[12.5px]">
              <label className="flex items-center gap-1.5 ps-1">
                <input type="checkbox" checked={allOn} disabled={!items.length} onChange={(e) => setMany(items.filter((x) => !covered(x.path)), e.target.checked)}
                       className="size-4 accent-[var(--color-accent)]" />
                {needle ? "Select all matches" : "Select all"}
              </label>
              <span className="min-w-0 flex-1 text-muted">
                {sel.all.length ? `Selected: ${sel.text}` : `Tick ${conf ? "pages" : "folders or documents"} The Watcher should forget.`}
              </span>
              {sel.all.length > 0 && !confirm && <>
                <Button size="sm" variant="ghost" onClick={() => setPicked(new Map())}>Clear</Button>
                <Button size="sm" variant="outline" onClick={() => { setConfirm(true); setMsg(null); }}><Trash2 size={13} />Forget selected</Button>
              </>}
            </div>
          )}
          {confirm && (
            <div className="space-y-2 rounded-md border border-crit/30 bg-crit/5 px-3 py-2 text-[12.5px]">
              <p>Forget {sel.text}? The Watcher stops using {sel.docs === 1 ? "it" : "them"} now and skips {sel.all.length === 1 ? "it" : "them"} in every later sync. The files themselves are not touched.</p>
              <ul className="max-h-32 overflow-y-auto text-text/80">
                {sel.all.slice(0, 50).map((x) => <li key={x.path} className="wrap-break-word" dir={textDir(x.label)}>{x.label}{x.folder && <span className="text-muted" dir="ltr"> · {plural(x.documents, what)}</span>}</li>)}
                {sel.all.length > 50 && <li className="text-muted">and {(sel.all.length - 50).toLocaleString()} more</li>}
              </ul>
              <div className="flex justify-end gap-2">
                <Button size="sm" variant="outline" onClick={() => setConfirm(false)} disabled={busy}>Keep</Button>
                <Button size="sm" className="bg-crit text-white hover:bg-crit/90" onClick={forget} disabled={busy}>{busy ? "Forgetting…" : "Forget"}</Button>
              </div>
            </div>
          )}
          {msg && <p className={cn("text-[12.5px]", msg.bad ? "text-crit" : "text-text/80")}>{msg.text}</p>}
          <div className="max-h-[420px] overflow-y-auto rounded-md border border-edge bg-bg p-1.5">
            {listed && !items.length ? <p className="px-2 py-1.5 text-[12.5px] text-muted">No match.</p> : level(shown, 0, !!needle)}
          </div>
        </>
      )}
      {total === 0 && msg && <p className="text-[12.5px] text-text/80">{msg.text}</p>}
    </div>
  );
}
