import { KeyRound, UserPlus } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Card, Field, Input, PageHeader, Select } from "../components/ui";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useStore } from "../lib/store";

const ROLES = ["viewer", "engineer", "checker", "approver"];

/** Phase 5: accounts, project roles and the audit log (administrators only). */
export default function Users() {
  const { user } = useAuth();
  const { project, projectId, toast } = useStore();
  const [users, setUsers] = useState<any[]>([]);
  const [members, setMembers] = useState<any[]>([]);
  const [log, setLog] = useState<any[]>([]);
  const [filter, setFilter] = useState("");
  const [nu, setNu] = useState({ username: "", name: "", email: "", role: "viewer", password: "", is_admin: false });
  const [pw, setPw] = useState({ old: "", new1: "" });
  const load = () => {
    if (!user?.is_admin) return;
    api.users().then(setUsers).catch((e) => toast("error", e.message));
    api.authAudit({ user_id: filter || undefined, limit: 300 }).then(setLog).catch(() => setLog([]));
    if (projectId) api.members(projectId).then(setMembers).catch(() => setMembers([]));
  };
  useEffect(load, [user, projectId, filter]);
  const run = async (fn: () => Promise<any>, ok: string) => { try { await fn(); toast("ok", ok); load(); } catch (e: any) { toast("error", e.message); } };

  return (
    <div className="space-y-4">
      <PageHeader title="Users & Audit" subtitle="Accounts, roles per project and who changed what" />
      <Card title="My account" sub={user ? `${user.name} · ${user.username} · ${user.role}${user.is_admin ? " · administrator" : ""}` : ""}>
        <div className="flex items-end gap-2">
          <Field label="Current password"><Input type="password" value={pw.old} onChange={(e) => setPw({ ...pw, old: e.target.value })} /></Field>
          <Field label="New password (10+ characters)"><Input type="password" value={pw.new1} onChange={(e) => setPw({ ...pw, new1: e.target.value })} /></Field>
          <Button icon={<KeyRound size={13} />} disabled={!pw.old || !pw.new1} onClick={() => run(async () => { await api.changePassword(pw.old, pw.new1); setPw({ old: "", new1: "" }); useAuth.setState({ user: null }); }, "Password changed – sign in again")}>Change password</Button>
        </div>
      </Card>
      {!user?.is_admin ? <Card title="Administration"><div className="text-[13px] text-slate-500">Only an administrator can manage accounts and read the audit log.</div></Card> : <>
        <Card title="Accounts" sub="viewer reads · engineer changes and prepares · checker checks · approver approves and deletes projects">
          <table className="tbl">
            <thead><tr><th>User</th><th>Name</th><th>Role</th><th>Admin</th><th>Status</th><th>Sign-in</th><th></th></tr></thead>
            <tbody>{users.map((u) => (
              <tr key={u.id}>
                <td className="font-mono text-[12px]">{u.username}</td><td>{u.name}</td>
                <td><select className="text-[12px]" value={u.role} onChange={(e) => run(() => api.updateUser(u.id, { role: e.target.value }), "Role changed")}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select></td>
                <td><input type="checkbox" checked={u.is_admin} onChange={(e) => run(() => api.updateUser(u.id, { is_admin: e.target.checked }), "Saved")} /></td>
                <td>{u.active ? <Badge tone="ok">active</Badge> : <Badge tone="bad">disabled</Badge>}</td>
                <td className="text-[11px]">{u.auth_provider}</td>
                <td className="whitespace-nowrap space-x-1">
                  <Button size="sm" onClick={() => run(() => api.updateUser(u.id, { active: !u.active }), u.active ? "Disabled" : "Enabled")}>{u.active ? "Disable" : "Enable"}</Button>
                  {u.auth_provider === "local" && <Button size="sm" onClick={() => { const p = prompt(`New password for ${u.username} (10+ characters)`); if (p) run(() => api.resetPassword(u.id, p), "Password reset"); }}>Reset password</Button>}
                </td>
              </tr>))}
            </tbody>
          </table>
          <div className="grid grid-cols-6 gap-2 items-end mt-3">
            <Field label="User name"><Input value={nu.username} onChange={(e) => setNu({ ...nu, username: e.target.value })} /></Field>
            <Field label="Name"><Input value={nu.name} onChange={(e) => setNu({ ...nu, name: e.target.value })} /></Field>
            <Field label="Email"><Input value={nu.email} onChange={(e) => setNu({ ...nu, email: e.target.value })} /></Field>
            <Field label="Role"><Select value={nu.role} onChange={(v) => setNu({ ...nu, role: v })} options={ROLES} /></Field>
            <Field label="First password"><Input type="password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} /></Field>
            <Button variant="primary" icon={<UserPlus size={13} />} disabled={!nu.username || !nu.name || !nu.password}
              onClick={() => run(async () => { await api.createUser(nu); setNu({ username: "", name: "", email: "", role: "viewer", password: "", is_admin: false }); }, "Account created")}>Add</Button>
          </div>
        </Card>
        {project && <Card title={`Roles in ${project.info.name}`} sub="A project role replaces the account's own role inside this project">
          <table className="tbl">
            <thead><tr><th>User</th><th>Account role</th><th>Role in this project</th></tr></thead>
            <tbody>{users.map((u) => {
              const m = members.find((x) => x.user_id === u.id);
              return (<tr key={u.id}><td>{u.name}</td><td>{u.role}</td>
                <td><select className="text-[12px]" value={m?.role || ""} onChange={(e) => run(() => api.setMember(projectId!, u.id, e.target.value || null), "Project role saved")}>
                  <option value="">same as account</option>{ROLES.map((r) => <option key={r}>{r}</option>)}</select></td></tr>);
            })}</tbody>
          </table>
        </Card>}
        <Card title="Audit log" actions={<select className="text-[12px]" value={filter} onChange={(e) => setFilter(e.target.value)}><option value="">Everyone</option>{users.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}</select>}>
          <table className="tbl">
            <thead><tr><th>When (UTC)</th><th>Who</th><th>What</th><th>Request</th><th>Result</th><th>Detail</th></tr></thead>
            <tbody>{log.map((e) => (
              <tr key={e.id}><td className="whitespace-nowrap text-[11px]">{e.at}</td><td>{e.username || "–"}</td><td className="text-[12px]">{e.action}</td>
                <td className="font-mono text-[10px]">{e.method ? `${e.method} ${e.path}` : ""}</td>
                <td>{e.status ? <Badge tone={e.status < 300 ? "ok" : e.status < 500 ? "warn" : "bad"}>{e.status}</Badge> : ""}</td>
                <td className="text-[11px] max-w-xs truncate">{e.detail}</td></tr>))}
            </tbody>
          </table>
        </Card>
      </>}
    </div>
  );
}
