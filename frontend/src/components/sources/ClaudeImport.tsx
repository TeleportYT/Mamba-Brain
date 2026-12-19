"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, FileText, FolderOpen, ShieldAlert, Upload, X } from "lucide-react";
import {
  api, type Confidence, type ImportedFactRow, type ImportedSkillRow, type ImportFile, type ImportPreview,
} from "@/lib/api";
import { textDir } from "@/lib/bidi";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { errText, Field, input, plural } from "./common";
import { toastError } from "@/lib/toast";
import { Ago } from "@/components/ui/ago";

const TEXT_EXT = new Set([".md", ".txt", ".yaml", ".yml", ".json", ".csv", ".sh", ".py", ".ps1", ".cfg", ".conf", ".ini",
  ".toml", ".xml", ".j2", ".jinja", ".tf", ".sql", ".log", ".rst"]);
const MAX_FILES = 600;
const MAX_FILE = 256 * 1024;

type Decided = "pending" | "approved" | "rejected";

/** Read the chosen files in the browser: text only, nothing hidden, nothing huge. Nothing is sent until "Preview". */
async function readFiles(list: FileList): Promise<{ files: ImportFile[]; skipped: string[] }> {
  const files: ImportFile[] = [];
  const skipped: string[] = [];
  for (const f of Array.from(list)) {
    const path = (f.webkitRelativePath || f.name).replace(/\\/g, "/");
    const parts = path.split("/");
    if (parts.some((p) => p.startsWith(".") || p === "node_modules" || p === "__pycache__")) continue;
    const dot = f.name.lastIndexOf(".");
    const ext = dot >= 0 ? f.name.slice(dot).toLowerCase() : "";
    if (!TEXT_EXT.has(ext)) { skipped.push(`${path}: file type not imported`); continue; }
    if (f.size > MAX_FILE) { skipped.push(`${path}: over ${MAX_FILE / 1024} KB`); continue; }
    if (files.length >= MAX_FILES) { skipped.push(`${path}: more than ${MAX_FILES} files`); continue; }
    files.push({ path, content: await f.text() });
  }
  return { files, skipped };
}

/** Import from Claude Code: skills folders and MEMORY.md, previewed here, approved one by one before they are used. */
export function ClaudeImport({ canDecide, onChanged }: { canDecide: boolean; onChanged: () => void }) {
  const [files, setFiles] = useState<ImportFile[]>([]);
  const [localSkipped, setLocalSkipped] = useState<string[]>([]);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [pickSkills, setPickSkills] = useState<Set<string>>(new Set());
  const [pickFacts, setPickFacts] = useState<Set<number>>(new Set());
  const [confidence, setConfidence] = useState<Confidence>("observed");
  const [applies, setApplies] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [queueKey, setQueueKey] = useState(0);
  const folderRef = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    // React has no prop for these: set them on the element so the picker takes a whole folder.
    folderRef.current?.setAttribute("webkitdirectory", "");
    folderRef.current?.setAttribute("directory", "");
  }, []);

  const choose = async (list: FileList | null, add: boolean) => {
    if (!list?.length) return;
    setErr(null); setDone(null); setBusy(true);
    try {
      const r = await readFiles(list);
      const merged = add ? [...files.filter((f) => !r.files.some((n) => n.path === f.path)), ...r.files] : r.files;
      setFiles(merged); setLocalSkipped(add ? [...localSkipped, ...r.skipped] : r.skipped);
      if (!merged.length) { setPreview(null); setErr("None of the chosen files can be imported. Choose .md skill or memory files."); return; }
      const p = await api.importPreview(merged);
      setPreview(p);
      setPickSkills(new Set(p.skills.filter((s) => !s.error).map((s) => s.name)));
      setPickFacts(new Set(p.facts.filter((f) => !f.duplicate).map((f) => f.idx)));
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); if (folderRef.current) folderRef.current.value = ""; if (fileRef.current) fileRef.current.value = ""; }
  };

  const clear = () => { setFiles([]); setPreview(null); setLocalSkipped([]); setPickSkills(new Set()); setPickFacts(new Set()); setDone(null); };

  const stage = async () => {
    if (!preview) return;
    setBusy(true); setErr(null);
    try {
      const r = await api.importStage({
        files, skills: [...pickSkills], facts: [...pickFacts], confidence,
        applies_to: applies.split(",").map((s) => s.trim()).filter(Boolean),
      });
      const parts = [r.skills.length ? plural(r.skills.length, "skill") : "", r.facts ? plural(r.facts, "fact") : ""].filter(Boolean);
      setDone(`${parts.join(" and ") || "Nothing"} sent for approval.${r.skipped.length ? ` Left out: ${r.skipped.join("; ")}.` : ""}${canDecide ? " Approve them below." : " An admin approves them below."}`);
      setFiles([]); setPreview(null); setLocalSkipped([]);
      setQueueKey((k) => k + 1); onChanged();
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };

  const skipped = [...localSkipped, ...(preview?.skipped ?? [])];
  const nSkills = pickSkills.size, nFacts = pickFacts.size;

  return (
    <div className="space-y-4">
      <section className="space-y-3 rounded-md border border-edge bg-panel p-4">
        <div className="space-y-1">
          <h2 className="text-[15px] font-medium">Import from Claude Code</h2>
          <p className="max-w-[1000px] text-[13px] leading-relaxed text-text/80">
            Bring in what an earlier Claude Code session learned about the environment. Choose its skills folders (each with a
            SKILL.md) and its memory folder (MEMORY.md and the files it links). Skills become Watcher skills: guidance only, scripts
            in them are never run. Memory is split into single facts. Nothing is used until an admin approves it, one by one or
            together. Passwords and keys are blanked before anything is stored.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input ref={folderRef} type="file" multiple hidden onChange={(e) => void choose(e.target.files, files.length > 0)} />
          <input ref={fileRef} type="file" multiple hidden accept={[...TEXT_EXT].join(",")} onChange={(e) => void choose(e.target.files, files.length > 0)} />
          <Button onClick={() => folderRef.current?.click()} disabled={busy}><FolderOpen size={14} />{files.length ? "Add a folder" : "Choose a folder"}</Button>
          <Button variant="outline" onClick={() => fileRef.current?.click()} disabled={busy}><FileText size={14} />{files.length ? "Add files" : "Choose files"}</Button>
          {files.length > 0 && <Button variant="ghost" onClick={clear} disabled={busy}><X size={14} />Start over</Button>}
          <span className="text-[12.5px] text-muted">
            {busy ? "Reading…" : files.length ? `${plural(files.length, "file")} read in this browser` : "Up to 600 text files, 8 MB in all. The upload stays on this server."}
          </span>
        </div>
        {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[12.5px] text-crit">{err}</p>}
        {done && <p className="rounded-md border border-ok/30 bg-ok/10 px-3 py-2 text-[12.5px] text-ok">{done}</p>}
      </section>

      {preview && (
        <section className="space-y-4 rounded-md border border-edge bg-panel p-4">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <h2 className="text-[15px] font-medium">Preview</h2>
            <span className="text-[12.5px] text-muted">
              {plural(preview.skills.length, "skill")} and {plural(preview.facts.length, "fact")} found in {plural(preview.files, "file")}
              {skipped.length > 0 && `, ${plural(skipped.length, "file")} left out`}
            </span>
          </div>

          {preview.skills.length > 0 && (
            <div className="space-y-2">
              <ListHead title="Skills" n={preview.skills.length} on={nSkills}
                        all={preview.skills.filter((s) => !s.error).map((s) => s.name)} sel={pickSkills} setSel={setPickSkills} />
              <ul className="overflow-hidden rounded-md border border-edge">
                {preview.skills.map((s) => (
                  <SkillPreviewRow key={s.folder} s={s} on={pickSkills.has(s.name)}
                                   toggle={() => setPickSkills(toggle(pickSkills, s.name))} />
                ))}
              </ul>
            </div>
          )}

          {preview.facts.length > 0 && (
            <div className="space-y-2">
              <ListHead title="Facts from memory" n={preview.facts.length} on={nFacts}
                        all={preview.facts.filter((f) => !f.duplicate).map((f) => f.idx)} sel={pickFacts} setSel={setPickFacts} />
              <FactGroups facts={preview.facts} sel={pickFacts} toggle={(i) => setPickFacts(toggle(pickFacts, i))} />
            </div>
          )}

          {!preview.skills.length && !preview.facts.length && (
            <p className="rounded-md border border-edge px-3 py-6 text-center text-[13px] text-muted">
              No skills (folders with a SKILL.md) or memory facts were found in these files.
            </p>
          )}

          {skipped.length > 0 && <Skipped items={skipped} />}

          {(preview.skills.length > 0 || preview.facts.length > 0) && (
            <div className="grid gap-3 border-t border-edge pt-4 md:grid-cols-[220px_minmax(0,1fr)_auto] md:items-end">
              <Field label="How sure are these facts" hint="Shown with each fact in answers.">
                <select className={input} value={confidence} onChange={(e) => setConfidence(e.target.value as Confidence)}>
                  <option value="verified">Verified</option>
                  <option value="observed">Observed</option>
                  <option value="hypothesis">Hypothesis</option>
                </select>
              </Field>
              <Field label="Applies to (optional)" hint="Sites or systems these facts are about, separated by commas.">
                <input className={input} value={applies} onChange={(e) => setApplies(e.target.value)} placeholder="DC1, DC2" />
              </Field>
              <Button onClick={() => void stage()} disabled={busy || (!nSkills && !nFacts)} className="md:mb-5">
                <Upload size={14} />Send {[nSkills ? plural(nSkills, "skill") : "", nFacts ? plural(nFacts, "fact") : ""].filter(Boolean).join(" and ") || "nothing"} for approval
              </Button>
            </div>
          )}
        </section>
      )}

      <ImportQueue key={queueKey} canDecide={canDecide} onChanged={onChanged} />
    </div>
  );
}

/** Facts are stored as "heading: text" so they read on their own; the heading is shown separately here. */
function bare(text: string, heading: string) {
  return heading && text.startsWith(`${heading}: `) ? text.slice(heading.length + 2) : text;
}

function toggle<T>(s: Set<T>, v: T) {
  const n = new Set(s);
  if (n.has(v)) n.delete(v); else n.add(v);
  return n;
}

function ListHead<T>({ title, n, on, all, sel, setSel }: {
  title: string; n: number; on: number; all: T[]; sel: Set<T>; setSel: (s: Set<T>) => void;
}) {
  const allOn = all.length > 0 && all.every((v) => sel.has(v));
  return (
    <div className="flex flex-wrap items-center gap-3">
      <h3 className="text-[13.5px] font-medium">{title}</h3>
      <span className="text-[12.5px] text-muted">{on} of {n} chosen</span>
      {all.length > 0 && (
        <button type="button" className="text-[12.5px] text-accent hover:underline" onClick={() => setSel(allOn ? new Set() : new Set(all))}>
          {allOn ? "Choose none" : "Choose all"}
        </button>
      )}
    </div>
  );
}

function SkillPreviewRow({ s, on, toggle }: { s: ImportPreview["skills"][number]; on: boolean; toggle: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <li className={cn("border-t border-edge first:border-t-0", on && "bg-accent/5")}>
      <div className="flex items-start gap-2.5 px-3 py-2">
        <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]" checked={on} disabled={!!s.error}
               onChange={toggle} aria-label={`Import ${s.name}`} />
        <button type="button" onClick={() => setOpen(!open)} className="mt-0.5 shrink-0 text-muted hover:text-text" aria-label={open ? "Hide" : "Show"}>
          {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
        <div className="min-w-0 flex-1 space-y-0.5">
          <p className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-mono text-[13px] font-medium">{s.name || s.folder}</span>
            <span className="text-[12px] text-muted">{s.files.length ? `SKILL.md and ${plural(s.files.length, "more file")}` : "SKILL.md only"}</span>
            {s.exists && <Tag tone="major">{s.exists === "folder" ? "Name taken by a built-in skill" : "Replaces the imported skill of this name"}</Tag>}
            {s.secrets_blanked > 0 && <Tag tone="major">{plural(s.secrets_blanked, "secret")} blanked</Tag>}
          </p>
          {s.description && <p className="text-[12.5px] text-text/80 wrap-break-word" dir={textDir(s.description)}>{s.description}</p>}
          {s.error && <p className="text-[12.5px] text-crit">{s.error}</p>}
          {s.warnings.map((w) => <p key={w} className="flex items-start gap-1.5 text-[12.5px] text-major"><ShieldAlert size={13} className="mt-0.5 shrink-0" />{w}</p>)}
        </div>
      </div>
      {open && (
        <div className="space-y-2 border-t border-edge bg-bg px-3 py-2.5 text-[12.5px]" style={{ paddingInlineStart: 60 }}>
          <p className="break-all font-mono text-[11.5px] text-muted">{s.folder}/ · {s.files.join(", ")}</p>
          <Text text={s.preview} />
        </div>
      )}
    </li>
  );
}

function FactGroups({ facts, sel, toggle }: { facts: ImportPreview["facts"]; sel: Set<number>; toggle: (i: number) => void }) {
  const groups = useMemo(() => {
    const g = new Map<string, ImportPreview["facts"]>();
    for (const f of facts) g.set(f.file, [...(g.get(f.file) ?? []), f]);
    return [...g.entries()];
  }, [facts]);
  return (
    <div className="space-y-2">
      {groups.map(([file, rows]) => (
        <div key={file} className="overflow-hidden rounded-md border border-edge">
          <div className="flex items-center gap-2 bg-panel-2 px-3 py-1.5 text-[12.5px]">
            <span className="font-mono">{file}</span><span className="text-muted">{plural(rows.length, "fact")}</span>
          </div>
          <ul>
            {rows.map((f) => (
              <li key={f.idx} className={cn("flex items-start gap-2.5 border-t border-edge px-3 py-2 first:border-t-0", sel.has(f.idx) && "bg-accent/5")}>
                <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]" checked={sel.has(f.idx)}
                       disabled={f.duplicate} onChange={() => toggle(f.idx)} aria-label="Import this fact" />
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="whitespace-pre-wrap text-[13px] leading-relaxed wrap-break-word" dir={textDir(f.text)}>{bare(f.text, f.heading)}</p>
                  <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-muted">
                    <Tag tone="accent">{f.kind}</Tag>
                    {f.heading && <span dir={textDir(f.heading)}>{f.heading}</span>}
                    {f.duplicate && <Tag tone="muted">Already known or waiting</Tag>}
                    {f.secrets_blanked > 0 && <Tag tone="major">{plural(f.secrets_blanked, "secret")} blanked</Tag>}
                    {f.leak.length > 0 && <Tag tone="major">Looks sensitive: {f.leak.join(", ")}</Tag>}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function Skipped({ items }: { items: string[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="text-[12.5px]">
      <button type="button" className="flex items-center gap-1 text-muted hover:text-text" onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{plural(items.length, "file")} left out
      </button>
      {open && <ul className="mt-1 space-y-0.5 ps-5 font-mono text-[11.5px] text-muted">{items.map((s) => <li key={s} className="break-all">{s}</li>)}</ul>}
    </div>
  );
}

/** What came in from Claude Code and is waiting, in use, or turned down. Engineers see it; admins decide. */
function ImportQueue({ canDecide, onChanged }: { canDecide: boolean; onChanged: () => void }) {
  const [status, setStatus] = useState<Decided>("pending");
  const [skills, setSkills] = useState<ImportedSkillRow[] | null>(null);
  const [facts, setFacts] = useState<ImportedFactRow[] | null>(null);
  const [selS, setSelS] = useState<Set<number>>(new Set());
  const [selF, setSelF] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [s, f] = await Promise.all([api.importedSkills(status), api.importedFacts(status)]);
      setSkills(s.skills); setFacts(f.facts); setErr(null);
    } catch (e) { setErr(errText(e)); }
  }, [status]);
  useEffect(() => { setSelS(new Set()); setSelF(new Set()); void load(); }, [load]);

  const decide = async (kind: "skills" | "facts", ids: number[], d: "approve" | "reject") => {
    if (!ids.length) return;
    setBusy(true); setMsg(null);
    try {
      const r = kind === "skills" ? await api.decideImportedSkills(ids, d) : await api.decideImportedFacts(ids, d);
      const what = plural(r.decided, kind === "skills" ? "skill" : "fact");
      setMsg(d === "approve" ? `${what} approved and in use.` : status === "approved" ? `${what} no longer used.` : `${what} turned down.`);
      if (kind === "skills") setSelS(new Set()); else setSelF(new Set());
      await load(); onChanged();
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };

  const decidable = canDecide && status !== "rejected";
  const empty = skills && facts && !skills.length && !facts.length;

  return (
    <section className="space-y-3 rounded-md border border-edge bg-panel p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-[15px] font-medium">Imported from Claude Code</h2>
        <div className="flex rounded-md border border-edge p-0.5 text-[12.5px]">
          {(["pending", "approved", "rejected"] as const).map((s) => (
            <button key={s} type="button" onClick={() => setStatus(s)}
                    className={cn("rounded px-2.5 py-1 transition-colors", status === s ? "bg-panel-2 text-text" : "text-muted hover:text-text")}>
              {s === "pending" ? "Waiting for approval" : s === "approved" ? "In use" : "Turned down"}
            </button>
          ))}
        </div>
      </div>
      {msg && <p className="rounded-md border border-ok/30 bg-ok/10 px-3 py-2 text-[12.5px] text-ok">{msg}</p>}
      {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[12.5px] text-crit">{err}</p>}
      {(!skills || !facts) && !err && <p className="text-[13px] text-muted">Loading…</p>}
      {empty && (
        <p className="rounded-md border border-edge px-3 py-6 text-center text-[13px] text-muted">
          {status === "pending" ? "Nothing is waiting. Choose a folder above to import skills or memory." : "Nothing here yet."}
        </p>
      )}

      {skills && skills.length > 0 && (
        <div className="space-y-2">
          <BulkBar title="Skills" n={skills.length} sel={selS} all={skills.map((s) => s.id)} setSel={setSelS} decidable={decidable}
                   status={status} busy={busy} onDecide={(d) => decide("skills", [...selS], d)} />
          <ul className="overflow-hidden rounded-md border border-edge">
            {skills.map((s) => (
              <ImportedSkillItem key={s.id} s={s} status={status} decidable={decidable} busy={busy} on={selS.has(s.id)}
                                 toggle={() => setSelS(toggle(selS, s.id))} onDecide={(d) => decide("skills", [s.id], d)} />
            ))}
          </ul>
        </div>
      )}

      {facts && facts.length > 0 && (
        <div className="space-y-2">
          <BulkBar title="Facts" n={facts.length} sel={selF} all={facts.map((f) => f.id)} setSel={setSelF}
                   decidable={canDecide && status === "pending"} status={status} busy={busy} onDecide={(d) => decide("facts", [...selF], d)} />
          {status === "approved" && <p className="text-[12.5px] text-muted">Approved facts are learned knowledge. Retire one on Brain, Learned.</p>}
          <ul className="overflow-hidden rounded-md border border-edge">
            {facts.map((f) => {
              const file = f.tags.find((t) => t.startsWith("file:"))?.slice(5);
              const conf = f.tags.find((t) => t.startsWith("confidence:"))?.slice(11);
              const applies = f.tags.filter((t) => t.startsWith("applies:")).map((t) => t.slice(8));
              const kind = f.tags.find((t) => t.startsWith("kind:"))?.slice(5);
              const can = canDecide && status === "pending";
              return (
                <li key={f.id} className={cn("flex items-start gap-2.5 border-t border-edge px-3 py-2 first:border-t-0", selF.has(f.id) && "bg-accent/5")}>
                  {can && <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]" checked={selF.has(f.id)}
                                 onChange={() => setSelF(toggle(selF, f.id))} aria-label="Select this fact" />}
                  <div className="min-w-0 flex-1 space-y-1">
                    <p className="whitespace-pre-wrap text-[13px] leading-relaxed wrap-break-word" dir={textDir(f.content)}>{f.content}</p>
                    <p className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-muted">
                      {kind && <Tag tone="accent">{kind}</Tag>}
                      {conf && <span>{conf}</span>}
                      {applies.length > 0 && <span>applies to {applies.join(", ")}</span>}
                      {file && <span className="font-mono">{file}</span>}
                      <span>by {f.submitted_by} <Ago iso={f.created_at} /></span>
                      {f.reviewed_by && <span>decided by {f.reviewed_by}</span>}
                    </p>
                  </div>
                  {can && (
                    <div className="flex shrink-0 gap-1.5">
                      <Button size="sm" variant="outline" onClick={() => decide("facts", [f.id], "approve")} disabled={busy}><Check size={13} />Approve</Button>
                      <Button size="sm" variant="ghost" onClick={() => decide("facts", [f.id], "reject")} disabled={busy}><X size={13} />Turn down</Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}

function BulkBar({ title, n, sel, all, setSel, decidable, status, busy, onDecide }: {
  title: string; n: number; sel: Set<number>; all: number[]; setSel: (s: Set<number>) => void; decidable: boolean;
  status: Decided; busy: boolean; onDecide: (d: "approve" | "reject") => void;
}) {
  const allOn = all.length > 0 && all.every((v) => sel.has(v));
  return (
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="text-[13.5px] font-medium">{title}</h3>
      <span className="text-[12.5px] text-muted">{n.toLocaleString()}</span>
      {decidable && <>
        <label className="ms-2 flex items-center gap-2 text-[12.5px]">
          <input type="checkbox" className="size-4 accent-[var(--color-accent)]" checked={allOn} onChange={() => setSel(allOn ? new Set() : new Set(all))} />
          {sel.size ? `${sel.size} selected` : "Select all"}
        </label>
        <span className="flex-1" />
        {status === "pending" && <Button size="sm" onClick={() => onDecide("approve")} disabled={busy || !sel.size}><Check size={13} />Approve{sel.size ? ` ${sel.size}` : ""}</Button>}
        <Button size="sm" variant="danger" onClick={() => onDecide("reject")} disabled={busy || !sel.size}>
          <X size={13} />{status === "approved" ? "Stop using" : "Turn down"}{sel.size ? ` ${sel.size}` : ""}
        </Button>
      </>}
    </div>
  );
}

function ImportedSkillItem({ s, status, decidable, busy, on, toggle, onDecide }: {
  s: ImportedSkillRow; status: Decided; decidable: boolean; busy: boolean; on: boolean; toggle: () => void; onDecide: (d: "approve" | "reject") => void;
}) {
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState<ImportedSkillRow | null>(null);
  const [file, setFile] = useState("SKILL.md");
  useEffect(() => { if (open && !full) api.importedSkill(s.id).then(setFull).catch(toastError("Could not load this skill")); }, [open, full, s.id]);
  const text = file === "SKILL.md" ? (full ?? s).body : full?.file_texts?.[file] ?? "";
  return (
    <li className={cn("border-t border-edge first:border-t-0", on && "bg-accent/5")}>
      <div className="flex items-start gap-2.5 px-3 py-2">
        {decidable && <input type="checkbox" className="mt-1 size-4 shrink-0 accent-[var(--color-accent)]" checked={on} onChange={toggle} aria-label={`Select ${s.name}`} />}
        <button type="button" onClick={() => setOpen(!open)} className="mt-0.5 shrink-0 text-muted hover:text-text" aria-label={open ? "Hide" : "Show"}>
          {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
        </button>
        <div className="min-w-0 flex-1 space-y-0.5">
          <p className="flex flex-wrap items-baseline gap-x-2">
            <button type="button" onClick={() => setOpen(!open)} className="font-mono text-[13px] font-medium hover:underline">{s.name}</button>
            <span className="text-[12px] text-muted">{plural(s.files.length + 1, "file")}</span>
            <span className="text-[12px] text-muted">
              {status === "pending" ? <>by {s.uploaded_by} <Ago iso={s.created_at} /></> : <>{status === "approved" ? "approved" : "turned down"} by {s.decided_by || "?"} <Ago iso={s.decided_at} /></>}
            </span>
          </p>
          <p className="text-[12.5px] text-text/80 wrap-break-word" dir={textDir(s.description)}>{s.description}</p>
          {s.warnings.map((w) => <p key={w} className="flex items-start gap-1.5 text-[12.5px] text-major"><ShieldAlert size={13} className="mt-0.5 shrink-0" />{w}</p>)}
        </div>
        {decidable && (
          <div className="flex shrink-0 gap-1.5">
            {status === "pending" && <Button size="sm" variant="outline" onClick={() => onDecide("approve")} disabled={busy}><Check size={13} />Approve</Button>}
            <Button size="sm" variant="ghost" onClick={() => onDecide("reject")} disabled={busy}><X size={13} />{status === "approved" ? "Stop using" : "Turn down"}</Button>
          </div>
        )}
      </div>
      {open && (
        <div className="space-y-2 border-t border-edge bg-bg px-3 py-2.5 text-[12.5px]" style={{ paddingInlineStart: decidable ? 60 : 36 }}>
          {s.files.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {["SKILL.md", ...s.files].map((f) => (
                <button key={f} type="button" onClick={() => setFile(f)}
                        className={cn("rounded border px-2 py-0.5 font-mono text-[11.5px]", f === file ? "border-accent text-text" : "border-edge text-muted hover:text-text")}>{f}</button>
              ))}
            </div>
          )}
          {full || file === "SKILL.md" ? <Text text={text} /> : <p className="text-muted">Loading…</p>}
          <p className="text-[11.5px] text-muted">The Watcher reads this as guidance when a question fits the description. Scripts are shown, never run.</p>
        </div>
      )}
    </li>
  );
}

function Text({ text }: { text: string }) {
  const blocks = text.split(/\n{2,}/).filter((b) => b.trim());
  return (
    <div className="max-h-80 space-y-2 overflow-y-auto rounded-md border border-edge bg-panel p-3 leading-relaxed">
      {blocks.length ? blocks.map((b, n) => <p key={n} dir={textDir(b)} className="whitespace-pre-wrap wrap-break-word">{b}</p>)
        : <p className="text-muted">No text.</p>}
    </div>
  );
}

function Tag({ tone, children }: { tone: "accent" | "major" | "muted"; children: React.ReactNode }) {
  return (
    <span className={cn("rounded-full border px-1.5 py-px text-[11px]",
      tone === "major" ? "border-major/40 bg-major/10 text-major" : tone === "accent" ? "border-accent/40 bg-accent/10 text-accent" : "border-edge text-muted")}>
      {children}
    </span>
  );
}
