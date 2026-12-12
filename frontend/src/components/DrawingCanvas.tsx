import clsx from "clsx";
import type Konva from "konva";
import {
  Crosshair, DoorOpen, Flag, Hand, Layers, Maximize, MousePointer2, Redo2, RotateCw, Ruler, Shapes, Spline,
  Target, Undo2, Users, ZoomIn, ZoomOut, Ban, CircleDot, Scale,
} from "lucide-react";
import * as pdfjs from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Arrow, Circle, Group, Image as KImage, Layer, Line, Rect, RegularPolygon, Stage, Text } from "react-konva";
import { api } from "../lib/api";
import { along, bandColor, dist, edgePolyline, flat, pointInPolygon, polyLen, projectOnPolyline, splitPolyline } from "../lib/geom";
import { LAYERS, nextId, uid, useStore } from "../lib/store";
import type { DrawingModel, Edge, EdgeKind, RouteResult, Status, ZoneKind } from "../lib/types";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

export type Tool = "select" | "pan" | "node" | "edge" | "zone" | "location" | "destination" | "measure" | "calibrate" | "probe" | "closure";

export interface PreviewGeom {
  nodes: { id: string; x: number; y: number }[];
  edges: { id: string; a: string; b: string; points: number[][]; directed: boolean; confidence: number; needs_review?: boolean }[];
  zones?: { kind: string; points: number[][] }[];
  arrows?: { tail: number[]; tip: number[] }[];
  markers?: { x: number; y: number }[];
}

interface Props {
  tools?: Tool[];
  defaultTool?: Tool;
  onCalibrate?: (p1: number[], p2: number[]) => void;
  onProbe?: (x: number, y: number) => void;
  probeRoute?: RouteResult | null;
  onEdgeClick?: (id: string) => void;
  closedEdges?: string[];
  edgeColors?: Record<string, string>;
  preview?: PreviewGeom | null;
  imageOverlay?: { url: string; opacity: number; width: number; height: number } | null;
  className?: string;
  children?: ReactNode;
  showAlternatives?: boolean;
  /** People to draw on top of the plan (agent-based playback), in page units */
  dots?: { x: number; y: number; color: string; level?: string; ring?: boolean }[];
}

const TOOL_META: Record<Tool, { icon: ReactNode; label: string; key?: string }> = {
  select: { icon: <MousePointer2 size={15} />, label: "Select / move (V)", key: "v" },
  pan: { icon: <Hand size={15} />, label: "Pan (H)", key: "h" },
  node: { icon: <CircleDot size={15} />, label: "Add node / door / stair landing (N)", key: "n" },
  edge: { icon: <Spline size={15} />, label: "Draw route segment (R)", key: "r" },
  zone: { icon: <Shapes size={15} />, label: "Mark zone: obstacle / restricted / walkable (Z)", key: "z" },
  location: { icon: <Users size={15} />, label: "Place personnel starting location (L)", key: "l" },
  destination: { icon: <Flag size={15} />, label: "Place safe destination (D)", key: "d" },
  measure: { icon: <Ruler size={15} />, label: "Measure distance (M)", key: "m" },
  calibrate: { icon: <Scale size={15} />, label: "Calibrate: pick two points" },
  probe: { icon: <Crosshair size={15} />, label: "Click network to query escape time" },
  closure: { icon: <Ban size={15} />, label: "Click segments to simulate closure" },
};

const EDGE_KINDS: EdgeKind[] = ["walkway", "corridor", "platform", "road", "exit_route", "door_passage", "ramp", "stair", "ladder"];
const ZONE_KINDS: ZoneKind[] = ["obstacle", "restricted", "wall", "building", "walkable_confirmed", "walkable_proposed", "unclassified"];
const ZONE_STYLE: Record<string, { fill: string; stroke: string; layer: string }> = {
  obstacle: { fill: "rgba(51,65,85,0.28)", stroke: "#334155", layer: "obstacles" },
  restricted: { fill: "rgba(220,53,69,0.18)", stroke: "#DC3545", layer: "obstacles" },
  wall: { fill: "rgba(0,0,0,0)", stroke: "#0F172A", layer: "obstacles" },
  building: { fill: "rgba(0,0,0,0)", stroke: "#0F172A", layer: "obstacles" },
  walkable_confirmed: { fill: "rgba(33,163,102,0.14)", stroke: "#21A366", layer: "walkable" },
  walkable_proposed: { fill: "rgba(0,169,157,0.08)", stroke: "#00A99D", layer: "walkable" },
  unclassified: { fill: "rgba(148,163,184,0.15)", stroke: "#94A3B8", layer: "structures" },
};
const ROUTE_COLORS = ["#2563EB", "#D946EF", "#EA580C", "#059669", "#7C3AED", "#0891B2", "#CA8A04", "#BE123C", "#4F46E5", "#16A34A"];

function usePdfPage(url?: string, pageIndex = 0) {
  const [page, setPage] = useState<pdfjs.PDFPageProxy | null>(null);
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!url) return;
    let cancelled = false;
    setPage(null); setError(false);
    const task = pdfjs.getDocument({ url, isEvalSupported: false });
    task.promise.then(async (doc) => {
      const p = await doc.getPage(pageIndex + 1);
      if (cancelled) return;
      const vp = p.getViewport({ scale: 1 });
      setPage(p); setSize({ w: vp.width, h: vp.height });
    }).catch(() => !cancelled && setError(true));
    return () => { cancelled = true; task.destroy(); };
  }, [url, pageIndex]);
  return { page, size, error };
}

export default function DrawingCanvas({
  tools = ["select", "pan", "measure"], defaultTool = "select", onCalibrate, onProbe, probeRoute, onEdgeClick, closedEdges = [],
  edgeColors, preview, imageOverlay, className, children, showAlternatives = true, dots,
}: Props) {
  const st = useStore();
  const { model, drawing, projectId, layers, selection, run, heat, highlight, level } = st;
  const wrap = useRef<HTMLDivElement>(null);
  const stageRef = useRef<Konva.Stage>(null);
  const groupRef = useRef<Konva.Group>(null);
  const [box, setBox] = useState({ w: 800, h: 600 });
  const [view, setView] = useState({ x: 400, y: 300, s: 1 });
  const [rot, setRot] = useState(0);
  const [tool, setTool] = useState<Tool>(defaultTool);
  const [edgeKind, setEdgeKind] = useState<EdgeKind>("walkway");
  const [nodeType, setNodeType] = useState<string>("junction");
  const [zoneKind, setZoneKind] = useState<ZoneKind | "occupied_area">("obstacle");
  const [newStatus, setNewStatus] = useState<Status>("confirmed");
  const [chainStart, setChainStart] = useState<string | null>(null);
  const [draft, setDraft] = useState<number[][]>([]);
  const [cursor, setCursor] = useState<number[] | null>(null);
  const [showLayers, setShowLayers] = useState(false);
  const [bg, setBg] = useState<HTMLCanvasElement | HTMLImageElement | null>(null);
  const [overlayImg, setOverlayImg] = useState<HTMLImageElement | null>(null);
  const panning = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  const fitted = useRef<string>("");

  useEffect(() => setTool(defaultTool), [defaultTool]);

  const pageInfo = drawing?.pages[drawing.page_index];
  const W = pageInfo?.width || 1000, H = pageInfo?.height || 700;
  const pdfUrl = projectId && drawing ? api.pdfUrl(projectId, drawing.id) : undefined;
  const { page, error } = usePdfPage(pdfUrl, drawing?.page_index || 0);
  const mpu = drawing?.calibration.metres_per_unit || null;
  const calibrated = drawing?.calibration.status === "confirmed";

  // container size
  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver((e) => {
      const r = e[0].contentRect;
      setBox({ w: Math.max(200, r.width), h: Math.max(200, r.height) });
    });
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  const fit = useCallback(() => {
    const rw = rot % 180 === 0 ? W : H, rh = rot % 180 === 0 ? H : W;
    const s = Math.min(box.w / rw, box.h / rh) * 0.95;
    setView({ x: box.w / 2, y: box.h / 2, s });
  }, [W, H, box.w, box.h, rot]);

  useEffect(() => {
    const key = `${drawing?.id}:${box.w > 250}:${rot}`;
    if (drawing && fitted.current !== key) { fitted.current = key; fit(); }
  }, [drawing, fit, box.w, rot]);

  // PDF.js background, re-rendered for the current zoom (debounced)
  useEffect(() => {
    if (!page) return;
    const dpr = window.devicePixelRatio || 1;
    let scale = Math.min(Math.max(view.s * dpr, 0.75), 6);
    const maxDim = 8192;
    scale = Math.min(scale, maxDim / Math.max(W, H));
    let cancelled = false;
    const t = setTimeout(async () => {
      const vp = page.getViewport({ scale });
      const c = document.createElement("canvas");
      c.width = Math.floor(vp.width); c.height = Math.floor(vp.height);
      const ctx = c.getContext("2d")!;
      try {
        await page.render({ canvasContext: ctx, viewport: vp }).promise;
        if (!cancelled) setBg(c);
      } catch { /* superseded */ }
    }, bg ? 250 : 0);
    return () => { cancelled = true; clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, Math.round(Math.log2(view.s) * 2)]);

  // fallback raster from backend when pdf.js fails
  useEffect(() => {
    if (!error || !projectId || !drawing) return;
    const img = new window.Image();
    img.onload = () => setBg(img);
    img.src = api.pngUrl(projectId, drawing.id, 150);
  }, [error, projectId, drawing]);

  useEffect(() => {
    if (!imageOverlay) { setOverlayImg(null); return; }
    const img = new window.Image();
    img.onload = () => setOverlayImg(img);
    img.src = imageOverlay.url;
  }, [imageOverlay?.url]);

  const k = 1 / view.s; // page units per screen pixel
  const nodeMap = useMemo(() => new Map((model?.nodes || []).map((n) => [n.id, n])), [model]);
  const onLevel = useCallback((lv?: string) => level === "all" || !lv || lv === level, [level]);

  const world = (): number[] | null => {
    const g = groupRef.current;
    if (!g) return null;
    const p = g.getRelativePointerPosition();
    return p ? [p.x, p.y] : null;
  };

  // ---- editing helpers ------------------------------------------------------
  const snapNode = (p: number[]) => {
    let best: string | null = null, bd = 10 * k;
    for (const n of model?.nodes || []) {
      if (!onLevel(n.level)) continue;
      const d = dist(p, [n.x, n.y]);
      if (d < bd) { bd = d; best = n.id; }
    }
    return best;
  };
  const snapEdge = (p: number[]) => {
    if (!model) return null;
    let best: { e: Edge; s: number; pt: number[]; d: number } | null = null;
    for (const e of model.edges) {
      const pl = edgePolyline(model, e, nodeMap);
      if (!pl) continue;
      const pr = projectOnPolyline(p, pl);
      if (pr.d < 8 * k && (!best || pr.d < best.d)) best = { e, s: pr.s, pt: pr.pt, d: pr.d };
    }
    return best;
  };
  const curLevel = level === "all" ? model?.levels[0]?.id || "L0" : level;

  const ensureNode = (m: DrawingModel, p: number[]): string => {
    const hit = snapNode(p);
    if (hit) return hit;
    const se = snapEdge(p);
    const id = uid("n");
    if (se) {
      // split segment at the projection (T-junction)
      const e = m.edges.find((x) => x.id === se.e.id)!;
      const pl = edgePolyline(m, e)!;
      const [p1, p2] = splitPolyline(pl, se.s);
      const a = m.nodes.find((n) => n.id === e.a)!;
      m.nodes.push({ id, x: se.pt[0], y: se.pt[1], level: a.level, type: "junction", status: newStatus, source: "manual", confidence: 1, delay_s: 0, label: "", needs_review: false });
      const second: Edge = { ...structuredClone(e), id: uid("e"), a: id, b: e.b, points: p2.slice(1, -1) };
      e.b = id; e.points = p1.slice(1, -1);
      m.edges.push(second);
      return id;
    }
    m.nodes.push({ id, x: p[0], y: p[1], level: curLevel, type: nodeType as any, status: newStatus, source: "manual", confidence: 1, delay_s: 0, label: "", needs_review: false });
    return id;
  };

  const handleClick = (e: Konva.KonvaEventObject<MouseEvent>) => {
    if (e.evt.button !== 0) return;
    const p = world();
    if (!p || !model) {
      if (p && (tool === "measure" || tool === "calibrate")) handleMeasure(p);
      return;
    }
    switch (tool) {
      case "select":
      case "pan":
        if (e.target === stageRef.current || e.target.name() === "bg") st.select(null);
        break;
      case "node":
        st.edit((m) => { const id = ensureNode(m, p); const n = m.nodes.find((x) => x.id === id)!; if (nodeType !== "junction") n.type = nodeType as any; });
        break;
      case "edge": {
        let created: string | null = null;
        st.edit((m) => {
          const id = ensureNode(m, p);
          if (chainStart && chainStart !== id && m.nodes.find((n) => n.id === chainStart)) {
            m.edges.push({ id: nextId("E", m.edges), a: chainStart, b: id, kind: edgeKind, directed: false, status: newStatus, source: "manual", confidence: 1, points: [], speed_factor: 1, delay_s: 0, closed: false, label: "", needs_review: false });
          }
          created = id;
        });
        setChainStart(created);
        break;
      }
      case "zone":
        setDraft((d) => [...d, p]);
        break;
      case "location": {
        const inObst = model.zones.find((z) => (z.kind === "obstacle" || z.kind === "restricted") && z.level === curLevel && pointInPolygon(p, z.points));
        if (inObst) { st.toast("error", `Location is inside ${inObst.kind} zone '${inObst.label || inObst.id}' – place it on a walkable area`); return; }
        const id = nextId("LOC-", model.locations);
        st.edit((m) => { m.locations.push({ id, name: `Location ${m.locations.length + 1}`, x: p[0], y: p[1], level: curLevel, personnel: 1, category: "normal", assigned_destination: null, start_delay_s: 0, notes: "" }); });
        st.select({ type: "location", id });
        break;
      }
      case "destination": {
        const id = nextId("MP", model.destinations);
        st.edit((m) => { m.destinations.push({ id, name: `Muster Point ${m.destinations.length + 1}`, x: p[0], y: p[1], level: curLevel, category: m.destinations.length ? "secondary_muster" : "primary_muster", capacity: null, available: true, accessible: true, notes: "" }); });
        st.select({ type: "destination", id });
        break;
      }
      case "measure":
      case "calibrate":
        handleMeasure(p);
        break;
      case "probe":
        onProbe?.(p[0], p[1]);
        break;
      case "closure": {
        const se = snapEdge(p);
        if (se) onEdgeClick?.(se.e.id);
        break;
      }
    }
  };

  const handleMeasure = (p: number[]) => {
    setDraft((d) => {
      const next = d.length >= 2 ? [p] : [...d, p];
      if (next.length === 2 && tool === "calibrate") onCalibrate?.(next[0], next[1]);
      return next;
    });
  };

  const finishZone = () => {
    if (draft.length >= 3) {
      const pts = draft.map((p) => [Math.round(p[0] * 100) / 100, Math.round(p[1] * 100) / 100]);
      if (zoneKind === "occupied_area") {
        st.edit((m) => {
          m.areas = m.areas || [];
          const id = nextId("A", m.areas);
          m.areas.push({ id, name: `Area ${id}`, points: pts, level: curLevel, category: "process", occupied: true, personnel: 0, person_category: "normal",
            criteria_id: null, assigned_destination: null, sample_corners: true, sample_grid: true, notes: "", status: "confirmed" });
          setTimeout(() => st.select({ type: "area", id }), 0);
        });
      } else st.edit((m) => { m.zones.push({ id: nextId("Z", m.zones), kind: zoneKind, points: pts, level: curLevel, label: "", source: "manual", confidence: 1 }); });
    }
    setDraft([]);
  };

  const deleteSelection = () => {
    const sel = useStore.getState().selection;
    if (!sel) return;
    st.edit((m) => {
      if (sel.type === "node") {
        m.nodes = m.nodes.filter((n) => n.id !== sel.id);
        m.edges = m.edges.filter((e) => e.a !== sel.id && e.b !== sel.id);
      } else if (sel.type === "edge") m.edges = m.edges.filter((e) => e.id !== sel.id);
      else if (sel.type === "zone") m.zones = m.zones.filter((z) => z.id !== sel.id);
      else if (sel.type === "area") m.areas = (m.areas || []).filter((z) => z.id !== sel.id);
      else if (sel.type === "location") m.locations = m.locations.filter((l) => l.id !== sel.id);
      else if (sel.type === "destination") m.destinations = m.destinations.filter((d) => d.id !== sel.id);
    });
    st.select(null);
  };

  // keyboard
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (document.activeElement?.tagName || "").toLowerCase();
      if (["input", "textarea", "select"].includes(tag)) return;
      if (!wrap.current?.matches(":hover") && !wrap.current?.contains(document.activeElement)) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? st.redo() : st.undo(); return; }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") { e.preventDefault(); st.redo(); return; }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); st.saveModel(); return; }
      if (e.key === "Escape") { setChainStart(null); setDraft([]); return; }
      if (e.key === "Enter" && tool === "zone") { finishZone(); return; }
      if ((e.key === "Delete" || e.key === "Backspace") && tools.includes("select")) { deleteSelection(); return; }
      const t = (Object.keys(TOOL_META) as Tool[]).find((x) => TOOL_META[x].key === e.key.toLowerCase());
      if (t && tools.includes(t)) { setTool(t); setChainStart(null); setDraft([]); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // zoom / pan
  const zoomAt = (factor: number, sx: number, sy: number) => {
    setView((v) => {
      const s2 = Math.min(Math.max(v.s * factor, 0.05), 80);
      const r = (rot * Math.PI) / 180, c = Math.cos(r), sn = Math.sin(r);
      // world point under cursor
      const dx = (sx - v.x) / v.s, dy = (sy - v.y) / v.s;
      const wx = c * dx + sn * dy, wy = -sn * dx + c * dy;
      return { s: s2, x: sx - s2 * (c * wx - sn * wy), y: sy - s2 * (sn * wx + c * wy) };
    });
  };
  const onWheel = (e: Konva.KonvaEventObject<WheelEvent>) => {
    e.evt.preventDefault();
    const p = stageRef.current!.getPointerPosition()!;
    zoomAt(e.evt.deltaY < 0 ? 1.15 : 1 / 1.15, p.x, p.y);
  };
  const onDown = (e: Konva.KonvaEventObject<MouseEvent>) => {
    const bgTarget = e.target === stageRef.current || e.target.name() === "bg" || e.target.name() === "overlay";
    if (e.evt.button === 1 || e.evt.button === 2 || tool === "pan" || (tool === "select" && bgTarget)) {
      panning.current = { x: e.evt.clientX, y: e.evt.clientY, vx: view.x, vy: view.y };
    }
  };
  const onMove = () => {
    const p = world();
    setCursor(p);
  };
  useEffect(() => {
    const mv = (e: MouseEvent) => {
      const pn = panning.current;
      if (!pn) return;
      setView((v) => ({ ...v, x: pn.vx + e.clientX - pn.x, y: pn.vy + e.clientY - pn.y }));
    };
    const up = () => { panning.current = null; };
    window.addEventListener("mousemove", mv);
    window.addEventListener("mouseup", up);
    return () => { window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", up); };
  }, []);

  // drag helpers for points
  const dragProps = (type: "node" | "location" | "destination", id: string) => ({
    draggable: tool === "select",
    onDragStart: () => st.edit(() => {}, true),
    onDragMove: (ev: Konva.KonvaEventObject<DragEvent>) => {
      const { x, y } = ev.target.position();
      st.edit((m) => {
        const arr: any[] = type === "node" ? m.nodes : type === "location" ? m.locations : m.destinations;
        const o = arr.find((q) => q.id === id);
        if (o) { o.x = x; o.y = y; }
      }, false);
    },
    onMouseDown: (ev: Konva.KonvaEventObject<MouseEvent>) => { if (tool === "select") ev.cancelBubble = true; },
    onClick: (ev: Konva.KonvaEventObject<MouseEvent>) => {
      if (tool === "select" || tool === "pan") { ev.cancelBubble = true; st.select({ type, id }); }
    },
  });

  // ---- render data ------------------------------------------------------------
  const zones = (model?.zones || []).filter((z) => onLevel(z.level) && z.points.length >= (z.kind === "wall" ? 2 : 3) && layers[(ZONE_STYLE[z.kind]?.layer || "structures") as keyof typeof layers]);
  const edges = useMemo(() => (model?.edges || []).map((e) => ({ e, pl: model ? edgePolyline(model, e, nodeMap) : null })).filter((x) => x.pl), [model, nodeMap]);
  const closed = new Set(closedEdges);
  const highlighted = run?.results.find((r) => r.location_id === highlight);

  const heatLines = useMemo(() => {
    if (!heat) return [];
    const out: { pts: number[]; color: string; key: string }[] = [];
    heat.segments.forEach((s, si) => {
      if (!onLevel(s.level)) return;
      let cur: number[] = [], col = "";
      for (let i = 0; i < s.points.length - 1; i++) {
        const a = s.values[i], b = s.values[i + 1];
        const v = a === null || b === null ? null : (a + b) / 2;
        const c = bandColor(v, heat.bands);
        if (c !== col && cur.length) { out.push({ pts: cur, color: col, key: `${si}-${i}` }); cur = [s.points[i][0], s.points[i][1]]; }
        if (!cur.length) cur = [s.points[i][0], s.points[i][1]];
        cur.push(s.points[i + 1][0], s.points[i + 1][1]);
        col = c;
      }
      if (cur.length) out.push({ pts: cur, color: col, key: `${si}-end` });
    });
    return out;
  }, [heat, onLevel]);

  const measureText = draft.length === 2 && (tool === "measure" || tool === "calibrate")
    ? (() => { const d = dist(draft[0], draft[1]); return mpu ? `${(d * mpu).toFixed(2)} m  (${d.toFixed(1)} units)` : `${d.toFixed(1)} units – not calibrated`; })()
    : null;

  const cursorStyle = tool === "pan" ? "grab" : ["node", "edge", "zone", "location", "destination", "measure", "calibrate", "probe", "closure"].includes(tool) ? "crosshair" : "default";

  return (
    <div className={clsx("relative bg-[#E9EEF5] rounded-xl overflow-hidden border border-slate-200 select-none", className)} ref={wrap} tabIndex={0}
      onContextMenu={(e) => e.preventDefault()} style={{ cursor: cursorStyle }}>
      <Stage ref={stageRef} width={box.w} height={box.h} onWheel={onWheel} onMouseDown={onDown} onMouseMove={onMove} onClick={handleClick}
        onDblClick={() => tool === "zone" && finishZone()}>
        <Layer>
          <Group ref={groupRef} x={view.x} y={view.y} scaleX={view.s} scaleY={view.s} rotation={rot} offsetX={W / 2} offsetY={H / 2}>
            <Rect name="bg" width={W} height={H} fill="white" shadowColor="#0f172a" shadowBlur={12 * k} shadowOpacity={0.15} />
            {layers.pdf && bg && <KImage name="bg" image={bg} width={W} height={H} />}
            {overlayImg && imageOverlay && <KImage name="overlay" image={overlayImg} width={W} height={H} opacity={imageOverlay.opacity} listening={false} />}
            {/* zones */}
            {zones.map((z) => {
              const s = ZONE_STYLE[z.kind];
              const sel = selection?.type === "zone" && selection.id === z.id;
              return (
                <Line key={z.id} points={flat(z.points)} closed={z.kind !== "wall"} fill={z.kind === "wall" ? undefined : s.fill} stroke={sel ? "#00A99D" : s.stroke} strokeWidth={sel ? 2.5 : (z.kind === "wall" || z.kind === "building" ? 2 : 1)}
                  strokeScaleEnabled={false} dash={z.kind.endsWith("proposed") || z.kind === "unclassified" ? [6, 4] : undefined}
                  onClick={(ev) => { if (tool === "select") { ev.cancelBubble = true; st.select({ type: "zone", id: z.id }); } }} />
              );
            })}
            {/* occupied areas (escape analysis) */}
            {(model?.areas || []).filter((a) => onLevel(a.level) && a.points.length >= 3).map((a) => {
              const sel = selection?.type === "area" && selection.id === a.id;
              return (
                <Line key={"area-" + a.id} points={flat(a.points)} closed fill="rgba(124,58,237,0.07)" stroke={sel ? "#00A99D" : "#7C3AED"} strokeWidth={sel ? 2.5 : 1.2}
                  strokeScaleEnabled={false} dash={[10, 5]}
                  onClick={(ev) => { if (tool === "select") { ev.cancelBubble = true; st.select({ type: "area", id: a.id }); } }} />
              );
            })}
            {/* heatmap */}
            {layers.heatmap && heatLines.map((h) => (
              <Line key={h.key} points={h.pts} stroke={h.color} strokeWidth={9} strokeScaleEnabled={false} lineCap="round" lineJoin="round" opacity={0.9} listening={false} />
            ))}
            {/* network */}
            {layers.network && edges.map(({ e, pl }) => {
              const a = nodeMap.get(e.a), b = nodeMap.get(e.b);
              if (!onLevel(a?.level) && !onLevel(b?.level)) return null;
              const sel = selection?.type === "edge" && selection.id === e.id;
              const isClosed = e.closed || closed.has(e.id);
              const color = edgeColors?.[e.id] || (isClosed ? "#DC3545" : e.status === "confirmed" ? (e.kind === "stair" || e.kind === "ladder" ? "#7C3AED" : "#183B64") : e.status === "proposed" ? "#F59E0B" : "#FCA5A5");
              const mid = along(pl!, 0.5);
              return (
                <Group key={e.id} onClick={(ev) => { if (tool === "select" || tool === "pan") { ev.cancelBubble = true; st.select({ type: "edge", id: e.id }); } }}>
                  {sel && <Line points={flat(pl!)} stroke="#00A99D" strokeWidth={9} opacity={0.35} strokeScaleEnabled={false} lineCap="round" />}
                  <Line points={flat(pl!)} stroke={color} strokeWidth={e.status === "confirmed" ? 2.5 : 2} strokeScaleEnabled={false}
                    dash={e.status === "proposed" ? [7, 5] : e.status === "rejected" ? [2, 4] : e.kind === "stair" ? [10, 3] : undefined}
                    hitStrokeWidth={12} opacity={e.status === "rejected" ? 0.5 : 1} lineCap="round" />
                  {e.directed && polyLen(pl!) > 12 * k && (
                    <RegularPolygon x={mid.p[0]} y={mid.p[1]} sides={3} radius={5 * k} rotation={mid.angle + 90} fill={color} listening={false} />
                  )}
                  {e.needs_review && e.status === "proposed" && <Circle x={mid.p[0]} y={mid.p[1]} radius={7 * k} stroke="#F59E0B" strokeWidth={1.5} strokeScaleEnabled={false} listening={false} />}
                  {isClosed && <Text x={mid.p[0] - 5 * k} y={mid.p[1] - 7 * k} text="✕" fontSize={14 * k} fill="#DC3545" fontStyle="bold" listening={false} />}
                  {sel && tool === "select" && e.points.map((pt, i) => (
                    <Circle key={i} x={pt[0]} y={pt[1]} radius={4 * k} fill="white" stroke="#00A99D" strokeWidth={1.5} strokeScaleEnabled={false} draggable
                      onDragStart={() => st.edit(() => {}, true)}
                      onDragMove={(ev) => { const q = ev.target.position(); st.edit((m) => { const ed = m.edges.find((x) => x.id === e.id)!; ed.points[i] = [q.x, q.y]; }, false); }}
                      onDblClick={(ev) => { ev.cancelBubble = true; st.edit((m) => { const ed = m.edges.find((x) => x.id === e.id)!; ed.points.splice(i, 1); }); }} />
                  ))}
                </Group>
              );
            })}
            {layers.network && (model?.nodes || []).filter((n) => onLevel(n.level)).map((n) => {
              const sel = selection?.type === "node" && selection.id === n.id;
              const fill = n.status === "proposed" ? "#FDE68A" : n.type === "door" || n.type === "gate" ? "#0EA5E9" : n.type === "exit" ? "#21A366" : n.type.includes("landing") ? "#7C3AED" : "#183B64";
              const r = (n.type === "junction" ? 3.2 : 4.5) * k;
              return n.type === "door" || n.type === "gate" ? (
                <Rect key={n.id} x={n.x} y={n.y} width={2 * r} height={2 * r} offsetX={r} offsetY={r} fill={fill} stroke={sel ? "#00A99D" : "white"} strokeWidth={sel ? 3 : 1} strokeScaleEnabled={false} {...dragProps("node", n.id)} />
              ) : (
                <Circle key={n.id} x={n.x} y={n.y} radius={sel ? r * 1.5 : r} fill={fill} stroke={sel ? "#00A99D" : "white"} strokeWidth={sel ? 3 : 1} strokeScaleEnabled={false} {...dragProps("node", n.id)} />
              );
            })}
            {/* detection preview */}
            {preview && (
              <Group listening={false}>
                {(preview.zones || []).map((z, i) => (
                  <Line key={`pz${i}`} points={flat(z.points)} closed stroke={ZONE_STYLE[z.kind]?.stroke || "#94A3B8"} fill={ZONE_STYLE[z.kind]?.fill} strokeWidth={1} dash={[4, 3]} strokeScaleEnabled={false} />
                ))}
                {(() => {
                  const pm = new Map(preview.nodes.map((n) => [n.id, n]));
                  return preview.edges.map((e) => {
                    const a = pm.get(e.a), b = pm.get(e.b);
                    if (!a || !b) return null;
                    const pts = [[a.x, a.y], ...e.points, [b.x, b.y]];
                    const mid = along(pts, 0.5);
                    const c = e.confidence >= 0.7 ? "#16A34A" : e.confidence >= 0.5 ? "#F59E0B" : "#DC3545";
                    return (
                      <Group key={e.id}>
                        <Line points={flat(pts)} stroke={c} strokeWidth={4} opacity={0.75} strokeScaleEnabled={false} lineCap="round" />
                        {e.directed && <RegularPolygon x={mid.p[0]} y={mid.p[1]} sides={3} radius={6 * k} rotation={mid.angle + 90} fill={c} />}
                      </Group>
                    );
                  });
                })()}
                {preview.nodes.map((n) => <Circle key={n.id} x={n.x} y={n.y} radius={3.5 * k} fill="#0F766E" />)}
                {(preview.arrows || []).map((a, i) => (
                  <Arrow key={`a${i}`} points={[a.tail[0], a.tail[1], a.tip[0], a.tip[1]]} stroke="#DB2777" fill="#DB2777" strokeWidth={1.5} pointerLength={5 * k} pointerWidth={5 * k} strokeScaleEnabled={false} />
                ))}
                {(preview.markers || []).map((m, i) => <Rect key={`m${i}`} x={m.x - 8 * k} y={m.y - 8 * k} width={16 * k} height={16 * k} stroke="#16A34A" strokeWidth={2} strokeScaleEnabled={false} dash={[3, 2]} />)}
              </Group>
            )}
            {/* calculated routes */}
            {layers.routes && run && run.results.map((r, i) => {
              if (!r.path_coords || (highlight && r.location_id !== highlight)) return null;
              return <Line key={`r${r.location_id}`} points={flat(r.path_coords)} stroke={ROUTE_COLORS[i % ROUTE_COLORS.length]} strokeWidth={highlight ? 6 : 3.5} opacity={highlight ? 0.95 : 0.7} strokeScaleEnabled={false} lineCap="round" lineJoin="round" listening={false} />;
            })}
            {layers.routes && showAlternatives && highlighted?.alternatives.map((a) => (
              <Line key={`alt${a.rank}`} points={flat(a.path_coords)} stroke="#64748B" strokeWidth={3} dash={[8, 6]} strokeScaleEnabled={false} opacity={0.8} listening={false} />
            ))}
            {probeRoute?.path_coords && (
              <Line points={flat(probeRoute.path_coords)} stroke="#0F172A" strokeWidth={5} strokeScaleEnabled={false} lineCap="round" opacity={0.85} listening={false} />
            )}
            {probeRoute && <Circle x={probeRoute.start_xy[0]} y={probeRoute.start_xy[1]} radius={6 * k} fill="#0F172A" stroke="white" strokeWidth={2} strokeScaleEnabled={false} listening={false} />}
            {/* people (agent-based playback) */}
            {dots && dots.filter((d) => onLevel(d.level)).map((d, i) => (
              <Circle key={`dot${i}`} x={d.x} y={d.y} radius={3 * k} fill={d.color} stroke={d.ring ? "#DC2626" : "white"}
                strokeWidth={d.ring ? 1.5 : 0.6} strokeScaleEnabled={false} listening={false} perfectDrawEnabled={false} />
            ))}
            {/* destinations */}
            {layers.destinations && (model?.destinations || []).filter((d) => onLevel(d.level)).map((d) => {
              const sel = selection?.type === "destination" && selection.id === d.id;
              return (
                <Group key={d.id} x={d.x} y={d.y} {...dragProps("destination", d.id)}>
                  <Rect x={-9 * k} y={-9 * k} width={18 * k} height={18 * k} fill={d.available ? "#21A366" : "#94A3B8"} stroke={sel ? "#00A99D" : "white"} strokeWidth={sel ? 3 : 2} strokeScaleEnabled={false} cornerRadius={3 * k} />
                  <Text x={-9 * k} y={-6 * k} width={18 * k} align="center" text="M" fontSize={11 * k} fill="white" fontStyle="bold" listening={false} />
                  <Text x={12 * k} y={-6 * k} text={d.name} fontSize={11 * k} fill="#065F46" fontStyle="bold" listening={false} />
                </Group>
              );
            })}
            {/* locations */}
            {layers.locations && (model?.locations || []).filter((l) => onLevel(l.level)).map((l, i) => {
              const sel = selection?.type === "location" && selection.id === l.id;
              const res = run?.results.find((r) => r.location_id === l.id);
              const col = !res ? "#2563EB" : res.total_time_s === undefined ? "#DC3545" : res.flags.includes("exceeds_criteria") ? "#F59E0B" : "#2563EB";
              return (
                <Group key={l.id} x={l.x} y={l.y} {...dragProps("location", l.id)} onDblClick={() => st.setHighlight(st.highlight === l.id ? undefined : l.id)}>
                  <Circle radius={(sel ? 10 : 8) * k} fill={col} stroke={sel || highlight === l.id ? "#00A99D" : "white"} strokeWidth={sel ? 3 : 2} strokeScaleEnabled={false} />
                  <Text x={-8 * k} y={-5 * k} width={16 * k} align="center" text={String(l.personnel)} fontSize={9.5 * k} fill="white" fontStyle="bold" listening={false} />
                  <Text x={11 * k} y={-6 * k} text={`${l.name}${res?.total_time_s !== undefined ? ` · ${res.total_time_s.toFixed(0)} s` : ""}`} fontSize={11 * k} fill="#1E3A8A" fontStyle="bold" listening={false} />
                </Group>
              );
            })}
            {/* drafts */}
            {tool === "edge" && chainStart && cursor && nodeMap.get(chainStart) && (
              <Line points={[nodeMap.get(chainStart)!.x, nodeMap.get(chainStart)!.y, cursor[0], cursor[1]]} stroke="#00A99D" strokeWidth={2} dash={[6, 4]} strokeScaleEnabled={false} listening={false} />
            )}
            {tool === "zone" && draft.length > 0 && (
              <Line points={flat([...draft, ...(cursor ? [cursor] : [])])} closed={draft.length > 1} stroke="#00A99D" fill="rgba(0,169,157,0.1)" strokeWidth={2} dash={[6, 4]} strokeScaleEnabled={false} listening={false} />
            )}
            {(tool === "measure" || tool === "calibrate") && draft.length > 0 && (
              <Group listening={false}>
                <Line points={flat(draft.length === 1 && cursor ? [draft[0], cursor] : draft)} stroke={tool === "calibrate" ? "#DB2777" : "#0F172A"} strokeWidth={2} strokeScaleEnabled={false} dash={[8, 4]} />
                {draft.map((p, i) => <Circle key={i} x={p[0]} y={p[1]} radius={4 * k} fill={tool === "calibrate" ? "#DB2777" : "#0F172A"} />)}
                {measureText && <Text x={(draft[0][0] + draft[1][0]) / 2 + 6 * k} y={(draft[0][1] + draft[1][1]) / 2 - 16 * k} text={measureText} fontSize={12 * k} fill="#0F172A" fontStyle="bold" padding={2} />}
              </Group>
            )}
          </Group>
        </Layer>
      </Stage>

      {/* toolbar */}
      <div className="absolute top-2 left-2 flex flex-wrap items-center gap-1 bg-white/95 backdrop-blur rounded-lg shadow-panel border border-slate-200 p-1 max-w-[calc(100%-1rem)]">
        {tools.map((t) => (
          <button key={t} title={TOOL_META[t].label} onClick={() => { setTool(t); setChainStart(null); setDraft([]); }}
            className={clsx("w-8 h-8 grid place-items-center rounded-md", tool === t ? "bg-deep text-white" : "text-slate-600 hover:bg-slate-100")}>
            {TOOL_META[t].icon}
          </button>
        ))}
        <span className="w-px h-6 bg-slate-200 mx-0.5" />
        <IconBtn title="Zoom in" onClick={() => zoomAt(1.3, box.w / 2, box.h / 2)}><ZoomIn size={15} /></IconBtn>
        <IconBtn title="Zoom out" onClick={() => zoomAt(1 / 1.3, box.w / 2, box.h / 2)}><ZoomOut size={15} /></IconBtn>
        <IconBtn title="Fit to screen" onClick={fit}><Maximize size={15} /></IconBtn>
        <IconBtn title="Rotate view 90°" onClick={() => setRot((r) => (r + 90) % 360)}><RotateCw size={15} /></IconBtn>
        {tools.includes("select") && <>
          <span className="w-px h-6 bg-slate-200 mx-0.5" />
          <IconBtn title="Undo (Ctrl+Z)" onClick={st.undo} disabled={!st.past.length}><Undo2 size={15} /></IconBtn>
          <IconBtn title="Redo (Ctrl+Y)" onClick={st.redo} disabled={!st.future.length}><Redo2 size={15} /></IconBtn>
        </>}
        <span className="w-px h-6 bg-slate-200 mx-0.5" />
        <div className="relative">
          <IconBtn title="Layers" onClick={() => setShowLayers((v) => !v)}><Layers size={15} /></IconBtn>
          {showLayers && (
            <div className="absolute z-10 top-9 left-0 w-64 bg-white rounded-lg shadow-xl border p-2 space-y-0.5">
              {LAYERS.map((l) => (
                <label key={l.key} className="flex items-center gap-2 text-xs px-1.5 py-1 rounded hover:bg-slate-50 cursor-pointer">
                  <input type="checkbox" checked={layers[l.key]} onChange={(e) => st.setLayer(l.key, e.target.checked)} className="accent-teal" />
                  {l.label}
                </label>
              ))}
            </div>
          )}
        </div>
        {model && model.levels.length > 1 && (
          <select className="text-xs border rounded-md px-1.5 py-1 bg-white" value={level} onChange={(e) => st.setLevel(e.target.value)} title="Level filter">
            <option value="all">All levels</option>
            {model.levels.map((l) => <option key={l.id} value={l.id}>{l.name} ({l.elevation_m >= 0 ? "+" : ""}{l.elevation_m} m)</option>)}
          </select>
        )}
        {tool === "edge" && <MiniSelect value={edgeKind} onChange={(v) => setEdgeKind(v as EdgeKind)} options={EDGE_KINDS} />}
        {tool === "node" && <MiniSelect value={nodeType} onChange={setNodeType} options={["junction", "door", "gate", "exit", "stair_landing", "ladder_landing", "access"]} />}
        {tool === "zone" && <MiniSelect value={zoneKind} onChange={(v) => setZoneKind(v as any)} options={[...ZONE_KINDS, "occupied_area"]} />}
        {(tool === "edge" || tool === "node") && <MiniSelect value={newStatus} onChange={(v) => setNewStatus(v as Status)} options={["confirmed", "proposed"]} />}
      </div>

      {/* hint */}
      <div className="absolute top-2 right-2 text-[11px] bg-navy/85 text-white rounded-md px-2 py-1 max-w-xs pointer-events-none">
        {tool === "edge" ? (chainStart ? "Click next point · Esc to finish chain" : "Click start node / point (snaps to nodes and segments)")
          : tool === "zone" ? "Click vertices · double-click or Enter to close · Esc cancel"
          : tool === "calibrate" ? "Pick two points of a known dimension"
          : tool === "measure" ? "Click two points to measure"
          : tool === "probe" ? "Click on the route network to query escape time"
          : tool === "closure" ? "Click route segments to close / reopen"
          : tool === "select" ? "Click to select · drag to move · Del to delete · wheel to zoom" : TOOL_META[tool].label}
      </div>

      {/* status bar */}
      <div className="absolute bottom-0 inset-x-0 flex items-center gap-3 px-3 py-1 text-[11px] text-slate-600 bg-white/90 border-t border-slate-200 font-mono">
        <Target size={12} />
        <span>{cursor ? `x ${cursor[0].toFixed(1)}  y ${cursor[1].toFixed(1)} u` : "–"}</span>
        {cursor && mpu && <span>({(cursor[0] * mpu).toFixed(1)} m, {(cursor[1] * mpu).toFixed(1)} m)</span>}
        <span className="ml-auto">zoom {(view.s * 100).toFixed(0)}%</span>
        <span>{rot}°</span>
        <span className={calibrated ? "text-ok" : "text-bad"}>{calibrated ? `1 u = ${(mpu! * 1000).toFixed(1)} mm` : "uncalibrated"}</span>
        {st.dirty && <span className="text-amber-600">● unsaved</span>}
      </div>
      {!drawing && <div className="absolute inset-0 grid place-items-center text-slate-500 text-sm">No drawing loaded</div>}
      {children}
    </div>
  );
}

function IconBtn({ children, title, onClick, disabled }: { children: ReactNode; title: string; onClick: () => void; disabled?: boolean }) {
  return <button title={title} onClick={onClick} disabled={disabled} className="w-8 h-8 grid place-items-center rounded-md text-slate-600 hover:bg-slate-100 disabled:opacity-40"><>{children}</></button>;
}

function MiniSelect({ value, onChange, options }: { value: string; onChange: (v: string) => void; options: string[] }) {
  return (
    <select className="text-xs border rounded-md px-1.5 py-1 bg-white" value={value} onChange={(e) => onChange(e.target.value)}>
      {options.map((o) => <option key={o} value={o}>{o.replace(/_/g, " ")}</option>)}
    </select>
  );
}

export { DoorOpen };
