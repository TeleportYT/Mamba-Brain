"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Activity, BookOpen, ChevronDown, ChevronRight, Database, Folder, Globe, Plug, FileText, MessageSquare, Network, Radar, Scale, Search, Sparkles, ThumbsUp, Wrench, X,
} from "lucide-react";
import { api, getToken, subscribeLive, type BrainDoc, type BrainMap, type BrainStatus, type TraceEvent, type UsageMetrics, type IntegrationsStatus, type Integration, type McpServer, type Learned, type User } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AppHeader } from "@/components/AppHeader";
import { KnowledgeAtlas } from "@/components/KnowledgeAtlas";
import { bestGrouping, itemsAt, keyPath as atlasPath, matches, meaningClusters, splitCrowded, type GroupBy } from "@/lib/atlas";
import { LearnedPanel } from "@/components/LearnedPanel";
import { textDir } from "@/lib/bidi";
import { mainChat, useChat } from "@/lib/chatStore";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Ago } from "@/components/ui/ago";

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
  const [groupBy, setGroupBy] = useState<GroupBy | null>(null);   // null: whatever suits these documents
  const [path, setPath] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<number | null>(null);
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
    });
    return () => { clearInterval(poll); unsub(); };
  }, [refresh, router]);

  // ---- the map: folders (or subjects) you open, never every document at once
  const docs = useMemo(() => map?.documents ?? [], [map]);
  const by: GroupBy = groupBy ?? bestGrouping(docs);
  const clusters = useMemo(() => (by === "meaning" ? meaningClusters(docs) : splitCrowded(docs)), [docs, by]);
  const items = useMemo(() => itemsAt(docs, path, by, clusters), [docs, path, by, clusters]);
  const listed = useMemo(() => [...items].sort((a, b) => (a.kind === b.kind ? b.chunks - a.chunks : a.kind === "group" ? -1 : 1)), [items]);
  const maxItemChunks = Math.max(1, ...items.map((i) => i.chunks));
  const searching = query.trim().length > 0;
  const matchIds = useMemo(() => new Set(searching ? docs.filter((d) => matches(d, query)).map((d) => d.id) : []), [docs, query, searching]);
  const matchList = useMemo(() => docs.filter((d) => matchIds.has(d.id)).slice(0, 300), [docs, matchIds]);
  const keyPath = useCallback((d: BrainDoc) => atlasPath(d, by, clusters), [by, clusters]);
  const openDoc = (d: BrainDoc) => { setPath(keyPath(d)); setSelected(d.id); setQuery(""); };
  const { busy: chatBusy } = useChat();
  const selectedDoc = docs.find((d) => d.id === selected) ?? null;
  // a folder that vanished after a refresh (or a grouping switch): back to the top rather than an empty map
  useEffect(() => { if (path.length && map && items.length === 0) setPath([]); }, [items.length, path.length, map]);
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

  return (
    <main className="grid-bg flex h-dvh flex-col overflow-hidden max-lg:h-auto max-lg:overflow-visible">
      <AppHeader page="brain" user={user} status={status} />
      {err && <p className="mx-4 mt-3 rounded-lg border border-major/40 bg-major/10 px-3 py-2 text-xs text-major">{err}</p>}

      <section className="grid min-h-0 flex-1 gap-4 p-4 lg:grid-cols-[minmax(280px,360px)_minmax(0,1fr)_minmax(300px,380px)]">
        {/* ------------------------------------------------------- knowledge */}
        <Card className="flex min-h-0 flex-col">
          <CardHeader>
            <CardTitle><BookOpen size={15} className="text-muted" />Knowledge</CardTitle>
            {learned && (
              <div className="flex rounded-md border border-edge p-0.5" role="tablist">
                {(["sources", "learned"] as const).map((t) => (
                  <button key={t} type="button" role="tab" aria-selected={tab === t} onClick={() => setTab(t)}
                          className={cn("whitespace-nowrap rounded px-2.5 py-0.5 text-[12.5px]", tab === t ? "bg-panel-2 text-text" : "text-muted hover:text-text")}>
                    {t === "sources" ? "Documents" : `Learned ${learned.items.length}`}
                  </button>
                ))}
              </div>
            )}
          </CardHeader>
          <CardContent className="flex min-h-0 flex-1 flex-col gap-3">
            <div className="grid grid-cols-3 divide-x divide-edge rounded-md border border-edge">
              <Kpi label="Documents" value={map ? map.documents.length.toLocaleString() : "…"} />
              <Kpi label="Passages" value={map ? map.total_chunks.toLocaleString() : "…"}
                   title={`Documents are split into passages and stored as ${map?.dims ?? 1024}-dimension vectors (${map?.embedder ?? "…"}). Each question pulls only the top ${map?.retrieval_k ?? 6}, so the context stays small however big the index grows.`} />
              <Kpi label="To review" value={status?.pending_memory ?? "…"} title="team insights waiting for an admin to approve them" />
            </div>
            {tab === "learned" && learned ? (
              <LearnedPanel data={learned} isAdmin={user?.role === "admin"} onChange={refresh} />
            ) : (<>
            <label className="flex h-9 shrink-0 items-center gap-2 rounded-md border border-edge bg-bg px-2.5 focus-within:border-edge-2">
              <Search size={14} className="shrink-0 text-muted" />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find a document or folder"
                     dir={textDir(query)} className="min-w-0 flex-1 bg-transparent text-[13.5px] outline-none placeholder:text-muted" />
              {query && <button type="button" onClick={() => setQuery("")} className="text-muted hover:text-text" aria-label="Clear search"><X size={14} /></button>}
            </label>
            <div className="flex shrink-0 items-center justify-between text-[12px] text-muted">
              <span>{searching ? `${matchIds.size} match${matchIds.size === 1 ? "" : "es"}` : path.length ? path.at(-1) : "All knowledge"}</span>
              <span>{searching ? "" : `${items.length} item${items.length === 1 ? "" : "s"}`}</span>
            </div>
            <ul className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1">
              {searching
                ? matchList.map((d) => (
                    <li key={d.id}>
                      <button type="button" onClick={() => openDoc(d)}
                              className={cn("w-full rounded-md px-2.5 py-1.5 text-start transition-colors hover:bg-panel-2", selected === d.id && "bg-panel-2")}>
                        <div className="wrap-break-word text-[13.5px]" dir={textDir(d.title)}>{d.title}</div>
                        <div className="wrap-break-word text-[12px] text-muted">{[...keyPath(d)].join(" / ")} · {d.chunks} passage{d.chunks === 1 ? "" : "s"}</div>
                      </button>
                    </li>
                  ))
                : listed.map((it) => (
                    <li key={it.key}>
                      <button type="button" onClick={() => (it.kind === "group" ? setPath([...path, it.label]) : setSelected(it.docs[0].id))}
                              className={cn("group flex w-full items-center gap-2.5 rounded-md px-2.5 py-1.5 text-start transition-colors hover:bg-panel-2",
                                it.kind === "doc" && selected === it.docs[0].id && "bg-panel-2")}>
                        {it.kind === "group" ? <Folder size={14} className="shrink-0 text-muted" />
                          : it.docs[0].doc_type === "memory" ? <Sparkles size={14} className="shrink-0 text-muted" /> : <FileText size={14} className="shrink-0 text-muted" />}
                        <span className="min-w-0 flex-1">
                          <span className="block wrap-break-word text-[13.5px]" dir={textDir(it.label)}>{it.label}</span>
                          <span className="mt-1 block h-[3px] overflow-hidden rounded-full bg-edge">
                            <span className="block h-full rounded-full bg-accent/60" style={{ width: `${Math.max(2, (it.chunks / maxItemChunks) * 100)}%` }} />
                          </span>
                        </span>
                        <span className="w-14 shrink-0 text-end text-[12px] tabular-nums text-muted">
                          {it.kind === "group" ? `${it.docs.length} docs` : it.docs[0].doc_type}
                        </span>
                        {it.kind === "group" && <ChevronRight size={14} className="shrink-0 text-muted/60 rtl:rotate-180" />}
                      </button>
                    </li>
                  ))}
              {map && map.documents.length === 0 && <li className="py-8 text-center text-[13px] text-muted">Nothing indexed yet.</li>}
              {searching && matchIds.size === 0 && <li className="py-8 text-center text-[13px] text-muted">No document or folder matches.</li>}
            </ul>
            </>)}
          </CardContent>
        </Card>

        {/* ------------------------------------------------------------- map */}
        <div className="flex min-h-0 min-w-0 flex-col gap-4 overflow-y-auto">
          <Card className="relative flex min-h-[440px] flex-1 flex-col overflow-hidden">
            <CardHeader>
              <nav className="flex min-w-0 flex-wrap items-center gap-1 text-[13.5px]" aria-label="Map level">
                <Radar size={15} className="me-1 shrink-0 text-muted" />
                <button type="button" onClick={() => { setPath([]); setSelected(null); }}
                        className={cn("rounded px-1 font-semibold", path.length ? "text-muted hover:text-text" : "text-text")}>Knowledge map</button>
                {path.map((seg, i) => (
                  <span key={i} className="flex items-center gap-1">
                    <ChevronRight size={13} className="text-muted/70 rtl:rotate-180" />
                    <button type="button" onClick={() => { setPath(path.slice(0, i + 1)); setSelected(null); }} dir={textDir(seg)}
                            className={cn("rounded px-1", i === path.length - 1 ? "font-semibold text-text" : "text-muted hover:text-text")}>{seg}</button>
                  </span>
                ))}
              </nav>
              <div className="flex shrink-0 items-center gap-3">
                <div className="flex rounded-md border border-edge p-0.5 text-[12.5px]" title="How documents are grouped on the map">
                  {(["folder", "meaning"] as const).map((g) => (
                    <button key={g} type="button" onClick={() => { setGroupBy(g); setPath([]); setSelected(null); }} aria-pressed={by === g}
                            className={cn("rounded px-2 py-0.5", by === g ? "bg-panel-2 text-text" : "text-muted hover:text-text")}>
                      {g === "folder" ? "Folders" : "Subjects"}
                    </button>
                  ))}
                </div>
                <span className="flex items-center gap-1.5 text-[12.5px] text-muted">
                  <span className={cn("h-1.5 w-1.5 rounded-full", busy ? "bg-accent" : "bg-ok")} />{busy ? "searching" : "ready"}
                </span>
              </div>
            </CardHeader>
            <div className="relative min-h-0 flex-1">
              <KnowledgeAtlas items={items} matchIds={matchIds} searching={searching} selected={selected} levelKey={`${by}:${path.join("/")}`}
                              onOpen={(label) => { setPath([...path, label]); setSelected(null); }} onSelect={setSelected}
                              className="absolute inset-0" />
              {selectedDoc && <DocCard d={selectedDoc} path={keyPath(selectedDoc)} busy={chatBusy} onClose={() => setSelected(null)}
                onAsk={() => { void mainChat.ask(askAbout(selectedDoc)); router.push("/"); }} />}
            </div>
            <p className="shrink-0 border-t border-edge px-4 py-2.5 text-[12.5px] leading-relaxed text-muted">
              {items.some((i) => i.kind === "group")
                ? `Each dot is a document, linked to the ones most like it. Each cluster is a ${by === "folder" ? "folder" : "subject"}; clusters close together cover similar material. Click a cluster to open it.`
                : "Each dot is a document, linked to the ones most like it, in Hebrew or English. Click a dot to see what it is."}
            </p>
          </Card>

          <Card className="shrink-0">
            <div className="flex items-stretch gap-1.5 p-2">
              <div className="hidden w-40 shrink-0 flex-col justify-center border-e border-edge px-2.5 min-[1500px]:flex" title="the language model The Watcher reasons with">
                <div className="text-[12px] text-muted">Reasons with</div>
                <div className="wrap-break-word font-mono text-[11.5px] text-text/85">{(map?.llm ?? status?.llm ?? "…").replace(/^[a-z_]+:/, "")}</div>
              </div>
              {PIPELINE.map((p, i) => {
                const on = activeStep === p.step;
                const done = activeStep && PIPELINE.findIndex((x) => x.step === activeStep) > i;
                return (
                  <div key={p.step} className="flex min-w-0 flex-1 items-stretch gap-2" title={p.hint}>
                    <div className={cn("min-w-0 flex-1 rounded px-2.5 py-1.5 transition-colors duration-300",
                      on ? "bg-accent/10" : done ? "bg-panel-2" : "")}>
                      <div className={cn("wrap-break-word text-[13px] font-medium", on ? "text-accent" : "text-text/85")}>
                        <span className="me-1.5 text-muted tabular-nums">{i + 1}</span>{p.label}
                      </div>
                      <div className={cn("wrap-break-word text-[12px] text-muted", !on && "max-[1499px]:hidden")}>{on && last ? last.detail : p.short}</div>
                    </div>
                    {i < PIPELINE.length - 1 && <ChevronRight size={13} className="hidden shrink-0 self-center text-edge-2 min-[1500px]:block rtl:rotate-180" />}
                  </div>
                );
              })}
            </div>
          </Card>
        </div>

        {/* ----------------------------------------------- senses + abilities */}
        <div className="flex min-h-0 flex-col gap-4 overflow-y-auto">
          {usage && <VitalSigns u={usage} />}

          <Card className="flex shrink-0 flex-col">
            <CardHeader>
              <CardTitle><Radar size={15} className="text-muted" />Senses</CardTitle>
              <span className="text-[12px] text-muted">
                {integ ? `${integ.integrations.filter((i) => i.enabled).length} of ${integ.integrations.length} active · read-only` : "read-only"}
              </span>
            </CardHeader>
            <CardContent className="py-1">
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
            <CardContent className="py-1">
              {/* one line per system; the tool names (developer detail) open on demand */}
              {toolGroups.map((g) => (
              <details key={g.title} className={cn("group border-b border-edge/70 last:border-0", g.off && "opacity-50")}>
                <summary className="flex cursor-pointer list-none items-center gap-2 py-2 text-[13.5px] [&::-webkit-details-marker]:hidden">
                  <ChevronDown size={14} className="shrink-0 text-muted transition-transform -rotate-90 group-open:rotate-0 rtl:rotate-90 rtl:group-open:rotate-0" />
                  <span className="min-w-0 flex-1 wrap-break-word">{toolGroups.length > 1 ? g.title : "All tools"}{g.off ? " · off" : ""}</span>
                  {usage && g.tools.some((t) => usage.tools[t.name]) && (
                    <span className="text-[12px] text-muted">used {g.tools.reduce((n, t) => n + (usage.tools[t.name] ?? 0), 0)}×</span>
                  )}
                  <span className="w-14 text-end text-[12px] tabular-nums text-muted">{g.tools.length} tool{g.tools.length === 1 ? "" : "s"}</span>
                </summary>
                <div className="flex flex-wrap gap-1.5 pb-2.5 ps-6">
                {g.tools.map((t) => (
                  <span key={t.name} title={`${t.description}${usage ? `\n\nUsed ${usage.tools[t.name] ?? 0}× in the last ${usage.days} days` : ""}`}
                        className={cn("cursor-help rounded border px-2 py-0.5 font-mono text-[11.5px] transition-colors",
                          usedTools.has(t.name) ? "border-accent/70 text-accent" : "border-edge text-text/75 hover:text-text")}>
                    {t.name}
                    {usage?.tools[t.name] ? <span className="ms-1.5 text-muted">×{usage.tools[t.name]}</span> : null}
                  </span>
                ))}
                </div>
              </details>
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
    <div className="flex items-center gap-3 border-b border-edge/70 py-2.5 last:border-0" title={c.status || "no scheduled job; read on demand"}>
      <Dot state={connState(c)} />
      <Icon size={13} className="shrink-0 text-muted" />
      <div className="min-w-0 flex-1">
        <div className="wrap-break-word text-[14px]">{c.name}</div>
        <div className="wrap-break-word text-[12.5px] text-muted">{c.host}</div>
      </div>
      <span className="shrink-0 font-mono text-[11.5px] text-muted">{c.last_run ? <Ago iso={c.last_run} /> : "on demand"}</span>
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
    <div className={cn("border-b border-edge/70 py-2.5 last:border-0", !it.enabled && "opacity-60")}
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
          {!it.enabled ? "off" : one?.last_run ? <Ago iso={one.last_run} /> : `${it.tools.length} tool${it.tools.length === 1 ? "" : "s"}`}
        </span>
      </div>
      {sites.length > 1 && (
        <div className="mt-2 space-y-1 border-t border-edge/70 pt-2 ps-[1.9rem]">
          {sites.map((c) => (
            <div key={c.name} className="flex items-center gap-2 text-[12.5px]" title={c.status || ""}>
              <Dot state={connState(c)} />
              <span className="min-w-0 flex-1 wrap-break-word"><b className="font-semibold">{c.name.replace(/^APIC /, "")}</b> <span className="font-mono text-muted">{c.host}</span></span>
              <span className="font-mono text-muted">{c.last_run ? <Ago iso={c.last_run} /> : "on demand"}</span>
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
      <CardHeader>
        <CardTitle><Activity size={15} className="text-muted" />Usage</CardTitle>
        <span className="text-[12px] text-muted">last {u.days} days</span>
      </CardHeader>
      <div className="grid grid-cols-2 gap-x-4 gap-y-2.5 px-4 pt-3">
        <Vital label="Questions" value={u.questions} sub={`${u.users} ${u.users === 1 ? "person" : "people"}`} />
        <Vital label="Median answer" value={fmtSecs(u.latency_s.median)} sub={`p90 ${fmtSecs(u.latency_s.p90)}`} />
        <Vital label="Satisfaction" value={sat === null ? "–" : `${Math.round(sat * 100)}%`}
               sub={u.feedback.up + u.feedback.down ? `${u.feedback.up} up · ${u.feedback.down} down` : "no ratings yet"} tone={sat !== null && sat < 0.6 ? "warn" : undefined} />
        <Vital label="Failed" value={`${Math.round(u.failure_rate * 100)}%`} sub={`${u.failed} of ${u.questions}`} tone={u.failure_rate > 0.1 ? "crit" : undefined} />
      </div>
      <div className="px-4 pb-3 pt-2">
        <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="h-8 w-full" aria-label={`questions per day, last ${u.days} days`}>
          {days.map((d, i) => {
            const h = d.questions === 0 ? 1 : Math.max(2, (d.questions / max) * (H - 4));
            return (
              <g key={d.day}>
                <title>{`${d.day}: ${d.questions} question${d.questions === 1 ? "" : "s"}${d.failed ? `, ${d.failed} failed` : ""}`}</title>
                <rect x={i * bw + bw * 0.15} y={H - h} width={Math.max(1, bw * 0.7)} height={h} rx={1} fill={d.questions ? "var(--color-accent)" : "var(--color-edge-2)"} opacity={0.8} />
                <rect x={i * bw} y={0} width={bw} height={H} fill="transparent" />
              </g>
            );
          })}
        </svg>
        <div className="text-[11.5px] text-muted">questions per day</div>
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
    <div className={cn("min-w-0 px-3 py-2", title && "cursor-help")} title={title}>
      <div className="wrap-break-word text-[12px] text-muted">{label}</div>
      <div className="text-[19px] font-semibold leading-7 tabular-nums text-text">{value}</div>
    </div>
  );
}

/** The document picked on the map: what it is and where it came from. */
const askAbout = (d: BrainDoc) => (textDir(d.title) === "rtl"
  ? `מה למדת מהקובץ "${d.title}"?` : `What did you learn from the file "${d.title}"?`);

function DocCard({ d, path, busy, onAsk, onClose }: { d: BrainDoc; path: string[]; busy: boolean; onAsk: () => void; onClose: () => void }) {
  return (
    <div className="absolute inset-x-3 bottom-3 z-10 flex items-start gap-3 rounded-md border border-edge-2 bg-panel-2/95 px-3.5 py-2.5 shadow-lg shadow-black/30 sm:inset-x-auto sm:start-3 sm:max-w-[min(520px,calc(100%-1.5rem))]">
      <FileText size={16} className="mt-0.5 shrink-0 text-muted" />
      <div className="min-w-0 flex-1">
        <div className="wrap-break-word text-[14px] font-semibold" dir={textDir(d.title)}>{d.title}</div>
        <div className="wrap-break-word text-[12.5px] text-muted">
          {[d.source, path.join(" / ")].filter(Boolean).join(" · ")}
        </div>
        <div className="mt-0.5 text-[12.5px] text-muted">
          {d.doc_type.toUpperCase()} · {d.chunks} passage{d.chunks === 1 ? "" : "s"}{d.language ? ` · ${d.language}` : ""}{d.indexed_at ? <> · learned <Ago iso={d.indexed_at} /></> : ""}
        </div>
        {d.error && <p className="mt-1 wrap-break-word font-mono text-[11px] text-crit">{d.error}</p>}
        <Button variant="outline" size="sm" className="mt-2" disabled={busy} onClick={onAsk}
                title={busy ? "The Watcher is still answering your last question" : "Opens the chat with this question"}>
          <MessageSquare size={12} />Ask about this file
        </Button>
      </div>
      <button type="button" onClick={onClose} className="text-muted hover:text-text" aria-label="Close"><X size={15} /></button>
    </div>
  );
}
