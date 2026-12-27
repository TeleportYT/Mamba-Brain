"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Check, ChevronDown, ChevronRight, CircleCheck, Plus, RefreshCw, Search, X } from "lucide-react";
import { api, getToken, type BrainStatus, type TopoKind, type TopoOverview, type TopoRow, type User } from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { ItemPanel } from "@/components/networks/ItemPanel";
import { PlacePicker } from "@/components/networks/PlacePicker";
import { KIND, KINDS, canHold, input, pathText, sourceText } from "@/components/networks/common";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Ago } from "@/components/ui/ago";
import { errorText, toast, toastError } from "@/lib/toast";
import { cn } from "@/lib/utils";

type View = "all" | "check" | "out";
type Subs = { items: TopoRow[]; total: number };
const LOOSE = 0; // the key of "not placed yet" where items are keyed by their parent's id

export default function NetworksPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [data, setData] = useState<TopoOverview | null>(null);
  const [err, setErr] = useState("");
  const [view, setView] = useState<View>("all");
  const [q, setQ] = useState("");
  const [found, setFound] = useState<Subs | null>(null); // search results, or the ruled-out list
  const [open, setOpen] = useState<Set<number>>(new Set()); // whose subnets are shown
  const [shut, setShut] = useState<Set<number>>(new Set()); // sites, networks and VRFs folded away
  const [subs, setSubs] = useState<Record<number, Subs>>({});
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [cur, setCur] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const [moving, setMoving] = useState(false);
  const [looking, setLooking] = useState(false);
  const [over, setOver] = useState<number | null>(null);
  const dragged = useRef<TopoRow[]>([]);
  const rows = useRef<Map<number, TopoRow>>(new Map()); // every row on screen, for what is selected or dragged

  const loadSubs = useCallback(async (id: number, offset = 0) => {
    const r = await api.topoItems(id === LOOSE ? { loose: true, offset } : { parent: id, offset });
    setSubs((s) => ({ ...s, [id]: { total: r.total, items: offset ? [...(s[id]?.items ?? []), ...r.items] : r.items } }));
  }, []);
  const load = useCallback(async () => {
    try { setData(await api.topology()); setErr(""); } catch (e) { setErr(errorText(e)); }
  }, []);
  const list = useCallback(async () => {
    if (view !== "out" && !q.trim()) { setFound(null); return; }
    try { setFound(await api.topoItems({ q: q.trim(), state: view === "out" ? "rejected" : "live" })); } catch (e) { setErr(errorText(e)); }
  }, [q, view]);
  const changed = useCallback(async () => {
    await Promise.all([load(), list(), ...[...open].map((id) => loadSubs(id).catch(() => {}))]);
  }, [load, list, loadSubs, open]);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    api.brain().then(setStatus).catch(() => {});
    void load();
  }, [load, router]);
  useEffect(() => { const t = setTimeout(() => void list(), 200); return () => clearTimeout(t); }, [list]);

  const items = useMemo(() => data?.items ?? [], [data]);
  const kids = useMemo(() => {
    const m = new Map<number, TopoRow[]>();
    for (const r of items) m.set(r.parent_id ?? LOOSE, [...(m.get(r.parent_id ?? LOOSE) ?? []), r]);
    return m;
  }, [items]);
  // "To check": guesses, and whatever they sit in so they can be judged in place
  const wanted = useMemo(() => {
    if (view !== "check") return null;
    const w = new Set<number>();
    for (const r of items) if (r.state === "guess") { w.add(r.id); r.path.forEach((p) => w.add(p.id)); }
    return w;
  }, [items, view]);

  const canEdit = !!data?.can_edit;
  const act = async (ids: number[], action: "confirm" | "reject" | "restore" | "move", opts: { parent_id?: number | null } = {}) => {
    try {
      const r = await api.bulkTopo(ids, action, opts);
      const n = `${r.changed} ${r.changed === 1 ? "item" : "items"}`;
      toast({ confirm: `${n} confirmed`, reject: `${n} ruled out`, restore: `${n} back on the map`, move: `${n} moved` }[action]);
      setSel(new Set()); setMoving(false);
      await changed();
    } catch (e) { toastError("Could not change the map")(e); }
  };
  const lookAgain = async () => {
    setLooking(true);
    const before = data?.last_run ?? null;
    try {
      await api.runWatcher("network_map");
      for (let i = 0; i < 40; i++) {
        await new Promise((r) => setTimeout(r, 1500));
        const o = await api.topology();
        if (o.last_run !== before) { toast(o.last_status.replace(/^ok: /, "")); break; }
      }
      await changed();
    } catch (e) { toastError("Could not look again")(e); }
    finally { setLooking(false); }
  };

  const fits = (target: TopoRow | null) => dragged.current.length > 0 && dragged.current.every((d) =>
    target === null ? d.parent_id !== null
      : d.id !== target.id && d.parent_id !== target.id && canHold(target.kind, d.kind) && !target.path.some((p) => p.id === d.id));
  const drop = (target: TopoRow | null) => ({
    onDragOver: (e: React.DragEvent) => { if (fits(target)) { e.preventDefault(); e.stopPropagation(); setOver(target?.id ?? LOOSE); } },
    onDragLeave: () => setOver(null),
    onDrop: (e: React.DragEvent) => {
      if (!fits(target)) return;
      e.preventDefault(); e.stopPropagation(); setOver(null);
      void act(dragged.current.map((d) => d.id), "move", { parent_id: target?.id ?? null });
    },
  });
  const flip = (set: React.Dispatch<React.SetStateAction<Set<number>>>, id: number) =>
    set((s) => { const n = new Set(s); if (!n.delete(id)) n.add(id); return n; });

  const line = (r: TopoRow, depth: number, opts: { fold?: boolean; flat?: boolean } = {}) => {
    rows.current.set(r.id, r);
    const out = r.state === "rejected" || r.state === "merged";
    return (
      <div key={r.id} {...(canEdit && !opts.flat ? drop(r) : {})} draggable={canEdit && !out}
           onDragStart={(e) => {
             const ids = sel.has(r.id) ? [...sel] : [r.id];
             dragged.current = ids.map((i) => rows.current.get(i)).filter((v): v is TopoRow => !!v);
             e.dataTransfer.setData("text/plain", r.name); e.dataTransfer.effectAllowed = "move";
           }}
           onDragEnd={() => { dragged.current = []; setOver(null); }}
           className={cn("group flex items-center gap-2 border-b border-edge/60 py-1.5 pe-3 hover:bg-panel-2",
             cur === r.id && "bg-accent/10 hover:bg-accent/10", over === r.id && "bg-accent/20 outline outline-1 -outline-offset-1 outline-accent")}
           style={{ paddingInlineStart: 12 + depth * 22 }}>
        {opts.flat ? null : opts.fold ? (
          <button type="button" aria-label={shut.has(r.id) ? `Open ${r.name}` : `Fold ${r.name}`} aria-expanded={!shut.has(r.id)}
                  onClick={() => flip(setShut, r.id)} className="text-muted hover:text-text">
            {shut.has(r.id) ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
          </button>
        ) : <span className="w-3.5 shrink-0" />}
        {canEdit && <input type="checkbox" aria-label={`Select ${r.name}`} checked={sel.has(r.id)} onChange={() => flip(setSel, r.id)} className="size-3.5 shrink-0 accent-[var(--color-accent)]" />}
        <button type="button" onClick={() => { if (!out) setCur(r.id); }} className="flex min-w-0 flex-1 items-baseline gap-2 text-start">
          <span className="w-14 shrink-0 text-[12px] text-muted">{KIND[r.kind].label}</span>
          <span className="min-w-0">
            <bdi className={cn("wrap-break-word text-[13.5px]", r.kind === "site" && "font-semibold", out && "text-text/60")}>{r.name}</bdi>
            {r.subnets.length > 0 && r.subnets[0] !== r.name && <span className="ms-2 font-mono text-[12px] text-muted">{r.subnets.slice(0, 2).join(", ")}{r.subnets.length > 2 ? ` and ${r.subnets.length - 2} more` : ""}</span>}
            {opts.flat && <span className="ms-2 text-[12px] text-muted">{r.state === "merged" ? <>same as <bdi>{r.merged_into}</bdi></> : r.path.length ? <>in <bdi>{pathText(r)}</bdi></> : "not placed"}</span>}
          </span>
        </button>
        <span className={cn("hidden shrink-0 text-[12px] min-[1200px]:inline", r.seen ? "text-muted" : "text-warn")}>{out ? `by ${r.updated_by}` : sourceText(r)}</span>
        <span className="flex w-[70px] shrink-0 items-center justify-end gap-1">
          {out ? canEdit && <Button size="sm" variant="ghost" onClick={() => void act([r.id], "restore")}>Bring back</Button>
            : r.state === "confirmed" ? <span title={`Confirmed by ${r.updated_by}`}><CircleCheck size={15} className="text-ok" aria-label="Confirmed" /></span>
              : canEdit ? (
                <>
                  <button type="button" title="That's right" aria-label={`${r.name} is right`} onClick={() => void act([r.id], "confirm")} className="rounded border border-edge-2 p-1 text-muted hover:border-ok/60 hover:text-ok"><Check size={13} /></button>
                  <button type="button" title="Not a real one" aria-label={`${r.name} is not real`} onClick={() => void act([r.id], "reject")} className="rounded border border-edge-2 p-1 text-muted hover:border-crit/60 hover:text-crit"><X size={13} /></button>
                </>
              ) : <span className="text-[12px] text-muted">To check</span>}
        </span>
      </div>
    );
  };

  const subnets = (id: number, n: number, depth: number) => {
    if (!n || view === "check") return null;
    const s = subs[id], shown = open.has(id);
    return (
      <div key={`s${id}`}>
        <button type="button" aria-expanded={shown} style={{ paddingInlineStart: 12 + depth * 22 }}
                onClick={() => { flip(setOpen, id); if (!shown) loadSubs(id).catch(toastError("Could not list the subnets")); }}
                className="flex w-full items-center gap-2 border-b border-edge/60 py-1.5 text-start text-[12.5px] text-muted hover:bg-panel-2 hover:text-text">
          {shown ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{n} {n === 1 ? "subnet" : "subnets"}
        </button>
        {shown && s?.items.map((r) => line(r, depth))}
        {shown && s && s.items.length < s.total && (
          <button type="button" onClick={() => loadSubs(id, s.items.length).catch(toastError("Could not list more"))} style={{ paddingInlineStart: 34 + depth * 22 }}
                  className="w-full border-b border-edge/60 py-1.5 text-start text-[12.5px] text-accent hover:bg-panel-2">Show more ({s.total - s.items.length} left)</button>
        )}
      </div>
    );
  };
  const branch = (r: TopoRow, depth: number): React.ReactNode => {
    if (wanted && !wanted.has(r.id)) return null;
    const mine = kids.get(r.id) ?? [];
    const fold = mine.length > 0 || (r.inside ?? 0) > 0;
    return (
      <div key={r.id}>
        {line(r, depth, { fold })}
        {!shut.has(r.id) && <>{mine.map((k) => branch(k, depth + 1))}{subnets(r.id, r.inside ?? 0, depth + 1)}</>}
      </div>
    );
  };

  const roots = kids.get(LOOSE) ?? [];
  const loose = roots.filter((r) => r.kind !== "site" && (!wanted || wanted.has(r.id)));
  const toCheck = KINDS.reduce((n, k) => n + (k === "subnet" ? 0 : data?.to_check[k] ?? 0), 0);
  const chosen = [...sel].map((i) => rows.current.get(i)).filter((v): v is TopoRow => !!v);
  const total = KINDS.reduce((n, k) => n + (data?.counts[k] ?? 0), 0);

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="networks" user={user} status={status} />
      <main className="mx-auto flex min-h-0 w-full max-w-[1700px] flex-1 flex-col gap-3 p-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="max-w-[900px]">
            <h1 className="text-[17px] font-semibold">What The Watcher believes your network looks like</h1>
            <p className="mt-0.5 text-[13px] text-muted">
              Built from APIC and the documents it learned. Tell it what is right, move things where they belong, and it answers from your version.
              {data && !canEdit && " Only admins can change the map."}
            </p>
          </div>
          <div className="flex items-center gap-2">
            {data?.last_run && <span className="text-[12.5px] text-muted">Last looked <Ago iso={data.last_run} /></span>}
            {canEdit && <Button size="sm" variant="outline" onClick={() => void lookAgain()} disabled={looking}><RefreshCw size={13} className={cn(looking && "animate-spin")} />{looking ? "Looking…" : "Look again"}</Button>}
            {canEdit && <Button size="sm" onClick={() => setAdding(true)}><Plus size={14} />Add</Button>}
          </div>
        </div>
        {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[13px] text-crit">{err}</p>}

        <div className="flex min-h-0 flex-1 gap-4">
          <section className="flex min-w-0 flex-1 flex-col rounded-lg border border-edge bg-panel" aria-label="Network map">
            <div className="flex flex-wrap items-center gap-3 border-b border-edge px-3 py-2">
              <div className="flex gap-1" role="tablist">
                {([["all", "Everything", 0], ["check", "To check", toCheck], ["out", "Ruled out", data?.ruled_out ?? 0]] as [View, string, number][]).map(([v, label, n]) => (
                  <button key={v} type="button" role="tab" aria-selected={view === v} onClick={() => { setView(v); setSel(new Set()); }}
                          className={cn("rounded px-2.5 py-1 text-[13px]", view === v ? "bg-panel-2 text-text" : "text-muted hover:text-text")}>
                    {label}{n ? <span className="ms-1.5 text-muted">{n}</span> : null}
                  </button>
                ))}
              </div>
              {data && <span className="text-[12.5px] text-muted">{KINDS.map((k) => `${data.counts[k] ?? 0} ${data.counts[k] === 1 ? (k === "vrf" ? "VRF" : k) : KIND[k].many}`).join(", ")}</span>}
              <label className="relative ms-auto w-64">
                <Search size={14} className="absolute start-2.5 top-2 text-muted" />
                <input className={cn(input, "h-8 ps-8")} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find a name or subnet" aria-label="Find a name or subnet" />
              </label>
            </div>
            {canEdit && sel.size > 0 && (
              <div className="border-b border-edge bg-panel-2 px-3 py-2">
                <div className="flex flex-wrap items-center gap-2 text-[13px]">
                  <span className="me-1">{sel.size} selected</span>
                  {view === "out" ? <Button size="sm" onClick={() => void act([...sel], "restore")}>Bring back</Button> : (
                    <>
                      <Button size="sm" onClick={() => void act([...sel], "confirm")}>That&apos;s right</Button>
                      <Button size="sm" variant="outline" onClick={() => setMoving((m) => !m)}>Move to…</Button>
                      <Button size="sm" variant="outline" onClick={() => void act([...sel], "reject")}>Not real ones</Button>
                    </>
                  )}
                  <Button size="sm" variant="ghost" onClick={() => { setSel(new Set()); setMoving(false); }}>Clear</Button>
                </div>
                {moving && (
                  <div className="mt-2 max-w-[520px]">
                    <PlacePicker none="Nowhere yet" placeholder="Move them to which site, network or VRF?" onCancel={() => setMoving(false)}
                                 items={items.filter((t) => chosen.every((c) => c.id !== t.id && canHold(t.kind, c.kind) && !t.path.some((p) => p.id === c.id)))}
                                 onPick={(t) => void act([...sel], "move", { parent_id: t?.id ?? null })} />
                  </div>
                )}
              </div>
            )}
            <div className="min-h-0 flex-1 overflow-y-auto">
              {!data && !err && <p className="p-4 text-[13px] text-muted">Loading…</p>}
              {found ? (
                <>
                  {found.items.map((r) => line(r, 0, { flat: true }))}
                  {found.total > found.items.length && <p className="px-3 py-2 text-[12.5px] text-muted">{found.total - found.items.length} more. Type more of the name.</p>}
                  {found.total === 0 && <p className="p-4 text-[13px] text-muted">{q.trim() ? "Nothing on the map has that name." : "Nothing is ruled out."}</p>}
                </>
              ) : data && view !== "out" && (
                <>
                  {roots.filter((r) => r.kind === "site").map((r) => branch(r, 0))}
                  {(loose.length > 0 || (view === "all" && data.loose_subnets > 0)) && (
                    <div {...(canEdit ? drop(null) : {})} className={cn(over === LOOSE && "bg-accent/10")}>
                      <p className="border-b border-edge/60 bg-panel-2/60 px-3 py-2 text-[13px] font-semibold">Not placed yet
                        <span className="ms-2 text-[12.5px] font-normal text-muted">The Watcher does not know which site these are in.{canEdit && " Drag them there, or select them and use Move to."}</span></p>
                      {loose.map((r) => branch(r, 0))}
                      {subnets(LOOSE, data.loose_subnets, 0)}
                    </div>
                  )}
                  {total === 0 && <p className="p-4 text-[13px] text-muted">{data.last_run ? "The Watcher found no sites, networks or VRFs yet. Add your APIC on the Sites page or documents on the Sources page, or add one here." : "The Watcher has not looked yet. It looks by itself every hour, or use Look again."}</p>}
                  {total > 0 && view === "check" && toCheck === 0 && <p className="p-4 text-[13px] text-muted">Every site, network and VRF is checked.</p>}
                </>
              )}
            </div>
          </section>
          {cur !== null && data && (
            <aside className="flex w-[400px] shrink-0 flex-col rounded-lg border border-edge bg-panel" aria-label="Details">
              <ItemPanel id={cur} items={items} canEdit={canEdit} onClose={() => setCur(null)}
                         onChanged={(id) => { if (id !== undefined) setCur(id); void changed(); }} />
            </aside>
          )}
        </div>
      </main>
      {adding && <AddDialog items={items} onClose={() => setAdding(false)} onAdded={(id) => { setAdding(false); setCur(id); void changed(); }} />}
    </div>
  );
}

function AddDialog({ items, onClose, onAdded }: { items: TopoRow[]; onClose: () => void; onAdded: (id: number) => void }) {
  const [kind, setKind] = useState<TopoKind>("network");
  const [name, setName] = useState("");
  const [parent, setParent] = useState<TopoRow | null>(null);
  const [picking, setPicking] = useState(false);
  const [err, setErr] = useState("");
  const up = parent && canHold(parent.kind, kind) ? parent : null;
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    try { onAdded((await api.addTopo({ kind, name: name.trim(), parent_id: up?.id ?? null })).id); toast(`${name.trim()} added`); }
    catch (x) { setErr(errorText(x)); }
  };
  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent title="Add something The Watcher missed" className="max-w-lg">
        <form onSubmit={save} className="space-y-4">
          <div className="grid grid-cols-4 overflow-hidden rounded-md border border-edge">
            {KINDS.map((k) => (
              <button key={k} type="button" aria-pressed={kind === k} onClick={() => setKind(k)}
                      className={cn("border-e border-edge py-1.5 text-[13px] last:border-e-0", kind === k ? "bg-accent/15 font-medium" : "text-muted hover:bg-panel-2")}>{KIND[k].label}</button>
            ))}
          </div>
          <label className="block space-y-1"><span className="text-[12.5px] font-medium">Name</span>
            <input autoFocus className={input} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required /></label>
          {kind !== "site" && (
            <div className="space-y-1"><span className="text-[12.5px] font-medium">Where does it belong?</span>
              {picking ? <PlacePicker items={items.filter((r) => canHold(r.kind, kind))} none="Nowhere yet" placeholder="Type a site, network or VRF"
                                      onCancel={() => setPicking(false)} onPick={(r) => { setParent(r); setPicking(false); }} />
                : <button type="button" onClick={() => setPicking(true)} className={cn(input, "text-start")}>{up ? <bdi>{[...up.path.map((p) => p.name), up.name].join(" / ")}</bdi> : <span className="text-muted">Choose</span>}</button>}
            </div>
          )}
          {err && <p className="text-[12.5px] text-crit">{err}</p>}
          <Button type="submit" disabled={!name.trim()}>Add</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
