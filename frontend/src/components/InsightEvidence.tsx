"use client";
import { ArrowRight } from "lucide-react";
import { cn } from "@/lib/utils";

/** The numbers behind a proactive insight, drawn small enough to scan in the Suggestions list. */

type Ev = Record<string, unknown>;
const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const fmt = (v: number) => (Math.abs(v) >= 1000 ? v.toLocaleString() : String(Math.round(v * 10) / 10));
const when = (iso: string) => new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });

export function InsightEvidence({ category, evidence }: { category: string; evidence: Ev }) {
  const box = "mt-2 rounded-md border border-edge bg-bg/50 px-2.5 py-2";
  if (category === "insight_recurring") return <Recurring e={evidence} cls={box} />;
  if (category === "insight_trend") return <Trend e={evidence} cls={box} />;
  if (category === "insight_capacity") return <Capacity e={evidence} cls={box} />;
  if (category === "insight_unplanned_change") return <Unplanned e={evidence} cls={box} />;
  return null;
}

function Recurring({ e, cls }: { e: Ev; cls: string }) {
  const times = (Array.isArray(e.raised_at) ? e.raised_at : []).map((t) => new Date(String(t)).getTime()).filter(Number.isFinite).sort();
  if (!times.length) return null;
  const end = Date.now(), start = Math.min(times[0], end - 86400e3);
  const days = Math.max(1, Math.round((end - start) / 86400e3));
  const x = (t: number) => 4 + ((t - start) / (end - start)) * 192;
  return (
    <div className={cls}>
      <div className="flex items-baseline justify-between font-mono text-[10.5px]">
        <span><span className="text-sm font-semibold text-text">{num(e.times) ?? times.length}×</span> <span className="text-muted">in {days} days</span></span>
        {typeof e.object === "string" && <span className="wrap-break-word ps-2 text-accent-2/90" title={e.object}>{e.object}</span>}
      </div>
      <svg viewBox="0 0 200 18" className="mt-1 h-[18px] w-full" aria-label={`raised ${times.length} times`}>
        <line x1="4" x2="196" y1="9" y2="9" stroke="var(--color-edge-2)" strokeWidth="1" />
        {times.map((t, i) => (
          <g key={i}>
            <title>{when(new Date(t).toISOString())}</title>
            <circle cx={x(t)} cy="9" r="7" fill="transparent" />
            <circle cx={x(t)} cy="9" r="3.5" fill="var(--color-major)" stroke="var(--color-panel)" strokeWidth="1.5" />
          </g>
        ))}
        <text x="196" y="17" textAnchor="end" fontSize="6" fill="var(--color-muted)">now</text>
      </svg>
    </div>
  );
}

function Trend({ e, cls }: { e: Ev; cls: string }) {
  const then = num(e.then), now = num(e.now);
  if (then === null || now === null) return null;
  const pct = then ? ((now - then) / Math.abs(then)) * 100 : null;
  const up = now >= then;
  return (
    <div className={cn(cls, "flex items-center gap-2 font-mono text-[11px]")}>
      <span className="wrap-break-word text-muted">{String(e.metric ?? "")}{e.scope ? ` · ${e.scope}` : ""}</span>
      <span className="ms-auto text-muted">{fmt(then)}</span>
      <ArrowRight size={11} className="text-muted" />
      <span className="text-sm font-semibold text-text">{fmt(now)}</span>
      {pct !== null && <span className={up ? "text-major" : "text-accent"}>{up ? "+" : ""}{Math.round(pct)}%</span>}
      {num(e.days) !== null && <span className="text-muted">/ {e.days as number}d</span>}
    </div>
  );
}

function Capacity({ e, cls }: { e: Ev; cls: string }) {
  const now = num(e.now), limit = num(e.limit), days = num(e.days_to_limit), per = num(e.per_day);
  if (now === null || !limit) return null;
  const pct = Math.min(100, (now / limit) * 100);
  const tone = pct >= 90 || (days !== null && days <= 14) ? "crit" : pct >= 75 || (days !== null && days <= 45) ? "major" : "accent";
  return (
    <div className={cls}>
      <div className="flex items-baseline justify-between font-mono text-[10.5px]">
        <span><span className="text-sm font-semibold text-text">{Math.round(pct)}%</span> <span className="text-muted">{fmt(now)} of {fmt(limit)}</span></span>
        {days !== null && <span className={tone === "crit" ? "text-crit" : tone === "major" ? "text-major" : "text-accent"}>~{Math.round(days)} days to limit</span>}
      </div>
      <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-edge" role="meter" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100}>
        <div className={cn("h-full rounded-full", tone === "crit" ? "bg-crit" : tone === "major" ? "bg-major" : "bg-accent")} style={{ width: `${pct}%` }} />
      </div>
      {per !== null && <p className="mt-1 font-mono text-[10px] text-muted">growing about {fmt(per)} a day</p>}
    </div>
  );
}

function Unplanned({ e, cls }: { e: Ev; cls: string }) {
  const changes = (Array.isArray(e.changes) ? e.changes : []) as { at?: string; user?: string; what?: string; descr?: string }[];
  const users = Array.isArray(e.users) ? (e.users as string[]) : [];
  return (
    <div className={cls}>
      <p className="font-mono text-[10.5px] text-muted">
        <span className="text-sm font-semibold text-text">{num(e.count) ?? changes.length}</span> change{(num(e.count) ?? changes.length) === 1 ? "" : "s"}
        {users.length > 0 && <> by <span className="text-text/85">{users.join(", ")}</span></>}
      </p>
      <ul className="mt-1 space-y-0.5">
        {changes.slice(0, 3).map((c, i) => (
          <li key={i} className="flex gap-2 font-mono text-[10px]">
            <span className="w-[86px] shrink-0 text-muted">{c.at ? when(c.at) : ""}</span>
            <span className="w-20 shrink-0 wrap-break-word text-text/80">{c.user}</span>
            <span className="min-w-0 wrap-break-word text-muted" title={c.what ?? c.descr}>{c.what ?? c.descr}</span>
          </li>
        ))}
        {changes.length > 3 && <li className="font-mono text-[10px] text-muted">+{changes.length - 3} more</li>}
      </ul>
    </div>
  );
}
