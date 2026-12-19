"use client";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ChevronRight, CircleAlert, Download, EyeOff, FileText, Languages, Pencil, Plus, RefreshCw, ShieldCheck, X,
} from "lucide-react";
import {
  api, getToken, type BrainStatus, type TacMapping, type TacReport, type TacReportIn, type TacRules, type TacSource,
  type TacVendor, type User,
} from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useCanEdit, useRole, VIEWER_NOTE } from "@/lib/role";
import { errText, input } from "@/components/sources/common";
import { Ago } from "@/components/ui/ago";

const SOURCES: { id: TacSource; label: string; hint: string; ref?: string }[] = [
  { id: "paste", label: "Paste text", hint: "Any report, answer, log excerpt or output." },
  { id: "chat", label: "Watcher answer", hint: "One of The Watcher's answers and the question before it.", ref: "Answer number" },
  { id: "alert", label: "Alert", hint: "A live alert, what was verified and how it changed.", ref: "Alert number" },
  { id: "incident", label: "Past incident", hint: "The recorded facts of a cleared incident.", ref: "Incident number" },
  { id: "environment", label: "Environment state", hint: "Product versions per site and the verified alerts now." },
];
const STATUS: Record<TacReport["status"], { label: string; cls: string }> = {
  draft: { label: "Draft", cls: "text-muted border-edge-2" },
  approved: { label: "Approved", cls: "text-ok border-ok/40" },
  exported: { label: "Sent out", cls: "text-accent border-accent/40" },
};
const MASK_LABEL: Record<string, string> = {
  ip: "IP addresses", mac: "MAC addresses", email: "E-mail addresses", hostnames: "Host names", users: "User names",
  serials: "Serial numbers", aci: "ACI object names", avi: "Avi object names", sites: "Site names",
};

export default function Page() {
  return <Suspense><TacPage /></Suspense>;
}

function TacPage() {
  const router = useRouter();
  const params = useSearchParams();
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [list, setList] = useState<TacReport[] | null>(null);
  const [fourEyes, setFourEyes] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | "new" | null>(params.get("source") ? "new" : Number(params.get("id")) || null);
  const [rulesOpen, setRulesOpen] = useState(false);
  const canEdit = useCanEdit();

  const refresh = useCallback(async () => {
    try { const r = await api.tacReports(); setList(r.reports); setFourEyes(r.four_eyes); setErr(null); }
    catch (e) { setErr(errText(e)); }
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    api.brain().then(setStatus).catch(() => {});
    void refresh();
  }, [refresh, router]);
  useEffect(() => {
    if (selected === null && list?.length) setSelected(list[0].id);
  }, [list, selected]);

  const pick = (id: number | "new") => { setSelected(id); router.replace(id === "new" ? "/tac" : `/tac?id=${id}`, { scroll: false }); };

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="tac" user={user} status={status} />
      <main className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[1600px] space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
            <ChevronRight size={13} className="text-muted" />
            <span>TAC reports</span>
            <button type="button" onClick={() => setRulesOpen(true)}
                    className="ms-auto flex items-center gap-1.5 text-muted transition-colors hover:text-text">
              <EyeOff size={14} />Masking rules
            </button>
          </div>
          <p className="max-w-[1000px] text-[13px] leading-relaxed text-text/80">
            Reports for vendor support (Cisco TAC, VMware by Broadcom and others), with every real name, address and secret
            replaced by a placeholder. The same name always gets the same placeholder, so the report stays readable. Nothing
            leaves this page until an engineer reviews it, the leak check is clean and it is approved.
            {fourEyes && " Someone other than the author approves."}{!canEdit && ` ${VIEWER_NOTE}`}
          </p>
          {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[13px] text-crit">{err}</p>}
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-[300px_minmax(0,1fr)]">
            <aside className="space-y-2">
              {canEdit && (
                <Button className="w-full" onClick={() => pick("new")}><Plus size={14} />New report</Button>
              )}
              {!list && !err && <p className="text-[13px] text-muted">Loading…</p>}
              {list?.length === 0 && <p className="text-[13px] text-muted">No reports yet.</p>}
              <ul className="space-y-1.5">
                {list?.map((r) => (
                  <li key={r.id}>
                    <button type="button" onClick={() => pick(r.id)}
                            className={cn("block w-full rounded-md border px-3 py-2 text-start transition-colors",
                              selected === r.id ? "border-accent/60 bg-panel-2" : "border-edge bg-panel hover:border-edge-2")}>
                      <span className="block text-[13px] leading-snug text-text" dir="auto">{r.title}</span>
                      <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted">
                        <StatusPill s={r.status} />
                        {r.leak_count > 0 && <span className="text-crit">{r.leak_count} to fix</span>}
                        <span>#{r.id}</span><span><Ago iso={r.created_at} /></span>
                        {r.case_number && <span className="font-mono">{r.case_number}</span>}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </aside>
            <section className="min-w-0">
              {selected === "new"
                ? <NewReport initial={{ source: (params.get("source") as TacSource) || "paste", ref: params.get("ref") ?? "" }}
                             onMade={(r) => { void refresh(); pick(r.id); }} onCancel={() => setSelected(list?.[0]?.id ?? null)} />
                : typeof selected === "number"
                  ? <ReportView key={selected} id={selected} me={user} fourEyes={fourEyes} onChanged={refresh} />
                  : null}
            </section>
          </div>
        </div>
      </main>
      {rulesOpen && <RulesDialog onClose={() => setRulesOpen(false)} />}
    </div>
  );
}

function StatusPill({ s }: { s: TacReport["status"] }) {
  return <span className={cn("rounded border px-1.5 py-px text-[11.5px]", STATUS[s].cls)}>{STATUS[s].label}</span>;
}

// ------------------------------------------------------------ new report -- //
function NewReport({ initial, onMade, onCancel }: { initial: { source: TacSource; ref: string }; onMade: (r: TacReport) => void; onCancel: () => void }) {
  const [f, setF] = useState<TacReportIn>({ source: initial.source, ref: initial.ref, text: "", title: "", style: "as_is", vendor: "cisco", case_number: "" });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const src = SOURCES.find((s) => s.id === f.source)!;
  const set = (p: Partial<TacReportIn>) => setF((x) => ({ ...x, ...p }));
  const make = async () => {
    setBusy(true); setErr(null);
    try { onMade(await api.makeTacReport(f)); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  const ready = f.source === "paste" ? (f.text ?? "").trim().length > 0 : src.ref ? /^\d+$/.test(f.ref ?? "") : true;
  return (
    <div className="space-y-4 rounded-md border border-edge bg-panel p-4">
      <h2 className="text-[15px] font-semibold">New TAC report</h2>
      <div className="space-y-1.5">
        <span className="text-[12.5px] font-medium">From</span>
        <div className="flex flex-wrap gap-1.5">
          {SOURCES.map((s) => (
            <button key={s.id} type="button" onClick={() => set({ source: s.id })}
                    className={cn("rounded-md border px-3 py-1.5 text-[13px] transition-colors",
                      f.source === s.id ? "border-accent bg-accent/10 text-text" : "border-edge-2 text-muted hover:text-text")}>
              {s.label}
            </button>
          ))}
        </div>
        <p className="text-[12px] text-muted">{src.hint}</p>
      </div>
      {f.source === "paste" && (
        <textarea value={f.text} onChange={(e) => set({ text: e.target.value })} rows={12} dir="auto"
                  placeholder="Paste the report here. It stays on this server; only the sanitized copy can be exported."
                  className="w-full rounded-md border border-edge bg-bg p-3 font-mono text-[12.5px] leading-relaxed outline-none focus:border-accent" />
      )}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
        {src.ref && (
          <label className="block space-y-1">
            <span className="text-[12.5px] font-medium">{src.ref}</span>
            <input className={input} inputMode="numeric" value={f.ref} onChange={(e) => set({ ref: e.target.value.trim() })} />
          </label>
        )}
        <label className="block space-y-1">
          <span className="text-[12.5px] font-medium">Title <span className="font-normal text-muted">(optional)</span></span>
          <input className={input} value={f.title} onChange={(e) => set({ title: e.target.value })} dir="auto" />
        </label>
        <label className="block space-y-1">
          <span className="text-[12.5px] font-medium">Vendor</span>
          <select className={input} value={f.vendor} onChange={(e) => set({ vendor: e.target.value as TacVendor })}>
            <option value="cisco">Cisco</option><option value="vmware">VMware by Broadcom</option><option value="other">Other</option>
          </select>
        </label>
        <label className="block space-y-1">
          <span className="text-[12.5px] font-medium">Case number <span className="font-normal text-muted">(optional)</span></span>
          <input className={input} value={f.case_number} onChange={(e) => set({ case_number: e.target.value })} />
        </label>
      </div>
      <label className="flex items-start gap-2 text-[13px]">
        <input type="checkbox" className="mt-0.5" checked={f.style === "tac_case"}
               onChange={(e) => set({ style: e.target.checked ? "tac_case" : "as_is" })} />
        <span>Write it up as a TAC case first
          <span className="block text-[12px] text-muted">The Watcher rewrites the facts as problem, impact, environment, timeline,
            errors, what was checked and the ask, using the on-prem model. Masking runs after that.</span>
        </span>
      </label>
      {err && <p className="text-[13px] text-crit">{err}</p>}
      <div className="flex gap-2">
        <Button onClick={make} disabled={busy || !ready}>{busy ? "Sanitizing…" : "Make sanitized report"}</Button>
        <Button variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------ one report -- //
function ReportView({ id, me, fourEyes, onChanged }: { id: number; me: User | null; fourEyes: boolean; onChanged: () => void }) {
  const [r, setR] = useState<TacReport | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [word, setWord] = useState({ text: "", kind: "name", always: false });
  const [reply, setReply] = useState("");
  const [revealed, setRevealed] = useState<string | null>(null);
  const [caseNo, setCaseNo] = useState("");
  const canEdit = useCanEdit();
  const admin = useRole() === "admin";

  useEffect(() => {
    api.tacReport(id).then((x) => { setR(x); setCaseNo(x.case_number); }).catch((e) => setErr(errText(e)));
  }, [id]);

  const act = async (label: string, fn: () => Promise<TacReport>) => {
    setBusy(label); setErr(null);
    try { const x = await fn(); setR(x); setCaseNo(x.case_number); onChanged(); return true; }
    catch (e) {
      setErr(errText(e));
      api.tacReport(id).then(setR).catch(() => {}); // the leak list may have changed
      return false;
    } finally { setBusy(""); }
  };
  const download = async (fmt: "md" | "txt") => {
    setBusy(fmt); setErr(null);
    try {
      const { name, blob } = await api.exportTacReport(id, fmt);
      const url = URL.createObjectURL(blob);
      const a = Object.assign(document.createElement("a"), { href: url, download: name });
      a.click(); URL.revokeObjectURL(url);
      setR(await api.tacReport(id)); onChanged();
    } catch (e) { setErr(errText(e)); api.tacReport(id).then(setR).catch(() => {}); } finally { setBusy(""); }
  };

  const mapping = useMemo(() => (r?.mapping ?? []).filter((m) => m.count > 0), [r]);
  if (err && !r) return <p className="text-[13px] text-crit">{err}</p>;
  if (!r) return <p className="text-[13px] text-muted">Loading…</p>;
  const clean = r.leak_count === 0;
  const selfApprove = fourEyes && me?.username === r.created_by;

  return (
    <div className="space-y-4">
      <div className="space-y-3 rounded-md border border-edge bg-panel p-4">
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-[15px] font-semibold leading-snug" dir="auto">{r.safe_title || r.title}</h2>
            <p className="mt-0.5 text-[12px] text-muted" dir="auto">
              On-prem title: {r.title} · #{r.id} by {r.created_by} <Ago iso={r.created_at} />
              {r.style === "tac_case" && " · written up as a TAC case"}
            </p>
          </div>
          <StatusPill s={r.status} />
        </div>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-[13px]">
          <span className={cn("flex items-center gap-1.5", clean ? "text-ok" : "text-crit")}>
            {clean ? <ShieldCheck size={15} /> : <CircleAlert size={15} />}
            {clean ? "Leak check clean" : `Leak check: ${r.leak_count} to fix`}
          </span>
          <span className="text-muted">{r.masked} names and addresses masked</span>
          {r.secrets > 0 && <span className="text-muted">{r.secrets} secret{r.secrets > 1 ? "s" : ""} blanked</span>}
          {r.edited && <span className="text-major">Edited by hand</span>}
          {r.approved_by && <span className="text-muted">Approved by {r.approved_by} <Ago iso={r.approved_at} /></span>}
          {r.exports > 0 && <span className="text-muted">Downloaded {r.exports}× (last by {r.exported_by})</span>}
        </div>
        {canEdit && (
          <div className="flex flex-wrap items-end gap-2 border-t border-edge pt-3">
            <label className="block space-y-1">
              <span className="text-[12px] text-muted">Case number</span>
              <input className={cn(input, "w-44")} value={caseNo} onChange={(e) => setCaseNo(e.target.value)}
                     onBlur={() => caseNo !== r.case_number && act("case", () => api.updateTacReport(id, { case_number: caseNo }))} />
            </label>
            <div className="ms-auto flex flex-wrap gap-2">
              <Button variant="outline" disabled={!!busy} onClick={() => act("again", () => api.resanitizeTacReport(id))}
                      title="Sanitize the original again with today's rules (drops hand edits)">
                <RefreshCw size={14} />Sanitize again
              </Button>
              {r.status === "draft" ? (
                <Button disabled={!!busy || !clean || selfApprove} onClick={() => act("approve", () => api.approveTacReport(id))}
                        title={selfApprove ? "Four-eyes: someone else approves your report" : !clean ? "Fix the leak check first" : "I reviewed it: OK to send"}>
                  <ShieldCheck size={14} />{busy === "approve" ? "Checking…" : "Approve for sending"}
                </Button>
              ) : (
                <>
                  <Button disabled={!!busy} onClick={() => download("md")}><Download size={14} />Download .md</Button>
                  <Button variant="outline" disabled={!!busy} onClick={() => download("txt")}><Download size={14} />.txt</Button>
                </>
              )}
            </div>
          </div>
        )}
        {selfApprove && r.status === "draft" && <p className="text-[12px] text-muted">Four-eyes is on: another engineer approves this report.</p>}
        {err && <p className="text-[13px] text-crit">{err}</p>}
      </div>

      {!clean && (
        <div className="rounded-md border border-crit/40 bg-panel p-4">
          <h3 className="mb-2 text-[13.5px] font-semibold text-crit">Still looks real</h3>
          <ul className="space-y-1.5 text-[13px]">
            {r.leaks?.map((l, i) => (
              <li key={i} className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-mono text-[12px] text-muted">{l.line ? `line ${l.line}` : "title"}</span>
                <span>{l.rule}</span>
                <code className="wrap-break-word rounded bg-bg px-1.5 py-px text-[12px] text-text/85">{l.excerpt}</code>
                {canEdit && !l.rule.startsWith("denylist") && !l.rule.startsWith("secret") && l.excerpt.length < 80 && (
                  <button type="button" className="text-[12px] text-accent hover:underline"
                          onClick={() => act("mask", () => api.tacWord(id, { text: l.excerpt, action: "mask" }))}>Mask it</button>
                )}
              </li>
            ))}
          </ul>
          <p className="mt-2 text-[12px] text-muted">Mask the word, edit the sanitized text, or add the name to the rules. A denylist hit must be edited out.</p>
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Pane title="Original" note="Stays on this server" text={r.original ?? ""} marks={mapping.map((m) => m.real)} cls="bg-major/15 text-text" />
        <div className="min-w-0 rounded-md border border-edge bg-panel">
          <div className="flex items-center gap-2 border-b border-edge px-3 py-2">
            <span className="text-[13px] font-semibold">Sanitized</span>
            <span className="text-[12px] text-muted">What TAC gets</span>
            {canEdit && editing === null && (
              <button type="button" onClick={() => setEditing(r.sanitized ?? "")} className="ms-auto flex items-center gap-1 text-[12px] text-muted hover:text-text">
                <Pencil size={12} />Edit
              </button>
            )}
          </div>
          {editing !== null ? (
            <div className="space-y-2 p-3">
              <textarea value={editing} onChange={(e) => setEditing(e.target.value)} rows={22}
                        className="w-full rounded-md border border-edge bg-bg p-3 font-mono text-[12.5px] leading-relaxed outline-none focus:border-accent" />
              <div className="flex gap-2">
                <Button size="sm" disabled={!!busy} onClick={async () => { if (await act("edit", () => api.updateTacReport(id, { sanitized: editing }))) setEditing(null); }}>
                  Save and check
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>Cancel</Button>
              </div>
            </div>
          ) : (
            <Marked text={r.sanitized ?? ""} marks={mapping.map((m) => m.token).concat("<redacted>")} cls="bg-accent/15 text-text" />
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="min-w-0 rounded-md border border-edge bg-panel">
          <div className="flex flex-wrap items-center gap-2 border-b border-edge px-3 py-2">
            <span className="text-[13px] font-semibold">Masked in this report</span>
            <span className="text-[12px] text-muted">{mapping.length}</span>
          </div>
          {canEdit && (
            <form className="flex flex-wrap items-center gap-2 border-b border-edge px-3 py-2.5"
                  onSubmit={async (e) => { e.preventDefault(); if (word.text.trim().length < 2) return;
                    if (await act("mask", () => api.tacWord(id, { text: word.text.trim(), kind: word.kind, action: "mask", scope: word.always ? "always" : "report" })))
                      setWord({ ...word, text: "" }); }}>
              <input className={cn(input, "w-56 flex-1")} placeholder="A name the rules missed" value={word.text}
                     onChange={(e) => setWord({ ...word, text: e.target.value })} dir="auto" />
              <select className={cn(input, "w-36")} value={word.kind} onChange={(e) => setWord({ ...word, kind: e.target.value })}>
                {["name", "customer", "tenant", "epg", "bd", "vrf", "host", "site", "user", "application", "vs", "pool"].map((k) => <option key={k} value={k}>{k}</option>)}
              </select>
              <label className="flex items-center gap-1.5 text-[12.5px] text-muted">
                <input type="checkbox" checked={word.always} onChange={(e) => setWord({ ...word, always: e.target.checked })} />In every report
              </label>
              <Button size="sm" type="submit" disabled={!!busy || word.text.trim().length < 2}><EyeOff size={13} />Mask</Button>
            </form>
          )}
          <div className="max-h-[420px] overflow-y-auto">
            <table className="w-full text-[13px]">
              <thead className="sticky top-0 bg-panel text-start text-[12px] text-muted">
                <tr><th className="px-3 py-1.5 text-start font-medium">Kind</th><th className="px-3 py-1.5 text-start font-medium">Placeholder</th>
                  <th className="px-3 py-1.5 text-start font-medium">Real (on-prem only)</th><th className="px-3 py-1.5 text-end font-medium">Times</th><th /></tr>
              </thead>
              <tbody>
                {mapping.map((m: TacMapping) => (
                  <tr key={m.token + m.real} className="border-t border-edge/70">
                    <td className="px-3 py-1.5 text-muted">{m.kind}</td>
                    <td className="px-3 py-1.5 font-mono text-[12.5px] text-accent">{m.token}</td>
                    <td className="wrap-break-word px-3 py-1.5 font-mono text-[12.5px]" dir="auto">{m.real}</td>
                    <td className="px-3 py-1.5 text-end tabular-nums text-muted">{m.count}</td>
                    <td className="px-3 py-1.5 text-end">
                      {canEdit && (
                        <button type="button" className="text-[12px] text-muted hover:text-text" title="Not sensitive: leave it as it is in this report"
                                onClick={() => act("keep", () => api.tacWord(id, { text: m.real, action: "keep" }))}>Keep</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {(r.extra_keep?.length ?? 0) > 0 && (
              <p className="border-t border-edge px-3 py-2 text-[12px] text-muted">
                Kept in this report: {r.extra_keep!.map((k) => (
                  <button key={k} type="button" className="me-2 font-mono hover:text-text" title="Mask it again"
                          onClick={() => canEdit && act("mask", () => api.tacWord(id, { text: k, action: "mask" }))}>{k}</button>
                ))}
                {admin && " (admins can keep a word for every report in Masking rules)"}
              </p>
            )}
          </div>
        </div>

        <div className="min-w-0 space-y-2 rounded-md border border-edge bg-panel p-3">
          <div className="flex items-center gap-2">
            <Languages size={14} className="text-muted" />
            <span className="text-[13px] font-semibold">Read TAC&apos;s reply</span>
          </div>
          <p className="text-[12px] text-muted">Paste their answer to see it with the real names. Not stored.</p>
          <textarea value={reply} onChange={(e) => { setReply(e.target.value); setRevealed(null); }} rows={6}
                    className="w-full rounded-md border border-edge bg-bg p-2.5 font-mono text-[12.5px] outline-none focus:border-accent" />
          <Button size="sm" variant="outline" disabled={!reply.trim()}
                  onClick={async () => { try { const x = await api.revealTacReply(id, reply); setRevealed(x.text); } catch (e) { setErr(errText(e)); } }}>
            Show real names
          </Button>
          {revealed !== null && (
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md border border-edge bg-bg p-2.5 font-mono text-[12.5px] leading-relaxed" dir="auto">{revealed}</pre>
          )}
        </div>
      </div>
    </div>
  );
}

function Pane({ title, note, text, marks, cls }: { title: string; note: string; text: string; marks: string[]; cls: string }) {
  return (
    <div className="min-w-0 rounded-md border border-edge bg-panel">
      <div className="flex items-center gap-2 border-b border-edge px-3 py-2">
        <FileText size={13} className="text-muted" />
        <span className="text-[13px] font-semibold">{title}</span>
        <span className="text-[12px] text-muted">{note}</span>
      </div>
      <Marked text={text} marks={marks} cls={cls} />
    </div>
  );
}

/** The text with each of `marks` highlighted (case-insensitive, whole names), so the reviewer sees every change. */
function Marked({ text, marks, cls }: { text: string; marks: string[]; cls: string }) {
  const parts = useMemo(() => {
    const words = [...new Set(marks.filter((m) => m && m.length >= 2))].sort((a, b) => b.length - a.length);
    if (!words.length) return [text];
    const esc = words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    // same word rule as the server: ORION inside phys-ORION or ORION_BD counts, ORIONX doesn't
    return text.split(new RegExp(`(?<![\\p{L}\\p{N}])(${esc})(?![\\p{L}\\p{N}])`, "giu"));
  }, [text, marks]);
  return (
    <pre className="max-h-[560px] overflow-auto whitespace-pre-wrap wrap-break-word p-3 font-mono text-[12.5px] leading-relaxed text-text/90" dir="auto">
      {parts.map((p, i) => (i % 2 ? <mark key={i} className={cn("rounded-sm px-0.5", cls)}>{p}</mark> : p))}
    </pre>
  );
}

// ------------------------------------------------------------ rules -- //
function RulesDialog({ onClose }: { onClose: () => void }) {
  const [rules, setRules] = useState<TacRules | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [t, setT] = useState({ text: "", kind: "name", action: "mask" as "mask" | "keep" });
  const admin = useRole() === "admin";
  const canEdit = useCanEdit();
  const load = useCallback(() => api.tacRules().then(setRules).catch((e) => setErr(errText(e))), []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k); return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const add = async () => {
    setErr(null);
    try { await api.addTacTerm(t); setT({ ...t, text: "" }); await load(); } catch (e) { setErr(errText(e)); }
  };
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-6" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="w-full max-w-[760px] space-y-4 rounded-lg border border-edge-2 bg-panel p-5 shadow-xl">
        <div className="flex items-center">
          <h2 className="text-[15px] font-semibold">Masking rules</h2>
          <button type="button" onClick={onClose} className="ms-auto text-muted hover:text-text" aria-label="Close"><X size={16} /></button>
        </div>
        {!rules && !err && <p className="text-[13px] text-muted">Loading…</p>}
        {err && <p className="text-[13px] text-crit">{err}</p>}
        {rules && (
          <>
            <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-[13px] sm:grid-cols-3">
              {Object.entries(rules.mask).map(([k, on]) => (
                <span key={k} className={cn("flex items-center gap-1.5", on ? "text-text" : "text-muted line-through")}>
                  <span className={cn("h-1.5 w-1.5 rounded-full", on ? "bg-ok" : "bg-muted/50")} />{MASK_LABEL[k] ?? k}
                </span>
              ))}
            </div>
            <p className="text-[12.5px] leading-relaxed text-muted">
              IPv4 {rules.ip_mode === "subnet" ? "keeps its subnets (each real /24 becomes its own 198.18.x.0/24)" : "becomes IP-1, IP-2…"}.
              Names also come from the site glossary ({rules.sources.glossary ?? 0}), the private denylist ({rules.sources.denylist ?? 0}),
              the Sites page ({rules.sources.sites ?? 0}) and {rules.file ? <code className="text-text/80">{rules.file}</code> : "sanitize.yaml in the import folder (none yet)"}
              {rules.file ? ` (${rules.sources.file ?? 0} terms)` : ""}. Changes to these files apply on the next sanitize.
            </p>
            {rules.error && <p className="rounded-md border border-major/40 px-3 py-2 text-[12.5px] text-major">Rules file problem: {rules.error}. The built-in rules stay on.</p>}
            {rules.internal_domains.length > 0 && <p className="text-[12.5px] text-muted">Internal domains: {rules.internal_domains.join(", ")}</p>}
            <div className="space-y-2">
              <h3 className="text-[13px] font-semibold">The team&apos;s list</h3>
              {canEdit && (
                <div className="flex flex-wrap gap-2">
                  <input className={cn(input, "w-56 flex-1")} placeholder="A name or word" value={t.text} onChange={(e) => setT({ ...t, text: e.target.value })} dir="auto" />
                  <select className={cn(input, "w-32")} value={t.kind} onChange={(e) => setT({ ...t, kind: e.target.value })}>
                    {rules.kinds.filter((k) => !["secret", "ip", "ipv6", "mac", "email", "fqdn"].includes(k)).map((k) => <option key={k}>{k}</option>)}
                  </select>
                  <select className={cn(input, "w-40")} value={t.action} onChange={(e) => setT({ ...t, action: e.target.value as "mask" | "keep" })}>
                    <option value="mask">Always mask</option>{admin && <option value="keep">Never mask</option>}
                  </select>
                  <Button onClick={add} disabled={t.text.trim().length < 2}><Plus size={14} />Add</Button>
                </div>
              )}
              {rules.terms.length === 0 ? <p className="text-[13px] text-muted">Nothing added on this page yet.</p> : (
                <ul className="divide-y divide-edge rounded-md border border-edge text-[13px]">
                  {rules.terms.map((x) => (
                    <li key={x.id} className="flex items-center gap-3 px-3 py-1.5">
                      <span className="font-mono" dir="auto">{x.text}</span>
                      <span className="text-muted">{x.action === "mask" ? `mask as ${x.kind}` : "never mask"}</span>
                      <span className="ms-auto text-[12px] text-muted">{x.created_by} · <Ago iso={x.created_at} /></span>
                      {admin && (
                        <button type="button" className="text-[12px] text-muted hover:text-crit"
                                onClick={async () => { await api.removeTacTerm(x.id).catch((e) => setErr(errText(e))); await load(); }}>Remove</button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
