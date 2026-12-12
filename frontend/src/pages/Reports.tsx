import { FileDown, FileSpreadsheet, FileText, ScrollText } from "lucide-react";
import { useEffect, useState } from "react";
import { Button, Card, Field, NeedDrawing, PageHeader, Select } from "../components/ui";
import { api } from "../lib/api";
import { useStore } from "../lib/store";
import type { RunListItem } from "../lib/types";
import DocumentControl from "./DocumentControl";

const SECTIONS = ["Project Information", "Facility Information", "Drawing Information", "Drawing Revision", "Scale Calibration", "Calculation Methodology",
  "Assumptions", "Walking Speed Parameters", "Starting Location Register", "Safe Destination Register", "Escape Route Distance Calculations",
  "Individual Travel Time Calculations", "Vertical Movement Calculations", "Congestion Analysis", "Alternative Escape Route Analysis", "Critical Locations",
  "Escape Route Heatmap", "Drawing Revision Comparison", "Before-and-After Calculation Results", "Engineering Observations", "Limitations and Recommendations"];

export default function Reports() {
  const { projectId, drawing, drawings } = useStore();
  const [did, setDid] = useState("");
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [sims, setSims] = useState<RunListItem[]>([]);
  const [cmps, setCmps] = useState<any[]>([]);
  const [rid, setRid] = useState("");
  const [sid, setSid] = useState("");
  const [cid, setCid] = useState("");
  const [audit, setAudit] = useState<any[]>([]);
  useEffect(() => { if (drawing) setDid(drawing.id); }, [drawing?.id]);
  useEffect(() => {
    if (!projectId || !did) return;
    api.runs(projectId, did, "calculation").then((r) => { setRuns(r); setRid(r[0]?.id || ""); });
    api.runs(projectId, did, "simulation").then((r) => { setSims(r); setSid(r[0]?.id || ""); });
    api.comparisons(projectId).then((c) => { const f = c.filter((x) => x.revised.id === did || x.base.id === did); setCmps(f); setCid(f[0]?.id || ""); });
    api.audit(projectId).then(setAudit);
  }, [projectId, did]);
  const q = { drawing_id: did, run_id: rid || undefined, simulation_id: sid || undefined, comparison_id: cid || undefined };

  return (
    <NeedDrawing>
      <PageHeader title="Engineering Reports" subtitle="Traceable calculation report with drawing revision, calibration, route geometry, segment calculations, assumptions and audit trail." />
      <div className="grid grid-cols-1 xl:grid-cols-[480px_1fr] gap-4">
        <div className="space-y-4">
          <Card title="Report content">
            <div className="space-y-3">
              <Field label="Drawing revision"><Select value={did} onChange={setDid} options={drawings.map((d) => ({ value: d.id, label: `Rev ${d.revision_label} · ${d.filename} (${d.status})` }))} /></Field>
              <Field label="Calculation run" hint="latest run used if none selected; a new run is created if none exists">
                <Select value={rid} onChange={setRid} options={[{ value: "", label: "— latest / new —" }, ...runs.map((r) => ({ value: r.id, label: `${new Date(r.created_at).toLocaleString()} ${r.label ? `· ${r.label}` : ""}` }))]} />
              </Field>
              <Field label="Congestion simulation"><Select value={sid} onChange={setSid} options={[{ value: "", label: "— none —" }, ...sims.map((r) => ({ value: r.id, label: `${new Date(r.created_at).toLocaleString()} · clearance ${r.summary?.clearance_time_s ?? "–"} s` }))]} /></Field>
              <Field label="Revision comparison"><Select value={cid} onChange={setCid} options={[{ value: "", label: "— none —" }, ...cmps.map((c) => ({ value: c.id, label: `Rev ${c.base.revision_label} → Rev ${c.revised.revision_label} · ${new Date(c.created_at).toLocaleString()}` }))]} /></Field>
              <div className="grid grid-cols-4 gap-2 pt-2">
                <a href={api.reportUrl(projectId!, "docx", q)}><Button variant="primary" className="w-full" icon={<FileText size={14} />}>Word</Button></a>
                <a href={api.reportUrl(projectId!, "pdf", q)}><Button className="w-full" icon={<FileText size={14} />}>PDF</Button></a>
                <a href={api.reportUrl(projectId!, "xlsx", q)}><Button className="w-full" icon={<FileSpreadsheet size={14} />}>Excel</Button></a>
                <a href={api.reportUrl(projectId!, "csv", { drawing_id: did, run_id: rid || undefined })}><Button className="w-full" icon={<FileDown size={14} />}>CSV</Button></a>
              </div>
            </div>
          </Card>
          <p className="text-[11px] text-slate-500">These buttons export a working copy marked DRAFT – NOT ISSUED. Issued revisions are exported from the report revisions list.</p>
          <DocumentControl did={did} rid={rid} sid={sid} cid={cid} />
          <Card title="PDF report structure">
            <ol className="text-[12px] text-slate-600 grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-0.5 list-decimal list-inside">
              {SECTIONS.map((s) => <li key={s}>{s}</li>)}
            </ol>
            <p className="text-[11px] text-slate-500 mt-2">Appendix: calculation audit trail – engine version, run ID, model hash, settings hash, start/destination coordinates and route segments for every result.</p>
          </Card>
        </div>
        <Card title="Calculation audit trail" sub="Project activity log" actions={<ScrollText size={15} className="text-slate-400" />} pad={false}>
          <div className="max-h-[calc(100vh-200px)] overflow-auto">
            <table className="tbl">
              <thead><tr><th>Time</th><th>Action</th><th>Detail</th></tr></thead>
              <tbody>{audit.map((a, i) => (
                <tr key={i}><td className="whitespace-nowrap text-[11px]">{new Date(a.at).toLocaleString()}</td><td className="font-mono text-[11px]">{a.action}</td><td className="text-[12px] text-slate-600">{a.detail}</td></tr>
              ))}</tbody>
            </table>
          </div>
        </Card>
      </div>
    </NeedDrawing>
  );
}
