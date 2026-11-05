"""Builds the weighted, directed navigation graph from a drawing model.

Rules enforced here (and reported, never silently patched):

* Only *confirmed* segments are used unless ``include_proposed`` is set; in that
  case any route that uses proposed geometry is marked provisional.
* Rejected and closed segments are never used.
* A segment that joins two different levels must be a stair, ladder or ramp –
  otherwise it is excluded (no invented floor connections).
* Starting locations and destinations connect to the network only by a short
  straight access leg on the same level, within the snap tolerance, that does
  not cross an obstacle or restricted zone.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import networkx as nx
from shapely.geometry import LineString, Point, Polygon
from shapely.prepared import prep

from ..models import VERTICAL_KINDS, DrawingModel, Settings

SINK = "__SINK__"


@dataclass
class Overrides:
    closed_edges: set[str] = field(default_factory=set)
    closed_nodes: set[str] = field(default_factory=set)
    unavailable_destinations: set[str] = field(default_factory=set)


@dataclass
class Attachment:
    point_id: str
    kind: str  # "location" | "destination"
    graph_node: Optional[str]
    edge_id: Optional[str] = None
    distance_m: float = 0.0
    projection: Optional[tuple[float, float]] = None
    problem: Optional[str] = None
    outside_walkable: bool = False


@dataclass
class Network:
    G: nx.DiGraph
    mpu: float
    pos: dict[str, tuple[float, float]]
    level_of: dict[str, str]
    attachments: dict[str, Attachment]
    warnings: list[str]
    excluded_edges: dict[str, str]
    used_edges: set[str]
    proposed_edges: set[str]


def _polyline(model_nodes, e) -> list[tuple[float, float]]:
    a, b = model_nodes[e.a], model_nodes[e.b]
    return [(a.x, a.y)] + [(p[0], p[1]) for p in e.points] + [(b.x, b.y)]


def _poly_len(pts) -> float:
    return sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def _cut_polyline(pts, s0: float, s1: float) -> list[tuple[float, float]]:
    """Sub-polyline between arc-length positions s0 < s1 (page units)."""
    out = []
    acc = 0.0
    for i in range(len(pts) - 1):
        p, q = pts[i], pts[i + 1]
        L = math.dist(p, q)
        if L == 0:
            continue
        a0, a1 = acc, acc + L
        if a1 >= s0 and a0 <= s1:
            t0 = max(0.0, (s0 - a0) / L)
            t1 = min(1.0, (s1 - a0) / L)
            pa = (p[0] + (q[0] - p[0]) * t0, p[1] + (q[1] - p[1]) * t0)
            pb = (p[0] + (q[0] - p[0]) * t1, p[1] + (q[1] - p[1]) * t1)
            if not out:
                out.append(pa)
            out.append(pb)
        acc = a1
    if not out:
        out = [pts[0], pts[-1]]
    if len(out) == 1:
        out.append(out[0])
    return out


def build_network(model: DrawingModel, mpu: float, settings: Settings, overrides: Optional[Overrides] = None) -> Network:
    ov = overrides or Overrides()
    warnings: list[str] = []
    excluded: dict[str, str] = {}
    nodes = {n.id: n for n in model.nodes}
    elev = {l.id: l.elevation_m for l in model.levels}
    G = nx.DiGraph()
    pos: dict[str, tuple[float, float]] = {}
    level_of: dict[str, str] = {}

    for n in model.nodes:
        if n.status == "rejected":
            continue
        if n.id in ov.closed_nodes:
            continue
        if n.status == "proposed" and not settings.include_proposed:
            continue
        pos[n.id] = (n.x, n.y)
        level_of[n.id] = n.level
        G.add_node(n.id, kind="node", type=n.type, provisional=n.status != "confirmed")
        if n.level not in elev:
            warnings.append(f"Node {n.id} references undefined level '{n.level}' – elevation 0 m assumed")

    # Obstacle / restricted geometry for access-leg validation
    blocking: dict[str, list] = {}
    walkable: dict[str, list] = {}
    for z in model.zones:
        if len(z.points) < 3:
            continue
        try:
            poly = Polygon(z.points).buffer(0)
        except Exception:
            continue
        if z.kind in ("obstacle", "restricted"):
            blocking.setdefault(z.level, []).append((z, prep(poly), poly))
        elif z.kind == "walkable_confirmed" or (z.kind == "walkable_proposed" and settings.include_proposed):
            walkable.setdefault(z.level, []).append(prep(poly))

    eligible = []
    proposed_edges: set[str] = set()
    for e in model.edges:
        if e.status == "rejected":
            excluded[e.id] = "rejected"
            continue
        if e.closed or e.id in ov.closed_edges:
            excluded[e.id] = "closed"
            continue
        if e.status == "proposed" and not settings.include_proposed:
            excluded[e.id] = "unverified (proposed)"
            continue
        if e.a not in nodes or e.b not in nodes:
            excluded[e.id] = "missing end node"
            warnings.append(f"Segment {e.id} references a missing node – excluded")
            continue
        if e.a not in pos or e.b not in pos:
            excluded[e.id] = "end node closed/unverified/rejected"
            continue
        la, lb = nodes[e.a].level, nodes[e.b].level
        if la != lb and e.kind not in VERTICAL_KINDS:
            excluded[e.id] = "joins different levels but is not a stair/ladder/ramp"
            warnings.append(
                f"Segment {e.id} ({e.kind}) joins levels {la}→{lb}; only stairs, ladders and ramps may connect levels – excluded"
            )
            continue
        if e.status == "proposed":
            proposed_edges.add(e.id)
        eligible.append(e)

    # --- attachment of locations and destinations ------------------------
    attachments: dict[str, Attachment] = {}
    splits: dict[str, list[tuple[float, str]]] = {}  # edge id -> [(s_units, vnode)]
    edge_lines = {}
    for e in eligible:
        pts = _polyline(nodes, e)
        edge_lines[e.id] = (LineString(pts), pts, nodes[e.a].level if nodes[e.a].level == nodes[e.b].level else None)

    snap_units = settings.snap_tolerance_m / mpu

    def attach(pid: str, x: float, y: float, level: str, kind: str):
        P = Point(x, y)
        for _z, pz, _poly in blocking.get(level, []):
            if pz.contains(P):
                attachments[pid] = Attachment(pid, kind, None, problem=f"inside {_z.kind} zone '{_z.label or _z.id}'")
                return
        outside = bool(walkable.get(level)) and not any(w.contains(P) for w in walkable[level])
        cands = []
        for eid, (ls, pts, lvl) in edge_lines.items():
            if lvl != level:
                continue
            d = ls.distance(P)
            if d <= snap_units:
                cands.append((d, eid))
        cands.sort()
        for d, eid in cands[:8]:
            ls, pts, _ = edge_lines[eid]
            s = ls.project(P)
            proj = ls.interpolate(s)
            leg = LineString([(x, y), (proj.x, proj.y)]) if d > 1e-9 else None
            if leg is not None and any(pz.intersects(leg) and not poly.touches(leg) for _z, pz, poly in blocking.get(level, [])):
                continue
            vnode = f"{kind[:3]}:{pid}@{eid}"
            splits.setdefault(eid, []).append((s, vnode))
            attachments[pid] = Attachment(
                pid, kind, vnode, edge_id=eid, distance_m=d * mpu, projection=(proj.x, proj.y), outside_walkable=outside
            )
            return
        if cands:
            problem = "access to nearest route segment blocked by obstacle/restricted zone"
        else:
            problem = f"no verified route segment within {settings.snap_tolerance_m:g} m on level {level}"
        attachments[pid] = Attachment(pid, kind, None, problem=problem, outside_walkable=outside)

    for loc in model.locations:
        attach(loc.id, loc.x, loc.y, loc.level, "location")
    for dst in model.destinations:
        attach(dst.id, dst.x, dst.y, dst.level, "destination")

    # --- arcs -------------------------------------------------------------
    d_delays = settings.delays

    def head_delay(nid: str) -> tuple[float, str]:
        n = nodes.get(nid)
        if not n:
            return 0.0, ""
        t = n.delay_s or 0.0
        reason = []
        if n.type in ("door", "gate") and d_delays.door_opening_s:
            t += d_delays.door_opening_s
            reason.append(f"{n.type} opening {d_delays.door_opening_s:g} s")
        if n.delay_s:
            reason.append(f"{n.type} delay {n.delay_s:g} s")
        return t, " + ".join(reason)

    used: set[str] = set()
    for e in eligible:
        ls, pts, _ = edge_lines[e.id]
        total_units = _poly_len(pts)
        if total_units <= 0:
            excluded[e.id] = "zero length"
            continue
        used.add(e.id)
        la, lb = nodes[e.a].level, nodes[e.b].level
        rise_total = e.rise_m if e.rise_m is not None else elev.get(lb, 0.0) - elev.get(la, 0.0)
        stops = [(0.0, e.a)] + sorted(splits.get(e.id, [])) + [(total_units, e.b)]
        # collapse stops at identical positions into virtual nodes that link to the real node
        for i in range(len(stops) - 1):
            (s0, u), (s1, v) = stops[i], stops[i + 1]
            for vn, s in ((u, s0), (v, s1)):
                if vn not in G:
                    p = ls.interpolate(s)
                    pos[vn] = (p.x, p.y)
                    level_of[vn] = la if la == lb else (la if s < total_units / 2 else lb)
                    G.add_node(vn, kind="virtual")
            frac = (s1 - s0) / total_units
            geom = _cut_polyline(pts, s0, s1) if s1 > s0 else [pos[u], pos[v]]
            base = dict(
                edge_id=e.id,
                kind=e.kind,
                plan_len_m=(s1 - s0) * mpu,
                length_override_m=(e.length_override_m * frac) if e.length_override_m else None,
                width_m=e.width_m,
                speed_factor=e.speed_factor,
                provisional=e.status != "confirmed",
                label=e.label,
            )
            fwd = dict(base, rise_m=rise_total * frac, geom=geom, delay_s=e.delay_s * frac)
            hd, hr = head_delay(v)
            fwd.update(head_delay_s=hd, head_delay_reason=hr, head=v)
            _add_arc(G, u, v, fwd)
            if not (e.directed and settings.respect_direction):
                bwd = dict(base, rise_m=-rise_total * frac, geom=list(reversed(geom)), delay_s=e.delay_s * frac)
                hd, hr = head_delay(u)
                bwd.update(head_delay_s=hd, head_delay_reason=hr, head=u)
                _add_arc(G, v, u, bwd)

    # positions of midpoint nodes created for parallel arcs
    for n in G.nodes:
        if n not in pos:
            for u, _v, d in G.in_edges(n, data=True):
                pos[n] = tuple(d["geom"][-1])
                level_of[n] = level_of.get(u, "L0")
                break

    # access legs
    locs ={l.id: l for l in model.locations}
    dsts = {d.id: d for d in model.destinations}
    for pid, att in attachments.items():
        if att.graph_node is None:
            continue
        src = locs.get(pid) or dsts.get(pid)
        node_id = f"{att.kind}:{pid}"
        pos[node_id] = (src.x, src.y)
        level_of[node_id] = src.level
        G.add_node(node_id, kind=att.kind, ref=pid)
        leg = dict(
            edge_id=f"access:{pid}",
            kind="walkway",
            plan_len_m=att.distance_m,
            length_override_m=None,
            width_m=None,
            speed_factor=1.0,
            provisional=att.outside_walkable,
            label="Access leg",
            rise_m=0.0,
            delay_s=0.0,
            head_delay_s=0.0,
            head_delay_reason="",
            connector=True,
        )
        if att.kind == "location":
            leg["geom"] = [(src.x, src.y), pos[att.graph_node]]
            leg["head"] = att.graph_node
            _add_arc(G, node_id, att.graph_node, leg)
        else:
            leg["geom"] = [pos[att.graph_node], (src.x, src.y)]
            leg["head"] = node_id
            _add_arc(G, att.graph_node, node_id, leg)
        if att.outside_walkable:
            warnings.append(f"{att.kind.title()} {pid} lies outside the verified walkable area – results provisional")

    for pid, att in attachments.items():
        if att.problem:
            warnings.append(f"{att.kind.title()} {pid}: {att.problem}")

    return Network(G, mpu, pos, level_of, attachments, warnings, excluded, used, proposed_edges)


def _add_arc(G: nx.DiGraph, u: str, v: str, data: dict) -> None:
    """Add arc; if a parallel arc exists, keep both by routing the new one via a midpoint."""
    if u == v:
        return
    if G.has_edge(u, v):
        mid = f"{u}~{v}~{data['edge_id']}"
        geom = data["geom"]
        m = geom[len(geom) // 2] if len(geom) > 2 else ((geom[0][0] + geom[-1][0]) / 2, (geom[0][1] + geom[-1][1]) / 2)
        G.add_node(mid, kind="virtual")
        half = {
            k: (v_ / 2 if k in ("plan_len_m", "rise_m", "delay_s") and v_ is not None else v_)
            for k, v_ in data.items()
        }
        if data.get("length_override_m"):
            half["length_override_m"] = data["length_override_m"] / 2
        a = dict(half, geom=[geom[0], m], head_delay_s=0.0, head_delay_reason="", head=mid)
        b = dict(half, geom=[m, geom[-1]])
        G.add_edge(u, mid, **a)
        G.add_edge(mid, v, **b)
        return
    G.add_edge(u, v, **data)
