"use client";
import { useState } from "react";
import { BadgeCheck, ChevronDown, GitCommitVertical, History, Link2, Network, Scale, Activity, ShieldCheck } from "lucide-react";
import { SevCounts, SevPill, sevKey, sevSurface, sevTotals, sevVar, type Sev } from "@/components/ui/severity";
import type { Alert, Incident, IncidentTrigger, Totals } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn, timeAgo } from "@/lib/utils";
import { FEED_LOADING, FeedNotice, type Feed } from "@/components/ui/feed";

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

export function CriticalEnvPanel({ alerts, counts, incidents = [], totals, feed = FEED_LOADING }: { alerts: Alert[]; counts: Record<string, number>; incidents?: Incident[]; totals?: Totals; feed?: Feed }) {
  const [filter, setFilter] = useState<Sev | null>(null);
  const all = buildRows(alerts, incidents);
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
        <SevCounts counts={bySev} active={filter} onToggle={setFilter} />
      </CardHeader>
      <CardContent className="flex-1 space-y-2 overflow-y-auto">
        <FeedNotice feed={feed} what="alerts" hasRows={all.length > 0} />
        {all.length === 0 && feed.state === "ok" && (
          <div className="flex flex-col items-center gap-2 py-16 text-center text-muted">
            <ShieldCheck className="text-ok" />
            <p className="text-xs">No verified critical alerts.</p>
            <p className="text-[11px]">{counts.pending ?? 0} pending verification</p>
          </div>
        )}
        {rows.map((r) => r.kind === "alert"
          ? <AlertCard key={`a${r.alert.id}`} a={r.alert} />
          : <IncidentGroup key={`i${r.members[0].id}`} inc={r.inc} members={r.members} />)}
      </CardContent>
    </Card>
  );
}

function IncidentGroup({ inc, members }: { inc: Incident; members: Alert[] }) {
  const [open, setOpen] = useState(false);
  const top = members[0].severity;
  return (
    <div className="sev-stripe rounded-md border ps-1" style={sevSurface(top)}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
              className="flex w-full flex-wrap items-center gap-x-2 gap-y-1 px-3 pb-1.5 pt-2.5 text-start">
        <Link2 size={13} className="text-muted" />
        <span className="text-[13.5px] font-semibold">Linked incident</span>
        <span className="text-[12px] text-muted">{members.length} alert{members.length === 1 ? "" : "s"} · {timeAgo(inc.started)}</span>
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
        {members.map((a) => <AlertCard key={a.id} a={a} nested />)}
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

function AlertCard({ a, nested = false }: { a: Alert; nested?: boolean }) {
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
          <S.icon size={12} />{src}<span>·</span><span title={`first seen ${a.first_seen}`}>{timeAgo(a.first_seen)}</span>
          {seen && <><span>·</span><History size={11} /><span title="Seen this before">seen {seen.times}×</span></>}
          <span className="ms-auto inline-flex items-center gap-0.5 text-[11.5px]">
            {open ? "Less" : "Details"}<ChevronDown size={13} className={cn("transition-transform", open && "rotate-180")} />
          </span>
        </span>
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
          <a href={`/tac?source=alert&ref=${a.id}`} className="inline-block text-[11.5px] text-muted hover:text-text"
             title="Make a sanitized report of this alert for vendor support">Make a TAC report</a>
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
      <span className="">Seen before {s.times}× · last {timeAgo(s.resolved_at)} · {fix}</span>
    </p>
  );
}
