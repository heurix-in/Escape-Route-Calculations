import { Activity, Clock, Play, Timer, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Area, AreaChart, CartesianGrid, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import DrawingCanvas from "../components/DrawingCanvas";
import { Badge, Button, Card, Field, NeedDrawing, NumInput, PageHeader, Stat, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";

const PARAMS: [string, string, string?][] = [
  ["k_corridor", "k – corridors (m/s)"], ["k_stair", "k – stairs (m/s)"],
  ["max_specific_flow_corridor", "Max specific flow, walkways (p/s/m)"], ["max_specific_flow_stair", "Max specific flow, stairs (p/s/m)"],
  ["max_specific_flow_door", "Max specific flow, doors (p/s/m)"], ["boundary_layer_corridor_m", "Boundary layer walkway (m/side)"],
  ["boundary_layer_stair_m", "Boundary layer stair (m/side)"], ["boundary_layer_door_m", "Boundary layer door (m/side)"],
  ["default_width_walkway_m", "Default walkway width (m)"], ["default_width_stair_m", "Default stair width (m)"],
  ["default_width_door_m", "Default door width (m)"], ["ladder_flow_pps", "Ladder flow (p/s)"],
  ["stagger_interval_s", "Stagger interval between locations (s)"], ["dt_s", "Time step (s)"], ["max_time_s", "Max simulated time (s)"],
];

export default function Simulation() {
  const st = useStore();
  const { project, projectId, drawing } = st;
  const [cs, setCs] = useState<Record<string, any> | null>(null);
  const [sim, setSim] = useState<any>(null);
  useEffect(() => { if (project) setCs({ ...project.settings.congestion }); }, [project?.id]);
  useEffect(() => {
    if (!projectId || !drawing) return;
    api.runs(projectId, drawing.id, "simulation").then(async (r) => { if (r[0]) setSim(await api.run(projectId, r[0].id)); else setSim(null); }).catch(() => undefined);
  }, [projectId, drawing?.id]);

  const run = async () => {
    if (!project || !cs || !projectId || !drawing) return;
    if (st.dirty && !(await st.saveModel())) return;
    const settings = { ...structuredClone(project.settings), congestion: cs };
    const r = await guard(() => api.simulate(projectId, drawing.id, { settings }), "Population evacuation simulated");
    if (r) setSim(r);
  };
  const edgeColors = useMemo(() => {
    const out: Record<string, string> = {};
    for (const b of sim?.bottlenecks || []) if (b.queue_formed) out[b.edge_id] = b.mean_wait_s > 20 ? "#DC3545" : b.mean_wait_s > 5 ? "#F59E0B" : "#EAB308";
    return out;
  }, [sim]);

  return (
    <NeedDrawing>
      <PageHeader title="Evacuation Simulation" subtitle="Population evacuation with congestion: speed–density relation, specific-flow capacity of walkways, stairs and doors, queues and merging streams."
        actions={<Button variant="primary" icon={<Play size={14} />} onClick={run}>Run simulation</Button>} />
      {sim && (sim.provisional || sim.complete === false) && (
        <div className="flex flex-wrap gap-2 mb-3">
          {sim.provisional && <Badge tone="warn">Provisional – unverified geometry or connection</Badge>}
          {sim.complete === false && <Badge tone="bad">{`Incomplete evacuation – ${sim.evacuated} of ${sim.population} evacuated`}</Badge>}
        </div>
      )}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">
        <Stat label="Population" value={sim?.population ?? "–"} icon={<Users size={14} />} hint={sim ? `${sim.evacuated} evacuated${sim.stranded_persons ?? sim.excluded_persons ? ` · ${sim.stranded_persons ?? sim.excluded_persons} without route` : ""}` : undefined} />
        <Stat label="1 · Max individual free-flow" value={fmt(sim?.free_flow_max_s, 0)} unit="s" icon={<Clock size={14} />} />
        <Stat label="2 · Mean arrival with congestion" value={fmt(sim?.mean_arrival_s, 0)} unit="s" icon={<Activity size={14} />} />
        <Stat label="3 · Total clearance time" value={sim?.complete === false ? "Incomplete" : fmt(sim?.clearance_time_s, 0)} unit={sim?.complete === false ? undefined : "s"} tone={sim?.complete === false ? "warn" : "teal"} icon={<Timer size={14} />} hint={sim?.complete === false && sim.evacuated_clearance_time_s != null ? `last evacuated person ${fmt(sim.evacuated_clearance_time_s, 0)} s` : undefined} />
        <Stat label="Bottlenecks with queues" value={sim ? sim.bottlenecks.filter((b: any) => b.queue_formed).length : "–"} tone={sim?.bottlenecks.some((b: any) => b.queue_formed) ? "warn" : "ok"} icon={<Activity size={14} />} />
      </div>
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_400px] gap-4 mb-4">
        <div className="space-y-4 min-w-0">
          <Card title="Evacuation curve" sub="Persons arrived at safe destinations over time">
            {sim ? (
              <div className="h-64">
                <ResponsiveContainer>
                  <AreaChart data={sim.timeline} margin={{ left: 0, right: 10, top: 10 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                    <XAxis dataKey="t" unit=" s" tick={{ fontSize: 11 }} type="number" domain={[0, "dataMax"]} />
                    <YAxis tick={{ fontSize: 11 }} />
                    <Tooltip labelFormatter={(v) => `t = ${v} s`} />
                    <Area type="monotone" dataKey="evacuated" stroke="#00A99D" fill="#00A99D" fillOpacity={0.25} name="Evacuated" />
                    <Area type="monotone" dataKey="remaining" stroke="#DC3545" fill="#DC3545" fillOpacity={0.08} name="Remaining" />
                    {sim.free_flow_max_s && <ReferenceLine x={sim.free_flow_max_s} stroke="#183B64" strokeDasharray="5 4" label={{ value: "max free-flow", fontSize: 10, position: "top" }} />}
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            ) : <p className="text-[13px] text-slate-500">Run the simulation to model congestion effects. Individual free-flow times are not simply added – queues at doors, stairs and merging walkways are modelled explicitly.</p>}
          </Card>
          <DrawingCanvas className="h-[460px]" tools={["select", "pan", "measure"]} edgeColors={edgeColors} />
          <p className="text-[11px] text-slate-500 -mt-2">Segments coloured by queueing: yellow &lt; 5 s mean wait, orange 5–20 s, red &gt; 20 s.</p>
        </div>
        <Card title="Flow model parameters" sub="SFPE-style hydraulic relations – editable engineering inputs">
          {cs && (
            <div className="space-y-2">
              <Toggle checked={!!cs.use_density_speed} onChange={(v) => setCs({ ...cs, use_density_speed: v })} label="Speed reduces with density (S = k(1 − 0.266D))" />
              <Toggle checked={!!cs.include_pre_movement} onChange={(v) => setCs({ ...cs, include_pre_movement: v })} label="Include pre-movement allowances" />
              <div className="grid grid-cols-2 gap-2 pt-1">
                {PARAMS.map(([k, l]) => <Field key={k} label={l}><NumInput value={cs[k] as number} onChange={(v) => setCs({ ...cs, [k]: v ?? 0 })} /></Field>)}
              </div>
              <Button size="sm" onClick={async () => { await guard(() => api.saveSettings(projectId!, { ...project!.settings, congestion: cs as any }), "Saved as project defaults"); st.refreshProject(); }}>Save as defaults</Button>
            </div>
          )}
        </Card>
      </div>
      {sim && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <Card title="Per location: free-flow vs congested" pad={false}>
            <table className="tbl">
              <thead><tr><th>Location</th><th className="text-right">Pers.</th><th className="text-right">Start s</th><th className="text-right">Free-flow s</th><th className="text-right">Congested mean s</th><th className="text-right">Last out s</th><th className="text-right">Δ s</th></tr></thead>
              <tbody>{sim.locations.map((l: any) => (
                <tr key={l.location_id}><td className="font-medium text-navy">{l.name}</td><td className="num">{l.personnel}</td><td className="num">{fmt(l.start_time_s, 0)}</td><td className="num">{fmt(l.free_flow_total_s)}</td><td className="num">{fmt(l.congested_mean_s)}</td><td className="num font-semibold">{fmt(l.congested_max_s)}</td>
                  <td className="num">{l.congestion_delay_s > 0.5 ? <Badge tone="warn">+{l.congestion_delay_s}</Badge> : fmt(l.congestion_delay_s)}</td></tr>
              ))}</tbody>
            </table>
          </Card>
          <Card title="Bottlenecks" sub="Ranked by total waiting time" pad={false}>
            <table className="tbl">
              <thead><tr><th>Segment</th><th>Type</th><th className="text-right">We m</th><th className="text-right">Cap. p/s</th><th className="text-right">Persons</th><th className="text-right">Max queue</th><th className="text-right">Holds / max on it</th><th className="text-right">Queue on it m</th><th className="text-right">Mean wait s</th></tr></thead>
              <tbody>{sim.bottlenecks.slice(0, 20).map((b: any, i: number) => (
                <tr key={i}><td className="font-mono text-[11px]">{b.edge_id}{b.door && <Badge className="ml-1">door {b.door}</Badge>}</td><td>{b.kind}</td><td className="num">{b.effective_width_m}</td><td className="num">{fmt(b.capacity_pps, 2)}</td><td className="num">{b.persons}</td><td className="num">{b.max_queue}</td><td className="num">{b.storage_persons ?? "–"} / {b.max_occupancy ?? "–"}{b.full && <Badge tone="bad" className="ml-1">full{b.blocks_junction ? ` – blocks ${b.blocks_junction}` : ""}</Badge>}</td><td className="num">{fmt(b.max_queue_length_m, 1)}</td><td className="num">{b.queue_formed ? <Badge tone={b.mean_wait_s > 20 ? "bad" : "warn"}>{b.mean_wait_s}</Badge> : b.mean_wait_s}</td></tr>
              ))}</tbody>
            </table>
            {sim.warnings.length > 0 && <ul className="p-3 text-[12px] text-amber-800">{sim.warnings.map((w: string, i: number) => <li key={i}>• {w}</li>)}</ul>}
          </Card>
        </div>
      )}
    </NeedDrawing>
  );
}
