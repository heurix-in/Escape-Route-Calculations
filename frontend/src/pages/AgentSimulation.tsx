import { Activity, Footprints, Pause, Play, Plus, Timer, Trash2, Users } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import DrawingCanvas from "../components/DrawingCanvas";
import { Badge, Button, Card, Field, NeedDrawing, NumInput, PageHeader, Select, Stat, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";
import type { AgentSettings } from "../lib/types";

export const CAT_COLORS: Record<string, string> = {
  worker: "#0EA5E9", ppe: "#F59E0B", visitor: "#A855F7", mobility_impaired: "#DC2626", responder: "#16A34A",
};
export const catColor = (c: string) => CAT_COLORS[c] || "#334155";

/** Position of every person at time t, interpolated between the two nearest frames. */
export function framesAt(rec: any, t: number) {
  const fr: any[] = rec?.frames || [];
  if (!fr.length) return [];
  let i = fr.findIndex((f) => f.t > t);
  if (i === -1) i = fr.length;
  const a = fr[Math.max(0, i - 1)], b = fr[Math.min(fr.length - 1, i)];
  const w = b.t > a.t ? Math.min(1, Math.max(0, (t - a.t) / (b.t - a.t))) : 0;
  const nb = new Map<number, any[]>(b.agents.map((p: any[]) => [p[0], p]));
  return a.agents.map((p: any[]) => {
    const q = nb.get(p[0]);
    // only interpolate while the person stays on the same level (a stair or ladder changes it)
    const x = q && q[3] === p[3] ? p[1] + (q[1] - p[1]) * w : p[1];
    const y = q && q[3] === p[3] ? p[2] + (q[2] - p[2]) * w : p[2];
    return { id: p[0] as number, x, y, level: p[3] as string, waiting: !!p[4], frac: p[5] as number | null };
  });
}

export function usePlayback(rec: any) {
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(5);
  const end = rec?.frames?.length ? rec.frames[rec.frames.length - 1].t : 0;
  const last = useRef<number | null>(null);
  useEffect(() => { setT(0); setPlaying(false); }, [rec?.id, rec?.created_at]);
  useEffect(() => {
    if (!playing) { last.current = null; return; }
    let raf = 0;
    const step = (now: number) => {
      if (last.current != null) {
        const dt = (now - last.current) / 1000;
        setT((v) => { const n = v + dt * speed; if (n >= end) { setPlaying(false); return end; } return n; });
      }
      last.current = now;
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [playing, speed, end]);
  return { t, setT, playing, setPlaying, speed, setSpeed, end };
}

export function PlaybackBar({ pb, rec }: { pb: ReturnType<typeof usePlayback>; rec: any }) {
  const fr: any[] = rec?.frames || [];
  const cur = fr.length ? fr.reduce((acc, f) => (f.t <= pb.t ? f : acc), fr[0]) : null;
  const onPlant = cur ? cur.agents.length : 0;
  return (
    <div className="flex flex-wrap items-center gap-3 text-[12px]">
      <Button size="sm" variant="primary" icon={pb.playing ? <Pause size={13} /> : <Play size={13} />}
        onClick={() => { if (!pb.playing && pb.t >= pb.end) pb.setT(0); pb.setPlaying(!pb.playing); }}>{pb.playing ? "Pause" : "Play"}</Button>
      <input type="range" min={0} max={pb.end || 1} step={0.5} value={pb.t} onChange={(e) => pb.setT(Number(e.target.value))} className="flex-1 min-w-[160px] accent-teal" />
      <span className="font-mono w-20 text-right">t = {pb.t.toFixed(1)} s</span>
      <select className="border rounded-md px-1.5 py-1 bg-white" value={pb.speed} onChange={(e) => pb.setSpeed(Number(e.target.value))} title="Playback speed">
        {[1, 2, 5, 10, 20, 50].map((v) => <option key={v} value={v}>{v}×</option>)}
      </select>
      <Badge tone="teal">{cur ? cur.evacuated : 0} evacuated</Badge>
      <Badge>{onPlant} on the move</Badge>
      {rec && <Badge>{Math.max(0, rec.population - (cur ? cur.evacuated : 0) - onPlant)} not yet started</Badge>}
    </div>
  );
}

export default function AgentSimulation() {
  const st = useStore();
  const { project, projectId, drawing, model } = st;
  const [ag, setAg] = useState<AgentSettings | null>(null);
  const [mc, setMc] = useState(false);
  const [rec, setRec] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (project?.settings.agents) setAg(structuredClone(project.settings.agents)); }, [project?.id]);
  useEffect(() => {
    if (!projectId || !drawing) return;
    api.runs(projectId, drawing.id, "agent_simulation").then(async (r) => { setRec(r[0] ? await api.run(projectId, r[0].id) : null); }).catch(() => undefined);
  }, [projectId, drawing?.id]);
  const pb = usePlayback(rec);
  const catOf = useMemo(() => new Map<number, string>((rec?.agent_index || []).map((a: any) => [a.id, a.category])), [rec]);
  const dots = useMemo(() => framesAt(rec, pb.t).map((p: any) => ({ x: p.x, y: p.y, level: p.level, color: catColor(catOf.get(p.id) || ""), ring: p.waiting })), [rec, pb.t, catOf]);

  const run = async () => {
    if (!project || !ag || !projectId || !drawing) return;
    if (st.dirty && !(await st.saveModel())) return;
    setBusy(true);
    const settings = { ...structuredClone(project.settings), agents: ag };
    const r = await guard(() => api.agentSimulate(projectId, drawing.id, { settings, monte_carlo: mc }), mc ? `Agent-based simulation: ${ag.iterations} runs` : "Agent-based simulation run");
    setBusy(false);
    if (r) setRec(r);
  };
  const cats = ag ? Object.values(ag.categories) : [];
  const shares = ag ? ag.mix : {};
  const setShare = (id: string, v: number) => ag && setAg({ ...ag, mix: { ...ag.mix, [id]: v } });
  const h = rec?.hydraulic;
  const m = rec?.monte_carlo;

  return (
    <NeedDrawing>
      <PageHeader title="Agent-Based Simulation"
        subtitle="Every person walks the escape network individually: own speed, person category, lanes and overtaking, queues that take up space, people moving against the flow, rerouting at junctions. Runs beside the hydraulic model and reports both."
        actions={<>
          <Toggle checked={mc} onChange={setMc} label={`Repeat ${ag?.iterations ?? ""} times (P50 / P90 / P95)`} />
          <Button variant="primary" icon={<Play size={14} />} onClick={run} disabled={busy}>{busy ? "Running…" : "Run agent simulation"}</Button>
        </>} />
      {rec && (rec.provisional || rec.complete === false) && (
        <div className="flex flex-wrap gap-2 mb-3">
          {rec.provisional && <Badge tone="warn">Provisional – unverified geometry, connection or drawing check</Badge>}
          {rec.complete === false && <Badge tone="bad">{`Incomplete evacuation – ${rec.evacuated} of ${rec.population} evacuated`}</Badge>}
        </div>
      )}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">
        <Stat label="Population" value={rec?.population ?? "–"} icon={<Users size={14} />} hint={rec ? `${rec.evacuated} evacuated${rec.stranded_persons ? ` · ${rec.stranded_persons} without route` : ""}` : undefined} />
        <Stat label="Agent clearance" value={rec?.complete === false ? "Incomplete" : fmt(rec?.clearance_time_s, 0)} unit={rec?.complete === false ? undefined : "s"} tone="teal" icon={<Timer size={14} />}
          hint={m ? `run nearest the median (${m.representative_iteration} of ${m.iterations})` : undefined} />
        <Stat label="Hydraulic clearance" value={fmt(h?.clearance_time_s, 0)} unit="s" icon={<Activity size={14} />}
          hint={h?.difference_s != null ? `agent ${h.difference_s >= 0 ? "+" : ""}${h.difference_s} s` : undefined} />
        <Stat label="P50 / P90 / P95" value={m ? `${fmt(m.clearance.p50, 0)} / ${fmt(m.clearance.p90, 0)} / ${fmt(m.clearance.p95, 0)}` : "–"} unit={m ? "s" : undefined} icon={<Footprints size={14} />}
          hint={m?.clearance.incomplete_runs ? `${m.clearance.incomplete_runs} runs incomplete` : undefined} />
        <Stat label="Rerouted" value={rec ? rec.rerouting.persons_rerouted : "–"} icon={<Activity size={14} />} hint={rec ? `threshold ${rec.rerouting.threshold_s} s` : undefined} />
      </div>
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_400px] gap-4 mb-4">
        <div className="space-y-3 min-w-0">
          {rec && <Card title="Playback" sub="Dots are people, coloured by category; a red ring means waiting in a queue"><PlaybackBar pb={pb} rec={rec} /></Card>}
          <DrawingCanvas className="h-[480px]" tools={["select", "pan", "measure"]} dots={dots} />
          <div className="flex flex-wrap gap-3 text-[11px] text-slate-600 -mt-1">
            {Object.entries(CAT_COLORS).map(([k, c]) => <span key={k} className="flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-full inline-block" style={{ background: c }} />{ag?.categories[k]?.name || k}</span>)}
          </div>
          {rec && (
            <Card title="Evacuation curve" sub="Persons at safe destinations over time (agent model)">
              <div className="h-56">
                <ResponsiveContainer>
                  <AreaChart data={rec.timeline} margin={{ left: 0, right: 10, top: 10 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                    <XAxis dataKey="t" unit=" s" tick={{ fontSize: 11 }} type="number" domain={[0, "dataMax"]} />
                    <YAxis tick={{ fontSize: 11 }} />
                    <Tooltip labelFormatter={(v) => `t = ${v} s`} />
                    <Area type="monotone" dataKey="evacuated" stroke="#00A99D" fill="#00A99D" fillOpacity={0.25} name="Evacuated" />
                    <Area type="monotone" dataKey="remaining" stroke="#DC3545" fill="#DC3545" fillOpacity={0.08} name="Remaining" />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </Card>
          )}
        </div>
        <Card title="Agent model inputs" sub="Example values – engineering inputs to confirm, not validated data">
          {ag && (
            <div className="space-y-3 text-[12px]">
              <div>
                <div className="font-semibold text-navy mb-1">Mix of people (share at every location)</div>
                <table className="tbl">
                  <thead><tr><th>Category</th><th className="text-right">Share</th><th className="text-right">Speed ×</th><th className="text-right">Size ×</th><th className="text-right">Late s</th><th>Reroutes</th></tr></thead>
                  <tbody>{cats.map((c) => (
                    <tr key={c.id}>
                      <td><span className="w-2 h-2 rounded-full inline-block mr-1" style={{ background: catColor(c.id) }} />{c.name}</td>
                      <td className="num w-16"><NumInput value={shares[c.id] ?? 0} onChange={(v) => setShare(c.id, v ?? 0)} /></td>
                      <td className="num w-16"><NumInput value={c.speed_factor.mean ?? 1} onChange={(v) => setAg({ ...ag, categories: { ...ag.categories, [c.id]: { ...c, speed_factor: { ...c.speed_factor, mean: v ?? 1 } } } })} /></td>
                      <td className="num w-14"><NumInput value={c.body_factor} onChange={(v) => setAg({ ...ag, categories: { ...ag.categories, [c.id]: { ...c, body_factor: v ?? 1 } } })} /></td>
                      <td className="num w-14"><NumInput value={c.extra_start_s} onChange={(v) => setAg({ ...ag, categories: { ...ag.categories, [c.id]: { ...c, extra_start_s: v ?? 0 } } })} /></td>
                      <td><input type="checkbox" className="accent-teal" checked={c.reroutes} onChange={(e) => setAg({ ...ag, categories: { ...ag.categories, [c.id]: { ...c, reroutes: e.target.checked } } })} /></td>
                    </tr>
                  ))}</tbody>
                </table>
                <p className="text-[11px] text-slate-500 mt-1">Speed × is the mean of a normal spread (sd and limits in the saved settings). Mobility-limited locations always use the mobility-impaired category.</p>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <Field label="Time step (s)"><NumInput value={ag.dt_s} onChange={(v) => setAg({ ...ag, dt_s: v ?? 0.25 })} /></Field>
                <Field label="Runs for P50/P90/P95"><NumInput value={ag.iterations} onChange={(v) => setAg({ ...ag, iterations: Math.max(1, Math.round(v ?? 20)) })} /></Field>
                <Field label="Lane width (m)"><NumInput value={ag.lane_width_m} onChange={(v) => setAg({ ...ag, lane_width_m: v ?? 0.7 })} /></Field>
                <Field label="Following distance (m)"><NumInput value={ag.personal_space_m} onChange={(v) => setAg({ ...ag, personal_space_m: v ?? 0.6 })} /></Field>
                <Field label="Looks ahead (m)"><NumInput value={ag.look_ahead_m} onChange={(v) => setAg({ ...ag, look_ahead_m: v ?? 2 })} /></Field>
                <Field label="Oncoming person counts ×"><NumInput value={ag.counterflow_weight} onChange={(v) => setAg({ ...ag, counterflow_weight: v ?? 1.5 })} /></Field>
                <Field label="Reroute when queue saves (s)"><NumInput value={ag.reroute_threshold_s} onChange={(v) => setAg({ ...ag, reroute_threshold_s: v ?? 10 })} /></Field>
                <Field label="Random seed"><NumInput value={ag.seed} onChange={(v) => setAg({ ...ag, seed: Math.round(v ?? 1) })} /></Field>
              </div>
              <Toggle checked={ag.rerouting} onChange={(v) => setAg({ ...ag, rerouting: v })} label="People may change route at junctions" />
              <Toggle checked={ag.sample_pre_movement} onChange={(v) => setAg({ ...ag, sample_pre_movement: v })} label="Sample pre-movement time per person (needs the response time line)" />
              <div>
                <div className="flex items-center justify-between mb-1">
                  <span className="font-semibold text-navy">Responder teams (move in, against the flow)</span>
                  <Button size="sm" icon={<Plus size={12} />} onClick={() => setAg({ ...ag, responders: [...ag.responders, { id: `T${ag.responders.length + 1}`, name: "Response team", count: 4, category: "responder", from_destination: model?.destinations[0]?.id || "", to_location: model?.locations[0]?.id || "", start_s: 60 }] })}>Add</Button>
                </div>
                {ag.responders.map((t, i) => {
                  const upd = (p: any) => setAg({ ...ag, responders: ag.responders.map((x, j) => (j === i ? { ...x, ...p } : x)) });
                  return (
                    <div key={i} className="grid grid-cols-[1fr_1fr_60px_60px_24px] gap-1 items-end mb-1">
                      <Field label="From"><Select value={t.from_destination} onChange={(v) => upd({ from_destination: v })} options={(model?.destinations || []).map((d) => ({ value: d.id, label: d.name }))} /></Field>
                      <Field label="To"><Select value={t.to_location} onChange={(v) => upd({ to_location: v })} options={(model?.locations || []).map((l) => ({ value: l.id, label: l.name }))} /></Field>
                      <Field label="People"><NumInput value={t.count} onChange={(v) => upd({ count: Math.max(1, Math.round(v ?? 1)) })} /></Field>
                      <Field label="Start s"><NumInput value={t.start_s} onChange={(v) => upd({ start_s: v ?? 0 })} /></Field>
                      <button title="Remove" className="h-8 grid place-items-center text-slate-500 hover:text-bad" onClick={() => setAg({ ...ag, responders: ag.responders.filter((_, j) => j !== i) })}><Trash2 size={14} /></button>
                    </div>
                  );
                })}
              </div>
              <Button size="sm" onClick={async () => { await guard(() => api.saveSettings(projectId!, { ...project!.settings, agents: ag }), "Saved as project defaults"); st.refreshProject(); }}>Save as defaults</Button>
            </div>
          )}
        </Card>
      </div>
      {rec && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <Card title="Per location: agent vs hydraulic" pad={false}>
            <table className="tbl">
              <thead><tr><th>Location</th><th className="text-right">Pers.</th><th>Mix</th><th className="text-right">Free-flow s</th><th className="text-right">Agent last out s</th><th className="text-right">Hydraulic last out s</th>{m && <th className="text-right">P90 s</th>}</tr></thead>
              <tbody>{rec.locations.map((l: any) => (
                <tr key={l.location_id}><td className="font-medium text-navy">{l.name}</td><td className="num">{l.personnel}</td>
                  <td className="text-[11px]">{Object.entries(l.categories || {}).map(([k, v]) => `${v} ${k}`).join(", ")}</td>
                  <td className="num">{fmt(l.free_flow_total_s)}</td><td className="num font-semibold">{l.stranded ? <Badge tone="bad">{l.stranded} no route</Badge> : fmt(l.agent_last_s)}</td>
                  <td className="num">{fmt(h?.locations?.[l.location_id])}</td>{m && <td className="num">{fmt(m.locations?.[l.location_id]?.p90)}</td>}</tr>
              ))}</tbody>
            </table>
            {rec.categories?.length > 0 && (
              <table className="tbl border-t">
                <thead><tr><th>Category</th><th className="text-right">People</th><th className="text-right">Mean speed ×</th><th className="text-right">Mean travel s</th><th className="text-right">Longest s</th><th className="text-right">Mean wait s</th></tr></thead>
                <tbody>{rec.categories.map((c: any) => (
                  <tr key={c.category}><td>{c.name}</td><td className="num">{c.persons}</td><td className="num">{c.speed_factor_mean}</td><td className="num">{fmt(c.travel_mean_s)}</td><td className="num">{fmt(c.travel_max_s)}</td><td className="num">{fmt(c.wait_mean_s)}</td></tr>
                ))}</tbody>
              </table>
            )}
          </Card>
          <Card title="Queues and counter-flow" sub="Ranked by total waiting time" pad={false}>
            <table className="tbl">
              <thead><tr><th>Where</th><th className="text-right">Lanes</th><th className="text-right">Persons</th><th className="text-right">Wait p·s</th><th className="text-right">Max waiting</th><th className="text-right">Max on it / holds</th><th className="text-right">Max oncoming</th></tr></thead>
              <tbody>{rec.queues.slice(0, 20).map((q: any, i: number) => (
                <tr key={i}><td className="text-[11px]">{q.queue_at}{q.against_escape_arrows && <Badge tone="warn" className="ml-1">against arrows</Badge>}</td><td className="num">{q.lanes}</td><td className="num">{q.persons}</td><td className="num">{q.total_wait_person_s}</td><td className="num">{q.max_waiting}</td><td className="num">{q.max_occupancy} / {q.storage ?? "–"}</td><td className="num">{q.max_oncoming || "–"}</td></tr>
              ))}</tbody>
            </table>
            {rec.responders?.length > 0 && (
              <table className="tbl border-t">
                <thead><tr><th>Responder team</th><th className="text-right">People</th><th className="text-right">Route m</th><th className="text-right">Against arrows m</th><th className="text-right">First / last in s</th></tr></thead>
                <tbody>{rec.responders.map((t: any) => (
                  <tr key={t.team_id}><td>{t.name}{t.status !== "ok" && <Badge tone="bad" className="ml-1">{t.status}</Badge>}</td><td className="num">{t.arrived ?? 0} / {t.count}</td><td className="num">{fmt(t.path_length_m, 0)}</td><td className="num">{fmt(t.against_escape_arrows_m, 0)}</td><td className="num">{fmt(t.first_arrival_s, 0)} / {fmt(t.last_arrival_s, 0)}</td></tr>
                ))}</tbody>
              </table>
            )}
            {rec.warnings.length > 0 && <ul className="p-3 text-[12px] text-amber-800">{rec.warnings.map((w: string, i: number) => <li key={i}>• {w}</li>)}</ul>}
          </Card>
        </div>
      )}
      <p className="text-[11px] text-slate-500 mt-3">{rec?.model ?? "Agent-based network model"}. People move along the drawn walkways (not freely across open areas). Results are engineering estimates for comparison with the hydraulic model; they are not a validated or certified prediction.</p>
    </NeedDrawing>
  );
}
