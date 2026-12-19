"use client";
import { BookOpen, Inbox, Laptop, Loader2, Sparkles, Timer } from "lucide-react";
import type { BrainStatus, TraceEvent } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";
import { MambaGlobe } from "@/components/MambaGlobe";
import { Ago } from "@/components/ui/ago";

/**
 * The centre of Mission Control: The Watcher itself. A big open globe (no card around it),
 * a heart-monitor line, four vital tiles and the live observation log.
 */
export function MambaCoreOrb({ status, trace, thinking, beat, lastEvent, critical, flare = 0, noticed = null, compact = false }: {
  status: BrainStatus | null; trace: TraceEvent[]; thinking: boolean; beat: number; lastEvent: number | null;
  critical: number | "loading" | "unknown";   // "unknown": the last alerts read failed, so never "all quiet"
  flare?: number; noticed?: { count: number; at: number } | null;
  compact?: boolean;   // a conversation is open: give it the room
}) {
  const running = status?.running_jobs ?? [];
  const busy = thinking || running.length > 0;
  const jobs = status?.jobs ?? [];
  const state = thinking ? "Thinking" : running.length ? "Checking" : "Watching";
  return (
    <div className={cn("flex flex-col items-center gap-4", compact ? "shrink-0" : "min-h-min flex-1")}>
      <div className="shrink-0 text-center">
        <h2 className="text-[19px] font-semibold text-text">The Watcher</h2>
        <p className="mt-0.5 flex items-center justify-center gap-2 text-[13px] text-muted">
          <span className={cn("h-1.5 w-1.5 rounded-full", busy ? "bg-accent" : "bg-ok")} />
          {state}
          <span className="text-muted/50">·</span>
          {thinking ? "reasoning over live data"
            : running.length ? running.join(", ")
            : critical === "loading" ? "reading alerts"
            : critical === "unknown" ? <span className="text-warn">alert status unknown</span>
            : critical ? <span className="text-crit">{critical} critical alert{critical > 1 ? "s" : ""}</span> : "all quiet"}
        </p>
      </div>

      {/* the globe takes whatever height is left, and shrinks first when the chat opens */}
      <div className={cn("relative flex min-h-[180px] w-full flex-1 basis-0 flex-col items-center justify-center", compact && "h-[150px] flex-none [@media(max-height:820px)]:hidden")}>
        <MambaGlobe busy={busy} beat={beat} alert={typeof critical === "number" && critical > 0} flare={flare} calm
                    className="aspect-square h-full max-h-[420px] min-h-0 max-w-full" />
        {noticed && Date.now() - noticed.at < 10 * 60_000 && (
          <p className="absolute top-2 flex items-center gap-1 rounded-md border border-edge-2 bg-panel px-2.5 py-0.5 text-[12px] text-text/85">
            <Sparkles size={11} />noticed {noticed.count} new thing{noticed.count === 1 ? "" : "s"} · see Suggestions
          </p>
        )}
      </div>
      {!compact && (
        <div className="flex w-full shrink-0 flex-col items-center [@media(max-height:760px)]:hidden">
          <p className="text-[12.5px] text-muted" suppressHydrationWarning>
            Read-only observation · {lastEvent ? <>last signal <Ago iso={new Date(lastEvent).toISOString()} /></> : <>last check <Ago iso={lastJobRun(status)} /></>}
          </p>
        </div>
      )}

      {!compact && <FactStrip status={status} running={running} />}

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
    <div className="flex h-36 w-full shrink-0 flex-col overflow-hidden rounded-lg border border-edge bg-panel [@media(max-height:900px)]:h-28 [@media(max-height:860px)]:hidden">
      <div className="flex shrink-0 items-center justify-between px-3.5 pt-2.5">
        <span className="label">{live ? "Reasoning" : "Recent observations"}</span>
        {live && <span className="flex items-center gap-1 text-[11px] text-muted"><Loader2 size={10} className="animate-spin" />live</span>}
      </div>
      <ul className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-3.5 py-1.5 text-[12.5px] leading-5 text-text/85">
        {live
          ? trace.slice(-12).reverse().map((t, i) => (
              <li key={i} className="flex gap-2">
                <span className="text-muted">•</span>
                <span className={cn("w-20 shrink-0 font-mono text-[11.5px]", i === 0 ? "text-text" : "text-muted")}>{t.step}</span>
                <span className="min-w-0 flex-1 wrap-break-word" dir="auto" title={t.detail}>{t.detail}</span>
                <span className="shrink-0 text-muted"><Ago iso={new Date(t.t * 1000).toISOString()} /></span>
              </li>
            ))
          : recentJobs.map((j) => (
              <li key={j.id} className="flex gap-2" title={j.last_status}>
                <span className="text-muted">•</span>
                <span className={cn("min-w-0 flex-1 wrap-break-word", j.last_status.startsWith("error") && "text-crit")} dir="auto">
                  {j.description}: {j.last_status.replace(/^ok: /, "")}
                </span>
                <span className="shrink-0 text-muted"><Ago iso={j.last_run} /></span>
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

/** Four quiet facts in one line instead of four boxes: jobs, PC agents, documents, items to review. */
function FactStrip({ status, running }: { status: BrainStatus | null; running: string[] }) {
  const jobs = (status?.jobs ?? []).filter((j) => j.enabled).length;
  const sync = status?.jobs.find((j) => j.id === "smb_index");
  const syncBad = sync?.last_status?.startsWith("error");
  const pc = status?.mcp_clients.length ?? 0;
  const review = status?.pending_memory ?? 0;
  const facts: { icon: typeof Timer; value: string; label: string; title: string; tone?: string }[] = [
    { icon: Timer, value: running.length ? `${running.length} running` : String(jobs), label: running.length ? `of ${jobs} jobs` : "jobs active",
      title: running.length ? `running now: ${running.join(", ")}` : "scheduled checks that are switched on" },
    { icon: BookOpen, value: (status?.indexed_docs ?? 0).toLocaleString(), label: "documents",
      title: sync ? `docs sync ${syncBad ? "failing: " + sync.last_status : sync.last_run ? "healthy, " + timeAgo(sync.last_run) : "not run yet"}` : "",
      tone: syncBad ? "text-crit" : undefined },
    { icon: Laptop, value: String(pc), label: pc === 1 ? "PC agent" : "PC agents",
      title: [...new Set((status?.mcp_clients ?? []).map((c) => c.user))].join(", ") || "Claude Code / Desktop connected via MCP" },
    { icon: Inbox, value: String(review), label: "to review", title: "team insights waiting for approval", tone: review ? "text-major" : undefined },
  ];
  return (
    <div className="grid w-full shrink-0 grid-cols-4 divide-x divide-edge rounded-lg border border-edge bg-panel [@media(max-height:760px)]:hidden">
      {facts.map((f) => (
        <div key={f.label} className="flex min-w-0 items-center gap-2 px-3 py-2" title={f.title}>
          <f.icon size={14} className="shrink-0 text-muted" />
          <span className="min-w-0 wrap-break-word text-[13px] leading-tight">
            <span className={cn("font-semibold tabular-nums", f.tone ?? "text-text")}>{f.value}</span>{" "}
            <span className="text-muted">{f.label}</span>
          </span>
        </div>
      ))}
    </div>
  );
}
