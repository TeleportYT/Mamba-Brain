"use client";
import { FileText, FolderOpen, Globe, Server } from "lucide-react";
import type { SourceKind } from "@/lib/api";

/** The API answers errors as {"detail": "..."}: show just the sentence. */
export function errText(e: unknown) {
  const m = e instanceof Error ? e.message : String(e);
  try { const d = JSON.parse(m).detail; return typeof d === "string" ? d : m; } catch { return m; }
}

export const input = "h-9 w-full rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent";

export function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block space-y-1">
      <span className="text-[12.5px] font-medium">{label}</span>
      {children}
      {hint && <span className="block text-[12px] text-muted">{hint}</span>}
    </label>
  );
}

export const KIND: Record<SourceKind, { label: string; add: string; icon: typeof Server; blurb: string }> = {
  smb: { label: "Windows share", add: "Windows share", icon: Server,
    blurb: "A file share or DFS path, read with a read-only account. Browse it and tick the folders to read." },
  folder: { label: "Server folder", add: "Server folder", icon: FolderOpen,
    blurb: "A folder on the Mamba server, such as the import folder. Good for Confluence exports and files brought in by hand." },
  confluence: { label: "Confluence", add: "Confluence", icon: Globe,
    blurb: "A Confluence Server or Data Center, read through its REST API with a read-only token. Tick the spaces to read." },
};

export function DocIcon() {
  return <FileText size={13} className="shrink-0 text-muted" />;
}

export function plural(n: number, one: string, many = `${one}s`) {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}
