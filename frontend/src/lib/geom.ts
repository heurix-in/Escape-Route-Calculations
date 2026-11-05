import type { DrawingModel, Edge } from "./types";

export type Pt = [number, number];

export const dist = (a: number[], b: number[]) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export function edgePolyline(m: DrawingModel, e: Edge, nodeMap?: Map<string, { x: number; y: number }>): Pt[] | null {
  const nm = nodeMap || new Map(m.nodes.map((n) => [n.id, n]));
  const a = nm.get(e.a), b = nm.get(e.b);
  if (!a || !b) return null;
  return [[a.x, a.y], ...e.points.map((p) => [p[0], p[1]] as Pt), [b.x, b.y]];
}

export function polyLen(pts: number[][]): number {
  let L = 0;
  for (let i = 0; i < pts.length - 1; i++) L += dist(pts[i], pts[i + 1]);
  return L;
}

/** Closest point on polyline: returns point, distance, segment index and arc-length position. */
export function projectOnPolyline(p: number[], pts: number[][]) {
  let best = { pt: pts[0] as number[], d: Infinity, seg: 0, s: 0 };
  let acc = 0;
  for (let i = 0; i < pts.length - 1; i++) {
    const a = pts[i], b = pts[i + 1];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const L2 = dx * dx + dy * dy;
    const t = L2 ? Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2)) : 0;
    const q = [a[0] + dx * t, a[1] + dy * t];
    const d = dist(p, q);
    if (d < best.d) best = { pt: q, d, seg: i, s: acc + Math.sqrt(L2) * t };
    acc += Math.sqrt(L2);
  }
  return best;
}

export function pointInPolygon(p: number[], poly: number[][]): boolean {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1], xj = poly[j][0], yj = poly[j][1];
    if (yi > p[1] !== yj > p[1] && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function flat(pts: number[][]): number[] {
  const out: number[] = [];
  for (const p of pts) out.push(p[0], p[1]);
  return out;
}

/** Point at fraction f (0..1) of polyline length, plus local direction angle (deg). */
export function along(pts: number[][], f: number): { p: number[]; angle: number } {
  const L = polyLen(pts);
  let target = L * f, acc = 0;
  for (let i = 0; i < pts.length - 1; i++) {
    const d = dist(pts[i], pts[i + 1]);
    if (acc + d >= target && d > 0) {
      const t = (target - acc) / d;
      const a = pts[i], b = pts[i + 1];
      return { p: [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t], angle: (Math.atan2(b[1] - a[1], b[0] - a[0]) * 180) / Math.PI };
    }
    acc += d;
  }
  const n = pts.length;
  return { p: pts[n - 1], angle: n > 1 ? (Math.atan2(pts[n - 1][1] - pts[n - 2][1], pts[n - 1][0] - pts[n - 2][0]) * 180) / Math.PI : 0 };
}

/** Split a polyline at arc-length position s into two polylines. */
export function splitPolyline(pts: number[][], s: number): [number[][], number[][]] {
  let acc = 0;
  for (let i = 0; i < pts.length - 1; i++) {
    const d = dist(pts[i], pts[i + 1]);
    if (acc + d >= s) {
      const t = d ? (s - acc) / d : 0;
      const q = [pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t];
      return [[...pts.slice(0, i + 1), q], [q, ...pts.slice(i + 1)]];
    }
    acc += d;
  }
  return [pts, [pts[pts.length - 1]]];
}

export function bandColor(v: number | null | undefined, bands: { max_s: number | null; color: string }[]): string {
  if (v === null || v === undefined) return "#6B21A8";
  for (const b of bands) if (b.max_s === null || v <= b.max_s) return b.color;
  return bands[bands.length - 1]?.color || "#DC3545";
}
