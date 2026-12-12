import { Dice5, Play, Plus, Save, Trash2, Upload } from "lucide-react";
import { useEffect, useState } from "react";
import { Badge, Button, Card, Field, Input, NeedDrawing, NumInput, PageHeader, Select, Stat, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";
import type { Distribution, HazardScenario, HazardType, ImpairmentLimit } from "../lib/types";

// Phase 4: hazard scenarios (imported consequence results), response time line, ASET/RSET and uncertainty.
// Minimal functional screen – every number here is a user input; no regulatory values are built in.

const TYPES: { value: HazardType; label: string; units: string[] }[] = [
  { value: "thermal_radiation", label: "Thermal radiation", units: ["kW/m2", "W/m2"] },
  { value: "toxic", label: "Toxic", units: ["ppm", "mg/m3"] },
  { value: "flammable", label: "Flammable (LFL)", units: ["LFL_fraction", "%LFL"] },
  { value: "overpressure", label: "Overpressure", units: ["bar", "mbar", "kPa", "psi"] },
  { value: "smoke_visibility", label: "Smoke / visibility", units: ["m"] },
];
const DIST_KINDS = ["fixed", "normal", "lognormal", "uniform", "triangular"];

function DistEditor({ value, onChange }: { value: Distribution; onChange: (d: Distribution) => void }) {
  const set = (k: keyof Distribution, v: any) => onChange({ ...value, [k]: v });
  return (
    <div className="grid grid-cols-5 gap-1.5 items-end">
      <Field label="Kind"><Select value={value.kind} onChange={(v) => set("kind", v)} options={DIST_KINDS} /></Field>
      {(value.kind === "normal" || value.kind === "lognormal") && <>
        <Field label="Mean"><NumInput value={value.mean} nullable onChange={(v) => set("mean", v)} /></Field>
        <Field label="SD"><NumInput value={value.sd} nullable onChange={(v) => set("sd", v)} /></Field>
      </>}
      {value.kind !== "fixed" && value.kind !== "lognormal" && <>
        <Field label="Min"><NumInput value={value.min} nullable onChange={(v) => set("min", v)} /></Field>
        <Field label="Max"><NumInput value={value.max} nullable onChange={(v) => set("max", v)} /></Field>
      </>}
      {value.kind === "triangular" && <Field label="Mode"><NumInput value={value.mode} nullable onChange={(v) => set("mode", v)} /></Field>}
    </div>
  );
}

function statusTone(s: string): "ok" | "warn" | "bad" | "slate" {
  if (s === "Unaffected" || s === "OK" || s === "Not reached by the hazard") return "ok";
  if (s === "Rerouted" || s === "Margin below limit") return "warn";
  if (s === "No viable route" || s === "Negative margin") return "bad";
  return "slate";
}

export default function Scenarios() {
  const st = useStore();
  const { project, projectId, drawing } = st;
  const [list, setList] = useState<HazardScenario[]>([]);
  const [sel, setSel] = useState<HazardScenario | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [opts, setOpts] = useState<any>({ hazard_type: "", unit: "", time_s: 0, layout: "auto", level: "" });
  const [replace, setReplace] = useState(false);
  const [importLog, setImportLog] = useState<any[]>([]);
  const [settings, setSettings] = useState<any>(null);
  const [congestion, setCongestion] = useState(true);
  const [result, setResult] = useState<any>(null);
  const [unc, setUnc] = useState<any>(null);
  const [withScenario, setWithScenario] = useState(true);

  const reload = async () => {
    if (!projectId || !drawing) return;
    const l = await api.scenarios(projectId, drawing.id);
    setList(l);
    setSel((cur) => (cur ? l.find((x) => x.id === cur.id) ?? l[0] ?? null : l[0] ?? null));
  };
  useEffect(() => { reload().catch(() => undefined); }, [projectId, drawing?.id]);
  useEffect(() => { if (project) setSettings(structuredClone(project.settings)); }, [project?.id]);
  useEffect(() => {
    if (!projectId || !drawing) return;
    api.runs(projectId, drawing.id, "uncertainty").then(async (r) => setUnc(r[0] ? await api.run(projectId, r[0].id) : null)).catch(() => undefined);
  }, [projectId, drawing?.id]);
  useEffect(() => {
    setResult(null);
    if (!projectId || !drawing || !sel) return;
    api.runs(projectId, drawing.id, "scenario").then(async (r) => {
      for (const it of r) {
        const rec = await api.run(projectId, it.id);
        if (rec.scenario?.id === sel.id) { setResult(rec); return; }
      }
    }).catch(() => undefined);
  }, [projectId, drawing?.id, sel?.id]);

  if (!project || !settings) return <NeedDrawing><div /></NeedDrawing>;
  const resp = settings.response;
  const us = settings.uncertainty;
  const setResp = (k: string, v: any) => setSettings({ ...settings, response: { ...resp, [k]: v } });
  const setUs = (k: string, v: any) => setSettings({ ...settings, uncertainty: { ...us, [k]: v } });
  const upd = (k: keyof HazardScenario, v: any) => sel && setSel({ ...sel, [k]: v });
  const limitFor = (t: HazardType): ImpairmentLimit | undefined => sel?.limits.find((l) => l.hazard_type === t);
  const setLimit = (t: HazardType, patch: Partial<ImpairmentLimit> | null) => {
    if (!sel) return;
    const others = sel.limits.filter((l) => l.hazard_type !== t);
    if (patch === null) return setSel({ ...sel, limits: others });
    const cur = limitFor(t) ?? { hazard_type: t, unit: TYPES.find((x) => x.value === t)!.units[0], value: null };
    setSel({ ...sel, limits: [...others, { ...cur, ...patch }] });
  };

  const create = async () => {
    if (!projectId || !drawing) return;
    const sc = await guard(() => api.createScenario(projectId, drawing.id, { name: `Scenario ${list.length + 1}` }), "Scenario created");
    if (sc) { await reload(); setSel(sc); }
  };
  const save = async () => {
    if (!projectId || !drawing || !sel) return;
    const { id, footprints, import_log, source_files, ...body } = sel;
    const r = await guard(() => api.saveScenario(projectId, drawing.id, id, body), "Scenario saved");
    if (r) { setSel(r); await reload(); }
  };
  const remove = async () => {
    if (!projectId || !drawing || !sel || !confirm(`Delete scenario '${sel.name}'?`)) return;
    await guard(() => api.deleteScenario(projectId, drawing.id, sel.id), "Scenario deleted");
    setSel(null); await reload();
  };
  const doImport = async () => {
    if (!projectId || !drawing || !sel || !file) return;
    const o: any = { time_s: opts.time_s ?? 0, layout: opts.layout };
    if (opts.hazard_type) o.hazard_type = opts.hazard_type;
    if (opts.unit) o.unit = opts.unit;
    if (opts.level) o.level = opts.level;
    const r = await guard(() => api.importHazard(projectId, drawing.id, sel.id, file, o, replace), "Hazard data imported");
    if (r) { setImportLog(r.log); setSel(r.scenario); await reload(); }
  };
  const assess = async () => {
    if (!projectId || !drawing || !sel) return;
    if (st.dirty && !(await st.saveModel())) return;
    await save();
    const r = await guard(() => api.assessScenario(projectId, drawing.id, sel.id, { settings, include_congestion: congestion }), "Scenario assessed");
    if (r) setResult(r);
  };
  const runUnc = async () => {
    if (!projectId || !drawing) return;
    if (st.dirty && !(await st.saveModel())) return;
    const r = await guard(() => api.uncertainty(projectId, drawing.id, { settings, scenario_id: withScenario && sel ? sel.id : undefined }), "Uncertainty runs finished");
    if (r) setUnc(r);
  };
  const saveDefaults = async () => {
    if (!projectId) return;
    await guard(() => api.saveSettings(projectId, settings), "Saved as project defaults");
    st.refreshProject();
  };

  const fpSummary = (sel?.footprints || []).reduce((acc: Record<string, number>, f: any) => {
    const k = `${f.hazard_type} · ${f.time_s} s${f.level ? ` · ${f.level}` : ""}`; acc[k] = (acc[k] || 0) + 1; return acc;
  }, {});
  const sm = result?.summary;

  return (
    <NeedDrawing>
      <PageHeader title="Hazard Scenarios" subtitle="Import consequence results as hazard zones, check which escape routes stay usable over time, and compare escape time (RSET) with the time to impairment (ASET). Limits and times are user inputs."
        actions={<Button variant="primary" icon={<Plus size={14} />} onClick={create}>New scenario</Button>} />
      {result?.provisional && <div className="mb-3"><Badge tone="warn">Provisional – drawing check not complete or unverified geometry</Badge></div>}
      <div className="grid grid-cols-1 xl:grid-cols-[260px_1fr_380px] gap-4 mb-4">
        <Card title="Scenarios" pad={false}>
          <ul>
            {list.map((s) => (
              <li key={s.id}><button className={`w-full text-left px-3 py-2 text-[13px] border-b border-slate-100 ${sel?.id === s.id ? "bg-teal/10 font-semibold" : ""}`} onClick={() => setSel(s)}>
                {s.name}<span className="block text-[11px] text-slate-500">{s.footprints.length} footprint(s) · release {s.release_time_s} s</span>
              </button></li>
            ))}
            {!list.length && <li className="p-3 text-[12px] text-slate-500">No scenarios yet.</li>}
          </ul>
        </Card>

        {sel ? (
          <div className="space-y-4 min-w-0">
            <Card title="Scenario" actions={<div className="flex gap-2"><Button size="sm" icon={<Save size={13} />} onClick={save}>Save</Button><Button size="sm" icon={<Trash2 size={13} />} onClick={remove}>Delete</Button></div>}>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                <Field label="Name" className="col-span-2"><Input value={sel.name} onChange={(e) => upd("name", e.target.value)} /></Field>
                <Field label="Release time after t = 0 (s)"><NumInput value={sel.release_time_s} onChange={(v) => upd("release_time_s", v ?? 0)} /></Field>
                <Field label="Weather"><Input value={sel.weather} onChange={(e) => upd("weather", e.target.value)} /></Field>
                <Field label="Wind from (° from north)"><NumInput value={sel.wind_from_deg} nullable onChange={(v) => upd("wind_from_deg", v)} /></Field>
                <Field label="Wind label"><Input value={sel.wind_label} onChange={(e) => upd("wind_label", e.target.value)} /></Field>
                <Field label="Drawing north (° clockwise from page up)"><NumInput value={sel.drawing_north_deg} onChange={(v) => upd("drawing_north_deg", v ?? 0)} /></Field>
                <Field label="Muster points"><Select value={sel.destination_rule} onChange={(v) => upd("destination_rule", v)} options={[{ value: "any_time", label: "Not used if impaired at any time" }, { value: "on_arrival", label: "Used if reached before impaired" }]} /></Field>
              </div>
              <div className="mt-2"><Toggle checked={sel.time_dependent} onChange={(v) => upd("time_dependent", v)} label="Time-dependent (zones block only from their own time); off = worst-case envelope from the release" /></div>
            </Card>

            <Card title="Impairment limits" sub="User inputs. A hazard type without a limit is not assessed.">
              <table className="tbl">
                <thead><tr><th>Hazard</th><th>Use</th><th>Limit</th><th>Unit</th><th>Basis / note</th></tr></thead>
                <tbody>{TYPES.map((t) => {
                  const l = limitFor(t.value);
                  return (
                    <tr key={t.value}>
                      <td>{t.label}</td>
                      <td><input type="checkbox" checked={!!l} onChange={(e) => setLimit(t.value, e.target.checked ? {} : null)} /></td>
                      <td>{l && (t.value === "toxic" && l.toxic_mode === "toxic_load" ? (
                        <div className="grid grid-cols-3 gap-1">
                          <NumInput placeholder="load ppm^n·min" value={l.toxic_load} nullable onChange={(v) => setLimit(t.value, { toxic_load: v })} />
                          <NumInput placeholder="n" value={l.toxic_exponent_n} nullable onChange={(v) => setLimit(t.value, { toxic_exponent_n: v })} />
                          <NumInput placeholder="exposure s" value={l.exposure_time_s} nullable onChange={(v) => setLimit(t.value, { exposure_time_s: v })} />
                        </div>) : <NumInput value={l.value} nullable onChange={(v) => setLimit(t.value, { value: v })} />)}
                        {l && t.value === "toxic" && <label className="text-[11px] block mt-1"><input type="checkbox" checked={l.toxic_mode === "toxic_load"} onChange={(e) => setLimit(t.value, { toxic_mode: e.target.checked ? "toxic_load" : "concentration" })} /> toxic load (dose)</label>}
                      </td>
                      <td>{l && <Select value={l.unit} onChange={(v) => setLimit(t.value, { unit: v })} options={t.units} />}</td>
                      <td>{l && <Input value={l.basis ?? ""} onChange={(e) => setLimit(t.value, { basis: e.target.value })} />}</td>
                    </tr>);
                })}</tbody>
              </table>
            </Card>

            <Card title="Import hazard data" sub="CSV / Excel (contour points or grid), GeoJSON polygons, ASCII DXF polylines. Coordinates are placed on the drawing with the mapping below.">
              <div className="grid grid-cols-2 md:grid-cols-6 gap-2 items-end">
                <Field label="File" className="col-span-2"><input type="file" accept=".csv,.txt,.xlsx,.geojson,.json,.dxf" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="text-[12px]" /></Field>
                <Field label="Default type"><Select value={opts.hazard_type} onChange={(v) => setOpts({ ...opts, hazard_type: v })} options={[{ value: "", label: "from file" }, ...TYPES.map((t) => ({ value: t.value, label: t.label }))]} /></Field>
                <Field label="Default unit"><Input value={opts.unit} placeholder="from file" onChange={(e) => setOpts({ ...opts, unit: e.target.value })} /></Field>
                <Field label="Default time (s)"><NumInput value={opts.time_s} onChange={(v) => setOpts({ ...opts, time_s: v ?? 0 })} /></Field>
                <Field label="Table layout"><Select value={opts.layout} onChange={(v) => setOpts({ ...opts, layout: v })} options={["auto", "contour", "grid"]} /></Field>
              </div>
              <div className="flex gap-3 items-center mt-2">
                <Toggle checked={replace} onChange={setReplace} label="Replace existing footprints" />
                <Button size="sm" icon={<Upload size={13} />} onClick={doImport} disabled={!file}>Import</Button>
              </div>
              <div className="grid grid-cols-2 md:grid-cols-6 gap-2 mt-3">
                <Field label="Coordinates"><Select value={sel.mapping.units} onChange={(v) => upd("mapping", { ...sel.mapping, units: v })} options={[{ value: "page", label: "drawing units" }, { value: "m", label: "metres (site)" }]} /></Field>
                <Field label="File ref. point x / y"><div className="flex gap-1"><NumInput value={sel.mapping.ref_file[0]} onChange={(v) => upd("mapping", { ...sel.mapping, ref_file: [v ?? 0, sel.mapping.ref_file[1]] })} /><NumInput value={sel.mapping.ref_file[1]} onChange={(v) => upd("mapping", { ...sel.mapping, ref_file: [sel.mapping.ref_file[0], v ?? 0] })} /></div></Field>
                <Field label="On drawing x / y"><div className="flex gap-1"><NumInput value={sel.mapping.origin_page[0]} onChange={(v) => upd("mapping", { ...sel.mapping, origin_page: [v ?? 0, sel.mapping.origin_page[1]] })} /><NumInput value={sel.mapping.origin_page[1]} onChange={(v) => upd("mapping", { ...sel.mapping, origin_page: [sel.mapping.origin_page[0], v ?? 0] })} /></div></Field>
                <Field label="Rotation (° anticlockwise)"><NumInput value={sel.mapping.rotation_deg} onChange={(v) => upd("mapping", { ...sel.mapping, rotation_deg: v ?? 0 })} /></Field>
                <Field label="Scale"><NumInput value={sel.mapping.scale} onChange={(v) => upd("mapping", { ...sel.mapping, scale: v ?? 1 })} /></Field>
                <div className="pt-5"><Toggle checked={sel.mapping.y_up} onChange={(v) => upd("mapping", { ...sel.mapping, y_up: v })} label="File y up" /></div>
              </div>
              <div className="mt-3 text-[12px]">
                {Object.entries(fpSummary).map(([k, n]) => <Badge key={k} className="mr-1">{k}: {n}</Badge>)}
                {sel.source_files.length > 0 && <p className="text-slate-500 mt-1">Files: {sel.source_files.join(", ")}</p>}
                {importLog.length > 0 && <ul className="mt-1 text-slate-600">{importLog.map((m, i) => <li key={i} className={m.level === "warning" ? "text-amber-800" : ""}>• {m.message}</li>)}</ul>}
              </div>
            </Card>
          </div>
        ) : <Card title="Scenario"><p className="text-[13px] text-slate-500">Create a scenario to import hazard data.</p></Card>}

        <div className="space-y-4">
          <Card title="Response time line" sub="t = 0 is the start of the event. Replaces the older pre-movement allowances when on.">
            <Toggle checked={!!resp.enabled} onChange={(v) => setResp("enabled", v)} label="Use detection + alarm + pre-movement" />
            <div className="grid grid-cols-3 gap-2 mt-2">
              <Field label="Detection (s)"><NumInput value={resp.detection_s} onChange={(v) => setResp("detection_s", v ?? 0)} /></Field>
              <Field label="Alarm (s)"><NumInput value={resp.alarm_s} onChange={(v) => setResp("alarm_s", v ?? 0)} /></Field>
              <Field label="Pre-movement (s)"><NumInput value={resp.default_pre_movement_s} onChange={(v) => setResp("default_pre_movement_s", v ?? 0)} /></Field>
            </div>
            <p className="text-[11px] text-slate-500 mt-2">Per category (overrides the default):</p>
            {resp.pre_movement.map((p: any, i: number) => (
              <div key={i} className="grid grid-cols-[1fr_80px_24px] gap-1 mt-1">
                <Input value={p.category} onChange={(e) => setResp("pre_movement", resp.pre_movement.map((x: any, j: number) => j === i ? { ...x, category: e.target.value } : x))} />
                <NumInput value={p.pre_movement_s} onChange={(v) => setResp("pre_movement", resp.pre_movement.map((x: any, j: number) => j === i ? { ...x, pre_movement_s: v ?? 0 } : x))} />
                <button onClick={() => setResp("pre_movement", resp.pre_movement.filter((_: any, j: number) => j !== i))}><Trash2 size={13} /></button>
              </div>
            ))}
            <Button size="sm" className="mt-2" icon={<Plus size={13} />} onClick={() => setResp("pre_movement", [...resp.pre_movement, { category: "contractor", pre_movement_s: resp.default_pre_movement_s, distribution: { kind: "fixed" }, basis: "User input" }])}>Category</Button>
            <div className="grid grid-cols-2 gap-2 mt-3">
              <Field label="ASET basis"><Select value={settings.aset_rset.basis ?? "arrival"} onChange={(v) => setSettings({ ...settings, aset_rset: { ...settings.aset_rset, basis: v as "arrival" | "strict" } })} options={[{ value: "arrival", label: "Arrival: margin when each point is reached" }, { value: "strict", label: "Strict: first impairment anywhere on route" }]} /></Field>
              <div />
              <Field label="ASET − RSET margin limit (s)"><NumInput value={settings.aset_rset.min_margin_s} onChange={(v) => setSettings({ ...settings, aset_rset: { ...settings.aset_rset, min_margin_s: v ?? 0 } })} /></Field>
              <Field label="Reroute around queues: threshold (s)"><NumInput value={settings.rerouting.threshold_s} onChange={(v) => setSettings({ ...settings, rerouting: { ...settings.rerouting, threshold_s: v ?? 10 } })} /></Field>
            </div>
            <div className="mt-2 space-y-1">
              <Toggle checked={!!settings.rerouting.enabled} onChange={(v) => setSettings({ ...settings, rerouting: { ...settings.rerouting, enabled: v } })} label="Crowd model: reroute around queues" />
              <Toggle checked={congestion} onChange={setCongestion} label="Include congestion (crowd simulation)" />
            </div>
            <div className="flex gap-2 mt-3">
              <Button variant="primary" size="sm" icon={<Play size={13} />} onClick={assess} disabled={!sel}>Assess scenario</Button>
              <Button size="sm" onClick={saveDefaults}>Save as defaults</Button>
            </div>
          </Card>
        </div>
      </div>

      {result && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">
            <Stat label="Unaffected" value={sm.unaffected} tone="ok" hint={`${sm.persons_unaffected} persons`} />
            <Stat label="Rerouted" value={sm.rerouted} tone={sm.rerouted ? "warn" : "ok"} hint={`${sm.persons_rerouted} persons`} />
            <Stat label="No viable route" value={sm.no_viable_route} tone={sm.no_viable_route ? "bad" : "ok"} hint={`${sm.persons_no_viable_route} persons`} />
            <Stat label="Below ASET/RSET margin" value={sm.below_margin} tone={sm.below_margin ? "bad" : "ok"} hint={sm.min_margin_s != null ? `lowest margin ${fmt(sm.min_margin_s)} s` : undefined} />
            <Stat label="Clearance (scenario)" value={sm.clearance_time_s == null ? (sm.stranded ? "Incomplete" : "–") : fmt(sm.clearance_time_s, 0)} unit={sm.clearance_time_s == null ? undefined : "s"} tone="teal" hint={sm.caught_by_hazard ? `${sm.caught_by_hazard} caught by the hazard` : undefined} />
          </div>
          <Card title="Normal vs scenario, ASET / RSET" sub={`Seconds from the start of the event. ASET basis: ${sm.aset_basis === "strict" ? "strict (first impairment anywhere on the route)" : "arrival (margin when each point of the route is reached; ASET = RSET + margin)"}`} pad={false} className="mb-4">
            <div className="overflow-x-auto">
              <table className="tbl">
                <thead><tr><th>Location</th><th className="text-right">Pers.</th><th className="text-right">Normal</th><th className="text-right">Scenario</th><th className="text-right">Increase</th><th>Status</th><th>Destination</th>
                  <th className="text-right">Detect.</th><th className="text-right">Alarm</th><th className="text-right">Pre-mov.</th><th className="text-right">Travel</th><th className="text-right">Delays</th><th className="text-right">Congest.</th><th className="text-right">RSET</th><th className="text-right">ASET</th><th className="text-right">Margin</th><th className="text-right">{sm.aset_basis === "strict" ? "Arrival margin" : "Strict margin"}</th><th>ASET/RSET</th></tr></thead>
                <tbody>{result.locations.map((r: any) => {
                  const b = r.rset || {};
                  return (
                    <tr key={r.location_id}>
                      <td className="font-medium text-navy">{r.name}</td><td className="num">{r.personnel}</td><td className="num">{fmt(r.normal_time_s)}</td><td className="num">{fmt(r.scenario_time_s)}</td><td className="num">{fmt(r.increase_s)}</td>
                      <td><Badge tone={statusTone(r.scenario_status)}>{r.scenario_status}</Badge></td><td className="text-[12px]">{r.scenario_destination || r.reason || "–"}</td>
                      <td className="num">{fmt(b.detection_s)}</td><td className="num">{fmt(b.alarm_s)}</td><td className="num">{r.rset ? fmt((b.pre_movement_s || 0) + (b.other_allowances_s || 0) + (b.start_delay_s || 0)) : "–"}</td><td className="num">{fmt(b.travel_s)}</td><td className="num">{fmt(b.route_delays_s)}</td><td className="num">{fmt(b.congestion_s)}</td>
                      <td className="num font-semibold">{fmt(b.rset_s)}</td><td className="num">{r.aset_s == null ? "not reached" : fmt(r.aset_s)}</td><td className="num">{fmt(r.margin_s)}</td><td className="num text-slate-500">{fmt(sm.aset_basis === "strict" ? r.margin_arrival_s : r.margin_strict_s)}</td>
                      <td><Badge tone={statusTone(r.aset_status)}>{r.aset_status}</Badge></td>
                    </tr>);
                })}</tbody>
              </table>
            </div>
          </Card>
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 mb-4">
            <Card title="Muster points / destinations" pad={false}>
              <table className="tbl">
                <thead><tr><th>Destination</th><th className="text-right">Impaired at s</th><th>Usable</th><th>Wind</th><th className="text-right">Persons normal / scenario</th><th className="text-right">Capacity</th></tr></thead>
                <tbody>{result.destinations.map((d: any) => (
                  <tr key={d.destination_id}><td>{d.name}</td><td className="num">{d.impaired_s == null ? "not reached" : fmt(d.impaired_s, 0)}</td><td>{d.usable ? <Badge tone="ok">yes</Badge> : <Badge tone="bad">no</Badge>}</td><td>{d.wind || "–"}</td><td className="num">{d.persons_normal} / {d.persons_scenario}{d.over_capacity && <Badge tone="bad" className="ml-1">over</Badge>}</td><td className="num">{d.capacity ?? "–"}</td></tr>
                ))}</tbody>
              </table>
            </Card>
            <Card title="Warnings and assumptions">
              <ul className="text-[12px] text-amber-800">{result.warnings.map((w: string, i: number) => <li key={i}>• {w}</li>)}</ul>
              <ul className="text-[11px] text-slate-600 mt-2">{result.assumptions.map((w: string, i: number) => <li key={i}>– {w}</li>)}</ul>
            </Card>
          </div>
        </>
      )}

      <Card title="Uncertainty: P50 / P90 / P95 and sensitivity" sub="Monte Carlo over walking speed, pre-movement time and head count with a fixed seed. Distributions are user inputs."
        actions={<Button variant="primary" size="sm" icon={<Dice5 size={13} />} onClick={runUnc}>Run</Button>}>
        <div className="grid grid-cols-2 md:grid-cols-6 gap-2 items-end">
          <Field label="Runs (individual)"><NumInput value={us.iterations} onChange={(v) => setUs("iterations", v ?? 200)} /></Field>
          <Field label="Crowd simulations"><NumInput value={us.clearance_iterations} onChange={(v) => setUs("clearance_iterations", v ?? 40)} /></Field>
          <Field label="Seed"><NumInput value={us.seed} onChange={(v) => setUs("seed", v ?? 1)} /></Field>
          <Field label="Head count ± %"><NumInput value={us.people_variation_pct} onChange={(v) => setUs("people_variation_pct", v ?? 0)} /></Field>
          <div className="col-span-2 space-y-1">
            <Toggle checked={!!us.sample_pre_movement} onChange={(v) => setUs("sample_pre_movement", v)} label="Sample pre-movement" />
            <Toggle checked={withScenario} onChange={setWithScenario} label={`With the selected scenario${sel ? ` (${sel.name})` : ""}`} />
          </div>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mt-2">
          <div><p className="text-[11px] font-medium text-slate-600 mb-1">Walking-speed factor</p><DistEditor value={us.speed_factor} onChange={(d) => setUs("speed_factor", d)} /></div>
          <div><p className="text-[11px] font-medium text-slate-600 mb-1">Pre-movement (default category, s)</p><DistEditor value={resp.default_distribution} onChange={(d) => setResp("default_distribution", d)} /></div>
        </div>
        {unc && (
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 mt-4">
            <div>
              <p className="text-[12px] mb-1">Clearance P50 / P90 / P95: <b>{fmt(unc.clearance.p50)} / {fmt(unc.clearance.p90)} / {fmt(unc.clearance.p95)} s</b> (deterministic {fmt(unc.clearance.deterministic_s)} s)
                {unc.clearance.p90 == null && unc.clearance.evacuated_only && <> · evacuated only P90 {fmt(unc.clearance.evacuated_only.p90)} s</>}</p>
              <table className="tbl">
                <thead><tr><th>Location</th><th className="text-right">Deterministic</th><th className="text-right">P50</th><th className="text-right">P90</th><th className="text-right">P95</th><th className="text-right">No route %</th></tr></thead>
                <tbody>{unc.individual.map((r: any) => (
                  <tr key={r.location_id}><td>{r.name}</td><td className="num">{fmt(r.deterministic_s)}</td><td className="num">{fmt(r.p50)}</td><td className="num font-semibold">{fmt(r.p90)}</td><td className="num">{fmt(r.p95)}</td><td className="num">{fmt(r.no_viable_route_pct)}</td></tr>
                ))}</tbody>
              </table>
            </div>
            <div>
              <table className="tbl">
                <thead><tr><th>Input (±%)</th><th className="text-right">Max individual low / high</th><th className="text-right">Clearance low / high</th><th className="text-right">Swing</th></tr></thead>
                <tbody>{unc.sensitivity.map((r: any) => (
                  <tr key={r.input}><td>{r.input} (±{r.change_pct})</td><td className="num">{fmt(r.low_max_individual_s)} / {fmt(r.high_max_individual_s)}</td><td className="num">{fmt(r.low_clearance_s)} / {fmt(r.high_clearance_s)}</td><td className="num">{fmt(r.clearance_swing_s)}</td></tr>
                ))}</tbody>
              </table>
              <ul className="text-[12px] text-amber-800 mt-2">{unc.warnings.map((w: string, i: number) => <li key={i}>• {w}</li>)}</ul>
            </div>
          </div>
        )}
      </Card>
    </NeedDrawing>
  );
}
