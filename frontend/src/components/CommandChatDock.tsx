"use client";
import { forwardRef, useImperativeHandle, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { ChevronDown, ChevronUp, ClipboardList, Loader2, MessageSquare, Send, Square } from "lucide-react";
import { api, streamChat, type Citation, type TraceEvent } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

interface Msg { role: "user" | "assistant"; content: string; citations?: Citation[]; trace?: TraceEvent[]; pending?: boolean; error?: string }
export interface ChatDockHandle { ask: (q: string) => void }

export const CommandChatDock = forwardRef<ChatDockHandle, { onTrace: (t: TraceEvent) => void; onThinking: (b: boolean) => void }>(
  function CommandChatDock({ onTrace, onThinking }, ref) {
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
          scroller.current?.scrollTo({ top: 1e9 });
        }, abort.current.signal);
      } catch (e) {
        const msg = (e as Error).message;
        const friendly = /load failed|failed to fetch|networkerror/i.test(msg)
          ? "Lost the connection to Mamba mid-answer. Check `docker compose logs backend`."
          : msg;
        patchLast((m) => ({ ...m, pending: false, error: friendly }));
      } finally {
        setBusy(false); onThinking(false);
      }
    }

    async function assign(q: string) {
      await api.createTask(q.split("\n")[0].slice(0, 120), q, "mamba");
      setMsgs((m) => [...m, { role: "user", content: `📋 Task assigned to Mamba: ${q}` },
        { role: "assistant", content: "Queued as a **read-only investigation**. The report will appear under **Tasks** (top bar) when done." }]);
    }

    useImperativeHandle(ref, () => ({ ask: (q: string) => { setMode("ask"); void ask(q); } }));

    function submit(e: React.FormEvent) {
      e.preventDefault();
      const q = input; setInput("");
      if (mode === "ask") void ask(q); else void assign(q);
    }

    return (
      <div className="rounded-xl border border-edge bg-panel/95 shadow-[0_-10px_40px_-20px_rgba(46,230,166,.35)]">
        <div className="flex items-center justify-between border-b border-edge px-4 py-2">
          <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Chat, Ask, and Assign Tasks</span>
          <div className="flex items-center gap-2">
            <span className="font-mono text-[10px] text-muted">עברית / English · read-only</span>
            <Button variant="ghost" size="icon" onClick={() => setOpen(!open)}>{open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}</Button>
          </div>
        </div>
        {open && (
          <div ref={scroller} className="max-h-[38vh] space-y-3 overflow-y-auto px-4 py-3">
            {msgs.length === 0 && (
              <p className="text-xs text-muted">
                Try: <em>&quot;Can I remove a member from pool-payments tonight?&quot;</em> or <em dir="rtl">&quot;האם EPG_WEB יכול להגיע ל-EPG_DB?&quot;</em>
              </p>
            )}
            {msgs.map((m, i) => (
              <div key={i} className={cn("flex", m.role === "user" ? "justify-end" : "justify-start")}>
                <div className={cn("max-w-[85%] rounded-lg px-3 py-2 text-sm",
                  m.role === "user" ? "bg-accent-2/15 text-text" : "border border-edge bg-panel-2")} dir="auto">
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
                </div>
              </div>
            ))}
          </div>
        )}
        <form onSubmit={submit} className="flex items-end gap-2 border-t border-edge p-3">
          <div className="flex rounded-md border border-edge p-0.5">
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
            placeholder={mode === "ask" ? "Ask Mamba… it will verify your premise before answering" : "Describe a read-only investigation for Mamba…"}
            className="max-h-32 min-h-9 flex-1 resize-none rounded-md border border-edge bg-bg px-3 py-2 text-sm outline-none placeholder:text-muted/60 focus:border-accent"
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
