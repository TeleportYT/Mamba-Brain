"use client";
import { useCallback, useEffect, useState } from "react";
import { useCanEdit, VIEWER_NOTE } from "@/lib/role";
import { BidiMarkdown } from "@/components/BidiMarkdown";
import { ChevronDown, ChevronRight, Loader2, ShieldAlert } from "lucide-react";
import { api, subscribeLive, type ChangeReviewRow } from "@/lib/api";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { Ago } from "@/components/ui/ago";

// risk -> badge colour
const RISK: Record<string, string> = { high: "critical", medium: "major", low: "info", info: "info" };
const input = "h-7 rounded-md border border-edge bg-bg px-2 text-[11.5px] outline-none placeholder:text-muted/60 focus:border-accent/60";

export function ChangeReviewDrawer({ open, onOpenChange }: { open: boolean; onOpenChange: (b: boolean) => void }) {
  const [rows, setRows] = useState<ChangeReviewRow[]>([]);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [detail, setDetail] = useState<ChangeReviewRow | null>(null);
  const [f, setF] = useState({ text: "", title: "", ticket: "", planned_at: "" });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const load = useCallback(() => api.changeReviews().then((r) => setRows(r.reviews)).catch(() => setRows([])), []);
  const loadDetail = useCallback((id: number) => api.changeReview(id).then(setDetail).catch(() => setDetail(null)), []);

  useEffect(() => {
    if (!open) return;
    void load();
    return subscribeLive((ev) => {
      if (!ev.kind.startsWith("change_review.")) return;
      void load();
      if (expanded != null) void loadDetail(expanded);
    });
  }, [open, load, loadDetail, expanded]);

  // while one is still running, poll as well (the live stream may be down)
  useEffect(() => {
    if (!open || !rows.some((r) => r.status === "analyzing" || r.status === "reviewing")) return;
    const t = setInterval(() => { void load(); if (expanded != null) void loadDetail(expanded); }, 3000);
    return () => clearInterval(t);
  }, [open, rows, expanded, load, loadDetail]);

  const toggle = (id: number) => {
    if (expanded === id) { setExpanded(null); return; }
    setExpanded(id); setDetail(null); void loadDetail(id);
  };

  const canEdit = useCanEdit();
  const submit = async () => {
    setBusy(true); setErr("");
    try {
      const r = await api.submitChange(f.text, f.title, f.ticket, f.planned_at || null);
      setF({ text: "", title: "", ticket: "", planned_at: "" });
      await load();
      setExpanded(r.id); void loadDetail(r.id);
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
    setBusy(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent side title="Change review">
        {!canEdit && <p className="mb-4 text-[12.5px] text-muted">{VIEWER_NOTE} Engineers submit change reviews.</p>}
        {canEdit && <div className="mb-4 rounded-lg border border-edge bg-panel-2 p-3">
          <p className="mb-2 text-xs text-muted">
            Paste a planned change. The Watcher checks what it touches against live state (read-only: nothing is changed) and writes a review before the window.
          </p>
          <textarea dir="auto" rows={5} value={f.text} onChange={(e) => setF({ ...f, text: e.target.value })}
                    placeholder={"What, where, steps, rollback. E.g.\nShutdown border-leaf-201 eth1/48 to replace the optic.\nRollback: no shutdown, 5 min."}
                    className="w-full rounded-md border border-edge bg-bg p-2 text-[11.5px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <input value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="Title (optional)" className={`${input} min-w-0 flex-1`} />
            <input value={f.ticket} onChange={(e) => setF({ ...f, ticket: e.target.value })} placeholder="Ticket" className={`${input} w-28`} />
            <input type="datetime-local" value={f.planned_at} onChange={(e) => setF({ ...f, planned_at: e.target.value })} className={`${input} w-44`} title="Planned time (local)" />
            <button disabled={busy || f.text.trim().length < 10} onClick={submit}
                    className="h-7 rounded-md border border-accent/60 px-3 text-[11.5px] text-accent disabled:opacity-40">
              {busy ? <Loader2 size={12} className="animate-spin" /> : "Review"}
            </button>
          </div>
          {err && <p className="mt-2 text-xs text-crit">{err}</p>}
        </div>}

        {rows.length === 0 && <p className="py-8 text-center text-xs text-muted">No change reviews yet.</p>}
        <div className="space-y-2">
          {rows.map((r) => {
            const isOpen = expanded === r.id;
            const running = r.status === "analyzing" || r.status === "reviewing";
            return (
              <div key={r.id} className="rounded-lg border border-edge bg-panel-2">
                <button onClick={() => toggle(r.id)} className="flex w-full items-start gap-2 p-3 text-left">
                  {isOpen ? <ChevronDown size={14} className="mt-0.5 text-muted" /> : <ChevronRight size={14} className="mt-0.5 text-muted" />}
                  <ShieldAlert size={14} className="mt-0.5 text-accent" />
                  <div className="min-w-0 flex-1">
                    <p className="wrap-break-word text-sm font-medium" dir="auto">{r.title}</p>
                    <p className="font-mono text-[10px] text-muted">
                      #{r.id}{r.ticket ? ` · ${r.ticket}` : ""} · by {r.created_by} · <Ago iso={r.created_at} />
                      {r.planned_at ? ` · planned ${new Date(r.planned_at.endsWith("Z") || r.planned_at.includes("+") ? r.planned_at : r.planned_at + "Z").toLocaleString()}` : ""}
                      {typeof r.findings === "number" ? ` · ${r.findings} finding(s)` : ""}
                    </p>
                  </div>
                  {running && <Badge><Loader2 size={10} className="mr-1 animate-spin" />{r.status}</Badge>}
                  {r.risk && <Badge severity={RISK[r.risk]}>{r.risk} risk</Badge>}
                  {r.status === "error" && <Badge severity="critical">error</Badge>}
                </button>
                {isOpen && (
                  <div className="space-y-3 border-t border-edge p-3 text-sm" dir="auto">
                    {!detail ? <p className="text-xs text-muted">Loading…</p> : (
                      <>
                        {detail.impact && (
                          <div>
                            <p className="mb-1 text-[10px] uppercase tracking-wide text-muted">Impact from live state</p>
                            {Object.keys(detail.impact.targets).length > 0 && (
                              <p className="mb-2 font-mono text-[10.5px] text-muted">
                                {Object.entries(detail.impact.targets).map(([k, v]) => `${k}: ${v.join(", ")}`).join(" · ")}
                              </p>
                            )}
                            <ul className="space-y-1">
                              {detail.impact.findings.map((x, i) => (
                                <li key={i} className="flex items-start gap-2 text-xs">
                                  <Badge severity={RISK[x.level]}>{x.level}</Badge><span>{x.what}</span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}
                        <div>
                          <p className="mb-1 text-[10px] uppercase tracking-wide text-muted">The Watcher's review</p>
                          {detail.review
                            ? <div className="prose-mamba"><BidiMarkdown>{detail.review}</BidiMarkdown></div>
                            : <p className="text-xs text-muted">{running ? "Reviewing…" : "No review text."}</p>}
                        </div>
                        <details className="text-xs text-muted">
                          <summary className="cursor-pointer">The plan as submitted</summary>
                          <pre className="mt-1 whitespace-pre-wrap font-mono text-[10.5px]">{detail.text}</pre>
                        </details>
                      </>
                    )}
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
