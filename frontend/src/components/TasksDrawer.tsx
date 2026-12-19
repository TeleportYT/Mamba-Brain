"use client";
import { useEffect, useState } from "react";
import { BidiMarkdown } from "@/components/BidiMarkdown";
import { Bot, ChevronDown, ChevronRight, Loader2, User } from "lucide-react";
import { api, subscribeLive, type TaskRow } from "@/lib/api";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { Ago } from "@/components/ui/ago";

const STATUS: Record<string, string> = { open: "info", running: "warning", done: "info" };

export function TasksDrawer({ open, onOpenChange }: { open: boolean; onOpenChange: (b: boolean) => void }) {
  const [tasks, setTasks] = useState<TaskRow[]>([]);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [filter, setFilter] = useState<"all" | "mamba" | "people">("all");

  useEffect(() => {
    if (!open) return;
    const load = () => api.tasks().then(setTasks).catch(() => setTasks([]));
    void load();
    return subscribeLive((ev) => { if (ev.kind.startsWith("task.") || ev.kind === "suggestion.updated") void load(); });
  }, [open]);

  const shown = tasks.filter((t) => filter === "all" || (filter === "mamba" ? t.assignee === "mamba" : t.assignee !== "mamba"));

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side title="Tasks">
        <div className="mb-4 flex items-center gap-2 text-xs">
          {(["all", "mamba", "people"] as const).map((f) => (
            <button key={f} onClick={() => setFilter(f)}
                    className={`rounded-md border px-2 py-1 ${filter === f ? "border-accent text-accent" : "border-edge text-muted"}`}>
              {f === "mamba" ? "The Watcher's investigations" : f === "people" ? "Assigned to people" : "All"}
            </button>
          ))}
          <span className="ml-auto text-muted">The Watcher's tasks are read-only investigations; the result is its report.</span>
        </div>
        {shown.length === 0 && <p className="py-10 text-center text-xs text-muted">No tasks yet. Use “Assign” in the dock or on a suggestion.</p>}
        <div className="space-y-2">
          {shown.map((t) => {
            const isOpen = expanded === t.id;
            return (
              <div key={t.id} className="rounded-lg border border-edge bg-panel-2">
                <button onClick={() => setExpanded(isOpen ? null : t.id)} className="flex w-full items-start gap-2 p-3 text-left">
                  {isOpen ? <ChevronDown size={14} className="mt-0.5 text-muted" /> : <ChevronRight size={14} className="mt-0.5 text-muted" />}
                  {t.assignee === "mamba" ? <Bot size={14} className="mt-0.5 text-accent" /> : <User size={14} className="mt-0.5 text-accent-2" />}
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium" dir="auto">{t.title}</p>
                    <p className="font-mono text-[10px] text-muted">
                      #{t.id} · {t.assignee} · by {t.created_by} · <Ago iso={t.created_at} />{t.suggestion_id ? ` · from suggestion #${t.suggestion_id}` : ""}
                    </p>
                  </div>
                  <Badge severity={STATUS[t.status] ?? "info"}>
                    {t.status === "running" && <Loader2 size={10} className="mr-1 animate-spin" />}{t.status}
                  </Badge>
                </button>
                {isOpen && (
                  <div className="border-t border-edge p-3 text-sm" dir="auto">
                    {t.detail && t.detail !== t.title && <p className="mb-2 whitespace-pre-wrap text-xs text-muted">{t.detail}</p>}
                    {t.result
                      ? <div className="prose-mamba"><BidiMarkdown>{t.result}</BidiMarkdown></div>
                      : <p className="text-xs text-muted">{t.assignee === "mamba" ? "Investigation in progress…" : "Waiting on the assignee."}</p>}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </DialogContent>
    </Dialog>
  );
}
