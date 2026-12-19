"use client";
import { useState } from "react";
import { BadgeCheck, CalendarClock, ChevronDown, GitCommitVertical, History, Link2, Network, Scale, Activity, ShieldCheck, Sparkles } from "lucide-react";
import { SevCounts, SevPill, sevKey, sevSurface, sevTotals, sevVar, type Sev } from "@/components/ui/severity";
import type { Alert, Incident, IncidentTrigger, MaintenanceRow, SourceReadRow, Totals } from "@/lib/api";
import { AckControls, MaintenanceDialog, SourceStrip, TakenLine } from "@/components/AlertTaken";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { FEED_LOADING, FeedNotice, type Feed } from "@/components/ui/feed";
import { Ago } from "@/components/ui/ago";

const SRC = {
  aci: { icon: Network, label: "ACI" },
  avi: { icon: Scale, label: "AVI" },
  grafana: { icon: Activity, label: "GRAFANA" },
} as const;

const ORDER: Record<string, number> = { critical: 0, major: 1, minor: 2, warning: 3, info: 4 };
const ACTION: Record<string, string> = { creation: "created", modification: "changed", deletion: "deleted" };

type Row = { kind: "alert"; alert: Alert; rank: number; at: string } | { kind: "incident"; inc: Incident; members: Alert[]; rank: number; at: string };

/** Correlated incidents become one group; every other alert stays a single card. */
function buildRows(alerts: Alert[], incidents: Incident[]): Row[] {
  const byId = new Map(alerts.map((a) => [a.id, a]));
  const grouped = new Set<number>();
  const rows: Row[] = [];
  for (const inc of incidents) {
    if (!inc.correlated) continue;
    const members = inc.alerts.map((x) => byId.get(x.id)).filter(Boolean) as Alert[];
    if (members.length === 0) continue;
    members.sort((a, b) => ORDER[a.severity] - ORDER[b.severity] || a.first_seen.localeCompare(b.first_seen));
    members.forEach((m) => grouped.add(m.id));
    rows.push({ kind: "incident", inc, members, rank: ORDER[members[0].severity], at: members[0].last_seen });
  }
  for (const a of alerts) if (!grouped.has(a.id)) rows.push({ kind: "alert", alert: a, rank: ORDER[a.severity], at: a.last_seen });
  return rows.sort((x, y) => x.rank - y.rank || (x.kind === "incident" ? 0 : 1) - (y.kind === "incident" ? 0 : 1) || y.at.localeCompare(x.at));
}

const taken = (a: Alert) => !!(a.ack || a.maintenance);

export function CriticalEnvPanel({ alerts, counts, incidents = [], totals, feed = FEED_LOADING, sources = [], maintenance = [], me = "", onChanged = () => {}, onInvestigate }: {
  alerts: Alert[]; counts: Record<string, number>; incidents?: Incident[]; totals?: Totals; feed?: Feed;
  sources?: SourceReadRow[]; maintenance?: MaintenanceRow[]; me?: string; onChanged?: () => void;
  onInvestigate?: (a: Alert) => void;
}) {
  const [filter, setFilter] = useState<Sev | null>(null);
  const [showTaken, setShowTaken] = useState(false);
  const [mwOpen, setMwOpen] = useState(false);
  const [mwPreset, setMwPreset] = useState<{ source?: string; site?: string; match?: string } | null>(null);
  // N2: alerts the team already took (acknowledged / in maintenance) are listed apart, greyed
  const quiet = alerts.filter(taken);
  const all = buildRows(alerts.filter((a) => !taken(a)), incidents);
  const unread = sources.filter((s) => s.state === "failing");
  const activeMw = maintenance.filter((w) => w.state === "active").length;
  const planMw = (preset: { source?: string; site?: string; match?: string } | null) => { setMwPreset(preset); setMwOpen(true); };
  const rows = filter ? all.filter((r) => (r.kind === "alert" ? [r.alert] : r.members).some((a) => sevKey(a.severity) === filter)) : all;
  const bySev = sevTotals(alerts.map((a) => a.severity), totals?.bySev);
  const more = (totals?.total ?? 0) > alerts.length;
  const groups = all.filter((r) => r.kind === "incident").length;
  return (
    <Card className="flex h-full min-h-0 flex-col">
      <CardHeader className="flex-col items-start justify-center gap-2 py-3">
        <div className="flex w-full items-baseline gap-2">
          <CardTitle>Critical environment</CardTitle>
          <span className="ms-auto text-[12px] text-muted">
            {groups > 0 && <span title="Alerts grouped because they share an object or a recent change">{groups} linked · </span>}
            {more && <span title="The most severe and most recent are listed; the counts below cover all of them">showing {alerts.length} of {totals?.total} · </span>}
            <span title="Flapping alerts suppressed before they reach this list">{counts.suppressed ?? 0} flaps suppressed</span>
          </span>
        </div>
        <div className="flex w-full items-start gap-3">
          <SourceStrip rows={sources} />
          <button type="button" onClick={() => planMw(null)} className="ms-auto inline-flex shrink-0 items-center gap-1 text-[12px] text-muted hover:text-text"
                  title="Planned work: its alerts are shown greyed instead of as new criticals">
            <CalendarClock size={12} />{activeMw > 0 ? `Maintenance (${activeMw} active)` : "Maintenance"}
          </button>
        </div>
        <SevCounts counts={bySev} active={filter} onToggle={setFilter} />
      </CardHeader>
      <CardContent className="flex-1 space-y-2 overflow-y-auto">
        <FeedNotice feed={feed} what="alerts" hasRows={all.length > 0} />
        {all.length === 0 && feed.state === "ok" && (
          <div className="flex flex-col items-center gap-2 py-16 text-center text-muted">
            <ShieldCheck className={unread.length ? "text-muted" : "text-ok"} />
            <p className="text-xs">{quiet.length ? "No new verified critical alerts." : "No verified critical alerts."}</p>
            {unread.length > 0 && (
              <p className="max-w-[34ch] text-[12px] text-crit">
                Not an all clear for {unread.map((s) => s.label).join(", ")}: {unread.length === 1 ? "it was" : "they were"} not read.
              </p>
            )}
            <p className="text-[11px]">{counts.pending ?? 0} pending verification</p>
          </div>
        )}
        {rows.map((r) => r.kind === "alert"
          ? <AlertCard key={`a${r.alert.id}`} a={r.alert} me={me} onChanged={onChanged} onMaintenance={planMw} onInvestigate={onInvestigate} />
          : <IncidentGroup key={`i${r.members[0].id}`} inc={r.inc} members={r.members} me={me} onChanged={onChanged} onMaintenance={planMw} onInvestigate={onInvestigate} />)}
        {quiet.length > 0 && (
          <div className="pt-1">
            <button type="button" onClick={() => setShowTaken(!showTaken)} aria-expanded={showTaken}
                    className="flex w-full items-center gap-1.5 py-1 text-[12px] text-muted hover:text-text">
              <ChevronDown size={13} className={cn("transition-transform", showTaken && "rotate-180")} />
              Already taken: {quiet.length} acknowledged or in maintenance
            </button>
            {showTaken && (
              <div className="space-y-2 opacity-75">
                {quiet.map((a) => <AlertCard key={`q${a.id}`} a={a} me={me} onChanged={onChanged} onMaintenance={planMw} onInvestigate={onInvestigate} />)}
              </div>
            )}
          </div>
        )}
      </CardContent>
      <MaintenanceDialog open={mwOpen} onOpenChange={setMwOpen} windows={maintenance} preset={mwPreset} onChanged={onChanged}
                         sites={[...new Set(sources.filter((s) => s.site && s.kind !== "grafana").map((s) => s.site))]} />
    </Card>
  );
}

type Actions = { me: string; onChanged: () => void; onMaintenance: (p: { source?: string; site?: string; match?: string }) => void; onInvestigate?: (a: Alert) => void };

function IncidentGroup({ inc, members, ...act }: { inc: Incident; members: Alert[] } & Actions) {
  const [open, setOpen] = useState(false);
  const top = members[0].severity;
  return (
    <div className="sev-stripe rounded-md border ps-1" style={sevSurface(top)}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
              className="flex w-full flex-wrap items-center gap-x-2 gap-y-1 px-3 pb-1.5 pt-2.5 text-start">
        <Link2 size={13} className="text-muted" />
        <span className="text-[13.5px] font-semibold">Linked incident</span>
        <span className="text-[12px] text-muted">{members.length} alert{members.length === 1 ? "" : "s"} · <Ago iso={inc.started} /></span>
        <span className="ms-auto flex shrink-0 items-center gap-1.5">
          <SevPill severity={top} />
          <ChevronDown size={14} className={cn("text-muted transition-transform", open && "rotate-180")} />
        </span>
      </button>
      {open && (
        <div className="px-2.5">
          {inc.anchors.length > 0 && (
            <div className="mb-1.5 flex flex-wrap gap-1 px-0.5">
              {inc.anchors.slice(0, 4).map((x) => (
                <span key={x} className="wrap-break-word rounded border border-edge-2 px-1.5 py-px font-mono text-[10.5px] text-text/75" title="shared by these alerts">{x}</span>
              ))}
            </div>
          )}
          {inc.triggers.slice(0, 2).map((t, i) => <TriggerLine key={i} t={t} />)}
        </div>
      )}
      <div className="space-y-1.5 px-2 pb-2">
        {members.map((a) => <AlertCard key={a.id} a={a} nested {...act} />)}
      </div>
    </div>
  );
}

function TriggerLine({ t }: { t: IncidentTrigger }) {
  return (
    <div className="mx-0.5 mb-1 flex gap-2 rounded border border-major/25 px-2.5 py-1.5" title={`${t.object}\n${t.change}`}>
      <GitCommitVertical size={13} className="mt-0.5 shrink-0 text-major" />
      <div className="min-w-0 text-[12.5px] leading-snug">
        <p className="text-text/90">
          <span className="text-major">Possible trigger:</span> {t.what}
        </p>
        <p className="wrap-break-word text-muted">
          {ACTION[t.action] ?? t.action} by <span className="text-text/80">{t.user}</span>
          {" · "}{t.minutes_before} min before{t.site ? ` · ${t.site}` : ""}
          {t.change && <span className="font-mono text-[10px]"> · {t.change}</span>}
        </p>
      </div>
    </div>
  );
}

/** The node of a DN ("node-201") or the object itself, so a maintenance window covers the right thing. */
function objectKey(a: Alert): string {
  const m = /node-\d+/.exec(a.object_dn);
  return m ? m[0] : a.object_dn.split("/").pop() ?? a.object_dn;
}

function AlertCard({ a, nested = false, me, onChanged, onMaintenance, onInvestigate }: { a: Alert; nested?: boolean } & Actions) {
  const [open, setOpen] = useState(false);
  const S = SRC[a.source] ?? SRC.aci;
  const src = S.label === "ACI" ? "APIC" : S.label[0] + S.label.slice(1).toLowerCase();
  const seen = a.seen_before?.[0];
  return (
    <div id={`alert-${a.id}`} style={nested ? undefined : sevSurface(a.severity)}
         className={cn("rounded-md border", nested ? "border-edge bg-panel" : "sev-stripe")}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
              className="block w-full ps-4 pe-3 py-2.5 text-start">
        <span className="flex items-start gap-2">
          <span className="min-w-0 flex-1 text-[13.5px] font-semibold leading-snug" dir="auto">{a.title}</span>
          {nested
            ? <span title={a.severity} className="mt-1.5 h-2 w-2 shrink-0 rounded-full" style={{ background: sevVar(a.severity) }} />
            : <SevPill severity={a.severity} />}
        </span>
        <span className="mt-1 flex items-center gap-1.5 whitespace-nowrap text-[12px] text-muted">
          <S.icon size={12} />{src}<span>·</span><span title={`first seen ${a.first_seen}`}><Ago iso={a.first_seen} /></span>
          {seen && <><span>·</span><History size={11} /><span title="Seen this before">seen {seen.times}×</span></>}
          {a.ack && <><span>·</span><span title={`Acknowledged by ${a.ack.by}`}>owned by {a.ack.owner}</span></>}
          <span className="ms-auto inline-flex items-center gap-0.5 text-[11.5px]">
            {open ? "Less" : "Details"}<ChevronDown size={13} className={cn("transition-transform", open && "rotate-180")} />
          </span>
        </span>
        {(a.ack || a.maintenance) && <span className="block"><TakenLine a={a} /></span>}
      </button>
      {open && (
        <div className="space-y-1.5 border-t border-edge/70 ps-4 pe-3 pt-2 pb-3">
          <p className="text-[13px] leading-snug text-text/85" dir="auto">{a.detail}</p>
          {a.object_dn && <p className="wrap-break-word font-mono text-[11px] text-muted">{a.object_dn}</p>}
          {a.verification && (
            <p className="flex items-start gap-1 text-[11.5px] leading-snug text-muted">
              <BadgeCheck size={12} className="mt-px shrink-0 text-ok" /><span>{a.verification}</span>
            </p>
          )}
          {seen && <SeenBeforeLine s={seen} />}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            {onInvestigate && (
              <button type="button" className="inline-flex items-center gap-1 text-[11.5px] text-accent hover:text-text"
                      title="Ask The Watcher to look into this alert against live data (read-only)"
                      onClick={() => onInvestigate(a)}>
                <Sparkles size={12} />Investigate
              </button>
            )}
            <AckControls a={a} me={me} onChanged={onChanged} />
            {!a.maintenance && (
              <button type="button" className="inline-flex items-center gap-1 text-[11.5px] text-muted hover:text-text"
                      title="Planned work on this object: plan a maintenance window for it"
                      onClick={() => onMaintenance({ source: a.source, site: String(a.raw?.site ?? ""), match: objectKey(a) })}>
                <CalendarClock size={12} />Maintenance…
              </button>
            )}
            <a href={`/tac?source=alert&ref=${a.id}`} className="inline-block text-[11.5px] text-muted hover:text-text"
               title="Make a sanitized report of this alert for vendor support">Make a TAC report</a>
          </div>
        </div>
      )}
    </div>
  );
}

/** "Seen this before": the closest past incident and how it was fixed, so the team starts from experience. */
function SeenBeforeLine({ s }: { s: NonNullable<Alert["seen_before"]>[number] }) {
  const fix = s.fixes[0] ?? (s.changes_near[0] ? `APIC change before it cleared: ${s.changes_near[0].user} ${s.changes_near[0].ind} ${s.changes_near[0].affected}` : "no fix written down yet");
  return (
    <p className="flex items-start gap-1 rounded border border-edge-2 bg-panel px-2 py-1 text-[11.5px] leading-snug text-text/75"
       title={`${s.why}\n${s.title} on ${s.object_dn}\nlast cleared ${s.resolved_at} after ${s.duration_min} min\n${s.fixes.join("\n")}`}>
      <History size={11} className="mt-px shrink-0" />
      <span className="">Seen before {s.times}× · last <Ago iso={s.resolved_at} /> · {fix}</span>
    </p>
  );
}
