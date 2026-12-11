"use client";
import { useState } from "react";
import { CalendarClock, FileWarning, GitCompare, Lock, Search, Server, ShieldOff, UserPlus, X } from "lucide-react";
import type { Suggestion } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { timeAgo } from "@/lib/utils";

const CAT: Record<string, { icon: typeof Lock; label: string }> = {
  cert_expiry: { icon: Lock, label: "Cert expiry" },
  single_member_pool: { icon: Server, label: "Single-member pool" },
  unused_contract: { icon: ShieldOff, label: "Unused contract" },
  shadowed_contract: { icon: GitCompare, label: "Shadowed contract" },
  drift: { icon: GitCompare, label: "Drift" },
  missing_docs: { icon: FileWarning, label: "Missing docs" },
};

export function SuggestionsPanel({ items, lastRun, onAction }: {
  items: Suggestion[];
  lastRun: { finished_at: string | null; status: string } | null;
  onAction: (id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) => void;
}) {
  const [assigning, setAssigning] = useState<number | null>(null);
  const [who, setWho] = useState("");
  return (
    <Card className="flex h-full min-h-0 flex-col">
      <CardHeader>
        <CardTitle>Suggestions to Improve{items.length > 0 && <span className="font-mono text-text/70">{items.length}</span>}</CardTitle>
        <span title="Nightly audit runs at 02:00" className="flex shrink-0 items-center gap-1 font-mono text-[10px] text-muted">
          <CalendarClock size={11} /> audit {timeAgo(lastRun?.finished_at)}
        </span>
      </CardHeader>
      <CardContent className="flex-1 space-y-2 overflow-y-auto">
        {items.length === 0 && <p className="py-16 text-center text-xs text-muted">No open findings.</p>}
        {items.map((s) => {
          const C = CAT[s.category] ?? { icon: FileWarning, label: s.category };
          return (
            <div key={s.id} className="group rounded-lg border border-edge bg-panel-2/80 px-3 py-2.5 transition-colors hover:border-edge-2">
              <div className="flex items-center gap-2">
                <C.icon size={12} className="text-accent-2" />
                <span className="text-[10px] uppercase tracking-wider text-muted">{C.label}</span>
                <Badge severity={s.severity} className="ms-auto">{s.severity}</Badge>
              </div>
              <p className="mt-1.5 text-[13.5px] font-medium leading-snug" dir="auto">{s.title}</p>
              <p className="mt-0.5 text-xs leading-snug text-muted" dir="auto">{s.detail}</p>
              {s.status !== "open" && (
                <p className="mt-1 font-mono text-[10px] text-accent">{s.status}{s.assigned_to ? ` → ${s.assigned_to}` : ""}</p>
              )}
              {assigning === s.id ? (
                <form className="mt-2 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (who) { onAction(s.id, "assign", who); setAssigning(null); setWho(""); } }}>
                  <input autoFocus value={who} onChange={(e) => setWho(e.target.value)} placeholder="AD username"
                         className="h-7 flex-1 rounded-md border border-edge bg-bg px-2 text-xs outline-none focus:border-accent" />
                  <Button size="sm" type="submit">Assign</Button>
                  <Button size="sm" variant="ghost" type="button" onClick={() => setAssigning(null)}><X size={12} /></Button>
                </form>
              ) : (
                <div className="-ms-2 mt-1.5 flex gap-0.5">
                  <Button size="sm" variant="ghost" className="text-accent-2 hover:text-accent-2" onClick={() => onAction(s.id, "investigate")}><Search size={12} />Investigate</Button>
                  <Button size="sm" variant="ghost" onClick={() => onAction(s.id, "dismiss")}>Dismiss</Button>
                  <Button size="sm" variant="ghost" onClick={() => setAssigning(s.id)}><UserPlus size={12} />Assign</Button>
                </div>
              )}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
