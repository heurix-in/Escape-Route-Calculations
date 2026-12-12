import clsx from "clsx";
import { AlertTriangle, CheckCircle2, Crosshair, Info, Link2, Maximize, ScanSearch, ShieldCheck, SquareDashedMousePointer, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge, Button, Card, Field, NeedDrawing, PageHeader, Select } from "../components/ui";
import { api } from "../lib/api";
import { guard, useStore } from "../lib/store";
import type { BulkRequest, CheckIssue, DrawingModel, IssueSeverity, Status, Verification as V } from "../lib/types";

/**
 * Drawing check (Phase 2).
 *
 * One screen to review what was read automatically from a plot plan before any
 * result is used: confidence of every proposed item, possible gaps, overlaps,
 * disconnected parts, segments through obstacles and unconfirmed start / muster
 * suggestions. Bulk accept / reject by confidence or by an area drawn on the
 * sheet. Results stay PROVISIONAL until the engineer marks the current model
 * version as checked; any later change makes them provisional again.
 */

type Kind = "edges" | "zones" | "locations" | "destinations";
const KINDS: { key: Kind; label: string }[] = [
  { key: "edges", label: "Route segments" },
  { key: "zones", label: "Outlines (obstacles, areas)" },
  { key: "locations", label: "Start points" },
  { key: "destinations", label: "Muster points" },
];
const HIGH = 0.75;
const MEDIUM = 0.5;

function confColor(status: Status | undefined, conf: number): string {
  if (status === "rejected") return "#94A3B8";
  if (status === "confirmed" || status === undefined) return "#0F766E";
  return conf >= HIGH ? "#0284C7" : conf >= MEDIUM ? "#D97706" : "#DC2626";
}
const SEV: Record<IssueSeverity, { tone: "bad" | "warn" | "slate"; label: string; color: string; icon: JSX.Element }> = {
  blocker: { tone: "bad", label: "Must fix", color: "#DC2626", icon: <XCircle size={14} className="text-bad shrink-0 mt-0.5" /> },
  review: { tone: "warn", label: "To review", color: "#D97706", icon: <AlertTriangle size={14} className="text-amber-600 shrink-0 mt-0.5" /> },
  info: { tone: "slate", label: "For information", color: "#64748B", icon: <Info size={14} className="text-slate-500 shrink-0 mt-0.5" /> },
};

const inRect = (x: number, y: number, r: number[]) =>
  x >= Math.min(r[0], r[2]) && x <= Math.max(r[0], r[2]) && y >= Math.min(r[1], r[3]) && y <= Math.max(r[1], r[3]);

function centroid(pts: number[][]): [number, number] {
  const n = pts.length || 1;
  return [pts.reduce((s, p) => s + p[0], 0) / n, pts.reduce((s, p) => s + p[1], 0) / n];
}

/** Client-side preview of what a bulk action will touch (mirrors the server filter). */
function countMatches(m: DrawingModel, kinds: Kind[], minC: number | null, maxC: number | null, rect: number[] | null): Record<Kind, number> {
  const nodes = new Map(m.nodes.map((n) => [n.id, n]));
  const ok = (st: Status | undefined, c: number, xy: [number, number] | null) =>
    st === "proposed" && (minC === null || c >= minC) && (maxC === null || c < maxC) && (!rect || (xy !== null && inRect(xy[0], xy[1], rect)));
  const out: Record<Kind, number> = { edges: 0, zones: 0, locations: 0, destinations: 0 };
  if (kinds.includes("edges")) for (const e of m.edges) {
    const a = nodes.get(e.a), b = nodes.get(e.b);
    if (!a || !b) continue;
    if (ok(e.status, e.confidence, [a.x, a.y]) && (!rect || inRect(b.x, b.y, rect))) out.edges++;
  }
  if (kinds.includes("zones")) for (const z of m.zones) if (ok(z.status ?? "confirmed", z.confidence, z.points.length >= 3 ? centroid(z.points) : null)) out.zones++;
  if (kinds.includes("locations")) for (const l of m.locations) if (ok(l.status ?? "confirmed", l.confidence ?? 1, [l.x, l.y])) out.locations++;
  if (kinds.includes("destinations")) for (const d of m.destinations) if (ok(d.status ?? "confirmed", d.confidence ?? 1, [d.x, d.y])) out.destinations++;
  return out;
}

export default function Verification() {
  const st = useStore();
  const { projectId, drawing, model, version } = st;
  const [v, setV] = useState<V | null>(null);
  const [action, setAction] = useState<"accept" | "reject">("accept");
  const [band, setBand] = useState<"high" | "medium_up" | "low" | "any">("high");
  const [kinds, setKinds] = useState<Kind[]>(["edges", "zones", "locations", "destinations"]);
  const [rect, setRect] = useState<number[] | null>(null);
  const [drawMode, setDrawMode] = useState(false);
  const [focus, setFocus] = useState<CheckIssue | null>(null);
  const [note, setNote] = useState("");
  const [ack, setAck] = useState(false);
  const [showSev, setShowSev] = useState<Record<IssueSeverity, boolean>>({ blocker: true, review: true, info: false });

  const page = drawing?.pages[drawing.page_index];
  const W = page?.width || 1000, H = page?.height || 700;
  const [vb, setVb] = useState<[number, number, number, number]>([0, 0, W, H]);
  useEffect(() => { setVb([0, 0, W, H]); }, [W, H, drawing?.id]);

  const load = useCallback(async () => {
    if (!projectId || !drawing) return;
    const r = await guard(() => api.verification(projectId, drawing.id));
    if (r) setV(r);
  }, [projectId, drawing?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, [load, version]);

  const ensureSaved = async () => !st.dirty || (await st.saveModel("Saved before the drawing check"));
  const after = async () => { await st.reloadModel(); await load(); };

  const conf = band === "high" ? { min: HIGH, max: null } : band === "medium_up" ? { min: MEDIUM, max: null }
    : band === "low" ? { min: null, max: MEDIUM } : { min: null, max: null };
  const matches = useMemo(() => model ? countMatches(model, kinds, conf.min, conf.max, rect) : null,
    [model, kinds, conf.min, conf.max, rect]);
  const matchTotal = matches ? (Object.values(matches) as number[]).reduce((a, b) => a + b, 0) : 0;

  const bulk = async (body: BulkRequest, okMsg?: string) => {
    if (!projectId || !drawing || !(await ensureSaved())) return;
    const r = await guard(() => api.bulkReview(projectId, drawing.id, { ...body, version: useStore.getState().version }), okMsg);
    if (r) await after();
    return r;
  };
  const applyBulk = async () => {
    const r = await bulk({ action, kinds, min_confidence: conf.min, max_confidence: conf.max, rect });
    if (r) st.toast("ok", `${action === "accept" ? "Accepted" : "Rejected"} ${r.changed.total} item(s)`);
  };
  const readDrawing = async () => {
    if (!projectId || !drawing || !(await ensureSaved())) return;
    if (model && (model.edges.length || model.locations.length) &&
      !confirm("Read the drawing again? Proposed items from the last reading are replaced; confirmed items are kept.")) return;
    const r = await guard(() => api.readPlotPlan(projectId, drawing.id), "Drawing read – everything found is PROPOSED until you accept it");
    if (r) await after();
  };
  const joinPoints = async () => {
    if (!projectId || !drawing || !(await ensureSaved())) return;
    const r = await guard(() => api.connectPoints(projectId, drawing.id), "Start and muster points joined to the routes (proposed)");
    if (r) await after();
  };
  const signOff = async () => {
    if (!projectId || !drawing || !v || !(await ensureSaved())) return;
    const r = await guard(() => api.verifyDrawing(projectId, drawing.id, { note, acknowledge_review_items: ack, version: useStore.getState().version }),
      "Drawing marked as checked for this model version");
    if (r) { setAck(false); await after(); }
  };

  // ------------------------------------------------------------------ canvas
  const svgRef = useRef<SVGSVGElement>(null);
  const drag = useRef<{ start: [number, number]; vb: [number, number, number, number]; mode: "pan" | "rect" } | null>(null);
  const toPage = (e: { clientX: number; clientY: number }): [number, number] => {
    const svg = svgRef.current;
    if (!svg) return [0, 0];
    const pt = svg.createSVGPoint();
    pt.x = e.clientX; pt.y = e.clientY;
    const p = pt.matrixTransform(svg.getScreenCTM()!.inverse());
    return [p.x, p.y];
  };
  const onDown = (e: React.MouseEvent) => {
    const p = toPage(e);
    drag.current = { start: p, vb, mode: drawMode ? "rect" : "pan" };
    if (drawMode) setRect([p[0], p[1], p[0], p[1]]);
  };
  const onMove = (e: React.MouseEvent) => {
    const d = drag.current;
    if (!d) return;
    if (d.mode === "rect") { const p = toPage(e); setRect([d.start[0], d.start[1], p[0], p[1]]); return; }
    const svg = svgRef.current!;
    const k = d.vb[2] / svg.clientWidth;
    const mx = e.movementX * k, my = e.movementY * k;
    setVb((c) => [c[0] - mx, c[1] - my, c[2], c[3]]);
  };
  const onUp = () => {
    if (drag.current?.mode === "rect") setDrawMode(false);
    drag.current = null;
  };
  const onWheel = (e: React.WheelEvent) => {
    const [px, py] = toPage(e);
    const f = e.deltaY > 0 ? 1.2 : 1 / 1.2;
    const w = Math.min(W * 2, Math.max(W / 60, vb[2] * f)), h = w * (vb[3] / vb[2]);
    setVb([px - (px - vb[0]) * (w / vb[2]), py - (py - vb[1]) * (h / vb[3]), w, h]);
  };
  const zoomTo = (xy: number[]) => {
    const w = W / 6, h = w * (H / W);
    setVb([xy[0] - w / 2, xy[1] - h / 2, w, h]);
  };
  const r0 = vb[2] / 180; // marker size follows the zoom

  const nodes = useMemo(() => new Map((model?.nodes || []).map((n) => [n.id, n])), [model]);
  const focusIds = new Set(focus?.element_ids || []);

  if (!drawing) return <NeedDrawing><div /></NeedDrawing>;
  const gate = v?.drawing_check;
  const issues = (v?.issues || []).filter((i) => showSev[i.severity]);
  const S = v?.summary;
  const reading = v?.reading;

  return (
    <NeedDrawing>
      <PageHeader title="Drawing Check"
        subtitle="Review what was read from the plot plan before using any result. Nothing read automatically is used in a final result until you accept it here and mark the drawing as checked."
        actions={<>
          <Button icon={<ScanSearch size={14} />} onClick={readDrawing} disabled={drawing.calibration.status === "uncalibrated"}
            title={drawing.calibration.status === "uncalibrated" ? "Set the drawing scale first" : undefined}>Read drawing</Button>
          <Button icon={<Link2 size={14} />} onClick={joinPoints}>Join points to routes</Button>
        </>} />

      {gate && (
        <div className={clsx("mb-4 rounded-xl border px-4 py-3 text-[13px] flex items-center gap-2",
          gate.status === "checked" ? "border-green-200 bg-green-50 text-green-900"
            : gate.status === "not_checked" ? "border-amber-300 bg-amber-50 text-amber-900" : "border-slate-200 bg-white text-slate-700")}>
          {gate.status === "checked" ? <CheckCircle2 size={16} /> : gate.status === "not_checked" ? <AlertTriangle size={16} /> : <Info size={16} />}
          {gate.status === "checked" && <span>Drawing checked for model version {gate.verified_model_version}{gate.verified_at ? ` on ${new Date(gate.verified_at).toLocaleString()}` : ""}{gate.verified_note ? ` – “${gate.verified_note}”` : ""}. Any change to the model makes results provisional again.</span>}
          {gate.status === "not_checked" && <span>Not checked for model version {gate.model_version}. Calculations on this drawing are marked PROVISIONAL and the revision cannot be approved.</span>}
          {gate.status === "not_required" && <span>This model was drawn by hand, so no drawing check is required. You can still use this screen to look for gaps and overlaps.</span>}
        </div>
      )}
      {st.dirty && <p className="mb-3 text-[12px] text-amber-700">You have unsaved edits. They are saved before any action on this screen.</p>}

      <div className="grid grid-cols-1 2xl:grid-cols-[1fr_440px] gap-4">
        {/* ----------------------------------------------------------- sheet */}
        <Card pad={false} title="Sheet" sub="Scroll to zoom, drag to pan. Colours show review status and confidence."
          actions={<div className="flex gap-1.5">
            <Button size="sm" variant={drawMode ? "teal" : "outline"} icon={<SquareDashedMousePointer size={13} />} onClick={() => setDrawMode(!drawMode)}>
              {drawMode ? "Drag on the sheet…" : "Select area"}</Button>
            {rect && <Button size="sm" variant="ghost" onClick={() => setRect(null)}>Clear area</Button>}
            <Button size="sm" variant="ghost" icon={<Maximize size={13} />} onClick={() => setVb([0, 0, W, H])}>Fit</Button>
          </div>}>
          <div className="relative bg-slate-100" style={{ height: "68vh" }}>
            <svg ref={svgRef} viewBox={vb.join(" ")} className={clsx("w-full h-full select-none", drawMode ? "cursor-crosshair" : "cursor-grab")}
              onMouseDown={onDown} onMouseMove={onMove} onMouseUp={onUp} onMouseLeave={onUp} onWheel={onWheel}>
              <image href={api.pngUrl(projectId!, drawing.id, 100, drawing.page_index)} x={0} y={0} width={W} height={H} opacity={0.5} preserveAspectRatio="none" />
              {model?.zones.filter((z) => z.status !== "rejected").map((z) => {
                const c = z.kind === "obstacle" ? "#DC2626" : z.kind === "restricted" ? "#EA580C" : z.kind.startsWith("walkable") ? "#16A34A" : "#7C3AED";
                return <polygon key={z.id} points={z.points.map((p) => p.join(",")).join(" ")} fill={c} fillOpacity={z.kind.startsWith("walkable") ? 0.06 : 0.12}
                  stroke={focusIds.has(z.id) ? "#111827" : c} strokeWidth={focusIds.has(z.id) ? 3 : 1} vectorEffect="non-scaling-stroke"
                  strokeDasharray={z.status === "proposed" ? "4 3" : undefined}><title>{`${z.kind} ${z.label} · ${z.status ?? "confirmed"} · confidence ${z.confidence.toFixed(2)}`}</title></polygon>;
              })}
              {model?.edges.map((e) => {
                const a = nodes.get(e.a), b = nodes.get(e.b);
                if (!a || !b) return null;
                const pts = [[a.x, a.y], ...e.points, [b.x, b.y]];
                const col = confColor(e.status, e.confidence);
                return <polyline key={e.id} points={pts.map((p) => p.join(",")).join(" ")} fill="none" stroke={focusIds.has(e.id) ? "#111827" : col}
                  strokeWidth={focusIds.has(e.id) ? 5 : e.status === "rejected" ? 1.5 : 3} vectorEffect="non-scaling-stroke" strokeLinecap="round"
                  strokeDasharray={e.status === "proposed" ? "6 4" : e.status === "rejected" ? "2 4" : undefined}
                  opacity={e.status === "rejected" ? 0.6 : 0.95}>
                  <title>{`${e.id} · ${e.kind} · ${e.status} · confidence ${e.confidence.toFixed(2)}${e.label ? " · " + e.label : ""}`}</title></polyline>;
              })}
              {model?.locations.map((l) => {
                const col = confColor(l.status, l.confidence ?? 1);
                return <circle key={l.id} cx={l.x} cy={l.y} r={r0 * (focusIds.has(l.id) ? 1.8 : 1)} fill={l.status === "proposed" ? "white" : "#1D4ED8"} stroke={l.status === "proposed" ? col : "#1D4ED8"}
                  strokeWidth={2} vectorEffect="non-scaling-stroke" opacity={l.status === "rejected" ? 0.35 : 1}>
                  <title>{`Start: ${l.name} · ${l.status ?? "confirmed"}${l.reason ? " · " + l.reason : ""}`}</title></circle>;
              })}
              {model?.destinations.map((d) => {
                const col = confColor(d.status, d.confidence ?? 1);
                const s = r0 * 2.2;
                return <rect key={d.id} x={d.x - s / 2} y={d.y - s / 2} width={s} height={s} fill={d.status === "proposed" ? "white" : "#15803D"} stroke={d.status === "proposed" ? col : "#15803D"}
                  strokeWidth={2} vectorEffect="non-scaling-stroke" opacity={d.status === "rejected" ? 0.35 : 1}>
                  <title>{`Muster: ${d.name} · ${d.status ?? "confirmed"}${d.reason ? " · " + d.reason : ""}`}</title></rect>;
              })}
              {issues.filter((i) => i.at).map((i) => (
                <circle key={i.id} cx={i.at![0]} cy={i.at![1]} r={r0 * (focus?.id === i.id ? 3 : 1.6)} fill="none" stroke={SEV[i.severity].color}
                  strokeWidth={focus?.id === i.id ? 3 : 2} vectorEffect="non-scaling-stroke" className="cursor-pointer"
                  onMouseDown={(e) => e.stopPropagation()} onClick={() => setFocus(i)}><title>{i.message}</title></circle>
              ))}
              {rect && <rect x={Math.min(rect[0], rect[2])} y={Math.min(rect[1], rect[3])} width={Math.abs(rect[2] - rect[0])} height={Math.abs(rect[3] - rect[1])}
                fill="#0EA5E9" fillOpacity={0.08} stroke="#0284C7" strokeWidth={1.5} strokeDasharray="5 3" vectorEffect="non-scaling-stroke" />}
            </svg>
            <div className="absolute left-3 bottom-3 bg-white/90 rounded-lg shadow px-3 py-2 text-[11px] text-slate-700 space-y-0.5">
              <div className="flex items-center gap-2"><span className="w-5 h-0.5 bg-[#0F766E] inline-block" />Accepted</div>
              <div className="flex items-center gap-2"><span className="w-5 border-t-2 border-dashed border-[#0284C7] inline-block" />Proposed, high confidence (≥ {HIGH})</div>
              <div className="flex items-center gap-2"><span className="w-5 border-t-2 border-dashed border-[#D97706] inline-block" />Proposed, medium ({MEDIUM}–{HIGH})</div>
              <div className="flex items-center gap-2"><span className="w-5 border-t-2 border-dashed border-[#DC2626] inline-block" />Proposed, low (&lt; {MEDIUM})</div>
              <div className="flex items-center gap-2"><span className="w-5 border-t-2 border-dotted border-slate-400 inline-block" />Rejected</div>
              <div className="flex items-center gap-2"><span className="w-2.5 h-2.5 rounded-full border-2 border-[#1D4ED8] inline-block" />Start point <span className="w-2.5 h-2.5 border-2 border-[#15803D] inline-block ml-2" />Muster point (hollow = suggested)</div>
            </div>
          </div>
        </Card>

        {/* -------------------------------------------------------- side bar */}
        <div className="space-y-4">
          <Card title="What was read" sub={reading ? `Mode: ${reading.mode === "green_routes" ? "escape routes drawn in green" : "roads from parallel lines"}` : "Use “Read drawing” to read the plot plan"}>
            {reading?.notes?.length > 0 && <ul className="text-[12px] text-slate-700 space-y-0.5 mb-2">{reading.notes.map((n: string, i: number) => <li key={i}>• {n}</li>)}</ul>}
            {v?.scale && (
              <p className="text-[12px] mb-2">
                <span className="font-medium">Scale cross-check: </span>
                {v.scale.status === "agree" && <Badge tone="ok">sources agree</Badge>}
                {v.scale.status === "disagree" && <Badge tone="bad">sources disagree</Badge>}
                {v.scale.status === "single_source" && <Badge tone="warn">one source only</Badge>}
                {v.scale.status === "none" && <Badge tone="warn">no scale found</Badge>}
                {v.scale.issues?.length > 0 && <span className="block text-[11px] text-red-700 mt-1">{v.scale.issues.join("; ")}</span>}
              </p>
            )}
            {S && (
              <table className="w-full text-[12px]">
                <thead><tr className="text-slate-500 text-left"><th className="font-medium py-1">Item</th><th className="font-medium">Accepted</th><th className="font-medium">Proposed (high / med / low)</th><th className="font-medium">Rejected</th></tr></thead>
                <tbody>
                  {KINDS.map(({ key, label }) => (
                    <tr key={key} className="border-t border-slate-100">
                      <td className="py-1">{label}</td><td>{S[key].confirmed}</td>
                      <td>{S[key].proposed} <span className="text-slate-500">({S[key].proposed_by_confidence.high} / {S[key].proposed_by_confidence.medium} / {S[key].proposed_by_confidence.low})</span></td>
                      <td>{S[key].rejected}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Card>

          <Card title="Bulk review" sub="Accept or reject many proposed items at once. Filters combine.">
            <div className="grid grid-cols-2 gap-2 mb-2">
              <Field label="Action"><Select value={action} onChange={(x) => setAction(x as any)} options={[{ value: "accept", label: "Accept" }, { value: "reject", label: "Reject" }]} /></Field>
              <Field label="Confidence"><Select value={band} onChange={(x) => setBand(x as any)} options={[
                { value: "high", label: `High (≥ ${HIGH})` }, { value: "medium_up", label: `Medium and high (≥ ${MEDIUM})` },
                { value: "low", label: `Low only (< ${MEDIUM})` }, { value: "any", label: "Any confidence" }]} /></Field>
            </div>
            <div className="grid grid-cols-2 gap-1 mb-2 text-[12px]">
              {KINDS.map(({ key, label }) => (
                <label key={key} className="flex items-center gap-1.5">
                  <input type="checkbox" checked={kinds.includes(key)} onChange={(e) => setKinds(e.target.checked ? [...kinds, key] : kinds.filter((k) => k !== key))} />{label}
                </label>
              ))}
            </div>
            <p className="text-[12px] text-slate-600 mb-2">
              Area: {rect ? <>selected on the sheet <button className="underline" onClick={() => setRect(null)}>clear</button></> : <>whole sheet (use “Select area” to limit)</>}
            </p>
            <div className="flex items-center gap-2">
              <Button variant={action === "accept" ? "teal" : "danger"} onClick={applyBulk} disabled={!matchTotal}>
                {action === "accept" ? "Accept" : "Reject"} {matchTotal} item(s)</Button>
              {matches && <span className="text-[11px] text-slate-500">{matches.edges} segments, {matches.zones} outlines, {matches.locations} starts, {matches.destinations} musters</span>}
            </div>
          </Card>

          {v && v.suggestions.length > 0 && (
            <Card title={`Suggested start and muster points (${v.suggestions.length})`} sub="Suggestions are never used until you accept them.">
              <div className="max-h-64 overflow-auto divide-y divide-slate-100 text-[12px]">
                {v.suggestions.map((s) => (
                  <div key={s.id} className="py-1.5 flex items-start gap-2">
                    <span className="mt-0.5">{s.type === "location" ? "●" : "■"}</span>
                    <div className="flex-1 min-w-0">
                      <div className="font-medium truncate">{s.name} <Badge tone={s.band === "high" ? "teal" : s.band === "medium" ? "warn" : "bad"}>{s.confidence.toFixed(2)}</Badge></div>
                      <div className="text-slate-500 truncate" title={s.reason}>{s.reason}</div>
                    </div>
                    <Button size="sm" variant="ghost" icon={<Crosshair size={12} />} onClick={() => zoomTo([s.x, s.y])} />
                    <Button size="sm" variant="ghost" onClick={() => bulk({ action: "accept", ids: [s.id], kinds: [s.type === "location" ? "locations" : "destinations"] })}>Accept</Button>
                    <Button size="sm" variant="ghost" onClick={() => bulk({ action: "reject", ids: [s.id], kinds: [s.type === "location" ? "locations" : "destinations"] })}>Reject</Button>
                  </div>
                ))}
              </div>
            </Card>
          )}

          <Card title="Things to look at" sub={v ? `${v.issue_counts.blocker} must fix · ${v.issue_counts.review} to review · ${v.issue_counts.info} for information` : undefined}
            actions={<div className="flex gap-1">{(Object.keys(SEV) as IssueSeverity[]).map((k) => (
              <button key={k} onClick={() => setShowSev({ ...showSev, [k]: !showSev[k] })}
                className={clsx("text-[11px] px-2 py-0.5 rounded-full border", showSev[k] ? "bg-slate-800 text-white border-slate-800" : "text-slate-500 border-slate-300")}>{SEV[k].label}</button>))}</div>}>
            {issues.length === 0 ? <p className="text-[12px] text-slate-500">Nothing in the selected groups.</p> : (
              <div className="max-h-72 overflow-auto space-y-1">
                {issues.map((i) => (
                  <button key={i.id} onClick={() => { setFocus(i); if (i.at) zoomTo(i.at); }}
                    className={clsx("w-full text-left flex items-start gap-2 rounded-lg px-2 py-1.5 text-[12px] hover:bg-slate-50", focus?.id === i.id && "bg-slate-100")}>
                    {SEV[i.severity].icon}<span className="flex-1">{i.message}</span>
                  </button>
                ))}
              </div>
            )}
            {focus && focus.element_ids.length > 0 && (focus.kind === "overlap" || focus.kind === "possible_gap" || focus.kind === "outline_on_route") && (
              <div className="mt-2 pt-2 border-t border-slate-100 flex flex-wrap gap-1.5 text-[12px] items-center">
                <span className="text-slate-500">Selected:</span>
                {focus.kind === "overlap" && <Button size="sm" variant="ghost" onClick={() => bulk({ action: "reject", ids: [focus.element_ids[1]], kinds: ["edges"], only_proposed: false }, "Second segment rejected")}>Reject the second segment</Button>}
                {focus.kind === "outline_on_route" && <>
                  <Button size="sm" variant="ghost" onClick={() => bulk({ action: "reject", ids: focus.element_ids, kinds: ["zones"] }, "Outline set aside")}>Not an obstacle</Button>
                </>}
                {focus.kind === "possible_gap" && <span className="text-slate-500">Join it in the Escape Route Editor if people can walk across.</span>}
              </div>
            )}
          </Card>

          <Card title="Sign off" sub="Marks this model version as checked. Results stay PROVISIONAL until you do.">
            {v && !v.can_verify && <ul className="text-[12px] text-red-700 mb-2 space-y-0.5">{v.issues.filter((i) => i.severity === "blocker").map((i) => <li key={i.id}>• {i.message}</li>)}</ul>}
            <textarea className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-[13px] mb-2" rows={2} placeholder="Note for the record (who checked, what was looked at)"
              value={note} onChange={(e) => setNote(e.target.value)} />
            {v?.needs_acknowledgement && (
              <label className="flex items-start gap-2 text-[12px] mb-2">
                <input type="checkbox" className="mt-0.5" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                <span>I have looked at the {v.issue_counts.review} item(s) to review and they are acceptable (a note is required).</span>
              </label>
            )}
            <Button variant="primary" icon={<ShieldCheck size={14} />} onClick={signOff}
              disabled={!v || !v.can_verify || (v.needs_acknowledgement && (!ack || !note.trim())) || gate?.status === "checked"}>
              {gate?.status === "checked" ? "Already checked" : "Mark drawing checked"}</Button>
          </Card>
        </div>
      </div>
    </NeedDrawing>
  );
}
