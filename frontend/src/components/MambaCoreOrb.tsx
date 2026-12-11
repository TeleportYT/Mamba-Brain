"use client";
import { BookOpen, Cpu, Laptop, Timer, Inbox } from "lucide-react";
import type { BrainStatus, TraceEvent } from "@/lib/api";
import { cn, timeAgo } from "@/lib/utils";

export function MambaCoreOrb({ status, trace, thinking }: { status: BrainStatus | null; trace: TraceEvent[]; thinking: boolean }) {
  const running = status?.running_jobs ?? [];
  const busy = thinking || running.length > 0;
  return (
    <div className="flex h-full min-h-0 flex-col items-center">
      <div className="relative mt-2 flex h-56 w-56 shrink-0 items-center justify-center">
        <svg viewBox="0 0 200 200" className={cn("absolute inset-0", busy ? "orb-spin-fast" : "orb-spin")}>
          <circle cx="100" cy="100" r="94" fill="none" stroke="var(--color-accent)" strokeOpacity=".25" strokeDasharray="2 6" />
          <circle cx="100" cy="100" r="80" fill="none" stroke="var(--color-accent-2)" strokeOpacity=".35" strokeDasharray="40 14" />
        </svg>
        <div className={cn("orb-pulse h-32 w-32 rounded-full",
          "bg-[radial-gradient(circle_at_35%_30%,#b8ffe6_0%,var(--color-accent)_25%,#0b6d55_60%,#03130f_100%)]",
          busy ? "shadow-[0_0_80px_10px_rgba(46,230,166,.45)]" : "shadow-[0_0_50px_0_rgba(46,230,166,.25)]")} />
        <div className="absolute bottom-0 text-center">
          <p className="text-lg font-semibold tracking-[0.3em] text-accent">MAMBA BRAIN</p>
          <p className="font-mono text-[10px] text-muted">{thinking ? "reasoning…" : running.length ? `running: ${running.join(", ")}` : "watching · read-only"}</p>
        </div>
      </div>

      <div className="mt-4 grid w-full grid-cols-4 gap-2">
        <Stat icon={Timer} label="Watcher jobs" value={`${(status?.jobs ?? []).filter((j) => j.enabled).length}`} sub={`${running.length} running`} />
        <Stat icon={Laptop} label="PC MCP clients" value={`${status?.mcp_clients.length ?? 0}`}
              sub={[...new Set((status?.mcp_clients ?? []).map((c) => c.user))].join(", ") || "none connected"} />
        <Stat icon={BookOpen} label="Indexed docs" value={`${status?.indexed_docs ?? 0}`}
              sub={Object.entries(status?.docs_by_type ?? {}).map(([k, v]) => `${v} ${k}`).join(" · ")} />
        <Stat icon={Inbox} label="Memory pending" value={`${status?.pending_memory ?? 0}`} sub="awaiting admin" />
      </div>

      <div className="mt-3 flex min-h-0 w-full flex-1 flex-col overflow-hidden rounded-lg border border-edge bg-panel-2/60">
        <div className="flex items-center justify-between border-b border-edge px-3 py-1.5">
          <span className="text-[10px] uppercase tracking-[0.18em] text-muted">Current reasoning trace</span>
          <span className="flex items-center gap-1 font-mono text-[10px] text-muted"><Cpu size={10} /> {status?.llm ?? "…"}</span>
        </div>
        <ol className="min-h-0 flex-1 space-y-1 overflow-y-auto p-2 font-mono text-[11px]">
          {trace.length === 0 && <li className="text-muted">idle. Ask something in the dock below.</li>}
          {/* newest first so the live step is always visible */}
          {trace.slice(-12).reverse().map((t, i) => (
            <li key={i} className="flex gap-2">
              <span className={i === 0 ? "w-16 shrink-0 text-accent" : "w-16 shrink-0 text-accent-2"}>{t.step}</span>
              <span className="text-text/80" dir="auto">{t.detail}</span>
              <span className="ml-auto shrink-0 text-muted">{timeAgo(new Date(t.t * 1000).toISOString())}</span>
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}

function Stat({ icon: Icon, label, value, sub }: { icon: typeof Cpu; label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-lg border border-edge bg-panel/80 p-2.5">
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-muted"><Icon size={11} />{label}</div>
      <div className="mt-1 text-xl font-semibold text-text">{value}</div>
      {sub && <div className="truncate text-[10px] text-muted" title={sub}>{sub}</div>}
    </div>
  );
}
