"use client";
import { useState } from "react";
import { Loader2, Plus, Search, User as UserIcon, Users, X } from "lucide-react";
import { api, type AccessKind, type AccessOverview, type DirectoryHit, type Role } from "@/lib/api";
import { errText } from "@/components/sources/common";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const FIELD = "h-9 rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent";

export function KindIcon({ kind }: { kind: AccessKind }) {
  const Icon = kind === "user" ? UserIcon : Users;
  return <span title={kind === "user" ? "Person" : "Group"} className="mt-0.5 shrink-0 text-muted"><Icon size={14} aria-label={kind === "user" ? "Person" : "Group"} /></span>;
}

/** Find a group or a person in AD (or type the name), pick a level, add. */
export function AddPermission({ data, onAdded }: { data: AccessOverview; onAdded: () => void }) {
  const finder = data.directory.finder ?? "off";
  const [typing, setTyping] = useState(finder === "off");
  const [picked, setPicked] = useState<DirectoryHit | null>(null);
  const [typedKind, setTypedKind] = useState<AccessKind>("group");
  const [typed, setTyped] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const ready = typing ? typed.trim() !== "" : picked !== null;
  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    setBusy(true); setErr(null);
    try {
      await api.addAccessRule(typing || !picked
        ? { kind: typedKind, group: typed.trim(), role, note: note.trim() }
        : { kind: picked.kind, group: picked.kind === "user" ? picked.account : picked.dn, label: picked.name,
            object_id: picked.object_id, role, note: note.trim() });
      setPicked(null); setTyped(""); setNote("");
      onAdded();
    } catch (x) { setErr(errText(x)); }
    finally { setBusy(false); }
  };

  return (
    <div className="space-y-3 rounded-md border border-edge bg-panel-2 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[12.5px] font-medium">Give access to a group or a person</p>
        {finder !== "off" && (
          <button type="button" className="text-[12.5px] text-accent hover:underline"
                  onClick={() => { setTyping(!typing); setPicked(null); setErr(null); }}>
            {typing ? "Find in the directory" : "Type the exact name instead"}
          </button>
        )}
      </div>

      {!typing && !picked && <Finder ownPassword={finder === "password"} rules={data.rules} onPick={(h) => { setPicked(h); setErr(null); }} />}

      <form onSubmit={add} className="space-y-3">
        {typing && (
          <div className="flex flex-wrap gap-2">
            <select aria-label="Group or person" value={typedKind} onChange={(e) => setTypedKind(e.target.value as AccessKind)} className={cn(FIELD, "px-2")}>
              <option value="group">Group</option>
              <option value="user">Person</option>
            </select>
            <input aria-label="Name" dir="auto" value={typed} onChange={(e) => setTyped(e.target.value)} className={cn(FIELD, "min-w-56 flex-1")}
                   placeholder={typedKind === "user" ? "Sign-in name, like dana" : "AD group name or full DN"} />
          </div>
        )}
        {!typing && picked && (
          <div className="flex items-start gap-2 rounded-md border border-accent/45 bg-accent/5 px-3 py-2">
            <HitText hit={picked} />
            <Button type="button" size="sm" variant="ghost" title="Choose another" onClick={() => setPicked(null)}><X size={13} /></Button>
          </div>
        )}
        {(typing || picked) && (
          <div className="flex flex-wrap gap-2">
            <select aria-label="Level" value={role} onChange={(e) => setRole(e.target.value as Role)} className={cn(FIELD, "px-2")}>
              {data.levels.map((l) => <option key={l.role} value={l.role}>{l.label}</option>)}
            </select>
            <input aria-label="Note" dir="auto" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)"
                   className={cn(FIELD, "min-w-40 flex-1")} />
            <Button type="submit" disabled={busy || !ready}><Plus size={14} />Add</Button>
          </div>
        )}
        {err && <p className="text-[12.5px] text-crit">{err}</p>}
      </form>
      <p className="text-[12px] text-muted">
        Changes apply at the next sign-in; an open session lasts up to {data.directory.session_hours} hours. PC tokens keep working
        until you revoke them. Groups from the install config can only be changed in .env, so a change here can&apos;t lock admins out.
      </p>
    </div>
  );
}

function HitText({ hit }: { hit: DirectoryHit }) {
  const facts = [hit.account !== hit.name && hit.account, hit.mail, hit.place, hit.description].filter(Boolean) as string[];
  return (
    <div className="flex min-w-0 flex-1 gap-2 text-left">
      <KindIcon kind={hit.kind} />
      <div className="min-w-0">
        <p className="wrap-break-word text-[13px]" title={hit.dn}><bdi>{hit.name}</bdi></p>
        <p className="wrap-break-word text-[12px] text-muted">
          {facts.map((f, i) => <span key={i}>{i > 0 && " · "}<bdi>{f}</bdi></span>)}
        </p>
      </div>
    </div>
  );
}

function Finder({ ownPassword, rules, onPick }: {
  ownPassword: boolean; rules: AccessOverview["rules"]; onPick: (h: DirectoryHit) => void;
}) {
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<"all" | AccessKind>("all");
  const [password, setPassword] = useState(""); // only in this component's memory, gone when the page closes
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [found, setFound] = useState<{ q: string; results: DirectoryHit[]; more: boolean } | null>(null);

  // Only on Enter or the button, never while typing: each search signs in to AD once.
  const find = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try { setFound({ q: q.trim(), ...(await api.findInDirectory(q, kind, ownPassword ? password : "")) }); }
    catch (x) { setFound(null); setErr(errText(x)); if (ownPassword) setPassword(""); }
    finally { setBusy(false); }
  };
  const has = (h: DirectoryHit) => rules.some((r) => r.kind === h.kind && r.source === "page"
    && r.group.toLowerCase() === (h.kind === "user" ? h.account : h.dn).toLowerCase());

  return (
    <div className="space-y-2">
      <form onSubmit={find} className="flex flex-wrap gap-2">
        <input aria-label="Search the directory" dir="auto" value={q} onChange={(e) => setQ(e.target.value)}
               placeholder="Part of a name, user name or email" className={cn(FIELD, "min-w-56 flex-[2]")} />
        <select aria-label="What to search" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)} className={cn(FIELD, "px-2")}>
          <option value="all">Groups and people</option>
          <option value="group">Groups</option>
          <option value="user">People</option>
        </select>
        {ownPassword && (
          <input aria-label="Your AD password" type="password" autoComplete="current-password" value={password}
                 onChange={(e) => setPassword(e.target.value)} placeholder="Your AD password" className={cn(FIELD, "min-w-40 flex-1")} />
        )}
        <Button type="submit" disabled={busy || q.trim().length < 2 || (ownPassword && !password)}>
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Search size={14} />}Find
        </Button>
      </form>
      {ownPassword && <p className="text-[12px] text-muted">The search signs in to AD as you. Your password is used for the search only and is not saved.</p>}
      {err && <p className="text-[12.5px] text-crit">{err}</p>}
      {found && (found.results.length === 0 ? (
        <p className="text-[12.5px] text-muted">Nothing in the directory matches &quot;<bdi>{found.q}</bdi>&quot;.</p>
      ) : (
        <>
          <ul className="max-h-72 divide-y divide-edge overflow-y-auto rounded-md border border-edge bg-bg">
            {found.results.map((h) => {
              const blocked = has(h) ? "Has a rule" : h.unusable ? "Can't be used" : null;
              return (
                <li key={h.dn} className="flex items-start gap-2 px-3 py-2">
                  <HitText hit={h} />
                  {h.disabled && <span className="shrink-0 text-[12px] text-warn">Disabled in AD</span>}
                  {blocked
                    ? <span className="shrink-0 text-[12px] text-muted" title={h.unusable ? "AD does not list the members of this built-in group" : undefined}>{blocked}</span>
                    : <Button type="button" size="sm" variant="outline" onClick={() => onPick(h)}>Select</Button>}
                </li>
              );
            })}
          </ul>
          {found.more && <p className="text-[12px] text-muted">There are more matches. Add another word to narrow them down.</p>}
        </>
      ))}
    </div>
  );
}
