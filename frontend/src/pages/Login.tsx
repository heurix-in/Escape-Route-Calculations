import { Compass, LogIn } from "lucide-react";
import { useState } from "react";
import { Button, Field, Input } from "../components/ui";
import { useAuth } from "../lib/auth";

export default function Login() {
  const { login } = useAuth();
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr("");
    try { await login(u, p); } catch (x: any) { setErr(x.message); } finally { setBusy(false); setP(""); }
  };
  return (
    <div className="h-screen grid place-items-center bg-navy">
      <form onSubmit={submit} className="w-80 bg-white rounded-2xl shadow-2xl p-6 space-y-4">
        <div className="flex items-center gap-2.5">
          <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-teal to-deep grid place-items-center"><Compass size={20} className="text-white" /></div>
          <div><div className="font-bold text-navy">EVAQ</div><div className="text-[11px] text-slate-500">Sign in to continue</div></div>
        </div>
        <Field label="User name"><Input autoFocus autoComplete="username" value={u} onChange={(e) => setU(e.target.value)} /></Field>
        <Field label="Password"><Input type="password" autoComplete="current-password" value={p} onChange={(e) => setP(e.target.value)} /></Field>
        {err && <div className="text-[12px] text-bad">{err}</div>}
        <Button variant="primary" className="w-full justify-center" disabled={busy || !u || !p} icon={<LogIn size={14} />}>Sign in</Button>
        <div className="text-[10px] text-slate-400">Accounts are set up by your EVAQ administrator.</div>
      </form>
    </div>
  );
}
