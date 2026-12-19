"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { api, ApiError, getToken, subscribeLive, type Totals, type Alert, type BrainStatus, type Incident, type MaintenanceRow, type SourceReadRow, type Suggestion, type TraceEvent, type User } from "@/lib/api";
import { toastError } from "@/lib/toast";
import { CriticalEnvPanel } from "@/components/CriticalEnvPanel";
import { MambaCoreOrb } from "@/components/MambaCoreOrb";
import { SuggestionsPanel } from "@/components/SuggestionsPanel";
import { CommandChatDock, type ChatDockHandle } from "@/components/CommandChatDock";
import { MemoryReviewModal } from "@/components/MemoryReviewModal";
import { ConnectPcDialog, KnowledgeBaseDrawer, WatcherScheduleDrawer } from "@/components/Drawers";
import { TasksDrawer } from "@/components/TasksDrawer";
import { ChangeReviewDrawer } from "@/components/ChangeReviewDrawer";
import { AppHeader, type DrawerKey } from "@/components/AppHeader";
import { FEED_LOADING, type Feed } from "@/components/ui/feed";

type Drawer = null | DrawerKey;

export default function MissionControl() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [sugs, setSugs] = useState<Suggestion[]>([]);
  const [alertTotals, setAlertTotals] = useState<Totals>({ total: 0 });
  const [sources, setSources] = useState<SourceReadRow[]>([]);
  const [maintenance, setMaintenance] = useState<MaintenanceRow[]>([]);
  const [sugTotals, setSugTotals] = useState<Totals>({ total: 0 });
  const [sugCats, setSugCats] = useState<Record<string, number>>({});
  const [lastRun, setLastRun] = useState<{ finished_at: string | null; status: string } | null>(null);
  const [brain, setBrain] = useState<BrainStatus | null>(null);
  const [alertFeed, setAlertFeed] = useState<Feed>(FEED_LOADING);
  const [sugFeed, setSugFeed] = useState<Feed>(FEED_LOADING);
  const [trace, setTrace] = useState<TraceEvent[]>([]);
  const [thinking, setThinking] = useState(false);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [chatOpen, setChatOpen] = useState(false);
  const [beat, setBeat] = useState(0);            // bumps on every live event: drives the globe
  const [lastEvent, setLastEvent] = useState<number | null>(null);
  const [flare, setFlare] = useState(0);
  const [noticed, setNoticed] = useState<{ count: number; at: number } | null>(null);
  const dock = useRef<ChatDockHandle>(null);

  // One refresh in flight at a time: a burst of live events or a slow backend queues one more pass instead of
  // piling up requests. A panel whose read fails keeps its last data rather than going blank.
  const inFlight = useRef(false);
  const again = useRef(false);
  const refresh = useCallback(async () => {
    if (inFlight.current) { again.current = true; return; }
    inFlight.current = true;
    try {
      do {
        again.current = false;
        const [a, s, b, i] = await Promise.allSettled([api.alerts(), api.suggestions(), api.brain(), api.incidents()]);
        if (a.status === "fulfilled") {
          setAlerts(a.value.alerts); setCounts(a.value.counts);
          setAlertTotals({ total: a.value.total ?? a.value.alerts.length, bySev: a.value.by_severity });
          setSources(a.value.sources ?? []); setMaintenance(a.value.maintenance ?? []);
          setAlertFeed({ state: "ok", okAt: Date.now() });
        } else setAlertFeed((f) => ({ ...f, state: "error" }));
        if (s.status === "fulfilled") {
          setSugs(s.value.suggestions); setLastRun(s.value.last_run); setSugCats(s.value.by_category ?? {});
          setSugTotals({ total: s.value.total ?? s.value.suggestions.length, bySev: s.value.by_severity });
          setSugFeed({ state: "ok", okAt: Date.now() });
        } else setSugFeed((f) => ({ ...f, state: "error" }));
        if (b.status === "fulfilled") setBrain(b.value);
        if (i.status === "fulfilled") setIncidents(Array.isArray(i.value) ? i.value : []);
        else if (i.reason instanceof ApiError && i.reason.status === 404) setIncidents([]);  // older backend
      } while (again.current);
    } finally {
      inFlight.current = false;
    }
  }, []);

  // a finding in a job run links to its alert or suggestion: close the drawer and show it on the dashboard
  useEffect(() => {
    const onFocus = (e: Event) => {
      const { kind, id } = (e as CustomEvent<{ kind: string; id: number }>).detail;
      setDrawer(null);
      setTimeout(() => {
        const el = document.getElementById(`${kind === "alert" ? "alert" : "sug"}-${id}`);
        if (!el) return;
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.classList.remove("focus-flash"); void el.offsetWidth; el.classList.add("focus-flash");
      }, 250);
    };
    window.addEventListener("mamba:focus", onFocus);
    return () => window.removeEventListener("mamba:focus", onFocus);
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => router.replace("/login"));
    void refresh();
    const poll = setInterval(refresh, 30_000);
    let pending: ReturnType<typeof setTimeout> | null = null;
    const unsub = subscribeLive((ev) => {
      setBeat((b) => b + 1); setLastEvent(Date.now());
      if (ev.kind === "insight.new") {
        setFlare((f) => f + 1);
        setNoticed({ count: Number((ev.data as { count?: number }).count) || 1, at: Date.now() });
      }
      if (ev.kind === "brain.trace") {
        // a step of someone's answer: it changes no panel, so it must not reload the whole dashboard
        // (an answer sends dozens of these; each one used to re-read alerts, incidents and suggestions)
        setTrace((t) => [...t.slice(-30), ev.data as unknown as TraceEvent]);
        return;
      }
      if (!pending) pending = setTimeout(() => { pending = null; void refresh(); }, 800);  // coalesce bursts
    });
    // another page (the Brain) can link here with ?open=<drawer>
    const want = new URLSearchParams(window.location.search).get("open");
    if (want && ["kb", "memory", "watchers", "connect", "tasks", "changes"].includes(want)) {
      setDrawer(want as DrawerKey);
      window.history.replaceState(null, "", "/");
    }
    return () => { clearInterval(poll); unsub(); };
  }, [refresh, router]);

  async function onSuggestion(id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) {
    try {
      const r = await api.suggestionAction(id, action, assignee);
      if (action === "investigate" && r.prompt) dock.current?.ask(r.prompt);
    } catch (e) {
      toastError(action === "dismiss" ? "Could not dismiss" : action === "assign" ? "Could not assign" : "Could not start the investigation")(e);
    }
    void refresh();
  }

  function onInvestigate(a: Alert) {
    const src = a.source === "aci" ? "APIC" : a.source === "avi" ? "Avi" : a.source === "grafana" ? "Grafana" : a.source;
    const lines = [
      `Investigate this ${a.severity} alert from ${src} and tell me what is wrong and what to check next:`,
      `"${a.title}"`,
      a.detail && a.detail !== a.title ? a.detail : "",
      a.object_dn ? `Object: ${a.object_dn}` : "",
    ].filter(Boolean);
    dock.current?.ask(lines.join("\n"));
  }

  const isAdmin = user?.role === "admin";

  return (
    <main className="grid-bg flex h-dvh flex-col overflow-hidden max-lg:h-auto max-lg:min-h-dvh max-lg:overflow-visible">
      <AppHeader page="control" user={user} status={brain} onOpen={(d) => setDrawer(d)} />

      <section className="grid min-h-0 flex-1 gap-4 p-4 lg:grid-cols-[minmax(300px,1fr)_minmax(420px,1.45fr)_minmax(300px,1fr)] max-lg:[&>*]:min-h-[70vh]">
        <CriticalEnvPanel alerts={alerts} counts={counts} incidents={incidents} totals={alertTotals} feed={alertFeed}
                          sources={sources} maintenance={maintenance} me={user?.display_name || user?.username || ""}
                          onChanged={() => void refresh()} onInvestigate={onInvestigate} />
        {/* the chat bar is pinned at the bottom; only the area above it scrolls on small screens */}
        <div className="flex min-h-0 min-w-0 flex-col gap-4">
          <div className={chatOpen ? "flex shrink-0 flex-col" : "flex min-h-0 flex-1 flex-col overflow-y-auto"}>
            <MambaCoreOrb status={brain} trace={trace} thinking={thinking} beat={beat} lastEvent={lastEvent} compact={chatOpen}
                          critical={alertFeed.state === "ok" ? alerts.filter((a) => a.severity === "critical" && !a.ack && !a.maintenance).length
                                    : alertFeed.state === "loading" ? "loading" : "unknown"} flare={flare} noticed={noticed} />
          </div>
          {/* trace arrives via the live feed (Redis pub/sub), so every open console sees the same reasoning */}
          <CommandChatDock ref={dock} onTrace={() => {}} onThinking={setThinking} onOpenChange={setChatOpen} alerts={alerts} suggestions={sugs} />
        </div>
        <SuggestionsPanel items={sugs} lastRun={lastRun} onAction={onSuggestion} totals={sugTotals} feed={sugFeed} byCategory={sugCats} />
      </section>

      <KnowledgeBaseDrawer open={drawer === "kb"} onOpenChange={(b) => setDrawer(b ? "kb" : null)} isAdmin={isAdmin} />
      <MemoryReviewModal open={drawer === "memory"} onOpenChange={(b) => setDrawer(b ? "memory" : null)} isAdmin={isAdmin} />
      <WatcherScheduleDrawer open={drawer === "watchers"} onOpenChange={(b) => setDrawer(b ? "watchers" : null)} isAdmin={isAdmin} />
      <ChangeReviewDrawer open={drawer === "changes"} onOpenChange={(b) => setDrawer(b ? "changes" : null)} />
      <TasksDrawer open={drawer === "tasks"} onOpenChange={(b) => setDrawer(b ? "tasks" : null)} />
      <ConnectPcDialog open={drawer === "connect"} onOpenChange={(b) => setDrawer(b ? "connect" : null)} />
    </main>
  );
}
