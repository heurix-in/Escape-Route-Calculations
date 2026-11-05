import { Trash2 } from "lucide-react";
import DrawingCanvas from "../components/DrawingCanvas";
import PropertiesPanel from "../components/PropertiesPanel";
import { Badge, Card, NeedDrawing, PageHeader } from "../components/ui";
import { useStore } from "../lib/store";

const CATS = ["primary_muster", "secondary_muster", "temporary_refuge", "safe_area", "assembly_area"];

export default function Destinations() {
  const st = useStore();
  const m = st.model;
  const run = st.run;
  const load = (id: string) => run?.results.filter((r) => r.destination_id === id).reduce((a, r) => a + r.personnel, 0) || 0;
  return (
    <NeedDrawing>
      <PageHeader title="Safe Destinations" subtitle="Muster points, temporary refuges and assembly areas. Unavailable destinations are excluded from routing; inaccessible ones are not used for mobility-impaired personnel." />
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_480px] gap-4">
        <DrawingCanvas className="h-[calc(100vh-170px)] min-h-[520px]" tools={["select", "pan", "destination", "measure"]} defaultTool="destination" />
        <div className="space-y-4 xl:max-h-[calc(100vh-170px)] overflow-auto pr-1">
          <Card title="Selected destination"><PropertiesPanel empty="Click on the drawing with the destination tool to add a safe destination." /></Card>
          <Card title="Destination register" pad={false}>
            <table className="tbl">
              <thead><tr><th>ID</th><th>Name</th><th>Category</th><th className="text-right">Cap.</th><th className="text-right">Assigned*</th><th>Avail.</th><th></th></tr></thead>
              <tbody>
                {m?.destinations.map((d, i) => {
                  const n = load(d.id);
                  return (
                    <tr key={d.id} className={`cursor-pointer ${st.selection?.id === d.id ? "[&>td]:bg-teal-50" : ""}`} onClick={() => st.select({ type: "destination", id: d.id })}>
                      <td className="font-mono text-[11px]">{d.id}</td>
                      <td><input className="w-full bg-transparent font-medium text-navy" value={d.name} onChange={(e) => st.edit((mm) => { mm.destinations[i].name = e.target.value; })} /></td>
                      <td><select className="bg-transparent text-[12px]" value={d.category} onChange={(e) => st.edit((mm) => { mm.destinations[i].category = e.target.value as any; })}>{CATS.map((c) => <option key={c} value={c}>{c.replace(/_/g, " ")}</option>)}</select></td>
                      <td className="num">{d.capacity ?? "–"}</td>
                      <td className="num">{n}{d.capacity && n > d.capacity && <Badge tone="bad" className="ml-1">over</Badge>}</td>
                      <td><input type="checkbox" className="accent-teal" checked={d.available} onChange={(e) => st.edit((mm) => { mm.destinations[i].available = e.target.checked; })} /></td>
                      <td><button className="text-slate-400 hover:text-bad" onClick={(e) => { e.stopPropagation(); st.edit((mm) => { mm.destinations.splice(i, 1); }); }}><Trash2 size={13} /></button></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!m?.destinations.length && <p className="p-4 text-[12px] text-slate-500">No safe destinations defined – routes cannot be calculated.</p>}
            <p className="px-4 py-2 text-[11px] text-slate-500">* personnel routed to the destination in the latest calculation.</p>
          </Card>
        </div>
      </div>
    </NeedDrawing>
  );
}
