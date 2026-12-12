import { AlertTriangle, Ban, Clock, GitBranch, History, Play, Route, Save, Users, XOctagon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import DrawingCanvas from "../components/DrawingCanvas";
import ResultsTable, { VerdictBadge } from "../components/ResultsTable";
import { Badge, Button, Card, Field, NeedDrawing, PageHeader, Select, Stat, StatusBadge, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";
import type { CalcRun, RunListItem, Settings } from "../lib/types";

function EscapeAnalysisCard({ run }: { run: CalcRun }) {
  const ea = run.escape_analysis!;
  const v = ea.verdicts;
  return (
    <Card title="Escape route analysis" className="mt-4"
      sub={`Locations: ${v.pass} pass · ${v.fail} fail · ${v.review} review · ${v.not_assessed} not assessed. Criteria are user inputs; EVAQ contains no regulatory values.`}>
      <div className="space-y-4 text-[12px]">
        {ea.areas.length > 0 && (
          <div>
            <div className="font-semibold text-navy mb-1">Areas – farthest credible occupied point</div>
            <table className="tbl">
              <thead><tr><th>Area</th><th>Category</th><th className="text-right">Points</th><th className="text-right">Worst s</th><th className="text-right">Worst m</th><th>Destination</th><th>Verdict</th><th>Reason</th></tr></thead>
              <tbody>{ea.areas.map((a) => (
                <tr key={a.area_id}><td><span className="font-mono text-[11px]">{a.area_id}</span> {a.name}</td><td>{a.category.replace("_", " ")} · {a.level}</td>
                  <td className="num">{a.points_sampled}{a.interior_points_beyond_snap ? ` (+${a.interior_points_beyond_snap} out of reach)` : ""}{a.points_without_clear_access ? ` (+${a.points_without_clear_access} no clear access)` : ""}</td>
                  <td className="num">{fmt(a.worst?.total_time_s)}</td><td className="num">{fmt(a.worst?.distance_m)}</td><td>{a.worst?.destination_name || "–"}</td>
                  <td><VerdictBadge v={a.assessment.verdict} /></td>
                  <td className="max-w-[420px]">{a.assessment.verdict === "pass" ? "" : a.assessment.reasons.map((t, i) => <div key={i}>• {t}</div>)}</td></tr>
              ))}</tbody>
            </table>
          </div>
        )}
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <div>
            <div className="font-semibold text-navy mb-1">Dead ends ({ea.dead_ends.length})</div>
            {ea.dead_ends.length ? (
              <table className="tbl">
                <thead><tr><th>ID</th><th>From</th><th>To branch point</th><th className="text-right">m</th><th>Occupied by</th></tr></thead>
                <tbody>{ea.dead_ends.map((b) => (
                  <tr key={b.id}><td>{b.id}</td><td>{b.tip}</td><td>{b.junction}</td><td className="num">{fmt(b.length_m)}</td>
                    <td>{b.occupied_by.map((o) => `${o.id} (${o.distance_to_junction_m.toFixed(1)} m)`).join(", ") || "–"}</td></tr>
                ))}</tbody>
              </table>
            ) : <span className="text-slate-500">None found.</span>}
          </div>
          <div>
            <div className="font-semibold text-navy mb-1">Single points of failure ({ea.single_points_of_failure.length})</div>
            {ea.single_points_of_failure.length ? (
              <table className="tbl">
                <thead><tr><th>Item</th><th>Type</th><th>Routes depending on it</th><th className="text-right">Persons</th></tr></thead>
                <tbody>{ea.single_points_of_failure.map((x) => (
                  <tr key={x.kind + x.id}><td className="font-mono text-[11px]">{x.id}</td><td>{x.type.replace("_", " ")}</td><td>{(x.used_by || []).join(", ")}</td><td className="num">{x.personnel}</td></tr>
                ))}</tbody>
              </table>
            ) : <span className="text-slate-500">None – every route has an alternative that shares no junction.</span>}
          </div>
        </div>
      </div>
    </Card>
  );
}

export default function Calculations() {
  const st = useStore();
  const { project, drawing, projectId, run, highlight } = st;
  const [sc, setSc] = useState<Settings | null>(null);
  const [closed, setClosed] = useState<string[]>([]);
  const [unavail, setUnavail] = useState<string[]>([]);
  const [closureMode, setClosureMode] = useState(false);
  const [runs, setRuns] = useState<RunListItem[]>([]);
  useEffect(() => { if (project) setSc(structuredClone(project.settings)); }, [project?.id, project?.updated_at]);
  useEffect(() => { if (projectId && drawing) api.runs(projectId, drawing.id, "calculation").then(setRuns).catch(() => undefined); }, [projectId, drawing?.id, run?.id]);

  const execute = async () => {
    if (!projectId || !drawing || !sc) return;
    if (st.dirty && !(await st.saveModel("Saved before calculation"))) return;
    const r = await guard(() => api.calculate(projectId, drawing.id, { settings: sc, closed_edges: closed, unavailable_destinations: unavail }), "Escape routes calculated");
    if (r) { st.setRun(r); st.setHighlight(undefined); }
  };
  const res = run?.results.find((r) => r.location_id === highlight);
  const s = run?.summary;
  const profiles = Object.values(project?.settings.speed_profiles || {});
  const scenario = closed.length || unavail.length;
  const upd = (f: (x: Settings) => void) => setSc((p) => { const n = structuredClone(p!); f(n); return n; });
  const edgeColors = useMemo(() => Object.fromEntries((res?.critical_edges || []).map((e) => [e, "#7C3AED"])), [res]);

  return (
    <NeedDrawing>
      <PageHeader title="Route Calculations" subtitle="Shortest valid escape routes on verified geometry, individual travel-time breakdown, alternatives, single-route dependency and closure scenarios."
        actions={<>
          {runs.length > 0 && (
            <div className="flex items-center gap-1.5"><History size={14} className="text-slate-500" />
              <select className="text-[13px] border border-slate-300 rounded-lg px-2 py-1.5" value={run?.id || ""} onChange={async (e) => { const r = await guard(() => api.run(projectId!, e.target.value)); if (r) st.setRun(r); }}>
                {runs.map((r) => <option key={r.id} value={r.id}>{new Date(r.created_at).toLocaleString()} {r.label ? `· ${r.label}` : ""}</option>)}
              </select>
            </div>
          )}
          <Button variant="primary" icon={<Play size={14} />} onClick={execute}>{scenario ? "Run closure scenario" : "Calculate all locations"}</Button>
        </>} />
      {run?.drawing_check?.status === "not_checked" && (
        <div className="mb-4 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-[13px] text-amber-900 flex items-center gap-2">
          <AlertTriangle size={16} className="shrink-0" />
          <span>These results are PROVISIONAL: the route network was read automatically and the drawing check is not complete for model version {run.drawing_check.model_version}.</span>
          <Link to="/verification" className="ml-auto underline font-medium whitespace-nowrap">Open Drawing Check</Link>
        </div>
      )}
      {sc && (
        <Card className="mb-4" title="Calculation basis" sub="Changes here apply to this run; save to make them project defaults"
          actions={<Button size="sm" icon={<Save size={13} />} onClick={async () => { await guard(() => api.saveSettings(projectId!, sc), "Saved as project defaults"); st.refreshProject(); }}>Save as defaults</Button>}>
          <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-7 gap-3 items-end">
            <Field label="Optimise for"><Select value={sc.objective} onChange={(v) => upd((x) => { x.objective = v as any; })} options={[{ value: "time", label: "Minimum travel time" }, { value: "distance", label: "Shortest distance" }]} /></Field>
            <Field label="Destination"><Select value={sc.destination_mode} onChange={(v) => upd((x) => { x.destination_mode = v as any; })} options={[{ value: "nearest", label: "Nearest valid" }, { value: "assigned", label: "User-assigned" }]} /></Field>
            <Field label="Speed profile"><Select value={sc.conditions.profile_override || ""} onChange={(v) => upd((x) => { x.conditions.profile_override = v || null; })} options={[{ value: "", label: "Per personnel category" }, ...profiles.map((p) => ({ value: p.id, label: p.name }))]} /></Field>
            <Field label="Criterion (s)"><input type="number" className="w-full border border-slate-300 rounded-lg px-2 py-1.5 text-[13px]" value={sc.criteria.max_travel_time_s ?? ""} onChange={(e) => upd((x) => { x.criteria.max_travel_time_s = e.target.value ? Number(e.target.value) : null; })} /></Field>
            <Toggle checked={sc.conditions.reduced_visibility} onChange={(v) => upd((x) => { x.conditions.reduced_visibility = v; })} label="Reduced visibility" />
            <Toggle checked={sc.delays.include_pre_movement} onChange={(v) => upd((x) => { x.delays.include_pre_movement = v; })} label="Pre-movement delays" />
            <Toggle checked={sc.include_proposed} onChange={(v) => upd((x) => { x.include_proposed = v; })} label={<span>Use proposed geometry {sc.include_proposed && <Badge tone="warn">provisional</Badge>}</span>} />
          </div>
        </Card>
      )}
      <div className="grid grid-cols-2 md:grid-cols-6 gap-3 mb-4">
        <Stat label="Locations" value={s?.total_locations ?? "–"} icon={<Users size={14} />} hint={s ? `${s.total_personnel} personnel` : undefined} />
        <Stat label="Valid routes" value={s?.valid_routes ?? "–"} tone="ok" icon={<Route size={14} />} />
        <Stat label="No viable route" value={s?.no_route ?? "–"} tone={s?.no_route ? "bad" : "ok"} icon={<XOctagon size={14} />} />
        <Stat label="Avg / max time" value={s ? `${fmt(s.average_time_s, 0)} / ${fmt(s.max_time_s, 0)}` : "–"} unit="s" icon={<Clock size={14} />} />
        <Stat label="Exceeding criteria" value={s?.exceeding_criteria ?? "–"} tone={s?.exceeding_criteria ? "bad" : "ok"} icon={<AlertTriangle size={14} />} />
        <Stat label="Single-route dependent" value={s?.single_route_dependent ?? "–"} tone={s?.single_route_dependent ? "warn" : "ok"} icon={<GitBranch size={14} />} />
      </div>
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_420px] gap-4 mb-4">
        <div className="relative">
          <DrawingCanvas className="h-[560px]" tools={["select", "pan", "measure", "closure"]} defaultTool={closureMode ? "closure" : "select"}
            closedEdges={closed} edgeColors={edgeColors}
            onEdgeClick={(id) => setClosed((c) => c.includes(id) ? c.filter((x) => x !== id) : [...c, id])} />
        </div>
        <div className="space-y-4">
          <Card title="Closure simulation" sub="Block segments or destinations and recalculate alternatives" actions={<Toggle checked={closureMode} onChange={setClosureMode} label="Pick on drawing" />}>
            <div className="text-[12px] space-y-2">
              <div className="flex flex-wrap gap-1">{closed.length ? closed.map((c) => <Badge key={c} tone="bad"><Ban size={10} />{c}<button onClick={() => setClosed(closed.filter((x) => x !== c))}>×</button></Badge>) : <span className="text-slate-500">No closed segments.</span>}</div>
              <div className="flex flex-wrap gap-3">{st.model?.destinations.map((d) => (
                <label key={d.id} className="flex items-center gap-1"><input type="checkbox" className="accent-red-600" checked={unavail.includes(d.id)} onChange={(e) => setUnavail(e.target.checked ? [...unavail, d.id] : unavail.filter((x) => x !== d.id))} />{d.name} unavailable</label>
              ))}</div>
              {scenario > 0 && <Button size="sm" variant="ghost" onClick={() => { setClosed([]); setUnavail([]); }}>Clear scenario</Button>}
              {run && (run.overrides.closed_edges.length > 0 || run.overrides.unavailable_destinations.length > 0) && <p className="text-amber-700">Displayed run is a closure scenario: {[...run.overrides.closed_edges, ...run.overrides.unavailable_destinations].join(", ")}</p>}
            </div>
          </Card>
          <Card title={res ? `${res.location_id} · ${res.name}` : "Route details"} sub={res ? `${res.personnel} personnel · ${res.category} · profile ${res.profile}` : "Click a location row or double-click a marker"}>
            {!res ? <p className="text-[12px] text-slate-500">Select a result to see its segment-by-segment calculation.</p> : (
              <div className="space-y-3 text-[12px] max-h-[420px] overflow-auto">
                <StatusBadge status={res.status} flags={res.flags} />
                {res.total_time_s !== undefined && (
                  <div className="grid grid-cols-4 gap-1.5 text-center">
                    {[["A Walk", res.walk_time_s], ["B Vertical", res.vertical_time_s], ["C Delays", res.additional_delay_s], ["Total", res.total_time_s]].map(([k, v]) => (
                      <div key={k as string} className={`rounded-lg py-1.5 ${k === "Total" ? "bg-deep text-white" : "bg-slate-50"}`}><div className="text-[10px] uppercase opacity-70">{k}</div><div className="font-semibold">{fmt(v as number)} s</div></div>
                    ))}
                  </div>
                )}
                {res.destination_name && <div>To <b>{res.destination_name}</b> · {fmt(res.distance_m)} m (access leg {fmt(res.access_leg_m)} m)</div>}
                {res.warnings.map((w, i) => <div key={i} className="text-amber-700 flex gap-1"><AlertTriangle size={12} className="shrink-0 mt-0.5" />{w}</div>)}
                {res.segments && (
                  <table className="tbl">
                    <thead><tr><th>#</th><th>Segment</th><th className="text-right">m</th><th className="text-right">m/s</th><th className="text-right">s</th></tr></thead>
                    <tbody>{res.segments.map((g) => (
                      <tr key={g.seq}><td>{g.seq}</td><td><span className="font-mono text-[11px]">{g.edge_id}</span> <span className="text-slate-500">{g.kind}{g.rise_m ? ` Δh ${g.rise_m.toFixed(1)}` : ""}</span>{g.delay_reasons.length > 0 && <div className="text-[10px] text-amber-700">{g.delay_reasons.join("; ")}</div>}</td>
                        <td className="num">{g.distance_m.toFixed(1)}</td><td className="num">{g.speed_mps.toFixed(2)}</td><td className="num">{g.time_s.toFixed(1)}</td></tr>
                    ))}
                      {res.pre_movement.map((p) => <tr key={p.label}><td></td><td>{p.label}</td><td></td><td></td><td className="num">{p.seconds.toFixed(1)}</td></tr>)}
                    </tbody>
                  </table>
                )}
                {res.assessment && (
                  <div>
                    <div className="font-semibold text-navy mb-1 flex items-center gap-2">Acceptance <VerdictBadge v={res.assessment.verdict} />
                      <span className="font-normal text-slate-500">{res.assessment.criteria_name ? `${res.assessment.criteria_name} (${res.assessment.criteria_source})` : ""}</span></div>
                    {res.assessment.verdict !== "pass" && res.assessment.reasons.map((t, i) => <div key={i} className={res.assessment!.verdict === "fail" ? "text-bad" : "text-amber-700"}>• {t}</div>)}
                    {res.assessment.checks.length > 0 && (
                      <table className="tbl mt-1">
                        <thead><tr><th>Check</th><th className="text-right">Value</th><th className="text-right">Limit</th><th>Result</th></tr></thead>
                        <tbody>{res.assessment.checks.map((c, i) => (
                          <tr key={i}><td>{c.label}</td><td className="num">{typeof c.value === "number" ? c.value.toFixed(1) : String(c.value ?? "–")}</td>
                            <td className="num">{typeof c.limit === "number" ? c.limit : String(c.limit ?? "–")}</td>
                            <td><Badge tone={c.result === "pass" ? "ok" : c.result === "fail" ? "bad" : "warn"}>{c.result.replace("_", " ")}</Badge></td></tr>
                        ))}</tbody>
                      </table>
                    )}
                  </div>
                )}
                {res.escape && res.total_time_s !== undefined && (
                  <div>
                    <div className="font-semibold text-navy mb-1">Escape route checks</div>
                    <div>Common path {fmt(res.escape.common_path_m ?? undefined)} m{res.escape.common_path_end ? ` (to ${res.escape.common_path_end})` : ""}</div>
                    <div>Dead-end travel {fmt(res.escape.dead_end_m ?? undefined)} m{res.escape.dead_end_id ? ` in ${res.escape.dead_end_id}` : ""}</div>
                    <div>{res.escape.node_independent_routes} route(s) sharing no junction</div>
                    {res.escape.single_points_of_failure.length > 0 && <div className="text-purple-700">All routes pass: {res.escape.single_points_of_failure.map((x) => `${x.type.replace("_", " ")} ${x.id}`).join(", ")}</div>}
                    {res.escape.vertical?.levels && res.escape.vertical.levels.length > 1 && (
                      <div>Levels {res.escape.vertical.levels.join(" → ")} · down {fmt(res.escape.vertical.descent_m)} m · up {fmt(res.escape.vertical.ascent_m)} m
                        {res.escape.vertical.ladders?.length ? ` · ladder ${res.escape.vertical.ladders.join(", ")}` : ""}{res.escape.vertical.stairs?.length ? ` · stair ${res.escape.vertical.stairs.join(", ")}` : ""}</div>
                    )}
                  </div>
                )}
                <div>
                  <div className="font-semibold text-navy mb-1">Alternatives · {res.independent_routes >= 99 ? "≥2" : res.independent_routes} independent route(s)</div>
                  {res.single_route_dependent && <div className="text-purple-700 mb-1">Single-route dependency – critical segment(s) {res.critical_edges.join(", ")} (purple on drawing)</div>}
                  {res.alternatives.length ? res.alternatives.map((a) => (
                    <div key={a.rank} className="flex justify-between border-b border-slate-100 py-0.5"><span>#{a.rank} → {a.destination_name}</span><span className="tabular-nums">{a.distance_m.toFixed(0)} m · {a.total_time_s.toFixed(0)} s · {(a.overlap_with_primary * 100).toFixed(0)}% shared</span></div>
                  )) : <span className="text-slate-500">No alternative route.</span>}
                </div>
                <div>
                  <div className="font-semibold text-navy mb-1">Destination comparison</div>
                  {res.per_destination.map((p) => (
                    <div key={p.destination_id} className="flex justify-between border-b border-slate-100 py-0.5"><span>{p.name}</span><span className="tabular-nums">{p.reachable ? `${p.distance_m?.toFixed(0)} m · ${p.total_time_s?.toFixed(0)} s` : "not reachable"}</span></div>
                  ))}
                </div>
              </div>
            )}
          </Card>
        </div>
      </div>
      {run ? (
        <Card title="Results" sub={`Run ${run.id} · ${new Date(run.created_at).toLocaleString()} · ${run.engine.name} ${run.engine.version} · model ${run.model_hash}`} className="h-[480px]">
          <ResultsTable run={run} />
        </Card>
      ) : <Card><p className="text-[13px] text-slate-500">No calculation yet for this drawing. Confirm calibration, verify the network, then calculate.</p></Card>}
      {run?.escape_analysis && <EscapeAnalysisCard run={run} />}
      {run && run.warnings.length > 0 && (
        <Card title="Model validation warnings" className="mt-4"><ul className="text-[12px] text-amber-800 space-y-0.5">{run.warnings.map((w, i) => <li key={i}>• {w}</li>)}</ul></Card>
      )}
    </NeedDrawing>
  );
}
