"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Check, ChevronDown, ChevronRight, Search, X } from "lucide-react";
import { api, type ReviewItem, type ReviewList, type SourceRow } from "@/lib/api";
import { textDir } from "@/lib/bidi";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { errText, input, plural } from "./common";
import { toastError } from "@/lib/toast";
import { Ago } from "@/components/ui/ago";

type Status = "pending" | "approved" | "rejected";

/** What is waiting to be learned, and what was decided. Engineers see it; admins decide. */
export function ReviewQueue({ status, sources, canDecide, onChanged }: {
  status: Status; sources: SourceRow[]; canDecide: boolean; onChanged: () => void;
}) {
  const [data, setData] = useState<ReviewList | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sourceId, setSourceId] = useState<number | null>(null);
  const [q, setQ] = useState("");
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [done, setDone] = useState<string | null>(null);

  const load = useCallback(async () => {
    try { setData(await api.reviewList(status, sourceId, q.trim())); setErr(null); }
    catch (e) { setErr(errText(e)); }
  }, [status, sourceId, q]);

  useEffect(() => { const t = setTimeout(() => void load(), 200); return () => clearTimeout(t); }, [load]);
  useEffect(() => { setSel(new Set()); setOpen(null); }, [status, sourceId, q]);

  const items = data?.items ?? [];
  const allOn = items.length > 0 && items.every((i) => sel.has(i.id));
  const groups = useMemo(() => {
    const g = new Map<string, ReviewItem[]>();
    for (const i of items) {
      const k = i.source || "Removed source";
      g.set(k, [...(g.get(k) ?? []), i]);
    }
    return [...g.entries()];
  }, [items]);

  const decide = async (decision: "approve" | "reject", ids: number[]) => {
    if (!ids.length) return;
    setBusy(true); setDone(null);
    try {
      const r = await api.decide({ ids, decision, note: note.trim() });
      setDone(decision === "approve"
        ? `${plural(r.decided, "item")} approved. ${r.learning ? "Learning them now; they show up in answers within a few minutes." : ""}`
        : `${plural(r.decided, "item")} turned down. ${status === "pending" ? "They won't be learned unless they change." : ""}`);
      setSel(new Set()); setNote("");
      await load(); onChanged();
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <select className={cn(input, "w-auto min-w-48")} value={sourceId ?? ""} onChange={(e) => setSourceId(e.target.value ? Number(e.target.value) : null)}>
          <option value="">All sources</option>
          {sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
        <div className="relative min-w-56 flex-1">
          <Search size={14} className="pointer-events-none absolute start-2.5 top-2.5 text-muted" />
          <input className={cn(input, "ps-8")} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by name or folder" />
        </div>
        {data && <span className="text-[12.5px] text-muted">{plural(data.total, "item")}</span>}
      </div>

      {canDecide && items.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-edge bg-panel-2/60 px-3 py-2">
          <label className="flex items-center gap-2 text-[13px]">
            <input type="checkbox" className="size-4 accent-[var(--color-accent)]" checked={allOn}
                   onChange={() => setSel(allOn ? new Set() : new Set(items.map((i) => i.id)))} />
            {sel.size ? `${sel.size} selected` : "Select all shown"}
          </label>
          <input className={cn(input, "h-8 max-w-72 flex-1")} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note for the audit log (optional)" />
          <span className="flex-1" />
          {status !== "approved" && <Button size="sm" onClick={() => decide("approve", [...sel])} disabled={busy || !sel.size}><Check size={13} />Approve{sel.size ? ` ${sel.size}` : ""}</Button>}
          {status !== "rejected" && <Button size="sm" variant="danger" onClick={() => decide("reject", [...sel])} disabled={busy || !sel.size}><X size={13} />{status === "approved" ? "Stop using" : "Turn down"}{sel.size ? ` ${sel.size}` : ""}</Button>}
        </div>
      )}
      {done && <p className="rounded-md border border-ok/30 bg-ok/10 px-3 py-2 text-[12.5px] text-ok">{done}</p>}
      {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[12.5px] text-crit">{err}</p>}
      {!data && !err && <p className="text-[13px] text-muted">Loading…</p>}
      {data && items.length === 0 && (
        <p className="rounded-md border border-edge px-3 py-6 text-center text-[13px] text-muted">
          {status === "pending" ? "Nothing is waiting. New and changed material from sources with approval on shows up here after each sync." : "Nothing here yet."}
        </p>
      )}

      {groups.map(([name, rows]) => (
        <div key={name} className="overflow-hidden rounded-md border border-edge">
          <div className="flex items-center gap-2 bg-panel-2 px-3 py-1.5 text-[12.5px]">
            <span className="font-medium">{name}</span><span className="text-muted">{plural(rows.length, "item")}</span>
          </div>
          <ul>
            {rows.map((i) => (
              <Row key={i.id} i={i} status={status} selected={sel.has(i.id)} canDecide={canDecide} open={open === i.id} busy={busy}
                   onSelect={() => { const n = new Set(sel); if (n.has(i.id)) n.delete(i.id); else n.add(i.id); setSel(n); }}
                   onOpen={() => setOpen(open === i.id ? null : i.id)} onDecide={(d) => decide(d, [i.id])} />
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function Row({ i, status, selected, canDecide, open, busy, onSelect, onOpen, onDecide }: {
  i: ReviewItem; status: Status; selected: boolean; canDecide: boolean; open: boolean; busy: boolean;
  onSelect: () => void; onOpen: () => void; onDecide: (d: "approve" | "reject") => void;
}) {
  const [full, setFull] = useState<ReviewItem | null>(null);
  useEffect(() => { if (open && !full) api.reviewItem(i.id).then(setFull).catch(toastError("Could not load this item")); }, [open, full, i.id]);
  const folder = i.rel.includes("/") ? i.rel.slice(0, i.rel.lastIndexOf("/")) : "";
  return (
    <li className={cn("border-t border-edge first:border-t-0", selected && "bg-accent/5")}>
      <div className="flex items-start gap-2.5 px-3 py-2">
        {canDecide && <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]" checked={selected} onChange={onSelect} aria-label={`Select ${i.title}`} />}
        <button type="button" onClick={onOpen} className="mt-0.5 shrink-0 text-muted hover:text-text" aria-label={open ? "Hide preview" : "Show preview"}>
          {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
        <div className="min-w-0 flex-1">
          <button type="button" onClick={onOpen} className="text-left text-[13.5px] font-medium wrap-break-word hover:underline" dir={textDir(i.title)}>{i.title || i.rel}</button>
          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-muted">
            <Badge tone={i.change === "changed" ? "major" : "accent"}>{i.change === "changed" ? "Changed" : "New"}</Badge>
            <span className="uppercase">{i.doc_type}</span>
            {i.pages > 0 && <span>{plural(i.pages, "page")}</span>}
            {folder && <span className="font-mono wrap-break-word">{folder}/</span>}
            {i.size_bytes != null && <span>{fmtSize(i.size_bytes)}</span>}
            <span>{status === "pending" ? <>seen <Ago iso={i.first_seen} /></> : <>{status} by {i.decided_by || "?"} <Ago iso={i.decided_at} /></>}</span>
            {i.note && <span className="italic">“{i.note}”</span>}
          </p>
        </div>
        {canDecide && (
          <div className="flex shrink-0 gap-1.5">
            {status !== "approved" && <Button size="sm" variant="outline" onClick={() => onDecide("approve")} disabled={busy}><Check size={13} />Approve</Button>}
            {status !== "rejected" && <Button size="sm" variant="ghost" onClick={() => onDecide("reject")} disabled={busy}><X size={13} />{status === "approved" ? "Stop using" : "Turn down"}</Button>}
          </div>
        )}
      </div>
      {open && (
        <div className="space-y-2 border-t border-edge bg-bg px-3 py-2.5 text-[12.5px]" style={{ paddingInlineStart: canDecide ? 60 : 36 }}>
          <p className="break-all font-mono text-[11.5px] text-muted">{i.path}</p>
          {full?.learned_version && <p className="text-text/80">The version approved before (<Ago iso={full.learned_version.indexed_at} />) stays in use until this one is decided.</p>}
          <Preview text={(full ?? i).preview} />
          <p className="text-[11.5px] text-muted">The first part of the text as The Watcher would read it, with passwords and keys blanked. {i.sections > 0 && `${plural(i.sections, "section")} in all.`}</p>
        </div>
      )}
    </li>
  );
}

function Preview({ text }: { text: string }) {
  const blocks = text.split(/\n{2,}/).filter((b) => b.trim());
  return (
    <div className="max-h-80 space-y-2 overflow-y-auto rounded-md border border-edge bg-panel p-3 leading-relaxed">
      {blocks.length ? blocks.map((b, n) => <p key={n} dir={textDir(b)} className="whitespace-pre-wrap wrap-break-word">{b}</p>)
        : <p className="text-muted">No text.</p>}
    </div>
  );
}

function Badge({ tone, children }: { tone: "accent" | "major"; children: React.ReactNode }) {
  return <span className={cn("rounded-full border px-1.5 py-px text-[11px]", tone === "major" ? "border-major/40 bg-major/10 text-major" : "border-accent/40 bg-accent/10 text-accent")}>{children}</span>;
}

function fmtSize(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}
