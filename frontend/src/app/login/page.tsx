"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { Lock } from "lucide-react";
import { api, setToken } from "@/lib/api";
import { Button } from "@/components/ui/button";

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
          <div className="orb-pulse mx-auto mb-3 h-14 w-14 rounded-full bg-[radial-gradient(circle_at_35%_30%,#b8ffe6_0%,var(--color-accent)_30%,#0b6d55_70%)]" />
          <h1 className="text-lg font-semibold tracking-[0.3em] text-accent">MAMBA BRAIN</h1>
          <p className="text-xs text-muted">Active Directory sign-in</p>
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
