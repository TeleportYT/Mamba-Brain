"use client";
import { cn } from "@/lib/utils";

/** One colour per severity, used by every alert/finding list so the colours mean the same thing everywhere. */
export const SEV_ORDER = ["critical", "major", "minor", "info"] as const;
export type Sev = (typeof SEV_ORDER)[number];

/** warning is treated as minor everywhere */
export const sevKey = (s: string): Sev => (s === "warning" ? "minor" : (SEV_ORDER as readonly string[]).includes(s) ? (s as Sev) : "info");

const VAR: Record<Sev, string> = { critical: "crit", major: "major", minor: "warn", info: "info" };
export const sevVar = (s: string) => `var(--color-${VAR[sevKey(s)]})`;

const PILL: Record<Sev, string> = {
  critical: "border-crit/35 bg-crit/12 text-crit",
  major: "border-major/35 bg-major/12 text-major",
  minor: "border-warn/35 bg-warn/10 text-warn",
  info: "border-info/30 bg-info/10 text-info",
};
const LABEL: Record<Sev, string> = { critical: "Critical", major: "Major", minor: "Minor", info: "Info" };

export function SevPill({ severity, className }: { severity: string; className?: string }) {
  const k = sevKey(severity);
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-px text-[11px] font-medium leading-4", PILL[k], className)}>
      <span className="h-1.5 w-1.5 rounded-full" style={{ background: sevVar(k) }} />{LABEL[k]}
    </span>
  );
}

/** Row of severity counts; each one is a filter toggle. */
export function SevCounts({ counts, active, onToggle }: { counts: Partial<Record<Sev, number>>; active: Sev | null; onToggle: (s: Sev | null) => void }) {
  const shown = SEV_ORDER.filter((s) => (counts[s] ?? 0) > 0);
  if (shown.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1.5">
      {shown.map((s) => (
        <button key={s} type="button" onClick={() => onToggle(active === s ? null : s)}
                title={active === s ? "Show all" : `Show only ${LABEL[s].toLowerCase()}`}
                className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[12px] tabular-nums transition-colors",
                  active === s ? PILL[s] : active ? "border-edge text-muted/60 hover:text-muted" : cn(PILL[s], "hover:brightness-125"))}>
          <span className="h-1.5 w-1.5 rounded-full" style={{ background: sevVar(s) }} />
          <span className="font-semibold">{counts[s]}</span> {LABEL[s].toLowerCase()}
        </button>
      ))}
    </div>
  );
}

/** Card surface tinted by severity: a stripe on the start edge and a faint flat tint of the same colour. */
export function sevSurface(severity: string): React.CSSProperties {
  const c = sevVar(severity);
  return {
    ["--stripe" as string]: c,
    background: `color-mix(in srgb, ${c} 6%, var(--color-panel-2))`,
    borderColor: `color-mix(in srgb, ${c} 22%, var(--color-edge))`,
  };
}

/** Per-severity counts: the server's totals when it sends them (the list may be one page), else the loaded rows. */
export function sevTotals(severities: string[], server?: Record<string, number>): Partial<Record<Sev, number>> {
  const out: Partial<Record<Sev, number>> = {};
  if (server) for (const [k, v] of Object.entries(server)) out[sevKey(k)] = (out[sevKey(k)] ?? 0) + v;
  else for (const s of severities) out[sevKey(s)] = (out[sevKey(s)] ?? 0) + 1;
  return out;
}
