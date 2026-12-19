"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Check, ChevronRight, KeyRound, Plus, ShieldCheck, Trash2, Users, History } from "lucide-react";
import {
  api, getToken, type AccessOverview, type AccessRule, type AccessToken, type BrainStatus, type Role, type User,
} from "@/lib/api";
import { AppHeader } from "@/components/AppHeader";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Ago } from "@/components/ui/ago";

const ROLE_STYLE: Record<Role, string> = {
  admin: "border-accent/40 bg-accent/12 text-accent",
  engineer: "border-ok/35 bg-ok/10 text-ok",
  viewer: "border-edge-2 bg-panel-2 text-text/80",
};
const ROLE_LABEL: Record<Role, string> = { admin: "Admin", engineer: "Engineer", viewer: "Viewer" };

function RolePill({ role, className }: { role: string; className?: string }) {
  const r = (role in ROLE_LABEL ? role : "viewer") as Role;
  return <span className={cn("inline-flex shrink-0 rounded-full border px-2 py-px text-[11.5px] font-medium", ROLE_STYLE[r], className)}>{ROLE_LABEL[r]}</span>;
}

/** The API answers errors as {"detail": "..."}: show just the sentence. */
function errText(e: unknown) {
  const m = e instanceof Error ? e.message : String(e);
  try { const d = JSON.parse(m).detail; return typeof d === "string" ? d : m; } catch { return m; }
}

const ACTION_TEXT: Record<string, string> = {
  login: "signed in",
  "login.failed": "sign-in refused",
  "mcp_token.issued": "created a PC token",
  "access.rule.added": "added a group rule",
  "access.rule.removed": "removed a group rule",
  "access.token.revoked": "revoked a PC token",
};

export default function AccessPage() {
  const router = useRouter();
  const [data, setData] = useState<AccessOverview | null>(null);
  const [user, setUser] = useState<User | null>(null);
  const [status, setStatus] = useState<BrainStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try { setData(await api.access()); setErr(null); }
    catch (e) { setErr(errText(e)); }
  }, []);

  useEffect(() => {
    if (!getToken()) { router.replace("/login"); return; }
    api.me().then(setUser).catch(() => {});
    api.brain().then(setStatus).catch(() => {});
    void refresh();
  }, [refresh, router]);

  const admin = data?.me.role === "admin";

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <AppHeader page="access" user={user} status={status} />
      <main className="min-h-0 flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-[1600px] space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <Link href="/" className="text-muted transition-colors hover:text-text">Mission Control</Link>
            <ChevronRight size={13} className="text-muted" />
            <span>Access</span>
          </div>
          {err && <p className="rounded-md border border-crit/30 bg-crit/10 px-3 py-2 text-[13px] text-crit">{err}</p>}
          {!data && !err && <p className="text-[13px] text-muted">Loading…</p>}
          {data && (
            admin ? (
              <div className="grid gap-4 min-[1360px]:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
                <div className="min-w-0 space-y-4">
                  <YourAccess data={data} onChange={refresh} />
                  <Levels data={data} />
                  <Rules data={data} admin onChange={refresh} />
                </div>
                <div className="min-w-0 space-y-4">
                  <People data={data} />
                  <Tokens title="PC tokens" tokens={data.tokens ?? []} showUser onChange={refresh} />
                  <Activity data={data} />
                </div>
              </div>
            ) : (
              <div className="max-w-[1000px] space-y-4">
                <YourAccess data={data} onChange={refresh} />
                <Levels data={data} />
                <Rules data={data} admin={false} onChange={refresh} />
              </div>
            )
          )}
        </div>
      </main>
    </div>
  );
}

function YourAccess({ data, onChange }: { data: AccessOverview; onChange: () => void }) {
  const d = data.directory;
  return (
    <Card>
      <CardHeader><CardTitle className="flex items-center gap-2"><ShieldCheck size={15} className="text-muted" />Your access</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <span className="text-[15px] font-semibold">{data.me.display_name}</span>
          <RolePill role={data.me.role} />
          <span className="text-[12.5px] text-muted">{data.me.username}</span>
        </div>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[13px]">
          <dt className="text-muted">Granted by</dt>
          <dd className="wrap-break-word">{data.me.groups?.length ? data.me.groups.join(" · ") : "—"}</dd>
          <dt className="text-muted">Directory</dt>
          <dd className="wrap-break-word">{d.mode === "demo" ? "Demo sign-in (no directory)" : `Active Directory on ${d.host} · ${d.base_dn}`}</dd>
          <dt className="text-muted">Session</dt>
          <dd>{d.session_hours} hours. A level change applies at the next sign-in.</dd>
        </dl>
        {data.my_tokens.length > 0 && <Tokens title="Your PC tokens" tokens={data.my_tokens} onChange={onChange} flat />}
      </CardContent>
    </Card>
  );
}

function Levels({ data }: { data: AccessOverview }) {
  return (
    <Card>
      <CardHeader><CardTitle>Access levels</CardTitle></CardHeader>
      <CardContent className="grid gap-3 min-[900px]:grid-cols-3">
        {data.levels.map((l) => {
          const mine = l.role === data.me.role;
          return (
            <div key={l.role} className={cn("rounded-md border p-3", mine ? "border-accent/45 bg-accent/5" : "border-edge bg-panel-2")}>
              <div className="flex items-center gap-2">
                <RolePill role={l.role} />
                {mine && <span className="text-[11.5px] text-accent">your level</span>}
              </div>
              <p className="mt-2 text-[13px] text-text/90">{l.summary}</p>
              <ul className="mt-2 space-y-1">
                {l.can.map((c) => (
                  <li key={c} className="flex gap-1.5 text-[12.5px] leading-snug text-text/75">
                    <Check size={13} className="mt-0.5 shrink-0 text-muted" /><span>{c}</span>
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}

function Rules({ data, admin, onChange }: { data: AccessOverview; admin: boolean; onChange: () => void }) {
  const [group, setGroup] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!group.trim()) return;
    setBusy(true); setErr(null);
    try { await api.addAccessRule(group.trim(), role, note.trim()); setGroup(""); setNote(""); onChange(); }
    catch (x) { setErr(errText(x)); }
    finally { setBusy(false); }
  };
  const remove = async (r: AccessRule) => {
    if (r.id == null) return;
    try { await api.removeAccessRule(r.id); onChange(); } catch (x) { setErr(errText(x)); }
  };

  return (
    <Card>
      <CardHeader className="flex-col items-start justify-center gap-0.5 py-3">
        <CardTitle className="flex items-center gap-2"><Users size={15} className="text-muted" />AD group rules</CardTitle>
        <p className="text-[12.5px] text-muted">Members of a group get its level, including nested groups. The highest level wins, and anyone in none of them can&apos;t sign in.</p>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="overflow-hidden rounded-md border border-edge">
          <table className="w-full text-[13px]">
            <thead className="bg-panel-2 text-left text-[11.5px] text-muted">
              <tr><th className="px-3 py-2 font-medium">Group</th><th className="px-3 py-2 font-medium">Level</th><th className="px-3 py-2 font-medium">Set in</th><th className="w-10" /></tr>
            </thead>
            <tbody>
              {data.rules.map((r) => (
                <tr key={`${r.source}:${r.group}`} className="border-t border-edge align-top">
                  <td className="px-3 py-2"><span className="wrap-break-word font-mono text-[12px]">{r.group}</span>
                    {r.note && <p className="mt-0.5 text-[12px] text-muted">{r.note}</p>}</td>
                  <td className="px-3 py-2"><RolePill role={r.role} /></td>
                  <td className="px-3 py-2 text-[12.5px] text-muted">
                    {r.source === "config" ? "Install config (.env)" : <>This page, by {r.created_by}{r.created_at ? <> · <Ago iso={r.created_at} /></> : ""}</>}
                  </td>
                  <td className="px-2 py-1.5 text-right">
                    {admin && r.source === "page" && (
                      <Button size="sm" variant="ghost" title="Remove this rule" onClick={() => remove(r)}><Trash2 size={13} /></Button>
                    )}
                  </td>
                </tr>
              ))}
              {data.rules.length === 0 && <tr><td colSpan={4} className="px-3 py-4 text-center text-muted">No group rules.</td></tr>}
            </tbody>
          </table>
        </div>
        {admin ? (
          <form onSubmit={add} className="space-y-2 rounded-md border border-edge bg-panel-2 p-3">
            <p className="text-[12.5px] font-medium">Add a group rule</p>
            <div className="flex flex-wrap gap-2">
              <input value={group} onChange={(e) => setGroup(e.target.value)} placeholder="AD group name or full DN"
                     className="h-9 min-w-56 flex-[2] rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent" />
              <select value={role} onChange={(e) => setRole(e.target.value as Role)}
                      className="h-9 rounded-md border border-edge bg-bg px-2 text-[13px] outline-none focus:border-accent">
                {data.levels.map((l) => <option key={l.role} value={l.role}>{l.label}</option>)}
              </select>
              <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)"
                     className="h-9 min-w-40 flex-1 rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent" />
              <Button type="submit" disabled={busy || !group.trim()}><Plus size={14} />Add</Button>
            </div>
            <p className="text-[12px] text-muted">Rules from the install config can only be changed in .env, so a change here can&apos;t lock admins out. Every change is recorded.</p>
            {err && <p className="text-[12.5px] text-crit">{err}</p>}
          </form>
        ) : (
          <p className="text-[12.5px] text-muted">Only admins can change group rules and see who signed in, PC tokens and access activity.</p>
        )}
      </CardContent>
    </Card>
  );
}

function People({ data }: { data: AccessOverview }) {
  const users = data.users ?? [];
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2"><Users size={15} className="text-muted" />People who signed in</CardTitle>
        <span className="text-[12.5px] text-muted">{users.length}</span>
      </CardHeader>
      <CardContent>
        <div className="overflow-hidden rounded-md border border-edge">
          <table className="w-full text-[13px]">
            <thead className="bg-panel-2 text-left text-[11.5px] text-muted">
              <tr><th className="px-3 py-2 font-medium">Person</th><th className="px-3 py-2 font-medium">Level</th><th className="px-3 py-2 font-medium">Through</th><th className="px-3 py-2 font-medium">Last sign-in</th></tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.username} className="border-t border-edge align-top">
                  <td className="px-3 py-2"><p>{u.display_name}</p><p className="text-[12px] text-muted">{u.username}</p></td>
                  <td className="px-3 py-2"><RolePill role={u.role} /></td>
                  <td className="px-3 py-2 text-[12.5px] text-text/80"><span className="wrap-break-word">{u.groups.join(" · ") || "—"}</span></td>
                  <td className="whitespace-nowrap px-3 py-2 text-[12.5px] text-muted">{u.last_login ? <Ago iso={u.last_login} /> : "—"}<p>{u.logins} sign-in{u.logins === 1 ? "" : "s"}</p></td>
                </tr>
              ))}
              {users.length === 0 && <tr><td colSpan={4} className="px-3 py-4 text-center text-muted">Nobody has signed in yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  );
}

const STATE_STYLE: Record<AccessToken["state"], string> = { active: "text-ok", expired: "text-muted", revoked: "text-crit" };

function Tokens({ title, tokens, showUser = false, flat = false, onChange }: {
  title: string; tokens: AccessToken[]; showUser?: boolean; flat?: boolean; onChange: () => void;
}) {
  const [err, setErr] = useState<string | null>(null);
  const revoke = async (t: AccessToken) => {
    try { await api.revokeToken(t.id); onChange(); } catch (x) { setErr(errText(x)); }
  };
  const body = (
    <>
      <div className="overflow-hidden rounded-md border border-edge">
        <table className="w-full text-[13px]">
          <thead className="bg-panel-2 text-left text-[11.5px] text-muted">
            <tr>
              {showUser && <th className="px-3 py-2 font-medium">Person</th>}
              <th className="px-3 py-2 font-medium">Token</th><th className="px-3 py-2 font-medium">Last used</th>
              <th className="px-3 py-2 font-medium">State</th><th className="w-24" />
            </tr>
          </thead>
          <tbody>
            {tokens.map((t) => (
              <tr key={t.id} className="border-t border-edge align-top">
                {showUser && <td className="px-3 py-2">{t.username}<p className="text-[12px] text-muted">{t.role}</p></td>}
                <td className="px-3 py-2"><span className="font-mono text-[12px]">{t.ref}</span>
                  <p className="text-[12px] text-muted">issued <Ago iso={t.issued_at} /></p></td>
                <td className="px-3 py-2 text-[12.5px] text-muted">{t.last_used_at ? <Ago iso={t.last_used_at} /> : "never"}</td>
                <td className={cn("px-3 py-2 text-[12.5px]", STATE_STYLE[t.state])}>
                  {t.state === "revoked" ? `revoked by ${t.revoked_by}` : t.state === "expired" ? "expired" : `active, expires ${new Date(t.expires_at).toLocaleDateString()}`}
                </td>
                <td className="px-2 py-1.5 text-right">
                  {t.state === "active" && <Button size="sm" variant="outline" onClick={() => revoke(t)}>Revoke</Button>}
                </td>
              </tr>
            ))}
            {tokens.length === 0 && <tr><td colSpan={showUser ? 5 : 4} className="px-3 py-4 text-center text-muted">No PC tokens issued.</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-[12px] text-muted">A revoked token stops working at once. PC tokens give read-only access through Claude Code or Desktop.</p>
      {err && <p className="mt-1 text-[12.5px] text-crit">{err}</p>}
    </>
  );
  if (flat) return <div><p className="mb-2 flex items-center gap-1.5 text-[12.5px] font-medium"><KeyRound size={13} className="text-muted" />{title}</p>{body}</div>;
  return (
    <Card>
      <CardHeader><CardTitle className="flex items-center gap-2"><KeyRound size={15} className="text-muted" />{title}</CardTitle></CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  );
}

function Activity({ data }: { data: AccessOverview }) {
  const events = data.events ?? [];
  return (
    <Card>
      <CardHeader><CardTitle className="flex items-center gap-2"><History size={15} className="text-muted" />Recent access activity</CardTitle></CardHeader>
      <CardContent>
        <ul className="divide-y divide-edge rounded-md border border-edge">
          {events.map((e, i) => (
            <li key={i} className="flex gap-3 px-3 py-2 text-[13px]">
              <span className="w-20 shrink-0 text-[12px] text-muted" title={e.at}><Ago iso={e.at} /></span>
              <span className={cn("min-w-0 flex-1 wrap-break-word", e.action === "login.failed" && "text-crit")}>
                <span className="font-medium">{e.actor}</span> {ACTION_TEXT[e.action] ?? e.action}
                {e.detail.group && <> <span className="font-mono text-[12px]">{e.detail.group}</span></>}
                {e.detail.role && <> → {ROLE_LABEL[e.detail.role as Role] ?? e.detail.role}</>}
                {e.action === "access.token.revoked" && e.target && <> of {e.target}</>}
                {e.detail.reason && <span className="text-muted"> ({e.detail.reason})</span>}
              </span>
            </li>
          ))}
          {events.length === 0 && <li className="px-3 py-4 text-center text-[13px] text-muted">No access activity yet.</li>}
        </ul>
      </CardContent>
    </Card>
  );
}
