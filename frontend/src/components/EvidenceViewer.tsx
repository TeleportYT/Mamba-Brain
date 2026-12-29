"use client";
import { useEffect, useState } from "react";
import { FileSearch, FileText, Loader2, Pin, Radio, ShieldAlert } from "lucide-react";
import { api, type Citation, type Passage } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { FileViewer } from "@/components/chat/FileViewer";

const KIND = {
  doc: { label: "Team document", icon: FileText, cls: "text-info" },
  live: { label: "Live read-only state", icon: Radio, cls: "text-accent" },
  challenge: { label: "Automatic pre-flight check", icon: ShieldAlert, cls: "text-major" },
  file: { label: "Attached file, as The Watcher read it", icon: FileSearch, cls: "text-ok" },
} as const;

function where(meta: Record<string, unknown>): string {
  return ["heading", "page", "slide", "table"]
    .filter((k) => meta[k] !== undefined && meta[k] !== "" && meta[k] !== false)
    .map((k) => (meta[k] === true ? k : `${k} ${String(meta[k])}`))
    .join(" · ");
}

/** What an [S#] / [L#] / [C#] citation points at. For a document, the exact passage the answer used,
 *  highlighted between its neighbours, with the file it came from. */
export function EvidenceViewer({ citation, onClose, onPin }: {
  citation: Citation | null; onClose: () => void; onPin?: (c: Citation) => void;
}) {
  const [inFile, setInFile] = useState(false);
  useEffect(() => setInFile(!!citation?.source?.cited), [citation]);
  const [passage, setPassage] = useState<Passage | null>(null);
  const [err, setErr] = useState("");
  const chunkId = citation?.kind === "doc" ? Number(citation.source?.chunk_id ?? 0) : 0;

  useEffect(() => {
    setPassage(null); setErr("");
    if (!chunkId) return;
    let live = true;
    api.passage(chunkId, 1).then((p) => live && setPassage(p))
      .catch((e) => live && setErr(e instanceof Error ? e.message.replace(/^\{"detail":"|"\}$/g, "") : "failed"));
    return () => { live = false; };
  }, [chunkId]);

  if (!citation) return null;
  const fileId = citation.kind === "file" ? Number(citation.source?.attachment_id ?? 0) : 0;
  // a citation of a line opens the file at that line
  if (inFile && fileId) return <FileViewer id={fileId} line={Number(citation.source?.line) || undefined} onClose={onClose} />;
  const k = KIND[citation.kind];
  const Icon = k.icon;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent title={`[${citation.ref}] ${citation.title}`} side>
        <p className={`mb-3 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider ${k.cls}`}>
          <Icon size={13} />{k.label}
        </p>
        {(fileId > 0 || onPin) && (
          <div className="mb-3 flex gap-2">
            {fileId > 0 && <Button size="sm" variant="outline" onClick={() => setInFile(true)}><FileText size={12} />Open the file</Button>}
            {onPin && <Button size="sm" variant="outline" onClick={() => onPin(citation)}><Pin size={12} />Pin to the investigation</Button>}
          </div>
        )}
        {citation.kind !== "doc" && (
          <pre dir="auto" className="whitespace-pre-wrap rounded-md border border-edge bg-bg p-3 font-mono text-[12px] leading-relaxed text-text">
            {citation.body}
          </pre>
        )}
        {citation.kind === "doc" && (
          <div className="space-y-3">
            {passage?.document && (
              <div className="rounded-md border border-edge bg-bg px-3 py-2 text-[12px]">
                <p className="font-semibold text-text">{passage.document.title}</p>
                <p className="break-all font-mono text-[11px] text-muted">{passage.document.path}</p>
                <p className="mt-1 text-[11px] text-muted">
                  {passage.document.doc_type.toUpperCase()} · passage {passage.chunk.ordinal + 1} of {passage.document.chunk_count}
                  {where(passage.chunk.meta) && ` · ${where(passage.chunk.meta)}`}
                  {` · indexed ${new Date(passage.document.indexed_at).toLocaleDateString()}`}
                </p>
              </div>
            )}
            {!passage && !err && chunkId > 0 && <p className="flex items-center gap-2 text-[12px] text-muted"><Loader2 size={12} className="animate-spin" />Opening the passage…</p>}
            {(err || !chunkId) && (
              <>
                {err && <p className="text-[11px] text-crit">{err}. Showing the text the answer used.</p>}
                <div dir="auto" className="whitespace-pre-wrap rounded-md border-s-2 border-info bg-info/5 px-3 py-2 text-[13px] leading-relaxed">{citation.body}</div>
              </>
            )}
            {passage && (
              <div dir="auto" className="space-y-2 text-[13px] leading-relaxed">
                {passage.before.map((c) => <p key={c.id} className="whitespace-pre-wrap text-muted/70">{c.text}</p>)}
                <div data-testid="cited-passage" className="whitespace-pre-wrap rounded-md border-s-2 border-info bg-info/10 px-3 py-2 text-text">
                  {passage.chunk.text}
                </div>
                {passage.after.map((c) => <p key={c.id} className="whitespace-pre-wrap text-muted/70">{c.text}</p>)}
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
