import { Flame, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import DrawingCanvas from "../components/DrawingCanvas";
import { Badge, Button, Card, Field, NeedDrawing, NumInput, PageHeader, Select, StatusBadge, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { bandColor } from "../lib/geom";
import { fmt, guard, useStore } from "../lib/store";
import type { HeatBand, RouteResult } from "../lib/types";

export default function HeatmapPage() {
  const st = useStore();
  const { project, projectId, drawing, heat } = st;
  const [cat, setCat] = useState("normal");
  const [pre, setPre] = useState(false);
  const [bands, setBands] = useState<HeatBand[]>([]);
  const [probe, setProbe] = useState<RouteResult | null>(null);
  useEffect(() => { if (project) setBands(structuredClone(project.settings.heat_bands)); }, [project?.id]);
  useEffect(() => { st.setLayer("heatmap", true); st.setLayer("routes", false); return () => { st.setLayer("heatmap", false); st.setLayer("routes", true); }; }, []);

  const compute = async (b?: HeatBand[]) => {
    if (!projectId || !drawing || !project) return;
    if (st.dirty && !(await st.saveModel())) return;
    if (b && b.length && JSON.stringify(b) !== JSON.stringify(project.settings.heat_bands)) {
      await api.saveSettings(projectId, { ...project.settings, heat_bands: b });
      await st.refreshProject();
    }
    const h = await guard(() => api.heatmap(projectId, drawing.id, { category: cat, include_pre_movement: pre }));
    if (h) st.setHeat(h);
  };
  useEffect(() => { if (drawing?.calibration.status === "confirmed" && !heat) compute(); }, [drawing?.id]);

  const hist = useMemo(() => {
    if (!heat) return [];
    const counts = new Map<string, number>();
    const step = 2 * (project?.settings.heat_step_m || 2);
    for (const s of heat.segments) for (const v of s.values) {
      const lbl = v === null ? "no route" : (bands.find((b) => b.max_s === null || v <= b.max_s)?.label || "");
      counts.set(lbl, (counts.get(lbl) || 0) + step / 2);
    }
    return [...bands.map((b) => ({ name: b.label, m: Math.round(counts.get(b.label) || 0), color: b.color })), { name: "no route", m: Math.round(counts.get("no route") || 0), color: "#6B21A8" }];
  }, [heat, bands, project]);

  return (
    <NeedDrawing>
      <PageHeader title="Heatmap Analysis" subtitle="Escape travel time to the nearest available destination along the verified walkable network. Bands are visualisation aids, not regulatory acceptance limits."
        actions={<Button variant="primary" icon={<RefreshCw size={14} />} onClick={() => compute()}>Recalculate heatmap</Button>} />
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_380px] gap-4">
        <DrawingCanvas className="h-[calc(100vh-170px)] min-h-[560px]" tools={["probe", "select", "pan", "measure"]} defaultTool="probe" probeRoute={probe}
          onProbe={async (x, y) => {
            const r = await guard(() => api.routeFromPoint(projectId!, drawing!.id, { x, y, category: cat, level: st.level === "all" ? st.model?.levels[0]?.id || "L0" : st.level }));
            if (r) setProbe(r);
          }} />
        <div className="space-y-4 xl:max-h-[calc(100vh-170px)] overflow-auto pr-1">
          <Card title="Point query" sub="Click anywhere on the walkable network">
            {!probe ? <p className="text-[12px] text-slate-500">Select the probe tool and click on the drawing near a route segment.</p> : (
              <div className="text-[12px] space-y-1.5">
                <StatusBadge status={probe.status} flags={probe.flags} />
                {probe.total_time_s !== undefined ? (
                  <>
                    <div className="text-2xl font-semibold text-navy tabular-nums">{fmt(probe.total_time_s)} s <span className="text-sm font-normal text-slate-500">to {probe.destination_name}</span></div>
                    <div>{fmt(probe.distance_m)} m · walk {fmt(probe.walk_time_s)} s · vertical {fmt(probe.vertical_time_s)} s · delays {fmt(probe.additional_delay_s)} s</div>
                    <div className="text-slate-500">Access leg {fmt(probe.access_leg_m)} m · {probe.segments?.length} segments · {probe.independent_routes >= 2 ? "independent alternative available" : "single-route dependent"}</div>
                  </>
                ) : probe.warnings.map((w, i) => <div key={i} className="text-bad">{w}</div>)}
              </div>
            )}
          </Card>
          <Card title="Heatmap settings">
            <div className="grid grid-cols-2 gap-2 mb-3">
              <Field label="Personnel category"><Select value={cat} onChange={setCat} options={Object.values(project?.settings.speed_profiles || {}).map((p) => ({ value: p.id, label: p.name }))} /></Field>
              <div className="pt-5"><Toggle checked={pre} onChange={setPre} label="Add pre-movement" /></div>
            </div>
            <div className="text-[11px] font-semibold text-slate-600 mb-1">Colour bands</div>
            <div className="space-y-1.5">
              {bands.map((b, i) => (
                <div key={i} className="grid grid-cols-[32px_1fr_80px_24px] gap-1.5 items-center">
                  <input type="color" value={b.color} onChange={(e) => setBands(bands.map((x, j) => j === i ? { ...x, color: e.target.value } : x))} className="w-8 h-7 rounded" />
                  <input className="border rounded-md px-2 py-1 text-[12px]" value={b.label} onChange={(e) => setBands(bands.map((x, j) => j === i ? { ...x, label: e.target.value } : x))} />
                  <NumInput nullable value={b.max_s} placeholder="∞" onChange={(v) => setBands(bands.map((x, j) => j === i ? { ...x, max_s: v } : x))} />
                  <button className="text-slate-400 hover:text-bad" onClick={() => setBands(bands.filter((_, j) => j !== i))}><Trash2 size={13} /></button>
                </div>
              ))}
            </div>
            <div className="flex gap-2 mt-2">
              <Button size="sm" icon={<Plus size={13} />} onClick={() => setBands([...bands.slice(0, -1), { max_s: (bands[bands.length - 2]?.max_s || 0) + 60, color: "#B91C1C", label: "new band" }, ...bands.slice(-1)])}>Band</Button>
              <Button size="sm" variant="primary" icon={<Flame size={13} />} disabled={!bands.length} onClick={() => compute(bands)}>Apply</Button>
            </div>
          </Card>
          <Card title="Network length by band">
            {heat ? (
              <>
                <div className="h-44">
                  <ResponsiveContainer>
                    <BarChart data={hist}><CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" /><XAxis dataKey="name" tick={{ fontSize: 10 }} /><YAxis tick={{ fontSize: 10 }} unit=" m" /><Tooltip formatter={(v: number) => `${v} m`} />
                      <Bar dataKey="m">{hist.map((h, i) => <Cell key={i} fill={h.color} />)}</Bar></BarChart>
                  </ResponsiveContainer>
                </div>
                <div className="text-[12px] text-slate-600 mt-1">{heat.provisional && <Badge tone="warn">Provisional</Badge>} Max {fmt(heat.max_s)} s · {heat.unreachable_samples} sample points without a valid route <span className="inline-block w-3 h-3 rounded-sm align-middle" style={{ background: bandColor(null, bands) }} /></div>
              </>
            ) : <p className="text-[12px] text-slate-500">Confirm calibration and verify the network, then calculate.</p>}
            {heat?.warnings.slice(0, 5).map((w, i) => <div key={i} className="text-[11px] text-amber-700">• {w}</div>)}
          </Card>
          <Card><p className="text-[11px] text-slate-500">Values are computed by graph propagation from every available destination and shown only along verified route segments – never across open or non-walkable areas. <Badge>free-flow</Badge></p></Card>
        </div>
      </div>
    </NeedDrawing>
  );
}
