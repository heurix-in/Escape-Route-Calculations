import { create } from "zustand";
import { api } from "./api";
import type { CalcRun, Drawing, DrawingModel, Heatmap, Project } from "./types";

export type LayerKey =
  | "pdf" | "structures" | "walkable" | "obstacles" | "network" | "locations" | "destinations" | "routes" | "heatmap";

export const LAYERS: { key: LayerKey; label: string }[] = [
  { key: "pdf", label: "1 · Original PDF drawing" },
  { key: "structures", label: "2 · Detected structures" },
  { key: "walkable", label: "3 · Walkable areas" },
  { key: "obstacles", label: "4 · Obstacles & restricted zones" },
  { key: "network", label: "5 · Escape route network" },
  { key: "locations", label: "6 · Personnel starting locations" },
  { key: "destinations", label: "7 · Safe destinations" },
  { key: "routes", label: "8 · Calculated escape routes" },
  { key: "heatmap", label: "9 · Evacuation time heatmap" },
];

export type Selection = { type: "node" | "edge" | "zone" | "location" | "destination" | "area"; id: string } | null;

export interface Toast { id: number; kind: "ok" | "error" | "info"; text: string }

interface State {
  projects: Project[];
  projectId?: string;
  project?: Project;
  drawings: Drawing[];
  drawingId?: string;
  drawing?: Drawing;
  model?: DrawingModel;
  version?: number;
  dirty: boolean;
  past: DrawingModel[];
  future: DrawingModel[];
  selection: Selection;
  layers: Record<LayerKey, boolean>;
  run?: CalcRun;
  heat?: Heatmap;
  highlight?: string;
  level: string; // "all" or level id
  toasts: Toast[];
  busy: boolean;

  toast: (kind: Toast["kind"], text: string) => void;
  dismiss: (id: number) => void;
  loadProjects: () => Promise<void>;
  openProject: (pid?: string, did?: string) => Promise<void>;
  refreshProject: () => Promise<void>;
  openDrawing: (did?: string) => Promise<void>;
  reloadModel: () => Promise<void>;
  edit: (fn: (m: DrawingModel) => void, record?: boolean) => void;
  undo: () => void;
  redo: () => void;
  saveModel: (note?: string) => Promise<boolean>;
  select: (s: Selection) => void;
  setLayer: (k: LayerKey, v: boolean) => void;
  setRun: (r?: CalcRun) => void;
  setHeat: (h?: Heatmap) => void;
  setHighlight: (id?: string) => void;
  setLevel: (l: string) => void;
  setBusy: (b: boolean) => void;
}

const LS_KEY = "evaq.ctx";
function persistCtx(pid?: string, did?: string) {
  try { localStorage.setItem(LS_KEY, JSON.stringify({ pid, did })); } catch { /* ignore */ }
}
export function savedCtx(): { pid?: string; did?: string } {
  try { return JSON.parse(localStorage.getItem(LS_KEY) || "{}"); } catch { return {}; }
}

let toastId = 1;

export const useStore = create<State>((set, get) => ({
  projects: [],
  drawings: [],
  dirty: false,
  past: [],
  future: [],
  selection: null,
  layers: { pdf: true, structures: true, walkable: true, obstacles: true, network: true, locations: true, destinations: true, routes: true, heatmap: false },
  level: "all",
  toasts: [],
  busy: false,

  toast: (kind, text) => {
    const id = toastId++;
    set((s) => ({ toasts: [...s.toasts, { id, kind, text }] }));
    setTimeout(() => get().dismiss(id), kind === "error" ? 8000 : 4000);
  },
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),

  loadProjects: async () => set({ projects: await api.projects() }),

  openProject: async (pid, did) => {
    if (!pid) { set({ projectId: undefined, project: undefined, drawings: [], drawingId: undefined, drawing: undefined, model: undefined }); return; }
    const p = await api.project(pid);
    const drawings = p.drawings || [];
    set({ projectId: pid, project: p, drawings, run: undefined, heat: undefined, highlight: undefined });
    const target = did && drawings.find((d) => d.id === did) ? did : p.active_drawing_id || drawings[drawings.length - 1]?.id;
    await get().openDrawing(target);
  },

  refreshProject: async () => {
    const pid = get().projectId;
    if (!pid) return;
    const p = await api.project(pid);
    const drawings = p.drawings || [];
    set({ project: p, drawings, drawing: drawings.find((d) => d.id === get().drawingId) });
  },

  openDrawing: async (did) => {
    const pid = get().projectId;
    persistCtx(pid, did);
    if (!pid || !did) { set({ drawingId: undefined, drawing: undefined, model: undefined }); return; }
    const [{ drawing }, { model, version }] = await Promise.all([api.drawing(pid, did), api.model(pid, did)]);
    set({ drawingId: did, drawing, model, version, dirty: false, past: [], future: [], selection: null, run: undefined, heat: undefined, highlight: undefined });
    // load latest calculation for this drawing
    try {
      const runs = await api.runs(pid, did, "calculation");
      if (runs[0] && get().drawingId === did) set({ run: await api.run(pid, runs[0].id) });
    } catch { /* ignore */ }
  },

  reloadModel: async () => {
    const { projectId, drawingId } = get();
    if (!projectId || !drawingId) return;
    const [{ drawing }, { model, version }] = await Promise.all([api.drawing(projectId, drawingId), api.model(projectId, drawingId)]);
    set({ drawing, model, version, dirty: false, past: [], future: [] });
  },

  edit: (fn, record = true) => {
    const m = get().model;
    if (!m) return;
    const next: DrawingModel = structuredClone(m);
    fn(next);
    set((s) => ({
      model: next,
      dirty: true,
      past: record ? [...s.past.slice(-99), m] : s.past,
      future: record ? [] : s.future,
    }));
  },
  undo: () => {
    const { past, model } = get();
    if (!past.length || !model) return;
    set((s) => ({ model: past[past.length - 1], past: past.slice(0, -1), future: [model, ...s.future], dirty: true }));
  },
  redo: () => {
    const { future, model } = get();
    if (!future.length || !model) return;
    set((s) => ({ model: future[0], future: future.slice(1), past: [...s.past, model], dirty: true }));
  },
  saveModel: async (note = "") => {
    const { projectId, drawingId, model, version } = get();
    if (!projectId || !drawingId || !model) return false;
    try {
      const r = await api.saveModel(projectId, drawingId, model, version, note);
      set({ version: r.version, dirty: false });
      get().toast("ok", "Drawing annotations saved");
      return true;
    } catch (e: any) {
      get().toast("error", e.message);
      return false;
    }
  },
  select: (selection) => set({ selection }),
  setLayer: (k, v) => set((s) => ({ layers: { ...s.layers, [k]: v } })),
  setRun: (run) => set({ run }),
  setHeat: (heat) => set({ heat }),
  setHighlight: (highlight) => set({ highlight }),
  setLevel: (level) => set({ level }),
  setBusy: (busy) => set({ busy }),
}));

export const uid = (prefix: string) => `${prefix}${Math.random().toString(36).slice(2, 8)}`;

export function nextId(prefix: string, existing: { id: string }[]): string {
  const ids = new Set(existing.map((e) => e.id));
  let i = existing.length + 1;
  while (ids.has(`${prefix}${String(i).padStart(2, "0")}`)) i++;
  return `${prefix}${String(i).padStart(2, "0")}`;
}

export async function guard<T>(fn: () => Promise<T>, okMsg?: string): Promise<T | undefined> {
  const { toast, setBusy } = useStore.getState();
  setBusy(true);
  try {
    const r = await fn();
    if (okMsg) toast("ok", okMsg);
    return r;
  } catch (e: any) {
    toast("error", e?.message || String(e));
    return undefined;
  } finally {
    setBusy(false);
  }
}

export const fmt = (v: number | null | undefined, nd = 1, unit = "") =>
  v === null || v === undefined || Number.isNaN(v) ? "–" : `${v.toLocaleString(undefined, { minimumFractionDigits: nd, maximumFractionDigits: nd })}${unit}`;
