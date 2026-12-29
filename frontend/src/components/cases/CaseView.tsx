"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link2, Loader2, Pencil, Send, Square, Trash2 } from "lucide-react";
import { api, type AttachedFile, type CaseDetail, type CaseItem, type CasePatch, type Citation } from "@/lib/api";
import { caseChat, useChat, type Msg } from "@/lib/chatStore";
import { BidiMarkdown } from "@/components/BidiMarkdown";
import { EvidenceViewer } from "@/components/EvidenceViewer";
import { FileViewer } from "@/components/chat/FileViewer";
import { FileChip, useAttach } from "@/components/chat/files";
import { Messages } from "@/components/chat/Messages";
import { errText, input } from "@/components/sources/common";
import { Ago } from "@/components/ui/ago";
import { Button } from "@/components/ui/button";
import { useCanEdit, useRole } from "@/lib/role";
import { toast, toastError } from "@/lib/toast";

const area = "w-full rounded-md border border-edge bg-bg p-3 text-[13px] leading-relaxed outline-none focus:border-accent";

/** One saved investigation: its conversation, and beside it the conclusion, evidence, files and notes. */
export function CaseView({ id, me, live, onChanged, onGone }: {
  id: number; me: string; live: number; onChanged: () => void; onGone: () => void;
}) {
  const [d, setD] = useState<CaseDetail | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(async () => {
    try { setD(await api.case(id)); setErr(""); } catch (e) { setErr(errText(e)); }
  }, [id]);
  useEffect(() => { void load(); }, [load, live]);

  if (!d) {
    return (
      <section className="rounded-lg border border-edge bg-panel p-4 text-[13px] text-muted">
        {err || "Loading…"}
      </section>
    );
  }
  return <Loaded d={d} err={err} me={me} reload={load} onChanged={onChanged} onGone={onGone} />;
}

function Loaded({ d, err, me, reload, onChanged, onGone }: {
  d: CaseDetail; err: string; me: string; reload: () => Promise<void>; onChanged: () => void; onGone: () => void;
}) {
  const c = d.case;
  const canEdit = useCanEdit();
  const admin = useRole() === "admin";
  const write = canEdit && c.status === "open";
  const chat = caseChat(c.id, c.conversation_id);
  const { msgs, busy } = useChat(chat);
  const attach = useAttach(chat, write);
  const [text, setText] = useState("");
  const [cite, setCite] = useState<{ c: Citation; turn?: number } | null>(null);
  const [file, setFile] = useState<{ id: number; line?: number } | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const scroll = useRef<HTMLDivElement>(null);
  const nearEnd = useRef(true);

  useEffect(() => { chat.sync(d.turns, d.files); }, [chat, d]);
  // when an answer ends here, the server's copy (with names and times) takes over
  const wasBusy = useRef(busy);
  useEffect(() => { if (wasBusy.current && !busy) void reload(); wasBusy.current = busy; }, [busy, reload]);
  useEffect(() => { if (nearEnd.current) scroll.current?.scrollTo({ top: scroll.current.scrollHeight }); }, [msgs]);

  const last = d.turns.at(-1);
  const waiting = !busy && last?.role === "user" && last.username !== me
    && Date.now() - new Date(last.created_at).getTime() < 5 * 60_000 ? last.username : "";

  const act = useCallback(async (what: string, fn: () => Promise<unknown>) => {
    try { await fn(); await reload(); onChanged(); return true; } catch (e) { toastError(what)(e); return false; }
  }, [reload, onChanged]);
  const patch = (body: CasePatch, what = "Could not save") => act(what, () => api.updateCase(c.id, body));

  function send() {
    if (!text.trim() || busy || attach.reading) return;
    nearEnd.current = true;
    void chat.ask(text);
    setText("");
  }
  const openFile = (f: AttachedFile) => setFile({ id: f.id });

  return (
    <div className="grid min-h-0 grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_330px]">
      <section {...attach.zone} className="relative flex min-h-[420px] min-w-0 flex-col rounded-lg border border-edge bg-panel lg:min-h-0">
        {attach.overlay}
        <header className="shrink-0 border-b border-edge px-4 py-3">
          {renaming !== null ? (
            <form className="flex gap-2" onSubmit={async (e) => { e.preventDefault(); if (await patch({ title: renaming })) setRenaming(null); }}>
              <input autoFocus className={input} value={renaming} maxLength={200} dir="auto" aria-label="Title" onChange={(e) => setRenaming(e.target.value)} />
              <Button type="submit" disabled={!renaming.trim()}>Save</Button>
              <Button type="button" variant="ghost" onClick={() => setRenaming(null)}>Cancel</Button>
            </form>
          ) : (
            <div className="flex items-start gap-2">
              <h1 className="min-w-0 flex-1 text-[15px] font-semibold leading-snug wrap-anywhere" dir="auto">{c.title}</h1>
              {write && <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" aria-label="Change the title" onClick={() => setRenaming(c.title)}><Pencil size={13} /></Button>}
              <Button variant="ghost" size="sm" className="shrink-0" onClick={() => copyLink(c.id)}><Link2 size={13} />Copy link</Button>
            </div>
          )}
          <p className="mt-1 text-[12.5px] text-muted">
            #{c.id}, started by {c.created_by} <Ago iso={c.created_at} />
            {c.status === "closed" && <>. Closed by {c.closed_by} <Ago iso={c.closed_at} /></>}
          </p>
          {c.summary && <p className="mt-2 whitespace-pre-wrap text-[13px] leading-relaxed text-text/85 wrap-anywhere" dir="auto">{c.summary}</p>}
          {err && <p className="mt-2 text-[12.5px] text-crit">Could not refresh: {err}</p>}
        </header>
        <div ref={scroll} className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4"
             onScroll={(e) => { const x = e.currentTarget; nearEnd.current = x.scrollHeight - x.scrollTop - x.clientHeight < 80; }}>
          {msgs.length === 0 && <p className="text-[13px] text-muted">{write ? "Nothing asked yet. Ask The Watcher below, or drop a file in." : "Nothing was asked here."}</p>}
          <Messages msgs={msgs} me={me} onFile={openFile} onCite={(x, m: Msg) => setCite({ c: x, turn: m.turnId })} />
          {waiting && <p className="flex items-center gap-2 text-[12.5px] text-muted"><Loader2 size={12} className="animate-spin" />The Watcher is answering {waiting}…</p>}
        </div>
        {write ? (
          <form className="shrink-0 border-t border-edge" onSubmit={(e) => { e.preventDefault(); send(); }}>
            {attach.chips(openFile)}
            <textarea value={text} onChange={(e) => setText(e.target.value)} onPaste={attach.onPaste} rows={2} dir="auto"
                      placeholder="Ask The Watcher about this problem" aria-label="Ask The Watcher about this problem"
                      onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }}
                      className="block w-full resize-none bg-transparent px-4 pt-3 text-[13.5px] leading-relaxed outline-none placeholder:text-muted" />
            <div className="flex items-center gap-1.5 px-3 pb-3">
              {attach.button}
              {busy
                ? <Button type="button" variant="outline" className="ms-auto" onClick={() => chat.stop()}><Square size={12} />Stop</Button>
                : <Button type="submit" className="ms-auto" disabled={!text.trim() || attach.reading}><Send size={13} />Ask</Button>}
            </div>
          </form>
        ) : canEdit && (
          <div className="flex shrink-0 items-center gap-3 border-t border-edge px-4 py-3 text-[13px] text-muted">
            This investigation is closed.
            <Button variant="outline" size="sm" className="ms-auto" onClick={() => patch({ status: "open" }, "Could not reopen")}>Reopen</Button>
          </div>
        )}
      </section>

      <aside className="min-h-0 space-y-4 lg:overflow-y-auto">
        <Conclusion key={c.id} d={d} write={write} busy={busy} patch={patch} />
        <Panel title="Pinned evidence" empty={write ? "Open a source in an answer and pin it here." : "None pinned."}>
          {d.items.filter((i) => i.kind === "evidence").map((i) => (
            <Item key={i.id} i={i} write={write} onRemove={() => act("Could not remove", () => api.removeCaseItem(c.id, i.id))}
                  onOpen={() => setCite({ c: { ref: i.ref, kind: i.cite.kind ?? "doc", title: i.title, body: i.text, source: i.cite.source ?? {}, seen_at: i.seen_at } as Citation })} />
          ))}
        </Panel>
        <Panel title="Files" empty="No files.">
          {d.files.length > 0 && <div className="flex flex-wrap gap-1.5">{d.files.map((f) => <FileChip key={f.id} f={f} onOpen={openFile} />)}</div>}
        </Panel>
        <Panel title="Notes" empty={write ? "" : "No notes."}>
          {d.items.filter((i) => i.kind === "note").map((i) => (
            <Item key={i.id} i={i} write={write && (admin || i.created_by === me)} onRemove={() => act("Could not remove", () => api.removeCaseItem(c.id, i.id))} />
          ))}
          {write && <NoteForm onAdd={(t) => act("Could not add the note", () => api.addCaseItem(c.id, { text: t }))} />}
        </Panel>
        <Panel title="Owner" empty="">
          {write ? (
            <select className={input} value={c.owner} aria-label="Owner" onChange={(e) => patch({ owner: e.target.value }, "Could not hand over")}>
              {Array.from(new Set([c.owner, ...d.people])).map((p) => <option key={p}>{p}</option>)}
            </select>
          ) : <p className="text-[13px]">{c.owner}</p>}
        </Panel>
        {canEdit && (admin || c.created_by === me) && (removing ? (
          <div className="space-y-2 rounded-lg border border-edge bg-panel p-4 text-[13px]">
            <p>Remove this investigation for everyone? Its conclusion, notes and pinned evidence are deleted. The chat becomes private again.</p>
            <div className="flex gap-2">
              <Button variant="danger" size="sm" onClick={async () => {
                try { await api.removeCase(c.id); toast(`Investigation #${c.id} was removed`); onGone(); } catch (e) { toastError("Could not remove")(e); }
              }}>Remove</Button>
              <Button variant="ghost" size="sm" onClick={() => setRemoving(false)}>Keep it</Button>
            </div>
          </div>
        ) : <Button variant="ghost" size="sm" onClick={() => setRemoving(true)}><Trash2 size={12} />Remove investigation</Button>)}
      </aside>

      <EvidenceViewer citation={cite?.c ?? null} onClose={() => setCite(null)}
        onPin={write && cite?.turn ? async (x) => {
          if (await act("Could not pin", () => api.addCaseItem(c.id, { turn_id: cite.turn, ref: x.ref }))) { toast("Pinned"); setCite(null); }
        } : undefined} />
      {file && <FileViewer id={file.id} line={file.line} onClose={() => setFile(null)} />}
    </div>
  );
}

async function copyLink(id: number) {
  const url = `${location.origin}/investigations?id=${id}`;
  // the clipboard API is missing where the page is served without TLS
  try { await navigator.clipboard.writeText(url); toast("Link copied"); } catch { toast(url, "ok", 15_000); }
}

function Panel({ title, empty, children }: { title: string; empty: string; children: React.ReactNode }) {
  const has = Array.isArray(children) ? children.flat().some(Boolean) : !!children;
  return (
    <section className="rounded-lg border border-edge bg-panel p-4">
      <h2 className="mb-2 text-[13px] font-semibold">{title}</h2>
      {has ? <div className="space-y-2">{children}</div> : <p className="text-[12.5px] text-muted">{empty}</p>}
    </section>
  );
}

function Item({ i, write, onOpen, onRemove }: { i: CaseItem; write: boolean; onOpen?: () => void; onRemove: () => void }) {
  return (
    <div className="rounded-md border border-edge px-3 py-2">
      {onOpen
        ? <button type="button" onClick={onOpen} className="block text-start text-[13px] leading-snug hover:text-accent wrap-anywhere" dir="auto">{i.title}</button>
        : <div className="prose-mamba text-[13px] wrap-anywhere"><BidiMarkdown>{i.text}</BidiMarkdown></div>}
      <p className="mt-1 flex items-center text-[12px] text-muted">
        <span>{i.created_by} <Ago iso={i.created_at} /></span>
        {write && <button type="button" onClick={onRemove} className="ms-auto hover:text-crit">Remove</button>}
      </p>
    </div>
  );
}

function NoteForm({ onAdd }: { onAdd: (t: string) => Promise<boolean> }) {
  const [t, setT] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form className="space-y-2" onSubmit={async (e) => { e.preventDefault(); setBusy(true); if (await onAdd(t)) setT(""); setBusy(false); }}>
      <textarea className={area} rows={2} value={t} onChange={(e) => setT(e.target.value)} dir="auto" maxLength={8000}
                placeholder="What you checked or changed" aria-label="New note" />
      {t.trim() && <Button type="submit" size="sm" variant="outline" disabled={busy}>Add note</Button>}
    </form>
  );
}

function Conclusion({ d, write, busy, patch }: {
  d: CaseDetail; write: boolean; busy: boolean; patch: (b: CasePatch, what?: string) => Promise<boolean>;
}) {
  const c = d.case;
  const [t, setT] = useState(c.conclusion);
  const [base, setBase] = useState(c.conclusion); // what this text was started from
  const [teach, setTeach] = useState(false);
  const [work, setWork] = useState("");
  const dirty = t.trim() !== base;
  // a colleague's edit shows here at once, unless something is being written: then the server refuses to overwrite it
  useEffect(() => { if (!dirty && c.conclusion !== base) { setT(c.conclusion); setBase(c.conclusion); } }, [c.conclusion, dirty, base]);

  const save = async (more: CasePatch = {}) => {
    setWork("save");
    if (await patch({ ...(dirty ? { conclusion: t, conclusion_was: base } : {}), ...more })) { setBase(t.trim()); setT(t.trim()); }
    setWork("");
  };
  const draft = async () => {
    setWork("draft");
    try { setT((await api.draftConclusion(c.id)).text); } catch (e) { toastError("Could not draft it")(e); }
    setWork("");
  };

  return (
    <section className="rounded-lg border border-edge bg-panel p-4">
      <h2 className="mb-2 text-[13px] font-semibold">Conclusion</h2>
      {!write ? (
        <>
          {c.conclusion ? <div className="prose-mamba text-[13px] wrap-anywhere"><BidiMarkdown>{c.conclusion}</BidiMarkdown></div>
            : <p className="text-[12.5px] text-muted">Not written yet.</p>}
          {c.proposal_status && (
            <p className="mt-2 text-[12.5px] text-muted">
              Proposed as team knowledge: {c.proposal_status === "pending" ? "waiting for review" : c.proposal_status}.
            </p>
          )}
        </>
      ) : (
        <div className="space-y-2">
          <textarea className={area} rows={t ? Math.min(16, Math.max(6, Math.ceil(t.length / 40))) : 3} value={t} onChange={(e) => setT(e.target.value)} dir="auto" maxLength={20_000}
                    placeholder="What was the cause, and what fixed it?" aria-label="Conclusion" disabled={work === "draft"} />
          <div className="flex flex-wrap gap-2">
            {dirty && <Button size="sm" onClick={() => save()} disabled={!!work}>Save</Button>}
            {!t.trim() && d.turns.length > 0 && (
              <Button size="sm" variant="outline" onClick={draft} disabled={!!work || busy}>
                {work === "draft" && <Loader2 size={12} className="animate-spin" />}{work === "draft" ? "Drafting…" : "Draft with The Watcher"}
              </Button>
            )}
          </div>
          {t.trim() && (
            <div className="space-y-2 border-t border-edge pt-3">
              <label className="flex items-start gap-2 text-[12.5px] text-text/85">
                <input type="checkbox" className="mt-0.5" checked={teach} onChange={(e) => setTeach(e.target.checked)} />
                Also propose it as team knowledge, for review
              </label>
              <Button size="sm" variant="outline" disabled={!!work || busy} onClick={() => save({ status: "closed", teach })}>
                Close investigation
              </Button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
