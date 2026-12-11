"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { Lock } from "lucide-react";
import { api, setToken } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { MambaGlobe } from "@/components/MambaGlobe";

export default function LoginPage() {
  const router = useRouter();
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      const r = await api.login(u, p);
      setToken(r.token);
      router.replace("/");
    } catch {
      setErr("Login failed. Use your AD account (must be in Mamba-Engineers or Mamba-Admins).");
    } finally { setBusy(false); }
  }

  return (
    <main className="grid-bg flex min-h-screen items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-4 rounded-xl border border-edge bg-panel p-6">
        <div className="text-center">
          <MambaGlobe busy={busy} className="mx-auto mb-1 h-24 w-24" />
          <h1 className="text-lg font-semibold tracking-[0.3em] text-accent">THE WATCHER</h1>
          <p className="text-xs text-muted">Mamba NOC · Active Directory sign-in</p>
        </div>
        <input value={u} onChange={(e) => setU(e.target.value)} placeholder="username (CORP\\user or UPN)" autoComplete="username"
               className="h-9 w-full rounded-md border border-edge bg-bg px-3 text-sm outline-none focus:border-accent" />
        <input value={p} onChange={(e) => setP(e.target.value)} type="password" placeholder="password" autoComplete="current-password"
               className="h-9 w-full rounded-md border border-edge bg-bg px-3 text-sm outline-none focus:border-accent" />
        {err && <p className="text-xs text-crit">{err}</p>}
        <Button className="w-full" disabled={busy || !u || !p}><Lock size={12} />Sign in</Button>
        <p className="text-center text-[10px] text-muted">Demo mode: any username, password <code>mamba</code>; usernames starting with &quot;admin&quot; get the admin role.</p>
      </form>
    </main>
  );
}
