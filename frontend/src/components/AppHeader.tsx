"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  BookOpen, Brain as BrainIcon, CalendarClock, ClipboardList, Clock3, GitPullRequestArrow, Inbox, Laptop, LayoutDashboard, LogOut, Radio, User as UserIcon,
} from "lucide-react";
import { api, setToken, type BrainStatus, type User } from "@/lib/api";
import { cn } from "@/lib/utils";

export type DrawerKey = "kb" | "memory" | "watchers" | "connect" | "tasks" | "changes";

const NAV: { key: DrawerKey; icon: typeof BookOpen; label: string }[] = [
  { key: "tasks", icon: ClipboardList, label: "Tasks" },
  { key: "changes", icon: GitPullRequestArrow, label: "Changes" },
  { key: "kb", icon: BookOpen, label: "Knowledge" },
  { key: "memory", icon: Inbox, label: "Memory" },
  { key: "watchers", icon: CalendarClock, label: "Jobs" },
  { key: "connect", icon: Laptop, label: "Connect PC" },
];

/**
 * One header for every page: who we are, where to go, and three facts at a glance
 * (local time, who is signed in, whether the systems The Watcher reads are answering).
 * On a page without the drawers, a drawer button goes to Mission Control and opens it there.
 */
export function AppHeader({ page, user, status, onOpen }: {
  page: "control" | "brain";
  user: User | null;
  status: BrainStatus | null;
  onOpen?: (d: DrawerKey) => void;
}) {
  const router = useRouter();
  const [clock, setClock] = useState("");
  useEffect(() => {
    const tick = () => setClock(new Date().toLocaleTimeString([], { hour12: false }));
    tick();
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, []);

  // a source is "failing" when its scheduled job last ended in an error
  const failing = (status?.jobs ?? []).filter((j) => j.enabled && j.last_status?.startsWith("error"));
  const open = (d: DrawerKey) => (onOpen ? onOpen(d) : router.push(`/?open=${d}`));

  return (
    <header className="flex h-14 shrink-0 items-center gap-3 border-b border-edge bg-panel/80 px-4 backdrop-blur">
      <Link href="/" className="flex shrink-0 items-center gap-2.5">
        <span className="h-2.5 w-2.5 rounded-full bg-ok shadow-[0_0_10px_var(--color-ok)]" />
        <span className="text-[15px] font-bold tracking-[0.06em] text-text">THE WATCHER</span>
        <span className="text-muted">•</span>
        <span className="hidden text-[15px] font-bold tracking-[0.06em] text-text sm:inline">MAMBA L3</span>
      </Link>
      <div className="hidden shrink-0 items-center gap-1.5 md:flex">
        <Pill>READ-ONLY</Pill>
        {status?.demo_mode && <Pill>DEMO</Pill>}
      </div>

      <nav className="mx-auto flex shrink-0 items-center rounded-xl border border-edge-2/70 bg-panel-2/50 p-1">
        {page === "control"
          ? <NavItem icon={BrainIcon} label="Brain" onClick={() => router.push("/brain")} />
          : <NavItem icon={LayoutDashboard} label="Mission Control" onClick={() => router.push("/")} />}
        {NAV.map((n) => (
          <NavItem key={n.key} icon={n.icon} label={n.label} onClick={() => open(n.key)}
                   count={n.key === "memory" ? status?.pending_memory : undefined} />
        ))}
      </nav>

      <div className="flex shrink-0 items-center gap-3 text-[13px] text-text/85">
        <span className="hidden items-center gap-1.5 font-mono tabular-nums md:flex" suppressHydrationWarning>
          <Clock3 size={14} className="text-muted" />{clock}
        </span>
        <Sep />
        <span className="flex max-w-44 items-center gap-1.5 truncate" title={user ? `${user.display_name} (${user.role})` : ""}>
          <UserIcon size={14} className="shrink-0 text-muted" />
          <span className="hidden truncate min-[1700px]:inline">{user?.display_name ?? "…"} <span className="text-muted">({user?.role ?? "…"})</span></span>
        </span>
        <Sep />
        <span className={cn("flex items-center gap-1.5", failing.length && "text-crit")}
              title={failing.length ? failing.map((j) => `${j.description}: ${j.last_status}`).join("\n") : "every scheduled read answered on its last run"}>
          <Radio size={14} className={failing.length ? "" : "text-muted"} />
          <span className="hidden min-[1800px]:inline">{status ? (failing.length ? `${failing.length} source${failing.length > 1 ? "s" : ""} failing` : "Sources connected") : "…"}</span>
        </span>
        <Sep />
        <button className="flex items-center gap-1.5 text-text/85 transition-colors hover:text-text" title="Sign out"
                onClick={async () => { await api.logout().catch(() => {}); setToken(null); router.replace("/login"); }}>
          <LogOut size={14} className="text-muted" /><span className="hidden lg:inline">Sign Out</span>
        </button>
      </div>
    </header>
  );
}

function Pill({ children }: { children: React.ReactNode }) {
  return <span className="rounded-md border border-edge-2 bg-panel-2/70 px-2 py-0.5 text-[10.5px] font-semibold tracking-wider text-muted">{children}</span>;
}

function Sep({ className }: { className?: string }) {
  return <span className={cn("text-muted/60", className)}>•</span>;
}

function NavItem({ icon: Icon, label, count, onClick }: { icon: typeof BookOpen; label: string; count?: number; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} title={label} aria-label={label}
            className="relative flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-[13px] text-text/80 transition-colors hover:bg-panel-2 hover:text-text">
      <Icon size={15} className="text-muted" />
      <span className="hidden min-[1360px]:inline">{label}</span>
      {count ? (
        <span className="absolute -end-0.5 -top-0.5 min-w-4 rounded-full bg-major px-1 text-center font-mono text-[9px] leading-4 text-black min-[1360px]:static">{count}</span>
      ) : null}
    </button>
  );
}
