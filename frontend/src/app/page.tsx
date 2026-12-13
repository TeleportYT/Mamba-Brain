"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Brain as BrainIcon, BookOpen, CalendarClock, ClipboardList, GitPullRequestArrow, Inbox, Laptop, LogOut, ShieldCheck } from "lucide-react";
import { api, getToken, setToken, subscribeLive, type Alert, type BrainStatus, type Incident, type Suggestion, type TraceEvent, type User } from "@/lib/api";
import { CriticalEnvPanel } from "@/components/CriticalEnvPanel";
import { MambaCoreOrb } from "@/components/MambaCoreOrb";
import { SuggestionsPanel } from "@/components/SuggestionsPanel";
import { CommandChatDock, type ChatDockHandle } from "@/components/CommandChatDock";
import { MemoryReviewModal } from "@/components/MemoryReviewModal";
import { ConnectPcDialog, KnowledgeBaseDrawer, WatcherScheduleDrawer } from "@/components/Drawers";
import { TasksDrawer } from "@/components/TasksDrawer";
import { ChangeReviewDrawer } from "@/components/ChangeReviewDrawer";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

type Drawer = null | "kb" | "memory" | "watchers" | "connect" | "tasks" | "changes";

export default function MissionControl() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [sugs, setSugs] = useState<Suggestion[]>([]);
  const [lastRun, setLastRun] = useState<{ finished_at: string | null; status: string } | null>(null);
  const [brain, setBrain] = useState<BrainStatus | null>(null);
  const [trace, setTrace] = useState<TraceEvent[]>([]);
  const [thinking, setThinking] = useState(false);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [clock, setClock] = useState("");
  const [beat, setBeat] = useState(0);            // bumps on every live event: drives the globe
  const [lastEvent, setLastEvent] = useState<number | null>(null);
  const [flare, setFlare] = useState(0);
  const [noticed, setNoticed] = useState<{ count: number; at: number } | null>(null);
  const dock = useRef<ChatDockHandle>(null);

  const refresh = useCallback(async () => {
    const [a, s, b, i] = await Promise.allSettled([api.alerts(), api.suggestions(), api.brain(), api.incidents()]);
    if (a.status === "fulfilled") { setAlerts(a.value.alerts); setCounts(a.value.counts); }
    if (s.status === "fulfilled") { setSugs(s.value.suggestions); setLastRun(s.value.last_run); }
    if (b.status === "fulfilled") setBrain(b.value);
    // older backends have no /api/incidents: the panel then shows a plain list
    setIncidents(i.status === "fulfilled" && Array.isArray(i.value) ? i.value : []);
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
      if (ev.kind === "brain.trace") setTrace((t) => [...t.slice(-30), ev.data as unknown as TraceEvent]);
      if (!pending) pending = setTimeout(() => { pending = null; void refresh(); }, 800);  // coalesce bursts
    });
    const tick = setInterval(() => setClock(new Date().toLocaleTimeString([], { hour12: false })), 1000);
    return () => { clearInterval(poll); clearInterval(tick); unsub(); };
  }, [refresh, router]);

  async function onSuggestion(id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) {
    const r = await api.suggestionAction(id, action, assignee);
    if (action === "investigate" && r.prompt) dock.current?.ask(r.prompt);
    void refresh();
  }

  const isAdmin = user?.role === "admin";

  return (
    <main className="grid-bg flex h-dvh flex-col gap-2.5 overflow-hidden p-2.5 max-lg:h-auto max-lg:min-h-dvh max-lg:overflow-visible">
      <header className="flex h-12 shrink-0 items-center gap-3 rounded-xl border border-edge bg-panel/85 px-3.5">
        <div className="h-2.5 w-2.5 shrink-0 rounded-full bg-accent shadow-[0_0_10px_var(--color-accent)]" />
        <h1 className="truncate text-[13px] font-semibold tracking-[0.28em] text-accent">
          THE WATCHER<span className="text-muted"> · </span><span className="text-text/80">MAMBA · L3</span>
        </h1>
        <div className="flex shrink-0 items-center gap-1.5">
          <Badge><ShieldCheck size={10} className="mr-1" />read-only</Badge>
          {brain?.demo_mode && <Badge severity="warning">demo</Badge>}
        </div>
        <nav className="ml-auto flex shrink-0 items-center gap-0.5">
          <NavButton icon={BrainIcon} label="Brain" onClick={() => router.push("/brain")} />
          <NavButton icon={ClipboardList} label="Tasks" onClick={() => setDrawer("tasks")} />
          <NavButton icon={GitPullRequestArrow} label="Changes" onClick={() => setDrawer("changes")} />
          <NavButton icon={BookOpen} label="Knowledge" onClick={() => setDrawer("kb")} />
          <NavButton icon={Inbox} label="Memory" count={brain?.pending_memory} onClick={() => setDrawer("memory")} />
          <NavButton icon={CalendarClock} label="Jobs" onClick={() => setDrawer("watchers")} />
          <NavButton icon={Laptop} label="Connect PC" onClick={() => setDrawer("connect")} />
        </nav>
        <div className="h-6 w-px shrink-0 bg-edge" />
        <span className="w-[72px] shrink-0 text-end font-mono text-xs tabular-nums text-muted" suppressHydrationWarning>{clock}</span>
        <span className="hidden max-w-40 truncate text-xs text-text lg:inline" title={`${user?.display_name ?? ""} (${user?.role ?? ""})`}>
          {user?.display_name} <span className="text-muted">· {user?.role}</span>
        </span>
        <Button variant="ghost" size="icon" title="Sign out" onClick={async () => { await api.logout().catch(() => {}); setToken(null); router.replace("/login"); }}>
          <LogOut size={14} />
        </Button>
      </header>

      <section className="grid min-h-0 flex-1 gap-2.5 lg:grid-cols-[minmax(280px,1fr)_minmax(360px,1.2fr)_minmax(280px,1fr)] max-lg:[&>*]:h-[70vh]">
        <CriticalEnvPanel alerts={alerts} counts={counts} incidents={incidents} />
        <MambaCoreOrb status={brain} trace={trace} thinking={thinking} beat={beat} lastEvent={lastEvent}
                      critical={alerts.filter((a) => a.severity === "critical").length} flare={flare} noticed={noticed} />
        <SuggestionsPanel items={sugs} lastRun={lastRun} onAction={onSuggestion} />
      </section>

      {/* trace arrives via the live feed (Redis pub/sub), so every open console sees the same reasoning */}
      <CommandChatDock ref={dock} onTrace={() => {}} onThinking={setThinking} alerts={alerts} suggestions={sugs} />

      <KnowledgeBaseDrawer open={drawer === "kb"} onOpenChange={(b) => setDrawer(b ? "kb" : null)} isAdmin={isAdmin} />
      <MemoryReviewModal open={drawer === "memory"} onOpenChange={(b) => setDrawer(b ? "memory" : null)} isAdmin={isAdmin} />
      <WatcherScheduleDrawer open={drawer === "watchers"} onOpenChange={(b) => setDrawer(b ? "watchers" : null)} isAdmin={isAdmin} />
      <ChangeReviewDrawer open={drawer === "changes"} onOpenChange={(b) => setDrawer(b ? "changes" : null)} />
      <TasksDrawer open={drawer === "tasks"} onOpenChange={(b) => setDrawer(b ? "tasks" : null)} />
      <ConnectPcDialog open={drawer === "connect"} onOpenChange={(b) => setDrawer(b ? "connect" : null)} />
    </main>
  );
}

function NavButton({ icon: Icon, label, count, onClick }: { icon: typeof BookOpen; label: string; count?: number; onClick: () => void }) {
  return (
    <Button variant="ghost" size="sm" onClick={onClick} title={label} aria-label={label} className="relative">
      <Icon size={14} />
      <span className="hidden xl:inline">{label}</span>
      {count ? (
        <span className="absolute -top-0.5 -end-0.5 min-w-4 rounded-full bg-major px-1 text-center font-mono text-[9px] leading-4 text-black xl:static xl:ms-0.5">{count}</span>
      ) : null}
    </Button>
  );
}
