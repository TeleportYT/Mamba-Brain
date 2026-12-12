"use client";
import { BookOpen, Cpu, Laptop, Timer, Inbox, Sparkles } from "lucide-react";
import type { BrainStatus, TraceEvent } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { MambaGlobe } from "@/components/MambaGlobe";

export function MambaCoreOrb({ status, trace, thinking, beat, lastEvent, critical, flare = 0, noticed = null }: {
  status: BrainStatus | null; trace: TraceEvent[]; thinking: boolean; beat: number; lastEvent: number | null; critical: number;
  flare?: number; noticed?: { count: number; at: number } | null;
}) {
  const running = status?.running_jobs ?? [];
  const busy = thinking || running.length > 0;
  return (
    <Card className="@container flex h-full min-h-0 flex-col overflow-hidden">
      <CardHeader>
        <CardTitle>
          <span className={cn("h-2 w-2 rounded-full", busy ? "bg-accent-2 animate-pulse" : "bg-accent")} />
          The Watcher
        </CardTitle>
        <span className="truncate font-mono text-[10px] text-muted" title={status?.llm}>
          <Cpu size={10} className="me-1 inline -translate-y-px" />{status?.llm ?? "…"}
        </span>
      </CardHeader>

      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3">
        <div className="flex shrink-0 flex-col items-center gap-1">
          <MambaGlobe busy={busy} beat={beat} alert={critical > 0} flare={flare} className="h-60 w-60 [@media(max-height:960px)]:h-48 [@media(max-height:960px)]:w-48 [@media(max-height:820px)]:h-32 [@media(max-height:820px)]:w-32" />
          <p className={cn("rounded-full border px-2.5 py-0.5 font-mono text-[10.5px]",
            busy ? "border-accent/60 bg-accent/10 text-accent" : critical ? "border-crit/40 text-crit/90" : "border-accent/25 text-accent/85")}>
            {thinking ? "thinking…" : running.length ? `checking ${running.join(", ")}` : critical ? `watching · ${critical} critical open` : "all quiet · watching"}
          </p>
          {noticed && Date.now() - noticed.at < 10 * 60_000 && (
            <p className="flex items-center gap-1 rounded-full border border-accent/40 bg-accent/10 px-2 py-0.5 text-[10.5px] text-accent">
              <Sparkles size={10} />noticed {noticed.count} new thing{noticed.count === 1 ? "" : "s"} · see Suggestions
            </p>
          )}
          <p className="font-mono text-[10px] text-muted" suppressHydrationWarning>
            {lastEvent ? `last signal ${timeAgo(new Date(lastEvent).toISOString())}` : `last check ${timeAgo(lastJobRun(status))}`}
          </p>
        </div>

        <div className="grid shrink-0 grid-cols-2 gap-2 @md:grid-cols-4">
          <Stat icon={Timer} label="Jobs" value={`${(status?.jobs ?? []).filter((j) => j.enabled).length}`} sub={`${running.length} running`} />
          <Stat icon={Laptop} label="PC clients" value={`${status?.mcp_clients.length ?? 0}`}
                sub={[...new Set((status?.mcp_clients ?? []).map((c) => c.user))].join(", ") || "none connected"} />
          <Stat icon={BookOpen} label="Indexed docs" value={`${status?.indexed_docs ?? 0}`}
                sub={Object.entries(status?.docs_by_type ?? {}).map(([k, v]) => `${v} ${k}`).join(" · ")} />
          <Stat icon={Inbox} label="Memory" value={`${status?.pending_memory ?? 0}`} sub="awaiting admin" warn={(status?.pending_memory ?? 0) > 0} />
        </div>

        <div className="flex min-h-28 flex-1 flex-col overflow-hidden rounded-lg border border-edge bg-bg/50">
          <div className="flex shrink-0 items-center justify-between border-b border-edge px-3 py-1.5">
            <span className="label">Reasoning trace</span>
            {busy && <span className="font-mono text-[10px] text-accent-2">live</span>}
          </div>
          <ol className="min-h-0 flex-1 space-y-0.5 overflow-y-auto p-2 font-mono text-[11px] leading-5">
            {trace.length === 0 && <li className="text-muted">Idle. Ask something in the dock below.</li>}
            {/* newest first so the live step is always visible */}
            {trace.slice(-12).reverse().map((t, i) => (
              <li key={i} className={cn("flex gap-2 rounded px-1", i === 0 && "bg-accent/5")}>
                <span className={cn("w-16 shrink-0", i === 0 ? "text-accent" : "text-accent-2/80")}>{t.step}</span>
                <span className="min-w-0 flex-1 truncate text-text/80" dir="auto" title={t.detail}>{t.detail}</span>
                <span className="shrink-0 text-muted">{timeAgo(new Date(t.t * 1000).toISOString())}</span>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </Card>
  );
}

function lastJobRun(status: BrainStatus | null): string | null {
  const runs = (status?.jobs ?? []).map((j) => j.last_run).filter(Boolean) as string[];
  return runs.sort().at(-1) ?? null;
}

function Stat({ icon: Icon, label, value, sub, warn }: { icon: typeof Cpu; label: string; value: string; sub?: string; warn?: boolean }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge bg-panel-2/70 px-2.5 py-2">
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-muted"><Icon size={11} /><span className="truncate">{label}</span></div>
      <div className={cn("mt-0.5 text-lg font-semibold tabular-nums leading-6", warn ? "text-major" : "text-text")}>{value}</div>
      {sub && <div className="truncate text-[10px] text-muted" title={sub}>{sub}</div>}
    </div>
  );
}
