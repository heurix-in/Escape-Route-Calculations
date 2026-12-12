import { Box, Download, Film, Timer, Users } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { Badge, Button, Card, NeedDrawing, PageHeader, Select, Stat, Toggle } from "../components/ui";
import { api } from "../lib/api";
import { fmt, guard, useStore } from "../lib/store";
import { CAT_COLORS, PlaybackBar, catColor, usePlayback } from "./AgentSimulation";

/* Plant frame from the server: e (east), n (north), z (up), metres. three.js is y-up, so (e, n, z) -> (e, z, -n). */
const V = (e: number, n: number, z: number) => new THREE.Vector3(e, z, -n);

const EDGE_COLORS: Record<string, string> = {
  stair: "#B45309", ladder: "#7C2D12", ramp: "#A16207", road: "#64748B", platform: "#94A3B8", corridor: "#94A3B8",
};

/** People at time t in the plant frame (metres), interpolated between the two nearest frames (same rule as the server). */
export type Person3D = { id: number; e: number; n: number; z: number; waiting: boolean };

export function positionsAt(rec: any, t: number, frame: any, elev: Record<string, number>): Person3D[] {
  const fr: any[] = rec?.frames || [];
  if (!fr.length || !frame) return [];
  let i = fr.findIndex((f) => f.t > t);
  if (i === -1) i = fr.length;
  const a = fr[Math.max(0, i - 1)], b = fr[Math.min(fr.length - 1, i)];
  const w = b.t > a.t ? Math.min(1, Math.max(0, (t - a.t) / (b.t - a.t))) : 0;
  const nb = new Map<number, any[]>(b.agents.map((p: any[]) => [p[0], p]));
  const zof = (p: any[]) => (p.length > 6 && p[6] != null ? p[6] : elev[p[3]] ?? 0);
  const { x0, y0, metres_per_unit: mpu } = frame;
  return a.agents.map((p: any[]) => {
    const q = nb.get(p[0]);
    let x = p[1], y = p[2], z = zof(p);
    if (q && (q[3] === p[3] || (p.length > 6 && q.length > 6))) { x += (q[1] - p[1]) * w; y += (q[2] - p[2]) * w; z += (zof(q) - z) * w; }
    return { id: p[0] as number, e: (x - x0) * mpu, n: (y0 - y) * mpu, z, waiting: !!p[4] };
  });
}

function shapeOf(outline: number[][], holes: number[][][] = []) {
  const s = new THREE.Shape(outline.map(([e, n]) => new THREE.Vector2(e, n)));
  for (const h of holes) s.holes.push(new THREE.Path(h.map(([e, n]) => new THREE.Vector2(e, n))));
  return s;
}

/** Solid lifted from z to z + h (shape in the e-n plane). */
function prism(outline: number[][], z: number, h: number, mat: THREE.Material, holes: number[][][] = []) {
  const g = new THREE.ExtrudeGeometry(shapeOf(outline, holes), { depth: Math.max(0.02, h), bevelEnabled: false });
  g.rotateX(-Math.PI / 2);          // shape (e, n) -> (e, ., -n), extrusion -> up
  const m = new THREE.Mesh(g, mat);
  m.position.y = z;
  return m;
}

/** A flat strip (walkway, wall) between two points of the plant frame. */
function strip(p: number[], q: number[], width: number, height: number, mat: THREE.Material, lift = 0) {
  const a = V(p[0], p[1], p[2]), b = V(q[0], q[1], q[2]);
  const len = a.distanceTo(b);
  if (len < 1e-6) return null;
  const g = new THREE.BoxGeometry(width, height, len);
  const m = new THREE.Mesh(g, mat);
  m.position.copy(a.clone().add(b).multiplyScalar(0.5));
  m.position.y += height / 2 + lift;
  m.lookAt(b.x, b.y + height / 2 + lift, b.z);
  return m;
}

function disposeGroup(g: THREE.Object3D) {
  g.traverse((o: any) => { o.geometry?.dispose?.(); if (Array.isArray(o.material)) o.material.forEach((m: any) => m.dispose()); else o.material?.dispose?.(); });
}

function buildStatic(scene: any) {
  const root = new THREE.Group();
  const mats = new Map<string, THREE.Material>();
  const mat = (key: string, make: () => THREE.Material) => { if (!mats.has(key)) mats.set(key, make()); return mats.get(key)!; };
  for (const ed of scene.edges) {
    const color = ed.closed ? "#CBD5E1" : EDGE_COLORS[ed.kind] || "#94A3B8";
    const m = mat(`e-${color}-${ed.closed}-${ed.provisional}`, () => new THREE.MeshStandardMaterial({
      color, transparent: ed.closed, opacity: ed.closed ? 0.4 : 1, emissive: ed.provisional ? "#F59E0B" : "#000000", emissiveIntensity: ed.provisional ? 0.15 : 0,
    }));
    for (let i = 1; i < ed.points.length; i++) {
      const s = strip(ed.points[i - 1], ed.points[i], ed.kind === "ladder" ? 0.6 : ed.width_m, 0.12, m);
      if (s) root.add(s);
    }
  }
  for (const z of scene.zones) {
    if (z.kind === "wall") {
      const m = mat("wall", () => new THREE.MeshStandardMaterial({ color: "#94A3B8" }));
      for (let i = 1; i < z.outline.length; i++) {
        const s = strip([...z.outline[i - 1], z.z], [...z.outline[i], z.z], 0.3, z.height_m, m);
        if (s) root.add(s);
      }
    } else if (z.kind === "restricted") {
      root.add(prism(z.outline, z.z, 0.05, mat("restricted", () => new THREE.MeshStandardMaterial({ color: "#FCA5A5", transparent: true, opacity: 0.5 }))));
    } else {
      const building = z.kind === "building";
      root.add(prism(z.outline, z.z, z.height_m, mat(building ? "building" : "obstacle", () => new THREE.MeshStandardMaterial({
        color: building ? "#BFDBFE" : "#CBD5E1", transparent: building, opacity: building ? 0.55 : 1,
      }))));
    }
  }
  for (const d of scene.destinations) {
    const g = new THREE.CylinderGeometry(1.6, 1.6, 0.3, 24);
    const m = new THREE.Mesh(g, mat(`dest-${d.available}`, () => new THREE.MeshStandardMaterial({ color: d.available ? "#16A34A" : "#94A3B8" })));
    m.position.copy(V(d.position[0], d.position[1], d.position[2] + 0.15));
    root.add(m);
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.08, 0.08, 3, 8), mat("pole", () => new THREE.MeshStandardMaterial({ color: "#15803D" })));
    pole.position.copy(V(d.position[0], d.position[1], d.position[2] + 1.5));
    root.add(pole);
  }
  for (const l of scene.locations) {
    const m = new THREE.Mesh(new THREE.ConeGeometry(0.6, 1.4, 16), mat("loc", () => new THREE.MeshStandardMaterial({ color: "#1E40AF" })));
    m.position.copy(V(l.position[0], l.position[1], l.position[2] + 0.7));
    root.add(m);
  }
  return root;
}

function buildHazards(hz: any) {
  const root = new THREE.Group();
  for (const r of hz?.regions || []) {
    const m = prism(r.outline, r.z, r.top - r.z, new THREE.MeshStandardMaterial({ color: r.color, transparent: true, opacity: 0.28, depthWrite: false }), r.holes);
    m.userData.time_s = r.time_s;
    root.add(m);
  }
  return root;
}

function download(blob: Blob, name: string) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

function recorderType() {
  if (typeof MediaRecorder === "undefined") return null;
  for (const t of ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm", "video/mp4"]) if (MediaRecorder.isTypeSupported(t)) return t;
  return null;
}

export default function Plant3D() {
  const { project, projectId, drawing } = useStore();
  // The 3D host element only exists once NeedDrawing shows the page (project and drawing loaded).
  const shown = !!(project && drawing);
  const [t3n, setT3n] = useState(0);
  const [runs, setRuns] = useState<any[]>([]);
  const [runId, setRunId] = useState("");
  const [rec, setRec] = useState<any>(null);
  const [scenarios, setScenarios] = useState<any[]>([]);
  const [scenarioId, setScenarioId] = useState("");
  const [scene, setScene] = useState<any>(null);
  const [showHazards, setShowHazards] = useState(true);
  const [recording, setRecording] = useState(false);
  const [busy, setBusy] = useState("");
  const pb = usePlayback(rec);

  const host = useRef<HTMLDivElement>(null);
  const three = useRef<{ renderer: THREE.WebGLRenderer; scene: THREE.Scene; camera: THREE.PerspectiveCamera; controls: OrbitControls;
    stat?: THREE.Group; hz?: THREE.Group; people?: THREE.InstancedMesh } | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);

  // runs and scenarios of the drawing
  useEffect(() => {
    if (!projectId || !drawing) return;
    api.runs(projectId, drawing.id, "agent_simulation").then((r) => { setRuns(r); setRunId(r[0]?.id || ""); }).catch(() => undefined);
    api.scenarios(projectId, drawing.id).then(setScenarios).catch(() => undefined);
  }, [projectId, drawing?.id]);
  useEffect(() => {
    if (!projectId) return;
    if (!runId) { setRec(null); return; }
    api.run(projectId, runId).then(setRec).catch(() => setRec(null));
  }, [projectId, runId]);
  useEffect(() => {
    if (!projectId || !drawing) return;
    const p = runId ? api.runScene3d(projectId, runId, scenarioId || undefined) : api.drawingScene3d(projectId, drawing.id, scenarioId || undefined);
    guard(() => p).then((s) => s && setScene(s));
  }, [projectId, drawing?.id, runId, scenarioId]);

  // three.js set-up once
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio));
    renderer.setClearColor("#F8FAFC");
    el.appendChild(renderer.domElement);
    const sc = new THREE.Scene();
    sc.add(new THREE.HemisphereLight("#ffffff", "#94A3B8", 1.6));
    const sun = new THREE.DirectionalLight("#ffffff", 1.4);
    sun.position.set(80, 160, 60);
    sc.add(sun);
    const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 20000);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    three.current = { renderer, scene: sc, camera, controls };
    const resize = () => {
      const w = el.clientWidth, h = el.clientHeight;
      renderer.setSize(w, h);
      camera.aspect = w / Math.max(1, h);
      camera.updateProjectionMatrix();
    };
    const ro = new ResizeObserver(resize);
    ro.observe(el);
    resize();
    let raf = 0;
    const loop = () => { controls.update(); renderer.render(sc, camera); raf = requestAnimationFrame(loop); };
    loop();
    setT3n((n) => n + 1);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      controls.dispose();
      disposeGroup(sc);
      renderer.dispose();
      renderer.domElement.remove();
      three.current = null;
    };
  }, [shown]);

  // plant geometry, hazard zones and people meshes for the selected run
  useEffect(() => {
    const t3 = three.current;
    if (!t3 || !scene) return;
    for (const k of ["stat", "hz", "people"] as const) {
      const o = t3[k];
      if (o) { t3.scene.remove(o); disposeGroup(o); t3[k] = undefined; }
    }
    t3.stat = buildStatic(scene);
    t3.scene.add(t3.stat);
    t3.hz = buildHazards(scene.hazards);
    t3.scene.add(t3.hz);
    const n = Math.max(1, rec?.agents || 1);
    const people = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.28, 0.28, 1.7, 10), new THREE.MeshStandardMaterial({ color: "#ffffff" }), n);
    people.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    people.count = 0;
    t3.people = people;
    t3.scene.add(people);
    // fit the camera
    const lo = scene.bounds.min, hi = scene.bounds.max;
    const c = V((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]);
    const span = Math.max(hi[0] - lo[0], hi[1] - lo[1], 20);
    t3.controls.target.copy(c);
    t3.camera.position.set(c.x + span * 0.55, c.y + span * 0.75, c.z + span * 0.8);
    t3.camera.far = span * 20;
    t3.camera.updateProjectionMatrix();
  }, [scene, rec, t3n]);

  const elev = useMemo(() => Object.fromEntries((scene?.levels || []).map((l: any) => [l.id, l.elevation_m])), [scene]);
  const catOf = useMemo(() => new Map<number, string>((rec?.agent_index || []).map((a: any) => [a.id, a.category])), [rec]);
  const pos = useMemo<Person3D[]>(() => (rec && scene ? positionsAt(rec, pb.t, scene.frame, elev) : []), [rec, scene, pb.t, elev]);

  // move the people and show the hazard zones reached by time t
  useEffect(() => {
    const t3 = three.current;
    if (!t3?.people) return;
    const mtx = new THREE.Matrix4(), col = new THREE.Color();
    pos.slice(0, t3.people.instanceMatrix.count).forEach((p, i) => {
      mtx.makeTranslation(p.e, p.z + 0.85 + 0.12, -p.n);
      t3.people!.setMatrixAt(i, mtx);
      t3.people!.setColorAt(i, col.set(p.waiting ? "#DC2626" : catColor(catOf.get(p.id) || "")));
    });
    t3.people.count = Math.min(pos.length, t3.people.instanceMatrix.count);
    t3.people.instanceMatrix.needsUpdate = true;
    if (t3.people.instanceColor) t3.people.instanceColor.needsUpdate = true;
    t3.hz?.children.forEach((m) => { m.visible = showHazards && m.userData.time_s <= pb.t + 1e-9; });
  }, [pos, catOf, showHazards, pb.t, t3n]);

  // stop the browser recording at the end of the playback
  useEffect(() => {
    if (recording && !pb.playing && pb.t >= pb.end - 1e-6) recorder.current?.stop();
  }, [recording, pb.playing, pb.t, pb.end]);

  const startRecording = () => {
    const t3 = three.current, type = recorderType();
    if (!t3 || !type) return;
    const stream = (t3.renderer.domElement as HTMLCanvasElement).captureStream(30);
    const r = new MediaRecorder(stream, { mimeType: type, videoBitsPerSecond: 4_000_000 });
    const parts: Blob[] = [];
    r.ondataavailable = (e) => e.data.size && parts.push(e.data);
    r.onstop = () => { setRecording(false); download(new Blob(parts, { type }), `evaq-3d-${runId || "plant"}.${type.includes("mp4") ? "mp4" : "webm"}`); };
    recorder.current = r;
    pb.setT(0);
    r.start(500);
    setRecording(true);
    pb.setPlaying(true);
  };

  const serverVideo = async (format: "mp4" | "webm") => {
    if (!projectId || !runId) return;
    setBusy(format);
    const b = await guard(() => api.runVideo(projectId, runId, { format, speed: pb.speed, scenario_id: scenarioId || undefined }), `${format.toUpperCase()} video ready`);
    setBusy("");
    if (b) download(b, `evaq-run-${runId}.${format}`);
  };

  const fr: any[] = rec?.frames || [];
  const cur = fr.length ? fr.reduce((acc, f) => (f.t <= pb.t ? f : acc), fr[0]) : null;
  const waiting = pos.filter((p) => p.waiting).length;
  const byCat = useMemo(() => {
    const m = new Map<string, number>();
    pos.forEach((p) => { const c = catOf.get(p.id) || "other"; m.set(c, (m.get(c) || 0) + 1); });
    return [...m.entries()];
  }, [pos, catOf]);
  const hzShown = (scene?.hazards?.regions || []).filter((r: any) => r.time_s <= pb.t + 1e-9).length;
  const canRecord = !!recorderType();

  return (
    <NeedDrawing>
      <PageHeader title="3D Plant View"
        subtitle="The plant in 3D with the people of an agent-based simulation run moving through it, and hazard zones from a scenario as they spread. Drag to turn, scroll to zoom, right-drag to pan."
        actions={<>
          <Select value={runId} onChange={setRunId} className="w-64"
            options={[{ value: "", label: runs.length ? "Current model (no playback)" : "No agent-based run yet" },
              ...runs.map((r) => ({ value: r.id, label: `${r.label || "Agent run"} · ${(r.created_at || "").slice(0, 16).replace("T", " ")}` }))]} />
          <Select value={scenarioId} onChange={setScenarioId} className="w-56"
            options={[{ value: "", label: "No hazard overlay" }, ...scenarios.map((s) => ({ value: s.id, label: s.name }))]} />
        </>} />
      {rec?.provisional && <div className="mb-3"><Badge tone="warn">Provisional – unverified geometry, connection or drawing check</Badge></div>}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-3">
        <Stat label="Evacuated" value={rec ? `${cur?.evacuated ?? 0} / ${rec.population}` : "–"} tone="teal" icon={<Users size={14} />} />
        <Stat label="On the move" value={rec ? pos.length : "–"} icon={<Users size={14} />} hint={rec ? `${waiting} waiting in a queue` : undefined} />
        <Stat label="Agent clearance" value={rec?.complete === false ? "Incomplete" : fmt(rec?.clearance_time_s, 0)} unit={rec?.complete === false ? undefined : "s"} icon={<Timer size={14} />} />
        <Stat label="Hydraulic clearance" value={fmt(rec?.hydraulic?.clearance_time_s, 0)} unit="s" icon={<Timer size={14} />} />
        <Stat label="Hazard zones shown" value={scene?.hazards ? `${hzShown} / ${scene.hazards.regions.length}` : "–"} icon={<Box size={14} />}
          hint={scene?.hazards ? "each from its own time" : "pick a scenario"} />
      </div>
      <Card pad={false}>
        <div ref={host} className="w-full h-[560px] rounded-t-xl overflow-hidden" />
        <div className="p-3 border-t space-y-2">
          {rec ? <PlaybackBar pb={pb} rec={rec} /> : <div className="text-[12px] text-slate-500">Run an agent-based simulation to play it back here. The plant below is the current model.</div>}
          <div className="flex flex-wrap items-center gap-2 text-[12px]">
            {byCat.map(([c, n]) => <span key={c} className="inline-flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-full" style={{ background: catColor(c) }} />{c.replace("_", " ")} {n}</span>)}
            <span className="inline-flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-full bg-red-600" />waiting</span>
            <span className="flex-1" />
            {scene?.hazards && <Toggle checked={showHazards} onChange={setShowHazards} label="Hazard zones" />}
            <Button size="sm" icon={<Film size={13} />} disabled={!rec || recording || !canRecord} onClick={startRecording}
              title={canRecord ? "Plays from the start and saves what this view shows" : "This browser cannot record the view"}>{recording ? "Recording…" : "Record video (browser)"}</Button>
            <Button size="sm" icon={<Download size={13} />} disabled={!rec || !scene?.video_export_available || !!busy} onClick={() => serverVideo("mp4")}
              title={scene?.video_export_available ? "Drawn on the server at the playback speed chosen" : "Needs ffmpeg on the server"}>{busy === "mp4" ? "Making MP4…" : "MP4 (server)"}</Button>
            <Button size="sm" icon={<Download size={13} />} disabled={!rec || !scene?.video_export_available || !!busy} onClick={() => serverVideo("webm")}>{busy === "webm" ? "Making WebM…" : "WebM (server)"}</Button>
          </div>
        </div>
      </Card>
      {(scene?.warnings?.length || 0) > 0 && <Card title="Notes" className="mt-3"><ul className="list-disc pl-5 text-[12px] text-slate-600">{scene.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul></Card>}
      <p className="text-[11px] text-slate-500 mt-3">
        Heights of obstacles, buildings, walls and hazard zones are for display only. People are placed where the agent-based run recorded them;
        the hazard zones are shown over that run, and the agent-based run itself does not route around them (Hazard Scenarios does that for the
        hydraulic model). Colours: {Object.keys(CAT_COLORS).map((c) => c.replace("_", " ")).join(", ")}. Not a validated result.
      </p>
    </NeedDrawing>
  );
}
