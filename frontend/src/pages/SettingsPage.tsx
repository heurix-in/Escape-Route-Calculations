import { Plus, RotateCcw, Save, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Button, Card, Field, Input, NumInput, PageHeader, Select, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { guard, useStore } from "../lib/store";
import type { Settings } from "../lib/types";

export default function SettingsPage() {
  const st = useStore();
  const [s, setS] = useState<Settings | null>(null);
  useEffect(() => { if (st.project) setS(structuredClone(st.project.settings)); }, [st.project?.id, st.project?.updated_at]);
  if (!st.project || !s) return <PageHeader title="Settings" subtitle="Open a project to edit its calculation settings." />;
  const up = (f: (x: Settings) => void) => setS((p) => { const n = structuredClone(p!); f(n); return n; });
  const save = async () => { await guard(() => api.saveSettings(st.projectId!, s), "Settings saved"); st.refreshProject(); };
  const profs = Object.values(s.speed_profiles);

  return (
    <div className="space-y-4 max-w-6xl">
      <PageHeader title="Settings" subtitle="Project calculation basis. All defaults are editable engineering inputs – they are not universal regulatory criteria."
        actions={<><Button icon={<RotateCcw size={14} />} onClick={() => setS(structuredClone(st.project!.settings))}>Revert</Button><Button variant="primary" icon={<Save size={14} />} onClick={save}>Save settings</Button></>} />
      <Card title="Movement speed profiles" sub="Personnel categories map to profiles. Stair speeds are along the pitch; ladder speed is vertical. Leave ladder empty if a category cannot use ladders."
        actions={<Button size="sm" icon={<Plus size={13} />} onClick={() => up((x) => { const id = `custom${Object.keys(x.speed_profiles).length}`; x.speed_profiles[id] = { id, name: "Custom profile", horizontal: 1.0, stair_up: 0.4, stair_down: 0.5, ladder: null, ramp: 0.8 }; })}>Profile</Button>} pad={false}>
        <table className="tbl">
          <thead><tr><th>ID</th><th>Name</th><th>Horizontal m/s</th><th>Stair up m/s</th><th>Stair down m/s</th><th>Ladder m/s</th><th>Ramp m/s</th><th></th></tr></thead>
          <tbody>{profs.map((p) => (
            <tr key={p.id}>
              <td className="font-mono text-[11px]">{p.id}</td>
              <td><Input value={p.name} onChange={(e) => up((x) => { x.speed_profiles[p.id].name = e.target.value; })} /></td>
              {(["horizontal", "stair_up", "stair_down", "ladder", "ramp"] as const).map((k) => (
                <td key={k}><NumInput nullable={k !== "horizontal"} value={p[k]} step={0.05} onChange={(v) => up((x) => { (x.speed_profiles[p.id] as any)[k] = v; })} /></td>
              ))}
              <td>{!["normal"].includes(p.id) && <button className="text-slate-400 hover:text-bad" onClick={() => up((x) => { delete x.speed_profiles[p.id]; })}><Trash2 size={13} /></button>}</td>
            </tr>
          ))}</tbody>
        </table>
      </Card>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <Card title="Additional time components" sub="Pure travel time is always reported separately">
          <div className="space-y-3">
            <Toggle checked={s.delays.include_pre_movement} onChange={(v) => up((x) => { x.delays.include_pre_movement = v; })} label="Include pre-movement allowances (reaction, alarm, decision, PPE)" />
            <div className="grid grid-cols-2 gap-2">
              <Field label="Reaction time (s)"><NumInput value={s.delays.reaction_s} onChange={(v) => up((x) => { x.delays.reaction_s = v || 0; })} /></Field>
              <Field label="Alarm recognition (s)"><NumInput value={s.delays.alarm_recognition_s} onChange={(v) => up((x) => { x.delays.alarm_recognition_s = v || 0; })} /></Field>
              <Field label="Decision-making (s)"><NumInput value={s.delays.decision_s} onChange={(v) => up((x) => { x.delays.decision_s = v || 0; })} /></Field>
              <Field label="Emergency PPE (s)"><NumInput value={s.delays.ppe_s} onChange={(v) => up((x) => { x.delays.ppe_s = v || 0; })} /></Field>
              <Field label="Door opening per door (s)"><NumInput value={s.delays.door_opening_s} onChange={(v) => up((x) => { x.delays.door_opening_s = v || 0; })} /></Field>
              <Field label="Local congestion allowance (s)"><NumInput value={s.delays.local_congestion_s} onChange={(v) => up((x) => { x.delays.local_congestion_s = v || 0; })} /></Field>
              <Field label="Other delay label"><Input value={s.delays.other_label} onChange={(e) => up((x) => { x.delays.other_label = e.target.value; })} /></Field>
              <Field label="Other delay (s)"><NumInput value={s.delays.other_s} onChange={(v) => up((x) => { x.delays.other_s = v || 0; })} /></Field>
            </div>
          </div>
        </Card>
        <Card title="Criteria & routing">
          <div className="grid grid-cols-2 gap-2">
            <Field label="Max. travel time (s)" hint="blank = no criterion"><NumInput nullable value={s.criteria.max_travel_time_s} onChange={(v) => up((x) => { x.criteria.max_travel_time_s = v; })} /></Field>
            <Field label="Max. distance (m)"><NumInput nullable value={s.criteria.max_distance_m} onChange={(v) => up((x) => { x.criteria.max_distance_m = v; })} /></Field>
            <Field label="Criteria basis" className="col-span-2"><Input value={s.criteria.basis} onChange={(e) => up((x) => { x.criteria.basis = e.target.value; })} /></Field>
            <Field label="Optimisation"><Select value={s.objective} onChange={(v) => up((x) => { x.objective = v as any; })} options={[{ value: "time", label: "Minimum time" }, { value: "distance", label: "Shortest distance" }]} /></Field>
            <Field label="Destination selection"><Select value={s.destination_mode} onChange={(v) => up((x) => { x.destination_mode = v as any; })} options={[{ value: "nearest", label: "Nearest valid" }, { value: "assigned", label: "User-assigned" }]} /></Field>
            <Field label="Access-leg snap tolerance (m)"><NumInput value={s.snap_tolerance_m} onChange={(v) => up((x) => { x.snap_tolerance_m = v || 1; })} /></Field>
            <Field label="Routes per location (k)"><NumInput value={s.alternatives_k} step={1} onChange={(v) => up((x) => { x.alternatives_k = Math.max(1, Math.round(v || 1)); })} /></Field>
            <Field label="Reduced-visibility factor"><NumInput value={s.conditions.visibility_factor} step={0.05} onChange={(v) => up((x) => { x.conditions.visibility_factor = v || 1; })} /></Field>
            <Field label="Heatmap sample step (m)"><NumInput value={s.heat_step_m} onChange={(v) => up((x) => { x.heat_step_m = v || 2; })} /></Field>
          </div>
          <div className="flex flex-col gap-2 mt-3">
            <Toggle checked={s.respect_direction} onChange={(v) => up((x) => { x.respect_direction = v; })} label="Respect one-way escape-arrow directions" />
            <Toggle checked={s.include_proposed} onChange={(v) => up((x) => { x.include_proposed = v; })} label="Allow unverified (proposed) geometry – results flagged provisional" />
          </div>
        </Card>
        <Card title="Revision comparison colours">
          <div className="grid grid-cols-4 gap-3">
            {(["added", "removed", "modified", "unchanged"] as const).map((k) => (
              <Field key={k} label={k === "added" ? "New geometry" : k[0].toUpperCase() + k.slice(1)}>
                <input type="color" className="w-full h-9 rounded-lg border" value={s.diff_colors[k]} onChange={(e) => up((x) => { x.diff_colors[k] = e.target.value; })} />
              </Field>
            ))}
          </div>
        </Card>
        <Card title="Heatmap bands" sub="Visualisation only – edit in Heatmap Analysis">
          <div className="flex flex-wrap gap-2">{s.heat_bands.map((b, i) => <span key={i} className="flex items-center gap-1.5 text-[12px]"><span className="w-4 h-4 rounded" style={{ background: b.color }} />{b.label}</span>)}</div>
        </Card>
      </div>
    </div>
  );
}
