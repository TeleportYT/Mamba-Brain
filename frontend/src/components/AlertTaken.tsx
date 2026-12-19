"use client";
import { useEffect, useState } from "react";
import { CalendarClock, Hand, Wrench, X } from "lucide-react";
import { api, type Alert, type MaintenanceRow, type SourceReadRow } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Ago } from "@/components/ui/ago";
import { toast, toastError } from "@/lib/toast";
import { useCanEdit, VIEWER_NOTE } from "@/lib/role";
import { absTime, cn } from "@/lib/utils";

const field = "h-8 w-full rounded-md border border-edge bg-bg px-2.5 text-[12.5px] outline-none focus:border-accent";

function minsSince(iso: string | null): number {
  if (!iso) return 0;
  return Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
}

function dur(m: number): string {
  return m < 60 ? `${m} min` : m < 48 * 60 ? `${Math.floor(m / 60)} h ${m % 60 ? `${m % 60} min` : ""}`.trim() : `${Math.floor(m / 1440)} days`;
}

export function clock(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  const sameDay = d.toDateString() === new Date().toDateString();
  return (sameDay ? "" : d.toLocaleDateString([], { day: "numeric", month: "short" }) + " ") +
    d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** H4: which sources the critical pollers actually read. "No alerts" only counts for the ones that answered. */
export function SourceStrip({ rows }: { rows: SourceReadRow[] }) {
  if (rows.length === 0) return null;
  const failing = rows.filter((r) => r.state === "failing");
  return (
    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 text-[12px]" aria-label="Sources read">
      {rows.map((r) => {
        const bad = r.state === "failing";
        const off = r.state === "off";
        const tip = bad ? `Not read since ${r.last_ok_at ? absTime(r.last_ok_at) : "it was added"}.\n${r.error}`
          : off ? r.error || "not configured" : `Last read ${absTime(r.last_ok_at)}`;
        return (
          <span key={r.key} title={tip} className={cn("inline-flex items-center gap-1.5", bad ? "text-crit" : "text-muted")}>
            <span className="h-1.5 w-1.5 shrink-0 rounded-full"
                  style={{ background: bad ? "var(--color-crit)" : off ? "var(--color-edge-2)" : "var(--color-ok)" }} />
            <span className={cn(off && "line-through decoration-muted/50")}>{r.label}</span>
            {bad && <span>not read for {dur(minsSince(r.failing_since))}</span>}
            {off && <span>off</span>}
          </span>
        );
      })}
      {failing.length > 0 && <span className="sr-only">{failing.length} source(s) not read</span>}
    </div>
  );
}

const UNTIL = [
  { v: "60", label: "for 1 hour" }, { v: "240", label: "for 4 hours" }, { v: "eod", label: "until 18:00 today" },
  { v: "clear", label: "until it clears" },
];

function untilFor(v: string): { minutes?: number | null; until?: string | null } {
  if (v === "clear") return { minutes: null, until: null };
  if (v === "eod") {
    const d = new Date(); d.setHours(18, 0, 0, 0);
    if (d.getTime() <= Date.now() + 15 * 60000) d.setDate(d.getDate() + 1);
    return { until: d.toISOString() };
  }
  return { minutes: Number(v) };
}

/** N2: "known, owned by Dana until 18:00". */
export function AckControls({ a, me, onChanged }: { a: Alert; me: string; onChanged: () => void }) {
  const canEdit = useCanEdit();
  const [open, setOpen] = useState(false);
  const [owner, setOwner] = useState(me);
  const [until, setUntil] = useState("240");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (!owner && me) setOwner(me); }, [me, owner]);
  if (!canEdit) return a.ack ? null : <span className="text-[11.5px] text-muted" title={VIEWER_NOTE}>Acknowledging needs engineer access</span>;
  if (a.ack) {
    return (
      <button type="button" className="text-[11.5px] text-muted hover:text-text" disabled={busy}
              onClick={async () => {
                setBusy(true);
                await api.unackAlert(a.id).then(() => { toast("Acknowledgement removed"); onChanged(); })
                  .catch(toastError("Could not remove the acknowledgement")).finally(() => setBusy(false));
              }}>Release (no longer owned)</button>
    );
  }
  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} className="inline-flex items-center gap-1 text-[11.5px] text-muted hover:text-text">
        <Hand size={12} />Acknowledge
      </button>
    );
  }
  return (
    <form className="mt-1 grid gap-1.5 rounded-md border border-edge-2 p-2 sm:grid-cols-[1fr_1fr]"
          onSubmit={async (e) => {
            e.preventDefault(); setBusy(true);
            await api.ackAlert(a.id, { owner: owner.trim(), note: note.trim(), ...untilFor(until) })
              .then((r) => { toast(`Acknowledged, owned by ${r.owner}`); setOpen(false); setNote(""); onChanged(); })
              .catch(toastError("Could not acknowledge")).finally(() => setBusy(false));
          }}>
      <label className="text-[11.5px] text-muted">Owner
        <input className={field} value={owner} onChange={(e) => setOwner(e.target.value)} placeholder="who is on it" />
      </label>
      <label className="text-[11.5px] text-muted">How long
        <select className={field} value={until} onChange={(e) => setUntil(e.target.value)}>
          {UNTIL.map((u) => <option key={u.v} value={u.v}>{u.label}</option>)}
        </select>
      </label>
      <label className="text-[11.5px] text-muted sm:col-span-2">Note (optional)
        <input className={field} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. waiting for the DC team, ticket INC-123" />
      </label>
      <div className="flex gap-1.5 sm:col-span-2">
        <Button size="sm" type="submit" disabled={busy || !owner.trim()}>Acknowledge</Button>
        <Button size="sm" variant="ghost" type="button" onClick={() => setOpen(false)}>Cancel</Button>
      </div>
    </form>
  );
}

/** The line on a greyed card that says who already has it. */
export function TakenLine({ a }: { a: Alert }) {
  return (
    <span className="mt-1 flex flex-col gap-0.5 text-[12px] leading-snug text-text/75">
      {a.ack && (
        <span className="flex items-start gap-1.5"><Hand size={12} className="mt-0.5 shrink-0 text-muted" />
          <span>Owned by <b className="font-medium">{a.ack.owner}</b>
            {a.ack.until ? <> until <time title={absTime(a.ack.until)}>{clock(a.ack.until)}</time></> : " until it clears"}
            {a.ack.note ? <> · {a.ack.note}</> : null}
          </span>
        </span>
      )}
      {a.maintenance && (
        <span className="flex items-start gap-1.5"><Wrench size={12} className="mt-0.5 shrink-0 text-muted" />
          <span>Maintenance: {a.maintenance.reason} · until <time title={absTime(a.maintenance.ends_at)}>{clock(a.maintenance.ends_at)}</time></span>
        </span>
      )}
    </span>
  );
}

const SOURCES = [{ v: "", label: "Any source" }, { v: "aci", label: "ACI (APIC)" }, { v: "avi", label: "Avi" }, { v: "grafana", label: "Grafana" }];
const LENGTHS = [{ v: "60", label: "1 hour" }, { v: "120", label: "2 hours" }, { v: "240", label: "4 hours" }, { v: "480", label: "8 hours" }, { v: "1440", label: "24 hours" }];

/** N2: planned work. Alerts it covers are shown greyed, not as new criticals. */
export function MaintenanceDialog({ open, onOpenChange, windows, sites, onChanged, preset }: {
  open: boolean; onOpenChange: (b: boolean) => void; windows: MaintenanceRow[]; sites: string[]; onChanged: () => void;
  preset?: { source?: string; site?: string; match?: string } | null;
}) {
  const canEdit = useCanEdit();
  const [source, setSource] = useState("");
  const [site, setSite] = useState("");
  const [match, setMatch] = useState("");
  const [reason, setReason] = useState("");
  const [start, setStart] = useState("");
  const [length, setLength] = useState("120");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setSource(preset?.source ?? ""); setSite(preset?.site ?? ""); setMatch(preset?.match ?? ""); setReason(""); setStart("");
  }, [open, preset]);
  const shown = windows.filter((w) => w.state !== "ended");
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Maintenance windows" icon={<CalendarClock size={18} className="text-muted" />}>
        <p className="mb-3 text-[13px] text-muted">
          During planned work, alerts from the source, site or objects you name are shown greyed with the reason, instead of as
          new criticals. Nothing is hidden or silenced: they stay listed, and The Watcher knows they are expected.
        </p>
        {shown.length > 0 ? (
          <ul className="mb-4 space-y-1.5">
            {shown.map((w) => (
              <li key={w.id} className="flex items-start gap-2 rounded-md border border-edge px-3 py-2 text-[13px]">
                <Wrench size={14} className="mt-0.5 shrink-0 text-muted" />
                <div className="min-w-0 flex-1">
                  <p className="leading-snug">{w.reason}</p>
                  <p className="text-[12px] text-muted">
                    {[w.source && w.source.toUpperCase(), w.site && `site ${w.site}`, w.match && `objects with "${w.match}"`].filter(Boolean).join(" · ")}
                    {" · "}{w.state === "active" ? "now" : <time title={absTime(w.starts_at)}>{clock(w.starts_at)}</time>} to <time title={absTime(w.ends_at)}>{clock(w.ends_at)}</time>
                    {" · by "}{w.created_by}
                  </p>
                </div>
                <span className={cn("shrink-0 text-[12px]", w.state === "active" ? "text-text" : "text-muted")}>{w.state === "active" ? "Active" : "Planned"}</span>
                {canEdit && (
                  <button type="button" title="Cancel this window" className="text-muted hover:text-crit"
                          onClick={() => api.cancelMaintenance(w.id).then(() => { toast("Maintenance window cancelled"); onChanged(); })
                            .catch(toastError("Could not cancel the window"))}><X size={14} /></button>
                )}
              </li>
            ))}
          </ul>
        ) : <p className="mb-4 text-[13px] text-muted">No maintenance planned.</p>}
        {canEdit ? (
          <form className="grid gap-2.5 rounded-md border border-edge-2 p-3 sm:grid-cols-2"
                onSubmit={async (e) => {
                  e.preventDefault(); setBusy(true);
                  const startsAt = start ? new Date(start) : null;
                  const endsAt = new Date((startsAt ?? new Date()).getTime() + Number(length) * 60000);
                  await api.addMaintenance({ reason: reason.trim(), source, site: site.trim(), match: match.trim(),
                                             starts_at: startsAt ? startsAt.toISOString() : null, ends_at: endsAt.toISOString() })
                    .then(() => { toast("Maintenance window saved"); setReason(""); setMatch(""); onChanged(); })
                    .catch(toastError("Could not save the window")).finally(() => setBusy(false));
                }}>
            <p className="text-[13px] font-medium sm:col-span-2">Plan maintenance</p>
            <label className="text-[12px] text-muted sm:col-span-2">Why
              <input className={field} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. PSU swap on leaf 201, CHG-4411" />
            </label>
            <label className="text-[12px] text-muted">Source
              <select className={field} value={source} onChange={(e) => setSource(e.target.value)}>
                {SOURCES.map((s) => <option key={s.v} value={s.v}>{s.label}</option>)}
              </select>
            </label>
            <label className="text-[12px] text-muted">Site
              <input className={field} list="mw-sites" value={site} onChange={(e) => setSite(e.target.value)} placeholder="any site" />
              <datalist id="mw-sites">{sites.map((s) => <option key={s} value={s} />)}</datalist>
            </label>
            <label className="text-[12px] text-muted sm:col-span-2">Objects (text in the object or title, optional)
              <input className={field} value={match} onChange={(e) => setMatch(e.target.value)} placeholder="e.g. node-201 or vs-payments" />
            </label>
            <label className="text-[12px] text-muted">Starts
              <input className={field} type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
              <span className="text-[11px]">Empty = now</span>
            </label>
            <label className="text-[12px] text-muted">Lasts
              <select className={field} value={length} onChange={(e) => setLength(e.target.value)}>
                {LENGTHS.map((l) => <option key={l.v} value={l.v}>{l.label}</option>)}
              </select>
            </label>
            <div className="sm:col-span-2">
              <Button size="sm" type="submit" disabled={busy || reason.trim().length < 3 || !(source || site.trim() || match.trim())}>Save window</Button>
              {!(source || site.trim() || match.trim()) && <span className="ms-2 text-[12px] text-muted">Name a source, a site or objects.</span>}
            </div>
          </form>
        ) : <p className="text-[12.5px] text-muted">{VIEWER_NOTE}</p>}
      </DialogContent>
    </Dialog>
  );
}

export { Ago };
