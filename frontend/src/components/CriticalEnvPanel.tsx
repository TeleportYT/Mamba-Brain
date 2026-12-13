"use client";
import { BadgeCheck, GitCommitVertical, History, Link2, Network, Scale, Activity, ShieldCheck } from "lucide-react";
import type { Alert, Incident, IncidentTrigger } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { cn, timeAgo } from "@/lib/utils";

const SRC = {
  aci: { icon: Network, label: "ACI" },
  avi: { icon: Scale, label: "AVI" },
  grafana: { icon: Activity, label: "GRAFANA" },
} as const;

const STRIPE: Record<string, string> = { critical: "crit", major: "major", minor: "warn", warning: "warn", info: "info" };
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

export function CriticalEnvPanel({ alerts, counts, incidents = [] }: { alerts: Alert[]; counts: Record<string, number>; incidents?: Incident[] }) {
  const rows = buildRows(alerts, incidents);
  const crit = alerts.filter((a) => a.severity === "critical").length;
  const groups = rows.filter((r) => r.kind === "incident").length;
  return (
    <Card className="flex h-full min-h-0 flex-col">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <span className={cn("h-2 w-2 rounded-full", crit ? "bg-crit animate-pulse" : "bg-accent")} />
          Critical Environment
        </CardTitle>
        <div className="flex gap-1.5">
          <Badge severity={crit ? "critical" : undefined}>{crit} crit</Badge>
          {groups > 0 && <Badge title="Alerts grouped because they share an object or a recent change">{groups} linked</Badge>}
          <Badge title="Flapping alerts suppressed before they reach this list">{counts.suppressed ?? 0} flaps</Badge>
        </div>
      </CardHeader>
      <CardContent className="flex-1 space-y-2 overflow-y-auto">
        {rows.length === 0 && (
          <div className="flex flex-col items-center gap-2 py-16 text-center text-muted">
            <ShieldCheck className="text-accent" />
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
  const top = members[0].severity;
  return (
    <div className={cn("rounded-lg border p-1.5", top === "critical" ? "border-crit/30 bg-crit/[.03]" : "border-edge-2 bg-panel-2/40")}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-1.5 pb-1.5 pt-0.5">
        <Link2 size={12} className="text-accent" />
        <span className="label text-text/80">Incident</span>
        <span className="font-mono text-[10px] text-muted">{members.length} alert{members.length > 1 ? "s" : ""}</span>
        <span className="ms-auto font-mono text-[10px] text-muted" title={`started ${inc.started}`}>{timeAgo(inc.started)}</span>
        {inc.anchors.length > 0 && (
          <div className="flex w-full flex-wrap gap-1">
            {inc.anchors.slice(0, 4).map((x) => (
              <span key={x} className="truncate rounded border border-accent/25 px-1.5 py-px font-mono text-[10px] text-accent/90" title="shared by these alerts">{x}</span>
            ))}
          </div>
        )}
      </div>
      {inc.triggers.slice(0, 2).map((t, i) => <TriggerLine key={i} t={t} />)}
      <div className="mt-1.5 space-y-1.5">
        {members.map((a) => <AlertCard key={a.id} a={a} compact />)}
      </div>
    </div>
  );
}

function TriggerLine({ t }: { t: IncidentTrigger }) {
  return (
    <div className="mx-0.5 mb-1 flex gap-2 rounded-md border border-major/30 bg-major/[.06] px-2.5 py-1.5" title={`${t.object}\n${t.change}`}>
      <GitCommitVertical size={13} className="mt-0.5 shrink-0 text-major" />
      <div className="min-w-0 text-[11.5px] leading-snug">
        <p className="text-text/90">
          <span className="text-major">Possible trigger:</span> {t.what}
        </p>
        <p className="truncate text-muted">
          {ACTION[t.action] ?? t.action} by <span className="text-text/80">{t.user}</span>
          {" · "}{t.minutes_before} min before{t.site ? ` · ${t.site}` : ""}
          {t.change && <span className="font-mono text-[10px]"> · {t.change}</span>}
        </p>
      </div>
    </div>
  );
}

function AlertCard({ a, compact = false }: { a: Alert; compact?: boolean }) {
  const S = SRC[a.source] ?? SRC.aci;
  return (
    <div id={`alert-${a.id}`} style={{ ["--stripe" as string]: `var(--color-${STRIPE[a.severity] ?? "edge-2"})` }}
         className={cn("sev-stripe rounded-lg border bg-panel-2/80 ps-3.5 pe-3", compact ? "py-2" : "py-2.5",
           a.severity === "critical" && !compact ? "border-crit/30 bg-crit/[.04]" : "border-edge")}>
      <div className="flex items-center gap-2">
        <Badge severity={a.severity}>{a.severity}</Badge>
        <span className="flex items-center gap-1 font-mono text-[10px] text-muted"><S.icon size={11} />{S.label}</span>
        <span className="ms-auto font-mono text-[10px] text-muted" title={`first seen ${a.first_seen}`}>{timeAgo(a.first_seen)}</span>
      </div>
      <p className="mt-1.5 text-[13.5px] font-medium leading-snug" dir="auto">{a.title}</p>
      <p className="mt-0.5 text-xs leading-snug text-muted" dir="auto">{a.detail}</p>
      {a.object_dn && <p className="mt-1 truncate font-mono text-[10px] text-accent-2/90" title={a.object_dn}>{a.object_dn}</p>}
      {a.verification && !compact && (
        <p className="mt-1.5 flex items-start gap-1 text-[10.5px] leading-snug text-accent/75" title={a.verification}>
          <BadgeCheck size={11} className="mt-px shrink-0" /><span className="line-clamp-2">{a.verification}</span>
        </p>
      )}
      {a.seen_before?.[0] && <SeenBeforeLine s={a.seen_before[0]} />}
    </div>
  );
}

/** "Seen this before": the closest past incident and how it was fixed, so the team starts from experience. */
function SeenBeforeLine({ s }: { s: NonNullable<Alert["seen_before"]>[number] }) {
  const fix = s.fixes[0] ?? (s.changes_near[0] ? `APIC change before it cleared: ${s.changes_near[0].user} ${s.changes_near[0].ind} ${s.changes_near[0].affected}` : "no fix written down yet");
  return (
    <p className="mt-1.5 flex items-start gap-1 rounded border border-accent-2/25 bg-accent-2/[.05] px-1.5 py-1 text-[10.5px] leading-snug text-accent-2/90"
       title={`${s.why}\n${s.title} on ${s.object_dn}\nlast cleared ${s.resolved_at} after ${s.duration_min} min\n${s.fixes.join("\n")}`}>
      <History size={11} className="mt-px shrink-0" />
      <span className="line-clamp-2">Seen before {s.times}× · last {timeAgo(s.resolved_at)} · {fix}</span>
    </p>
  );
}
