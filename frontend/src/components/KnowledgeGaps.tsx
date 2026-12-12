"use client";
import { useCallback, useEffect, useState } from "react";
import { HelpCircle, Loader2 } from "lucide-react";
import { api, subscribeLive, type KnowledgeGapRow } from "@/lib/api";
import { KIND } from "@/components/LearnedPanel";
import { timeAgo } from "@/lib/utils";

const WHY: Record<string, string> = {
  unverifiable: "couldn't verify",
  said_missing: "said the evidence was missing",
  thumbs_down: "answer marked not good enough",
};

/** Questions The Watcher couldn't answer well, most asked first. Anyone can teach; an admin approves. */
export function KnowledgeGaps({ isAdmin }: { isAdmin: boolean }) {
  const [gaps, setGaps] = useState<KnowledgeGapRow[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [status, setStatus] = useState<"open" | "pending" | "closed">("open");
  const [teaching, setTeaching] = useState<number | null>(null);
  const [text, setText] = useState("");
  const [kind, setKind] = useState("fact");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const load = useCallback(() => api.knowledgeGaps(status).then((r) => { setGaps(r.gaps); setCounts(r.counts); })
    .catch(() => { setGaps([]); setCounts({}); }), [status]);
  useEffect(() => {
    void load();
    return subscribeLive((ev) => { if (ev.kind === "knowledge.gap" || ev.kind.startsWith("memory.")) void load(); });
  }, [load]);

  const teach = async (id: number) => {
    setBusy(true); setErr("");
    try { await api.teachGap(id, text, kind); setTeaching(null); setText(""); await load(); }
    catch (e) { setErr(e instanceof Error ? e.message : String(e)); }
    setBusy(false);
  };

  return (
    <div className="mb-5">
      <div className="mb-2 flex items-center gap-2">
        <HelpCircle size={14} className="text-major" />
        <p className="text-sm font-medium">What The Watcher doesn&apos;t know yet</p>
        <div className="ms-auto flex gap-1 text-[10.5px]">
          {(["open", "pending", "closed"] as const).map((s) => (
            <button key={s} onClick={() => setStatus(s)}
                    className={`rounded border px-1.5 py-px ${status === s ? "border-accent text-accent" : "border-edge text-muted"}`}>
              {s === "pending" ? "awaiting approval" : s} {counts[s] ?? 0}
            </button>
          ))}
        </div>
      </div>
      {gaps.length === 0 && (
        <p className="rounded-lg border border-edge bg-panel-2/60 py-4 text-center text-xs text-muted">
          {status === "open" ? "No open gaps. When an answer lacks evidence, the question shows up here." : "Nothing here."}
        </p>
      )}
      <ul className="space-y-1.5">
        {gaps.map((g) => (
          <li key={g.id} className="rounded-lg border border-edge bg-panel-2/60 px-2.5 py-2">
            <p className="text-[12.5px] leading-snug" dir="auto">{g.question}</p>
            {g.missing && <p className="mt-0.5 text-[11px] text-muted" dir="auto">Missing: {g.missing}</p>}
            <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[10px] text-muted">
              <span className="text-major">asked {g.times}×</span>
              <span>by {g.asked_by.slice(0, 3).join(", ")}{g.askers > 3 ? ` +${g.askers - 3}` : ""}</span>
              <span>{WHY[g.reason] ?? g.reason}</span>
              <span>last {timeAgo(g.last_seen)}</span>
              {g.status === "open" && (
                <span className="ms-auto flex gap-2">
                  {isAdmin && <button onClick={() => api.dismissGap(g.id).then(load)} className="hover:text-crit">dismiss</button>}
                  <button onClick={() => { setTeaching(teaching === g.id ? null : g.id); setText(""); setErr(""); }}
                          className="text-accent hover:underline">teach</button>
                </span>
              )}
              {g.status === "pending" && <span className="ms-auto">taught · proposal #{g.proposal_id}</span>}
              {g.status === "closed" && <span className="ms-auto">learned · approved by {g.closed_by}</span>}
            </div>
            {teaching === g.id && (
              <div className="mt-2 space-y-1.5">
                <textarea dir="auto" rows={3} autoFocus value={text} onChange={(e) => setText(e.target.value)}
                          placeholder="The answer, as you would tell a new L3 colleague. An admin approves it before The Watcher uses it."
                          className="w-full rounded-md border border-edge bg-bg p-2 text-[11.5px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
                <div className="flex items-center gap-1.5">
                  <select value={kind} onChange={(e) => setKind(e.target.value)}
                          className="h-7 rounded-md border border-edge bg-bg px-2 text-[11.5px]">
                    {Object.keys(KIND).map((k) => <option key={k} value={k}>{KIND[k].label}</option>)}
                  </select>
                  {err && <span className="truncate text-[11px] text-crit">{err}</span>}
                  <button disabled={busy || text.trim().length < 20} onClick={() => teach(g.id)}
                          className="ms-auto h-7 rounded-md border border-accent/60 px-3 text-[11.5px] text-accent disabled:opacity-40">
                    {busy ? <Loader2 size={12} className="animate-spin" /> : "Send for approval"}
                  </button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
