"use client";
import { useCallback, useEffect, useState } from "react";
import { Check, X } from "lucide-react";
import { api, type TopoIn, type TopoItem, type TopoKind, type TopoRow } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Ago } from "@/components/ui/ago";
import { textDir } from "@/lib/bidi";
import { errorText, toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { KIND, KINDS, canHold, input, pathText } from "./common";
import { PlacePicker } from "./PlacePicker";

const HOW: Record<string, string> = {
  label: "folder label", glossary: "glossary", table: "table row", config: "device config", text: "text", model: "read by the AI model",
};

/** One item: what it is, where it sits, what the team calls it, and why The Watcher believes it. */
export function ItemPanel({ id, items, canEdit, onChanged, onClose }: {
  id: number; items: TopoRow[]; canEdit: boolean; onChanged: (selected?: number | null) => void; onClose: () => void;
}) {
  const [x, setX] = useState<TopoItem | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [pick, setPick] = useState<"" | "place" | "merge">("");
  const [name, setName] = useState("");
  const [aliases, setAliases] = useState("");
  const [note, setNote] = useState("");

  const show = useCallback((r: TopoItem) => { setX(r); setName(r.name); setAliases(r.aliases.join(", ")); setNote(r.note); }, []);
  useEffect(() => {
    let alive = true;
    setX(null); setErr(""); setPick("");
    api.topoItem(id).then((r) => { if (alive) show(r); }).catch((e) => { if (alive) setErr(errorText(e)); });
    return () => { alive = false; };
  }, [id, show]);

  const run = async (what: () => Promise<TopoItem | null>, said: string) => {
    setBusy(true); setErr("");
    try {
      const r = await what();
      if (r) show(r);
      setPick(""); toast(said); onChanged(r ? r.id : null);
    } catch (e) { setErr(errorText(e)); }
    finally { setBusy(false); }
  };
  const edit = (body: TopoIn, said: string) => run(() => api.editTopo(id, body), said);
  const bulk = (action: "confirm" | "reject", inside: boolean, said: string) =>
    run(async () => { await api.bulkTopo([id], action, { inside }); return api.topoItem(id); }, said);

  if (!x) return <div className="p-4 text-[13px] text-muted">{err || "Loading…"}</div>;

  const under = (r: TopoRow) => r.path.some((p) => p.id === x.id);
  const places = items.filter((r) => r.id !== x.id && canHold(r.kind, x.kind) && !under(r));
  const others = items.filter((r) => r.id !== x.id && !under(r)).sort((a, b) => Number(b.kind === x.kind) - Number(a.kind === x.kind));
  const list = aliases.split(",").map((a) => a.trim()).filter(Boolean);
  const dirty = name.trim() !== x.name || list.join() !== x.aliases.join() || note.trim() !== x.note;
  const edited = x.origin !== "team" && (x.fixed.length > 0 || x.state === "confirmed" || x.aliases.length > 0 || !!x.note);
  const differs = x.guess && (x.guess.kind !== x.kind || x.guess.name !== x.name || (x.guess.parent || "") !== (x.path.at(-1)?.name ?? ""));

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-start justify-between gap-3 border-b border-edge px-4 py-3">
        <div className="min-w-0">
          <h2 className="wrap-break-word text-[16px] font-semibold"><bdi>{x.name}</bdi></h2>
          <p className="mt-0.5 text-[12.5px] text-muted">
            {x.state === "confirmed" ? <>Confirmed by {x.updated_by}, <Ago iso={x.updated_at} /></>
              : x.state === "rejected" ? <>Ruled out by {x.updated_by}</> : "The Watcher's guess, nobody checked it yet"}
          </p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close" className="text-muted hover:text-text"><X size={17} /></button>
      </div>

      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-4">
        {canEdit && x.state === "guess" && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={busy} onClick={() => bulk("confirm", false, `${x.name} confirmed`)}><Check size={13} />That&apos;s right</Button>
            {x.below > 0 && <Button size="sm" variant="outline" disabled={busy} onClick={() => bulk("confirm", true, `${x.name} and what is inside confirmed`)}>Right, with all {x.below} inside</Button>}
            <Button size="sm" variant="outline" disabled={busy} onClick={() => bulk("reject", false, `${x.name} ruled out`)}>Not a real one</Button>
          </div>
        )}

        <section className="space-y-1.5">
          <p className="text-[12.5px] font-medium">What is it?</p>
          <div className="grid grid-cols-4 overflow-hidden rounded-md border border-edge" role="radiogroup" aria-label="What is it?">
            {KINDS.map((k: TopoKind) => (
              <button key={k} type="button" role="radio" aria-checked={x.kind === k} disabled={!canEdit || busy} title={KIND[k].help}
                      onClick={() => { if (k !== x.kind) void edit({ kind: k }, `${x.name} is a ${k === "vrf" ? "VRF" : k}`); }}
                      className={cn("border-e border-edge px-2 py-1.5 text-[13px] last:border-e-0",
                        x.kind === k ? "bg-accent/15 font-medium text-text" : "text-muted enabled:hover:bg-panel-2 enabled:hover:text-text")}>
                {KIND[k].label}
              </button>
            ))}
          </div>
          <p className="text-[12px] text-muted">{KIND[x.kind].help}.</p>
        </section>

        {x.kind !== "site" && (
          <section className="space-y-1.5">
            <p className="text-[12.5px] font-medium">Where does it belong?</p>
            {pick === "place" ? (
              <PlacePicker items={places} none="Nowhere yet" placeholder="Type a site, network or VRF" onCancel={() => setPick("")}
                           onPick={(r) => void edit({ parent_id: r?.id ?? null }, r ? `${x.name} moved to ${r.name}` : `${x.name} is not placed`)} />
            ) : (
              <div className="flex items-center justify-between gap-2 rounded-md border border-edge px-3 py-2">
                <span className="min-w-0 wrap-break-word text-[13px]">{x.path.length ? <bdi>{pathText(x)}</bdi> : <span className="text-muted">Not placed yet</span>}</span>
                {canEdit && <Button size="sm" variant="ghost" onClick={() => setPick("place")}>Move</Button>}
              </div>
            )}
          </section>
        )}

        {(x.subnets.length > 0 || x.vlan) && (
          <section className="space-y-1">
            <p className="text-[12.5px] font-medium">Addresses</p>
            <p className="wrap-break-word font-mono text-[12px] text-text/85">{[...x.subnets, x.vlan && `VLAN ${x.vlan}`].filter(Boolean).join(", ")}</p>
          </section>
        )}

        {canEdit ? (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void edit({ name: name.trim(), aliases: list, note: note.trim() }, "Saved"); }}>
            <label className="block space-y-1"><span className="text-[12.5px] font-medium">Name</span>
              <input className={input} dir={textDir(name)} value={name} onChange={(e) => setName(e.target.value)} maxLength={120} /></label>
            <label className="block space-y-1"><span className="text-[12.5px] font-medium">Also called</span>
              <input className={input} value={aliases} onChange={(e) => setAliases(e.target.value)} placeholder="Other names, separated by commas" /></label>
            <label className="block space-y-1"><span className="text-[12.5px] font-medium">Tell The Watcher about it</span>
              <textarea className={cn(input, "h-16 py-2")} dir={textDir(note)} value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000}
                        placeholder="For example: card payments, only in DC1" /></label>
            {dirty && <Button type="submit" size="sm" disabled={busy || !name.trim()}>Save</Button>}
          </form>
        ) : (x.aliases.length > 0 || x.note) && (
          <section className="space-y-1 text-[13px]">
            {x.aliases.length > 0 && <p><span className="text-muted">Also called </span>{x.aliases.join(", ")}</p>}
            {x.note && <p dir={textDir(x.note)}>{x.note}</p>}
          </section>
        )}
        {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[12.5px] text-crit">{err}</p>}

        <section className="space-y-1.5">
          <p className="text-[12.5px] font-medium">Why The Watcher believes it</p>
          {differs && x.guess && (
            <p className="text-[12.5px] text-muted">
              On its own it would say: {KIND[x.guess.kind].label} <bdi>{x.guess.name}</bdi>{x.guess.parent ? <> in <bdi>{x.guess.parent}</bdi></> : null}.
            </p>
          )}
          <ul className="space-y-2">
            {x.evidence.map((e, i) => (
              <li key={i} className="rounded-md border border-edge px-3 py-2 text-[12.5px]">
                {e.from === "apic" ? (
                  <><p>{e.what}{e.where ? ` on ${e.site}` : ""}</p>{e.where && <p className="break-all font-mono text-[11.5px] text-muted">{e.where}</p>}</>
                ) : (
                  <><p className="text-text/85" dir={textDir(e.quote ?? "")}>{e.quote}</p>
                    <p className="mt-1 wrap-break-word text-muted"><bdi>{e.title}</bdi> · {HOW[e.how ?? ""] ?? e.how}</p></>
                )}
              </li>
            ))}
          </ul>
          {x.evidence_count > x.evidence.length && <p className="text-[12px] text-muted">and {x.evidence_count - x.evidence.length} more places</p>}
          {x.evidence.length === 0 && <p className="text-[12.5px] text-muted">{x.origin === "team" ? `${x.updated_by} added it.` : "The last look did not find it anywhere. It stays because the team set it."}</p>}
        </section>

        {canEdit && (
          <section className="space-y-2 border-t border-edge pt-4">
            {pick === "merge" ? (
              <PlacePicker items={others} placeholder="Which one is it the same as?" onCancel={() => setPick("")}
                           onPick={(r) => { if (r) void run(() => api.mergeTopo(id, r.id), `${x.name} is now part of ${r.name}`); }} />
            ) : (
              <div className="flex flex-wrap gap-1.5">
                <Button size="sm" variant="outline" disabled={busy} onClick={() => setPick("merge")}>Same thing as…</Button>
                {x.state === "confirmed" && x.origin !== "team" && <Button size="sm" variant="outline" disabled={busy} onClick={() => bulk("reject", false, `${x.name} ruled out`)}>Not a real one</Button>}
                {edited && <Button size="sm" variant="ghost" disabled={busy} onClick={() => run(() => api.resetTopo(id), "Back to The Watcher's guess")}>Undo our changes</Button>}
                {x.origin === "team" && <Button size="sm" variant="danger" disabled={busy} onClick={() => run(async () => { await api.removeTopo(id); return null; }, `${x.name} deleted`)}>Delete</Button>}
              </div>
            )}
          </section>
        )}
      </div>
    </div>
  );
}
