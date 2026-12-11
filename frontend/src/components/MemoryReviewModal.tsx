"use client";
import { useEffect, useState } from "react";
import { Check, X } from "lucide-react";
import { api, type MemoryProposal } from "@/lib/api";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { timeAgo } from "@/lib/utils";

export function MemoryReviewModal({ open, onOpenChange, isAdmin }: { open: boolean; onOpenChange: (b: boolean) => void; isAdmin: boolean }) {
  const [items, setItems] = useState<MemoryProposal[]>([]);
  const [edits, setEdits] = useState<Record<number, string>>({});
  const load = () => api.proposals().then(setItems).catch(() => setItems([]));
  useEffect(() => { if (open) void load(); }, [open]);

  async function decide(p: MemoryProposal, d: "approve" | "reject") {
    await api.review(p.id, d, edits[p.id]);
    void load();
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title={`Pending PC Memory Approvals (${items.length})`}>
        <p className="mb-4 text-xs text-muted">
          Insights staged by teammates&apos; Claude Code sessions. Approved items are embedded into the knowledge base and
          become citable. {isAdmin ? "Edit before approving if needed." : "Only Mamba-Admins can approve."}
        </p>
        {items.length === 0 && <p className="py-8 text-center text-xs text-muted">Nothing pending.</p>}
        <div className="space-y-3">
          {items.map((p) => (
            <div key={p.id} className="rounded-lg border border-edge bg-panel-2 p-3">
              <div className="mb-2 flex items-center gap-2 text-[11px] text-muted">
                <span className="font-mono text-accent-2">{p.submitted_by}</span>
                <span>· {p.source_client || "client"}</span>
                <span>· {timeAgo(p.created_at)}</span>
                <span className="ml-auto flex gap-1">{p.tags.map((t) => <Badge key={t}>{t}</Badge>)}</span>
              </div>
              <textarea
                dir="auto" disabled={!isAdmin} defaultValue={p.content}
                onChange={(e) => setEdits({ ...edits, [p.id]: e.target.value })}
                className="min-h-20 w-full resize-y rounded-md border border-edge bg-bg p-2 text-sm outline-none focus:border-accent disabled:opacity-80"
              />
              {isAdmin && (
                <div className="mt-2 flex justify-end gap-2">
                  <Button size="sm" variant="danger" onClick={() => decide(p, "reject")}><X size={12} />Reject</Button>
                  <Button size="sm" onClick={() => decide(p, "approve")}><Check size={12} />Approve</Button>
                </div>
              )}
            </div>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}
