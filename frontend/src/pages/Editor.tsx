import { CheckCheck, Plus, Trash2, XCircle } from "lucide-react";
import { useState } from "react";
import DrawingCanvas from "../components/DrawingCanvas";
import PropertiesPanel from "../components/PropertiesPanel";
import { Badge, Button, Card, Input, NeedDrawing, NumInput, PageHeader } from "../components/ui";
import { useStore } from "../lib/store";

export default function Editor() {
  const st = useStore();
  const m = st.model;
  const [minConf, setMinConf] = useState(0.7);
  const count = (s: string) => m?.edges.filter((e) => e.status === s).length || 0;
  const review = m?.edges.filter((e) => e.needs_review && e.status === "proposed") || [];

  return (
    <NeedDrawing>
      <PageHeader title="Escape Route Editor" subtitle="Draw, verify and correct the walkable route network: segments, junctions, doors, stairs, ladders, obstacles and restricted zones." />
      <div className="grid grid-cols-1 xl:grid-cols-[1fr_360px] gap-4">
        <DrawingCanvas className="h-[calc(100vh-170px)] min-h-[560px]" tools={["select", "pan", "node", "edge", "zone", "location", "destination", "measure"]} />
        <div className="space-y-4 xl:max-h-[calc(100vh-170px)] overflow-auto pr-1">
          <Card title="Properties"><PropertiesPanel /></Card>
          <Card title="Verification status" sub="Only confirmed geometry is used for final results">
            <div className="flex gap-2 mb-3">
              <Badge tone="ok">{count("confirmed")} confirmed</Badge>
              <Badge tone="warn">{count("proposed")} proposed</Badge>
              <Badge tone="bad">{count("rejected")} rejected</Badge>
              <Badge tone="purple">{review.length} need review</Badge>
            </div>
            <div className="flex items-end gap-2 mb-2">
              <label className="text-[11px] text-slate-600">Min. confidence<NumInput value={minConf} step={0.05} onChange={(v) => setMinConf(v ?? 0.7)} className="!w-20" /></label>
              <Button size="sm" variant="teal" icon={<CheckCheck size={13} />} onClick={() => st.edit((mm) => {
                for (const e of mm.edges) if (e.status === "proposed" && e.confidence >= minConf && !e.needs_review) e.status = "confirmed";
                const used = new Set(mm.edges.filter((e) => e.status === "confirmed").flatMap((e) => [e.a, e.b]));
                for (const n of mm.nodes) if (used.has(n.id)) n.status = "confirmed";
              })}>Accept ≥ confidence</Button>
              <Button size="sm" variant="ghost" icon={<XCircle size={13} />} onClick={() => st.edit((mm) => { for (const e of mm.edges) if (e.status === "proposed" && e.confidence < minConf) e.status = "rejected"; })}>Reject below</Button>
            </div>
            <Button size="sm" variant="ghost" icon={<Trash2 size={13} />} onClick={() => {
              if (!confirm("Delete all rejected segments and orphan nodes?")) return;
              st.edit((mm) => {
                mm.edges = mm.edges.filter((e) => e.status !== "rejected");
                const used = new Set(mm.edges.flatMap((e) => [e.a, e.b]));
                mm.nodes = mm.nodes.filter((n) => used.has(n.id) || n.status === "confirmed");
              });
            }}>Purge rejected</Button>
            {review.length > 0 && (
              <div className="mt-3 max-h-48 overflow-auto text-[12px] divide-y">
                {review.map((e) => (
                  <button key={e.id} className="w-full text-left py-1 hover:bg-slate-50 flex gap-2" onClick={() => st.select({ type: "edge", id: e.id })}>
                    <span className="font-mono text-[11px]">{e.id}</span><span className="text-slate-500 truncate flex-1">{e.label || e.source}</span><span>{(e.confidence * 100).toFixed(0)}%</span>
                  </button>
                ))}
              </div>
            )}
          </Card>
          <Card title="Levels / elevations" sub="Only stairs, ladders and ramps may connect different levels" actions={
            <Button size="sm" icon={<Plus size={13} />} onClick={() => st.edit((mm) => { const n = mm.levels.length; mm.levels.push({ id: `L${n}`, name: `Level ${n}`, elevation_m: n * 4 }); })}>Level</Button>}>
            <div className="space-y-1.5">
              {m?.levels.map((l, i) => (
                <div key={l.id} className="grid grid-cols-[48px_1fr_80px_28px] gap-1.5 items-center">
                  <span className="font-mono text-[11px]">{l.id}</span>
                  <Input value={l.name} onChange={(e) => st.edit((mm) => { mm.levels[i].name = e.target.value; })} />
                  <NumInput value={l.elevation_m} onChange={(v) => st.edit((mm) => { mm.levels[i].elevation_m = v || 0; })} />
                  <button disabled={i === 0} className="text-slate-400 hover:text-bad disabled:opacity-30" onClick={() => st.edit((mm) => { mm.levels.splice(i, 1); })}><Trash2 size={13} /></button>
                </div>
              ))}
            </div>
          </Card>
          <Card title="Legend">
            <ul className="text-[12px] space-y-1 text-slate-600">
              <li><span className="inline-block w-6 h-0.5 bg-deep align-middle mr-2" />Confirmed segment</li>
              <li><span className="inline-block w-6 border-t-2 border-dashed border-warn align-middle mr-2" />Proposed (unverified)</li>
              <li><span className="inline-block w-6 border-t-2 border-dashed border-purple-600 align-middle mr-2" />Stair / ladder</li>
              <li><span className="inline-block w-6 h-0.5 bg-bad align-middle mr-2" />Closed / blocked</li>
              <li>▲ one-way (escape arrow direction) · ◯ amber ring = needs review</li>
            </ul>
          </Card>
        </div>
      </div>
    </NeedDrawing>
  );
}
