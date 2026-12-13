"use client";
import { useEffect, useState } from "react";
import { KnowledgeGaps } from "@/components/KnowledgeGaps";
import { Copy, FileText, History, Play, Presentation, Share2, StickyNote, Workflow } from "lucide-react";
import { api, API_URL, type DocumentRow, type WatcherJob } from "@/lib/api";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { timeAgo } from "@/lib/utils";
import { TeamSchedules } from "@/components/TeamSchedules";
import { fmtMs, JobRuns } from "@/components/JobRuns";

const ICON: Record<string, typeof FileText> = { docx: FileText, pptx: Presentation, vsdx: Workflow, txt: StickyNote, memory: Share2 };

export function KnowledgeBaseDrawer({ open, onOpenChange, isAdmin = false }: { open: boolean; onOpenChange: (b: boolean) => void; isAdmin?: boolean }) {
  const [data, setData] = useState<Awaited<ReturnType<typeof api.documents>> | null>(null);
  useEffect(() => { if (open) api.documents().then(setData).catch(() => setData(null)); }, [open]);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side title="Knowledge Base & SMB Sync">
        {open && <KnowledgeGaps isAdmin={isAdmin} />}
        <div className="mb-4 grid grid-cols-3 gap-2 text-xs">
          <Info label="Share" value={data?.share ?? "…"} mono />
          <Info label="Paths" value={(data?.paths ?? []).join(", ")} />
          <Info label="Last sync" value={`${timeAgo(data?.sync?.last_run)} · every 15 min`} />
        </div>
        {data?.sync?.last_status && <p className="mb-3 truncate font-mono text-[10px] text-muted" title={data.sync.last_status}>{data.sync.last_status}</p>}
        <table className="w-full text-xs">
          <thead className="text-left text-[10px] uppercase tracking-wider text-muted">
            <tr><th className="py-1">Document</th><th>Lang</th><th>Chunks</th><th>Indexed</th></tr>
          </thead>
          <tbody>
            {(data?.documents ?? []).map((d: DocumentRow) => {
              const I = ICON[d.doc_type] ?? FileText;
              return (
                <tr key={d.id} className="border-t border-edge">
                  <td className="py-1.5 pr-2">
                    <div className="flex items-center gap-1.5" dir="auto"><I size={12} className="shrink-0 text-accent-2" />{d.title}</div>
                    <div className="truncate font-mono text-[10px] text-muted" title={d.path}>{d.path}</div>
                    {d.error && <div className="text-[10px] text-crit">{d.error}</div>}
                  </td>
                  <td><Badge>{d.language || "?"}</Badge></td>
                  <td className="font-mono">{d.chunk_count}</td>
                  <td className="text-muted">{timeAgo(d.indexed_at)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </DialogContent>
    </Dialog>
  );
}

export function WatcherScheduleDrawer({ open, onOpenChange, isAdmin }: { open: boolean; onOpenChange: (b: boolean) => void; isAdmin: boolean }) {
  const [jobs, setJobs] = useState<WatcherJob[]>([]);
  const [worker, setWorker] = useState<{ worker: string; detail?: string; last_seen?: string } | null>(null);
  const [queued, setQueued] = useState<Record<string, string>>({});
  const [history, setHistory] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const load = () => {
    setTick((t) => t + 1);
    api.watchers().then(setJobs).catch(() => setJobs([]));
    api.workerStatus().then(setWorker).catch(() => setWorker(null));
  };
  // refresh while open, so a job that just ran (scheduled or Run now) shows its new result
  useEffect(() => {
    if (!open) return;
    void load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [open]);
  const runNow = async (id: string) => {
    setQueued((q) => ({ ...q, [id]: "starting…" }));
    try {
      const r = await api.runWatcher(id);
      setQueued((q) => ({ ...q, [id]: r.runs_in === "api" ? "running in the API (worker down)" : "sent to the worker" }));
    } catch {
      setQueued((q) => ({ ...q, [id]: "could not start" }));
    }
    setTimeout(() => setQueued((q) => { const n = { ...q }; delete n[id]; return n; }), 15000);
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side title="Jobs and schedules">
        <p className="mb-2 text-xs text-muted">All jobs are read-only. {isAdmin ? "" : "Only Mamba-Admins can toggle or run jobs."}</p>
        {worker && (
          <div className={`mb-4 rounded-md border px-3 py-2 text-xs ${worker.worker === "down" ? "border-red-500/60 text-red-300" : "border-edge text-muted"}`}>
            {worker.worker === "up" && <>Scheduler running · heartbeat {timeAgo(worker.last_seen)}</>}
            {worker.worker !== "up" && <>Scheduler {worker.worker}: {worker.detail}</>}
          </div>
        )}
        <div className="space-y-2">
          {jobs.map((j) => (
            <div key={j.id} className="rounded-lg border border-edge bg-panel-2 p-3">
              <div className="flex items-center gap-2">
                <span className={`h-2 w-2 rounded-full ${j.enabled ? "bg-accent" : "bg-muted"}`} />
                <span className="text-sm font-medium">{j.description || j.id}</span>
                <span className="ml-auto font-mono text-[10px] text-muted">{j.trigger}</span>
              </div>
              <div className="mt-1 flex flex-wrap gap-x-4 font-mono text-[10px] text-muted">
                <span>last: {timeAgo(j.last_run)}{j.last_run ? ` · took ${fmtMs(j.last_duration_ms)}` : ""}</span>
                <span>next: {j.next_run ? new Date(j.next_run.endsWith("Z") || j.next_run.includes("+") ? j.next_run : j.next_run + "Z").toLocaleString() : "—"}</span>
              </div>
              {j.last_status && (
                <p className={`mt-1 text-[11.5px] leading-snug ${j.last_status.startsWith("error") ? "text-crit" : ""}`} dir="auto">
                  {j.last_status.replace(/^ok: /, "")}
                </p>
              )}
              <button onClick={() => setHistory(history === j.id ? null : j.id)}
                      className="mt-1.5 flex items-center gap-1 text-[11px] text-accent hover:underline">
                <History size={12} />{history === j.id ? "Hide runs" : "Runs: what ran and what it found"}
              </button>
              {history === j.id && <JobRuns job={j.id} tick={tick} />}
              {isAdmin && (
                <div className="mt-2 flex gap-2">
                  <Button size="sm" variant="outline" onClick={async () => { await api.toggleWatcher(j.id, !j.enabled); void load(); }}>
                    {j.enabled ? "Disable" : "Enable"}
                  </Button>
                  <Button size="sm" variant="ghost" disabled={!!queued[j.id]} onClick={() => void runNow(j.id)}><Play size={12} />Run now</Button>
                  {queued[j.id] && <span className="self-center font-mono text-[10px] text-muted">{queued[j.id]}</span>}
                </div>
              )}
            </div>
          ))}
        </div>
        <TeamSchedules isAdmin={isAdmin} tick={tick} />
      </DialogContent>
    </Dialog>
  );
}

export function ConnectPcDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (b: boolean) => void }) {
  const [token, setToken] = useState<string | null>(null);
  const origin = API_URL || (typeof window !== "undefined" ? window.location.origin : "");
  const cfg = JSON.stringify({ mcpServers: { "mamba-brain": { type: "http", url: `${origin}/mcp/`, headers: { Authorization: "Bearer ${MAMBA_MCP_TOKEN}" } } } }, null, 2);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="Connect your PC (Claude Code / Claude Desktop)">
        <ol className="list-decimal space-y-3 ps-5 text-sm">
          <li>
            Generate a personal MCP token (90 days, tied to your AD account):
            <div className="mt-2 flex gap-2">
              <Button size="sm" onClick={async () => setToken((await api.mcpToken()).token)}>Generate token</Button>
              {token && <Button size="sm" variant="outline" onClick={() => navigator.clipboard.writeText(token)}><Copy size={12} />Copy</Button>}
            </div>
            {token && <pre className="mt-2 overflow-x-auto rounded bg-bg p-2 font-mono text-[10px] text-accent">{token}</pre>}
          </li>
          <li>Set <code className="font-mono text-accent">MAMBA_MCP_TOKEN</code> in your environment, then add to <code className="font-mono">.mcp.json</code> (or run <code className="font-mono">claude mcp add</code>):
            <pre className="mt-2 overflow-x-auto rounded bg-bg p-2 font-mono text-[10px]">{cfg}</pre>
          </li>
          <li>Optional: install <code className="font-mono">client-hooks/session_distiller_hook.py</code> as a Stop hook to stage insights for admin review.</li>
        </ol>
      </DialogContent>
    </Dialog>
  );
}

function Info({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="rounded-lg border border-edge bg-panel-2 p-2">
      <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
      <div className={`truncate ${mono ? "font-mono" : ""}`} title={value}>{value}</div>
    </div>
  );
}
