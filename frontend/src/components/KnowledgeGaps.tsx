"use client";
import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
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
    <div className="mb-7">
      <p className="label mb-3 text-[12px]">What The Watcher doesn&apos;t know yet (gaps &amp; requested knowledge)</p>
      <div className="mb-3 flex flex-wrap items-center gap-2.5">
        <AlertTriangle size={20} className="text-major" />
        <p className="text-[18px] font-semibold">What The Watcher doesn&apos;t know yet</p>
        <div className="ms-auto flex gap-1.5 text-[13px]">
          {(["open", "pending", "closed"] as const).map((s) => (
            <button key={s} onClick={() => setStatus(s)}
                    className={`rounded-lg border px-2.5 py-0.5 ${status === s ? "border-accent/70 bg-accent/10 text-accent" : "border-edge-2 text-text/75 hover:text-text"}`}>
              {s === "pending" ? "awaiting approval" : s} {counts[s] ?? 0}
            </button>
          ))}
        </div>
      </div>
      {gaps.length === 0 && (
        <p className="rounded-xl border border-edge bg-panel-2/60 py-5 text-center text-[13px] text-muted">
          {status === "open" ? "No open gaps. When an answer lacks evidence, the question shows up here." : "Nothing here."}
        </p>
      )}
      <ul className="space-y-2.5">
        {gaps.map((g) => (
          <li key={g.id} className="rounded-xl border border-edge-2/70 bg-panel-2/60 px-4 py-3">
            <p className="text-[16px] font-semibold leading-snug" dir="auto">{g.question}</p>
            {g.missing && <p className="mt-1 text-[13.5px] text-text/80" dir="auto">Missing: {g.missing}</p>}
            <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted">
              <span className="text-major">asked {g.times}×</span>
              <span>by {g.asked_by.slice(0, 3).join(", ")}{g.askers > 3 ? ` +${g.askers - 3}` : ""}</span>
              <span>•</span>
              <span>{WHY[g.reason] ?? g.reason} last {timeAgo(g.last_seen)}</span>
              {g.status === "open" && (
                <span className="ms-auto flex gap-2">
                  {isAdmin && <button onClick={() => api.dismissGap(g.id).then(load)}
                                      className="h-8 rounded-lg border border-edge-2 px-3 text-text/85 hover:border-crit/50 hover:text-crit">Dismiss</button>}
                  <button onClick={() => { setTeaching(teaching === g.id ? null : g.id); setText(""); setErr(""); }}
                          className="h-8 rounded-lg border border-accent/50 bg-accent/12 px-3 font-medium text-accent hover:bg-accent/20">Teach / Provide Doc</button>
                </span>
              )}
              {g.status === "pending" && <span className="ms-auto font-mono text-[11.5px]">taught · proposal #{g.proposal_id}</span>}
              {g.status === "closed" && <span className="ms-auto font-mono text-[11.5px]">learned · approved by {g.closed_by}</span>}
            </div>
            {teaching === g.id && (
              <div className="mt-2 space-y-1.5">
                <textarea dir="auto" rows={3} autoFocus value={text} onChange={(e) => setText(e.target.value)}
                          placeholder="The answer, as you would tell a new L3 colleague. An admin approves it before The Watcher uses it."
                          className="w-full rounded-lg border border-edge bg-bg p-2.5 text-[13px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
                <div className="flex items-center gap-1.5">
                  <select value={kind} onChange={(e) => setKind(e.target.value)}
                          className="h-8 rounded-lg border border-edge bg-bg px-2 text-[13px]">
                    {Object.keys(KIND).map((k) => <option key={k} value={k}>{KIND[k].label}</option>)}
                  </select>
                  {err && <span className="truncate text-[11px] text-crit">{err}</span>}
                  <button disabled={busy || text.trim().length < 20} onClick={() => teach(g.id)}
                          className="ms-auto h-8 rounded-lg border border-accent/60 bg-accent/10 px-3 text-[13px] text-accent disabled:opacity-40">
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
