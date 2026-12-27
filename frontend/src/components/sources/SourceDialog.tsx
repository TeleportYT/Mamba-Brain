"use client";
import { useEffect, useState } from "react";
import { CheckCircle2, CircleAlert, KeyRound, Pin, Trash2, X, XCircle } from "lucide-react";
import { api, type BrowseResult, type CertInfo, type SourceCheck, type SourceIn, type SourceKind, type SourceRow, type SourcesOverview } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { errText, Field, input, KIND, plural } from "./common";
import { FolderPicker, type Choice } from "./FolderPicker";
import { Ago } from "@/components/ui/ago";

type Tls = "ca" | "pin" | "off";
const TLS: Record<Tls, string> = {
  ca: "Trust the internal CA (tls/ca.pem)",
  pin: "Pin this server's certificate",
  off: "Don't verify (stopgap only)",
};

export function SourceDialog({ kind, source, overview, onClose, onSaved }: {
  kind: SourceKind; source: SourceRow | null; overview: SourcesOverview; onClose: () => void; onSaved: () => void;
}) {
  const [cur, setCur] = useState<SourceRow | null>(source);
  const [name, setName] = useState(source?.name ?? "");
  const [server, setServer] = useState(source?.server ?? "");
  const [share, setShare] = useState(source?.share ?? (kind === "folder" ? overview.roots.find((r) => r.mounted)?.name ?? "imports" : ""));
  const [port, setPort] = useState(source?.options?.port ?? "");
  const [tls, setTls] = useState<Tls>((source?.options?.tls_mode as Tls) ?? "ca");
  const [pem, setPem] = useState<string | null>(null);
  const [fetched, setFetched] = useState<CertInfo | null>(null);
  const [review, setReview] = useState(source?.review ?? true);
  const [enabled, setEnabled] = useState(source?.enabled ?? true);
  const [note, setNote] = useState(source?.note ?? "");
  const [choice, setChoice] = useState<Choice>({ include: source?.include ?? [], exclude: source?.exclude ?? [] });
  const [user, setUser] = useState("");
  const [secret, setSecret] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [check, setCheck] = useState<SourceCheck | null>(source?.last_check ?? null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const admin = overview.can_edit;

  const loginFilled = kind === "smb" ? !!(user.trim() && secret) : kind === "confluence" ? !!(token.trim() || (user.trim() && secret)) : false;
  const canBrowse = !!cur && (kind === "folder" || cur.credentials?.set);
  const pinReady = kind !== "confluence" || tls !== "pin" || !!pem || !!cur?.cert;

  const body = (): SourceIn => {
    const b: SourceIn = { name: name.trim(), enabled, review, note: note.trim(), include: choice.include, exclude: choice.exclude };
    if (kind === "smb") { b.server = server.trim(); b.share = share.trim(); b.options = port.trim() ? { port: port.trim() } : {}; }
    if (kind === "folder") b.share = share;
    if (kind === "confluence") { b.server = server.trim(); b.options = { tls_mode: tls }; if (pem) b.tls_cert_pem = pem; }
    return b;
  };

  const save = async (e?: React.FormEvent) => {
    e?.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const saved = cur ? await api.updateSource(cur.id, body()) : await api.addSource({ ...body(), kind });
      let text = cur ? "Saved." : "Source added.";
      if (loginFilled) {
        await api.setSourceLogin(saved.id, kind === "confluence" && token.trim() ? { token: token.trim() } : { username: user.trim(), password: secret });
        setUser(""); setSecret(""); setToken("");
        text += " Login stored in OpenBao.";
      }
      const fresh = (await api.sources()).sources.find((s) => s.id === saved.id) ?? saved;
      setCur(fresh); setPem(null); setFetched(null);
      setMsg({ ok: true, text: text + (cur ? " Changes apply at the next sync." : (kind === "confluence" ? " Now tick the spaces to read." : " Now choose the folders to read.")) });
      onSaved();
    } catch (x) { setMsg({ ok: false, text: errText(x) }); }
    finally { setBusy(false); }
  };

  const runCheck = async () => {
    if (!cur) return;
    setBusy(true); setMsg(null);
    try {
      if (choiceInvalid) { setMsg({ ok: false, text: "Tick at least one, or choose everything." }); return; }
      if (JSON.stringify([choice.include, choice.exclude]) !== JSON.stringify([cur.include, cur.exclude])) await save();
      setCheck(await api.checkSource(cur.id)); onSaved();
    } catch (x) { setMsg({ ok: false, text: errText(x) }); }
    finally { setBusy(false); }
  };

  const fetchCert = async () => {
    setBusy(true); setMsg(null);
    try { const r = await api.fetchCertificate(server); setPem(r.pem); setFetched(r.info); }
    catch (x) { setMsg({ ok: false, text: errText(x) }); }
    finally { setBusy(false); }
  };

  const remove = async () => {
    if (!cur) return;
    setBusy(true);
    try { await api.removeSource(cur.id); onSaved(); onClose(); } catch (x) { setMsg({ ok: false, text: errText(x) }); setBusy(false); }
  };

  const K = KIND[kind];
  const rootLabel = kind === "smb" ? `\\\\${server || "server"}\\${share || "share"}` : share;
  const choiceInvalid = !!choice.only && choice.include.length === 0;

  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent side title={cur ? cur.name : `Add ${K.add}`} icon={<K.icon size={17} className="text-muted" />}>
        <form onSubmit={save} className="space-y-5">
          <p className="text-[12.5px] text-muted">{K.blurb}</p>
          <section className="space-y-3">
            <Field label="Name" hint="As the team calls it. Shown with citations and on this page.">
              <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder={kind === "confluence" ? "Team wiki" : "Network share"} required disabled={!admin} />
            </Field>
            {kind === "smb" && (
              <div className="grid gap-3 min-[700px]:grid-cols-[minmax(0,2fr)_minmax(0,1.3fr)_90px]">
                <Field label="Server" hint="File server or DFS namespace host.">
                  <input className={cn(input, "font-mono")} value={server} onChange={(e) => setServer(e.target.value)} placeholder="fileserver.corp.local" required disabled={!admin} />
                </Field>
                <Field label="Share" hint="The share name only.">
                  <input className={cn(input, "font-mono")} value={share} onChange={(e) => setShare(e.target.value)} placeholder="NetEng" required disabled={!admin} />
                </Field>
                <Field label="Port">
                  <input className={cn(input, "font-mono")} value={port} onChange={(e) => setPort(e.target.value)} placeholder="445" disabled={!admin} />
                </Field>
              </div>
            )}
            {kind === "folder" && (
              <Field label="Folder on the server" hint="Folders mounted read-only into Mamba. Drop Confluence exports and other files in the import folder (./imports).">
                <select className={input} value={share} onChange={(e) => setShare(e.target.value)} disabled={!admin || !!cur}>
                  {overview.roots.map((r) => <option key={r.name} value={r.name} disabled={!r.mounted}>{r.name} ({r.path}){r.mounted ? "" : ", not mounted"}</option>)}
                </select>
              </Field>
            )}
            {kind === "confluence" && (
              <Field label="Confluence address" hint="https:// and the host, with the context path if it has one (e.g. /confluence).">
                <input className={cn(input, "font-mono")} value={server} onChange={(e) => { setServer(e.target.value); setPem(null); setFetched(null); }}
                       placeholder="https://wiki.corp.local" required disabled={!admin} />
              </Field>
            )}
            <Field label="Note (optional)">
              <input className={input} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. owned by the storage team" disabled={!admin} />
            </Field>
            <label className={cn("flex cursor-pointer gap-2.5 rounded-md border p-2.5", review ? "border-accent/50 bg-accent/5" : "border-edge")}>
              <input type="checkbox" checked={review} onChange={(e) => setReview(e.target.checked)} className="mt-0.5 size-4 accent-[var(--color-accent)]" disabled={!admin} />
              <span><span className="text-[13px] font-medium">Approve before learning</span>
                <span className="block text-[12px] text-muted">New and changed {kind === "confluence" ? "pages" : "files"} wait in “Waiting for approval” until someone approves them. While a changed one waits, the version approved before stays in use.</span></span>
            </label>
            <label className="flex items-center gap-2 text-[13px]">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} className="size-4 accent-[var(--color-accent)]" disabled={!admin} />
              In use (turn off to stop reading it; what was learned from it is forgotten at the next sync)
            </label>
          </section>

          {kind === "confluence" && (
            <section className="space-y-2">
              <p className="text-[13px] font-semibold">TLS certificate</p>
              <div className="flex flex-wrap gap-2">
                {(Object.keys(TLS) as Tls[]).map((m) => (
                  <label key={m} className={cn("flex cursor-pointer items-center gap-2 rounded-md border px-2.5 py-1.5 text-[12.5px]", tls === m ? "border-accent/50 bg-accent/5" : "border-edge")}>
                    <input type="radio" checked={tls === m} onChange={() => setTls(m)} className="accent-[var(--color-accent)]" disabled={!admin} />{TLS[m]}
                  </label>
                ))}
              </div>
              {tls === "pin" && (
                <div className="space-y-2">
                  <Button type="button" size="sm" variant="outline" onClick={fetchCert} disabled={busy || !server.trim() || overview.demo}><Pin size={13} />Fetch certificate</Button>
                  {(fetched || cur?.cert) && <CertLine c={(fetched ?? cur?.cert)!} fresh={!!fetched} />}
                </div>
              )}
            </section>
          )}

          {kind !== "folder" && (
            <section className="space-y-3">
              <div>
                <p className="flex items-center gap-1.5 text-[13px] font-semibold"><KeyRound size={14} className="text-muted" />Login</p>
                <p className="text-[12px] text-muted">
                  {cur?.credentials?.set
                    ? `Now: ${cur.credentials.from === "page" ? "set on this page" : `the older OpenBao entry (${cur.credentials.from})`}${cur.credentials.username ? `, ${cur.credentials.username}` : ""}${cur.credentials.kind === "token" ? ", a token" : ""}. Fill these in only to replace it.`
                    : kind === "smb" ? "A read-only account (DOMAIN\\user or user@domain). Stored in OpenBao when you save, never shown again."
                    : "A personal access token of a read-only user (Confluence 7.9 and later), or a username and password. Stored in OpenBao, never shown again."}
                </p>
              </div>
              {kind === "confluence" && (
                <Field label="Personal access token">
                  <input className={cn(input, "font-mono")} type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="new-password" disabled={!admin || overview.demo} />
                </Field>
              )}
              <div className="grid gap-3 min-[700px]:grid-cols-2">
                <Field label={kind === "confluence" ? "Or username" : "Username"}>
                  <input className={input} value={user} onChange={(e) => setUser(e.target.value)} autoComplete="off" placeholder={kind === "smb" ? "CORP\\svc-mamba-ro" : "svc-mamba-ro"} disabled={!admin || overview.demo} />
                </Field>
                <Field label="Password">
                  <input className={input} type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" disabled={!admin || overview.demo} />
                </Field>
              </div>
              {overview.demo && <p className="text-[12px] text-muted">Demo mode has no OpenBao, so logins can't be stored here.</p>}
            </section>
          )}

          <section className="space-y-2">
            <p className="text-[13px] font-semibold">{kind === "confluence" ? "Spaces to read" : "Folders to read"}</p>
            {!cur ? <p className="text-[12.5px] text-muted">Save first{kind === "folder" ? "" : " (with the login)"}, then browse and tick {kind === "confluence" ? "spaces" : "folders"} here.</p>
              : !canBrowse ? <p className="text-[12.5px] text-muted">Set the login first, then browse here.</p>
              : kind === "confluence" ? <SpacePicker sourceId={cur.id} value={choice} onChange={setChoice} />
              : <FolderPicker sourceId={cur.id} value={choice} onChange={setChoice} rootLabel={rootLabel} />}
          </section>

          {choice.exclude.length > 0 && (
            <section className="space-y-1.5">
              <p className="text-[13px] font-semibold">Skipped</p>
              <p className="text-[12px] text-muted">{kind === "confluence" ? "Pages" : "Files and folders"} The Watcher leaves out, including what was forgotten. Remove one to read it again (then Save).</p>
              <div className="flex max-h-48 flex-wrap gap-1.5 overflow-y-auto">
                {choice.exclude.map((x) => (
                  <span key={x} className="inline-flex items-center gap-1 rounded border border-edge-2 bg-panel-2 px-1.5 py-px font-mono text-[12px] wrap-break-word">
                    {kind === "confluence" ? `page ${x}` : x}
                    {admin && <button type="button" aria-label={`Read ${x} again`} className="text-muted hover:text-text"
                                      onClick={() => setChoice({ ...choice, exclude: choice.exclude.filter((e) => e !== x) })}><X size={12} /></button>}
                  </span>
                ))}
              </div>
            </section>
          )}

          {check && <CheckResult c={check} kind={kind} />}
          {msg && <p className={cn("rounded-md border px-3 py-2 text-[12.5px]", msg.ok ? "border-ok/30 bg-ok/10 text-ok" : "border-crit/30 bg-crit/10 text-crit")}>{msg.text}</p>}

          {admin && (
            <div className="flex flex-wrap items-center gap-2 border-t border-edge pt-4">
              <Button type="submit" disabled={busy || !name.trim() || !pinReady || choiceInvalid}>{cur ? "Save" : "Add source"}</Button>
              {cur && <Button type="button" variant="outline" onClick={runCheck} disabled={busy || !cur.enabled}
                              title="Lists what would be read with the folders chosen now. Nothing is learned.">{busy ? "Working…" : "Check what it would read"}</Button>}
              <span className="flex-1" />
              {cur && (confirmDelete ? (
                <span className="flex items-center gap-2 text-[12.5px]">
                  Delete {cur.name}? What was learned from it is forgotten at the next sync.
                  <Button type="button" size="sm" variant="outline" onClick={() => setConfirmDelete(false)}>Keep</Button>
                  <Button type="button" size="sm" className="bg-crit text-white hover:bg-crit/90" onClick={remove} disabled={busy}>Delete</Button>
                </span>
              ) : (
                <Button type="button" variant="ghost" onClick={() => setConfirmDelete(true)}><Trash2 size={13} />Delete</Button>
              ))}
            </div>
          )}
        </form>
      </DialogContent>
    </Dialog>
  );
}

function SpacePicker({ sourceId, value: c, onChange: set }: { sourceId: number; value: Choice; onChange: (v: Choice) => void }) {
  const [r, setR] = useState<BrowseResult | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const value = c.include;
  const mode: "all" | "some" = (c.only ?? value.length > 0) ? "some" : "all";
  const setMode = (m: "all" | "some") => set({ include: m === "all" ? [] : value, exclude: c.exclude, only: m === "some" });
  const onChange = (include: string[]) => set({ include, exclude: c.exclude, only: true });
  useEffect(() => { api.browseSource(sourceId).then(setR).catch((e) => setErr(errText(e))); }, [sourceId]);
  const on = (k: string) => value.includes(k);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-[13px]">
        <label className="flex items-center gap-2"><input type="radio" checked={mode === "all"} onChange={() => setMode("all")} className="accent-[var(--color-accent)]" />Every space the account can see</label>
        <label className="flex items-center gap-2"><input type="radio" checked={mode === "some"} onChange={() => setMode("some")} className="accent-[var(--color-accent)]" />Only the spaces I tick</label>
      </div>
      <div className="max-h-[320px] overflow-y-auto rounded-md border border-edge bg-bg p-1.5">
        {err ? <p className="p-1.5 text-[12.5px] text-crit">{err}</p> : !r ? <p className="p-1.5 text-[12.5px] text-muted">Listing spaces…</p> : (
          (r.spaces ?? []).map((s) => (
            <label key={s.key} className="flex items-center gap-2 rounded px-1.5 py-1 text-[13px] hover:bg-panel-2">
              <input type="checkbox" className="size-4 accent-[var(--color-accent)]" disabled={mode === "all"}
                     checked={mode === "all" || on(s.key)} onChange={() => onChange(on(s.key) ? value.filter((x) => x !== s.key) : [...value, s.key].sort())} />
              <span className="font-mono text-[12px] text-muted">{s.key}</span><span>{s.name}</span>
            </label>
          ))
        )}
      </div>
      {mode === "some" && !value.length && <p className="text-[12.5px] text-major">Tick at least one space, or choose every space.</p>}
    </div>
  );
}

function CertLine({ c, fresh }: { c: CertInfo; fresh: boolean }) {
  return (
    <p className="rounded-md border border-edge bg-bg p-2.5 text-[12px]">
      {fresh ? "Presented now (save to pin it): " : "Pinned: "}{c.subject}{c.self_signed ? ", self-signed" : `, by ${c.issuer}`}
      <span className="mt-1 block break-all font-mono text-[11px] text-muted">SHA-256 {c.sha256}</span>
    </p>
  );
}

export function CheckResult({ c, kind }: { c: SourceCheck; kind: SourceKind }) {
  const Icon = c.status === "fail" ? XCircle : c.status === "warn" ? CircleAlert : CheckCircle2;
  const tone = c.status === "fail" ? "text-crit" : c.status === "warn" ? "text-major" : "text-ok";
  const unit = kind === "confluence" ? "page" : "file";
  return (
    <div className="space-y-2 rounded-md border border-edge p-3 text-[12.5px]">
      <p className={cn("flex flex-wrap items-center gap-1.5 font-medium", tone)}>
        <Icon size={14} />
        {c.status === "fail" ? "Could not read it" : `Would read ${plural(c.files, unit)}${c.truncated ? " or more (stopped counting)" : ""}`}
        <span className="font-normal text-muted">· checked <Ago iso={c.at} /></span>
      </p>
      {c.error && <p className="text-crit wrap-break-word">{c.error}</p>}
      {!!c.unreadable_folders && <p className="text-major">{plural(c.unreadable_folders, "folder")} could not be listed (permissions?). Files under them are kept as they are.</p>}
      {c.by_folder.length > 0 && (
        <table className="w-full">
          <thead className="text-left text-[11.5px] text-muted"><tr><th className="py-1 font-medium">{kind === "confluence" ? "Space" : "Folder"}</th><th className="w-24 py-1 text-right font-medium">{unit}s</th></tr></thead>
          <tbody>
            {c.by_folder.map((f) => (
              <tr key={f.folder} className="border-t border-edge"><td className="py-1 font-mono text-[12px] wrap-break-word">{f.folder}</td><td className="py-1 text-right tabular-nums">{f.files.toLocaleString()}</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {Object.keys(c.by_type).length > 0 && (
        <p className="text-muted">Types: {Object.entries(c.by_type).map(([t, n]) => `${n} ${t}`).join(", ")}</p>
      )}
    </div>
  );
}
