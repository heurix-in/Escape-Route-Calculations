"""Shared geometry utilities: skeleton tracing and polyline → route-network assembly."""
from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np
import shapely
from shapely.geometry import LineString, MultiLineString, Point
from shapely.ops import linemerge

# Lines are noded on a 0.001 page-unit grid. Without it, two lines drawn on top of each other whose
# coordinates differ only by floating-point noise (a few millionths of a point, which depends on the PDF
# writer and reader) are noded as near-parallel crossing lines and break the route into slivers.
NODE_GRID = 1e-3

# ---------------------------------------------------------------------------
# Skeleton → polylines
# ---------------------------------------------------------------------------

_NB = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def skeleton_polylines(skel: np.ndarray, min_len_px: float = 4.0) -> list[list[tuple[float, float]]]:
    """Trace a 1-px skeleton into polylines between end points / junctions.

    Adjacent junction pixels are collapsed into one junction (cluster
    centroid) so that skeleton noise does not create micro-loops.
    Returns pixel-coordinate polylines (x, y).
    """
    sk = (skel > 0).astype(np.uint8)
    if not sk.any():
        return []
    kernel = np.ones((3, 3), np.uint8)
    deg = (cv2.filter2D(sk, -1, kernel, borderType=cv2.BORDER_CONSTANT) - 1) * sk
    keymask = ((deg != 2) & (sk > 0)).astype(np.uint8)
    nk, klab = cv2.connectedComponents(keymask, connectivity=8)
    cent = {}
    for c in range(1, nk):
        ys, xs = np.nonzero(klab == c)
        cent[c] = (float(xs.mean()), float(ys.mean()))
    ys, xs = np.nonzero(sk)
    pix = set(zip(ys.tolist(), xs.tolist()))

    def nbrs(p):
        y, x = p
        for dy, dx in _NB:
            q = (y + dy, x + dx)
            if q in pix:
                yield q

    visited: set = set()
    lines: list[list[tuple[float, float]]] = []
    for (y, x) in zip(*np.nonzero(keymask)):
        c0 = klab[y, x]
        for q in nbrs((y, x)):
            if klab[q] or q in visited:
                continue
            path = [cent[c0]]
            prev, cur = (y, x), q
            end_c = None
            while True:
                visited.add(cur)
                path.append((float(cur[1]), float(cur[0])))
                nxt = None
                for r in nbrs(cur):
                    if r == prev:
                        continue
                    if klab[r]:
                        if klab[r] != c0 or len(path) > 3:
                            end_c = klab[r]
                            nxt = None
                            break
                        continue
                    if r not in visited:
                        nxt = r
                        break
                if end_c is not None or nxt is None:
                    break
                prev, cur = cur, nxt
            if end_c is not None:
                path.append(cent[end_c])
            lines.append(path)
    # closed loops without any key pixel
    for p in list(pix):
        if p in visited or klab[p]:
            continue
        loop = [p]
        visited.add(p)
        cur = p
        while True:
            nxt = next((r for r in nbrs(cur) if r not in visited and not klab[r]), None)
            if nxt is None:
                break
            visited.add(nxt)
            loop.append(nxt)
            cur = nxt
        if len(loop) > 3:
            pts = [(float(x), float(y)) for (y, x) in loop]
            lines.append(pts + [pts[0]])
    out = []
    for pts in lines:
        if len(pts) < 2:
            continue
        L = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
        if L < min_len_px:
            continue
        out.append(simplify(pts, 1.0))
    # isolated single key clusters (dots) are ignored
    return out


def simplify(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    a = np.array(pts, dtype=np.float32).reshape(-1, 1, 2)
    s = cv2.approxPolyDP(a, eps, False).reshape(-1, 2)
    return [(float(x), float(y)) for x, y in s]


# ---------------------------------------------------------------------------
# Polylines → network
# ---------------------------------------------------------------------------


def _end_tangent(coords, at_start: bool, back: float = 0.0) -> tuple[float, float]:
    """Unit vector pointing *out of* the line at one end, averaged over ``back`` units."""
    c = coords if not at_start else list(reversed(coords))
    p = c[-1]
    acc = 0.0
    q = c[max(0, len(c) - 2)]
    for i in range(len(c) - 1, 0, -1):
        acc += math.dist(c[i], c[i - 1])
        q = c[i - 1]
        if acc >= back:
            break
    dx, dy = p[0] - q[0], p[1] - q[1]
    n = math.hypot(dx, dy) or 1.0
    return dx / n, dy / n


def bridge_gaps(lines: list[dict], max_gap: float, max_angle_deg: float = 35.0, t_join_tol: float = 4.0) -> list[dict]:
    """Bridge small gaps between dangling line ends (dashed / discrete arrows, broken scans).

    A bridge is created only towards a target lying within ``max_gap`` and
    within ``max_angle_deg`` of the end tangent (geometric continuity), or to
    a nearby line body (T-junction) within ``t_join_tol``.
    """
    if not lines:
        return []
    raw = [LineString(l["coords"]) for l in lines if len(l["coords"]) >= 2]
    raw = [g for g in raw if g.length > 0]
    if not raw:
        return []
    noded = shapely.union_all(raw, grid_size=NODE_GRID)
    merged = noded if isinstance(noded, LineString) else linemerge(noded)
    geoms = list(merged.geoms) if isinstance(merged, MultiLineString) else [merged]
    # endpoint degree on the noded network
    deg: dict = {}
    for g in geoms:
        for c in (g.coords[0], g.coords[-1]):
            k = (round(c[0], 1), round(c[1], 1))
            deg[k] = deg.get(k, 0) + 1
    ends = []
    for i, g in enumerate(geoms):
        c = list(g.coords)
        ends.append((i, True, c[0], _end_tangent(c, True, t_join_tol * 3)))
        ends.append((i, False, c[-1], _end_tangent(c, False, t_join_tol * 3)))

    def dangling(p, own):
        return deg.get((round(p[0], 1), round(p[1], 1)), 0) == 1

    dang = [e for e in ends if dangling(e[2], e[0])]
    bridges = []
    used = set()
    cos_max = math.cos(math.radians(max_angle_deg))
    for (i, st, p, t) in dang:
        if (i, st) in used:
            continue
        best = None
        for (j, st2, q, t2) in dang:
            if j == i:
                continue
            dx, dy = q[0] - p[0], q[1] - p[1]
            d = math.hypot(dx, dy)
            if d == 0 or d > max_gap:
                continue
            c = (dx * t[0] + dy * t[1]) / d
            c2 = -(dx * t2[0] + dy * t2[1]) / d  # target end must face back towards us
            if c >= cos_max and c2 >= cos_max * 0.8:
                score = d * (2 - c)
                if best is None or score < best[0]:
                    best = (score, q, (j, st2))
        # ray cast along the end tangent onto another route line (arrow stopping short of a junction)
        ray = LineString([p, (p[0] + t[0] * max_gap, p[1] + t[1] * max_gap)])
        if best is not None:
            seg = LineString([p, best[1]])
            crosses = any(j not in (i, best[2][0]) and seg.crosses(g) for j, g in enumerate(geoms))
            if not crosses:
                used.add((i, st))
                used.add(best[2])
                bridges.append(dict(coords=[p, best[1]], confidence=0.6, bridge=True, direction=None))
                continue
        hit = None
        for j, g in enumerate(geoms):
            if j == i:
                continue
            x = ray.intersection(g)
            if x.is_empty:
                continue
            for qx, qy in shapely.get_coordinates(x).tolist():
                d = math.dist(p, (qx, qy))
                if d > 0.5 and (hit is None or d < hit[0]):
                    hit = (d, (qx, qy))
        if hit is not None:
            used.add((i, st))
            bridges.append(dict(coords=[p, hit[1]], confidence=0.65, bridge=True, direction=None))
            continue
        # T-join onto a line body
        P = Point(p)
        for j, g in enumerate(geoms):
            if j == i:
                continue
            d = g.distance(P)
            if 0.5 <= d <= t_join_tol:
                q = g.interpolate(g.project(P))
                bridges.append(dict(coords=[p, (q.x, q.y)], confidence=0.7, bridge=True, direction=None))
                used.add((i, st))
                break
    return bridges


def assemble(
    lines: list[dict],
    arrows: list[dict],
    snap_tol: float,
    id_prefix: str = "g",
    source: str = "detected_arrow",
    min_edge_len: float = 0.0,
    merge_len: float = 0.0,
) -> dict:
    """Node a set of polylines into a route network and infer travel direction.

    ``lines``  : [{coords:[(x,y)...], confidence, direction?:(dx,dy)}]
    ``arrows`` : [{tail:(x,y), tip:(x,y), confidence}]  (page units)
    """
    if not lines:
        return dict(nodes=[], edges=[])
    geoms = [LineString(l["coords"]) for l in lines if len(l["coords"]) >= 2 and LineString(l["coords"]).length > 0]
    confs = [l.get("confidence", 0.8) for l in lines if len(l["coords"]) >= 2 and LineString(l["coords"]).length > 0]
    bridge_flags = [l.get("bridge", False) for l in lines if len(l["coords"]) >= 2 and LineString(l["coords"]).length > 0]
    if not geoms:
        return dict(nodes=[], edges=[])
    noded = shapely.union_all(geoms, grid_size=NODE_GRID)
    merged = linemerge(noded) if not isinstance(noded, LineString) else noded
    chains = list(merged.geoms) if isinstance(merged, MultiLineString) else [merged]

    # snap endpoints into nodes
    node_pts: list[list[float]] = []

    def node_for(p) -> int:
        for k, q in enumerate(node_pts):
            if math.dist(p, q) <= snap_tol:
                return k
        node_pts.append([p[0], p[1]])
        return len(node_pts) - 1

    edges = []
    for ch in chains:
        if ch.length < min_edge_len:
            continue
        c = list(ch.coords)
        a, b = node_for(c[0]), node_for(c[-1])
        if a == b and ch.length < 3 * snap_tol:
            continue
        # confidence: length-weighted mean of contributing primitives
        mid = ch.interpolate(0.5, normalized=True)
        contrib = [(g, cf, br) for g, cf, br in zip(geoms, confs, bridge_flags) if g.distance(mid) < snap_tol or ch.buffer(snap_tol).contains(g)]
        conf = min((cf for _, cf, _ in contrib), default=0.6) if any(br for *_, br in contrib) else (
            sum(cf for _, cf, _ in contrib) / len(contrib) if contrib else 0.6)
        has_bridge = any(br for *_, br in contrib)
        # direction votes from arrows
        vote = 0.0
        buf = ch.buffer(snap_tol * 2)
        for ar in arrows:
            tail, tip = Point(ar["tail"]), Point(ar["tip"])
            if not (buf.contains(tail) or buf.contains(tip)):
                continue
            st, sp = ch.project(tail), ch.project(tip)
            if abs(sp - st) < 1e-6:
                continue
            vote += (1 if sp > st else -1) * ar.get("confidence", 0.9)
        for l in lines:
            if l.get("direction") is not None and LineString(l["coords"]).distance(mid) < snap_tol:
                g = LineString(l["coords"])
                d = l["direction"]
                p0 = g.interpolate(0.4, normalized=True)
                p1 = Point(p0.x + d[0], p0.y + d[1])
                vote += (1 if ch.project(p1) > ch.project(p0) else -1) * 0.5
        directed = abs(vote) > 0.3
        if vote < -0.3:
            c = list(reversed(c))
            a, b = b, a
        if not directed:
            conf = min(conf, 0.55)
        edges.append(dict(a=a, b=b, coords=c, directed=directed, confidence=round(float(conf), 3),
                          bridge=has_bridge, arrow_votes=round(vote, 2)))

    edges = simplify_network(node_pts, edges, merge_len)
    deg = [0] * len(node_pts)
    indeg = [0] * len(node_pts)
    outdeg = [0] * len(node_pts)
    for e in edges:
        deg[e["a"]] += 1
        deg[e["b"]] += 1
        if e["directed"]:
            outdeg[e["a"]] += 1
            indeg[e["b"]] += 1
    nodes = []
    for k, p in enumerate(node_pts):
        if deg[k] == 0:
            continue
        role = "junction" if deg[k] >= 3 else ("end" if deg[k] == 1 else "bend")
        if deg[k] == 1 and indeg[k] == 1:
            role = "route_terminus"
        elif deg[k] == 1 and outdeg[k] == 1:
            role = "route_origin"
        nodes.append(dict(id=f"{id_prefix}n{k}", x=round(p[0], 2), y=round(p[1], 2), role=role, degree=deg[k]))
    out_edges = []
    edges = [e for e in edges if e["a"] != e["b"]]
    for i, e in enumerate(edges):
        pts = [[round(x, 2), round(y, 2)] for x, y in simplify(e["coords"], snap_tol * 0.25)[1:-1]]
        needs_review = e["confidence"] < 0.7 or not e["directed"]
        reasons = []
        if e.get("conflict"):
            reasons.append("conflicting arrow directions")
            needs_review = True
        if e["bridge"]:
            reasons.append("gap bridged by continuity analysis")
        if not e["directed"] and source == "detected_arrow":
            reasons.append("no arrowhead – direction unknown")
        out_edges.append(dict(
            id=f"{id_prefix}e{i}", a=f"{id_prefix}n{e['a']}", b=f"{id_prefix}n{e['b']}", points=pts,
            directed=e["directed"], confidence=e["confidence"], needs_review=needs_review, source=source,
            label="; ".join(reasons),
        ))
    return dict(nodes=nodes, edges=out_edges)


def prune_spurs(polys: list[list[tuple[float, float]]], min_spur: float) -> list[list[tuple[float, float]]]:
    """Remove short dangling skeleton branches (iteratively)."""
    polys = [p for p in polys if len(p) >= 2]
    for _ in range(3):
        cnt: dict = {}
        for p in polys:
            for e in (tuple(np.round(p[0], 1)), tuple(np.round(p[-1], 1))):
                cnt[e] = cnt.get(e, 0) + 1
        keep = []
        changed = False
        for p in polys:
            L = sum(math.dist(p[i], p[i + 1]) for i in range(len(p) - 1))
            e0, e1 = tuple(np.round(p[0], 1)), tuple(np.round(p[-1], 1))
            dangling = cnt[e0] == 1 or cnt[e1] == 1
            attached = cnt[e0] > 1 or cnt[e1] > 1
            if dangling and attached and L < min_spur:
                changed = True
                continue
            keep.append(p)
        polys = keep
        if not changed:
            break
    return polys


def to_units(poly, zoom: float) -> list[tuple[float, float]]:
    return [(x / zoom, y / zoom) for x, y in poly]


def nearest(items, p, key) -> Optional[dict]:
    best, bd = None, math.inf
    for it in items:
        d = math.dist(key(it), p)
        if d < bd:
            best, bd = it, d
    return best


def _plen(c) -> float:
    return sum(math.dist(c[i], c[i + 1]) for i in range(len(c) - 1))


def simplify_network(node_pts: list[list[float]], edges: list[dict], merge_len: float) -> list[dict]:
    """Clean a traced network in place of node indices.

    1. contract edges shorter than ``merge_len`` (arrowhead clutter, skeleton noise);
    2. drop duplicate parallel edges;
    3. merge chains through degree-2 nodes into single segments, keeping travel
       direction when consistent and flagging conflicting arrow directions.
    """
    edges = [dict(e) for e in edges]
    if merge_len > 0:
        changed = True
        while changed:
            changed = False
            deg: dict[int, int] = {}
            for e in edges:
                deg[e["a"]] = deg.get(e["a"], 0) + 1
                deg[e["b"]] = deg.get(e["b"], 0) + 1
            for e in sorted(edges, key=lambda e: _plen(e["coords"])):
                if e["a"] == e["b"] or _plen(e["coords"]) >= merge_len:
                    continue
                keep, gone = (e["a"], e["b"]) if deg.get(e["a"], 0) >= deg.get(e["b"], 0) else (e["b"], e["a"])
                # a dangling short end piece is simply removed; otherwise contract onto the junction
                edges.remove(e)
                for o in edges:
                    for end, idx in (("a", 0), ("b", -1)):
                        if o[end] == gone:
                            o[end] = keep
                            o["coords"][idx] = tuple(node_pts[keep])
                changed = True
                break
            edges = [e for e in edges if not (e["a"] == e["b"] and _plen(e["coords"]) < 3 * merge_len)]
    # duplicates
    uniq: dict = {}
    for e in edges:
        k = tuple(sorted((e["a"], e["b"])))
        L = _plen(e["coords"])
        prev = uniq.get(k)
        if prev is None:
            uniq[k] = [e]
            continue
        dup = None
        for o in prev:
            Lo = _plen(o["coords"])
            if abs(Lo - L) <= max(0.25 * max(L, Lo), merge_len):
                dup = o
                break
        if dup is None:
            prev.append(e)
            continue
        if (e["directed"] and not dup["directed"]) or (e["directed"] == dup["directed"] and e["confidence"] > dup["confidence"]):
            prev[prev.index(dup)] = e
    edges = [e for lst in uniq.values() for e in lst]
    # merge degree-2 chains
    while True:
        inc: dict[int, list[dict]] = {}
        for e in edges:
            if e["a"] == e["b"]:
                continue
            inc.setdefault(e["a"], []).append(e)
            inc.setdefault(e["b"], []).append(e)
        target = next((n for n, lst in inc.items() if len(lst) == 2 and lst[0] is not lst[1]
                       and {lst[0]["a"], lst[0]["b"]} != {lst[1]["a"], lst[1]["b"]}), None)
        if target is None:
            break
        e1, e2 = inc[target]
        # orient e1: x -> target, e2: target -> y
        c1 = e1["coords"] if e1["b"] == target else list(reversed(e1["coords"]))
        f1 = (e1["b"] == target)  # True if e1 natural direction points into target
        c2 = e2["coords"] if e2["a"] == target else list(reversed(e2["coords"]))
        f2 = (e2["a"] == target)
        x = e1["a"] if e1["b"] == target else e1["b"]
        y = e2["b"] if e2["a"] == target else e2["a"]
        L1, L2 = _plen(c1), _plen(c2)
        conf = (e1["confidence"] * L1 + e2["confidence"] * L2) / max(L1 + L2, 1e-9)
        directed = False
        conflict = False
        rev = False
        if e1["directed"] and e2["directed"]:
            if f1 == f2:
                directed, rev = True, not f1
            else:
                conflict = True
        elif e1["directed"] or e2["directed"]:
            directed = True
            rev = not (f1 if e1["directed"] else f2)
        coords = c1 + c2[1:]
        a, b = x, y
        if rev:
            coords = list(reversed(coords))
            a, b = y, x
        merged = dict(a=a, b=b, coords=coords, directed=directed, confidence=round(min(conf, 0.5) if conflict else conf, 3),
                      bridge=e1.get("bridge") or e2.get("bridge"), conflict=conflict or e1.get("conflict") or e2.get("conflict"))
        edges = [e for e in edges if e is not e1 and e is not e2] + [merged]
    return edges
