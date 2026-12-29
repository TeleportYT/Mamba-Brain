"use client";
import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ChevronRight, Plus } from "lucide-react";
import { api, getToken, subscribeLive, type BrainStatus, type CaseRow, type User } from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { CaseView } from "@/components/cases/CaseView";
import { errText, input, plural } from "@/components/sources/common";
import { Ago } from "@/components/ui/ago";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { useCanEdit } from "@/lib/role";
import { cn } from "@/lib/utils";

export default function Page() {
  return <Suspense><Investigations /></Suspense>;
}

function Investigations() {
  const router = useRouter();
  const id = Number(useSearchParams().get("id")) || null;
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [rows, setRows] = useState<CaseRow[] | null>(null);
  const [counts, setCounts] = useState({ open: 0, closed: 0 });
  const [show, setShow] = useState<"open" | "closed">("open");
  const [mine, setMine] = useState(false);
  const [q, setQ] = useState("");
  const [asked, setAsked] = useState("");
  const [err, setErr] = useState("");
  const [making, setMaking] = useState(false);
  const [stamp, setStamp] = useState(0);
  const [live, setLive] = useState<{ id: number; n: number }>({ id: 0, n: 0 });
  const canEdit = useCanEdit();

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    api.brain().then(setStatus).catch(() => {});
    return subscribeLive((e) => {
      if (e.kind !== "case.updated") return;
      setStamp((n) => n + 1);
      setLive((l) => ({ id: Number(e.data.id ?? 0), n: l.n + 1 }));
    });
  }, [router]);

  useEffect(() => { const t = setTimeout(() => setAsked(q.trim()), 300); return () => clearTimeout(t); }, [q]);
  useEffect(() => {
    if (!getToken()) return;
    let on = true;
    // a search looks through closed ones too: the old case is often the one you want
    api.cases({ status: asked ? "all" : show, mine, q: asked })
      .then((r) => { if (on) { setRows(r.cases); setCounts(r.counts); setErr(""); } })
      .catch((e) => { if (on) setErr(errText(e)); });
    return () => { on = false; };
  }, [show, mine, asked, stamp]);

  const open = useCallback((n: number | null) => router.replace(n ? `/investigations?id=${n}` : "/investigations", { scroll: false }), [router]);
  const changed = useCallback(() => setStamp((n) => n + 1), []);

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="cases" user={user} status={status} />
      <main className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-4 lg:overflow-hidden">
        <div className="flex shrink-0 flex-wrap items-center gap-2 text-[13px]">
          <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
          <ChevronRight size={13} className="text-muted" />
          <span>Investigations</span>
          {!canEdit && <span className="ms-auto text-muted">Viewer access: you can read these, not change them.</span>}
        </div>
        <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-[270px_minmax(0,1fr)]">
          <aside className="flex min-h-0 flex-col gap-3">
            {canEdit && <Button className="shrink-0" onClick={() => setMaking(true)}><Plus size={14} />New investigation</Button>}
            <input className={cn(input, "shrink-0")} value={q} onChange={(e) => setQ(e.target.value)} dir="auto"
                   placeholder="Search all investigations" aria-label="Search all investigations" />
            <div className="flex shrink-0 flex-wrap items-center gap-1.5 text-[12.5px]">
              {(["open", "closed"] as const).map((s) => (
                <button key={s} type="button" aria-pressed={!asked && show === s} disabled={!!asked} onClick={() => setShow(s)}
                        className={cn("rounded-md border px-2.5 py-1 transition-colors disabled:opacity-50",
                          !asked && show === s ? "border-edge-2 bg-panel-2 text-text" : "border-transparent text-muted hover:text-text")}>
                  {s === "open" ? "Open" : "Closed"} {counts[s]}
                </button>
              ))}
              <label className="ms-auto flex items-center gap-1.5 text-muted">
                <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />Mine
              </label>
            </div>
            {err && <p className="text-[13px] text-crit">{err}</p>}
            {!rows && !err && <p className="text-[13px] text-muted">Loading…</p>}
            {rows?.length === 0 && (
              <p className="text-[13px] text-muted">
                {asked ? "Nothing matches." : mine ? "None of these are yours." : show === "open" ? "No open investigations." : "None closed yet."}
              </p>
            )}
            <ul className="min-h-0 space-y-1.5 lg:overflow-y-auto">
              {rows?.map((c) => (
                <li key={c.id}>
                  <button type="button" onClick={() => open(c.id)} aria-current={id === c.id}
                          className={cn("block w-full rounded-md border px-3 py-2 text-start transition-colors",
                            id === c.id ? "border-accent/60 bg-panel-2" : "border-edge bg-panel hover:border-edge-2")}>
                    <span className="block text-[13px] leading-snug text-text wrap-anywhere" dir="auto">{c.title}</span>
                    <span className="mt-1 flex flex-wrap gap-x-2 text-[12px] text-muted">
                      <span>#{c.id}</span><span>{c.owner}</span><Ago iso={c.updated_at} />
                      {c.files > 0 && <span>{plural(c.files, "file")}</span>}
                      {asked && c.status === "closed" && <span>Closed</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </aside>
          {id
            ? <CaseView key={id} id={id} me={user?.username ?? ""} live={live.id === id ? live.n : 0} onChanged={changed} onGone={() => { open(null); changed(); }} />
            : (
              <section className="flex min-h-[240px] items-center justify-center rounded-lg border border-edge bg-panel p-6">
                <p className="max-w-[460px] text-center text-[13.5px] leading-relaxed text-muted">
                  An investigation keeps one problem together: the questions and answers, the files, the evidence and what it
                  turned out to be. Everyone who can sign in can read it{canEdit
                    ? ", and any engineer can carry on where you stopped. Start one here, or save a chat from Mission Control." : "."}
                </p>
              </section>
            )}
        </div>
      </main>
      {making && <NewCase onClose={() => setMaking(false)} onMade={(n) => { setMaking(false); setShow("open"); changed(); open(n); }} />}
    </div>
  );
}

function NewCase({ onClose, onMade }: { onClose: () => void; onMade: (id: number) => void }) {
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  async function make(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setErr("");
    try { onMade((await api.createCase({ title, summary })).id); } catch (x) { setErr(errText(x)); setBusy(false); }
  }
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent title="New investigation">
        <form onSubmit={make} className="space-y-3">
          <label className="block space-y-1">
            <span className="text-[12.5px] font-medium">What is the problem?</span>
            <input autoFocus className={input} value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} dir="auto" />
          </label>
          <label className="block space-y-1">
            <span className="text-[12.5px] font-medium">What is known so far <span className="font-normal text-muted">(optional)</span></span>
            <textarea rows={4} value={summary} maxLength={4000} onChange={(e) => setSummary(e.target.value)} dir="auto"
                      className="w-full rounded-md border border-edge bg-bg p-3 text-[13px] leading-relaxed outline-none focus:border-accent" />
            <span className="block text-[12px] text-muted">The Watcher reads this with every question asked in the investigation.</span>
          </label>
          {err && <p className="text-[13px] text-crit">{err}</p>}
          <Button type="submit" disabled={busy || !title.trim()}>Start</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
