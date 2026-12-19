"use client";
import { useEffect, useState } from "react";
import { KnowledgeGaps } from "@/components/KnowledgeGaps";
import { Check, Copy, FileText, History, Play, Presentation, RefreshCw, Share2, StickyNote, Workflow, XCircle } from "lucide-react";
import { api, API_URL, type DocumentRow, type WatcherJob } from "@/lib/api";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { timeAgo } from "@/lib/utils";
import { TeamSchedules } from "@/components/TeamSchedules";
import { fmtMs, JobRuns } from "@/components/JobRuns";
import { toastError } from "@/lib/toast";
import { Ago } from "@/components/ui/ago";

const ICON: Record<string, typeof FileText> = { docx: FileText, pptx: Presentation, vsdx: Workflow, txt: StickyNote, memory: Share2 };

export function KnowledgeBaseDrawer({ open, onOpenChange, isAdmin = false }: { open: boolean; onOpenChange: (b: boolean) => void; isAdmin?: boolean }) {
  const [data, setData] = useState<Awaited<ReturnType<typeof api.documents>> | null>(null);
  useEffect(() => { if (open) api.documents().then(setData).catch(() => setData(null)); }, [open]);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side title="Knowledge base"
                     icon={<button title="Refresh" onClick={() => api.documents().then(setData).catch(toastError("Could not refresh the document list"))} className="text-muted hover:text-accent"><RefreshCw size={16} /></button>}>
        {open && <KnowledgeGaps isAdmin={isAdmin} />}
        <div className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Info label="Network share" value={data?.share ?? "…"} />
          <Info label="Paths watched" value={(data?.paths ?? []).join(", ") || "…"} />
          <Info label="Last sync" value={`${timeAgo(data?.sync?.last_run)}${data?.sync?.trigger ? ` · ${data.sync.trigger}` : ""}`}
                sub={data?.sync ? (data.sync.enabled ? "(Auto-sync active)" : "(Auto-sync off)") : undefined} />
        </div>
        {data?.sync?.last_status && (
          <p className={`mb-6 flex items-start gap-1.5 text-[13px] ${data.sync.last_status.startsWith("error") ? "text-crit" : "text-text/80"}`} title={data.sync.last_status}>
            {data.sync.last_status.startsWith("error") ? <XCircle size={14} className="mt-px shrink-0" /> : <Check size={14} className="mt-px shrink-0 text-ok" />}
            <span>Sync status: {data.sync.last_status.replace(/^ok: /, "ok · ")}</span>
          </p>
        )}
        <p className="mb-2 text-[14px] font-semibold">Documents</p>
        <table className="w-full text-[13px]">
          <thead className="text-start text-[12px] text-muted">
            <tr className="border-b border-edge-2"><th className="py-2 text-start font-semibold">Document</th><th className="px-2 text-start font-semibold">Lang</th><th className="px-2 text-start font-semibold">Chunks</th><th className="text-start font-semibold">Indexed status</th></tr>
          </thead>
          <tbody>
            {(data?.documents ?? []).map((d: DocumentRow) => {
              const I = ICON[d.doc_type] ?? FileText;
              return (
                <tr key={d.id} className="border-b border-edge align-middle">
                  <td className="py-2.5 pe-3">
                    <div className="flex items-center gap-2 font-medium"><I size={14} className="shrink-0 text-muted" /><span dir="auto">{d.title}</span></div>
                    <div className="break-all font-mono text-[11.5px] text-muted" title={d.path}>{d.path}</div>
                    {d.error && <div className="text-[12px] text-crit">{d.error}</div>}
                  </td>
                  <td className="px-2"><Badge className="text-[11px]">{d.language || "?"}</Badge></td>
                  <td className="whitespace-nowrap px-2">{d.chunk_count} chunk{d.chunk_count === 1 ? "" : "s"}</td>
                  <td className={`whitespace-nowrap ${d.error ? "text-crit" : "text-text/85"}`}>Synced <Ago iso={d.indexed_at} /> · {d.error ? "Failed" : "Active"}</td>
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
        <div className={`mb-6 rounded-md border px-4 py-2.5 text-[13px] ${worker?.worker === "down" ? "border-crit/40 text-crit" : "border-edge text-text/80"}`}>
          All jobs are read-only
          {worker?.worker === "up" && <> • Scheduler running • heartbeat <Ago iso={worker.last_seen} /></>}
          {worker && worker.worker !== "up" && <> • Scheduler {worker.worker}: {worker.detail}</>}
          {" "}• {jobs.filter((j) => j.enabled).length} active jobs
          {!isAdmin && <span className="text-muted"> • only admins can toggle or run jobs</span>}
        </div>
        
        <div className="space-y-3">
          {jobs.map((j) => (
            <div key={j.id} className="rounded-md border border-edge bg-panel-2 px-4 py-3">
              <div className="flex items-center gap-2.5">
                <span className={`h-2 w-2 shrink-0 rounded-full ${j.enabled ? "bg-ok" : "border border-muted"}`} />
                <span className="min-w-0 text-[14.5px] font-semibold">{j.description || j.id}</span>
                <span className="ms-auto shrink-0 text-[12px] text-muted">{j.trigger}</span>
              </div>
              <div className="mt-1 flex flex-wrap gap-x-4 ps-5 font-mono text-[11.5px] text-muted">
                <span>last: <Ago iso={j.last_run} />{j.last_run ? ` · took ${fmtMs(j.last_duration_ms)}` : ""}</span>
                <span>next: {j.next_run ? new Date(j.next_run.endsWith("Z") || j.next_run.includes("+") ? j.next_run : j.next_run + "Z").toLocaleString() : "—"}</span>
              </div>
              {j.last_status && (
                <p className={`mt-1.5 ps-5 text-[13px] leading-snug ${j.last_status.startsWith("error") ? "text-crit" : "text-text/85"}`} dir="auto">
                  {j.last_status.replace(/^ok: /, "")}
                </p>
              )}
              <button onClick={() => setHistory(history === j.id ? null : j.id)}
                      className="mt-1.5 flex items-center gap-1 ps-5 text-[12.5px] text-muted hover:text-text hover:underline">
                <History size={12} />{history === j.id ? "Hide runs" : "Runs: what ran and what it found"}
              </button>
              {history === j.id && <JobRuns job={j.id} tick={tick} />}
              {isAdmin && (
                <div className="mt-3 flex items-center gap-2 ps-5">
                  <Button variant="outline" onClick={async () => { await api.toggleWatcher(j.id, !j.enabled); void load(); }}>
                    {j.enabled ? "Disable" : "Enable"}
                  </Button>
                  <Button variant="ghost" className="text-text/85" disabled={!!queued[j.id]} onClick={() => void runNow(j.id)}><Play size={14} />Run now</Button>
                  {queued[j.id] && <span className="font-mono text-[11.5px] text-muted">{queued[j.id]}</span>}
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

function Info({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="min-w-0 rounded-md border border-edge px-3.5 py-2.5">
      <div className="text-[12px] text-muted">{label}</div>
      <div className="mt-0.5 break-words text-[14px] font-medium leading-snug" title={value}>{value}</div>
      {sub && <div className="text-[12.5px] text-muted">{sub}</div>}
    </div>
  );
}
