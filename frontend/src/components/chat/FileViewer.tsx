"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Download, Loader2, Search } from "lucide-react";
import { api, attachmentBlob, type FilePage } from "@/lib/api";
import { errorText, toastError } from "@/lib/toast";
import { fileFacts } from "@/components/chat/files";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { useCanEdit } from "@/lib/role";
import { cn } from "@/lib/utils";

const CONTEXT = 12;

/** An attached file as The Watcher reads it (secrets blanked), searchable, opened at a cited line. */
export function FileViewer({ id, line, onClose }: { id: number; line?: number; onClose: () => void }) {
  const canEdit = useCanEdit();
  const [page, setPage] = useState<FilePage | null>(null);
  const [err, setErr] = useState("");
  const [find, setFind] = useState("");
  const [searched, setSearched] = useState("");
  const [picture, setPicture] = useState("");
  const [mark, setMark] = useState(line);
  const marked = useRef<HTMLDivElement>(null);
  const latest = useRef(0);

  const load = useCallback((p: { find?: string; from_line?: number }, add = false) => {
    const mine = ++latest.current;
    setErr("");
    api.attachment(id, p).then((r) => {
      if (mine !== latest.current) return;
      setSearched(p.find ?? "");
      setPage((old) => (add && old ? { ...r, rows: [...old.rows, ...r.rows] } : r));
    }).catch((e) => { if (mine === latest.current) setErr(errorText(e)); });
  }, [id]);

  useEffect(() => { setMark(line); load({ from_line: Math.max(1, (line ?? 1) - CONTEXT) }); }, [load, line]);
  useEffect(() => { marked.current?.scrollIntoView({ block: "center" }); }, [page, mark]);

  const isPicture = page?.file.kind === "image";
  useEffect(() => {
    if (!isPicture) return;
    let live = true;
    // a data: URL, because the page's security policy allows pictures only from this site or inline
    attachmentBlob(id).then((b) => {
      const r = new FileReader();
      r.onload = () => { if (live) setPicture(String(r.result)); };
      r.readAsDataURL(b);
    }).catch((e) => { if (live) setErr(errorText(e)); });
    return () => { live = false; };
  }, [id, isPicture]);

  async function download() {
    const url = URL.createObjectURL(await attachmentBlob(id));
    Object.assign(document.createElement("a"), { href: url, download: page?.file.name ?? "file" }).click();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  }
  function jump(n: number) { setFind(""); setMark(n); load({ from_line: Math.max(1, n - CONTEXT) }); }

  const f = page?.file;
  const last = page?.rows.at(-1)?.n ?? 0;
  const more = !!page && page.rows.length >= 400 && (searched ? page.rows.length < (page.matches ?? 0) : last < page.file.lines);
  const firstRow = page?.rows[0]?.n ?? 1;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent title={f?.name ?? "Attached file"} side>
        {!page && !err && <p className="flex items-center gap-2 text-[13px] text-muted"><Loader2 size={13} className="animate-spin" />Opening the file…</p>}
        {err && <p className="text-[13px] text-crit">{err}</p>}
        {f && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[12.5px] text-muted">
              <span>{fileFacts(f)}, attached by {f.created_by}</span>
              {(canEdit || isPicture) && (
                <Button size="sm" variant="outline" className="ms-auto" onClick={() => download().catch(toastError("Could not download"))}
                        title={f.secrets ? "The original still holds the secrets hidden here" : "Download the original"}>
                  <Download size={12} />Original
                </Button>
              )}
            </div>
            {f.secrets > 0 && <p className="text-[12.5px] text-muted">{f.secrets.toLocaleString()} password{f.secrets > 1 ? "s or keys were" : " or key was"} hidden before The Watcher read this.</p>}
            {f.warning && <p className="text-[13px] text-warn">{f.warning}</p>}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            {picture && <img src={picture} alt={f.name} className="max-w-full rounded-md border border-edge" />}
            {f.lines > 0 && (
              <>
                {!isPicture && (
                  <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); setMark(undefined); load({ find: find.trim() }); }}>
                    <input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find in this file" aria-label="Find in this file"
                           className="h-9 min-w-0 flex-1 rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent" />
                    <Button type="submit" variant="outline"><Search size={13} />Find</Button>
                  </form>
                )}
                {searched
                  ? <p className="text-[12.5px] text-muted">{(page.matches ?? 0).toLocaleString()} lines hold “{searched}”. Click one to see it in place.</p>
                  : firstRow > 1 && <button type="button" className="text-[12.5px] text-accent hover:underline" onClick={() => jump(1)}>Show from the first line</button>}
                <div dir="ltr" className="overflow-x-auto rounded-md border border-edge bg-bg py-2 font-mono text-[12px] leading-relaxed">
                  {page.rows.map((r) => (
                    <div key={r.n} ref={r.n === mark ? marked : undefined} onClick={searched ? () => jump(r.n) : undefined}
                         className={cn("flex gap-3 px-3", r.n === mark && "bg-accent/15", searched && "cursor-pointer hover:bg-panel-2")}>
                      <span className="w-12 shrink-0 select-none text-end text-muted/70">{r.n}</span>
                      <span className="whitespace-pre-wrap wrap-anywhere">{r.text}</span>
                    </div>
                  ))}
                </div>
                {more && <Button variant="outline" size="sm" onClick={() => load({ find: searched, from_line: last + 1 }, true)}>Show more</Button>}
              </>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
