import { FileSpreadsheet, MapPinPlus, Trash2 } from "lucide-react";
import { useState } from "react";
import DrawingCanvas from "../components/DrawingCanvas";
import PropertiesPanel from "../components/PropertiesPanel";
import { Badge, Button, Card, Modal, NeedDrawing, PageHeader, Select, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { guard, nextId, useStore } from "../lib/store";

export default function Locations() {
  const st = useStore();
  const m = st.model;
  const [imp, setImp] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [units, setUnits] = useState("page");
  const [replace, setReplace] = useState(false);
  const [unplaced, setUnplaced] = useState<any[]>([]);
  const [placing, setPlacing] = useState<any | null>(null);
  const profiles = Object.values(st.project?.settings.speed_profiles || {});
  const total = m?.locations.reduce((a, l) => a + l.personnel, 0) || 0;

  const doImport = async () => {
    if (!file || !st.projectId || !st.drawing) return;
    if (st.dirty && !(await st.saveModel())) return;
    const r = await guard(() => api.importLocations(st.projectId!, st.drawing!.id, file, units, replace));
    if (!r) return;
    setImp(false);
    await st.reloadModel();
    setUnplaced(r.unplaced);
    st.toast(r.errors.length ? "error" : "ok", `${r.created.length} locations imported${r.unplaced.length ? `, ${r.unplaced.length} need placing on the drawing` : ""}${r.errors.length ? ` · ${r.errors.join("; ")}` : ""}`);
  };

  return (
    <NeedDrawing>
      <PageHeader title="Personnel Locations" subtitle={`${m?.locations.length || 0} starting locations · ${total} personnel. Place locations on verified walkable areas, or import them from Excel / CSV.`}
        actions={<Button icon={<FileSpreadsheet size={14} />} onClick={() => setImp(true)}>Import Excel / CSV</Button>} />
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_440px] gap-4">
        <div className="relative">
          <DrawingCanvas className="h-[calc(100vh-170px)] min-h-[520px]" tools={["select", "pan", "location", "measure", ...(placing ? ["probe" as const] : [])]} defaultTool={placing ? "probe" : "location"}
            onProbe={(x, y) => {
              if (!placing) return;
              st.edit((mm) => { mm.locations.push({ id: placing.id && !mm.locations.some((l) => l.id === placing.id) ? placing.id : nextId("LOC-", mm.locations), name: placing.name, x, y, level: placing.level || "L0", personnel: placing.personnel, category: placing.category, assigned_destination: placing.assigned_destination, start_delay_s: placing.start_delay_s || 0, notes: "" }); });
              setUnplaced((u) => u.filter((q) => q !== placing));
              setPlacing(null);
            }}>
            {placing && <div className="absolute bottom-10 left-1/2 -translate-x-1/2 bg-deep text-white text-[13px] px-4 py-2 rounded-lg shadow-lg">Click on the drawing to place “{placing.name}” · <button className="underline" onClick={() => setPlacing(null)}>cancel</button></div>}
          </DrawingCanvas>
        </div>
        <div className="space-y-4 xl:max-h-[calc(100vh-170px)] overflow-auto pr-1">
          <Card title="Selected location"><PropertiesPanel empty="Click on the drawing with the location tool to place a starting location, or select an existing one." /></Card>
          {unplaced.length > 0 && (
            <Card title="Imported – awaiting placement" sub="No coordinates in the import file">
              {unplaced.map((u, i) => (
                <div key={i} className="flex items-center gap-2 text-[12px] py-1">
                  <span className="flex-1">{u.name} · {u.personnel} pers.</span>
                  <Button size="sm" icon={<MapPinPlus size={13} />} onClick={() => setPlacing(u)}>Place</Button>
                </div>
              ))}
            </Card>
          )}
          <Card title="Location register" pad={false}>
            <table className="tbl">
              <thead><tr><th>ID</th><th>Name</th><th className="text-right">Pers.</th><th>Category</th><th>Level</th><th></th></tr></thead>
              <tbody>
                {m?.locations.map((l, i) => (
                  <tr key={l.id} className={`cursor-pointer ${st.selection?.id === l.id ? "[&>td]:bg-teal-50" : ""}`} onClick={() => st.select({ type: "location", id: l.id })}>
                    <td className="font-mono text-[11px]">{l.id}</td>
                    <td><input className="w-full bg-transparent font-medium text-navy" value={l.name} onChange={(e) => st.edit((mm) => { mm.locations[i].name = e.target.value; })} /></td>
                    <td className="num"><input type="number" min={0} className="w-12 bg-transparent text-right" value={l.personnel} onChange={(e) => st.edit((mm) => { mm.locations[i].personnel = Math.max(0, parseInt(e.target.value || "0")); })} /></td>
                    <td><select className="bg-transparent" value={l.category} onChange={(e) => st.edit((mm) => { mm.locations[i].category = e.target.value; })}>{profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></td>
                    <td>{l.level}</td>
                    <td><button className="text-slate-400 hover:text-bad" onClick={(e) => { e.stopPropagation(); st.edit((mm) => { mm.locations.splice(i, 1); }); }}><Trash2 size={13} /></button></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!m?.locations.length && <p className="p-4 text-[12px] text-slate-500">No starting locations yet.</p>}
          </Card>
          <Card title="Categories → speed profiles">
            <div className="flex flex-wrap gap-1.5">{profiles.map((p) => <Badge key={p.id} tone="blue">{p.name}: {p.horizontal} m/s</Badge>)}</div>
          </Card>
        </div>
      </div>
      <Modal open={imp} onClose={() => setImp(false)} title="Import personnel locations" footer={<><Button onClick={() => setImp(false)}>Cancel</Button><Button variant="primary" disabled={!file} onClick={doImport}>Import</Button></>}>
        <p className="text-[12px] text-slate-600 mb-3">Columns: <code>name</code> (required), <code>id</code>, <code>x</code>, <code>y</code>, <code>level</code>, <code>personnel</code>, <code>category</code>, <code>assigned_destination</code>, <code>start_delay_s</code>. Rows without coordinates can be placed on the drawing afterwards.</p>
        <input type="file" accept=".csv,.xlsx,.xlsm" onChange={(e) => setFile(e.target.files?.[0] || null)} className="text-[13px] mb-3" />
        <div className="grid grid-cols-2 gap-3 items-end">
          <label className="text-[12px]">Coordinate units<Select value={units} onChange={setUnits} options={[{ value: "page", label: "Drawing units (PDF points)" }, { value: "metres", label: "Metres from sheet top-left" }]} /></label>
          <Toggle checked={replace} onChange={setReplace} label="Replace existing locations" />
        </div>
      </Modal>
    </NeedDrawing>
  );
}
