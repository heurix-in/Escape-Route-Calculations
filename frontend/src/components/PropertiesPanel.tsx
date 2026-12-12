import { CheckCircle2, Trash2, XCircle } from "lucide-react";
import type { ReactNode } from "react";
import { edgePolyline, polyLen } from "../lib/geom";
import { useStore } from "../lib/store";
import type { Area, Destination, Edge, Location, Node, Zone } from "../lib/types";
import { Badge, Button, Field, Input, NumInput, Select, Toggle } from "./ui";

const EDGE_KINDS = ["walkway", "corridor", "platform", "road", "exit_route", "door_passage", "ramp", "stair", "ladder"];
const NODE_TYPES = ["junction", "door", "gate", "exit", "stair_landing", "ladder_landing", "access"];
const ZONE_KINDS = ["obstacle", "restricted", "wall", "building", "walkable_confirmed", "walkable_proposed", "unclassified"];
const AREA_CATS = ["process", "utility", "tank_farm", "building", "platform", "pipe_rack", "jetty", "other"];
const DEST_CATS = ["primary_muster", "secondary_muster", "temporary_refuge", "safe_area", "assembly_area"];

export default function PropertiesPanel({ empty }: { empty?: ReactNode }) {
  const { model, selection, edit, select, drawing, project } = useStore();
  if (!model || !selection) return <div className="text-[12px] text-slate-500 p-1">{empty || "Select an element on the drawing to edit its properties."}</div>;
  const mpu = drawing?.calibration.metres_per_unit;
  const levels = model.levels.map((l) => ({ value: l.id, label: `${l.name} (${l.id})` }));
  const profiles = Object.values(project?.settings.speed_profiles || {}).map((p) => ({ value: p.id, label: p.name }));

  const del = () => {
    edit((m) => {
      if (selection.type === "node") { m.nodes = m.nodes.filter((n) => n.id !== selection.id); m.edges = m.edges.filter((e) => e.a !== selection.id && e.b !== selection.id); }
      if (selection.type === "edge") m.edges = m.edges.filter((e) => e.id !== selection.id);
      if (selection.type === "zone") m.zones = m.zones.filter((z) => z.id !== selection.id);
      if (selection.type === "area") m.areas = (m.areas || []).filter((z) => z.id !== selection.id);
      if (selection.type === "location") m.locations = m.locations.filter((z) => z.id !== selection.id);
      if (selection.type === "destination") m.destinations = m.destinations.filter((z) => z.id !== selection.id);
    });
    select(null);
  };

  const header = (title: string, extra?: ReactNode) => (
    <div className="flex items-center gap-2 mb-3">
      <h4 className="font-semibold text-navy text-sm">{title}</h4>
      <span className="font-mono text-[11px] text-slate-500">{selection.id}</span>
      <div className="ml-auto flex gap-1">{extra}<Button size="sm" variant="ghost" icon={<Trash2 size={13} />} onClick={del} title="Delete" /></div>
    </div>
  );

  if (selection.type === "edge") {
    const e = model.edges.find((x) => x.id === selection.id);
    if (!e) return null;
    const up = (f: (x: Edge) => void) => edit((m) => f(m.edges.find((x) => x.id === e.id)!));
    const pl = edgePolyline(model, e);
    const L = pl ? polyLen(pl) : 0;
    return (
      <div className="space-y-2.5">
        {header("Route segment", <VerifyButtons status={e.status} onSet={(s) => up((x) => { x.status = s; x.needs_review = false; })} />)}
        <div className="flex flex-wrap gap-1">
          <Badge tone={e.status === "confirmed" ? "ok" : e.status === "proposed" ? "warn" : "bad"}>{e.status}</Badge>
          <Badge>{e.source}</Badge>
          <Badge tone="blue">conf. {(e.confidence * 100).toFixed(0)}%</Badge>
          {e.needs_review && <Badge tone="warn">needs review</Badge>}
        </div>
        {e.label && <p className="text-[11px] text-slate-500">{e.label}</p>}
        <div className="text-[12px] text-slate-600">Plan length: <b>{mpu ? `${(L * mpu).toFixed(2)} m` : `${L.toFixed(1)} units`}</b> · {e.a} → {e.b}</div>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Type"><Select value={e.kind} onChange={(v) => up((x) => { x.kind = v as any; })} options={EDGE_KINDS} /></Field>
          <Field label="Clear width (m)"><NumInput nullable value={e.width_m} onChange={(v) => up((x) => { x.width_m = v; })} /></Field>
          <Field label="Rise a→b (m)" hint="blank = level difference"><NumInput nullable value={e.rise_m} onChange={(v) => up((x) => { x.rise_m = v; })} /></Field>
          <Field label="Measured length (m)" hint="overrides drawing"><NumInput nullable value={e.length_override_m} onChange={(v) => up((x) => { x.length_override_m = v; })} /></Field>
          <Field label="Speed factor"><NumInput value={e.speed_factor} step={0.05} onChange={(v) => up((x) => { x.speed_factor = v || 1; })} /></Field>
          <Field label="Access delay (s)"><NumInput value={e.delay_s} onChange={(v) => up((x) => { x.delay_s = v || 0; })} /></Field>
        </div>
        <Field label="Label"><Input value={e.label} onChange={(ev) => up((x) => { x.label = ev.target.value; })} /></Field>
        <div className="flex flex-wrap gap-4 pt-1">
          <Toggle checked={e.directed} onChange={(v) => up((x) => { x.directed = v; })} label="One-way (a→b)" />
          {e.directed && <Button size="sm" variant="ghost" onClick={() => up((x) => { [x.a, x.b] = [x.b, x.a]; x.points = [...x.points].reverse(); if (x.rise_m) x.rise_m = -x.rise_m; })}>Reverse</Button>}
          <Toggle checked={e.closed} onChange={(v) => up((x) => { x.closed = v; })} label="Closed / blocked" />
        </div>
      </div>
    );
  }
  if (selection.type === "node") {
    const n = model.nodes.find((x) => x.id === selection.id);
    if (!n) return null;
    const up = (f: (x: Node) => void) => edit((m) => f(m.nodes.find((x) => x.id === n.id)!));
    const deg = model.edges.filter((e) => e.a === n.id || e.b === n.id).length;
    return (
      <div className="space-y-2.5">
        {header("Network node", <VerifyButtons status={n.status} onSet={(s) => up((x) => { x.status = s; x.needs_review = false; })} />)}
        <div className="flex gap-1 flex-wrap"><Badge tone={n.status === "confirmed" ? "ok" : "warn"}>{n.status}</Badge><Badge>{deg} connections</Badge><Badge>{n.source}</Badge></div>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Type"><Select value={n.type} onChange={(v) => up((x) => { x.type = v as any; })} options={NODE_TYPES} /></Field>
          <Field label="Level"><Select value={n.level} onChange={(v) => up((x) => { x.level = v; })} options={levels} /></Field>
          <Field label="Clear width (m)" hint="doors / gates"><NumInput nullable value={n.width_m} onChange={(v) => up((x) => { x.width_m = v; })} /></Field>
          <Field label="Extra delay (s)"><NumInput value={n.delay_s} onChange={(v) => up((x) => { x.delay_s = v || 0; })} /></Field>
        </div>
        <Field label="Label"><Input value={n.label} onChange={(ev) => up((x) => { x.label = ev.target.value; })} /></Field>
      </div>
    );
  }
  if (selection.type === "zone") {
    const z = model.zones.find((x) => x.id === selection.id);
    if (!z) return null;
    const up = (f: (x: Zone) => void) => edit((m) => f(m.zones.find((x) => x.id === z.id)!));
    return (
      <div className="space-y-2.5">
        {header("Zone")}
        <div className="grid grid-cols-2 gap-2">
          <Field label="Classification"><Select value={z.kind} onChange={(v) => up((x) => { x.kind = v as any; })} options={ZONE_KINDS} /></Field>
          <Field label="Level"><Select value={z.level} onChange={(v) => up((x) => { x.level = v; })} options={levels} /></Field>
        </div>
        <Field label="Label"><Input value={z.label} onChange={(ev) => up((x) => { x.label = ev.target.value; })} /></Field>
        <p className="text-[11px] text-slate-500">{z.points.length} vertices · source {z.source}. Obstacle and restricted zones block access legs. Walls (open line) and building outlines (closed) block access legs except at door nodes on them. Walkable (confirmed) zones define verified walkable area.</p>
      </div>
    );
  }
  if (selection.type === "area") {
    const a = (model.areas || []).find((x) => x.id === selection.id);
    if (!a) return null;
    const up = (f: (x: Area) => void) => edit((m) => f((m.areas || []).find((x) => x.id === a.id)!));
    const sets = project?.settings.escape?.criteria_sets || [];
    return (
      <div className="space-y-2.5">
        {header("Occupied area")}
        <Field label="Area name"><Input value={a.name} onChange={(ev) => up((x) => { x.name = ev.target.value; })} /></Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Category"><Select value={a.category} onChange={(v) => up((x) => { x.category = v as any; })} options={AREA_CATS} /></Field>
          <Field label="Level"><Select value={a.level} onChange={(v) => up((x) => { x.level = v; })} options={levels} /></Field>
          <Field label="Personnel" hint="counted at the area's destination"><NumInput value={a.personnel} step={1} min={0} onChange={(v) => up((x) => { x.personnel = Math.max(0, Math.round(v || 0)); })} /></Field>
          <Field label="Person category"><Select value={a.person_category} onChange={(v) => up((x) => { x.person_category = v; })} options={profiles.length ? profiles : ["normal"]} /></Field>
        </div>
        <Field label="Acceptance criteria" hint="blank = use the category default">
          <Select value={a.criteria_id || ""} onChange={(v) => up((x) => { x.criteria_id = v || null; })}
            options={[{ value: "", label: "— category / project default —" }, ...sets.map((c) => ({ value: c.id, label: c.name }))]} />
        </Field>
        <Field label="Assigned destination" hint="used when destination mode = assigned">
          <Select value={a.assigned_destination || ""} onChange={(v) => up((x) => { x.assigned_destination = v || null; })}
            options={[{ value: "", label: "— nearest valid —" }, ...model.destinations.map((d) => ({ value: d.id, label: d.name }))]} />
        </Field>
        <div className="flex flex-wrap gap-4">
          <Toggle checked={a.occupied} onChange={(v) => up((x) => { x.occupied = v; })} label="Occupied (analyse)" />
          <Toggle checked={a.sample_corners} onChange={(v) => up((x) => { x.sample_corners = v; })} label="Test corners" />
          <Toggle checked={a.sample_grid} onChange={(v) => up((x) => { x.sample_grid = v; })} label="Test interior grid" />
        </div>
        <Field label="Notes"><Input value={a.notes} onChange={(ev) => up((x) => { x.notes = ev.target.value; })} /></Field>
        <p className="text-[11px] text-slate-500">{a.points.length} vertices. The calculation tests points along walkways, at corners and on a grid inside this area and reports the farthest one.</p>
      </div>
    );
  }
  if (selection.type === "location") {
    const l = model.locations.find((x) => x.id === selection.id);
    if (!l) return null;
    const up = (f: (x: Location) => void) => edit((m) => f(m.locations.find((x) => x.id === l.id)!));
    return (
      <div className="space-y-2.5">
        {header("Personnel starting location")}
        <Field label="Location name"><Input value={l.name} onChange={(ev) => up((x) => { x.name = ev.target.value; })} /></Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Personnel"><NumInput value={l.personnel} step={1} min={0} onChange={(v) => up((x) => { x.personnel = Math.max(0, Math.round(v || 0)); })} /></Field>
          <Field label="Category"><Select value={l.category} onChange={(v) => up((x) => { x.category = v; })} options={profiles.length ? profiles : ["normal"]} /></Field>
          <Field label="Level / floor"><Select value={l.level} onChange={(v) => up((x) => { x.level = v; })} options={levels} /></Field>
          <Field label="Start delay (s)" hint="staggered evacuation"><NumInput value={l.start_delay_s} onChange={(v) => up((x) => { x.start_delay_s = v || 0; })} /></Field>
        </div>
        <Field label="Acceptance criteria" hint="blank = area / category / project default">
          <Select value={l.criteria_id || ""} onChange={(v) => up((x) => { x.criteria_id = v || null; })}
            options={[{ value: "", label: "— inherited —" }, ...(project?.settings.escape?.criteria_sets || []).map((c) => ({ value: c.id, label: c.name }))]} />
        </Field>
        <Field label="Assigned destination" hint="used when destination mode = assigned">
          <Select value={l.assigned_destination || ""} onChange={(v) => up((x) => { x.assigned_destination = v || null; })}
            options={[{ value: "", label: "— nearest valid —" }, ...model.destinations.map((d) => ({ value: d.id, label: d.name }))]} />
        </Field>
        <Field label="Notes"><Input value={l.notes} onChange={(ev) => up((x) => { x.notes = ev.target.value; })} /></Field>
      </div>
    );
  }
  const d = model.destinations.find((x) => x.id === selection.id);
  if (!d) return null;
  const up = (f: (x: Destination) => void) => edit((m) => f(m.destinations.find((x) => x.id === d.id)!));
  return (
    <div className="space-y-2.5">
      {header("Safe destination")}
      <Field label="Name"><Input value={d.name} onChange={(ev) => up((x) => { x.name = ev.target.value; })} /></Field>
      <div className="grid grid-cols-2 gap-2">
        <Field label="Category"><Select value={d.category} onChange={(v) => up((x) => { x.category = v as any; })} options={DEST_CATS} /></Field>
        <Field label="Level"><Select value={d.level} onChange={(v) => up((x) => { x.level = v; })} options={levels} /></Field>
        <Field label="Capacity (persons)"><NumInput nullable value={d.capacity} step={1} onChange={(v) => up((x) => { x.capacity = v === null ? null : Math.round(v); })} /></Field>
      </div>
      <div className="flex flex-wrap gap-4">
        <Toggle checked={d.available} onChange={(v) => up((x) => { x.available = v; })} label="Available" />
        <Toggle checked={d.accessible} onChange={(v) => up((x) => { x.accessible = v; })} label="Accessible (mobility-impaired)" />
      </div>
      <Field label="Accessibility / notes"><Input value={d.notes} onChange={(ev) => up((x) => { x.notes = ev.target.value; })} /></Field>
    </div>
  );
}

function VerifyButtons({ status, onSet }: { status: string; onSet: (s: "confirmed" | "proposed" | "rejected") => void }) {
  return (
    <>
      {status !== "confirmed" && <Button size="sm" variant="teal" icon={<CheckCircle2 size={13} />} onClick={() => onSet("confirmed")}>Accept</Button>}
      {status !== "rejected" && <Button size="sm" variant="ghost" icon={<XCircle size={13} />} onClick={() => onSet("rejected")}>Reject</Button>}
      {status !== "proposed" && <Button size="sm" variant="ghost" onClick={() => onSet("proposed")}>Unverify</Button>}
    </>
  );
}
