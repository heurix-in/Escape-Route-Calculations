import { Eye, Plus, ScanSearch, Sparkles, Waypoints } from "lucide-react";
import { useState } from "react";
import DrawingCanvas, { type PreviewGeom } from "../components/DrawingCanvas";
import { Badge, Button, Card, Field, NeedDrawing, NumInput, PageHeader, Select } from "../components/ui";
import { api } from "../lib/api";
import { guard, nextId, uid, useStore } from "../lib/store";

export default function Interpreter() {
  const st = useStore();
  const { projectId, drawing, model } = st;
  const [method, setMethod] = useState("auto");
  const [dpi, setDpi] = useState(150);
  const [hsv, setHsv] = useState({ hmin: 35, hmax: 90, smin: 60, vmin: 50 });
  const [clear, setClear] = useState(0.5);
  const [mode, setMode] = useState("hybrid");
  const [ink, setInk] = useState(110);
  const [maxObs, setMaxObs] = useState(2500);
  const [lvl, setLvl] = useState("L0");
  const [result, setResult] = useState<{ kind: "green" | "walkable"; data: any } | null>(null);
  const [feat, setFeat] = useState<any>(null);

  const greenBody = (apply: boolean) => ({ apply, method, dpi, level: lvl, hsv: { h_range: [hsv.hmin, hsv.hmax], s_min: hsv.smin, v_min: hsv.vmin } });
  const walkBody = (apply: boolean) => ({ apply, clearance_m: clear, mode, ink_threshold: ink, max_obstacle_m2: maxObs, level: lvl });

  const run = async (kind: "green" | "walkable", apply: boolean) => {
    if (!projectId || !drawing) return;
    if (apply && st.dirty && !(await st.saveModel("Saved before applying detection"))) return;
    const r = await guard(() => kind === "green" ? api.detectGreen(projectId, drawing.id, greenBody(apply)) : api.generateWalkable(projectId, drawing.id, walkBody(apply)),
      apply ? "Added to the escape route network as PROPOSED – verify in the Escape Route Editor" : undefined);
    if (!r) return;
    setResult({ kind, data: r.result });
    if (apply) { await st.reloadModel(); setResult(null); }
  };

  const preview: PreviewGeom | null = result ? {
    nodes: result.data.nodes, edges: result.data.edges, zones: result.data.zones, arrows: result.data.arrows, markers: result.data.markers,
  } : null;
  const s = result?.data.stats;

  const accept = (kind: string, c: any) => {
    st.edit((m) => {
      const lv = lvl;
      if (kind === "destination") m.destinations.push({ id: nextId("MP", m.destinations), name: c.text, x: c.x, y: c.y, level: lv, category: m.destinations.length ? "secondary_muster" : "primary_muster", capacity: null, available: true, accessible: true, notes: "From drawing text – verify position" });
      if (kind === "location") m.locations.push({ id: nextId("LOC-", m.locations), name: c.text, x: c.x, y: c.y, level: lv, personnel: 1, category: "normal", assigned_destination: null, start_delay_s: 0, notes: "From drawing label – move onto walkable area" });
      if (kind === "stair" || kind === "exit") m.nodes.push({ id: uid("n"), x: c.x, y: c.y, level: lv, type: kind === "stair" ? "stair_landing" : "exit", status: "proposed", source: "text_label", confidence: 0.6, delay_s: 0, label: c.text, needs_review: true });
      if (kind === "shape") m.zones.push({ id: nextId("Z", m.zones), kind: c.suggestion === "obstacle" ? "obstacle" : "unclassified", points: c.points, level: lv, label: c.note, source: "vector_shape", confidence: 0.6 });
    });
    st.toast("ok", `Added ${kind} candidate – remember to save`);
  };
  const levels = (model?.levels || []).map((l) => ({ value: l.id, label: l.name }));

  return (
    <NeedDrawing>
      <PageHeader title="Layout Interpreter" subtitle="Automatic interpretation of the drawing. Everything detected is PROPOSED and must be verified by an engineer before it is used for final results." />
      <div className="grid grid-cols-1 xl:grid-cols-[400px_1fr] gap-4">
        <div className="space-y-4">
          <Card title="Green escape-arrow detection" sub="Vector paths or HSV colour segmentation + skeleton + arrowheads">
            <div className="grid grid-cols-3 gap-2 mb-2">
              <Field label="Pipeline"><Select value={method} onChange={setMethod} options={[{ value: "auto", label: "Auto" }, { value: "vector", label: "Vector" }, { value: "raster", label: "Raster (scan)" }]} /></Field>
              <Field label="Raster DPI"><NumInput value={dpi} onChange={(v) => setDpi(v || 150)} /></Field>
              <Field label="Level"><Select value={lvl} onChange={setLvl} options={levels.length ? levels : ["L0"]} /></Field>
            </div>
            <details className="mb-3 text-[12px]"><summary className="cursor-pointer text-slate-600">HSV colour range (OpenCV units)</summary>
              <div className="grid grid-cols-4 gap-2 mt-2">
                <Field label="H min"><NumInput value={hsv.hmin} onChange={(v) => setHsv({ ...hsv, hmin: v || 0 })} /></Field>
                <Field label="H max"><NumInput value={hsv.hmax} onChange={(v) => setHsv({ ...hsv, hmax: v || 0 })} /></Field>
                <Field label="S min"><NumInput value={hsv.smin} onChange={(v) => setHsv({ ...hsv, smin: v || 0 })} /></Field>
                <Field label="V min"><NumInput value={hsv.vmin} onChange={(v) => setHsv({ ...hsv, vmin: v || 0 })} /></Field>
              </div>
            </details>
            <div className="flex gap-2">
              <Button icon={<Eye size={14} />} onClick={() => run("green", false)}>Preview</Button>
              <Button variant="primary" icon={<Plus size={14} />} onClick={() => run("green", true)}>Add as proposed</Button>
            </div>
          </Card>
          <Card title="Walkable network generation" sub="For drawings without escape-route markings">
            <div className="grid grid-cols-2 gap-2 mb-3">
              <Field label="Min. clearance (m)" hint="half the narrowest passage"><NumInput value={clear} onChange={(v) => setClear(v || 0.5)} /></Field>
              <Field label="Method"><Select value={mode} onChange={setMode} options={[{ value: "skeleton", label: "Skeleton only" }, { value: "hybrid", label: "Skeleton + visibility" }]} /></Field>
              <Field label="Boundary ink threshold" hint="lighter lines = crossable markings"><NumInput value={ink} onChange={(v) => setInk(v || 110)} /></Field>
              <Field label="Max. obstacle area (m²)"><NumInput value={maxObs} onChange={(v) => setMaxObs(v || 2500)} /></Field>
            </div>
            <div className="flex gap-2">
              <Button icon={<Eye size={14} />} onClick={() => run("walkable", false)}>Preview</Button>
              <Button variant="primary" icon={<Waypoints size={14} />} onClick={() => run("walkable", true)}>Add as proposed</Button>
            </div>
            {drawing?.calibration.status !== "confirmed" && <p className="text-[11px] text-amber-700 mt-2">Calibrate first for accurate clearance and width estimates.</p>}
          </Card>
          <Card title="Text & symbol recognition" sub="Muster points, stairs, exits, area names, equipment outlines" actions={
            <Button size="sm" icon={<ScanSearch size={13} />} onClick={async () => { const r = await guard(() => api.features(projectId!, drawing!.id)); if (r) setFeat(r); }}>Scan</Button>}>
            {!feat ? <p className="text-[12px] text-slate-500">Scan the drawing text (PDF text layer{" "}or OCR when available) for features.</p> : (
              <div className="space-y-3 max-h-[420px] overflow-auto text-[12px]">
                {!feat.ocr_available && <p className="text-[11px] text-slate-500">OCR engine (Tesseract) not installed on the server – scanned sheets rely on manual identification.</p>}
                {([["destinations", "Safe destination candidates", "destination"], ["areas", "Area / location labels", "location"], ["stairs", "Staircases", "stair"], ["exits", "Exits / gates", "exit"]] as const).map(([k, t, kind]) => feat[k]?.length > 0 && (
                  <div key={k}>
                    <div className="font-semibold text-navy mb-1">{t} ({feat[k].length})</div>
                    {feat[k].slice(0, 30).map((c: any, i: number) => (
                      <div key={i} className="flex items-center gap-2 py-0.5">
                        <span className="truncate flex-1">{c.text}</span>
                        <Button size="sm" variant="ghost" onClick={() => accept(kind, c)}>Add</Button>
                      </div>
                    ))}
                  </div>
                ))}
                {feat.shapes?.length > 0 && (
                  <div>
                    <div className="font-semibold text-navy mb-1">Closed outlines ({feat.shapes.length})</div>
                    {feat.shapes.slice(0, 25).map((c: any, i: number) => (
                      <div key={i} className="flex items-center gap-2 py-0.5">
                        <span className="truncate flex-1">{c.note}</span>
                        <Badge>{c.suggestion}</Badge>
                        <Button size="sm" variant="ghost" onClick={() => accept("shape", c)}>Add zone</Button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </Card>
        </div>
        <div className="space-y-4 min-w-0">
          <DrawingCanvas className="h-[640px]" tools={["select", "pan", "measure"]} preview={preview} />
          {result && (
            <Card title={result.kind === "green" ? `Detection preview – ${result.data.method} pipeline` : `Proposed walkable network – ${result.data.method}`}
              actions={<><Button size="sm" onClick={() => setResult(null)}>Clear preview</Button><Button size="sm" variant="primary" icon={<Sparkles size={13} />} onClick={() => run(result.kind, true)}>Add as proposed</Button></>}>
              <div className="flex flex-wrap gap-2 mb-3">
                {Object.entries(s || {}).map(([k, v]) => <Badge key={k} tone="slate">{k.replace(/_/g, " ")}: <b>{String(v)}</b></Badge>)}
              </div>
              <div className="text-[11px] text-slate-500 mb-2">Preview colours: <span className="text-green-600 font-semibold">green</span> ≥ 70 % confidence, <span className="text-amber-600 font-semibold">amber</span> 50–70 %, <span className="text-red-600 font-semibold">red</span> &lt; 50 % (manual verification). Magenta arrows = detected arrowheads, dashed squares = possible muster markers.</div>
              <div className="grid md:grid-cols-2 gap-4 text-[12px]">
                <div>
                  <div className="font-semibold text-navy mb-1">Needs verification</div>
                  <ul className="space-y-0.5 max-h-40 overflow-auto">
                    {result.data.edges.filter((e: any) => e.needs_review).map((e: any) => <li key={e.id} className="text-slate-600">{e.id}: {(e.confidence * 100).toFixed(0)}% {e.label && `– ${e.label}`}</li>)}
                  </ul>
                </div>
                <div>
                  <div className="font-semibold text-navy mb-1">Rejected / not routes</div>
                  <ul className="space-y-0.5 max-h-40 overflow-auto">
                    {(result.data.rejected || []).map((r: any, i: number) => <li key={i} className="text-slate-600">{r.reason}</li>)}
                    {(result.data.warnings || []).map((w: string, i: number) => <li key={`w${i}`} className="text-amber-700">{w}</li>)}
                  </ul>
                  {(result.data.suggested_destinations || []).length > 0 && (
                    <div className="mt-2"><div className="font-semibold text-navy mb-1">Suggested safe destinations</div>
                      {result.data.suggested_destinations.map((d: any, i: number) => (
                        <div key={i} className="flex items-center gap-2"><span className="flex-1">{d.reason} @ ({d.x.toFixed(0)}, {d.y.toFixed(0)})</span><Button size="sm" variant="ghost" onClick={() => accept("destination", { ...d, text: `Muster point (detected ${i + 1})` })}>Add</Button></div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            </Card>
          )}
        </div>
      </div>
    </NeedDrawing>
  );
}
