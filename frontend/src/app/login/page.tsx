"use client";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Lock } from "lucide-react";
import { api, ApiError, setToken } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { MambaGlobe } from "@/components/MambaGlobe";

export default function LoginPage() {
  const router = useRouter();
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [demo, setDemo] = useState(false);
  const [down, setDown] = useState(false);
  // the health check also tells us when the server can't be reached: say so before anyone types a password
  useEffect(() => { api.health().then((h) => { setDemo(!!h.demo_mode); setDown(false); }).catch(() => setDown(true)); }, []);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      const r = await api.login(u, p);
      setToken(r.token);
      router.replace("/");
    } catch (e) {
      // the API says which step failed (password, base DN, group); anything else is a server error
      let detail = "";
      if (e instanceof ApiError && e.status === 401) {
        try { detail = JSON.parse(e.message).detail ?? ""; } catch { detail = ""; }
      } else if (e instanceof ApiError) {
        detail = `The server answered ${e.status}. An admin can check: docker compose logs backend`;
      }
      setErr(detail || "Sign-in failed. Use your AD account; it must be in one of the groups that give access to Mamba.");
    } finally { setBusy(false); }
  }

  return (
    <main className="grid-bg flex min-h-screen items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded-lg border border-edge bg-panel p-6">
        <div className="text-center">
          <MambaGlobe busy={busy} calm className="mx-auto mb-2 h-20 w-20" />
          <h1 className="text-lg font-semibold text-text">The Watcher</h1>
          <p className="text-xs text-muted">Mamba · Active Directory sign-in</p>
        </div>
        {demo && (
          <p className="rounded-md border border-crit/50 bg-crit/10 p-2 text-xs text-text">
            <b>Demo mode.</b> Sample data and demo sign-in (password <code>mamba</code>); Active Directory and the real
            systems are not used. On a real install set <code>MAMBA_DEMO_MODE=false</code> in .env, then
            <code> docker compose up -d</code>.
          </p>
        )}
        {down && (
          <p role="status" className="rounded-md border border-warn/40 bg-warn/10 p-2 text-xs text-text">
            The Mamba server is not answering, so sign-in will fail. Check that the stack is up
            (<code>docker compose ps</code>) and try again in a minute.
          </p>
        )}
        <input value={u} onChange={(e) => setU(e.target.value)} placeholder="username (CORP\\user or UPN)" autoComplete="username"
               className="h-9 w-full rounded-md border border-edge bg-bg px-3 text-sm outline-none focus:border-accent" />
        <input value={p} onChange={(e) => setP(e.target.value)} type="password" placeholder="password" autoComplete="current-password"
               className="h-9 w-full rounded-md border border-edge bg-bg px-3 text-sm outline-none focus:border-accent" />
        {err && <p className="text-xs text-crit">{err}</p>}
        <Button className="w-full" disabled={busy || !u || !p}><Lock size={12} />Sign in</Button>
        {demo && <p className="text-center text-[10px] text-muted">Demo mode: any username, password <code>mamba</code>; usernames starting with &quot;admin&quot; get the admin role.</p>}
      </form>
    </main>
  );
}
