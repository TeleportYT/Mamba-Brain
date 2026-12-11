import { cn } from "@/lib/utils";
import type { Severity } from "@/lib/api";

const SEV: Record<string, string> = {
  critical: "bg-crit/15 text-crit border-crit/40",
  major: "bg-major/15 text-major border-major/40",
  minor: "bg-warn/15 text-warn border-warn/40",
  warning: "bg-warn/15 text-warn border-warn/40",
  info: "bg-info/15 text-info border-info/40",
};

export function Badge({ children, className, severity, title }: { children: React.ReactNode; className?: string; severity?: Severity | string; title?: string }) {
  return (
    <span title={title} className={cn("inline-flex shrink-0 items-center rounded border px-1.5 py-px font-mono text-[10px] uppercase tracking-wide",
      severity ? SEV[severity] ?? SEV.info : "border-edge text-muted", className)}>
      {children}
    </span>
  );
}
