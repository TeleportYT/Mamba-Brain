"use client";
import { CircleCheck, TriangleAlert, X } from "lucide-react";
import { dismissToast, useToasts } from "@/lib/toast";

export function Toaster() {
  const items = useToasts();
  if (items.length === 0) return null;
  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-[100] flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} role={t.kind === "error" ? "alert" : "status"}
             className={`pointer-events-auto flex items-start gap-2 rounded-md border bg-panel px-3 py-2.5 text-[13px] shadow-lg ${t.kind === "error" ? "border-crit/50" : "border-edge"}`}>
          {t.kind === "error"
            ? <TriangleAlert size={15} className="mt-0.5 shrink-0 text-crit" />
            : <CircleCheck size={15} className="mt-0.5 shrink-0 text-ok" />}
          <span className="min-w-0 flex-1 leading-snug">{t.text}</span>
          <button type="button" onClick={() => dismissToast(t.id)} className="text-muted hover:text-text" aria-label="Dismiss"><X size={14} /></button>
        </div>
      ))}
    </div>
  );
}
