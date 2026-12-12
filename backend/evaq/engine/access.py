"""Open item 1 – access legs that walk around walls and obstacles.

A starting location, a destination or a sampled point of an occupied area
joins the route network by an *access leg*. Up to Phase 3 the leg was a
straight line to the nearest segment that did not cross an obstacle; walls of
buildings were not known to the engine at all, so a point inside a building
could reach a road straight through its wall.

This module gives every access leg the shortest *walkable* path to the network:

* **Barriers** on a level are obstacle and restricted zones (as before), walls
  drawn as ``wall`` zones (open polylines) and the outlines of ``building``
  zones. A building's inside is walkable; only its outline is a wall.
* **Door gaps.** A wall is open where a door, gate or exit node of the network
  lies on it (within ``access.door_gap_snap_m``), over the door's clear width
  (``Node.width_m``, else the default door width of the crowd model). A route
  segment drawn through a wall also opens it there, and a warning is given when
  no door node marks the opening.
* **Shortest path.** When the straight leg to a segment's nearest point is
  clear it is used (exactly as before). Otherwise the leg is the shortest path
  around the barriers (a visibility graph of barrier corners, kept just outside
  them), to the nearest reachable point of that segment.
* **Limit.** The walked length of a leg may not exceed the snap tolerance
  (``Settings.snap_tolerance_m``). A point with no leg within that walk is
  reported as having *no clear access*, never joined through a wall.

These are EVAQ's working rules for screening; they are not a claim of
compliance with any standard.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Optional

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import substring, unary_union
from shapely.prepared import prep
from shapely.strtree import STRtree

from ..models import DrawingModel, Settings

DOOR_TYPES = ("door", "gate", "exit")
NUDGE_M = 0.01  # graph corners sit this far outside a barrier
SHRINK_M = 0.001  # a leg may graze a barrier by this much (numerical tolerance)


@dataclass
class LevelBarriers:
    blk: object = None  # union of barrier polygons (page units) or None
    blk_test: object = None  # prepared, slightly shrunk union for visibility tests
    corners: list = field(default_factory=list)
    tree: Optional[STRtree] = None
    walls: int = 0
    door_gaps: int = 0

    def visible(self, a, b) -> bool:
        if self.blk_test is None:
            return True
        if math.dist(a, b) < 1e-12:
            return True
        return not self.blk_test.intersects(LineString([a, b]))

    def inside(self, p) -> bool:
        """True when the point lies inside a barrier (not merely on its edge)."""
        return self.blk_test is not None and self.blk_test.contains(Point(p))


@dataclass
class Barriers:
    levels: dict[str, LevelBarriers]
    warnings: list[str]
    wall_count: int = 0
    door_gaps: int = 0
    undoored_crossings: int = 0

    def get(self, level: str) -> LevelBarriers:
        return self.levels.get(level) or LevelBarriers()


def _use(z, settings: Settings) -> bool:
    if z.status == "rejected":
        return False
    if z.status == "proposed" and not settings.include_proposed:
        return False
    return True


def build_barriers(model: DrawingModel, mpu: float, settings: Settings,
                   closed_nodes: frozenset = frozenset()) -> Barriers:
    """Barrier geometry per level: obstacles, restricted zones, walls and building outlines with door gaps."""
    acs = settings.access
    warnings: list[str] = []
    polys: dict[str, list] = {}
    for z in model.zones:
        if z.kind in ("obstacle", "restricted") and len(z.points) >= 3 and _use(z, settings):
            try:
                polys.setdefault(z.level, []).append(Polygon(z.points).buffer(0))
            except Exception:
                continue

    walls = [z for z in model.zones if z.kind in ("wall", "building") and _use(z, settings)]
    door_w_default = settings.congestion.default_width_door_m
    half_t = max(acs.wall_thickness_m, 0.0) / 2.0 / mpu
    gap_snap = acs.door_gap_snap_m / mpu
    nodes = {n.id: n for n in model.nodes}
    doors = [n for n in model.nodes if n.type in DOOR_TYPES and n.status != "rejected" and n.id not in closed_nodes
             and (n.status == "confirmed" or settings.include_proposed)]
    route_lines = []
    for e in model.edges:
        if e.status == "rejected" or (e.status == "proposed" and not settings.include_proposed):
            continue
        if e.a not in nodes or e.b not in nodes or nodes[e.a].level != nodes[e.b].level:
            continue
        a, b = nodes[e.a], nodes[e.b]
        pts = [(a.x, a.y)] + [tuple(p) for p in e.points] + [(b.x, b.y)]
        if len(pts) >= 2:
            route_lines.append((e, a.level, LineString(pts)))

    n_walls = n_gaps = n_undoored = 0
    for z in walls:
        if z.kind == "wall" and len(z.points) < 2 or z.kind == "building" and len(z.points) < 3:
            continue
        pts = [tuple(p) for p in z.points]
        if z.kind == "building":
            pts = pts + [pts[0]]
        line = LineString(pts)
        if line.length <= 0:
            continue
        n_walls += 1
        gaps = []  # (s along line, half width units)
        for n in doors:
            if n.level != z.level:
                continue
            d = line.distance(Point(n.x, n.y))
            if d <= gap_snap:
                w = (n.width_m or door_w_default) / mpu
                gaps.append((line.project(Point(n.x, n.y)), w / 2.0, n.id))
        for e, lvl, rl in route_lines:
            if lvl != z.level:
                continue
            inter = rl.intersection(line)
            if inter.is_empty:
                continue
            pts_x = [inter] if inter.geom_type == "Point" else [g for g in getattr(inter, "geoms", []) if g.geom_type == "Point"]
            for q in pts_x:
                s = line.project(q)
                if any(abs(s - g[0]) <= g[1] + gap_snap for g in gaps):
                    continue
                w = (e.width_m or door_w_default) / mpu
                gaps.append((s, w / 2.0, None))
                n_undoored += 1
                warnings.append(
                    f"Segment {e.id} passes through the {'outline of building' if z.kind == 'building' else 'wall'} "
                    f"'{z.label or z.id}' where no door is marked – treated as an opening; mark a door node there or "
                    "check the segment")
        n_gaps += len(gaps)
        pieces = _cut(line, gaps, closed=z.kind == "building")
        for pc in pieces:
            if pc.length <= 0:
                continue
            polys.setdefault(z.level, []).append(pc.buffer(max(half_t, SHRINK_M * 5 / mpu), cap_style=2, join_style=2))

    levels: dict[str, LevelBarriers] = {}
    nudge = NUDGE_M / mpu
    shrink = SHRINK_M / mpu
    for lvl, lst in polys.items():
        lst = [p for p in lst if not p.is_empty]
        if not lst:
            continue
        blk = unary_union(lst)
        test = blk.buffer(-shrink, join_style=2)
        grown = blk.buffer(nudge, join_style=2, mitre_limit=3.0)
        corners = []
        for g in getattr(grown, "geoms", [grown]):
            if g.geom_type != "Polygon":
                continue
            for ring in [g.exterior] + list(g.interiors):
                corners += [tuple(c) for c in list(ring.coords)[:-1]]
        lb = LevelBarriers(blk=blk, blk_test=prep(test) if not test.is_empty else None, corners=corners,
                           tree=STRtree([Point(c) for c in corners]) if corners else None)
        levels[lvl] = lb
    return Barriers(levels, warnings, n_walls, n_gaps, n_undoored)


def _cut(line: LineString, gaps: list, closed: bool) -> list:
    """Wall pieces left after removing the door gaps (s ± half width) from a wall line."""
    L = line.length
    iv = []
    for s, h, _nid in gaps:
        a, b = s - h, s + h
        if closed:
            if a < 0:
                iv += [(0.0, b), (L + a, L)]
                continue
            if b > L:
                iv += [(a, L), (0.0, b - L)]
                continue
        iv.append((max(0.0, a), min(L, b)))
    iv.sort()
    merged = []
    for a, b in iv:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    out, s0 = [], 0.0
    for a, b in merged:
        if a > s0:
            out.append(substring(line, s0, a))
        s0 = max(s0, b)
    if s0 < L:
        out.append(substring(line, s0, L))
    return [p for p in out if p.geom_type == "LineString"]


def access_legs(P: tuple, arcs: dict, lb: LevelBarriers, max_len: float) -> dict:
    """Shortest walkable leg from ``P`` to each arc (page units).

    ``arcs`` maps a key to a LineString. Returns ``key -> (walked length, path points, s on arc)``
    for every arc reachable within ``max_len``. Without barriers in the way the leg is the
    straight line to the arc's nearest point, exactly as before.
    """
    Pp = Point(P)
    out: dict = {}
    blocked = []
    for key, ls in arcs.items():
        d = ls.distance(Pp)
        if d > max_len + 1e-9:
            continue
        s = ls.project(Pp)
        q = ls.interpolate(s)
        if d <= 1e-9 or lb.visible(P, (q.x, q.y)):
            out[key] = (d, [P, (q.x, q.y)], s)
        else:
            blocked.append((key, ls, d))
    if not blocked or lb.tree is None:
        return out
    # local visibility graph: barrier corners within reach
    idx = lb.tree.query(Pp.buffer(max_len))
    corners = [lb.corners[i] for i in idx if math.dist(P, lb.corners[i]) <= max_len]
    verts = [P] + corners
    dist = {0: 0.0}
    prev = {0: None}
    heap = [(0.0, 0)]
    done = set()
    while heap:
        du, u = heapq.heappop(heap)
        if u in done:
            continue
        done.add(u)
        for v in range(1, len(verts)):
            if v in done:
                continue
            nd = du + math.dist(verts[u], verts[v])
            if nd > max_len + 1e-9 or nd >= dist.get(v, math.inf) - 1e-12:
                continue
            if lb.visible(verts[u], verts[v]):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(heap, (nd, v))
    settled = [v for v in done if v != 0]
    for key, ls, d0 in blocked:
        best = None
        for v in settled:
            V = verts[v]
            dv = dist[v]
            cands = [ls.project(Point(V))]
            cands += [ls.project(Point(c)) for c in list(ls.coords)]
            for s in cands:
                q = ls.interpolate(s)
                tot = dv + math.dist(V, (q.x, q.y))
                if tot > max_len + 1e-9 or (best is not None and tot >= best[0] - 1e-12):
                    continue
                if lb.visible(V, (q.x, q.y)):
                    best = (tot, v, s, (q.x, q.y))
        if best is None:
            continue
        tot, v, s, q = best
        path = [q]
        while v is not None:
            path.append(verts[v])
            v = prev[v]
        path.reverse()
        out[key] = (tot, path, s)
    return out


def path_length(path) -> float:
    return sum(math.dist(a, b) for a, b in zip(path, path[1:]))
