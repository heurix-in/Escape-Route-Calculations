import { CheckCircle2, FileUp, Scale, Trash2 } from "lucide-react";
import { Fragment, useState } from "react";
import DrawingCanvas from "../components/DrawingCanvas";
import { Badge, Button, CalStatus, Card, Field, Input, NeedDrawing, NumInput, PageHeader, Select } from "../components/ui";
import { api } from "../lib/api";
import { dist } from "../lib/geom";
import { fmt, guard, useStore } from "../lib/store";

export default function DrawingManager() {
  const st = useStore();
  const { project, drawings, drawing, projectId } = st;
  const [file, setFile] = useState<File | null>(null);
  const [rev, setRev] = useState("A");
  const [clone, setClone] = useState("");
  const [notes, setNotes] = useState("");
  const [pts, setPts] = useState<number[][] | null>(null);
  const [known, setKnown] = useState<number | null>(null);
  const [ratio, setRatio] = useState<number | null>(null);
  const [paper, setPaper] = useState("");

  const upload = async () => {
    if (!file || !projectId) return;
    const r = await guard(() => api.upload(projectId, file, rev, clone || undefined, notes), "Drawing uploaded and analysed");
    if (r) {
      setFile(null);
      await st.refreshProject();
      await st.openDrawing(r.drawing.id);
      if (r.alignment?.applied) st.toast("info", `Cloned annotations aligned to the revised sheet (${r.alignment.registration.method}, ${r.alignment.registration.inliers} inliers)`);
    }
  };
  const calibrate = async (body: any, msg: string) => {
    if (!projectId || !drawing) return;
    const r = await guard(() => api.calibrate(projectId, drawing.id, body), msg);
    if (r) { await st.refreshProject(); await st.reloadModel(); }
  };
  if (!project) return <NeedDrawing>{null}</NeedDrawing>;
  const cal = drawing?.calibration;
  const page = drawing?.pages[drawing.page_index];

  return (
    <div className="space-y-4">
      <PageHeader title="Drawing Manager" subtitle="Upload plant layout PDFs (vector or scanned) or DXF files, choose the drawing sheet, record revisions and calibrate the real-world scale." />
      <div className="grid grid-cols-1 xl:grid-cols-[380px_1fr] gap-4">
        <div className="space-y-4">
          <Card title="Upload drawing / revision">
            <div className="space-y-3">
              <label className="flex flex-col items-center justify-center gap-1 border-2 border-dashed border-slate-300 rounded-xl py-5 cursor-pointer hover:border-teal hover:bg-teal-50/40">
                <FileUp className="text-teal" />
                <span className="text-[13px] text-slate-700">{file ? file.name : "Choose a PDF (vector or scanned) or a DXF"}</span>
                <input type="file" accept="application/pdf,.pdf,.dxf" className="hidden" onChange={(e) => setFile(e.target.files?.[0] || null)} />
              </label>
              <div className="grid grid-cols-2 gap-2">
                <Field label="Revision label"><Input value={rev} onChange={(e) => setRev(e.target.value)} /></Field>
                <Field label="Clone annotations from" hint="carries network, locations & destinations">
                  <Select value={clone} onChange={setClone} options={[{ value: "", label: "— none —" }, ...drawings.map((d) => ({ value: d.id, label: `Rev ${d.revision_label} · ${d.filename}` }))]} />
                </Field>
              </div>
              <Field label="Revision notes"><Input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="e.g. new compressor skid K-102" /></Field>
              <Button variant="primary" className="w-full" disabled={!file} onClick={upload} icon={<FileUp size={14} />}>Upload &amp; analyse</Button>
            </div>
          </Card>
          <Card title="Drawing revisions" pad={false}>
            <div className="divide-y">
              {drawings.map((d) => (
                <div key={d.id} className={`px-4 py-2.5 flex items-center gap-2 cursor-pointer ${d.id === drawing?.id ? "bg-teal-50" : "hover:bg-slate-50"}`} onClick={() => st.openDrawing(d.id)}>
                  <Badge tone="blue">Rev {d.revision_label}</Badge>
                  <div className="min-w-0 flex-1">
                    <div className="text-[13px] text-navy font-medium truncate">{d.filename}</div>
                    <div className="text-[11px] text-slate-500">{d.pages.length} page(s) · {new Date(d.uploaded_at).toLocaleString()}</div>
                  </div>
                  {d.status === "approved" ? <Badge tone="ok">approved</Badge> : d.status === "superseded" ? <Badge>superseded</Badge> : <Badge tone="warn">draft</Badge>}
                  <button className="p-1 text-slate-400 hover:text-bad" title="Delete" onClick={async (e) => {
                    e.stopPropagation();
                    if (!confirm(`Delete Rev ${d.revision_label}?`)) return;
                    await guard(() => api.deleteDrawing(projectId!, d.id), "Drawing deleted");
                    await st.openProject(projectId);
                  }}><Trash2 size={14} /></button>
                </div>
              ))}
              {!drawings.length && <p className="p-4 text-[13px] text-slate-500">No drawings uploaded.</p>}
            </div>
          </Card>
          {drawing && (
            <Card title="Drawing information" actions={drawing.status !== "approved" && (
              <Button size="sm" variant="teal" icon={<CheckCircle2 size={13} />} onClick={async () => {
                const r = await guard(() => api.approve(projectId!, drawing.id), `Rev ${drawing.revision_label} approved – routes recalculated`);
                if (r) await st.openProject(projectId, drawing.id);
              }}>Approve revision</Button>)}>
              <dl className="grid grid-cols-[120px_1fr] gap-y-1 text-[12px]">
                {[["Title", drawing.meta.title], ["Drawing no.", drawing.meta.drawing_number], ["Revision (text)", drawing.meta.revision_text], ["Scale (text)", drawing.meta.scale_text],
                  ["Paper", drawing.meta.paper_size], ["Page size", page && `${page.width.toFixed(0)} × ${page.height.toFixed(0)} pt, rotation ${page.rotation}°`],
                  ["Content", page && (page.is_raster ? "Raster / scanned" : `Vector: ${page.vector_count} paths, ${page.text_count} words`)],
                  ["Green vectors", page?.green_vector_count], ["Producer", drawing.meta.producer], ["Notes", drawing.notes]].map(([k, v]) => (
                  <Fragment key={k as string}><dt className="text-slate-500">{k}</dt><dd className="text-navy break-words">{v || "–"}</dd></Fragment>
                ))}
              </dl>
            </Card>
          )}
        </div>
        <NeedDrawing>
          <div className="space-y-4 min-w-0">
            <div className="grid grid-cols-1 2xl:grid-cols-[1fr_360px] gap-4">
              <DrawingCanvas className="h-[620px]" tools={["select", "pan", "measure", "calibrate"]} defaultTool="calibrate" onCalibrate={(a, b) => setPts([a, b])} />
              <div className="space-y-4">
                <Card title="Scale calibration" actions={<CalStatus status={cal?.status} />}>
                  <div className="grid grid-cols-2 gap-2 text-[12px] mb-3">
                    <div className="bg-slate-50 rounded-lg p-2"><div className="text-slate-500">Calibration factor</div><div className="font-semibold text-navy font-mono">{cal?.metres_per_unit ? `${cal.metres_per_unit.toFixed(6)} m/unit` : "–"}</div></div>
                    <div className="bg-slate-50 rounded-lg p-2"><div className="text-slate-500">Drawing scale</div><div className="font-semibold text-navy font-mono">{cal?.scale_ratio ? `1:${cal.scale_ratio.toFixed(1)}` : "–"}</div></div>
                    <div className="bg-slate-50 rounded-lg p-2"><div className="text-slate-500">Units / method</div><div className="font-semibold text-navy">m · {cal?.method || "–"}</div></div>
                    <div className="bg-slate-50 rounded-lg p-2"><div className="text-slate-500">Confidence</div><div className="font-semibold text-navy">{cal?.confidence}</div></div>
                  </div>
                  {cal?.note && <p className="text-[11px] text-slate-600 mb-3">{cal.note}</p>}
                  {cal?.status === "suggested" && <Button variant="teal" className="w-full mb-3" onClick={() => calibrate({ method: "confirm_suggested" }, "Calibration confirmed")}>Confirm suggested scale</Button>}
                  {cal?.status !== "confirmed" && <p className="text-[11px] text-bad mb-3">Distance and time calculations are blocked until the scale is confirmed.</p>}

                  <h5 className="text-[12px] font-semibold text-navy mb-1.5 flex items-center gap-1"><Scale size={13} />Two-point calibration</h5>
                  <p className="text-[11px] text-slate-500 mb-2">Pick two points of a known dimension on the drawing (calibrate tool), then enter the real distance.</p>
                  <div className="flex gap-2 items-end mb-3">
                    <div className="text-[12px] flex-1">Measured: <b className="font-mono">{pts ? `${dist(pts[0], pts[1]).toFixed(2)} units` : "–"}</b></div>
                    <Field label="Known distance (m)" className="w-32"><NumInput nullable value={known} onChange={setKnown} /></Field>
                    <Button variant="primary" disabled={!pts || !known} onClick={() => calibrate({ method: "two_point", p1: pts![0], p2: pts![1], known_distance_m: known }, "Two-point calibration applied")}>Apply</Button>
                  </div>
                  <h5 className="text-[12px] font-semibold text-navy mb-1.5">Drawing scale 1:N</h5>
                  <div className="flex gap-2 items-end mb-3">
                    <Field label="N" className="w-24"><NumInput nullable value={ratio} onChange={setRatio} /></Field>
                    <Field label="Stated for sheet" className="flex-1"><Select value={paper} onChange={setPaper} options={[{ value: "", label: "PDF page size" }, ..."A0 A1 A2 A3 A4".split(" ").map((v) => ({ value: v, label: v }))]} /></Field>
                    <Button variant="primary" disabled={!ratio} onClick={() => calibrate({ method: "scale_ratio", ratio, paper: paper || null }, "Scale applied")}>Apply</Button>
                  </div>
                  {drawing?.source_format === "dxf" && drawing.cad_import && (
                    <div className="mb-3 text-[11px] bg-slate-50 rounded-lg p-2 space-y-1">
                      <h5 className="text-[12px] font-semibold text-navy">Read from DXF</h5>
                      <div className="text-slate-600">Units: {drawing.cad_import.units} · {drawing.cad_import.layers?.filter((l: any) => l.entities > 0).length} layers used · {drawing.cad_import.block_references} block references · {drawing.cad_import.texts} labels</div>
                      {(drawing.cad_import.notes || []).map((n: string, i: number) => <div key={i} className="text-slate-500">{n}</div>)}
                    </div>
                  )}
                  {(drawing?.calibration_candidates || []).length > 0 && (
                    <>
                      <h5 className="text-[12px] font-semibold text-navy mb-1.5">Detected scale information</h5>
                      <div className="space-y-1.5">
                        {drawing!.calibration_candidates.map((c: any, i: number) => (
                          <div key={i} className="flex items-start gap-2 text-[11px] bg-slate-50 rounded-lg p-2">
                            <div className="flex-1 min-w-0"><div className="font-medium text-navy">{c.label}</div><div className="text-slate-500">1:{c.ratio.toFixed(1)} · {c.method} · {c.confidence}</div><div className="text-slate-400 truncate">{c.note}</div></div>
                            <Button size="sm" onClick={() => calibrate({ method: "candidate", candidate_index: i }, "Detected scale confirmed")}>Use</Button>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                  {cal?.status !== "uncalibrated" && <Button size="sm" variant="ghost" className="mt-3" onClick={() => calibrate({ method: "reset" }, "Calibration reset")}>Reset calibration</Button>}
                </Card>
                {drawing && drawing.pages.length > 1 && (
                  <Card title="Sheet selection" sub="Each sheet is calibrated separately">
                    <div className="grid grid-cols-3 gap-2">
                      {drawing.pages.map((p) => (
                        <button key={p.index} onClick={async () => {
                          if (p.index === drawing.page_index) return;
                          if (!confirm("Switch to this sheet? Calibration is reset for the new sheet.")) return;
                          await guard(() => api.patchDrawing(projectId!, drawing.id, { page_index: p.index }), `Sheet ${p.index + 1} selected`);
                          await st.refreshProject(); await st.reloadModel();
                        }} className={`rounded-lg border p-1 text-[11px] ${p.index === drawing.page_index ? "border-teal ring-2 ring-teal/30" : "border-slate-200 hover:border-teal"}`}>
                          <img src={api.pngUrl(projectId!, drawing.id, 18, p.index)} className="w-full aspect-[1.4] object-contain bg-white" />
                          <div className="mt-1">Sheet {p.index + 1}{p.green_vector_count ? " · green" : ""}</div>
                        </button>
                      ))}
                    </div>
                  </Card>
                )}
              </div>
            </div>
          </div>
        </NeedDrawing>
      </div>
    </div>
  );
}

export { fmt };
