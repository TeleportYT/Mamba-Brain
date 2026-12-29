"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  BookOpen, CalendarClock, ChevronDown, ClipboardList, GitPullRequestArrow, HeartPulse, Inbox, KeyRound, Laptop, LogOut, Server, User as UserIcon,
} from "lucide-react";
import { api, setToken, type BrainStatus, type SystemHealth, type User } from "@/lib/api";
import { cn } from "@/lib/utils";
import { setRole } from "@/lib/role";
import { chatBelongsTo } from "@/lib/chatStore";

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
  page: "control" | "brain" | "access" | "sites" | "sources" | "health" | "tac" | "networks" | "cases";
  user: User | null;
  status: BrainStatus | null;
  onOpen?: (d: DrawerKey) => void;
}) {
  const router = useRouter();
  const [clock, setClock] = useState("");
  useEffect(() => { if (user) { setRole(user.role); chatBelongsTo(user.username); } }, [user]);
  // warm both pages so switching between them doesn't stall on a cold compile/fetch
  useEffect(() => { router.prefetch("/"); router.prefetch("/brain"); router.prefetch("/access"); router.prefetch("/sites"); router.prefetch("/sources"); router.prefetch("/health"); router.prefetch("/tac"); router.prefetch("/networks"); router.prefetch("/investigations"); }, [router]);
  useEffect(() => {
    const tick = () => setClock(new Date().toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit" }));
    tick();
    const t = setInterval(tick, 10_000);
    return () => clearInterval(t);
  }, []);

  // a source is "failing" when its scheduled job last ended in an error
  const failing = (status?.jobs ?? []).filter((j) => j.enabled && j.last_status?.startsWith("error"));
  // the health light: the Health page's verdict when we have it, else the job view above
  const [health, setHealth] = useState<SystemHealth | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api.systemHealth().then((h) => { if (alive) setHealth(h); }).catch(() => {});
    load();
    const t = setInterval(load, 60_000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  const light = healthLight(health, status, failing);
  const open = (d: DrawerKey) => (onOpen ? onOpen(d) : router.push(`/?open=${d}`));

  const [menu, setMenu] = useState(false);
  useEffect(() => {
    if (!menu) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !(e.target as HTMLElement).closest("[data-user-menu]")) setMenu(false);
    };
    window.addEventListener("mousedown", close); window.addEventListener("keydown", close);
    return () => { window.removeEventListener("mousedown", close); window.removeEventListener("keydown", close); };
  }, [menu]);
  const initials = (user?.display_name ?? "").split(/[\s._\\-]+/).filter(Boolean).slice(0, 2).map((w) => w[0]?.toUpperCase()).join("") || "·";

  return (
    <header className="flex h-14 shrink-0 items-center gap-4 border-b border-edge bg-panel px-5">
      <Link href="/" className="flex shrink-0 items-center gap-2.5">
        <WatcherMark />
        <span className="text-[15px] font-semibold text-text">The Watcher</span>
        <span className="hidden text-[13px] text-muted min-[1500px]:inline">Mamba L3</span>
      </Link>
      {status?.demo_mode && <span className="hidden md:inline"><Pill>Demo</Pill></span>}

      {/* pages: where you are */}
      <nav className="flex h-full shrink-0 items-stretch gap-1" aria-label="Pages">
        <PageTab label="Mission Control" active={page === "control"} onClick={() => router.push("/")} />
        <PageTab label="Investigations" active={page === "cases"} onClick={() => router.push("/investigations")} />
        <PageTab label="Brain" active={page === "brain"} onClick={() => router.push("/brain")} />
        <PageTab label="Networks" active={page === "networks"} onClick={() => router.push("/networks")} />
        <PageTab label="Sources" active={page === "sources"} count={status?.pending_review || undefined} onClick={() => router.push("/sources")} />
        <PageTab label="TAC reports" active={page === "tac"} onClick={() => router.push("/tac")} />
        <AdminMenu page={page} go={(href) => router.push(href)} />
      </nav>

      {/* panels that open over the page: what you do */}
      <nav className="ms-auto flex shrink-0 items-center gap-0.5" aria-label="Panels">
        {NAV.map((n) => (
          <NavItem key={n.key} icon={n.icon} label={n.label} onClick={() => open(n.key)}
                   count={n.key === "memory" ? status?.pending_memory : undefined} />
        ))}
      </nav>

      <div className="flex shrink-0 items-center gap-3 border-s border-edge ps-4 text-[13px] text-text/85">
        <Link href="/health" aria-current={page === "health" ? "page" : undefined}
              className={cn("flex items-center gap-1.5 rounded px-1 py-0.5 transition-colors hover:text-text",
                            light.tone === "fail" ? "text-crit" : light.tone === "warn" ? "text-warn" : "text-muted",
                            page === "health" && "text-text")}
              title={light.title}>
          <span className={cn("h-1.5 w-1.5 rounded-full",
                              light.tone === "fail" ? "bg-crit" : light.tone === "warn" ? "bg-warn" : light.tone === "ok" ? "bg-ok" : "bg-muted/50")} />
          <span className={cn(light.tone === "ok" && page !== "health" && "hidden min-[1500px]:inline")}>{light.label}</span>
        </Link>
        <span className="hidden font-mono tabular-nums text-muted min-[1500px]:inline" suppressHydrationWarning title="local time">{clock}</span>
        <div className="relative" data-user-menu>
          <button type="button" onClick={() => setMenu((m) => !m)} aria-haspopup="menu" aria-expanded={menu}
                  title={user ? `${user.display_name} (${user.role})` : ""}
                  className="flex h-8 w-8 items-center justify-center rounded-full border border-edge-2 bg-panel-2 text-[11.5px] font-semibold text-text/90 transition-colors hover:border-muted/60">
            {user ? initials : <UserIcon size={14} className="text-muted" />}
          </button>
          {menu && (
            <div role="menu" className="absolute end-0 top-10 z-50 w-56 rounded-md border border-edge-2 bg-panel-2 p-1 shadow-lg shadow-black/40">
              <div className="px-2.5 py-2">
                <div className="wrap-break-word text-[13.5px] text-text">{user?.display_name ?? "…"}</div>
                <div className="text-[12px] capitalize text-muted">{user?.role ?? ""} · read-only access to systems</div>
              </div>
              <div className="my-1 border-t border-edge" />
              <Link href="/health" role="menuitem" onClick={() => setMenu(false)}
                    className="flex w-full items-center justify-between gap-2 rounded px-2.5 py-1.5 text-[12px] text-muted hover:bg-panel hover:text-text">
                <span>Version</span>
                <span className="font-mono tabular-nums text-text/80">{health?.version ?? "…"}</span>
              </Link>
              <div className="my-1 border-t border-edge" />
              <button type="button" role="menuitem"
                      className="flex w-full items-center gap-2 rounded px-2.5 py-1.5 text-start text-[13px] text-text/85 hover:bg-panel hover:text-text"
                      onClick={async () => { await api.logout().catch(() => {}); setToken(null); router.replace("/login"); }}>
                <LogOut size={14} className="text-muted rtl:rotate-180" />Sign out
              </button>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}

const ADMIN = [
  { page: "sites", href: "/sites", icon: Server, label: "Sites", hint: "APIC fabrics and Avi controllers" },
  { page: "access", href: "/access", icon: KeyRound, label: "Access", hint: "Who can see, ask and change" },
  { page: "health", href: "/health", icon: HeartPulse, label: "Health", hint: "Every part of Mamba, live" },
] as const;

/** U1: the set-up pages under one labelled menu instead of loose icons and tabs. */
function AdminMenu({ page, go }: { page: string; go: (href: string) => void }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !(e.target as HTMLElement).closest("[data-admin-menu]")) setOpen(false);
    };
    window.addEventListener("mousedown", close); window.addEventListener("keydown", close);
    return () => { window.removeEventListener("mousedown", close); window.removeEventListener("keydown", close); };
  }, [open]);
  const here = ADMIN.find((a) => a.page === page);
  return (
    <div className="relative flex" data-admin-menu>
      <button type="button" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open}
              aria-current={here ? "page" : undefined}
              className={cn("relative flex items-center gap-1 px-2.5 text-[13.5px] transition-colors", here ? "text-text" : "text-muted hover:text-text")}>
        Admin{here ? <span className="text-muted">: {here.label}</span> : null}
        <ChevronDown size={13} className={cn("transition-transform", open && "rotate-180")} />
        <span className={cn("absolute inset-x-2 -bottom-px h-0.5 rounded-full", here ? "bg-accent" : "bg-transparent")} />
      </button>
      {open && (
        <div role="menu" className="absolute start-0 top-[calc(100%+4px)] z-50 w-64 rounded-md border border-edge-2 bg-panel-2 p-1 shadow-lg shadow-black/40">
          {ADMIN.map((a) => (
            <button key={a.page} type="button" role="menuitem" onClick={() => { setOpen(false); go(a.href); }}
                    className={cn("flex w-full items-start gap-2.5 rounded px-2.5 py-2 text-start hover:bg-panel",
                                  a.page === page ? "text-text" : "text-text/85")}>
              <a.icon size={15} className="mt-0.5 shrink-0 text-muted" />
              <span><span className="block text-[13px]">{a.label}</span><span className="block text-[12px] text-muted">{a.hint}</span></span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function PageTab({ label, active, count, onClick }: { label: string; active: boolean; count?: number; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-current={active ? "page" : undefined}
            className={cn("relative flex items-center gap-1.5 px-2.5 text-[13.5px] transition-colors",
              active ? "text-text" : "text-muted hover:text-text")}>
      {label}
      {count ? <span className="min-w-4 rounded-full bg-major/90 px-1 text-center font-mono text-[10px] leading-4 text-black">{count}</span> : null}
      <span className={cn("absolute inset-x-2 -bottom-px h-0.5 rounded-full", active ? "bg-accent" : "bg-transparent")} />
    </button>
  );
}

function Pill({ children }: { children: React.ReactNode }) {
  return <span className="rounded border border-edge-2 px-1.5 py-px text-[11px] text-muted">{children}</span>;
}

function Sep({ className }: { className?: string }) {
  return <span className={cn("text-muted/60", className)}>•</span>;
}

function NavItem({ icon: Icon, label, count, active = false, wide = false, onClick }: { icon: typeof BookOpen; label: string; count?: number; active?: boolean; wide?: boolean; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} title={label} aria-label={label} aria-current={active ? "page" : undefined}
            className={cn("relative flex h-8 items-center gap-1.5 rounded-md px-2.5 text-[13px] text-text/75 transition-colors hover:bg-panel-2 hover:text-text",
              active && "bg-panel-2 text-text")}>
      <Icon size={15} className="text-muted" />
      <span className={cn("hidden", wide ? "min-[1800px]:inline" : "min-[1840px]:inline")}>{label}</span>
      {count ? (
        <span className="absolute -end-0.5 -top-0.5 min-w-4 rounded-full bg-major px-1 text-center font-mono text-[9px] leading-4 text-black min-[1840px]:static">{count}</span>
      ) : null}
    </button>
  );
}

/** A small, quiet mark: an eye-like ring. Drawn inline, nothing fetched. */
function WatcherMark() {
  return (
    <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden className="shrink-0 text-accent">
      <circle cx="10" cy="10" r="8.5" fill="none" stroke="currentColor" strokeWidth="1.4" opacity=".55" />
      <circle cx="10" cy="10" r="3.2" fill="currentColor" />
    </svg>
  );
}

function healthLight(health: SystemHealth | null, status: BrainStatus | null | undefined,
                     failing: { description: string; last_status?: string | null }[]) {
  if (health) {
    const bad = health.rows.filter((r) => r.status === "fail" || r.status === "warn");
    const fails = health.counts.fail ?? 0;
    const warns = health.counts.warn ?? 0;
    const title = bad.length ? bad.map((r) => `${r.name}: ${r.detail}`).join("\n") : "every check passed";
    if (fails) return { tone: "fail" as const, label: `${fails} problem${fails > 1 ? "s" : ""}`, title };
    if (warns) return { tone: "warn" as const, label: `${warns} warning${warns > 1 ? "s" : ""}`, title };
    return { tone: "ok" as const, label: "Healthy", title };
  }
  if (!status) return { tone: "none" as const, label: "…", title: "checking" };
  if (failing.length) {
    return { tone: "fail" as const, label: `${failing.length} source${failing.length > 1 ? "s" : ""} failing`,
             title: failing.map((j) => `${j.description}: ${j.last_status}`).join("\n") };
  }
  return { tone: "ok" as const, label: "Systems answering", title: "every scheduled read answered on its last run" };
}
