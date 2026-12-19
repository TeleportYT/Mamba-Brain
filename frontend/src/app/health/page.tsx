"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CheckCircle2, ChevronRight, CircleAlert, CircleMinus, Play, RefreshCw, XCircle } from "lucide-react";
import { api, getToken, type BrainStatus, type HealthRow, type HealthStatus, type SelfcheckRow, type SystemHealth, type User } from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Ago } from "@/components/ui/ago";

const GROUPS: { key: HealthRow["group"]; title: string; blurb: string }[] = [
  { key: "platform", title: "Platform", blurb: "The parts Mamba runs on." },
  { key: "knowledge", title: "Knowledge", blurb: "What search uses to find documents." },
  { key: "sources", title: "Sources", blurb: "The systems the scheduled jobs read, and when each last answered." },
];

const TONE: Record<HealthStatus, { icon: typeof CheckCircle2; cls: string; label: string }> = {
  ok: { icon: CheckCircle2, cls: "text-ok", label: "OK" },
  warn: { icon: CircleAlert, cls: "text-major", label: "Check" },
  fail: { icon: XCircle, cls: "text-crit", label: "Failing" },
  off: { icon: CircleMinus, cls: "text-muted", label: "Off" },
};
const SC: Record<SelfcheckRow["status"], HealthStatus> = { PASS: "ok", WARN: "warn", FAIL: "fail", SKIP: "off" };

function errText(e: unknown) {
  const m = e instanceof Error ? e.message : String(e);
  try { const d = JSON.parse(m).detail; return typeof d === "string" ? d : m; } catch { return m; }
}

function Status({ s }: { s: HealthStatus }) {
  const t = TONE[s];
  return <span className={cn("inline-flex w-20 shrink-0 items-center gap-1.5 text-[12.5px]", t.cls)}><t.icon size={14} />{t.label}</span>;
}

/** Whether Mamba itself is working: the vault, the worker, the search model, the AI API and every source. */
export default function HealthPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [h, setH] = useState<SystemHealth | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { setH(await api.systemHealth()); setErr(null); } catch (e) { setErr(errText(e)); }
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    api.brain().then(setStatus).catch(() => {});
    void load();
    const t = setInterval(load, h?.selfcheck_running ? 5_000 : 30_000);
    return () => clearInterval(t);
  }, [load, router, h?.selfcheck_running]);

  const admin = user?.role === "admin";
  const runCheck = async () => {
    setBusy(true);
    try { await api.runSelfcheck(); await load(); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const problems = h ? h.rows.filter((r) => r.status === "fail" || r.status === "warn") : [];

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="health" user={user} status={status} />
      <main className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[1400px] space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
            <ChevronRight size={13} className="text-muted" />
            <span>Health</span>
            {h && <span className="ms-auto text-muted">Version {h.version} · checked <Ago iso={h.checked_at} /></span>}
            <button type="button" onClick={() => void load()} title="Check again" className="text-muted hover:text-text"><RefreshCw size={14} /></button>
          </div>

          {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[13px] text-crit">Could not read the health checks: {err}</p>}
          {!h && !err && <p className="text-[13px] text-muted">Checking…</p>}

          {h && (
            <div className={cn("rounded-md border px-4 py-3 text-[14px]",
              h.status === "fail" ? "border-crit/40 bg-crit/10" : h.status === "warn" ? "border-major/40 bg-major/10" : "border-ok/30 bg-ok/10")}>
              {h.status === "ok" ? "Everything Mamba needs is working."
                : `${problems.length} thing${problems.length > 1 ? "s" : ""} need${problems.length > 1 ? "" : "s"} attention: ${problems.map((p) => p.name).join(", ")}.`}
            </div>
          )}

          {h && (
            <div className="grid gap-4 xl:grid-cols-2">
              {GROUPS.map((g) => {
                const rows = h.rows.filter((r) => r.group === g.key);
                if (!rows.length) return null;
                return (
                  <Card key={g.key} className={g.key === "sources" ? "xl:col-span-2" : ""}>
                    <CardHeader className="flex-col items-start gap-0.5 py-3">
                      <CardTitle>{g.title}</CardTitle>
                      <p className="text-[12.5px] text-muted">{g.blurb}</p>
                    </CardHeader>
                    <CardContent className="divide-y divide-edge p-0">
                      {rows.map((r, i) => (
                        <div key={i} className="flex gap-3 px-4 py-2.5">
                          <Status s={r.status} />
                          <div className="min-w-0 flex-1">
                            <div className="text-[13.5px] text-text">{r.name}</div>
                            <div className="wrap-break-word text-[12.5px] text-text/75">{r.detail}</div>
                            {r.hint && r.status !== "ok" && <div className="mt-0.5 wrap-break-word text-[12.5px] text-muted">{r.hint}</div>}
                          </div>
                        </div>
                      ))}
                    </CardContent>
                  </Card>
                );
              })}

              <Card className="xl:col-span-2">
                <CardHeader className="flex-row items-center gap-3 py-3">
                  <div className="min-w-0 flex-1">
                    <CardTitle>Full self-check</CardTitle>
                    <p className="text-[12.5px] text-muted">
                      Signs in to every system with its read-only login, proves each login cannot write, and asks the AI API a question.
                      Takes up to a minute. {h.selfcheck ? <>Last run <Ago iso={h.selfcheck.finished_at} /> by {h.selfcheck.by}.</> : "Not run yet."}
                    </p>
                  </div>
                  {admin && (
                    <Button size="sm" onClick={runCheck} disabled={busy || h.selfcheck_running}>
                      <Play size={13} />{h.selfcheck_running ? "Running…" : "Run self-check"}
                    </Button>
                  )}
                </CardHeader>
                {h.selfcheck && (
                  <CardContent className="divide-y divide-edge p-0">
                    {h.selfcheck.results.map((r, i) => (
                      <div key={i} className="flex gap-3 px-4 py-2">
                        <Status s={SC[r.status] ?? "warn"} />
                        <div className="w-40 shrink-0 font-mono text-[12.5px] text-text/85">{r.name}</div>
                        <div className="min-w-0 flex-1 wrap-break-word text-[12.5px] text-text/75">{r.detail}</div>
                        <div className="shrink-0 font-mono text-[11.5px] tabular-nums text-muted">{r.ms} ms</div>
                      </div>
                    ))}
                  </CardContent>
                )}
              </Card>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
