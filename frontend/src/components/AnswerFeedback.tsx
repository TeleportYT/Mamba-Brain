"use client";
import { useState } from "react";
import { useCanEdit } from "@/lib/role";
import { Check, ThumbsDown, ThumbsUp } from "lucide-react";
import { api, type FeedbackReason } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const REASONS: { id: FeedbackReason; label: string }[] = [
  { id: "wrong_fact", label: "Wrong fact" },
  { id: "incomplete", label: "Missing something" },
  { id: "outdated", label: "Out of date" },
  { id: "not_useful", label: "Not useful" },
  { id: "slow", label: "Too slow" },
  { id: "other", label: "Other" },
];

/** Thumbs up/down under an answer. A thumbs down can carry the correct answer, which goes to admin review
 *  and, once approved, becomes knowledge The Watcher uses next time. */
export function AnswerFeedback({ turnId }: { turnId: number }) {
  const canEdit = useCanEdit();
  const [rating, setRating] = useState<"up" | "down" | null>(null);
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState<FeedbackReason | "">("");
  const [correction, setCorrection] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent" | "staged" | "error">("idle");
  const [error, setError] = useState("");

  async function send(r: "up" | "down", why = reason, fix = "") {
    setRating(r); setState("sending"); setError("");
    try {
      const res = await api.rateAnswer(turnId, r, why, fix);
      setState(res.correction_staged ? "staged" : "sent");
      if (r === "up" || fix) setOpen(false);
    } catch (e) {
      setState("error");
      setError(e instanceof Error ? e.message.replace(/^\{"detail":"|"\}$/g, "") : "failed");
    }
  }

  const tooShort = correction.trim().length > 0 && correction.trim().length < 20;
  if (!canEdit) return null; // feedback can stage knowledge: engineer level
  return (
    <div className="mt-2 border-t border-edge pt-1.5">
      <div className="flex items-center gap-1 text-[10.5px] text-muted">
        <button type="button" title="Good answer" disabled={state === "sending"}
                onClick={() => send("up", "")}
                className={cn("rounded p-1 hover:bg-panel hover:text-text", rating === "up" && "text-accent")}>
          <ThumbsUp size={12} />
        </button>
        <button type="button" title="Wrong or not useful" disabled={state === "sending"}
                onClick={() => { setOpen(true); if (rating !== "down") send("down", reason); }}
                className={cn("rounded p-1 hover:bg-panel hover:text-text", rating === "down" && "text-crit")}>
          <ThumbsDown size={12} />
        </button>
        {state === "sent" && <span className="flex items-center gap-1"><Check size={10} />Thanks</span>}
        {state === "staged" && <span className="flex items-center gap-1 text-accent"><Check size={10} />Correction sent for admin review</span>}
        {state === "error" && <span className="text-crit">{error}</span>}
        <a href={`/tac?source=chat&ref=${turnId}`} title="Make a sanitized copy of this answer for vendor support"
           className="ms-auto rounded px-1 py-0.5 hover:bg-panel hover:text-text">TAC report</a>
      </div>
      {open && rating === "down" && (
        <div className="mt-1.5 space-y-1.5">
          <div className="flex flex-wrap gap-1">
            {REASONS.map((r) => (
              <button key={r.id} type="button" onClick={() => { setReason(r.id); send("down", r.id); }}
                      className={cn("rounded-full border px-2 py-px text-[10.5px]",
                        reason === r.id ? "border-crit/60 text-crit" : "border-edge text-muted hover:text-text")}>
                {r.label}
              </button>
            ))}
          </div>
          <textarea value={correction} onChange={(e) => setCorrection(e.target.value)} dir="auto" rows={2}
                    placeholder="What is the correct answer? (optional; an admin reviews it before The Watcher learns it)"
                    className="w-full resize-none rounded border border-edge bg-bg px-2 py-1 text-[12px] outline-none placeholder:text-muted/60 focus:border-accent/70" />
          <div className="flex items-center gap-2">
            <Button size="sm" variant="outline" disabled={!correction.trim() || tooShort || state === "sending"}
                    onClick={() => send("down", reason, correction.trim())}>Send correction</Button>
            {tooShort && <span className="text-[10.5px] text-muted">At least 20 characters</span>}
            <button type="button" className="ms-auto text-[10.5px] text-muted hover:text-text" onClick={() => setOpen(false)}>Close</button>
          </div>
        </div>
      )}
    </div>
  );
}
