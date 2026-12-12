"""Straight-segment utilities shared by the Phase 2 drawing readers.

Plot plans are drawn almost entirely with straight lines. Working with line
segments (instead of pixel skeletons) gives a small, clean network:

* :func:`hough_segments`  – straight segments from a binary mask (scans); the
  allowed gap bridges dashed lines and scan drop-outs.
* :func:`merge_collinear` – joins pieces that lie on one line (dashes, broken
  scan strokes, road edges interrupted at crossings) into single segments.
* :func:`node_segments`   – splits segments at crossings and T-joins, extending
  dangling ends onto a nearby segment when the gap is small. Every extension is
  reported with its length so uncertain joins can be flagged for review.

All coordinates are in page units unless stated otherwise.
"""
from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np

Seg = tuple[tuple[float, float], tuple[float, float]]


def seg_len(s: Seg) -> float:
    return math.dist(s[0], s[1])


def seg_angle(s: Seg) -> float:
    """Direction in degrees, folded into [0, 180)."""
    return math.degrees(math.atan2(s[1][1] - s[0][1], s[1][0] - s[0][0])) % 180.0


def angle_diff(a: float, b: float) -> float:
    d = abs(a - b) % 180.0
    return min(d, 180.0 - d)


def point_seg_dist(p, a, b) -> tuple[float, float]:
    """Distance from p to segment ab and the parameter t of the closest point."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2
    tc = max(0.0, min(1.0, t))
    return math.hypot(p[0] - a[0] - tc * dx, p[1] - a[1] - tc * dy), t


def hough_segments(mask: np.ndarray, zoom: float, min_len_px: float = 20, max_gap_px: float = 20,
                   threshold: int = 25) -> list[Seg]:
    """Probabilistic Hough transform on a thin-line mask. Returns segments in page units."""
    if not mask.any():
        return []
    lines = cv2.HoughLinesP(mask, 1, np.pi / 720, threshold, minLineLength=min_len_px, maxLineGap=max_gap_px)
    out = []
    if lines is None:
        return out
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        out.append(((x1 / zoom, y1 / zoom), (x2 / zoom, y2 / zoom)))
    return out


def merge_collinear(segs: list[Seg], ang_tol: float = 3.0, off_tol: float = 2.0, gap_tol: float = 10.0,
                    min_len: float = 0.0) -> list[Seg]:
    """Merge segments lying on a common line whose extents overlap or are separated by < gap_tol."""
    segs = [s for s in segs if seg_len(s) > 1e-6]
    # group by direction, then by offset, then by interval along the line
    order = sorted(range(len(segs)), key=lambda i: -seg_len(segs[i]))
    used = [False] * len(segs)
    out: list[Seg] = []
    for i in order:
        if used[i]:
            continue
        used[i] = True
        a, b = segs[i]
        ang = math.atan2(b[1] - a[1], b[0] - a[0])
        ux, uy = math.cos(ang), math.sin(ang)
        nx, ny = -uy, ux
        ox, oy = a
        lo, hi = 0.0, seg_len(segs[i])
        members = [(a, b)]
        changed = True
        while changed:
            changed = False
            for j in order:
                if used[j]:
                    continue
                c, d = segs[j]
                if angle_diff(math.degrees(ang) % 180, seg_angle(segs[j])) > ang_tol:
                    continue
                oc = (c[0] - ox) * nx + (c[1] - oy) * ny
                od = (d[0] - ox) * nx + (d[1] - oy) * ny
                if abs(oc) > off_tol or abs(od) > off_tol:
                    continue
                tc = (c[0] - ox) * ux + (c[1] - oy) * uy
                td = (d[0] - ox) * ux + (d[1] - oy) * uy
                s0, s1 = min(tc, td), max(tc, td)
                if s0 > hi + gap_tol or s1 < lo - gap_tol:
                    continue
                lo, hi = min(lo, s0), max(hi, s1)
                members.append((c, d))
                used[j] = True
                changed = True
        # least-squares refit of the offset over the member end points (length weighted)
        offs, wts = [], []
        for c, d in members:
            w = math.dist(c, d)
            for p in (c, d):
                offs.append((p[0] - ox) * nx + (p[1] - oy) * ny)
                wts.append(w)
        off = float(np.average(offs, weights=wts)) if sum(wts) > 0 else 0.0
        p0 = (ox + ux * lo + nx * off, oy + uy * lo + ny * off)
        p1 = (ox + ux * hi + nx * off, oy + uy * hi + ny * off)
        if math.dist(p0, p1) >= min_len:
            out.append((p0, p1))
    return out


def _intersect(a, b, c, d) -> Optional[tuple[float, float, float, float]]:
    """Intersection of infinite lines ab and cd: returns (x, y, t_ab, t_cd) or None when parallel."""
    r = (b[0] - a[0], b[1] - a[1])
    s = (d[0] - c[0], d[1] - c[1])
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) < 1e-9:
        return None
    qp = (c[0] - a[0], c[1] - a[1])
    t = (qp[0] * s[1] - qp[1] * s[0]) / den
    u = (qp[0] * r[1] - qp[1] * r[0]) / den
    return a[0] + t * r[0], a[1] + t * r[1], t, u


def node_segments(segs: list[Seg], join_tol: float, snap_tol: float = 1.0) -> dict:
    """Build a planar network from segments.

    * Crossings split both segments.
    * A dangling end within ``join_tol`` of another segment (measured along its
      own direction, or perpendicular for a short miss) is extended to it.
    Returns ``dict(nodes=[(x, y)], edges=[(i, j, joined_gap)])`` where ``joined_gap``
    is the length added to close a gap (0 for an exact join).
    """
    segs = [((float(a[0]), float(a[1])), (float(b[0]), float(b[1]))) for a, b in segs if math.dist(a, b) > 1e-6]
    n = len(segs)
    ends = [[list(s[0]), list(s[1])] for s in segs]
    gaps = [[0.0, 0.0] for _ in segs]
    # 1. extend dangling ends onto other segments
    for i in range(n):
        for k in (0, 1):
            p = ends[i][k]
            q = ends[i][1 - k]
            L = math.dist(p, q)
            if L < 1e-6:
                continue
            ux, uy = (p[0] - q[0]) / L, (p[1] - q[1]) / L
            best = None
            for j in range(n):
                if j == i:
                    continue
                a, b = segs[j]
                d0, _ = point_seg_dist(p, a, b)
                if d0 <= snap_tol:
                    best = (0.0, None)
                    break
                hit = _intersect(q, p, a, b)
                if hit is None:
                    continue
                x, y, t, u = hit
                ext = (t - 1.0) * L  # beyond p along own direction
                lj = seg_len(segs[j])
                tol_u = join_tol / lj if lj > 0 else 0
                if -snap_tol <= ext <= join_tol and -tol_u <= u <= 1 + tol_u:
                    if best is None or ext < best[0]:
                        best = (max(ext, 0.0), (x, y))
            if best and best[1] is not None:
                ends[i][k] = [best[1][0], best[1][1]]
                gaps[i][k] = best[0]
    segs = [(tuple(e[0]), tuple(e[1])) for e in ends]
    # 2. split at all intersections / touch points
    cuts = [[0.0, 1.0] for _ in segs]
    for i in range(n):
        a, b = segs[i]
        for j in range(i + 1, n):
            c, d = segs[j]
            hit = _intersect(a, b, c, d)
            if hit is None:
                continue
            x, y, t, u = hit
            ti = snap_tol / max(seg_len(segs[i]), 1e-6)
            tj = snap_tol / max(seg_len(segs[j]), 1e-6)
            if -ti <= t <= 1 + ti and -tj <= u <= 1 + tj:
                cuts[i].append(min(1.0, max(0.0, t)))
                cuts[j].append(min(1.0, max(0.0, u)))
    nodes: list[tuple[float, float]] = []

    def node_for(p) -> int:
        for k, q in enumerate(nodes):
            if abs(p[0] - q[0]) <= snap_tol and abs(p[1] - q[1]) <= snap_tol:
                return k
        nodes.append((p[0], p[1]))
        return len(nodes) - 1

    edges = []
    seen = set()
    for i, (a, b) in enumerate(segs):
        ts = sorted(set(round(t, 6) for t in cuts[i]))
        pts = [(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) for t in ts]
        for k in range(len(pts) - 1):
            u, v = node_for(pts[k]), node_for(pts[k + 1])
            if u == v:
                continue
            key = (min(u, v), max(u, v))
            if key in seen:
                continue
            seen.add(key)
            g = (gaps[i][0] if k == 0 else 0.0) + (gaps[i][1] if k == len(pts) - 2 else 0.0)
            edges.append((u, v, g))
    return dict(nodes=nodes, edges=edges)
