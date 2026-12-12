import { CheckCircle2, FileType2, ImageDown, Plus, Trash2, Undo2, Upload } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Card, Field, Input } from "../components/ui";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useStore } from "../lib/store";

const NEXT: Record<string, { step: string; label: string }> = {
  draft: { step: "prepare", label: "Sign as preparer" },
  prepared: { step: "check", label: "Sign as checker" },
  checked: { step: "approve", label: "Sign as approver" },
};
const TONE: Record<string, any> = { draft: "slate", prepared: "blue", checked: "purple", approved: "ok", superseded: "warn" };

/** Phase 5: report document control – branding, report revisions with prepared / checked / approved,
 *  references, assumptions and the action register. Exports per issued revision. */
export default function DocumentControl({ did, rid, sid, cid }: { did: string; rid: string; sid: string; cid: string }) {
  const { projectId, toast } = useStore();
  const auth = useAuth();
  const signedIn = auth.enabled && !!auth.user;  // with sign-in on, the account signs (typed names are ignored)
  const [dc, setDc] = useState<any>(null);
  const [findings, setFindings] = useState<any[]>([]);
  const [rev, setRev] = useState("");
  const [purpose, setPurpose] = useState("Issued for review");
  const [signer, setSigner] = useState("");
  const [comment, setComment] = useState("");
  const [logoKey, setLogoKey] = useState(0);
  const load = () => projectId && api.documentControl(projectId).then(setDc);
  useEffect(() => { load(); }, [projectId]);
  useEffect(() => { if (projectId && did) api.findings(projectId, { drawing_id: did, run_id: rid || undefined }).then(setFindings).catch(() => setFindings([])); }, [projectId, did, rid]);
  if (!dc || !projectId) return null;
  const run = async (fn: () => Promise<any>, ok: string) => {
    try { await fn(); toast("ok", ok); load(); } catch (e: any) { toast("error", e.message); }
  };
  const save = (patch: any) => run(() => api.saveDocumentControl(projectId, patch), "Document control saved");
  const set = (k: string, v: any) => setDc({ ...dc, [k]: v });
  const setB = (k: string, v: any) => setDc({ ...dc, branding: { ...dc.branding, [k]: v } });
  const open = dc.revisions.find((r: any) => r.status !== "approved" && r.status !== "superseded");
  const answered = new Set(dc.actions.map((a: any) => a.finding).filter(Boolean));
  const q = (revision: string) => ({ revision });

  return (
    <div className="space-y-4">
      <Card title="Document control and branding" sub="Shown on the cover, page headers and footers of every export">
        <div className="grid grid-cols-2 gap-2">
          <Field label="Document number"><Input value={dc.document_number} onChange={(e) => set("document_number", e.target.value)} /></Field>
          <Field label="Document title"><Input value={dc.document_title} onChange={(e) => set("document_title", e.target.value)} /></Field>
          <Field label="Company name"><Input value={dc.branding.company_name} onChange={(e) => setB("company_name", e.target.value)} /></Field>
          <Field label="Footer text"><Input value={dc.branding.footer_text} onChange={(e) => setB("footer_text", e.target.value)} /></Field>
          <Field label="Title colour"><input type="color" value={dc.branding.primary_color} onChange={(e) => setB("primary_color", e.target.value.toUpperCase())} /></Field>
          <Field label="Table header colour"><input type="color" value={dc.branding.accent_color} onChange={(e) => setB("accent_color", e.target.value.toUpperCase())} /></Field>
        </div>
        <div className="flex items-center gap-3 mt-3">
          {dc.branding.logo_file ? <img key={logoKey} src={`${api.logoUrl(projectId)}?k=${logoKey}`} className="h-10 border rounded" /> : <span className="text-[12px] text-slate-500">No logo</span>}
          <label className="cursor-pointer text-[12px] text-teal-700 flex items-center gap-1"><Upload size={13} /> Upload logo (PNG or JPEG)
            <input type="file" accept="image/png,image/jpeg" className="hidden" onChange={(e) => { const f = e.target.files?.[0]; if (f) run(() => api.uploadLogo(projectId, f).then(() => setLogoKey(logoKey + 1)), "Logo uploaded"); }} />
          </label>
          {dc.branding.logo_file && <Button size="sm" icon={<Trash2 size={13} />} onClick={() => run(() => api.deleteLogo(projectId), "Logo removed")}>Remove</Button>}
          <div className="flex-1" />
          <Button variant="primary" size="sm" onClick={() => save({ document_number: dc.document_number, document_title: dc.document_title, company_name: dc.branding.company_name, footer_text: dc.branding.footer_text, primary_color: dc.branding.primary_color, accent_color: dc.branding.accent_color })}>Save</Button>
        </div>
      </Card>

      <Card title="Report revisions" sub="Each revision is pinned to one calculation run and its records. Prepared, then checked by someone else, then approved.">
        {!open && (
          <div className="flex items-end gap-2 mb-3">
            <Field label="New revision" className="w-24"><Input value={rev} onChange={(e) => setRev(e.target.value)} placeholder="A" /></Field>
            <Field label="Purpose" className="flex-1"><Input value={purpose} onChange={(e) => setPurpose(e.target.value)} /></Field>
            <Button icon={<Plus size={13} />} disabled={!rev.trim()} onClick={() => run(() => api.createReportRevision(projectId, { revision: rev.trim(), purpose, drawing_id: did, run_id: rid || undefined, simulation_id: sid || undefined, comparison_id: cid || undefined }).then(() => setRev("")), `Report Rev ${rev} raised on the selected run`)}>Raise</Button>
          </div>
        )}
        {open && (
          <div className="rounded-lg border border-slate-200 p-2 mb-3 space-y-2">
            <div className="text-[12px]">Rev <b>{open.revision}</b> is <Badge tone={TONE[open.status]}>{open.status}</Badge> – next: {NEXT[open.status].label.toLowerCase()}</div>
            <div className="flex gap-2">
              {signedIn ? <span className="text-[12px] text-slate-600 self-center">Signing as <b>{auth.user!.name}</b></span>
                : <Input placeholder="Your name" value={signer} onChange={(e) => setSigner(e.target.value)} />}
              <Input placeholder="Comment (optional)" value={comment} onChange={(e) => setComment(e.target.value)} />
            </div>
            <div className="flex gap-2">
              <Button variant="primary" size="sm" icon={<CheckCircle2 size={13} />} disabled={!signedIn && !signer.trim()} onClick={() => run(() => api.signReportRevision(projectId, open.revision, { step: NEXT[open.status].step, name: signer, comment }).then(() => setComment("")), "Signed")}>{NEXT[open.status].label}</Button>
              {open.status !== "draft" && <Button size="sm" icon={<Undo2 size={13} />} disabled={!signedIn && !signer.trim()} onClick={() => run(() => api.signReportRevision(projectId, open.revision, { step: "return", name: signer, comment }), "Returned for correction")}>Return for correction</Button>}
            </div>
          </div>
        )}
        <table className="tbl">
          <thead><tr><th>Rev</th><th>Status</th><th>Prepared</th><th>Checked</th><th>Approved</th><th>Export</th></tr></thead>
          <tbody>{[...dc.revisions].reverse().map((r: any) => (
            <tr key={r.revision}>
              <td className="font-semibold">{r.revision}<div className="text-[10px] text-slate-500">{r.purpose}</div></td>
              <td><Badge tone={TONE[r.status]}>{r.status}</Badge></td>
              {["prepared", "checked", "approved"].map((k) => <td key={k} className="text-[11px]">{r[k] ? <>{r[k].name}<div className="text-slate-500">{r[k].at.slice(0, 10)}</div></> : "–"}</td>)}
              <td className="whitespace-nowrap text-[12px] space-x-2">
                <a className="text-teal-700" href={api.reportUrl(projectId, "docx", q(r.revision))}>Word</a>
                <a className="text-teal-700" href={api.reportUrl(projectId, "pdf", q(r.revision))}>PDF</a>
                <a className="text-teal-700" href={api.reportUrl(projectId, "xlsx", q(r.revision))}>Excel</a>
                <a className="text-teal-700" href={api.reportUrl(projectId, "plan.png", { revision: r.revision, dpi: "300" })}>Plan</a>
              </td>
            </tr>))}
          </tbody>
        </table>
        {dc.revisions.length === 0 && <p className="text-[12px] text-slate-500">No issued revision yet. Exports without a revision are marked DRAFT – NOT ISSUED.</p>}
      </Card>

      <Card title="Action register" sub="Findings from the selected run; add an action to answer one">
        <table className="tbl">
          <thead><tr><th>ID</th><th>Action</th><th>Owner</th><th>Due</th><th>Status</th><th>Finding</th><th></th></tr></thead>
          <tbody>{dc.actions.map((a: any, i: number) => (
            <tr key={i}>
              <td><Input value={a.id} onChange={(e) => set("actions", dc.actions.map((x: any, j: number) => j === i ? { ...x, id: e.target.value } : x))} /></td>
              <td><Input value={a.description} onChange={(e) => set("actions", dc.actions.map((x: any, j: number) => j === i ? { ...x, description: e.target.value } : x))} /></td>
              <td><Input value={a.owner} onChange={(e) => set("actions", dc.actions.map((x: any, j: number) => j === i ? { ...x, owner: e.target.value } : x))} /></td>
              <td><Input value={a.due} placeholder="YYYY-MM-DD" onChange={(e) => set("actions", dc.actions.map((x: any, j: number) => j === i ? { ...x, due: e.target.value } : x))} /></td>
              <td><select className="text-[12px]" value={a.status} onChange={(e) => set("actions", dc.actions.map((x: any, j: number) => j === i ? { ...x, status: e.target.value } : x))}>{["open", "in_progress", "closed"].map((s) => <option key={s}>{s}</option>)}</select></td>
              <td className="font-mono text-[10px]">{a.finding || "–"}</td>
              <td><button onClick={() => set("actions", dc.actions.filter((_: any, j: number) => j !== i))}><Trash2 size={13} /></button></td>
            </tr>))}
            {findings.filter((f) => !answered.has(f.key)).map((f) => (
              <tr key={f.key} className="text-slate-500">
                <td>–</td><td className="text-[12px]">{f.text}</td><td colSpan={3}><Badge tone={f.severity === "high" ? "bad" : "warn"}>{f.severity}</Badge></td>
                <td className="font-mono text-[10px]">{f.key}</td>
                <td><Button size="sm" icon={<Plus size={12} />} onClick={() => set("actions", [...dc.actions, { id: `AC-${String(dc.actions.length + 1).padStart(2, "0")}`, description: "", owner: "", due: "", status: "open", finding: f.key, note: "" }])}>Action</Button></td>
              </tr>))}
          </tbody>
        </table>
        <div className="flex justify-end mt-2"><Button variant="primary" size="sm" onClick={() => save({ actions: dc.actions })}>Save actions</Button></div>
      </Card>

      <Card title="References and assumptions" sub="Listed in the report registers">
        {dc.references.map((r: any, i: number) => (
          <div key={i} className="grid grid-cols-[60px_1fr_140px_50px_24px] gap-1 mb-1">
            {["id", "title", "document_number", "revision"].map((k) => <Input key={k} value={r[k]} placeholder={k.replace("_", " ")} onChange={(e) => set("references", dc.references.map((x: any, j: number) => j === i ? { ...x, [k]: e.target.value } : x))} />)}
            <button onClick={() => set("references", dc.references.filter((_: any, j: number) => j !== i))}><Trash2 size={13} /></button>
          </div>))}
        <Button size="sm" icon={<Plus size={12} />} onClick={() => set("references", [...dc.references, { id: `R${String(dc.references.length + 1).padStart(2, "0")}`, title: "", document_number: "", revision: "", note: "" }])}>Reference</Button>
        <Field label="Engineer assumptions (one per line)" className="mt-3">
          <textarea className="w-full rounded-lg border border-slate-300 p-2 text-[12px]" rows={4} value={dc.assumptions.join("\n")} onChange={(e) => set("assumptions", e.target.value.split("\n"))} />
        </Field>
        <div className="flex justify-end mt-2"><Button variant="primary" size="sm" icon={<FileType2 size={13} />} onClick={() => save({ references: dc.references, assumptions: dc.assumptions.map((a: string) => a.trim()).filter(Boolean) })}>Save registers</Button></div>
      </Card>
      <p className="text-[11px] text-slate-500 flex items-center gap-1"><ImageDown size={12} /> The plot plan export is a 300 dpi PNG with route, time and distance labels and the document title strip.</p>
    </div>
  );
}
