"use client";
import { useState } from "react";
import { useCanEdit } from "@/lib/role";
import { BookMarked, CheckCheck, GraduationCap, Heart, Lightbulb, ListChecks, Plus, Send, Trash2, X } from "lucide-react";
import { api, type Confidence, type Learned, type LearnedKind } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { toast, toastError } from "@/lib/toast";
import { Ago } from "@/components/ui/ago";

export const KIND: Record<string, { label: string; icon: typeof Lightbulb; cls: string; hint: string }> = {
  fact: { label: "Fact", icon: BookMarked, cls: "border-accent/40 text-accent", hint: "something true about the environment" },
  procedure: { label: "Procedure", icon: ListChecks, cls: "border-accent-2/40 text-accent-2", hint: "how the team does something" },
  preference: { label: "Preference", icon: Heart, cls: "border-[#c4b5fd]/40 text-[#c4b5fd]", hint: "how the team wants answers" },
  lesson: { label: "Lesson", icon: GraduationCap, cls: "border-major/40 text-major", hint: "what an incident taught us" },
};
export const SOURCE: Record<string, string> = { taught: "taught", watcher: "noticed by The Watcher", feedback: "from answer feedback", client: "from a teammate's PC", postmortem: "postmortem draft" };

export const CONFIDENCE: Record<Confidence, { label: string; cls: string; hint: string }> = {
  verified: { label: "verified", cls: "border-accent/50 text-accent", hint: "checked on the real system" },
  observed: { label: "observed", cls: "border-edge text-text/80", hint: "seen once, or read in a doc" },
  hypothesis: { label: "hypothesis", cls: "border-major/50 text-major", hint: "likely, not confirmed yet" },
};

function daysAgo(day: string): string {
  const d = Math.floor((Date.now() - Date.parse(`${day}T00:00:00Z`)) / 86_400_000);
  return Number.isNaN(d) ? day : d < 1 ? "today" : d < 60 ? `${d}d ago` : `${Math.round(d / 30)} months ago`;
}

function TrustLine({ it }: { it: Learned["items"][number] }) {
  const c = CONFIDENCE[(it.confidence ?? "observed") as Confidence] ?? CONFIDENCE.observed;
  return (
    <div className="mt-1 flex flex-wrap items-center gap-1">
      <span title={c.hint} className={cn("rounded border px-1 font-mono text-[9.5px]", c.cls)}>{c.label}</span>
      {(it.applies_to ?? []).length === 0
        ? <span className="font-mono text-[9.5px] text-muted" title="no scope given: true everywhere">everywhere</span>
        : (it.applies_to ?? []).map((a) => <span key={a} className="rounded border border-edge px-1 font-mono text-[9.5px] text-muted" title="applies to">{a}</span>)}
      {it.last_verified && (
        <span className={cn("ms-auto font-mono text-[9.5px]", it.stale ? "text-major" : "text-muted")}
              title={it.stale ? "not confirmed for a long time: check it still holds" : "last confirmed"}>
          {it.stale ? "re-check · " : "checked "}{daysAgo(it.last_verified)}
        </span>
      )}
    </div>
  );
}

export function KindBadge({ kind }: { kind: string }) {
  const k = KIND[kind] ?? { label: kind, icon: Lightbulb, cls: "border-edge text-muted" };
  return (
    <span className={cn("inline-flex shrink-0 items-center gap-1 rounded border px-1.5 py-px text-[11px]", k.cls)}>
      <k.icon size={10} />{k.label}
    </span>
  );
}

/** What The Watcher has learned (approved knowledge), plus a form to teach it something new. */
export function LearnedPanel({ data, isAdmin, onChange }: { data: Learned; isAdmin: boolean; onChange: () => void }) {
  const [kind, setKind] = useState<string>("");
  const [onlyStale, setOnlyStale] = useState(false);
  const [teaching, setTeaching] = useState(false);
  const canEdit = useCanEdit();
  const [retiring, setRetiring] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const items = data.items.filter((i) => (!kind || i.kind === kind) && (!onlyStale || i.stale));
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-1">
        <Chip on={!kind} onClick={() => setKind("")}>All {data.items.length}</Chip>
        {Object.keys(KIND).map((k) => (
          <Chip key={k} on={kind === k} onClick={() => setKind(kind === k ? "" : k)}>{KIND[k].label} {data.by_kind[k] ?? 0}</Chip>
        ))}
        {(data.stale ?? 0) > 0 && (
          <Chip on={onlyStale} onClick={() => setOnlyStale(!onlyStale)}>
            <span className="text-major">To re-check {data.stale}</span>
          </Chip>
        )}
      </div>
      <p className="font-mono text-[10px] text-muted">
        {data.pending} waiting for admin approval · {data.never_used} never used in an answer yet
      </p>

      {!canEdit ? null : teaching ? <TeachForm onDone={() => { setTeaching(false); onChange(); }} />
        : <Button size="sm" variant="outline" className="w-full" onClick={() => setTeaching(true)}><Plus size={12} />Teach The Watcher</Button>}

      <ul className="-mx-1 min-h-0 flex-1 space-y-1.5 overflow-y-auto px-1">
        {items.length === 0 && <li className="py-8 text-center text-xs text-muted">Nothing learned{kind ? ` of this kind` : ""} yet.</li>}
        {items.map((it) => (
          <li key={it.id} className="rounded-lg border border-edge bg-panel-2/60 px-2.5 py-2">
            <div className="flex items-center gap-1.5">
              <KindBadge kind={it.kind} />
              <span className="wrap-break-word font-mono text-[10px] text-muted">{SOURCE[it.source] ?? it.source}</span>
              <span className={cn("ms-auto shrink-0 font-mono text-[10px]", it.used_in_answers ? "text-accent" : "text-muted")}
                    title="answers that cited this">used {it.used_in_answers}×</span>
            </div>
            <p className="mt-1 text-[12.5px] leading-snug" dir="auto">{it.content}</p>
            <TrustLine it={it} />
            <div className="mt-1 flex flex-wrap items-center gap-1">
              {it.tags.map((t) => <span key={t} className="rounded bg-edge/60 px-1 font-mono text-[9.5px] text-muted">{t}</span>)}
              <span className="ms-auto font-mono text-[9.5px] text-muted" title={`approved by ${it.approved_by}`}>
                {it.taught_by}{it.approved_at ? <> · <Ago iso={it.approved_at} /></> : ""}
              </span>
              {isAdmin && retiring !== it.id && (
                <button title="Still true: re-checked now (resets the re-check clock)"
                        onClick={async () => { await api.verifyKnowledge(it.id).then(() => toast("Marked as still true")).catch(toastError("Could not mark it as re-checked")); onChange(); }}
                        className="rounded p-0.5 text-muted hover:bg-accent/10 hover:text-accent"><CheckCheck size={11} /></button>
              )}
              {isAdmin && retiring !== it.id && (
                <button title="Retire: take it out of the knowledge base" onClick={() => { setRetiring(it.id); setNote(""); }}
                        className="rounded p-0.5 text-muted hover:bg-crit/10 hover:text-crit"><Trash2 size={11} /></button>
              )}
            </div>
            {retiring === it.id && (
              <form className="mt-1.5 flex gap-1" onSubmit={async (e) => {
                e.preventDefault(); await api.retireKnowledge(it.id, note).then(() => { toast("Retired"); setRetiring(null); }).catch(toastError("Could not retire it")); onChange();
              }}>
                <input autoFocus value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why is it wrong or outdated?"
                       className="h-7 min-w-0 flex-1 rounded-md border border-edge bg-bg px-2 text-[11.5px] outline-none focus:border-crit/60" />
                <Button size="sm" variant="danger" type="submit">Retire</Button>
                <Button size="sm" variant="ghost" type="button" onClick={() => setRetiring(null)}><X size={12} /></Button>
              </form>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" onClick={onClick}
            className={cn("rounded-full border px-2 py-0.5 text-[10.5px] transition-colors",
              on ? "border-accent/60 bg-accent/10 text-accent" : "border-edge text-muted hover:text-text")}>
      {children}
    </button>
  );
}

function TeachForm({ onDone }: { onDone: () => void }) {
  const [content, setContent] = useState("");
  const [kind, setKind] = useState<LearnedKind>("fact");
  const [tags, setTags] = useState("");
  const [confidence, setConfidence] = useState<Confidence>("observed");
  const [scope, setScope] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");
  if (state === "sent") {
    return (
      <div className="rounded-lg border border-accent/40 bg-accent/5 px-3 py-2 text-[11.5px]">
        Sent for admin approval. Once approved it becomes part of what The Watcher knows and can cite.
        <div className="mt-1.5 flex justify-end"><Button size="sm" variant="ghost" onClick={onDone}>Done</Button></div>
      </div>
    );
  }
  return (
    <form className="space-y-1.5 rounded-lg border border-accent/30 bg-bg/40 p-2" onSubmit={async (e) => {
      e.preventDefault(); if (!content.trim()) return;
      setState("sending");
      const list = (s: string) => s.split(",").map((t) => t.trim()).filter(Boolean);
      try { await api.teach(content.trim(), kind, list(tags), confidence, list(scope)); setState("sent"); }
      catch { setState("error"); }
    }}>
      <div className="grid grid-cols-4 gap-1">
        {(Object.keys(KIND) as LearnedKind[]).map((k) => {
          const K = KIND[k];
          return (
            <button key={k} type="button" title={K.hint} onClick={() => setKind(k)}
                    className={cn("flex flex-col items-center gap-0.5 rounded-md border py-1 text-[10px]", kind === k ? K.cls + " bg-panel-2" : "border-edge text-muted")}>
              <K.icon size={12} />{K.label}
            </button>
          );
        })}
      </div>
      <textarea autoFocus dir="auto" value={content} onChange={(e) => setContent(e.target.value)} rows={3}
                placeholder={`A ${KIND[kind].label.toLowerCase()}: ${KIND[kind].hint}…`}
                className="w-full resize-y rounded-md border border-edge bg-bg px-2 py-1.5 text-[12.5px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
      <input value={scope} onChange={(e) => setScope(e.target.value)} placeholder="applies to, e.g. DC2, APIC 6.0 (empty = everywhere)"
             className="h-7 w-full rounded-md border border-edge bg-bg px-2 text-[11.5px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
      <div className="flex items-center gap-1">
        <span className="text-[10.5px] text-muted">How sure?</span>
        {(Object.keys(CONFIDENCE) as Confidence[]).map((c) => (
          <button key={c} type="button" title={CONFIDENCE[c].hint} onClick={() => setConfidence(c)}
                  className={cn("rounded border px-1.5 py-px font-mono text-[10px]", confidence === c ? CONFIDENCE[c].cls + " bg-panel-2" : "border-edge text-muted")}>
            {CONFIDENCE[c].label}
          </button>
        ))}
      </div>
      <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="tags, comma separated (optional)"
             className="h-7 w-full rounded-md border border-edge bg-bg px-2 text-[11.5px] outline-none placeholder:text-muted/60 focus:border-accent/60" />
      {state === "error" && <p className="text-[11px] text-crit">Couldn&apos;t send it. Try again.</p>}
      <div className="flex justify-end gap-1">
        <Button size="sm" variant="ghost" type="button" onClick={onDone}>Cancel</Button>
        <Button size="sm" type="submit" disabled={!content.trim() || state === "sending"}><Send size={12} />Teach</Button>
      </div>
    </form>
  );
}
