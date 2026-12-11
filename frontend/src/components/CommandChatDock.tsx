"use client";
import { forwardRef, useImperativeHandle, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { ChevronDown, ChevronUp, ClipboardList, Loader2, MessageSquare, RotateCcw, Send, Square } from "lucide-react";
import { api, streamChat, type Alert, type Citation, type Suggestion, type TraceEvent } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { AnswerFeedback } from "@/components/AnswerFeedback";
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

/** Example prompts built from what is happening now, not a fixed list. */
function livePrompts(alerts: Alert[], sugs: Suggestion[]): string[] {
  const out: string[] = [];
  const crit = alerts.find((a) => a.severity === "critical") ?? alerts[0];
  if (crit) out.push(`What's the impact of "${crit.title}" and what should I check first?`);
  const sug = sugs.find((s) => s.status === "open");
  if (sug) out.push(`Explain this finding and the safest fix: ${sug.title}`);
  out.push(GENERAL[Math.floor(Date.now() / 600_000) % GENERAL.length]);  // rotates every 10 min
  return out;
}

export const CommandChatDock = forwardRef<ChatDockHandle, { onTrace: (t: TraceEvent) => void; onThinking: (b: boolean) => void; alerts?: Alert[]; suggestions?: Suggestion[] }>(
  function CommandChatDock({ onTrace, onThinking, alerts = [], suggestions = [] }, ref) {
    const [msgs, setMsgs] = useState<Msg[]>([]);
    const [input, setInput] = useState("");
    const [mode, setMode] = useState<"ask" | "task">("ask");
    const [open, setOpen] = useState(true);
    const [busy, setBusy] = useState(false);
    const conv = useRef<string | null>(null);
    const abort = useRef<AbortController | null>(null);
    const scroller = useRef<HTMLDivElement>(null);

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
      <div className="shrink-0 rounded-xl border border-edge bg-panel/95 shadow-[0_-12px_40px_-24px_rgba(56,198,255,.35)]">
        {msgs.length > 0 && (
          <div className="flex items-center gap-2 border-b border-edge px-3.5 py-1.5">
            <span className="label">Conversation</span>
            <span className="font-mono text-[10px] text-muted">{Math.ceil(msgs.length / 2)} question{msgs.length > 2 ? "s" : ""}</span>
            <div className="ms-auto flex items-center gap-0.5">
              <Button variant="ghost" size="sm" disabled={busy} title="Start a new conversation"
                      onClick={() => { setMsgs([]); conv.current = null; }}><RotateCcw size={12} />New</Button>
              <Button variant="ghost" size="icon" className="h-7 w-7" title={open ? "Collapse" : "Expand"} onClick={() => setOpen(!open)}>
                {open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
              </Button>
            </div>
          </div>
        )}
        {open && msgs.length > 0 && (
          <div ref={scroller} className="max-h-[min(30vh,360px)] space-y-2.5 overflow-y-auto px-3.5 py-3">
            {msgs.map((m, i) => (
              <div key={i} className={cn("flex", m.role === "user" ? "justify-end" : "justify-start")}>
                <div className={cn("max-w-[min(85%,900px)] rounded-lg px-3 py-2 text-[13px] leading-relaxed",
                  m.role === "user" ? "bg-accent-2/12 text-text" : "border border-edge bg-panel-2")} dir="auto">
                  {m.role === "assistant" && m.pending && (m.trace?.length ?? 0) > 0 && (
                    <p className="mb-1 flex items-center gap-1.5 font-mono text-[10px] text-accent">
                      <Loader2 size={10} className="animate-spin" />{m.trace![m.trace!.length - 1].detail}
                    </p>
                  )}
                  <div className="prose-mamba"><ReactMarkdown>{m.content || (m.pending ? "…" : "")}</ReactMarkdown></div>
                  {m.error && (
                    <p className="mt-2 rounded border border-crit/40 bg-crit/10 px-2 py-1 font-mono text-[11px] text-crit">{m.error}</p>
                  )}
                  {m.citations && m.citations.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1 border-t border-edge pt-2">
                      {m.citations.map((c) => (
                        <span key={c.ref} title={`${c.title}\n\n${c.body.slice(0, 600)}`}
                              className={cn("cursor-help rounded border px-1.5 py-px font-mono text-[10px]",
                                c.kind === "doc" ? "border-info/40 text-info" : c.kind === "live" ? "border-accent/40 text-accent" : "border-major/40 text-major")}>
                          [{c.ref}] {c.title.length > 38 ? c.title.slice(0, 38) + "…" : c.title}
                        </span>
                      ))}
                    </div>
                  )}
                  {m.role === "assistant" && !m.pending && m.turnId && <AnswerFeedback turnId={m.turnId} />}
                </div>
              </div>
            ))}
          </div>
        )}
        {msgs.length === 0 && (
          <div className="flex flex-wrap items-center gap-1.5 px-3.5 pt-2.5">
            <span className="label me-1">Ask about</span>
            {examples.map((q) => (
              <button key={q} type="button" dir="auto" onClick={() => setInput(q)}
                      title={q} className="max-w-[28rem] truncate rounded-full border border-edge px-2.5 py-0.5 text-[11.5px] text-muted transition-colors hover:border-accent/50 hover:text-text">
                {q}
              </button>
            ))}
            <span className="ms-auto hidden font-mono text-[10px] text-muted 2xl:inline">עברית / English · read-only</span>
          </div>
        )}
        <form onSubmit={submit} className="flex items-end gap-2 p-2.5">
          <div className="flex h-9 shrink-0 items-center rounded-md border border-edge p-0.5">
            <button type="button" onClick={() => setMode("ask")} className={cn("flex items-center gap-1 rounded px-2 py-1 text-[11px]", mode === "ask" ? "bg-panel-2 text-accent" : "text-muted")}>
              <MessageSquare size={12} />Ask
            </button>
            <button type="button" onClick={() => setMode("task")} className={cn("flex items-center gap-1 rounded px-2 py-1 text-[11px]", mode === "task" ? "bg-panel-2 text-accent" : "text-muted")}>
              <ClipboardList size={12} />Assign
            </button>
          </div>
          <textarea
            value={input} onChange={(e) => setInput(e.target.value)} dir="auto" rows={1}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); (e.currentTarget.form as HTMLFormElement).requestSubmit(); } }}
            placeholder={mode === "ask" ? "Ask The Watcher… it checks live data and your premise before answering" : "Describe a read-only investigation for The Watcher…"}
            className="max-h-32 min-h-9 flex-1 resize-none rounded-md border border-edge bg-bg px-3 py-2 text-[13px] outline-none transition-colors placeholder:text-muted/60 focus:border-accent/70"
          />
          {busy ? (
            <Button type="button" variant="danger" onClick={() => abort.current?.abort()}><Square size={12} />Stop</Button>
          ) : (
            <Button type="submit" disabled={!input.trim()}><Send size={12} />{mode === "ask" ? "Ask" : "Assign"}</Button>
          )}
        </form>
      </div>
    );
  },
);
