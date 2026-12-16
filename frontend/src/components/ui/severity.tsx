"use client";
import { cn } from "@/lib/utils";

/** One colour per severity, used by every alert/finding list so the colours mean the same thing everywhere. */
export const SEV_ORDER = ["critical", "major", "minor", "info"] as const;
export type Sev = (typeof SEV_ORDER)[number];

/** warning is treated as minor everywhere */
export const sevKey = (s: string): Sev => (s === "warning" ? "minor" : (SEV_ORDER as readonly string[]).includes(s) ? (s as Sev) : "info");

const VAR: Record<Sev, string> = { critical: "crit", major: "major", minor: "warn", info: "info" };
export const sevVar = (s: string) => `var(--color-${VAR[sevKey(s)]})`;

// Colour lives in the dot and the stripe only: text stays calm, nothing is filled or boxed in colour.
const TEXT: Record<Sev, string> = { critical: "text-crit", major: "text-major", minor: "text-warn", info: "text-muted" };
const LABEL: Record<Sev, string> = { critical: "Critical", major: "Major", minor: "Minor", info: "Info" };

export function SevPill({ severity, className }: { severity: string; className?: string }) {
  const k = sevKey(severity);
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1.5 text-[12px] font-medium leading-4", TEXT[k], className)}>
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
                aria-pressed={active === s}
                className={cn("inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[12.5px] tabular-nums transition-colors",
                  active === s ? "border-edge-2 bg-panel-2 text-text" : active ? "border-transparent text-muted/60 hover:text-muted" : "border-edge text-text/85 hover:border-edge-2 hover:text-text")}>
          <span className="h-1.5 w-1.5 rounded-full" style={{ background: sevVar(s) }} />
          <span className="font-semibold">{counts[s]}</span> {LABEL[s].toLowerCase()}
        </button>
      ))}
    </div>
  );
}

/** Card surface for a severity: a neutral card with a thin stripe of the colour on its start edge. */
export function sevSurface(severity: string): React.CSSProperties {
  return {
    ["--stripe" as string]: sevVar(severity),
    background: "var(--color-panel-2)",
    borderColor: "var(--color-edge)",
  };
}

/** Per-severity counts: the server's totals when it sends them (the list may be one page), else the loaded rows. */
export function sevTotals(severities: string[], server?: Record<string, number>): Partial<Record<Sev, number>> {
  const out: Partial<Record<Sev, number>> = {};
  if (server) for (const [k, v] of Object.entries(server)) out[sevKey(k)] = (out[sevKey(k)] ?? 0) + v;
  else for (const s of severities) out[sevKey(s)] = (out[sevKey(s)] ?? 0) + 1;
  return out;
}
