import { ArrowRight, CheckCircle2, GitCompareArrows, TrendingDown, TrendingUp, XOctagon } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Card, Empty, Field, NeedDrawing, PageHeader, Select, Stat } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";

const IMPACT: Record<string, ["ok" | "warn" | "bad" | "slate" | "blue", string]> = {
  increased: ["bad", "Increased"], decreased: ["ok", "Decreased"], unchanged: ["slate", "Unchanged"],
  became_inaccessible: ["bad", "Became inaccessible"], newly_accessible: ["ok", "Newly accessible"],
  still_inaccessible: ["bad", "No route (both)"], new_location: ["blue", "New location"], location_removed: ["slate", "Removed"],
};

export default function Revisions() {
  const st = useStore();
  const { drawings, drawing, projectId, project } = st;
  const [base, setBase] = useState("");
  const [rev, setRev] = useState("");
  const [cmp, setCmp] = useState<any>(null);
  const [hist, setHist] = useState<any[]>([]);
  const [opacity, setOpacity] = useState(0.9);
  const [zoom, setZoom] = useState(1);
  const [sel, setSel] = useState<string | null>(null);

  useEffect(() => {
    if (!drawing) return;
    if (drawing.parent_id) { setBase(drawing.parent_id); setRev(drawing.id); return; }
    const child = drawings.find((d) => d.parent_id === drawing.id);
    if (child) { setBase(drawing.id); setRev(child.id); return; }
    const idx = drawings.findIndex((d) => d.id === drawing.id);
    if (idx > 0) { setBase(drawings[idx - 1].id); setRev(drawing.id); }
    else { setBase(drawing.id); setRev(drawings[idx + 1]?.id || ""); }
  }, [drawing?.id, drawings.length]);
  useEffect(() => { if (projectId) api.comparisons(projectId).then(setHist).catch(() => undefined); }, [projectId, cmp?.id]);

  const run = async () => {
    if (!projectId || !base || !rev) return;
    if (st.dirty && !(await st.saveModel())) return;
    const r = await guard(() => api.compare(projectId, base, rev), "Revision comparison complete – affected routes recalculated");
    if (r) setCmp(r);
  };
  const cs = cmp?.results.summary;
  const colors = cmp?.colors || project?.settings.diff_colors;
  const z = cmp?.visual.zoom || 100 / 72;
  const row = cmp?.results.rows.find((r: any) => r.location_id === sel);
  const opts = drawings.map((d) => ({ value: d.id, label: `Rev ${d.revision_label} · ${d.filename}` }));

  return (
    <NeedDrawing>
      <PageHeader title="Revision Comparison" subtitle="Align two drawing revisions, identify geometric changes and quantify the impact on every escape route."
        actions={<>
          <Field label="Existing / base" className="w-64"><Select value={base} onChange={setBase} options={[{ value: "", label: "— select —" }, ...opts]} /></Field>
          <ArrowRight size={16} className="text-slate-400 mt-5" />
          <Field label="Revised" className="w-64"><Select value={rev} onChange={setRev} options={[{ value: "", label: "— select —" }, ...opts]} /></Field>
          <Button variant="primary" className="mt-5" icon={<GitCompareArrows size={14} />} disabled={!base || !rev || base === rev} onClick={run}>Compare &amp; recalculate</Button>
        </>} />
      {!cmp ? (
        <Card>
          <Empty icon={<GitCompareArrows />} title="No comparison loaded">Select an existing and a revised drawing and run the comparison. Both drawings need a confirmed calibration.
            {hist.length > 0 && (
              <div className="mt-4 text-left space-y-1">
                {hist.slice(0, 8).map((h) => (
                  <button key={h.id} className="block w-full text-[12px] text-left px-3 py-1.5 rounded-lg hover:bg-slate-50 border" onClick={async () => setCmp(await api.comparison(projectId!, h.id))}>
                    Rev {h.base.revision_label} → Rev {h.revised.revision_label} · {new Date(h.created_at).toLocaleString()} · {h.summary.increased} increased, {h.summary.became_inaccessible} inaccessible
                  </button>
                ))}
              </div>
            )}
          </Empty>
        </Card>
      ) : (
        <div className="space-y-4">
          <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
            <Stat label="Time increased" value={cs.increased} tone={cs.increased ? "bad" : "ok"} icon={<TrendingUp size={14} />} />
            <Stat label="Time decreased" value={cs.decreased} tone="ok" icon={<TrendingDown size={14} />} />
            <Stat label="Became inaccessible" value={cs.became_inaccessible} tone={cs.became_inaccessible ? "bad" : "ok"} icon={<XOctagon size={14} />} />
            <Stat label="Newly exceeding criteria" value={cs.newly_exceeding_criteria} tone={cs.newly_exceeding_criteria ? "bad" : "ok"} />
            <Stat label="Affected personnel" value={cs.affected_personnel} tone="warn" />
            <Stat label="Segments +/−/~" value={`${cmp.network.summary.added}/${cmp.network.summary.removed}/${cmp.network.summary.modified}`} />
          </div>
          <div className="grid grid-cols-1 2xl:grid-cols-[1fr_520px] gap-4">
            <Card title={`Visual comparison · Rev ${cmp.base.revision_label} → Rev ${cmp.revised.revision_label}`}
              sub={`Registration: ${cmp.visual.registration.method} · quality ${cmp.visual.registration.quality}${cmp.visual.registration.inliers ? ` · ${cmp.visual.registration.inliers} inliers` : ""}`}
              actions={<>
                <span className="text-[11px] text-slate-500">overlay</span><input type="range" min={0} max={1} step={0.05} value={opacity} onChange={(e) => setOpacity(+e.target.value)} />
                <span className="text-[11px] text-slate-500 ml-2">zoom</span><input type="range" min={0.5} max={3} step={0.1} value={zoom} onChange={(e) => setZoom(+e.target.value)} />
              </>} pad={false}>
              <div className="flex gap-3 px-4 py-2 text-[11px] border-b">
                {(["added", "removed", "modified", "unchanged"] as const).map((k) => <span key={k} className="flex items-center gap-1"><span className="w-3 h-3 rounded-sm" style={{ background: colors[k] }} />{k === "added" ? "new geometry" : k}</span>)}
                {row && <span className="ml-auto flex items-center gap-3"><span className="flex items-center gap-1"><span className="w-5 border-t-2 border-dashed border-red-500" />previous route</span><span className="flex items-center gap-1"><span className="w-5 border-t-2 border-blue-600" />revised route</span></span>}
              </div>
              <div className="overflow-auto h-[560px] bg-slate-100">
                <div className="relative origin-top-left" style={{ width: cmp.visual.width * zoom, height: cmp.visual.height * zoom }}>
                  <img src={api.pngUrl(projectId!, cmp.base.id, 100)} className="absolute inset-0 w-full h-full opacity-30" />
                  <img src={api.overlayUrl(projectId!, cmp.id)} className="absolute inset-0 w-full h-full" style={{ opacity }} />
                  <svg className="absolute inset-0 w-full h-full" viewBox={`0 0 ${cmp.visual.width} ${cmp.visual.height}`}>
                    {cmp.network.zones.filter((zn: any) => zn.cls !== "removed").map((zn: any) => (
                      <polygon key={zn.id} points={zn.points.map((p: number[]) => `${p[0] * z},${p[1] * z}`).join(" ")} fill={colors.added} fillOpacity={0.12} stroke={colors.added} strokeDasharray="4 3" />
                    ))}
                    {row?.route_previous && <polyline points={row.route_previous.map((p: number[]) => `${p[0] * z},${p[1] * z}`).join(" ")} fill="none" stroke="#DC2626" strokeWidth={4} strokeDasharray="10 6" />}
                    {row?.route_revised && <polyline points={row.route_revised.map((p: number[]) => `${p[0] * z},${p[1] * z}`).join(" ")} fill="none" stroke="#2563EB" strokeWidth={4} opacity={0.85} />}
                  </svg>
                </div>
              </div>
            </Card>
            <Card title="Geometry & network changes" pad={false}>
              <div className="max-h-[612px] overflow-auto">
                <table className="tbl">
                  <thead><tr><th>Element</th><th>ID</th><th>Change</th><th>Detail</th></tr></thead>
                  <tbody>
                    {cmp.network.edges.filter((e: any) => e.cls !== "unchanged").map((e: any) => (
                      <tr key={`e${e.id}`}><td>segment</td><td className="font-mono text-[11px]">{e.id}</td><td><ClsBadge c={e.cls} colors={colors} /></td><td>{e.kind} {e.changes?.join(", ")}</td></tr>
                    ))}
                    {cmp.network.zones.map((zn: any) => <tr key={`z${zn.id}`}><td>zone</td><td className="font-mono text-[11px]">{zn.id}</td><td><ClsBadge c={zn.cls} colors={colors} /></td><td>{zn.kind} {zn.label}</td></tr>)}
                    {cmp.network.destinations.filter((d: any) => d.cls !== "unchanged").map((d: any) => <tr key={`d${d.id}`}><td>destination</td><td className="font-mono text-[11px]">{d.id}</td><td><ClsBadge c={d.cls} colors={colors} /></td><td>{d.name} {d.changes?.join(", ")}</td></tr>)}
                    {cmp.network.nodes.map((n: any) => <tr key={`n${n.id}`}><td>node</td><td className="font-mono text-[11px]">{n.id}</td><td><ClsBadge c={n.cls} colors={colors} /></td><td>{n.changes?.join(", ")}</td></tr>)}
                  </tbody>
                </table>
                <div className="p-3 text-[11px] text-slate-500">Image regions: {cmp.visual.regions.filter((r: any) => r.cls === "added").length} added, {cmp.visual.regions.filter((r: any) => r.cls === "removed").length} removed, {cmp.visual.regions.filter((r: any) => r.cls === "modified").length} modified.</div>
              </div>
            </Card>
          </div>
          <Card title="Before-and-after escape route results" sub="Click a row to show previous and revised routes on the comparison"
            actions={drawings.find((d) => d.id === cmp.revised.id)?.status !== "approved" && (
              <Button size="sm" variant="teal" icon={<CheckCircle2 size={13} />} onClick={async () => {
                const r = await guard(() => api.approve(projectId!, cmp.revised.id), `Rev ${cmp.revised.revision_label} approved – navigation graph rebuilt and routes recalculated`);
                if (r) await st.openProject(projectId, cmp.revised.id);
              }}>Approve revised layout</Button>)} pad={false}>
            <div className="overflow-auto">
              <table className="tbl">
                <thead><tr><th>Location</th><th className="text-right">Pers.</th><th className="text-right">Prev. dist m</th><th className="text-right">Rev. dist m</th><th className="text-right">Prev. time s</th><th className="text-right">Rev. time s</th><th className="text-right">Δ s</th><th className="text-right">Δ %</th><th>Destination</th><th>Impact</th><th>Reason for change</th></tr></thead>
                <tbody>{cmp.results.rows.map((r: any) => {
                  const [tone, label] = IMPACT[r.impact] || ["slate", r.impact];
                  return (
                    <tr key={r.location_id} className={`cursor-pointer ${sel === r.location_id ? "[&>td]:bg-teal-50" : ""}`} onClick={() => setSel(sel === r.location_id ? null : r.location_id)}>
                      <td className="font-medium text-navy">{r.name}</td><td className="num">{r.personnel}</td>
                      <td className="num">{fmt(r.previous_distance_m)}</td><td className="num">{fmt(r.revised_distance_m)}</td>
                      <td className="num">{fmt(r.previous_time_s)}</td><td className="num font-semibold">{fmt(r.revised_time_s)}</td>
                      <td className={`num ${r.delta_time_s > 0 ? "text-bad" : r.delta_time_s < 0 ? "text-ok" : ""}`}>{r.delta_time_s !== undefined ? `${r.delta_time_s > 0 ? "+" : ""}${r.delta_time_s.toFixed(1)}` : "–"}</td>
                      <td className="num">{r.pct_change !== undefined && r.pct_change !== null ? `${r.pct_change > 0 ? "+" : ""}${r.pct_change.toFixed(1)}%` : "–"}</td>
                      <td className="text-[11px]">{r.previous_destination === r.revised_destination ? r.revised_destination || "–" : `${r.previous_destination || "–"} → ${r.revised_destination || "–"}`}</td>
                      <td><Badge tone={tone as any}>{label}</Badge></td>
                      <td className="text-[11px] text-slate-600 max-w-md">{r.reasons.length ? <ul>{r.reasons.map((x: string, i: number) => <li key={i}>• {x}</li>)}</ul> : "–"}</td>
                    </tr>
                  );
                })}</tbody>
              </table>
            </div>
          </Card>
        </div>
      )}
    </NeedDrawing>
  );
}

function ClsBadge({ c, colors }: { c: string; colors: any }) {
  return <span className="inline-block px-1.5 py-0.5 rounded text-[11px] font-medium text-white" style={{ background: colors[c] || "#94A3B8" }}>{c}</span>;
}
