import { cn } from "@/lib/utils";
import type { Severity } from "@/lib/api";

const SEV: Record<string, string> = {
  critical: "bg-crit/10 text-crit border-crit/30",
  major: "bg-major/10 text-major border-major/30",
  minor: "bg-warn/10 text-warn border-warn/30",
  warning: "bg-warn/10 text-warn border-warn/30",
  info: "bg-info/10 text-info border-info/30",
};

export function Badge({ children, className, severity, title }: { children: React.ReactNode; className?: string; severity?: Severity | string; title?: string }) {
  return (
    <span title={title} className={cn("inline-flex shrink-0 items-center rounded border px-1.5 py-px text-[11px] font-medium",
      severity ? SEV[severity] ?? SEV.info : "border-edge text-muted", className)}>
      {children}
    </span>
  );
}
