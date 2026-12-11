"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { BookOpen, CalendarClock, ClipboardList, Inbox, Laptop, LogOut, ShieldCheck } from "lucide-react";
import { api, getToken, setToken, subscribeLive, type Alert, type BrainStatus, type Suggestion, type TraceEvent, type User } from "@/lib/api";
import { CriticalEnvPanel } from "@/components/CriticalEnvPanel";
import { MambaCoreOrb } from "@/components/MambaCoreOrb";
import { SuggestionsPanel } from "@/components/SuggestionsPanel";
import { CommandChatDock, type ChatDockHandle } from "@/components/CommandChatDock";
import { MemoryReviewModal } from "@/components/MemoryReviewModal";
import { ConnectPcDialog, KnowledgeBaseDrawer, WatcherScheduleDrawer } from "@/components/Drawers";
import { TasksDrawer } from "@/components/TasksDrawer";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";

type Drawer = null | "kb" | "memory" | "watchers" | "connect" | "tasks";

export default function MissionControl() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [sugs, setSugs] = useState<Suggestion[]>([]);
  const [lastRun, setLastRun] = useState<{ finished_at: string | null; status: string } | null>(null);
  const [brain, setBrain] = useState<BrainStatus | null>(null);
  const [trace, setTrace] = useState<TraceEvent[]>([]);
  const [thinking, setThinking] = useState(false);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [clock, setClock] = useState("");
  const dock = useRef<ChatDockHandle>(null);

  const refresh = useCallback(async () => {
    const [a, s, b] = await Promise.allSettled([api.alerts(), api.suggestions(), api.brain()]);
    if (a.status === "fulfilled") { setAlerts(a.value.alerts); setCounts(a.value.counts); }
    if (s.status === "fulfilled") { setSugs(s.value.suggestions); setLastRun(s.value.last_run); }
    if (b.status === "fulfilled") setBrain(b.value);
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => router.replace("/login"));
    void refresh();
    const poll = setInterval(refresh, 30_000);
    let pending: ReturnType<typeof setTimeout> | null = null;
    const unsub = subscribeLive((ev) => {
      if (ev.kind === "brain.trace") setTrace((t) => [...t.slice(-30), ev.data as unknown as TraceEvent]);
      if (!pending) pending = setTimeout(() => { pending = null; void refresh(); }, 800);  // coalesce bursts
    });
    const tick = setInterval(() => setClock(new Date().toLocaleTimeString()), 1000);
    return () => { clearInterval(poll); clearInterval(tick); unsub(); };
  }, [refresh, router]);

  async function onSuggestion(id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) {
    const r = await api.suggestionAction(id, action, assignee);
    if (action === "investigate" && r.prompt) dock.current?.ask(r.prompt);
    void refresh();
  }

  const isAdmin = user?.role === "admin";

  return (
    <main className="grid-bg flex h-screen flex-col gap-3 overflow-hidden p-3">
      <header className="flex items-center gap-3 rounded-xl border border-edge bg-panel/80 px-4 py-2">
        <div className="h-3 w-3 rounded-full bg-accent shadow-[0_0_12px_var(--color-accent)]" />
        <h1 className="text-sm font-semibold tracking-[0.35em] text-accent">MAMBA · MISSION CONTROL</h1>
        <Badge className="ml-2"><ShieldCheck size={10} className="mr-1" />read-only</Badge>
        {brain?.demo_mode && <Badge severity="warning">demo mode</Badge>}
        <nav className="ml-auto flex items-center gap-1">
          <Button variant="ghost" size="sm" onClick={() => setDrawer("tasks")}><ClipboardList size={13} />Tasks</Button>
          <Button variant="ghost" size="sm" onClick={() => setDrawer("kb")}><BookOpen size={13} />Knowledge Base</Button>
          <Button variant="ghost" size="sm" onClick={() => setDrawer("memory")}>
            <Inbox size={13} />Memory Approvals{brain?.pending_memory ? <Badge severity="major" className="ml-1">{brain.pending_memory}</Badge> : null}
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setDrawer("watchers")}><CalendarClock size={13} />Watchers</Button>
          <Button variant="ghost" size="sm" onClick={() => setDrawer("connect")}><Laptop size={13} />Connect PC</Button>
        </nav>
        <span className="font-mono text-xs text-muted">{clock}</span>
        <span className="text-xs text-text">{user?.display_name} <span className="text-muted">({user?.role})</span></span>
        <Button variant="ghost" size="icon" title="Sign out" onClick={async () => { await api.logout().catch(() => {}); setToken(null); router.replace("/login"); }}>
          <LogOut size={14} />
        </Button>
      </header>

      <section className="grid min-h-0 flex-1 grid-cols-[minmax(300px,1fr)_minmax(420px,1.4fr)_minmax(300px,1fr)] gap-3">
        <CriticalEnvPanel alerts={alerts} counts={counts} />
        <div className="flex min-h-0 flex-col rounded-xl border border-edge bg-panel/60 p-3">
          <MambaCoreOrb status={brain} trace={trace} thinking={thinking} />
        </div>
        <SuggestionsPanel items={sugs} lastRun={lastRun} onAction={onSuggestion} />
      </section>

      {/* trace arrives via the live feed (Redis pub/sub), so every open console sees the same reasoning */}
      <CommandChatDock ref={dock} onTrace={() => {}} onThinking={setThinking} />

      <KnowledgeBaseDrawer open={drawer === "kb"} onOpenChange={(b) => setDrawer(b ? "kb" : null)} />
      <MemoryReviewModal open={drawer === "memory"} onOpenChange={(b) => setDrawer(b ? "memory" : null)} isAdmin={isAdmin} />
      <WatcherScheduleDrawer open={drawer === "watchers"} onOpenChange={(b) => setDrawer(b ? "watchers" : null)} isAdmin={isAdmin} />
      <TasksDrawer open={drawer === "tasks"} onOpenChange={(b) => setDrawer(b ? "tasks" : null)} />
      <ConnectPcDialog open={drawer === "connect"} onOpenChange={(b) => setDrawer(b ? "connect" : null)} />
    </main>
  );
}
