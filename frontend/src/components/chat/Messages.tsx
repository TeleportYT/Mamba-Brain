"use client";
import { Loader2 } from "lucide-react";
import type { AttachedFile, Citation } from "@/lib/api";
import type { Msg } from "@/lib/chatStore";
import { AnswerBody, CiteChip } from "@/components/AnswerBody";
import { AnswerFeedback } from "@/components/AnswerFeedback";
import { BidiMarkdown } from "@/components/BidiMarkdown";
import { FileChip } from "@/components/chat/files";
import { Ago } from "@/components/ui/ago";
import { textDir } from "@/lib/bidi";
import { cn } from "@/lib/utils";

/** The questions and answers of a conversation, on Mission Control and in a saved investigation. */
export function Messages({ msgs, onCite, onFile, me }: {
  msgs: Msg[]; onCite: (c: Citation, m: Msg) => void; onFile: (f: AttachedFile) => void; me?: string;
}) {
  return msgs.map((m, i) => (
    <div key={i} className={cn("flex flex-col", m.role === "user" ? "items-end" : "items-start")}>
      {m.role === "user" && m.user && (
        <span className="mb-1 text-[12px] text-muted">{m.user === me ? "You" : m.user} <Ago iso={m.at} /></span>
      )}
      <div className={cn("max-w-[min(88%,900px)] rounded-md px-3.5 py-2.5 text-[13.5px] leading-relaxed",
        m.role === "user" ? "bg-panel-2 text-text" : "border border-edge")} dir={textDir(m.content) ?? "auto"}>
        {m.role === "assistant" && m.pending && (m.trace?.length ?? 0) > 0 && (
          <p className="mb-1 flex items-center gap-1.5 font-mono text-[10.5px] text-accent">
            <Loader2 size={10} className="animate-spin" />{m.trace![m.trace!.length - 1].detail}
          </p>
        )}
        {m.role === "assistant" && m.content
          ? <AnswerBody content={m.content} citations={m.citations ?? []} onOpen={(c) => onCite(c, m)} />
          : <div className="prose-mamba"><BidiMarkdown>{m.content || (m.pending ? "…" : "")}</BidiMarkdown></div>}
        {m.files && m.files.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5">{m.files.map((f) => <FileChip key={f.id} f={f} onOpen={onFile} />)}</div>
        )}
        {m.error && (
          <p className="mt-2 rounded border border-crit/40 bg-crit/10 px-2 py-1 font-mono text-[11px] text-crit">{m.error}</p>
        )}
        {m.citations && m.citations.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1 border-t border-edge pt-2">
            {m.citations.map((c) => <CiteChip key={c.ref} c={c} onOpen={(x) => onCite(x, m)} long />)}
          </div>
        )}
        {m.role === "assistant" && !m.pending && m.turnId && <AnswerFeedback turnId={m.turnId} />}
      </div>
    </div>
  ));
}
