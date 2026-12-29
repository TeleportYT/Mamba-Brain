"use client";
import { useRef, useState } from "react";
import { FileImage, FileText, FileType, Loader2, Paperclip, TriangleAlert, Waypoints, X } from "lucide-react";
import type { AttachedFile } from "@/lib/api";
import { useChat, type Chat, type Draft } from "@/lib/chatStore";
import { cn } from "@/lib/utils";

const ICON = { text: FileText, capture: Waypoints, image: FileImage, document: FileType };

function size(n: number) {
  return n < 1000 ? `${n} B` : n < 1e6 ? `${Math.round(n / 1000)} KB` : `${(n / 1e6).toFixed(1)} MB`;
}
export function fileFacts(f: AttachedFile) {
  const what = { text: "Text", capture: "Packet capture", image: "Picture", document: "Document" }[f.kind];
  return `${what}, ${size(f.size_bytes)}${f.lines && f.kind !== "image" && f.kind !== "capture" ? `, ${f.lines.toLocaleString()} lines` : ""}`;
}

/** A file that belongs to a question. */
export function FileChip({ f, onOpen }: { f: AttachedFile; onOpen: (f: AttachedFile) => void }) {
  const Icon = ICON[f.kind] ?? FileText;
  return (
    <button type="button" onClick={() => onOpen(f)} title={`${fileFacts(f)}. Click to open`}
            className="flex min-w-0 items-center gap-1.5 rounded border border-edge-2 bg-panel px-2 py-1 text-start text-[12.5px] text-text/85 transition-colors hover:border-accent/60 hover:text-text">
      <Icon size={13} className="shrink-0 text-muted" />
      <bdi className="wrap-anywhere">{f.name}</bdi>
      {f.warning && <TriangleAlert size={12} className="shrink-0 text-warn" aria-label={f.warning} />}
    </button>
  );
}

function DraftChip({ d, onRemove, onOpen }: { d: Draft; onRemove: () => void; onOpen: (f: AttachedFile) => void }) {
  const Icon = d.file ? ICON[d.file.kind] ?? FileText : FileText;
  const note = d.state === "reading" ? "Reading…" : d.state === "failed" ? d.error : d.file?.warning;
  return (
    <div className={cn("flex min-w-0 max-w-full items-start gap-1.5 rounded border px-2 py-1 text-[12.5px]",
                       d.state === "failed" ? "border-crit/40" : "border-edge-2")}>
      {d.state === "reading" ? <Loader2 size={13} className="mt-0.5 shrink-0 animate-spin text-muted" />
        : <Icon size={13} className="mt-0.5 shrink-0 text-muted" />}
      <span className="min-w-0">
        <button type="button" disabled={!d.file} onClick={() => d.file && onOpen(d.file)} className="text-start enabled:hover:underline">
          <bdi className="wrap-anywhere">{d.name}</bdi>
        </button>
        {d.file && <span className="ms-1.5 text-muted">{fileFacts(d.file)}</span>}
        {note && <span className={cn("block text-[12px]", d.state === "failed" ? "text-crit" : d.file ? "text-warn" : "text-muted")}>{note}</span>}
      </span>
      <button type="button" onClick={onRemove} aria-label={`Remove ${d.name}`} className="mt-0.5 shrink-0 text-muted hover:text-text"><X size={13} /></button>
    </div>
  );
}

/** Dropping, pasting and picking files for a chat. Spread `zone` on the box that accepts a drop. */
export function useAttach(chat: Chat, enabled = true) {
  const { drafts } = useChat(chat);
  const picker = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const depth = useRef(0);
  const holdsFiles = (e: React.DragEvent) => enabled && Array.from(e.dataTransfer.types).includes("Files");
  const zone = {
    onDragEnter: (e: React.DragEvent) => { if (holdsFiles(e)) { e.preventDefault(); depth.current++; setOver(true); } },
    onDragOver: (e: React.DragEvent) => { if (holdsFiles(e)) e.preventDefault(); },
    onDragLeave: (e: React.DragEvent) => { if (holdsFiles(e) && --depth.current <= 0) { depth.current = 0; setOver(false); } },
    onDrop: (e: React.DragEvent) => {
      if (!holdsFiles(e)) return;
      e.preventDefault(); depth.current = 0; setOver(false);
      // a folder arrives as an entry that can't be read: leave it out
      const items = Array.from(e.dataTransfer.items).filter((i) => i.kind === "file" && !i.webkitGetAsEntry?.()?.isDirectory);
      chat.attach(items.flatMap((i) => { const f = i.getAsFile(); return f ? [f] : []; }));
    },
  };
  const onPaste = (e: React.ClipboardEvent) => {
    const files = Array.from(e.clipboardData.files);
    // copying cells from Excel puts a picture next to the text: the text is what was meant
    if (!enabled || !files.length || e.clipboardData.getData("text/plain")) return;
    e.preventDefault();
    const at = new Date().toTimeString().slice(0, 8).replace(/:/g, "-");
    chat.attach(files.map((f) => (/^image\.\w+$/.test(f.name) ? new File([f], `screenshot ${at}.${f.name.split(".").pop()}`, { type: f.type }) : f)));
  };
  const button = (
    <>
      <input ref={picker} type="file" multiple hidden data-testid="attach-input"
             onChange={(e) => { chat.attach(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
      <button type="button" onClick={() => picker.current?.click()} title="Attach logs, show tech, captures, screenshots or documents. You can also drop or paste them here."
              className="flex h-8 items-center gap-1.5 rounded-md border border-transparent px-3 text-[12.5px] text-muted transition-colors hover:text-text">
        <Paperclip size={13} />Attach
      </button>
    </>
  );
  const chips = (onOpen: (f: AttachedFile) => void) => drafts.length > 0 && (
    <div className="flex flex-wrap gap-1.5 px-3 pt-3">
      {drafts.map((d) => <DraftChip key={d.key} d={d} onOpen={onOpen} onRemove={() => chat.detach(d)} />)}
    </div>
  );
  const overlay = over && (
    <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center rounded-lg border-2 border-dashed border-accent bg-panel/90 text-[14px] text-text">
      Drop files for The Watcher to read
    </div>
  );
  return { zone, onPaste, button, chips, overlay, reading: drafts.some((d) => d.state === "reading") };
}
