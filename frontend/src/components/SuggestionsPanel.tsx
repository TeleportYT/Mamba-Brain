"use client";
import { useEffect, useState } from "react";
import { useCanEdit, VIEWER_NOTE } from "@/lib/role";
import { ChevronDown, Eye, CalendarClock, Clock3, FileWarning, Gauge, GitCompare, Lock, Repeat, Search, Server, ShieldOff, TrendingDown, TrendingUp, UserPlus, X } from "lucide-react";
import { InsightEvidence } from "@/components/InsightEvidence";
import { api, type Suggestion, type Totals } from "@/lib/api";
import { toastError } from "@/lib/toast";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { FEED_LOADING, FeedNotice, type Feed } from "@/components/ui/feed";
import { SEV_ORDER, SevCounts, SevPill, sevKey, sevSurface, sevTotals, type Sev } from "@/components/ui/severity";
import { Ago } from "@/components/ui/ago";

const CAT: Record<string, { icon: typeof Lock; label: string }> = {
  cert_expiry: { icon: Lock, label: "Cert expiry" },
  single_member_pool: { icon: Server, label: "Single-member pool" },
  unused_contract: { icon: ShieldOff, label: "Unused contract" },
  shadowed_contract: { icon: GitCompare, label: "Shadowed contract" },
  drift: { icon: GitCompare, label: "Drift" },
  missing_docs: { icon: FileWarning, label: "Missing docs" },
  fabric: { icon: Server, label: "Fabric health" },
  insight_recurring: { icon: Repeat, label: "Keeps coming back" },
  insight_trend: { icon: TrendingUp, label: "Trend" },
  insight_capacity: { icon: Gauge, label: "Heading for a limit" },
  insight_unplanned_change: { icon: Clock3, label: "Change outside window" },
};
const isInsight = (s: Suggestion) => s.category.startsWith("insight_");

type OnAction = (id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) => void;

export function SuggestionsPanel({ items, lastRun, onAction, totals, feed = FEED_LOADING, byCategory = {} }: {
  items: Suggestion[];
  lastRun: { finished_at: string | null; status: string } | null;
  onAction: OnAction;
  totals?: Totals;
  feed?: Feed;
  byCategory?: Record<string, number>;
}) {
  const [filter, setFilter] = useState<Sev | null>(null);
  const bySev = sevTotals(items.map((s) => s.severity), totals?.bySev);
  const more = (totals?.total ?? 0) > items.length;
  const rank = (s: Suggestion) => SEV_ORDER.indexOf(sevKey(s.severity));
  // insights first (things The Watcher noticed on its own), then by severity
  const shown = items.filter((s) => !filter || sevKey(s.severity) === filter)
    .sort((a, b) => Number(isInsight(b)) - Number(isInsight(a)) || rank(a) - rank(b));
  // U3: one group per kind of finding ("Single-member pools: 30"), counted over all open findings
  const groups = new Map<string, Suggestion[]>();
  for (const s of shown) groups.set(s.category, [...(groups.get(s.category) ?? []), s]);
  const ordered = [...groups.entries()].sort(([ca, a], [cb, b]) =>
    Number(cb.startsWith("insight_")) - Number(ca.startsWith("insight_")) || rank(a[0]) - rank(b[0]) ||
    (byCategory[cb] ?? b.length) - (byCategory[ca] ?? a.length));
  return (
    <Card className="flex h-full min-h-0 flex-col">
      <CardHeader className="flex-col items-start justify-center gap-2 py-3">
        <div className="flex w-full items-baseline gap-2">
          <CardTitle>Suggestions to improve</CardTitle>
          <span className="ms-auto flex items-center gap-1 text-[12px] text-muted" title="Nightly audit runs at 02:00">
            {more && <span title="Insights and the most severe findings are listed; the counts below cover all of them">showing {items.length} of {totals?.total} · </span>}
            <CalendarClock size={12} />Audit {lastRun?.finished_at ? <Ago iso={lastRun.finished_at} /> : "not run yet"}
          </span>
        </div>
        <SevCounts counts={bySev} active={filter} onToggle={setFilter} />
      </CardHeader>
      <CardContent className="flex-1 space-y-2 overflow-y-auto">
        <FeedNotice feed={feed} what="findings" hasRows={items.length > 0} />
        {items.length === 0 && feed.state === "ok" && <p className="py-16 text-center text-xs text-muted">No open findings.</p>}
        {ordered.map(([cat, list]) => (list.length <= 2 && (filter || (byCategory[cat] ?? list.length) <= 2))
          ? list.map((s) => <Finding key={s.id} s={s} onAction={onAction} />)
          : <Group key={cat} category={cat} items={list} count={filter ? list.length : Math.max(byCategory[cat] ?? 0, list.length)}
                   filter={filter} onAction={onAction} />)}
      </CardContent>
    </Card>
  );
}

function Group({ category, items, count, filter, onAction }: { category: string; items: Suggestion[]; count: number; filter: Sev | null; onAction: OnAction }) {
  const [open, setOpen] = useState(false);
  const [all, setAll] = useState<Suggestion[] | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setAll(null); }, [items]);  // the dashboard refreshed: drop the extra page, it may be stale
  const C = CAT[category] ?? { icon: FileWarning, label: category[0].toUpperCase() + category.slice(1).replace(/_/g, " ") };
  const list = (all ?? items).filter((s) => !filter || sevKey(s.severity) === filter);
  const worst = items[0]?.severity ?? "info";
  return (
    <div className="sev-stripe rounded-md border" style={sevSurface(worst)}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
              className="flex w-full items-center gap-2 ps-4 pe-3 py-2.5 text-start">
        <C.icon size={13} className="shrink-0 text-muted" />
        <span className="min-w-0 flex-1 text-[13.5px] font-semibold leading-snug">{C.label}</span>
        <span className="text-[12.5px] tabular-nums text-muted">{count}</span>
        <SevPill severity={worst} />
        <ChevronDown size={14} className={cn("shrink-0 text-muted transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <div className="space-y-1.5 px-2 pb-2">
          {list.map((s) => <Finding key={s.id} s={s} onAction={onAction} nested />)}
          {!all && count > items.length && (
            <button type="button" disabled={busy} className="w-full py-1.5 text-[12px] text-muted hover:text-text"
                    onClick={() => {
                      setBusy(true);
                      api.suggestions(category).then((r) => setAll(r.suggestions))
                        .catch(toastError("Could not load the rest")).finally(() => setBusy(false));
                    }}>
              {busy ? "Loading…" : `Show all ${count}`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function Finding({ s, onAction, nested = false }: { s: Suggestion; onAction: OnAction; nested?: boolean }) {
  const canEdit = useCanEdit();
  const [open, setOpen] = useState(false);
  const [assigning, setAssigning] = useState(false);
  const [who, setWho] = useState("");
  const insight = isInsight(s);
  const trendDown = s.category === "insight_trend" && Number((s.evidence as { now?: number }).now) < Number((s.evidence as { then?: number }).then);
  const C = trendDown ? { icon: TrendingDown, label: "Trend" } : CAT[s.category] ?? { icon: FileWarning, label: s.category };
  return (
    <div id={`sug-${s.id}`} className={cn("rounded-md border", nested ? "border-edge bg-panel" : "sev-stripe")} style={nested ? undefined : sevSurface(s.severity)}>
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="block w-full ps-4 pe-3 py-2.5 text-start">
        <span className="flex items-start gap-2">
          <span className="min-w-0 flex-1 text-[13.5px] font-semibold leading-snug" dir="auto">{s.title}</span>
          <SevPill severity={s.severity} />
        </span>
        <span className="mt-1 flex items-center gap-1.5 text-[12px] text-muted">
          <C.icon size={12} />{C.label}
          {insight && <><span>·</span><span className="inline-flex items-center gap-1 text-accent"><Eye size={12} />noticed by The Watcher</span></>}
          {s.status !== "open" && <><span>·</span><span>{s.status}{s.assigned_to ? ` → ${s.assigned_to}` : ""}</span></>}
          <span className="ms-auto inline-flex items-center gap-0.5 text-[11.5px]">
            {open ? "Less" : "Details"}<ChevronDown size={13} className={cn("transition-transform", open && "rotate-180")} />
          </span>
        </span>
      </button>
      {open && (
        <div className="border-t border-edge/70 ps-4 pe-3 pt-2 pb-3">
          <p className="text-[13px] leading-snug text-text/85" dir="auto">{s.detail}</p>
          {insight && <InsightEvidence category={s.category} evidence={s.evidence} />}
          <p className="mt-1.5 text-[11.5px] text-muted">Updated <Ago iso={s.updated_at} /></p>
          {!canEdit ? (
            <p className="mt-2 text-[12px] text-muted">{VIEWER_NOTE}</p>
          ) : assigning ? (
            <form className="mt-2 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (who) { onAction(s.id, "assign", who); setAssigning(false); setWho(""); } }}>
              <input autoFocus value={who} onChange={(e) => setWho(e.target.value)} placeholder="AD username"
                     className="h-7 flex-1 rounded-md border border-edge bg-bg px-2 text-xs outline-none focus:border-accent" />
              <Button size="sm" type="submit">Assign</Button>
              <Button size="sm" variant="ghost" type="button" onClick={() => setAssigning(false)}><X size={12} /></Button>
            </form>
          ) : (
            <div className="mt-2.5 flex flex-wrap gap-2">
              <Button size="sm" variant="soft" onClick={() => onAction(s.id, "investigate")}><Search size={12} />Investigate</Button>
              <Button size="sm" variant="outline" onClick={() => onAction(s.id, "dismiss")}>Dismiss</Button>
              <Button size="sm" variant="outline" onClick={() => setAssigning(true)}><UserPlus size={12} />Assign to team</Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
