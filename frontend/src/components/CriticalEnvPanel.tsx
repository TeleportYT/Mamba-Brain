"use client";
import { BadgeCheck, Network, Scale, Activity, ShieldCheck } from "lucide-react";
import type { Alert } from "@/lib/api";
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

export function CriticalEnvPanel({ alerts, counts }: { alerts: Alert[]; counts: Record<string, number> }) {
  const sorted = [...alerts].sort((a, b) => ORDER[a.severity] - ORDER[b.severity] || b.last_seen.localeCompare(a.last_seen));
  const crit = alerts.filter((a) => a.severity === "critical").length;
  return (
    <Card className="flex h-full min-h-0 flex-col">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <span className={cn("h-2 w-2 rounded-full", crit ? "bg-crit animate-pulse" : "bg-accent")} />
          Critical Environment
        </CardTitle>
        <div className="flex gap-1.5">
          <Badge severity={crit ? "critical" : undefined}>{crit} crit</Badge>
          <Badge title="Flapping alerts suppressed before they reach this list">{counts.suppressed ?? 0} flaps</Badge>
        </div>
      </CardHeader>
      <CardContent className="flex-1 space-y-2 overflow-y-auto">
        {sorted.length === 0 && (
          <div className="flex flex-col items-center gap-2 py-16 text-center text-muted">
            <ShieldCheck className="text-accent" />
            <p className="text-xs">No verified critical alerts.</p>
            <p className="text-[11px]">{counts.pending ?? 0} pending verification</p>
          </div>
        )}
        {sorted.map((a) => {
          const S = SRC[a.source] ?? SRC.aci;
          return (
            <div key={a.id} style={{ ["--stripe" as string]: `var(--color-${STRIPE[a.severity] ?? "edge-2"})` }}
                 className={cn("sev-stripe rounded-lg border bg-panel-2/80 py-2.5 ps-3.5 pe-3",
                   a.severity === "critical" ? "border-crit/30 bg-crit/[.04]" : "border-edge")}>
              <div className="flex items-center gap-2">
                <Badge severity={a.severity}>{a.severity}</Badge>
                <span className="flex items-center gap-1 font-mono text-[10px] text-muted"><S.icon size={11} />{S.label}</span>
                <span className="ms-auto font-mono text-[10px] text-muted" title={`first seen ${a.first_seen}`}>{timeAgo(a.first_seen)}</span>
              </div>
              <p className="mt-1.5 text-[13.5px] font-medium leading-snug" dir="auto">{a.title}</p>
              <p className="mt-0.5 text-xs leading-snug text-muted" dir="auto">{a.detail}</p>
              {a.object_dn && <p className="mt-1 truncate font-mono text-[10px] text-accent-2/90" title={a.object_dn}>{a.object_dn}</p>}
              {a.verification && (
                <p className="mt-1.5 flex items-start gap-1 text-[10.5px] leading-snug text-accent/75" title={a.verification}>
                  <BadgeCheck size={11} className="mt-px shrink-0" /><span className="line-clamp-2">{a.verification}</span>
                </p>
              )}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
