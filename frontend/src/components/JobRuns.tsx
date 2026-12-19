"use client";
import { useEffect, useState } from "react";
import { ArrowUpRight, Check, ChevronDown, ChevronRight, X } from "lucide-react";
import { api, type JobRunDetail, type JobRunFinding, type JobRunRow } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { Ago } from "@/components/ui/ago";

const SEV_ORDER = ["critical", "major", "minor", "warning", "info"];
const STATUS: Record<string, string> = {
  ok: "border-ok/40 text-ok", attention: "border-crit/50 text-crit", error: "border-crit/50 text-crit",
  running: "border-edge-2 text-muted",
};

export function fmtMs(ms: number | null | undefined): string {
  if (ms == null) return "";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

function when(iso: string): string {
  const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
  return d.toLocaleString([], { weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** Ask the dashboard to scroll to an alert or a suggestion (the Jobs drawer closes first). */
export function focusItem(kind: "alert" | "suggestion", id: number) {
  window.dispatchEvent(new CustomEvent("mamba:focus", { detail: { kind, id } }));
}

/** History of one job (or team check): every run with its trigger, duration and result; open one for
 *  the steps it took and what it found. Read-only. */
export function JobRuns({ job, tick, answer = false }: { job: string; tick: number; answer?: boolean }) {
  const [runs, setRuns] = useState<JobRunRow[] | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  useEffect(() => {
    api.jobRuns(job).then((r) => setRuns(r.runs)).catch(() => setRuns(null));
  }, [job, tick]);
  if (runs === null) return <p className="mt-2 text-[11px] text-muted">Run history is not available from this server.</p>;
  if (runs.length === 0) return <p className="mt-2 text-[11px] text-muted">No runs recorded yet. The next run (scheduled or Run now) will show here.</p>;
  return (
    <div className="mt-2 overflow-hidden rounded-md border border-edge">
      {runs.map((r) => (
        <div key={r.id} className="border-b border-edge last:border-b-0">
          <button onClick={() => setOpen(open === r.id ? null : r.id)}
                  className="grid w-full grid-cols-[14px_1fr_auto] items-start gap-2 px-2 py-1.5 text-left hover:bg-bg/60">
            {open === r.id ? <ChevronDown size={12} className="mt-0.5 text-muted" /> : <ChevronRight size={12} className="mt-0.5 text-muted" />}
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] text-muted">
                <span className="text-text">{when(r.started_at)}</span>
                <span>{r.trigger_label}{r.triggered_by ? ` · ${r.triggered_by}` : ""}</span>
                <span>{r.status === "running" ? "running…" : fmtMs(r.duration_ms)}</span>
                {SEV_ORDER.filter((s) => r.by_severity?.[s]).map((s) => (
                  <Badge key={s} severity={s}>{r.by_severity[s]} {s}</Badge>
                ))}
              </div>
              <p className={cn("mt-0.5 text-[11.5px] leading-snug", open === r.id ? "" : "line-clamp-2")} dir="auto">
                {r.status === "error" ? <span className="text-crit">{r.error}</span> : (r.summary || "—")}
              </p>
            </div>
            <span className={cn("rounded border px-1 font-mono text-[9px] uppercase", STATUS[r.status] ?? STATUS.running)}>{r.status}</span>
          </button>
          {open === r.id && <RunDetail id={r.id} answer={answer} />}
        </div>
      ))}
    </div>
  );
}

function RunDetail({ id, answer }: { id: number; answer: boolean }) {
  const [d, setD] = useState<JobRunDetail | null>(null);
  const [failed, setFailed] = useState(false);
  const [filter, setFilter] = useState<string>("");
  useEffect(() => { api.jobRun(id).then(setD).catch(() => setFailed(true)); }, [id]);
  if (failed) return <p className="px-3 pb-2 text-[11px] text-crit">Could not load this run.</p>;
  if (!d) return <p className="px-3 pb-2 text-[11px] text-muted">Loading…</p>;
  const changes = Array.from(new Set(d.findings.map((f) => f.change))).filter(Boolean);
  const shown = filter ? d.findings.filter((f) => f.change === filter) : d.findings;
  return (
    <div className="space-y-3 bg-bg/40 px-3 pb-3 pt-1 text-[11.5px]">
      <div className="font-mono text-[10px] text-muted">
        Started {when(d.started_at)}{d.finished_at ? <> · finished <Ago iso={d.finished_at} /></> : ""} · {d.trigger_label}
        {d.schedule_name ? ` (${d.schedule_name})` : d.triggered_by ? ` by ${d.triggered_by}` : ""}
      </div>
      {answer && d.stats?.question != null && <p className="text-muted" dir="auto">Question: “{String(d.stats.question)}”</p>}
      {answer && d.summary && <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-bg p-2 text-[11px]" dir="auto">{d.summary}</pre>}
      {d.error && <p className="text-crit">{d.error}</p>}

      <section>
        <h4 className="mb-1 text-[10px] uppercase tracking-wider text-muted">What ran ({d.steps.length} steps)</h4>
        {d.steps.length === 0 && <p className="text-muted">This run recorded no steps.</p>}
        <ol className="space-y-0.5">
          {d.steps.map((s, i) => (
            <li key={i} className="grid grid-cols-[14px_1fr_auto] gap-2">
              {s.ok ? <Check size={12} className="mt-0.5 text-accent" /> : <X size={12} className="mt-0.5 text-crit" />}
              <span>
                {s.name}
                {s.detail && <span className="block text-[10.5px] text-muted" dir="auto">{s.detail}</span>}
              </span>
              <span className="whitespace-nowrap font-mono text-[10px] text-muted">
                {s.count != null && <span className="text-text">{s.count}</span>}{s.count != null && s.ms != null && " · "}{fmtMs(s.ms)}
              </span>
            </li>
          ))}
        </ol>
      </section>

      {!answer && (
        <section>
          <div className="mb-1 flex flex-wrap items-center gap-1">
            <h4 className="me-1 text-[10px] uppercase tracking-wider text-muted">What it found ({d.finding_count})</h4>
            {changes.length > 1 && ["", ...changes].map((c) => (
              <button key={c || "all"} onClick={() => setFilter(c)}
                      className={cn("rounded border px-1.5 font-mono text-[9.5px]", filter === c ? "border-accent text-accent" : "border-edge text-muted")}>
                {c || "all"} {c ? d.findings.filter((f) => f.change === c).length : ""}
              </button>
            ))}
          </div>
          {d.findings.length === 0 && <p className="text-muted">Nothing found on this run.</p>}
          <div className="space-y-1">
            {shown.map((f, i) => <FindingRow key={i} f={f} />)}
          </div>
          {d.finding_count > d.findings.length && (
            <p className="mt-1 text-[10.5px] text-muted">{d.finding_count - d.findings.length} more were counted but not kept with this run.</p>
          )}
        </section>
      )}
    </div>
  );
}

const LIVE: Record<string, string[]> = {
  alert: ["pending", "verified", "suppressed"],
  suggestion: ["open", "investigating", "assigned"],
};

function FindingRow({ f }: { f: JobRunFinding }) {
  const [open, setOpen] = useState(false);
  const ev = Object.entries(f.evidence ?? {}).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && v.length === 0));
  const lk = f.link;
  const canJump = lk && (lk.kind === "alert" || lk.kind === "suggestion") && LIVE[lk.kind].includes(lk.now ?? "");
  return (
    <div className="rounded border border-edge bg-panel-2/70 px-2 py-1.5">
      <div className="flex items-start gap-1.5">
        <Badge severity={f.severity}>{f.severity}</Badge>
        <button onClick={() => setOpen(!open)} className="min-w-0 flex-1 text-left" dir="auto">
          <span className="leading-snug">{f.title}</span>
          <span className="mt-0.5 flex flex-wrap gap-x-2 font-mono text-[10px] text-muted">
            {f.change && <span className="text-accent/90">{f.change}</span>}
            {f.site && <span>site {f.site}</span>}
            {f.object && <span className="max-w-full wrap-break-word" title={f.object}>{f.object}</span>}
          </span>
        </button>
        {lk && (
          canJump ? (
            <button onClick={() => focusItem(lk.kind as "alert" | "suggestion", lk.id)}
                    className="flex shrink-0 items-center gap-0.5 rounded border border-accent/40 px-1 font-mono text-[9.5px] text-accent hover:bg-accent/10"
                    title={lk.kind === "alert" ? "Show it in the Critical panel" : "Show it in Suggestions"}>
              {lk.kind === "alert" ? "alert" : "suggestion"} #{lk.id}<ArrowUpRight size={10} />
            </button>
          ) : (
            <span className="shrink-0 font-mono text-[9.5px] text-muted" title="what it is now">
              {lk.kind.replace("_", " ")} #{lk.id}: {lk.now ?? "?"}
            </span>
          )
        )}
      </div>
      {open && (
        <div className="mt-1.5 space-y-1 border-t border-edge pt-1.5">
          {f.detail && <p className="text-[11px] text-muted" dir="auto">{f.detail}</p>}
          {ev.length > 0 && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 font-mono text-[10px]">
              {ev.map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-muted">{k.replace(/_/g, " ")}</dt>
                  <dd className="break-all">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      )}
    </div>
  );
}
