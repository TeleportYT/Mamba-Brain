"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CheckCircle2, ChevronRight, CircleAlert, KeyRound, Lock, LockOpen, Network, Pencil, Pin, Plus, Server, Trash2, XCircle } from "lucide-react";
import {
  api, getToken, type BrainStatus, type CertInfo, type SiteIn, type SiteKind, type SiteRow, type SitesOverview, type SiteTest, type TlsMode, type User,
} from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { Ago } from "@/components/ui/ago";

/** The API answers errors as {"detail": "..."}: show just the sentence. */
function errText(e: unknown) {
  const m = e instanceof Error ? e.message : String(e);
  try { const d = JSON.parse(m).detail; return typeof d === "string" ? d : m; } catch { return m; }
}

const KIND: Record<SiteKind, { title: string; one: string; blurb: string; placeholder: string }> = {
  apic: { title: "ACI fabrics", one: "APIC cluster", blurb: "One row per APIC cluster. Use any controller's address, or a name that points at the cluster.", placeholder: "https://apic-dc1.corp.local" },
  avi: { title: "Avi controllers", one: "Avi controller", blurb: "One row per Avi controller cluster.", placeholder: "https://avi-dc1.corp.local" },
};

const TLS: Record<TlsMode, { label: string; short: string; help: string }> = {
  ca: { label: "Trust the internal CA", short: "Internal CA", help: "Checks the certificate against tls/ca.pem and the host name. Use this when the site has a certificate from your CA." },
  pin: { label: "Pin this server's certificate", short: "Pinned", help: "Trusts exactly the certificate you fetch and confirm here, even if it is self-signed. Anything else is refused. Fetch and pin it again after the certificate is renewed." },
  off: { label: "Don't verify", short: "Not verified", help: "Connects without checking who answers. The login could be read by anyone in the path. Use this only as a stopgap." },
};

function TlsPill({ mode }: { mode: TlsMode }) {
  const Icon = mode === "off" ? LockOpen : mode === "pin" ? Pin : Lock;
  return (
    <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-px text-[11.5px]",
      mode === "off" ? "border-major/40 bg-major/10 text-major" : "border-edge-2 bg-panel-2 text-text/80")}>
      <Icon size={11} />{TLS[mode].short}
    </span>
  );
}

function TestBadge({ t }: { t: SiteTest | null }) {
  if (!t) return <span className="text-[12.5px] text-muted">Not tested</span>;
  const Icon = t.status === "fail" ? XCircle : t.status === "warn" ? CircleAlert : CheckCircle2;
  const tone = t.status === "fail" ? "text-crit" : t.status === "warn" ? "text-major" : "text-ok";
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-[12.5px]", tone)} title={t.at}>
      <Icon size={13} />{t.status === "fail" ? "Failed" : t.status === "warn" ? "Works, not verified" : "Works"}
      <span className="text-muted">· <Ago iso={t.at} /></span>
    </span>
  );
}

export default function SitesPage() {
  const router = useRouter();
  const [data, setData] = useState<SitesOverview | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [editing, setEditing] = useState<{ kind: SiteKind; site: SiteRow | null } | null>(null);

  const refresh = useCallback(async () => {
    try { setData(await api.sites()); setErr(null); }
    catch (e) { setErr(errText(e)); }
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    api.brain().then(setStatus).catch(() => {});
    void refresh();
  }, [refresh, router]);

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="sites" user={user} status={status} />
      <main className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[1600px] space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
            <ChevronRight size={13} className="text-muted" />
            <span>Sites</span>
          </div>
          {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[13px] text-crit">{err}</p>}
          {!data && !err && <p className="text-[13px] text-muted">Loading…</p>}
          {data && (
            <>
              <p className="max-w-[1000px] text-[13px] leading-relaxed text-text/80">
                These are the systems The Watcher reads. Changes apply within seconds, with no restart and no .env edit.
                Logins are kept in OpenBao and never shown again. Mamba only ever reads from these systems.
                {!data.can_edit && " Only admins can change sites."}
              </p>
              {(["apic", "avi"] as SiteKind[]).map((k) => (
                <KindCard key={k} kind={k} data={data} onEdit={(site) => setEditing({ kind: k, site })} onChange={refresh} />
              ))}
            </>
          )}
        </div>
      </main>
      {editing && data && (
        <SiteDialog kind={editing.kind} site={editing.site} demo={data.demo}
                    onClose={() => setEditing(null)} onSaved={() => { void refresh(); }} />
      )}
    </div>
  );
}

function KindCard({ kind, data, onEdit, onChange }: {
  kind: SiteKind; data: SitesOverview; onEdit: (s: SiteRow | null) => void; onChange: () => void;
}) {
  const rows = data.sites.filter((s) => s.kind === kind);
  const [testing, setTesting] = useState<number | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const test = async (s: SiteRow) => {
    setTesting(s.id); setErr(null);
    try { await api.testSite(s.id); setOpen(s.id); onChange(); } catch (x) { setErr(errText(x)); }
    finally { setTesting(null); }
  };
  const admin = data.can_edit;
  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between gap-3 py-3">
        <div className="min-w-0">
          <CardTitle className="flex items-center gap-2"><Server size={15} className="text-muted" />{KIND[kind].title}
            <span className="text-[12.5px] font-normal text-muted">{rows.filter((r) => r.enabled).length} in use</span></CardTitle>
          <p className="mt-0.5 text-[12.5px] text-muted">{KIND[kind].blurb}</p>
        </div>
        {admin && <Button size="sm" onClick={() => onEdit(null)}><Plus size={14} />Add {KIND[kind].one}</Button>}
      </CardHeader>
      <CardContent className="space-y-2">
        <div className="overflow-hidden rounded-md border border-edge">
          <table className="w-full text-[13px]">
            <thead className="bg-panel-2 text-left text-[11.5px] text-muted">
              <tr>
                <th className="px-3 py-2 font-medium">Name</th><th className="px-3 py-2 font-medium">Address</th>
                <th className="px-3 py-2 font-medium">TLS</th>
                {admin && <th className="px-3 py-2 font-medium">Login</th>}
                <th className="px-3 py-2 font-medium">Last test</th><th className="w-44" />
              </tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <SiteRowView key={s.id} s={s} admin={admin} testing={testing === s.id} open={open === s.id}
                             onToggle={() => setOpen(open === s.id ? null : s.id)} onTest={() => test(s)} onEdit={() => onEdit(s)} />
              ))}
              {rows.length === 0 && (
                <tr><td colSpan={admin ? 6 : 5} className="px-3 py-4 text-center text-muted">No {KIND[kind].one}s yet.{admin ? " Add one to start reading it." : ""}</td></tr>
              )}
            </tbody>
          </table>
        </div>
        {err && <p className="text-[12.5px] text-crit">{err}</p>}
      </CardContent>
    </Card>
  );
}

function LoginText({ s }: { s: SiteRow }) {
  const c = s.credentials;
  if (!c) return null;
  if (!c.set) return <span className="text-[12.5px] text-crit">Not set</span>;
  const where = c.from === "page" ? "Set here" : c.from === "shared" ? "Shared login" : c.from === "demo" ? "Demo" : "From bao-put.sh";
  return <span className="text-[12.5px] text-text/80">{where}{c.username ? <span className="text-muted"> · {c.username}</span> : null}</span>;
}

function SiteRowView({ s, admin, testing, open, onToggle, onTest, onEdit }: {
  s: SiteRow; admin: boolean; testing: boolean; open: boolean; onToggle: () => void; onTest: () => void; onEdit: () => void;
}) {
  return (
    <>
      <tr className={cn("border-t border-edge align-top", !s.enabled && "text-text/55")}>
        <td className="px-3 py-2">
          <span className="font-medium">{s.name}</span>
          {!s.enabled && <span className="ms-2 rounded border border-edge-2 px-1.5 py-px text-[11px] text-muted">Off</span>}
          {s.note && <p className="mt-0.5 text-[12px] text-muted">{s.note}</p>}
        </td>
        <td className="px-3 py-2"><span className="break-all font-mono text-[12px]">{s.url}</span></td>
        <td className="px-3 py-2"><TlsPill mode={s.tls_mode} /></td>
        {admin && <td className="px-3 py-2"><LoginText s={s} /></td>}
        <td className="px-3 py-2">
          {s.last_test ? <button type="button" onClick={onToggle} className="text-left hover:underline"><TestBadge t={s.last_test} /></button>
            : <TestBadge t={null} />}
        </td>
        <td className="whitespace-nowrap px-2 py-1.5 text-right">
          {admin && (
            <div className="flex justify-end gap-1.5">
              <Button size="sm" variant="outline" onClick={onTest} disabled={testing || !s.enabled}>{testing ? "Testing…" : "Test"}</Button>
              <Button size="sm" variant="ghost" onClick={onEdit} title="Edit"><Pencil size={13} />Edit</Button>
            </div>
          )}
        </td>
      </tr>
      {open && s.last_test && (
        <tr className="border-t border-edge bg-panel-2/60">
          <td colSpan={admin ? 6 : 5} className="px-3 py-2"><TestSteps t={s.last_test} /></td>
        </tr>
      )}
    </>
  );
}

function TestSteps({ t }: { t: SiteTest }) {
  return (
    <ul className="space-y-1">
      {t.steps.map((st) => (
        <li key={st.step} className="flex gap-2 text-[12.5px]">
          {st.ok ? <CheckCircle2 size={13} className="mt-0.5 shrink-0 text-ok" /> : <XCircle size={13} className="mt-0.5 shrink-0 text-crit" />}
          <span className="w-24 shrink-0 text-muted">{st.step}</span>
          <span className="min-w-0 flex-1 wrap-break-word">{st.detail}</span>
          <span className="shrink-0 font-mono text-[11.5px] text-muted">{st.ms} ms</span>
        </li>
      ))}
    </ul>
  );
}

const input = "h-9 w-full rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent";

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block space-y-1">
      <span className="text-[12.5px] font-medium">{label}</span>
      {children}
      {hint && <span className="block text-[12px] text-muted">{hint}</span>}
    </label>
  );
}

function CertBox({ c, title }: { c: CertInfo; title: string }) {
  return (
    <div className="rounded-md border border-edge bg-bg p-3 text-[12.5px]">
      <p className="mb-1.5 font-medium">{title}</p>
      {c.error ? <p className="text-crit">{c.error}</p> : (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
          <dt className="text-muted">Subject</dt><dd className="wrap-break-word">{c.subject}</dd>
          <dt className="text-muted">Issuer</dt><dd className="wrap-break-word">{c.self_signed ? "self-signed" : c.issuer}</dd>
          <dt className="text-muted">Expires</dt><dd>{new Date(c.not_after).toLocaleDateString()}</dd>
          <dt className="text-muted">SHA-256</dt><dd className="break-all font-mono text-[11.5px]">{c.sha256}</dd>
        </dl>
      )}
    </div>
  );
}

function SiteDialog({ kind, site, demo, onClose, onSaved }: {
  kind: SiteKind; site: SiteRow | null; demo: boolean; onClose: () => void; onSaved: () => void;
}) {
  const [cur, setCur] = useState<SiteRow | null>(site);
  const [name, setName] = useState(site?.name ?? "");
  const [url, setUrl] = useState(site?.url ?? "");
  const [enabled, setEnabled] = useState(site?.enabled ?? true);
  const [mode, setMode] = useState<TlsMode>(site?.tls_mode ?? "pin");
  const [pem, setPem] = useState<string | null>(null);
  const [fetched, setFetched] = useState<CertInfo | null>(null);
  const [tenant, setTenant] = useState(site?.options?.tenant ?? "");
  const [apiVersion, setApiVersion] = useState(site?.options?.api_version ?? "");
  const [note, setNote] = useState(site?.note ?? "");
  const [user, setUser] = useState("");
  const [secret, setSecret] = useState("");
  const [certName, setCertName] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [test, setTest] = useState<SiteTest | null>(null);

  const loginFilled = user.trim() && secret.trim() && (kind === "avi" || certName.trim());

  const fetchCert = async () => {
    setBusy(true); setMsg(null);
    try { const r = await api.fetchCertificate(url); setPem(r.pem); setFetched(r.info); }
    catch (x) { setMsg({ ok: false, text: errText(x) }); }
    finally { setBusy(false); }
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setMsg(null); setTest(null);
    const body: SiteIn = { name: name.trim(), url: url.trim(), enabled, tls_mode: mode, note: note.trim(),
      options: kind === "avi" ? { tenant: tenant.trim(), api_version: apiVersion.trim() } : {} };
    if (pem) body.tls_cert_pem = pem;
    try {
      const saved = cur ? await api.updateSite(cur.id, body) : await api.addSite({ ...body, kind });
      setCur(saved);
      let text = cur ? "Saved." : "Site added.";
      if (loginFilled) {
        await api.setSiteLogin(saved.id, kind === "apic"
          ? { username: user.trim(), cert_name: certName.trim(), private_key_pem: secret }
          : { username: user.trim(), password: secret });
        setUser(""); setSecret(""); setCertName("");
        text += " Login stored in OpenBao.";
      }
      setPem(null); setFetched(null);
      setMsg({ ok: true, text: text + " Use Test to check it." });
      onSaved();
    } catch (x) { setMsg({ ok: false, text: errText(x) }); }
    finally { setBusy(false); }
  };

  const runTest = async () => {
    if (!cur) return;
    setBusy(true); setMsg(null);
    try { setTest(await api.testSite(cur.id)); onSaved(); } catch (x) { setMsg({ ok: false, text: errText(x) }); }
    finally { setBusy(false); }
  };

  const remove = async () => {
    if (!cur) return;
    setBusy(true);
    try { await api.removeSite(cur.id); onSaved(); onClose(); } catch (x) { setMsg({ ok: false, text: errText(x) }); setBusy(false); }
  };

  const savedCert = cur?.cert && !fetched ? cur.cert : null;
  const pinReady = mode !== "pin" || !!pem || !!cur?.cert;

  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent side title={cur ? `${cur.name}` : `Add ${KIND[kind].one}`} icon={<Network size={17} className="text-muted" />}>
        <form onSubmit={save} className="space-y-5">
          <section className="space-y-3">
            <div className="grid gap-3 min-[700px]:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
              <Field label="Name" hint="Short, as the team calls it (e.g. DC1). The Watcher uses it in answers.">
                <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="DC1" required />
              </Field>
              <Field label="Address" hint="https:// and the host name or IP, with :port if it isn't 443.">
                <input className={cn(input, "font-mono")} value={url} onChange={(e) => { setUrl(e.target.value); setFetched(null); setPem(null); }}
                       placeholder={KIND[kind].placeholder} required />
              </Field>
            </div>
            {kind === "avi" && (
              <div className="grid gap-3 min-[700px]:grid-cols-2">
                <Field label="Tenant (optional)" hint="Empty = all tenants (*).">
                  <input className={input} value={tenant} onChange={(e) => setTenant(e.target.value)} placeholder="*" />
                </Field>
                <Field label="API version (optional)" hint="Empty = read from the controller, so controllers on different releases each get their own. Set it only to pin one.">
                  <input className={input} value={apiVersion} onChange={(e) => setApiVersion(e.target.value)} placeholder="auto" />
                </Field>
              </div>
            )}
            <Field label="Note (optional)">
              <input className={input} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. new cluster since March" />
            </Field>
            <label className="flex items-center gap-2 text-[13px]">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} className="size-4 accent-[var(--color-accent)]" />
              In use (turn off to stop reading this site without deleting it)
            </label>
          </section>

          <section className="space-y-2">
            <p className="text-[13px] font-semibold">TLS certificate</p>
            {(Object.keys(TLS) as TlsMode[]).map((m) => (
              <label key={m} className={cn("flex cursor-pointer gap-2.5 rounded-md border p-2.5", mode === m ? "border-accent/50 bg-accent/5" : "border-edge")}>
                <input type="radio" name="tls" checked={mode === m} onChange={() => setMode(m)} className="mt-0.5 accent-[var(--color-accent)]" />
                <span><span className="text-[13px] font-medium">{TLS[m].label}</span>
                  <span className="block text-[12px] text-muted">{TLS[m].help}</span></span>
              </label>
            ))}
            {mode === "pin" && (
              <div className="space-y-2 pt-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Button type="button" size="sm" variant="outline" onClick={fetchCert} disabled={busy || !url.trim() || demo}>
                    <Pin size={13} />{cur?.cert ? "Fetch the current certificate" : "Fetch certificate"}
                  </Button>
                  <span className="text-[12px] text-muted">{demo ? "Not available in demo mode." : "Reads the certificate the server presents now. Nothing else is sent."}</span>
                </div>
                {fetched && <CertBox c={fetched} title="Certificate the server presents now: compare the SHA-256 with the one in the APIC/Avi GUI, then save to pin it" />}
                {savedCert && <CertBox c={savedCert} title="Pinned certificate" />}
              </div>
            )}
          </section>

          <section className="space-y-3">
            <div>
              <p className="flex items-center gap-1.5 text-[13px] font-semibold"><KeyRound size={14} className="text-muted" />Login</p>
              <p className="text-[12px] text-muted">
                {cur?.credentials?.set
                  ? `Now: ${cur.credentials.from === "page" ? "set on this page" : cur.credentials.from === "shared" ? "the shared login" : "loaded with bao-put.sh"} (${cur.credentials.username}, ${cur.credentials.path}). Fill these in only to replace it.`
                  : "Use a read-only account. Stored in OpenBao when you save, and never shown again."}
              </p>
            </div>
            <div className="grid gap-3 min-[700px]:grid-cols-2">
              <Field label="Username">
                <input className={input} value={user} onChange={(e) => setUser(e.target.value)} autoComplete="off" placeholder={kind === "apic" ? "mamba-ro" : "mamba-ro"} />
              </Field>
              {kind === "apic" ? (
                <Field label="Certificate name" hint="The X.509 certificate name on the APIC user.">
                  <input className={input} value={certName} onChange={(e) => setCertName(e.target.value)} autoComplete="off" placeholder="mamba" />
                </Field>
              ) : (
                <Field label="Password">
                  <input className={input} type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" />
                </Field>
              )}
            </div>
            {kind === "apic" && (
              <Field label="Private key (PEM)" hint="The key that signs requests for that certificate.">
                <textarea className={cn(input, "h-28 py-2 font-mono text-[11.5px]")} value={secret} onChange={(e) => setSecret(e.target.value)}
                          placeholder="Paste the PEM key (BEGIN ... PRIVATE KEY)" spellCheck={false} />
              </Field>
            )}
          </section>

          {msg && <p className={cn("rounded-md border px-3 py-2 text-[12.5px]", msg.ok ? "border-ok/30 bg-ok/10 text-ok" : "border-crit/30 bg-crit/10 text-crit")}>{msg.text}</p>}
          {test && <div className="rounded-md border border-edge p-3"><p className="mb-2"><TestBadge t={test} /></p><TestSteps t={test} /></div>}

          <div className="flex flex-wrap items-center gap-2 border-t border-edge pt-4">
            <Button type="submit" disabled={busy || !name.trim() || !url.trim() || !pinReady}>{cur ? "Save" : "Add site"}</Button>
            {cur && <Button type="button" variant="outline" onClick={runTest} disabled={busy || !cur.enabled}>Test</Button>}
            <span className="flex-1" />
            {cur && (confirmDelete ? (
              <span className="flex items-center gap-2 text-[12.5px]">
                Delete {cur.name}? The Watcher stops reading it.
                <Button type="button" size="sm" variant="outline" onClick={() => setConfirmDelete(false)}>Keep</Button>
                <Button type="button" size="sm" className="bg-crit text-white hover:bg-crit/90" onClick={remove} disabled={busy}>Delete</Button>
              </span>
            ) : (
              <Button type="button" variant="ghost" onClick={() => setConfirmDelete(true)}><Trash2 size={13} />Delete</Button>
            ))}
          </div>
          {mode === "pin" && !pinReady && <p className="text-[12px] text-muted">Fetch the certificate first, so there is something to pin.</p>}
        </form>
      </DialogContent>
    </Dialog>
  );
}
