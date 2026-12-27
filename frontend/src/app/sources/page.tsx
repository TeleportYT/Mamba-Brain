"use client";
import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ChevronRight, CircleAlert, Pencil, Plus, RefreshCw, ShieldCheck } from "lucide-react";
import { api, getToken, type BrainStatus, type SourceKind, type SourceRow, type SourcesOverview, type User } from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { errText, KIND, plural } from "@/components/sources/common";
import { CheckResult, SourceDialog } from "@/components/sources/SourceDialog";
import { LearnedTree } from "@/components/sources/LearnedTree";
import { ReviewQueue } from "@/components/sources/ReviewQueue";
import { ClaudeImport } from "@/components/sources/ClaudeImport";
import { Ago } from "@/components/ui/ago";

type Tab = "sources" | "pending" | "approved" | "rejected" | "claude";

export default function Page() {
  return <Suspense><SourcesPage /></Suspense>;
}

function SourcesPage() {
  const router = useRouter();
  const params = useSearchParams();
  const [data, setData] = useState<SourcesOverview | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>((params.get("tab") as Tab) || "sources");
  const [editing, setEditing] = useState<{ kind: SourceKind; source: SourceRow | null } | null>(null);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try { setData(await api.sources()); setErr(null); } catch (e) { setErr(errText(e)); }
    api.brain().then(setStatus).catch(() => {});
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    void refresh();
  }, [refresh, router]);

  const pick = (t: Tab) => { setTab(t); router.replace(t === "sources" ? "/sources" : `/sources?tab=${t}`, { scroll: false }); };
  const sync = async () => {
    setSyncMsg(null);
    try { const r = await api.syncSources(); setSyncMsg(`Sync started (${r.runs_in === "worker" ? "on the worker" : "here"}). New material shows up in a few minutes.`); }
    catch (e) { setSyncMsg(errText(e)); }
  };

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="sources" user={user} status={status} />
      <main className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[1600px] space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
            <ChevronRight size={13} className="text-muted" />
            <span>Sources</span>
          </div>
          {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[13px] text-crit">{err}</p>}
          {!data && !err && <p className="text-[13px] text-muted">Loading…</p>}
          {data && (
            <>
              <p className="max-w-[1000px] text-[13px] leading-relaxed text-text/80">
                Where The Watcher learns from: shares, folders on this server and Confluence. Choose exactly which folders or
                spaces are read. With approval on, new and changed material waits below until someone approves it.
                Everything is read-only.{!data.can_edit && " Only admins can change sources."}
              </p>
              <div className="flex flex-wrap items-center gap-1 border-b border-edge">
                <TabBtn on={tab === "sources"} onClick={() => pick("sources")}>Sources</TabBtn>
                {data.can_review && <>
                  <TabBtn on={tab === "pending"} onClick={() => pick("pending")}>
                    Waiting for approval{data.waiting ? <span className="ms-1.5 rounded-full bg-accent/15 px-1.5 text-[11.5px] text-accent">{data.waiting.toLocaleString()}</span> : null}
                  </TabBtn>
                  <TabBtn on={tab === "approved"} onClick={() => pick("approved")}>Approved</TabBtn>
                  <TabBtn on={tab === "rejected"} onClick={() => pick("rejected")}>Turned down</TabBtn>
                  <TabBtn on={tab === "claude"} onClick={() => pick("claude")}>Import from Claude Code</TabBtn>
                </>}
              </div>
              {tab === "sources" ? (
                <SourcesList data={data} onEdit={(kind, source) => setEditing({ kind, source })} onSync={sync} syncMsg={syncMsg}
                             onReview={() => pick("pending")} onChanged={refresh} />
              ) : tab === "claude" ? (
                <ClaudeImport canDecide={data.can_edit} onChanged={refresh} />
              ) : (
                <ReviewQueue status={tab} sources={data.sources} canDecide={data.can_edit} onChanged={refresh} />
              )}
            </>
          )}
        </div>
      </main>
      {editing && data && (
        <SourceDialog kind={editing.kind} source={editing.source} overview={data}
                      onClose={() => setEditing(null)} onSaved={() => { void refresh(); }} />
      )}
    </div>
  );
}

function TabBtn({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button type="button" onClick={onClick}
            className={cn("-mb-px flex items-center border-b-2 px-3 py-2 text-[13px] transition-colors",
              on ? "border-accent text-text" : "border-transparent text-muted hover:text-text")}>
      {children}
    </button>
  );
}

function SourcesList({ data, onEdit, onSync, syncMsg, onReview, onChanged }: {
  data: SourcesOverview; onEdit: (k: SourceKind, s: SourceRow | null) => void; onSync: () => void; syncMsg: string | null; onReview: () => void; onChanged: () => void;
}) {
  const admin = data.can_edit;
  const [open, setOpen] = useState<number | null>(null);
  return (
    <div className="space-y-4">
      {data.waiting > 0 && data.can_review && (
        <button type="button" onClick={onReview}
                className="flex w-full items-center gap-2 rounded-md border border-accent/40 bg-accent/5 px-3 py-2 text-left text-[13px] hover:bg-accent/10">
          <ShieldCheck size={15} className="text-accent" />
          <span><b className="font-medium">{plural(data.waiting, "item")}</b> waiting for approval before The Watcher learns {data.waiting === 1 ? "it" : "them"}.</span>
          <ChevronRight size={14} className="ms-auto text-muted" />
        </button>
      )}
      <Card>
        <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 py-3">
          <div className="min-w-0">
            <CardTitle>What The Watcher reads
              <span className="ms-2 text-[12.5px] font-normal text-muted">{data.sources.filter((s) => s.enabled).length} in use</span></CardTitle>
            <p className="mt-0.5 text-[12.5px] text-muted">
              {data.sync?.last_run ? <>Last sync <Ago iso={data.sync.last_run} />: {data.sync.last_status || "ok"}</> : "Not synced yet."}
            </p>
          </div>
          {admin && (
            <div className="flex flex-wrap gap-1.5">
              <Button size="sm" variant="outline" onClick={onSync}><RefreshCw size={13} />Sync now</Button>
              {(Object.keys(KIND) as SourceKind[]).map((k) => (
                <Button key={k} size="sm" variant={k === "smb" ? "default" : "soft"} onClick={() => onEdit(k, null)}><Plus size={14} />{KIND[k].add}</Button>
              ))}
            </div>
          )}
        </CardHeader>
        <CardContent className="space-y-2">
          {syncMsg && <p className="text-[12.5px] text-text/80">{syncMsg}</p>}
          <div className="overflow-hidden rounded-md border border-edge">
            <table className="w-full text-[13px]">
              <thead className="bg-panel-2 text-left text-[11.5px] text-muted">
                <tr>
                  <th className="px-3 py-2 font-medium">Name</th><th className="px-3 py-2 font-medium">Where</th>
                  <th className="px-3 py-2 font-medium">Reads</th><th className="px-3 py-2 font-medium">Approval</th>
                  <th className="px-3 py-2 font-medium">Learned</th>
                  {admin && <th className="px-3 py-2 font-medium">Login</th>}
                  <th className="w-36" />
                </tr>
              </thead>
              <tbody>
                {data.sources.map((s) => (
                  <SourceRowView key={s.id} s={s} admin={admin} open={open === s.id} onToggle={() => setOpen(open === s.id ? null : s.id)}
                                 onEdit={() => onEdit(s.kind, s)} onChanged={onChanged} />
                ))}
                {data.sources.length === 0 && (
                  <tr><td colSpan={admin ? 7 : 6} className="px-3 py-4 text-center text-muted">No sources yet.{admin ? " Add a share, a folder or Confluence." : ""}</td></tr>
                )}
                <tr className="border-t border-edge text-text/70">
                  <td className="px-3 py-2">Vendor knowledge pack</td>
                  <td className="px-3 py-2 font-mono text-[12px]">{data.pack.present ? data.pack.path : "not installed"}</td>
                  <td className="px-3 py-2 text-[12.5px]">Shipped with the release</td>
                  <td className="px-3 py-2 text-[12.5px] text-muted">Reviewed before release</td>
                  <td colSpan={admin ? 3 : 2} />
                </tr>
              </tbody>
            </table>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function Reads({ s }: { s: SourceRow }) {
  if (s.kind === "confluence") {
    return s.include.length ? <Chips items={s.include} mono /> : <span className="text-[12.5px]">Every space it can see</span>;
  }
  return (
    <div className="space-y-1">
      {s.include.length ? <Chips items={s.include} /> : <span className="text-[12.5px]">Everything</span>}
      {s.exclude.length > 0 && <p className="text-[12px] text-muted wrap-break-word">except {s.exclude.slice(0, 6).join(", ")}{s.exclude.length > 6 && ` and ${s.exclude.length - 6} more`}</p>}
    </div>
  );
}

function Chips({ items, mono = false }: { items: string[]; mono?: boolean }) {
  return (
    <div className="flex flex-wrap gap-1">
      {items.map((x) => <span key={x} className={cn("rounded border border-edge-2 bg-panel-2 px-1.5 py-px text-[12px] wrap-break-word", mono && "font-mono")}>{x}</span>)}
    </div>
  );
}

function SourceRowView({ s, admin, open, onToggle, onEdit, onChanged }: { s: SourceRow; admin: boolean; open: boolean; onToggle: () => void; onEdit: () => void; onChanged: () => void }) {
  const K = KIND[s.kind];
  const c = s.counts;
  const login = s.credentials;
  return (
    <>
      <tr className={cn("border-t border-edge align-top", !s.enabled && "text-text/55")}>
        <td className="px-3 py-2">
          <span className="flex items-center gap-1.5 font-medium"><K.icon size={14} className="shrink-0 text-muted" />{s.name}</span>
          <span className="text-[12px] text-muted">{K.label}{!s.enabled && " · off"}{s.source === "env" && " · from .env"}</span>
          {s.note && <p className="mt-0.5 text-[12px] text-muted">{s.note}</p>}
        </td>
        <td className="px-3 py-2"><span className="break-all font-mono text-[12px]">{s.where}</span></td>
        <td className="px-3 py-2"><Reads s={s} /></td>
        <td className="px-3 py-2 text-[12.5px]">
          {s.review ? <span className="flex items-center gap-1 text-text/85"><ShieldCheck size={13} className="text-accent" />Approve first</span>
            : <span className="text-muted">Learns directly</span>}
          {!!c.waiting && <span className="block text-accent">{plural(c.waiting, "item")} waiting</span>}
        </td>
        <td className="px-3 py-2 text-[12.5px]">
          <button type="button" onClick={onToggle} className="text-left hover:underline">
            {plural(c.documents ?? 0, s.kind === "confluence" ? "page" : "document")}
          </button>
          {admin && !!c.documents && !open && (
            <button type="button" onClick={onToggle} className="block text-left text-[12px] text-accent hover:underline">Choose what to forget</button>
          )}
          {!!c.failed && <span className="block text-major">{c.failed} could not be read</span>}
          {s.last_check && s.last_check.status !== "ok" && (
            <span className="flex items-center gap-1 text-major"><CircleAlert size={12} />last check: {s.last_check.status === "fail" ? "failed" : "warning"}</span>
          )}
        </td>
        {admin && (
          <td className="px-3 py-2 text-[12.5px]">
            {!login?.needed ? <span className="text-muted">Not needed</span>
              : login.set ? <span>{login.from === "page" ? "Set here" : "Older OpenBao entry"}{login.username ? <span className="text-muted"> · {login.username}</span> : null}</span>
              : <span className="text-crit">Not set</span>}
          </td>
        )}
        <td className="whitespace-nowrap px-2 py-1.5 text-right">
          <div className="flex justify-end gap-1.5">
            <Button size="sm" variant="ghost" onClick={onToggle}>{open ? "Hide" : "Details"}</Button>
            {admin && <Button size="sm" variant="outline" onClick={onEdit}><Pencil size={13} />Edit</Button>}
          </div>
        </td>
      </tr>
      {open && (
        <tr className="border-t border-edge bg-panel-2/50">
          <td colSpan={admin ? 7 : 6} className="px-3 py-3"><Details s={s} admin={admin} onChanged={onChanged} /></td>
        </tr>
      )}
    </>
  );
}

function Details({ s, admin, onChanged }: { s: SourceRow; admin: boolean; onChanged: () => void }) {
  return (
    <div className="grid gap-4 min-[1100px]:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <LearnedTree s={s} admin={admin} onChanged={onChanged} />
      <div className="space-y-2">
        <p className="text-[12.5px] font-semibold">Last check</p>
        {s.last_check ? <CheckResult c={s.last_check} kind={s.kind} /> : <p className="text-[12.5px] text-muted">Not checked since the last change. Admins: Edit, then “Check what it would read”.</p>}
      </div>
    </div>
  );
}
