"use client";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { ChevronDown, ChevronUp, ClipboardList, Loader2, MessageCircle, MessageSquare, RotateCcw, Send, Square } from "lucide-react";
import { api, streamChat, type Alert, type Citation, type Suggestion, type TraceEvent } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { AnswerFeedback } from "@/components/AnswerFeedback";
import { AnswerBody, CiteChip } from "@/components/AnswerBody";
import { EvidenceViewer } from "@/components/EvidenceViewer";
import { cn } from "@/lib/utils";

interface Msg { role: "user" | "assistant"; content: string; citations?: Citation[]; trace?: TraceEvent[]; pending?: boolean; error?: string; turnId?: number }
export interface ChatDockHandle { ask: (q: string) => void }

// Open questions that work any time; one is picked per visit so the dock doesn't feel scripted.
const GENERAL = [
  "What changed in the environment in the last hour?",
  "Which ACI sites have open faults right now?",
  "Summarize the current state of the fabric and load balancers",
  "Is anything close to breaking that isn't alerting yet?",
  "מה המצב הנוכחי של הסביבה?",
];

const GENERAL_LABEL = ["What changed in the last hour", "Sites with open faults", "State of fabric and load balancers", "Close to breaking, not alerting", "מצב הסביבה"];
const clip = (t: string, n = 34) => (t.length > n ? `${t.slice(0, n - 1).trimEnd()}…` : t);

/** Example prompts built from what is happening now, not a fixed list: a short label, the full question on click. */
function livePrompts(alerts: Alert[], sugs: Suggestion[]): { label: string; q: string }[] {
  const out: { label: string; q: string }[] = [];
  const crit = alerts.find((a) => a.severity === "critical") ?? alerts[0];
  if (crit) out.push({ label: `Impact of ${clip(crit.title)}`, q: `What's the impact of "${crit.title}" and what should I check first?` });
  const sug = sugs.find((s) => s.status === "open");
  if (sug) out.push({ label: clip(sug.title, 38), q: `Explain this finding and the safest fix: ${sug.title}` });
  const g = Math.floor(Date.now() / 600_000) % GENERAL.length;  // rotates every 10 min
  out.push({ label: GENERAL_LABEL[g], q: GENERAL[g] });
  return out;
}

export const CommandChatDock = forwardRef<ChatDockHandle, { onTrace: (t: TraceEvent) => void; onThinking: (b: boolean) => void; onOpenChange?: (open: boolean) => void; alerts?: Alert[]; suggestions?: Suggestion[] }>(
  function CommandChatDock({ onTrace, onThinking, onOpenChange, alerts = [], suggestions = [] }, ref) {
    const [msgs, setMsgs] = useState<Msg[]>([]);
    const [input, setInput] = useState("");
    const [mode, setMode] = useState<"ask" | "task">("ask");
    const [open, setOpen] = useState(true);
    const [busy, setBusy] = useState(false);
    const [opened, setOpened] = useState<Citation | null>(null);
    const conv = useRef<string | null>(null);
    const abort = useRef<AbortController | null>(null);
    const scroller = useRef<HTMLDivElement>(null);

    const showing = open && msgs.length > 0;
    useEffect(() => { onOpenChange?.(showing); }, [showing, onOpenChange]);

    const patchLast = (fn: (m: Msg) => Msg) =>
      setMsgs((prev) => prev.map((m, i) => (i === prev.length - 1 ? fn(m) : m)));

    async function ask(q: string) {
      if (!q.trim() || busy) return;
      setOpen(true);
      setBusy(true); onThinking(true);
      setMsgs((m) => [...m, { role: "user", content: q }, { role: "assistant", content: "", trace: [], pending: true }]);
      abort.current = new AbortController();
      try {
        await streamChat(q, conv.current, (ev) => {
          if (ev.type === "meta") conv.current = ev.conversation_id;
          else if (ev.type === "trace") { onTrace(ev); patchLast((m) => ({ ...m, trace: [...(m.trace ?? []), ev] })); }
          else if (ev.type === "citations") patchLast((m) => ({ ...m, citations: ev.citations }));
          else if (ev.type === "token") patchLast((m) => ({ ...m, content: m.content + ev.text }));
          else if (ev.type === "error") patchLast((m) => ({ ...m, error: ev.message }));
          else if (ev.type === "done") patchLast((m) => ({ ...m, pending: false }));
          else if (ev.type === "saved") patchLast((m) => ({ ...m, turnId: ev.turn_id }));
          scroller.current?.scrollTo({ top: 1e9 });
        }, abort.current.signal);
      } catch (e) {
        const msg = (e as Error).message;
        const friendly = /load failed|failed to fetch|networkerror/i.test(msg)
          ? "Lost the connection to The Watcher mid-answer. Check `docker compose logs backend`."
          : msg;
        patchLast((m) => ({ ...m, pending: false, error: friendly }));
      } finally {
        setBusy(false); onThinking(false);
      }
    }

    async function assign(q: string) {
      await api.createTask(q.split("\n")[0].slice(0, 120), q, "mamba");
      setMsgs((m) => [...m, { role: "user", content: `📋 Task assigned to The Watcher: ${q}` },
        { role: "assistant", content: "Queued as a **read-only investigation**. The report will appear under **Tasks** (top bar) when done." }]);
    }

    useImperativeHandle(ref, () => ({ ask: (q: string) => { setMode("ask"); void ask(q); } }));

    function submit(e: React.FormEvent) {
      e.preventDefault();
      const q = input; setInput("");
      if (mode === "ask") void ask(q); else void assign(q);
    }

    const examples = livePrompts(alerts, suggestions);

    return (
      <div className="shrink-0 overflow-hidden rounded-2xl border border-edge-2/80 bg-panel/90 shadow-[0_0_0_1px_rgba(56,198,255,.04),0_-12px_40px_-24px_rgba(56,198,255,.35)]">
        {msgs.length > 0 && (
          <div className="flex items-center gap-2 border-b border-edge px-4 py-2">
            <MessageCircle size={14} className="text-accent" />
            <span className="text-[13px] font-semibold">Conversation</span>
            <span className="font-mono text-[11px] text-muted">{Math.ceil(msgs.length / 2)} question{msgs.length > 2 ? "s" : ""}</span>
            <div className="ms-auto flex items-center gap-0.5">
              <Button variant="ghost" size="sm" disabled={busy} title="Start a new conversation"
                      onClick={() => { setMsgs([]); conv.current = null; }}><RotateCcw size={12} />New</Button>
              <Button variant="ghost" size="icon" className="h-7 w-7" title={open ? "Collapse" : "Expand"} onClick={() => setOpen(!open)}>
                {open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
              </Button>
            </div>
          </div>
        )}
        {showing && (
          <div ref={scroller} className="max-h-[min(46vh,560px)] space-y-3 overflow-y-auto px-4 py-3">
            {msgs.map((m, i) => (
              <div key={i} className={cn("flex", m.role === "user" ? "justify-end" : "justify-start")}>
                <div className={cn("max-w-[min(88%,900px)] rounded-xl px-3.5 py-2.5 text-[13.5px] leading-relaxed",
                  m.role === "user" ? "bg-accent-2/15 text-text" : "border border-edge bg-panel-2")} dir="auto">
                  {m.role === "assistant" && m.pending && (m.trace?.length ?? 0) > 0 && (
                    <p className="mb-1 flex items-center gap-1.5 font-mono text-[10.5px] text-accent">
                      <Loader2 size={10} className="animate-spin" />{m.trace![m.trace!.length - 1].detail}
                    </p>
                  )}
                  {m.role === "assistant" && m.content
                    ? <AnswerBody content={m.content} citations={m.citations ?? []} onOpen={setOpened} />
                    : <div className="prose-mamba"><ReactMarkdown>{m.content || (m.pending ? "…" : "")}</ReactMarkdown></div>}
                  {m.error && (
                    <p className="mt-2 rounded border border-crit/40 bg-crit/10 px-2 py-1 font-mono text-[11px] text-crit">{m.error}</p>
                  )}
                  {m.citations && m.citations.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1 border-t border-edge pt-2">
                      {m.citations.map((c) => <CiteChip key={c.ref} c={c} onOpen={setOpened} long />)}
                    </div>
                  )}
                  {m.role === "assistant" && !m.pending && m.turnId && <AnswerFeedback turnId={m.turnId} />}
                </div>
              </div>
            ))}
          </div>
        )}
        {msgs.length === 0 && (
          <div className="flex items-center gap-2 overflow-hidden border-b border-edge px-4 py-2.5">
            <MessageCircle size={14} className="shrink-0 text-muted" />
            <span className="shrink-0 text-[13px] font-semibold">Ask about:</span>
            <div className="flex min-w-0 items-center gap-1 overflow-hidden">
              {examples.map((e, i) => (
                <span key={e.q} className="flex min-w-0 items-center gap-1">
                  {i > 0 && <span className="text-muted/50">•</span>}
                  <button type="button" dir="auto" onClick={() => setInput(e.q)} title={e.q}
                          className="min-w-0 truncate rounded px-1 text-[13px] text-text/75 transition-colors hover:text-accent">
                    {e.label}
                  </button>
                </span>
              ))}
            </div>
          </div>
        )}
        <EvidenceViewer citation={opened} onClose={() => setOpened(null)} />
        <form onSubmit={submit}>
          <textarea
            value={input} onChange={(e) => setInput(e.target.value)} dir="auto" rows={1}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); (e.currentTarget.form as HTMLFormElement).requestSubmit(); } }}
            placeholder={mode === "ask" ? "Ask The Watcher… it checks live data and your premise before answering" : "Describe a read-only investigation for The Watcher…"}
            className="block max-h-32 min-h-11 w-full resize-none bg-transparent px-4 py-3 text-[14px] outline-none placeholder:text-muted/70"
          />
          <div className="flex items-center gap-2 px-3 pb-3">
            <button type="button" onClick={() => setMode("ask")}
                    className={cn("flex h-8 items-center gap-1.5 rounded-lg border px-3 text-[12.5px] transition-colors", mode === "ask" ? "border-accent/50 bg-accent/10 text-accent" : "border-edge text-text/75 hover:border-edge-2")}>
              <MessageSquare size={13} />Ask
            </button>
            <button type="button" onClick={() => setMode("task")} title="Give The Watcher a read-only investigation; the report lands in Tasks"
                    className={cn("flex h-8 items-center gap-1.5 rounded-lg border px-3 text-[12.5px] transition-colors", mode === "task" ? "border-accent/50 bg-accent/10 text-accent" : "border-edge text-text/75 hover:border-edge-2")}>
              <ClipboardList size={13} />Assign Task
            </button>
            <span className="ms-2 hidden font-mono text-[11px] text-muted 2xl:inline">עברית / English · read-only</span>
            {busy ? (
              <Button type="button" variant="danger" className="ms-auto" onClick={() => abort.current?.abort()}><Square size={12} />Stop</Button>
            ) : (
              <Button type="submit" variant="soft" className="ms-auto" disabled={!input.trim()}><Send size={13} />{mode === "ask" ? "Send" : "Assign"}</Button>
            )}
          </div>
        </form>
      </div>
    );
  },
);
