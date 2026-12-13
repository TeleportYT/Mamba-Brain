"use client";
import { BookOpen, Inbox, Laptop, Loader2, Sparkles, Timer } from "lucide-react";
import type { BrainStatus, TraceEvent } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";
import { MambaGlobe } from "@/components/MambaGlobe";
import { Heartbeat } from "@/components/Heartbeat";

/**
 * The centre of Mission Control: The Watcher itself. A big open globe (no card around it),
 * a heart-monitor line, four vital tiles and the live observation log.
 */
export function MambaCoreOrb({ status, trace, thinking, beat, lastEvent, critical, flare = 0, noticed = null, compact = false }: {
  status: BrainStatus | null; trace: TraceEvent[]; thinking: boolean; beat: number; lastEvent: number | null; critical: number;
  flare?: number; noticed?: { count: number; at: number } | null;
  compact?: boolean;   // a conversation is open: give it the room
}) {
  const running = status?.running_jobs ?? [];
  const busy = thinking || running.length > 0;
  const jobs = status?.jobs ?? [];
  const state = thinking ? "THINKING" : running.length ? "CHECKING" : "ACTIVE";
  return (
    <div className="flex min-h-0 flex-1 flex-col items-center gap-3">
      <div className="shrink-0 text-center">
        <h2 className="text-[22px] font-bold tracking-[0.04em] text-text [@media(max-height:820px)]:text-lg">MAMBA · THE WATCHER</h2>
        <p className="mt-0.5 flex items-center justify-center gap-2 font-mono text-[12px] tracking-wider text-muted">
          <span className={cn("h-2 w-2 rounded-full", busy ? "animate-pulse bg-accent" : "bg-ok shadow-[0_0_8px_var(--color-ok)]")} />
          {state}
          <span>•</span>
          {thinking ? "reasoning over live data"
            : running.length ? running.join(", ")
            : critical ? <span className="text-crit/90">{critical} CRITICAL ALERT{critical > 1 ? "S" : ""}</span> : "ALL QUIET"}
        </p>
      </div>

      {/* the globe takes whatever height is left, and shrinks first when the chat opens */}
      <div className={cn("relative flex min-h-[110px] w-full flex-1 flex-col items-center justify-center", compact && "max-h-[220px]")}>
        <MambaGlobe busy={busy} beat={beat} alert={critical > 0} flare={flare} dense
                    className="aspect-square h-full max-h-[540px] min-h-0 max-w-full" />
        {noticed && Date.now() - noticed.at < 10 * 60_000 && (
          <p className="absolute top-2 flex items-center gap-1 rounded-full border border-accent/40 bg-panel/80 px-2.5 py-0.5 text-[11.5px] text-accent backdrop-blur">
            <Sparkles size={11} />noticed {noticed.count} new thing{noticed.count === 1 ? "" : "s"} · see Suggestions
          </p>
        )}
      </div>
      {!compact && (
        <div className="flex w-full shrink-0 flex-col items-center [@media(max-height:760px)]:hidden">
          <Heartbeat beat={beat} busy={busy} alert={critical > 0} className="h-11 w-full max-w-[560px]" />
          <p className="text-[12.5px] text-muted" suppressHydrationWarning>
            Continuous read-only observation • {lastEvent ? `last signal ${timeAgo(new Date(lastEvent).toISOString())}` : `last check ${timeAgo(lastJobRun(status))}`}
          </p>
        </div>
      )}

      <div className="grid w-full shrink-0 grid-cols-2 gap-2.5 xl:grid-cols-4">
        <Stat icon={Timer} label="Jobs" value={`${jobs.filter((j) => j.enabled).length} active`} sub={running.length ? `${running.length} running now` : "0 running"} spin={running.length > 0} />
        <Stat icon={Laptop} label="PC agents" value={`${status?.mcp_clients.length ?? 0} connected`}
              sub={[...new Set((status?.mcp_clients ?? []).map((c) => c.user))].join(", ") || "Claude Code / Desktop via MCP"} />
        <Stat icon={BookOpen} label="Knowledge" value={`${status?.indexed_docs ?? 0} documents`}
              sub={Object.entries(status?.docs_by_type ?? {}).map(([k, v]) => `${v} ${k}`).join(", ")} />
        <Stat icon={Inbox} label="Memory" value={`${status?.pending_memory ?? 0} item${status?.pending_memory === 1 ? "" : "s"}`}
              sub="pending team verification" warn={(status?.pending_memory ?? 0) > 0} />
      </div>

      {!compact && <ObservationLog trace={trace} status={status} />}
    </div>
  );
}

/** What The Watcher is doing: its reasoning while answering, otherwise what each job last saw. */
function ObservationLog({ trace, status }: { trace: TraceEvent[]; status: BrainStatus | null }) {
  const recentJobs = (status?.jobs ?? []).filter((j) => j.last_run && j.last_status)
    .sort((a, b) => (b.last_run ?? "").localeCompare(a.last_run ?? "")).slice(0, 4);
  const live = trace.length > 0;
  return (
    <div className="flex h-32 w-full shrink-0 flex-col overflow-hidden rounded-xl border border-edge bg-panel/70 [@media(max-height:900px)]:h-24">
      <div className="flex shrink-0 items-center justify-between px-3.5 pt-2.5">
        <span className="font-mono text-[11px] tracking-[0.12em] text-muted">{live ? "REASONING TRACE" : "LIVE OBSERVATION LOG"}</span>
        {live && <span className="flex items-center gap-1 font-mono text-[10.5px] text-accent"><Loader2 size={10} className="animate-spin" />live</span>}
      </div>
      <ul className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-3.5 py-1.5 font-mono text-[12px] leading-5 text-text/85">
        {live
          ? trace.slice(-12).reverse().map((t, i) => (
              <li key={i} className="flex gap-2">
                <span className="text-muted">•</span>
                <span className={cn("w-20 shrink-0", i === 0 ? "text-accent" : "text-accent-2/80")}>{t.step}</span>
                <span className="min-w-0 flex-1 truncate" dir="auto" title={t.detail}>{t.detail}</span>
                <span className="shrink-0 text-muted">{timeAgo(new Date(t.t * 1000).toISOString())}</span>
              </li>
            ))
          : recentJobs.map((j) => (
              <li key={j.id} className="flex gap-2" title={j.last_status}>
                <span className="text-muted">•</span>
                <span className={cn("min-w-0 flex-1 truncate", j.last_status.startsWith("error") && "text-crit")} dir="auto">
                  {j.description}: {j.last_status.replace(/^ok: /, "")}
                </span>
                <span className="shrink-0 text-muted">{timeAgo(j.last_run)}</span>
              </li>
            ))}
        {!live && recentJobs.length === 0 && <li className="text-muted">• Waiting for the first scheduled check…</li>}
      </ul>
    </div>
  );
}

function lastJobRun(status: BrainStatus | null): string | null {
  const runs = (status?.jobs ?? []).map((j) => j.last_run).filter(Boolean) as string[];
  return runs.sort().at(-1) ?? null;
}

function Stat({ icon: Icon, label, value, sub, warn, spin }: { icon: typeof Timer; label: string; value: string; sub?: string; warn?: boolean; spin?: boolean }) {
  return (
    <div className="relative min-w-0 rounded-xl border border-edge bg-panel/75 px-3.5 py-2.5">
      <div className="flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-[0.08em] text-muted">
        <Icon size={12} /><span className="truncate">{label}</span>
        {spin && <Loader2 size={14} className="ms-auto animate-spin text-accent" />}
      </div>
      <div className={cn("mt-1 truncate text-[15px] font-semibold min-[1560px]:text-[17px] tabular-nums leading-6", warn ? "text-major" : "text-text")}>{value}</div>
      {sub && <div className="truncate text-[12px] text-muted" title={sub}>{sub}</div>}
    </div>
  );
}
