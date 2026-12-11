"use client";
import { BookOpen, Cpu, Laptop, Timer, Inbox } from "lucide-react";
import type { BrainStatus, TraceEvent } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";

export function MambaCoreOrb({ status, trace, thinking }: { status: BrainStatus | null; trace: TraceEvent[]; thinking: boolean }) {
  const running = status?.running_jobs ?? [];
  const busy = thinking || running.length > 0;
  return (
    <Card className="@container flex h-full min-h-0 flex-col overflow-hidden">
      <CardHeader>
        <CardTitle>
          <span className={cn("h-2 w-2 rounded-full", busy ? "bg-accent-2 animate-pulse" : "bg-accent")} />
          Mamba Brain
        </CardTitle>
        <span className="truncate font-mono text-[10px] text-muted" title={status?.llm}>
          <Cpu size={10} className="me-1 inline -translate-y-px" />{status?.llm ?? "…"}
        </span>
      </CardHeader>

      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3">
        <div className="flex shrink-0 flex-col items-center gap-2 pt-1">
          <div className="relative flex h-40 w-40 items-center justify-center [@media(max-height:860px)]:h-24 [@media(max-height:860px)]:w-24">
            <svg viewBox="0 0 200 200" className={cn("absolute inset-0", busy ? "orb-spin-fast" : "orb-spin")} aria-hidden>
              <circle cx="100" cy="100" r="96" fill="none" stroke="var(--color-accent)" strokeOpacity=".25" strokeDasharray="2 6" />
              <circle cx="100" cy="100" r="82" fill="none" stroke="var(--color-accent-2)" strokeOpacity=".35" strokeDasharray="40 14" />
            </svg>
            <div className={cn("orb-pulse h-[58%] w-[58%] rounded-full",
              "bg-[radial-gradient(circle_at_35%_30%,#b8ffe6_0%,var(--color-accent)_25%,#0b6d55_60%,#03130f_100%)]",
              busy ? "shadow-[0_0_70px_8px_rgba(46,230,166,.45)]" : "shadow-[0_0_44px_0_rgba(46,230,166,.22)]")} />
          </div>
          <p className={cn("rounded-full border px-2.5 py-0.5 font-mono text-[10.5px]",
            busy ? "border-accent-2/40 text-accent-2" : "border-accent/30 text-accent/90")}>
            {thinking ? "reasoning…" : running.length ? `running: ${running.join(", ")}` : "watching · read-only"}
          </p>
        </div>

        <div className="grid shrink-0 grid-cols-2 gap-2 @md:grid-cols-4">
          <Stat icon={Timer} label="Watcher jobs" value={`${(status?.jobs ?? []).filter((j) => j.enabled).length}`} sub={`${running.length} running`} />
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

function Stat({ icon: Icon, label, value, sub, warn }: { icon: typeof Cpu; label: string; value: string; sub?: string; warn?: boolean }) {
  return (
    <div className="min-w-0 rounded-lg border border-edge bg-panel-2/70 px-2.5 py-2">
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-muted"><Icon size={11} /><span className="truncate">{label}</span></div>
      <div className={cn("mt-0.5 text-lg font-semibold tabular-nums leading-6", warn ? "text-major" : "text-text")}>{value}</div>
      {sub && <div className="truncate text-[10px] text-muted" title={sub}>{sub}</div>}
    </div>
  );
}
