"use client";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { useCanEdit } from "@/lib/role";
import Link from "next/link";
import { ChevronDown, ChevronUp, ClipboardList, FolderOpen, FolderPlus, MessageSquare, RotateCcw, Send, Square } from "lucide-react";
import { api, type Alert, type AttachedFile, type Citation, type Suggestion, type TraceEvent } from "@/lib/api";
import { mainChat, useChat } from "@/lib/chatStore";
import { toast, toastError } from "@/lib/toast";
import { Button } from "@/components/ui/button";
import { FileViewer } from "@/components/chat/FileViewer";
import { useAttach } from "@/components/chat/files";
import { Messages } from "@/components/chat/Messages";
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
    const { msgs, busy, conv, caseId } = useChat();
    const [input, setInput] = useState("");
    const [mode, setMode] = useState<"ask" | "task">("ask");
    const canEdit = useCanEdit();
    const [open, setOpen] = useState(true);
    const [opened, setOpened] = useState<Citation | null>(null);
    const [file, setFile] = useState<AttachedFile | null>(null);
    const [saving, setSaving] = useState(false);
    const attach = useAttach(mainChat, mode === "ask");
    const scroller = useRef<HTMLDivElement>(null);

    const showing = open && msgs.length > 0;
    useEffect(() => { onOpenChange?.(showing); }, [showing, onOpenChange]);
    useEffect(() => { onThinking(busy); }, [busy, onThinking]);
    // follow the answer as it streams (and land on it when coming back from another page)
    const lastLen = msgs.at(-1)?.content.length ?? 0;
    useEffect(() => { scroller.current?.scrollTo({ top: 1e9 }); }, [msgs.length, lastLen, showing]);

    function ask(q: string) {
      setOpen(true);
      void mainChat.ask(q);
    }

    async function assign(q: string) {
      await api.createTask(q.split("\n")[0].slice(0, 120), q, "mamba");
      mainChat.note(`📋 Task assigned to The Watcher: ${q}`, "Queued as a **read-only investigation**. The report will appear under **Tasks** (top bar) when done.");
    }

    async function saveCase() {
      if (!conv) return;
      setSaving(true);
      try {
        const c = await api.createCase({ conversation_id: conv });
        mainChat.setCase(c.id);
        toast(`Saved as investigation #${c.id}. The whole team can open it now.`);
      } catch (e) { toastError("Could not save")(e); } finally { setSaving(false); }
    }

    useImperativeHandle(ref, () => ({ ask: (q: string) => { setMode("ask"); ask(q); } }));

    function submit(e: React.FormEvent) {
      e.preventDefault();
      if (!input.trim() || (mode === "ask" && (busy || attach.reading))) return;  // keep what was typed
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
      <div {...attach.zone} className={cn("relative shrink-0 overflow-hidden rounded-lg border border-edge-2 bg-panel", showing && "flex min-h-[300px] flex-1 flex-col")}>
        {attach.overlay}
        {msgs.length > 0 && (
          <div className="flex items-center gap-2 border-b border-edge px-4 py-2">
            <span className="text-[13px] font-semibold">Conversation</span>
            <span className="text-[12px] text-muted">{Math.ceil(msgs.length / 2)} question{msgs.length > 2 ? "s" : ""}</span>
            <div className="ms-auto flex items-center gap-0.5">
              {caseId ? (
                <Button asChild variant="ghost" size="sm" title="Open it with its evidence, notes and conclusion">
                  <Link href={`/investigations?id=${caseId}`}><FolderOpen size={12} />Investigation #{caseId}</Link>
                </Button>
              ) : canEdit && conv && msgs.some((m) => m.turnId) && (
                <Button variant="ghost" size="sm" disabled={busy || saving} onClick={saveCase}
                        title="Keep this conversation as an investigation the whole team can read and continue">
                  <FolderPlus size={12} />Save as investigation
                </Button>
              )}
              <Button variant="ghost" size="sm" disabled={busy} title="Start a new conversation"
                      onClick={() => mainChat.reset()}><RotateCcw size={12} />New</Button>
              <Button variant="ghost" size="icon" className="h-7 w-7" title={open ? "Collapse" : "Expand"} onClick={() => setOpen(!open)}>
                {open ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
              </Button>
            </div>
          </div>
        )}
        {showing && (
          <div ref={scroller} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
            <Messages msgs={msgs} onCite={(c) => setOpened(c)} onFile={setFile} />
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
        {file && <FileViewer id={file.id} onClose={() => setFile(null)} />}
        <form onSubmit={submit}>
          {mode === "ask" && attach.chips(setFile)}
          <textarea
            value={input} onChange={(e) => setInput(e.target.value)} dir={textDir(input) ?? "auto"} rows={1} onPaste={attach.onPaste}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); (e.currentTarget.form as HTMLFormElement).requestSubmit(); } }}
            placeholder={mode === "ask" ? "Ask The Watcher about the environment, or about anything it has read" : "Describe a read-only investigation for The Watcher…"}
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
            {mode === "ask" && attach.button}
            <span className="ms-2 hidden text-[12px] text-muted 2xl:inline">עברית / English · read-only</span>
            {busy ? (
              <Button type="button" variant="danger" className="ms-auto" onClick={() => mainChat.stop()}><Square size={12} />Stop</Button>
            ) : (
              <Button type="submit" className="ms-auto" disabled={!input.trim() || (mode === "ask" && attach.reading)}><Send size={13} />{mode === "ask" ? "Send" : "Assign"}</Button>
            )}
          </div>
        </form>
      </div>
    );
  },
);
