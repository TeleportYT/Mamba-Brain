"use client";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { useCanEdit } from "@/lib/role";
import { ChevronDown, ChevronUp, ClipboardList, Loader2, MessageSquare, RotateCcw, Send, Square } from "lucide-react";
import { api, type Alert, type Citation, type Suggestion, type TraceEvent } from "@/lib/api";
import { addNote, askWatcher, newConversation, stopWatcher, useChat } from "@/lib/chatStore";
import { Button } from "@/components/ui/button";
import { AnswerFeedback } from "@/components/AnswerFeedback";
import { AnswerBody, CiteChip } from "@/components/AnswerBody";
import { BidiMarkdown } from "@/components/BidiMarkdown";
import { textDir } from "@/lib/bidi";
import { EvidenceViewer } from "@/components/EvidenceViewer";
import { cn } from "@/lib/utils";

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

/** Example prompts built from what is happening now, not a fixed list: a short label, the full question on click. */
function livePrompts(alerts: Alert[], sugs: Suggestion[], slot: number | null): { label: string; q: string }[] {
  const out: { label: string; q: string }[] = [];
  const crit = alerts.find((a) => a.severity === "critical") ?? alerts[0];
  if (crit) out.push({ label: `Impact of ${crit.title}`, q: `What's the impact of "${crit.title}" and what should I check first?` });
  const sug = sugs.find((s) => s.status === "open");
  if (sug) out.push({ label: sug.title, q: `Explain this finding and the safest fix: ${sug.title}` });
  if (slot !== null) out.push({ label: GENERAL_LABEL[slot % GENERAL.length], q: GENERAL[slot % GENERAL.length] });
  return out;
}

export const CommandChatDock = forwardRef<ChatDockHandle, { onTrace: (t: TraceEvent) => void; onThinking: (b: boolean) => void; onOpenChange?: (open: boolean) => void; alerts?: Alert[]; suggestions?: Suggestion[] }>(
  function CommandChatDock({ onThinking, onOpenChange, alerts = [], suggestions = [] }, ref) {
    const { msgs, busy } = useChat();
    const [input, setInput] = useState("");
    const [mode, setMode] = useState<"ask" | "task">("ask");
    const canEdit = useCanEdit();
    const [open, setOpen] = useState(true);
    const [opened, setOpened] = useState<Citation | null>(null);
    const scroller = useRef<HTMLDivElement>(null);

    const showing = open && msgs.length > 0;
    useEffect(() => { onOpenChange?.(showing); }, [showing, onOpenChange]);
    useEffect(() => { onThinking(busy); }, [busy, onThinking]);
    // follow the answer as it streams (and land on it when coming back from another page)
    const lastLen = msgs.at(-1)?.content.length ?? 0;
    useEffect(() => { scroller.current?.scrollTo({ top: 1e9 }); }, [msgs.length, lastLen, showing]);

    function ask(q: string) {
      setOpen(true);
      void askWatcher(q);
    }

    async function assign(q: string) {
      await api.createTask(q.split("\n")[0].slice(0, 120), q, "mamba");
      addNote(`📋 Task assigned to The Watcher: ${q}`, "Queued as a **read-only investigation**. The report will appear under **Tasks** (top bar) when done.");
    }

    useImperativeHandle(ref, () => ({ ask: (q: string) => { setMode("ask"); ask(q); } }));

    function submit(e: React.FormEvent) {
      e.preventDefault();
      const q = input; setInput("");
      if (mode === "ask") ask(q); else void assign(q);
    }

    // the general prompt rotates every 10 min; picked after mount, because the server's copy of this page is built
    // ahead of time and a clock-based pick there would not match the browser's (React hydration error #418)
    const [slot, setSlot] = useState<number | null>(null);
    useEffect(() => {
      const pick = () => setSlot(Math.floor(Date.now() / 600_000));
      pick();
      const t = setInterval(pick, 60_000);
      return () => clearInterval(t);
    }, []);
    const examples = livePrompts(alerts, suggestions, slot);

    return (
      <div className={cn("shrink-0 overflow-hidden rounded-lg border border-edge-2 bg-panel", showing && "flex min-h-[300px] flex-1 flex-col")}>
        {msgs.length > 0 && (
          <div className="flex items-center gap-2 border-b border-edge px-4 py-2">
            <span className="text-[13px] font-semibold">Conversation</span>
            <span className="text-[12px] text-muted">{Math.ceil(msgs.length / 2)} question{msgs.length > 2 ? "s" : ""}</span>
            <div className="ms-auto flex items-center gap-0.5">
              <Button variant="ghost" size="sm" disabled={busy} title="Start a new conversation"
                      onClick={newConversation}><RotateCcw size={12} />New</Button>
              <Button variant="ghost" size="icon" className="h-7 w-7" title={open ? "Collapse" : "Expand"} onClick={() => setOpen(!open)}>
                {open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
              </Button>
            </div>
          </div>
        )}
        {showing && (
          <div ref={scroller} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
            {msgs.map((m, i) => (
              <div key={i} className={cn("flex", m.role === "user" ? "justify-end" : "justify-start")}>
                <div className={cn("max-w-[min(88%,900px)] rounded-md px-3.5 py-2.5 text-[13.5px] leading-relaxed",
                  m.role === "user" ? "bg-panel-2 text-text" : "border border-edge")} dir={textDir(m.content) ?? "auto"}>
                  {m.role === "assistant" && m.pending && (m.trace?.length ?? 0) > 0 && (
                    <p className="mb-1 flex items-center gap-1.5 font-mono text-[10.5px] text-accent">
                      <Loader2 size={10} className="animate-spin" />{m.trace![m.trace!.length - 1].detail}
                    </p>
                  )}
                  {m.role === "assistant" && m.content
                    ? <AnswerBody content={m.content} citations={m.citations ?? []} onOpen={setOpened} />
                    : <div className="prose-mamba"><BidiMarkdown>{m.content || (m.pending ? "…" : "")}</BidiMarkdown></div>}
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
          <div className="flex items-start gap-2 border-b border-edge px-4 py-2.5">
            <span className="shrink-0 py-0.5 text-[12.5px] text-muted">Try</span>
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              {examples.map((e) => (
                <button key={e.q} type="button" dir="auto" onClick={() => setInput(e.q)} title={e.q}
                        className="min-w-0 wrap-break-word rounded border border-edge px-2 py-0.5 text-start text-[12.5px] text-text/80 transition-colors hover:border-edge-2 hover:text-text">
                  {e.label}
                </button>
              ))}
            </div>
          </div>
        )}
        <EvidenceViewer citation={opened} onClose={() => setOpened(null)} />
        <form onSubmit={submit}>
          <textarea
            value={input} onChange={(e) => setInput(e.target.value)} dir={textDir(input) ?? "auto"} rows={1}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); (e.currentTarget.form as HTMLFormElement).requestSubmit(); } }}
            placeholder={mode === "ask" ? "Ask The Watcher. It checks live data before answering" : "Describe a read-only investigation for The Watcher…"}
            className="block max-h-32 min-h-11 w-full resize-none bg-transparent px-4 py-3 text-[14px] outline-none placeholder:text-muted/70"
          />
          <div className="flex items-center gap-2 px-3 pb-3">
            <button type="button" onClick={() => setMode("ask")}
                    className={cn("flex h-8 items-center gap-1.5 rounded-md border px-3 text-[12.5px] transition-colors", mode === "ask" ? "border-edge-2 bg-panel-2 text-text" : "border-transparent text-muted hover:text-text")}>
              <MessageSquare size={13} />Ask
            </button>
            {canEdit && <button type="button" onClick={() => setMode("task")} title="Give The Watcher a read-only investigation; the report lands in Tasks"
                    className={cn("flex h-8 items-center gap-1.5 rounded-md border px-3 text-[12.5px] transition-colors", mode === "task" ? "border-edge-2 bg-panel-2 text-text" : "border-transparent text-muted hover:text-text")}>
              <ClipboardList size={13} />Assign task
            </button>}
            <span className="ms-2 hidden text-[12px] text-muted 2xl:inline">עברית / English · read-only</span>
            {busy ? (
              <Button type="button" variant="danger" className="ms-auto" onClick={stopWatcher}><Square size={12} />Stop</Button>
            ) : (
              <Button type="submit" className="ms-auto" disabled={!input.trim()}><Send size={13} />{mode === "ask" ? "Send" : "Assign"}</Button>
            )}
          </div>
        </form>
      </div>
    );
  },
);
