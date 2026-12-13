"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Activity, BookOpen, ChevronRight, Database, Globe, Plug, FileText, Network, Radar, Scale, Search, ShieldCheck, Sparkles, ThumbsUp, Wrench,
} from "lucide-react";
import { api, getToken, subscribeLive, type BrainMap, type BrainStatus, type TraceEvent, type UsageMetrics, type IntegrationsStatus, type Integration, type McpServer, type Learned, type User } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AppHeader } from "@/components/AppHeader";
import { KnowledgeMap, docColor } from "@/components/KnowledgeMap";
import { LearnedPanel } from "@/components/LearnedPanel";
import { textDir } from "@/lib/bidi";
import { cn, timeAgo } from "@/lib/utils";

const PIPELINE = [
  { step: "plan", label: "Plan", short: "reads intent", hint: "reads the question, checks its premise, picks what to look at" },
  { step: "retrieve", label: "Search", short: "retrieves chunks", hint: "pulls only the most relevant chunks from the vector index" },
  { step: "observe", label: "Live check", short: "reads live systems", hint: "reads controllers live (read-only) for just what is needed" },
  { step: "challenge", label: "Challenge", short: "verifies evidence", hint: "looks for risks and contradictions in the evidence" },
  { step: "answer", label: "Answer", short: "cites sources", hint: "writes the answer with citations to the evidence" },
] as const;

const CONN_ICON: Record<string, typeof Network> = { aci: Network, ndo: Globe, avi: Scale, grafana: Activity, smb: Database };

export default function BrainPage() {
  const router = useRouter();
  const [map, setMap] = useState<BrainMap | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [usage, setUsage] = useState<UsageMetrics | null>(null);
  const [integ, setInteg] = useState<IntegrationsStatus | null>(null);
  const [learned, setLearned] = useState<Learned | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [tab, setTab] = useState<"sources" | "learned">("sources");
  const [trace, setTrace] = useState<TraceEvent[]>([]);
  const [hover, setHover] = useState<number | null>(null);
  const [pulse, setPulse] = useState(0);
  const [err, setErr] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const [m, s, u, g, l] = await Promise.allSettled([api.brainMap(), api.brain(), api.usage(30), api.integrations(), api.learned()]);
    setLearned(l.status === "fulfilled" && Array.isArray(l.value?.items) ? l.value : null);
    setInteg(g.status === "fulfilled" && Array.isArray(g.value?.integrations) ? g.value : null);
    // older backends have no /api/metrics/usage: the vital-signs strip just stays hidden
    setUsage(u.status === "fulfilled" && u.value && typeof u.value.questions === "number" ? u.value : null);
    if (m.status === "fulfilled") { setMap(m.value); setErr(null); }
    else setErr("The brain map isn't available on this backend yet.");
    if (s.status === "fulfilled") setStatus(s.value);
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    void refresh();
    const poll = setInterval(refresh, 60_000);
    const unsub = subscribeLive((ev) => {
      if (ev.kind !== "brain.trace") return;
      const t = ev.data as unknown as TraceEvent;
      setTrace((x) => [...x.slice(-40), t]);
      if (t.step === "retrieve") setPulse((p) => p + 1);
    });
    return () => { clearInterval(poll); unsub(); };
  }, [refresh, router]);

  const docOrder = useMemo(() => (map?.documents ?? []).map((d) => d.id), [map]);
  const maxChunks = Math.max(1, ...(map?.documents ?? []).map((d) => d.chunks));
  const last = trace.at(-1);
  const recent = Date.now() / 1000 - (last?.t ?? 0) < 60;
  const activeStep = recent ? last?.step : undefined;
  const busy = recent && last?.step !== "answer";
  const usedTools = useMemo(() => {
    const names = new Set<string>();
    for (const t of trace.slice(-20)) for (const tool of map?.tools ?? []) if (t.detail.includes(tool.name)) names.add(tool.name);
    return names;
  }, [trace, map]);
  // Tools grouped by the system they read (core first), sorted by use inside each group.
  const toolGroups = useMemo(() => {
    const desc = new Map((map?.tools ?? []).map((t) => [t.name, t.description]));
    const byUse = (a: { name: string }, b: { name: string }) => (usage?.tools[b.name] ?? 0) - (usage?.tools[a.name] ?? 0);
    const mk = (names: string[]) => names.map((n) => ({ name: n, description: desc.get(n) ?? "" })).sort(byUse);
    if (!integ) return [{ title: "All", off: false, tools: [...(map?.tools ?? [])].sort(byUse) }];
    const listed = new Set([...integ.core_tools, ...integ.integrations.flatMap((i) => i.tools)]);
    const rest = (map?.tools ?? []).map((t) => t.name).filter((n) => !listed.has(n));
    return [
      { title: "Core", off: false, tools: mk([...integ.core_tools, ...rest]) },
      ...integ.integrations.filter((i) => i.tools.length).map((i) => ({ title: i.title, off: !i.enabled, tools: mk(i.tools) })),
    ];
  }, [map, usage, integ]);
  const docLabels = useMemo(() => Object.fromEntries((map?.documents ?? []).map((d) => [d.id, d.title])), [map]);
  const memoryDocs = (map?.documents ?? []).filter((d) => d.doc_type === "memory").length;

  return (
    <main className="grid-bg flex h-dvh flex-col overflow-hidden max-lg:h-auto max-lg:overflow-visible">
      <AppHeader page="brain" user={user} status={status} />
      <nav className="flex h-11 shrink-0 items-center gap-2 px-5 text-[13.5px]">
        <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
        <ChevronRight size={14} className="text-muted" />
        <span className="text-text">Brain</span>
        <span className="ms-auto wrap-break-word text-[12px] text-muted" title="the language model The Watcher reasons with">{map?.llm ?? status?.llm ?? ""}</span>
      </nav>
      {err && <p className="mx-4 mt-3 rounded-lg border border-major/40 bg-major/10 px-3 py-2 text-xs text-major">{err}</p>}

      <section className="grid min-h-0 flex-1 gap-4 px-4 pb-4 lg:grid-cols-[minmax(280px,360px)_minmax(0,1fr)_minmax(300px,380px)]">
        {/* ---------------------------------------------------------- memory */}
        <Card className="flex min-h-0 flex-col">
          <CardHeader>
            <CardTitle><BookOpen size={15} className="text-muted" />Knowledge repository</CardTitle>
          </CardHeader>
          <CardContent className="flex min-h-0 flex-1 flex-col gap-3.5">
            <div className="flex items-center justify-between gap-2">
              <span className="label whitespace-nowrap text-[11.5px]">Knowledge inventory</span>
            {learned && (
              <div className="flex rounded-lg border border-edge p-0.5">
                {(["sources", "learned"] as const).map((t) => (
                  <button key={t} type="button" onClick={() => setTab(t)}
                          className={cn("whitespace-nowrap rounded-md px-2.5 py-1 text-[13px] capitalize", tab === t ? "bg-panel-2 text-text ring-1 ring-edge-2" : "text-muted hover:text-text")}>
                    {t}{t === "learned" ? ` ${learned.items.length}` : ""}
                  </button>
                ))}
              </div>
            )}
            </div>
            <div className="grid grid-cols-[1fr_1fr_1.35fr] gap-2.5">
              <Kpi label="Documents" value={map?.documents.length ?? "…"} />
              <Kpi label="Chunks" value={map?.total_chunks ?? "…"} />
              <Kpi label="Staged memory" value={status?.pending_memory ?? "…"} title="team insights waiting for an admin to approve them" />
            </div>
            {tab === "learned" && learned ? (
              <LearnedPanel data={learned} isAdmin={user?.role === "admin"} onChange={refresh} />
            ) : (<>
            <p className="text-[13px] leading-relaxed text-muted">
              Documents are split into chunks and stored as <span className="text-text">{map?.dims ?? 1024}-dimension vectors</span>{" "}
              ({map?.embedder ?? "…"}). For each question The Watcher pulls only the{" "}
              <span className="text-text">top {map?.retrieval_k ?? 6} chunks</span>, so the context stays small however big the index grows.
            </p>
            <div className="label text-[12px]">Sources</div>
            <ul className="-mx-1 min-h-0 flex-1 space-y-1 overflow-y-auto px-1">
              {(map?.documents ?? []).map((d, i) => (
                <li key={d.id} onMouseEnter={() => setHover(d.id)} onMouseLeave={() => setHover(null)}
                    className={cn("cursor-default rounded-lg border px-2.5 py-2 transition-colors",
                      hover === d.id ? "border-edge-2 bg-panel-2" : "border-transparent hover:border-edge")}>
                  <div className="flex items-center gap-2">
                    <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: docColor(i) }} />
                    {d.doc_type === "memory" ? <Sparkles size={12} className="shrink-0 text-accent" /> : <FileText size={12} className="shrink-0 text-muted" />}
                    <span className="min-w-0 flex-1 wrap-break-word text-left text-[14px]" dir="auto" title={d.title}>{d.title}</span>
                    <span className="text-[11.5px] uppercase text-muted">{d.doc_type}</span>
                  </div>
                  <div className="mt-1.5 flex items-center gap-2 ps-4">
                    <div className="h-1 flex-1 overflow-hidden rounded-full bg-edge">
                      <div className="h-full rounded-full" style={{ width: `${(d.chunks / maxChunks) * 100}%`, background: docColor(i) }} />
                    </div>
                    <span className="w-20 text-end text-[12px] text-muted">{d.chunks} chunk{d.chunks === 1 ? "" : "s"}</span>
                  </div>
                  {d.error && <p className="mt-1 ps-4 font-mono text-[10px] text-crit">{d.error}</p>}
                </li>
              ))}
              {map && map.documents.length === 0 && <li className="py-8 text-center text-xs text-muted">Nothing indexed yet.</li>}
            </ul>
            {memoryDocs === 0 && map && (
              <p className="border-t border-edge pt-2.5 text-[12.5px] text-muted">Approved team insights appear here as memory.</p>
            )}
            </>)}
          </CardContent>
        </Card>

        {/* ------------------------------------------------------------- map */}
        <div className="flex min-h-0 min-w-0 flex-col gap-4 overflow-y-auto">
          <Card className="relative flex min-h-[440px] flex-1 flex-col overflow-hidden">
            <CardHeader>
              <CardTitle className="min-w-0"><Radar size={15} className="shrink-0 text-muted" />Knowledge map
                <span className="wrap-break-word text-[12.5px] font-normal text-muted">
                  · {map ? `${map.points.length} of ${map.total_chunks} chunks, placed by meaning` : "…"}
                </span>
              </CardTitle>
              <span className="flex shrink-0 items-center gap-1.5 text-[12.5px] text-muted">
                <span className={cn("h-1.5 w-1.5 rounded-full", busy ? "bg-accent" : "bg-ok")} />{busy ? "thinking" : "listening"}
              </span>
            </CardHeader>
            <div className="relative min-h-0 flex-1">
              <KnowledgeMap points={map?.points ?? []} docOrder={docOrder} labels={docLabels} highlight={hover} pulse={pulse} className="absolute inset-0 h-full w-full" />
            </div>
            <p className="shrink-0 border-t border-edge px-4 py-2.5 text-[12.5px] leading-relaxed text-muted">
              Each dot is one indexed document chunk, coloured by its document. Dots closer together mean similar meaning, across Hebrew and English.
            </p>
          </Card>

          {usage && <VitalSigns u={usage} />}

          <Card className="shrink-0">
            <div className="flex items-stretch gap-2 p-3">
              {PIPELINE.map((p, i) => {
                const on = activeStep === p.step;
                const done = activeStep && PIPELINE.findIndex((x) => x.step === activeStep) > i;
                return (
                  <div key={p.step} className="flex min-w-0 flex-1 items-stretch gap-2" title={p.hint}>
                    <div className={cn("min-w-0 flex-1 rounded-md border px-2.5 py-2 transition-colors duration-300",
                      on ? "border-accent/70 bg-panel-2"
                        : done ? "border-edge-2 bg-panel-2" : "border-edge")}>
                      <div className={cn("wrap-break-word text-[13px] font-semibold", on ? "text-accent" : "text-text/85")}>
                        {i + 1}. {p.label}
                      </div>
                      <div className="wrap-break-word text-[12px] text-muted">{on && last ? last.detail : p.short}</div>
                    </div>
                    {i < PIPELINE.length - 1 && <ChevronRight size={13} className="hidden shrink-0 self-center text-edge-2 min-[1500px]:block" />}
                  </div>
                );
              })}
            </div>
          </Card>
        </div>

        {/* ----------------------------------------------- senses + abilities */}
        <div className="flex min-h-0 flex-col gap-4 overflow-y-auto">
          <Card className="flex shrink-0 flex-col">
            <CardHeader>
              <CardTitle><Radar size={15} className="text-muted" />Senses</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="label">Systems it reads</span>
                <span className="text-[12px] text-muted">
                  {integ ? `${integ.integrations.filter((i) => i.enabled).length} of ${integ.integrations.length} active · read-only` : "read-only"}
                </span>
              </div>
              {integ && integ.config_errors.length > 0 && (
                <div className="rounded-md border border-crit/40 bg-crit/10 px-2.5 py-1.5 text-[11px] text-crit">
                  <p className="font-semibold">Integration config problems</p>
                  {integ.config_errors.map((e, i) => (
                    <p key={i} className="wrap-break-word font-mono text-[10px]" title={typeof e === "string" ? e : `${e.file ?? ""} ${e.error ?? ""}`}>
                      {typeof e === "string" ? e : `${e.file ?? ""}: ${e.error ?? ""}`}
                    </p>
                  ))}
                </div>
              )}
              {integ
                ? integ.integrations.map((it) => (
                    <IntegrationRow key={it.name} it={it} sites={(map?.connectors ?? []).filter((c) => c.kind === it.name)}
                                    mcp={integ.mcp_servers?.find((m) => `mcp_${m.name}` === it.name)} />
                  ))
                : (map?.connectors ?? []).filter((c) => c.kind !== "smb").map((c) => <ConnectorRow key={c.name} c={c} />)}
              {(map?.connectors ?? []).filter((c) => c.kind === "smb").map((c) => <ConnectorRow key={c.name} c={c} />)}
            </CardContent>
          </Card>

          <Card className="flex shrink-0 flex-col">
            <CardHeader><CardTitle><Wrench size={15} className="text-muted" />Abilities</CardTitle><span className="text-[12px] text-muted">{toolGroups.reduce((n, g) => n + g.tools.length, 0)} tools</span></CardHeader>
            <CardContent>
              {toolGroups.map((g) => (
              <div key={g.title} className="mb-2.5 last:mb-0">
              {toolGroups.length > 1 && <div className={cn("label mb-1.5 text-[12px]", g.off && "opacity-50")}>{g.title}{g.off ? " · off" : ""}</div>}
              <div className={cn("flex flex-wrap gap-1.5", g.off && "opacity-40")}>
                {g.tools.map((t) => (
                  <span key={t.name} title={`${t.description}${usage ? `\n\nUsed ${usage.tools[t.name] ?? 0}× in the last ${usage.days} days` : ""}`}
                        className={cn("cursor-help rounded border px-2 py-0.5 font-mono text-[11.5px] transition-colors",
                          usedTools.has(t.name) ? "border-accent/70 text-accent" : "border-edge text-text/75 hover:text-text")}>
                    {t.name === "search_team_docs" && <Search size={10} className="me-1 inline" />}{t.name}
                    {usage?.tools[t.name] ? <span className="ms-1.5 text-muted">×{usage.tools[t.name]}</span> : null}
                  </span>
                ))}
              </div>
              </div>
              ))}
            </CardContent>
          </Card>

          {integ?.skills && (integ.skills.skills.length > 0 || integ.skills.errors.length > 0) && (
            <Card className="flex shrink-0 flex-col">
              <CardHeader>
                <CardTitle><BookOpen size={15} className="text-muted" />Skills</CardTitle>
                <span className="text-[12px] text-muted">{integ.skills.skills.length} loaded · followed read-only</span>
              </CardHeader>
              <CardContent className="space-y-2">
                {integ.skills.skills.map((sk) => (
                  <div key={sk.name} className="rounded-md border border-edge px-3 py-2">
                    <div className="font-mono text-[12.5px]">{sk.name}</div>
                    <div className="wrap-break-word text-[12.5px] text-muted" dir={textDir(sk.description)}>{sk.description}</div>
                  </div>
                ))}
                {integ.skills.errors.map((e, i) => (
                  <p key={i} className="wrap-break-word rounded-md border border-crit/40 bg-crit/10 px-2.5 py-1.5 font-mono text-[10.5px] text-crit">{e}</p>
                ))}
              </CardContent>
            </Card>
          )}

          <Card className="flex min-h-44 flex-1 flex-col">
            <CardHeader>
              <CardTitle><Activity size={15} className="text-muted" />Live activity</CardTitle>
              {status?.feedback_7d && status.feedback_7d.rated > 0 && (
                <span className="flex items-center gap-1 font-mono text-[10px] text-muted" title="answers rated in the last 7 days">
                  <ThumbsUp size={10} />{Math.round((status.feedback_7d.satisfaction ?? 0) * 100)}% of {status.feedback_7d.rated}
                </span>
              )}
            </CardHeader>
            <ol className="min-h-0 flex-1 space-y-0.5 overflow-y-auto p-3 text-[12.5px] leading-5">
              {trace.length === 0 && <li className="px-1 text-text/70">Waiting for a question… ask from Mission Control and watch it think.</li>}
              {trace.slice(-20).reverse().map((t, i) => (
                <li key={i} className={cn("flex gap-2 rounded px-1", i === 0 && "bg-accent/5")}>
                  <span className={cn("w-16 shrink-0", i === 0 ? "text-text" : "text-muted")}>{t.step}</span>
                  <span className="min-w-0 flex-1 wrap-break-word text-text/80" dir="auto" title={t.detail}>{t.detail}</span>
                </li>
              ))}
            </ol>
          </Card>
        </div>
      </section>
    </main>
  );
}

type Conn = BrainMap["connectors"][number];

function Dot({ state }: { state: "ok" | "bad" | "off" | "unknown" }) {
  return <span className={cn("h-2 w-2 shrink-0 rounded-full",
    state === "ok" ? "bg-ok" : state === "bad" ? "bg-crit" : state === "off" ? "border border-muted/60" : "bg-muted/50")} />;
}
const connState = (c: Conn) => (!c.status ? "unknown" : c.status.startsWith("ok") ? "ok" : "bad") as "ok" | "bad" | "unknown";

function ConnectorRow({ c }: { c: Conn }) {
  const Icon = CONN_ICON[c.kind] ?? Network;
  return (
    <div className="flex items-center gap-3 rounded-md border border-edge px-3 py-2" title={c.status || "no scheduled job; read on demand"}>
      <Dot state={connState(c)} />
      <Icon size={13} className="shrink-0 text-muted" />
      <div className="min-w-0 flex-1">
        <div className="wrap-break-word text-[14px]">{c.name}</div>
        <div className="wrap-break-word text-[12.5px] text-muted">{c.host}</div>
      </div>
      <span className="shrink-0 font-mono text-[11.5px] text-muted">{c.last_run ? timeAgo(c.last_run) : "on demand"}</span>
    </div>
  );
}

/** One system The Watcher can read; ACI lists its sites underneath. */
function IntegrationRow({ it, sites, mcp }: { it: Integration; sites: Conn[]; mcp?: McpServer }) {
  const Icon = CONN_ICON[it.name] ?? Plug;
  const bad = sites.some((c) => connState(c) === "bad") || mcp?.status === "error";
  const state = !it.enabled ? "off" : bad ? "bad" : sites.some((c) => connState(c) === "ok") || mcp?.status === "ok" ? "ok" : "unknown";
  const mcpNote = mcp && (mcp.status === "error" ? mcp.error
    : mcp.status === "ok" ? [`${mcp.allowed.length} of ${mcp.offered} tools allowed`, mcp.refused.length ? `${mcp.refused.length} refused` : ""].filter(Boolean).join(" · ")
    : "not contacted yet");
  const mcpTitle = mcp?.refused.length ? "Refused:\n" + mcp.refused.map((r) => `${r.tool}: ${r.reason}`).join("\n") : "";
  const one = sites.length === 1 ? sites[0] : null;
  return (
    <div className={cn("rounded-md border px-3 py-2", it.enabled ? "border-edge" : "border-dashed border-edge opacity-60")}
         title={!it.enabled ? (it.disabled_by_config ? "turned off in configuration" : "not configured") : mcpTitle || one?.status || it.kind}>
      <div className="flex items-center gap-3">
        <Dot state={state} />
        <Icon size={15} className="shrink-0 text-muted" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 wrap-break-word text-[14px]">
            {it.title}
            {!it.builtin && <span className="rounded border border-edge-2 px-1 text-[10.5px] text-muted">{mcp ? "MCP" : "config"}</span>}
          </div>
          <div className="wrap-break-word text-[12.5px] text-muted">{one ? one.host : it.kind}</div>
          {mcpNote && <div className={cn("wrap-break-word text-[12px]", mcp?.status === "error" ? "text-crit" : "text-muted")}>{mcpNote}</div>}
        </div>
        <span className="shrink-0 text-end font-mono text-[11.5px] text-muted">
          {!it.enabled ? "off" : one?.last_run ? timeAgo(one.last_run) : `${it.tools.length} tool${it.tools.length === 1 ? "" : "s"}`}
        </span>
      </div>
      {sites.length > 1 && (
        <div className="mt-2 space-y-1 border-t border-edge/70 pt-2 ps-[1.9rem]">
          {sites.map((c) => (
            <div key={c.name} className="flex items-center gap-2 text-[12.5px]" title={c.status || ""}>
              <Dot state={connState(c)} />
              <span className="min-w-0 flex-1 wrap-break-word"><b className="font-semibold">{c.name.replace(/^APIC /, "")}</b> <span className="font-mono text-muted">{c.host}</span></span>
              <span className="font-mono text-muted">{c.last_run ? timeAgo(c.last_run) : "on demand"}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function fmtSecs(s: number | null | undefined) {
  if (s === null || s === undefined) return "–";
  return s < 10 ? `${s.toFixed(1)}s` : `${Math.round(s)}s`;
}

/** Last N days at a glance: how much it is used, how fast, how well. */
function VitalSigns({ u }: { u: UsageMetrics }) {
  // the API lists only days with activity: pad to the whole window so quiet days show as gaps
  const byDay = new Map(u.daily.map((d) => [d.day, d]));
  const last = u.daily.length ? new Date(u.daily[u.daily.length - 1].day + "T12:00:00") : new Date();
  const days = Array.from({ length: u.days }, (_, i) => {
    const t = new Date(last); t.setDate(t.getDate() - (u.days - 1 - i));
    const key = `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}-${String(t.getDate()).padStart(2, "0")}`;
    return byDay.get(key) ?? { day: key, questions: 0, failed: 0 };
  });
  const max = Math.max(1, ...days.map((d) => d.questions));
  const W = 160, H = 34, n = days.length;
  const bw = W / n;
  const sat = u.feedback.satisfaction;
  return (
    <Card className="shrink-0">
      <div className="flex items-center justify-between border-b border-edge px-4 py-1.5">
        <span className="text-[13px] font-semibold">Usage</span>
        <span className="text-[12px] text-muted">last {u.days} days</span>
      </div>
      <div className="flex flex-wrap items-center gap-x-7 gap-y-2 px-4 py-3">
        <Vital label="Questions" value={u.questions} sub={`${u.users} ${u.users === 1 ? "person" : "people"}`} />
        <Vital label="Median answer" value={fmtSecs(u.latency_s.median)} sub={`p90 ${fmtSecs(u.latency_s.p90)}`} />
        <Vital label="Satisfaction" value={sat === null ? "–" : `${Math.round(sat * 100)}%`}
               sub={u.feedback.up + u.feedback.down ? `${u.feedback.up} up · ${u.feedback.down} down` : "no ratings yet"} tone={sat !== null && sat < 0.6 ? "warn" : undefined} />
        <Vital label="Failed" value={`${Math.round(u.failure_rate * 100)}%`} sub={`${u.failed} of ${u.questions}`} tone={u.failure_rate > 0.1 ? "crit" : undefined} />
        <div className="ms-auto flex flex-col items-end"><svg viewBox={`0 0 ${W} ${H}`} className="h-9 w-28 xl:w-40" aria-label={`questions per day, last ${u.days} days`}>
          {days.map((d, i) => {
            const h = d.questions === 0 ? 1 : Math.max(2, (d.questions / max) * (H - 4));
            return (
              <g key={d.day}>
                <title>{`${d.day}: ${d.questions} question${d.questions === 1 ? "" : "s"}${d.failed ? `, ${d.failed} failed` : ""}`}</title>
                <rect x={i * bw + bw * 0.15} y={H - h} width={Math.max(1, bw * 0.7)} height={h} rx={1} fill={d.questions ? "var(--color-accent)" : "var(--color-edge-2)"} opacity={0.8} />
                {/* full-height hit target so the tooltip works on short bars too */}
                <rect x={i * bw} y={0} width={bw} height={H} fill="transparent" />
              </g>
            );
          })}
        </svg><span className="text-[11.5px] text-muted">questions / day · {u.days}d</span></div>
      </div>
    </Card>
  );
}

function Vital({ label, value, sub, tone }: { label: string; value: number | string; sub: string; tone?: "warn" | "crit" }) {
  return (
    <div className="min-w-0">
      <div className="text-[12px] text-muted">{label}</div>
      <div className="flex items-baseline gap-1.5">
        <span className={cn("text-[19px] font-semibold tabular-nums", tone === "crit" ? "text-crit" : tone === "warn" ? "text-major" : "text-text")}>{value}</span>
        <span className="wrap-break-word text-[12px] text-muted">{sub}</span>
      </div>
    </div>
  );
}

function Kpi({ label, value, title }: { label: string; value: number | string; title?: string }) {
  return (
    <div className="min-w-0 rounded-md border border-edge bg-panel-2 px-3 py-2" title={title}>
      <div className="wrap-break-word text-[12px] text-muted">{label}</div>
      <div className="mt-0.5 text-[22px] font-semibold leading-7 tabular-nums text-text">{value}</div>
    </div>
  );
}
