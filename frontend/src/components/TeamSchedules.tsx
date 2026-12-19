"use client";
import { useEffect, useState } from "react";
import { Pause, Pencil, Play, Plus, Trash2 } from "lucide-react";
import { api, ApiError, type TeamSchedule, type TeamScheduleIn } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { JobRuns } from "@/components/JobRuns";
import { Ago } from "@/components/ui/ago";

type When = "every" | "daily" | "cron";
const DAYS: [string, string][] = [["0-4", "Sun–Thu"], ["*", "Every day"], ["0-6", "Sun–Sat"], ["1-5", "Mon–Fri"]];
const input = "h-7 w-full rounded-md border border-edge bg-bg px-2 text-[11.5px] outline-none placeholder:text-muted/60 focus:border-accent/60";

const blank: TeamScheduleIn = { name: "", kind: "check", job_id: "", prompt: "", every_minutes: 60, cron: "", enabled: true, notify: "none", notify_to: "" };

function parseDaily(cron: string): { time: string; days: string } | null {
  const m = cron.trim().match(/^(\d{1,2}) (\d{1,2}) \* \* (\S+)$/);
  return m ? { time: `${m[2].padStart(2, "0")}:${m[1].padStart(2, "0")}`, days: m[3] } : null;
}

/** Team-managed schedules: The Watcher's scheduled checks and new schedules for built-in jobs. */
export function TeamSchedules({ isAdmin, tick }: { isAdmin: boolean; tick: number }) {
  const [rows, setRows] = useState<TeamSchedule[]>([]);
  const [jobs, setJobs] = useState<{ id: string; description: string }[]>([]);
  const [editing, setEditing] = useState<TeamSchedule | "new" | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [note, setNote] = useState<Record<number, string>>({});
  const load = () => api.schedules().then((r) => { setRows(r.schedules); setJobs(r.jobs); }).catch(() => setRows([]));
  useEffect(() => { void load(); }, [tick]);

  const act = async (id: number, fn: () => Promise<unknown>, msg: string) => {
    setNote((n) => ({ ...n, [id]: msg }));
    try { await fn(); } catch { setNote((n) => ({ ...n, [id]: "failed" })); }
    void load();
    setTimeout(() => setNote((n) => { const c = { ...n }; delete c[id]; return c; }), 8000);
  };

  return (
    <div className="mt-6">
      <div className="mb-2 flex items-center">
        <h3 className="text-sm font-medium">Team schedules</h3>
        {isAdmin && editing === null && (
          <Button size="sm" variant="outline" className="ml-auto" onClick={() => setEditing("new")}><Plus size={12} />New</Button>
        )}
      </div>
      <p className="mb-3 text-xs text-muted">
        Scheduled questions The Watcher checks on its own (read-only), or a new schedule for a built-in job. Changes apply within seconds, no restart.
      </p>
      {editing !== null && (
        <ScheduleForm initial={editing === "new" ? null : editing} jobs={jobs}
                      onDone={() => { setEditing(null); void load(); }} />
      )}
      <div className="space-y-2">
        {rows.length === 0 && editing === null && <p className="text-xs text-muted">No team schedules yet.</p>}
        {rows.map((s) => (
          <div key={s.id} className={cn("rounded-lg border bg-panel-2 p-3", s.last_attention ? "border-crit/60" : "border-edge")}>
            <div className="flex items-center gap-2">
              <span className={`h-2 w-2 rounded-full ${s.enabled ? "bg-accent" : "bg-muted"}`} />
              <button className="wrap-break-word text-left text-sm font-medium hover:text-accent" title="Show runs" onClick={() => setOpen(open === s.id ? null : s.id)}>{s.name}</button>
              <span className="rounded border border-edge px-1 font-mono text-[9px] uppercase text-muted">{s.kind === "check" ? "check" : s.job_id}</span>
              <span className="ml-auto font-mono text-[10px] text-muted">{s.schedule}</span>
            </div>
            <div className="mt-1 grid grid-cols-3 gap-2 font-mono text-[10px] text-muted">
              <span>last: <Ago iso={s.last_run} /></span>
              <span>next: {s.next_run ? new Date(s.next_run).toLocaleString() : "—"}</span>
              <span className={cn("wrap-break-word", s.last_attention && "text-crit")} title={s.last_status}>{s.last_status || "—"}</span>
            </div>
            {open === s.id && (
              <div className="mt-2 space-y-1 text-[11.5px]">
                {s.prompt && <p className="text-muted" dir="auto">“{s.prompt}”</p>}
                {s.notify !== "none" && <p className="text-muted">Email {s.notify === "always" ? "every run" : "when it needs attention"} to {s.notify_to}</p>}
                {s.kind === "job" && <p className="text-muted">Runs of this job, whichever schedule fired them:</p>}
                <JobRuns job={s.kind === "check" ? `check:${s.id}` : s.job_id} tick={tick} answer={s.kind === "check"} />
              </div>
            )}
            {isAdmin && (
              <div className="mt-2 flex gap-1">
                <Button size="sm" variant="ghost" onClick={() => void act(s.id, () => api.runSchedule(s.id), "running…")}><Play size={12} />Run now</Button>
                <Button size="sm" variant="ghost" onClick={() => void act(s.id, () => api.updateSchedule(s.id, { enabled: !s.enabled }), s.enabled ? "paused" : "resumed")}>
                  <Pause size={12} />{s.enabled ? "Pause" : "Resume"}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setEditing(s)}><Pencil size={12} />Edit</Button>
                <Button size="sm" variant="ghost" onClick={() => { if (window.confirm(`Delete "${s.name}"?`)) void act(s.id, () => api.deleteSchedule(s.id), "deleted"); }}>
                  <Trash2 size={12} />Delete
                </Button>
                {note[s.id] && <span className="self-center font-mono text-[10px] text-muted">{note[s.id]}</span>}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

function ScheduleForm({ initial, jobs, onDone }: { initial: TeamSchedule | null; jobs: { id: string; description: string }[]; onDone: () => void }) {
  const start: TeamScheduleIn = initial ? { ...initial } : blank;
  const daily = parseDaily(start.cron);
  const [f, setF] = useState<TeamScheduleIn>(start);
  const [when, setWhen] = useState<When>(start.cron ? (daily ? "daily" : "cron") : "every");
  const [time, setTime] = useState(daily?.time ?? "07:00");
  const [days, setDays] = useState(daily?.days ?? "0-4");
  const [preview, setPreview] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [saving, setSaving] = useState(false);

  const body = (): TeamScheduleIn => {
    const [hh, mm] = time.split(":").map((x) => parseInt(x, 10) || 0);
    const cron = when === "daily" ? `${mm} ${hh} * * ${days}` : when === "cron" ? f.cron : "";
    return { ...f, cron, every_minutes: when === "every" ? f.every_minutes : null, job_id: f.kind === "job" ? f.job_id : "" };
  };
  // live validation: the server says whether it's allowed and when it will run
  useEffect(() => {
    const t = setTimeout(() => {
      const b = body();
      if (!b.name.trim()) { setPreview(""); setError(""); return; }
      api.previewSchedule(b)
        .then((r) => { setError(""); setPreview(r.next_runs.map((x) => new Date(x).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })).join(" · ")); })
        .catch((e) => { setPreview(""); setError(e instanceof ApiError ? detail(e.message) : "invalid"); });
    }, 400);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [f, when, time, days]);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      if (initial) await api.updateSchedule(initial.id, body()); else await api.createSchedule(body());
      onDone();
    } catch (err) {
      setError(err instanceof ApiError ? detail(err.message) : "could not save");
    } finally { setSaving(false); }
  };

  return (
    <form onSubmit={save} className="mb-3 space-y-2 rounded-lg border border-accent/40 bg-panel-2 p-3">
      <input autoFocus value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="Name, e.g. Morning BGP check" className={input} />
      <div className="flex gap-1 text-[11px]">
        {(["check", "job"] as const).map((k) => (
          <button key={k} type="button" onClick={() => setF({ ...f, kind: k, job_id: k === "job" ? f.job_id || jobs[0]?.id || "" : "" })}
                  className={cn("rounded-md border px-2 py-1", f.kind === k ? "border-accent text-accent" : "border-edge text-muted")}>
            {k === "check" ? "The Watcher checks a question" : "Built-in job"}
          </button>
        ))}
      </div>
      {f.kind === "check" ? (
        <textarea dir="auto" rows={2} value={f.prompt} onChange={(e) => setF({ ...f, prompt: e.target.value })}
                  placeholder="What should The Watcher check? e.g. Are all BGP sessions on the border leaves up in every site?"
                  className="w-full resize-y rounded-md border border-edge bg-bg px-2 py-1.5 text-[12px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
      ) : (
        <select value={f.job_id} onChange={(e) => setF({ ...f, job_id: e.target.value })} className={input}>
          {jobs.map((j) => <option key={j.id} value={j.id}>{j.description}</option>)}
        </select>
      )}
      <div className="flex flex-wrap items-center gap-1 text-[11px]">
        {(["every", "daily", "cron"] as const).map((w) => (
          <button key={w} type="button" onClick={() => setWhen(w)}
                  className={cn("rounded-md border px-2 py-1", when === w ? "border-accent text-accent" : "border-edge text-muted")}>
            {w === "every" ? "Every N minutes" : w === "daily" ? "Daily at" : "Cron"}
          </button>
        ))}
        {when === "every" && (
          <input type="number" min={1} value={f.every_minutes ?? ""} onChange={(e) => setF({ ...f, every_minutes: parseInt(e.target.value, 10) || null })} className={cn(input, "w-24")} />
        )}
        {when === "daily" && (<>
          <input type="time" value={time} onChange={(e) => setTime(e.target.value)} className={cn(input, "w-28")} />
          <select value={days} onChange={(e) => setDays(e.target.value)} className={cn(input, "w-32")}>
            {DAYS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </>)}
        {when === "cron" && (
          <input value={f.cron} onChange={(e) => setF({ ...f, cron: e.target.value })} placeholder="m h dom mon dow, e.g. 0 7 * * 0-4" className={cn(input, "w-48 font-mono")} />
        )}
      </div>
      {f.kind === "check" && (
        <div className="flex flex-wrap items-center gap-1 text-[11px]">
          <select value={f.notify} onChange={(e) => setF({ ...f, notify: e.target.value as TeamScheduleIn["notify"] })} className={cn(input, "w-56")}>
            <option value="none">No email (result shows here)</option>
            <option value="attention">Email only when it needs attention</option>
            <option value="always">Email every run</option>
          </select>
          {f.notify !== "none" && (
            <input value={f.notify_to} onChange={(e) => setF({ ...f, notify_to: e.target.value })} placeholder="l3-team@corp.local, …" className={cn(input, "flex-1")} />
          )}
        </div>
      )}
      {preview && <p className="font-mono text-[10px] text-muted">next: {preview}</p>}
      {error && <p className="text-[11px] text-crit">{error}</p>}
      <div className="flex justify-end gap-1">
        <Button size="sm" variant="ghost" type="button" onClick={onDone}>Cancel</Button>
        <Button size="sm" type="submit" disabled={saving || !!error || !f.name.trim()}>{initial ? "Save" : "Create"}</Button>
      </div>
    </form>
  );
}

function detail(raw: string): string {
  try { const d = JSON.parse(raw).detail; return typeof d === "string" ? d : "check the fields"; } catch { return raw.slice(0, 200); }
}
