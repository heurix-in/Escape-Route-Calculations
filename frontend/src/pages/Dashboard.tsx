import { AlertOctagon, AlertTriangle, Clock, FileStack, Flag, GitBranch, Info, MapPin, Route, Sparkles, Users, XOctagon } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Badge, Button, Card, Empty, PageHeader, Stat } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";

export default function Dashboard() {
  const st = useStore();
  const nav = useNavigate();
  const [dash, setDash] = useState<any>(null);
  const load = () => api.dashboard().then(setDash).catch(() => undefined);
  useEffect(() => { load(); }, [st.projectId, st.run?.id]);

  const run = st.run;
  const s = run?.summary;
  const crit = st.project?.settings.criteria.max_travel_time_s;
  const chart = (run?.results || []).filter((r) => r.total_time_s !== undefined).map((r) => ({
    name: r.name.length > 16 ? r.name.slice(0, 15) + "…" : r.name, walk: r.walk_time_s, vert: r.vertical_time_s, delay: r.additional_delay_s, total: r.total_time_s,
  }));
  const affected = dash?.recent_revisions?.length;

  const demo = async () => {
    const r = await guard(() => api.demo(), "Demo project created (Rev A & Rev B)");
    if (r) { await st.loadProjects(); await st.openProject(r.project.id, r.drawings.A); load(); }
  };

  if (dash && dash.projects.length === 0) {
    return (
      <div className="max-w-3xl mx-auto mt-10">
        <Card>
          <Empty icon={<Sparkles />} title="Welcome to EVAQ"
            action={<div className="flex gap-2 justify-center"><Button variant="primary" onClick={demo}>Load demo plant</Button><Button onClick={() => nav("/projects")}>Create project</Button></div>}>
            Upload plant layout PDFs, interpret escape routes, place personnel locations and calculate verified escape distances,
            travel times, alternative routes and revision impacts. Start with the demo plant to see a complete workflow.
          </Empty>
        </Card>
      </div>
    );
  }

  return (
    <div className="space-y-4 max-w-[1600px]">
      <PageHeader title="Dashboard" subtitle={st.project ? `${st.project.info.name} · ${st.drawing ? `Rev ${st.drawing.revision_label}` : "no drawing"}${run ? ` · latest run ${new Date(run.created_at).toLocaleString()}` : ""}` : "Portfolio overview"}
        actions={<><Button onClick={demo} icon={<Sparkles size={14} />}>Load demo plant</Button><Button variant="primary" onClick={() => nav("/calculations")} icon={<Route size={14} />}>Route calculations</Button></>} />
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <Stat label="Starting locations" value={s?.total_locations ?? st.model?.locations.length ?? "–"} icon={<MapPin size={14} />} />
        <Stat label="Personnel represented" value={s?.total_personnel ?? st.model?.locations.reduce((a, l) => a + l.personnel, 0) ?? "–"} icon={<Users size={14} />} />
        <Stat label="Safe destinations" value={s?.total_destinations ?? st.model?.destinations.length ?? "–"} icon={<Flag size={14} />} hint={s ? `${s.available_destinations} available` : undefined} />
        <Stat label="Valid escape routes" value={s ? `${s.valid_routes}/${s.total_locations}` : "–"} tone="ok" icon={<Route size={14} />} />
        <Stat label="No valid route" value={s?.no_route ?? "–"} tone={s?.no_route ? "bad" : "ok"} icon={<XOctagon size={14} />} hint={s?.personnel_without_route ? `${s.personnel_without_route} personnel` : undefined} />
        <Stat label="Average travel time" value={fmt(s?.average_time_s, 0)} unit="s" icon={<Clock size={14} />} />
        <Stat label="Maximum travel time" value={fmt(s?.max_time_s, 0)} unit="s" tone={crit && s?.max_time_s && s.max_time_s > crit ? "bad" : undefined} icon={<Clock size={14} />} hint={crit ? `criterion ${crit} s` : "no criterion set"} />
        <Stat label="Exceeding criteria" value={s?.exceeding_criteria ?? "–"} tone={s?.exceeding_criteria ? "bad" : "ok"} icon={<AlertOctagon size={14} />} />
        <Stat label="Single-route dependent" value={s?.single_route_dependent ?? "–"} tone={s?.single_route_dependent ? "warn" : "ok"} icon={<GitBranch size={14} />} />
        <Stat label="Drawing revisions" value={st.drawings.length} icon={<FileStack size={14} />} hint={affected ? `${affected} across portfolio` : undefined} />
      </div>
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <Card title="Escape time by location" sub="A walking + B vertical + C delays (free-flow, individual)" className="xl:col-span-2">
          {chart.length ? (
            <div className="h-72">
              <ResponsiveContainer>
                <BarChart data={chart} margin={{ left: 0, right: 10, top: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                  <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} angle={-15} textAnchor="end" height={50} />
                  <YAxis tick={{ fontSize: 11 }} unit=" s" />
                  <Tooltip formatter={(v: number) => `${v.toFixed(1)} s`} />
                  <Bar dataKey="walk" stackId="a" name="Walking" fill="#183B64" />
                  <Bar dataKey="vert" stackId="a" name="Vertical" fill="#7C3AED" />
                  <Bar dataKey="delay" stackId="a" name="Delays" fill="#F59E0B" radius={[4, 4, 0, 0]}>
                    {chart.map((c, i) => <Cell key={i} />)}
                  </Bar>
                  {crit && <ReferenceLine y={crit} stroke="#DC3545" strokeDasharray="6 4" label={{ value: `criterion ${crit} s`, fontSize: 11, fill: "#DC3545", position: "insideTopRight" }} />}
                </BarChart>
              </ResponsiveContainer>
            </div>
          ) : <Empty title="No calculation yet" action={<Button variant="primary" onClick={() => nav("/calculations")}>Run calculation</Button>}>Calculate escape routes for the active drawing.</Empty>}
        </Card>
        <Card title="Critical engineering alerts" sub={`${dash?.alerts?.length || 0} alerts`}>
          <div className="space-y-2 max-h-72 overflow-auto">
            {(dash?.alerts || []).length === 0 && <p className="text-[13px] text-slate-500">No alerts.</p>}
            {(dash?.alerts || []).map((a: any, i: number) => (
              <div key={i} className="flex gap-2 items-start text-[12px] p-2 rounded-lg bg-slate-50">
                {a.level === "critical" ? <AlertOctagon size={15} className="text-bad shrink-0" /> : a.level === "warning" ? <AlertTriangle size={15} className="text-warn shrink-0" /> : <Info size={15} className="text-deep shrink-0" />}
                <div><div className="font-medium text-navy">{a.project}</div><div className="text-slate-600">{a.message}</div></div>
              </div>
            ))}
          </div>
        </Card>
      </div>
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="xl:col-span-2 grid grid-cols-1 md:grid-cols-2 gap-3">
          {(dash?.projects || []).map((p: any) => (
            <button key={p.project.id} onClick={async () => { await st.openProject(p.project.id); }}
              className={`text-left bg-white rounded-xl shadow-panel border p-4 hover:border-teal transition-colors ${p.project.id === st.projectId ? "border-teal ring-2 ring-teal/20" : "border-slate-200/70"}`}>
              <div className="flex items-start gap-2">
                <div className="min-w-0">
                  <div className="font-semibold text-navy truncate">{p.project.info.name}</div>
                  <div className="text-[12px] text-slate-500 truncate">{p.project.info.facility} · {p.project.info.project_number}</div>
                </div>
                <div className="ml-auto">{p.calibrated ? <Badge tone="ok">Calibrated</Badge> : <Badge tone="warn">Calibration needed</Badge>}</div>
              </div>
              <div className="grid grid-cols-4 gap-2 mt-3 text-center">
                {[["Rev", p.active_revision || "–"], ["Locations", p.locations], ["Max time", p.latest_run ? `${fmt(p.latest_run.summary.max_time_s, 0)} s` : "–"], ["No route", p.latest_run ? p.latest_run.summary.no_route : "–"]].map(([k, v]) => (
                  <div key={k as string} className="bg-slate-50 rounded-lg py-1.5"><div className="text-[10px] uppercase text-slate-500">{k}</div><div className="font-semibold text-navy text-sm">{v}</div></div>
                ))}
              </div>
            </button>
          ))}
        </div>
        <Card title="Recent drawing revisions">
          <div className="space-y-1.5">
            {(dash?.recent_revisions || []).map((r: any) => (
              <div key={r.drawing_id} className="flex items-center gap-2 text-[12px] py-1 border-b border-slate-100 last:border-0">
                <Badge tone="blue">Rev {r.revision}</Badge>
                <div className="min-w-0"><div className="truncate text-navy font-medium">{r.filename}</div><div className="text-slate-500 truncate">{r.project} · {new Date(r.uploaded_at).toLocaleDateString()}</div></div>
                <div className="ml-auto">{r.status === "approved" ? <Badge tone="ok">approved</Badge> : r.status === "superseded" ? <Badge>superseded</Badge> : <Badge tone="warn">draft</Badge>}</div>
              </div>
            ))}
          </div>
        </Card>
      </div>
    </div>
  );
}
