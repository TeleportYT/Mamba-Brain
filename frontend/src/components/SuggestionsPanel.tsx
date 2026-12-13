"use client";
import { useState } from "react";
import { CalendarClock, Clock3, FileWarning, Gauge, GitCompare, Lock, Repeat, Search, Server, ShieldOff, Sparkles, TrendingDown, TrendingUp, UserPlus, X } from "lucide-react";
import { InsightEvidence } from "@/components/InsightEvidence";
import type { Suggestion } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { timeAgo } from "@/lib/utils";

const CAT: Record<string, { icon: typeof Lock; label: string }> = {
  cert_expiry: { icon: Lock, label: "Cert expiry" },
  single_member_pool: { icon: Server, label: "Single-member pool" },
  unused_contract: { icon: ShieldOff, label: "Unused contract" },
  shadowed_contract: { icon: GitCompare, label: "Shadowed contract" },
  drift: { icon: GitCompare, label: "Drift" },
  missing_docs: { icon: FileWarning, label: "Missing docs" },
  insight_recurring: { icon: Repeat, label: "Keeps coming back" },
  insight_trend: { icon: TrendingUp, label: "Trend" },
  insight_capacity: { icon: Gauge, label: "Heading for a limit" },
  insight_unplanned_change: { icon: Clock3, label: "Change outside window" },
};
const SEV_TEXT: Record<string, string> = { critical: "text-crit", major: "text-major", minor: "text-warn", warning: "text-warn", info: "text-info" };
const isInsight = (s: Suggestion) => s.category.startsWith("insight_");

export function SuggestionsPanel({ items, lastRun, onAction }: {
  items: Suggestion[];
  lastRun: { finished_at: string | null; status: string } | null;
  onAction: (id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) => void;
}) {
  const [assigning, setAssigning] = useState<number | null>(null);
  const [who, setWho] = useState("");
  return (
    <Card className="flex h-full min-h-0 flex-col">
      <CardHeader className="items-start">
        <div className="min-w-0">
          <CardTitle>Suggestions to Improve</CardTitle>
          <p className="mt-0.5 flex items-center gap-1 text-[12.5px] text-muted" title="Nightly audit runs at 02:00">
            <CalendarClock size={12} />Audit {lastRun?.finished_at ? `completed ${timeAgo(lastRun.finished_at)}` : "not run yet"}
          </p>
        </div>
        {items.length > 0 && (
          <span className="mt-0.5 shrink-0 rounded-full border border-edge-2 bg-panel-2/70 px-2.5 py-0.5 text-[10.5px] font-semibold tracking-wider text-muted">
            {items.length} {items.length === 1 ? "FINDING" : "FINDINGS"}
          </span>
        )}
      </CardHeader>
      <CardContent className="flex-1 space-y-2.5 overflow-y-auto">
        {items.length === 0 && <p className="py-16 text-center text-xs text-muted">No open findings.</p>}
        {/* insights first: things The Watcher noticed on its own */}
        {[...items].sort((a, b) => Number(isInsight(b)) - Number(isInsight(a))).map((s) => {
          const insight = isInsight(s);
          const trendDown = s.category === "insight_trend" && Number((s.evidence as { now?: number }).now) < Number((s.evidence as { then?: number }).then);
          const C = trendDown ? { icon: TrendingDown, label: "Trend" } : CAT[s.category] ?? { icon: FileWarning, label: s.category };
          return (
            <div key={s.id} id={`sug-${s.id}`} className={insight
              ? "group relative overflow-hidden rounded-xl border border-accent/35 bg-[linear-gradient(135deg,rgba(56,198,255,.09),rgba(109,155,255,.03)_55%,transparent)] px-3.5 py-3 shadow-[0_0_24px_-14px_var(--color-accent)]"
              : "group rounded-xl border border-edge bg-panel-2/70 px-3.5 py-3 transition-colors hover:border-edge-2"}>
              {insight && (
                <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-medium text-accent">
                  <Sparkles size={11} />Noticed by The Watcher
                  <span className="ms-auto font-mono font-normal text-muted">{timeAgo(s.updated_at)}</span>
                </div>
              )}
              <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted">
                <C.icon size={12} className={insight ? "text-accent" : "text-accent-2"} />{C.label}
              </div>
              <p className="mt-1 text-[15px] font-semibold leading-snug" dir="auto">
                {s.title}
                <span className={`ms-1.5 whitespace-nowrap text-[13px] font-medium ${SEV_TEXT[s.severity] ?? "text-muted"}`}>· {s.severity[0].toUpperCase() + s.severity.slice(1)}</span>
              </p>
              <p className="mt-1 text-[13px] leading-snug text-text/75" dir="auto">{s.detail}</p>
              {insight && <InsightEvidence category={s.category} evidence={s.evidence} />}
              {s.status !== "open" && (
                <p className="mt-1 font-mono text-[10px] text-accent">{s.status}{s.assigned_to ? ` → ${s.assigned_to}` : ""}</p>
              )}
              {assigning === s.id ? (
                <form className="mt-2 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (who) { onAction(s.id, "assign", who); setAssigning(null); setWho(""); } }}>
                  <input autoFocus value={who} onChange={(e) => setWho(e.target.value)} placeholder="AD username"
                         className="h-7 flex-1 rounded-md border border-edge bg-bg px-2 text-xs outline-none focus:border-accent" />
                  <Button size="sm" type="submit">Assign</Button>
                  <Button size="sm" variant="ghost" type="button" onClick={() => setAssigning(null)}><X size={12} /></Button>
                </form>
              ) : (
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <Button size="sm" variant="soft" onClick={() => onAction(s.id, "investigate")}><Search size={12} />Investigate</Button>
                  <Button size="sm" variant="outline" onClick={() => onAction(s.id, "dismiss")}>Dismiss</Button>
                  <Button size="sm" variant="outline" onClick={() => setAssigning(s.id)}><UserPlus size={12} />Assign to Team</Button>
                </div>
              )}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
