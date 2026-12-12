"""Builds the weighted, directed navigation graph from a drawing model.

Rules enforced here (and reported, never silently patched):

* Only *confirmed* segments are used unless ``include_proposed`` is set; in that
  case any route that uses proposed geometry is marked provisional.
* Rejected and closed segments are never used.
* A segment that joins two different levels must be a stair, ladder or ramp –
  otherwise it is excluded (no invented floor connections).
* Starting locations and destinations connect to the network only by an
  access leg on the same level whose walked length is within the snap
  tolerance. The leg is straight when nothing is in the way; otherwise it walks
  around obstacles, restricted zones, walls and building outlines (through
  door gaps only) – see ``engine.access``. It never crosses a barrier.
* Every route segment (not only access legs) is checked against obstacle and
  restricted zones on its level; a segment passing through one is excluded
  unless the engineer has confirmed it (``Edge.allow_zone_crossing``).
* Possible drawing gaps are reported: segment ends that stop within the snap
  tolerance of another segment without being connected to it, and starting
  locations or destinations that could attach to more than one segment (the alternative
  connections are kept so routing can compare them – see
  ``routing.connection_check``).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import networkx as nx
from shapely.geometry import LineString, Point, Polygon
from shapely.prepared import prep

from ..models import VERTICAL_KINDS, DrawingModel, Settings
from .access import access_legs, build_barriers, path_length

SINK = "__SINK__"
ON_SEGMENT_M = 0.05  # a destination this close to a segment is drawn on it (no connection comparison)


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
    confirmed: bool = False  # engineer-confirmed connection (attach_edge)
    # other segments within the snap tolerance: (alt graph node, edge id, distance m)
    alternatives: list[tuple[str, str, float]] = field(default_factory=list)
    # walked access path (page units) from the point to the segment; straight unless a barrier is in the way
    path: Optional[list] = None
    straight_m: float = 0.0  # straight-line distance to the chosen connection point
    alt_paths: list = field(default_factory=list)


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
    diagnostics: dict = field(default_factory=dict)
    barriers: object = None  # engine.access.Barriers used for access legs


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
    unconfirmed_obstacles = 0
    for z in model.zones:
        if len(z.points) < 3 or z.status == "rejected":
            continue
        if z.status == "proposed" and z.kind in ("obstacle", "restricted") and not settings.include_proposed:
            unconfirmed_obstacles += 1  # read from the drawing, not yet confirmed: not used for verified results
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
        if la == lb and not e.allow_zone_crossing and blocking.get(la):
            seg = LineString(_polyline(nodes, e))
            hit = None
            for z, _pz, poly in blocking[la]:
                inner = poly.buffer(-0.01 / mpu) if poly.area > 0 else poly
                if inner.is_empty:
                    continue
                inside_m = seg.intersection(inner).length * mpu
                if inside_m > settings.zone_crossing_tolerance_m:
                    hit = (z, inside_m)
                    break
            if hit:
                z, inside_m = hit
                excluded[e.id] = f"passes through {z.kind} zone '{z.label or z.id}' ({inside_m:.1f} m inside)"
                warnings.append(
                    f"Segment {e.id} passes through {z.kind} zone '{z.label or z.id}' for {inside_m:.1f} m – excluded "
                    "(confirm the segment as allowed to cross the zone if it is a real walkway, e.g. a bridge)"
                )
                continue
        if e.kind == "ladder" and settings.vertical.ladder_use == "not_allowed":
            excluded[e.id] = "ladder use not allowed (project setting)"
            continue
        if e.kind in VERTICAL_KINDS:
            _check_rise(e, la, lb, elev, settings, warnings)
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
    eid_edge = {e.id: e for e in eligible}
    barriers = build_barriers(model, mpu, settings, frozenset(ov.closed_nodes))
    warnings.extend(barriers.warnings)

    def attach(pid: str, x: float, y: float, level: str, kind: str, attach_edge: Optional[str] = None):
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
            if attach_edge and eid != attach_edge:
                continue
            d = ls.distance(P)
            if d <= snap_units:
                cands.append((d, eid))
        cands.sort()
        # walked access legs (straight when clear, around walls / obstacles otherwise)
        legs = access_legs((x, y), {eid: edge_lines[eid][0] for _d, eid in cands[:8]}, barriers.get(level), snap_units)
        valid = []  # reachable candidates: (walked, eid, s, proj, path, straight)
        for d, eid in cands[:8]:
            if eid not in legs:
                continue
            walked, path, s = legs[eid]
            valid.append((walked, eid, s, Point(path[-1]), path, d))
        valid.sort(key=lambda t: (t[0], t[5]))
        if valid:
            d, eid, s, proj, path, straight = valid[0]
            vnode = f"{kind[:3]}:{pid}@{eid}"
            splits.setdefault(eid, []).append((s, vnode))
            att = Attachment(
                pid, kind, vnode, edge_id=eid, distance_m=d * mpu, projection=(proj.x, proj.y), outside_walkable=outside,
                confirmed=bool(attach_edge), path=[tuple(p) for p in path], straight_m=straight * mpu,
            )
            # Keep the other candidate connections (one per segment) so the route via each can be compared
            # (starting locations and destinations alike).
            # A destination drawn on a segment (access leg <= ON_SEGMENT_M) is joined to it by the drawing
            # itself – typically the end of the walkway that leads to it – so it is not compared.
            if not attach_edge and settings.connection_check and not (kind == "destination" and d * mpu <= ON_SEGMENT_M):
                chosen_ends = {(nodes[x].x, nodes[x].y) for x in (eid_edge[eid].a, eid_edge[eid].b)}
                for k, (d2, eid2, s2, p2, path2, _st2) in enumerate(valid[1:], 1):
                    if eid2 == eid:
                        continue
                    # nearest point of the other segment is a shared end of the chosen segment: same walkway
                    if any(math.dist((p2.x, p2.y), q) * mpu < 0.01 for q in chosen_ends) and (
                        {eid_edge[eid2].a, eid_edge[eid2].b} & {eid_edge[eid].a, eid_edge[eid].b}
                    ):
                        continue
                    alt_v = f"{'lal' if kind == 'location' else 'dal'}:{pid}#{k}@{eid2}"
                    splits.setdefault(eid2, []).append((s2, alt_v))
                    att.alternatives.append((alt_v, eid2, d2 * mpu))
                    att.alt_paths.append([tuple(p) for p in path2])
            attachments[pid] = att
            return
        if attach_edge and attach_edge not in edge_lines:
            problem = f"confirmed connection segment '{attach_edge}' is not a usable route segment"
        elif attach_edge and not cands:
            problem = f"confirmed connection segment '{attach_edge}' is more than {settings.snap_tolerance_m:g} m away"
        elif cands:
            problem = (f"no clear access: every way to the route segments within {settings.snap_tolerance_m:g} m is "
                       "blocked by an obstacle, restricted zone or wall (or the walk around it is longer than "
                       f"{settings.snap_tolerance_m:g} m)")
        else:
            problem = f"no verified route segment within {settings.snap_tolerance_m:g} m on level {level}"
        attachments[pid] = Attachment(pid, kind, None, problem=problem, outside_walkable=outside)

    for loc in model.locations:
        if loc.status != "confirmed":
            continue  # suggested start point: not used until the engineer confirms it
        attach(loc.id, loc.x, loc.y, loc.level, "location", loc.attach_edge)
    for dst in model.destinations:
        if dst.status != "confirmed":
            continue
        attach(dst.id, dst.x, dst.y, dst.level, "destination", dst.attach_edge)
    if unconfirmed_obstacles:
        warnings.append(f"{unconfirmed_obstacles} obstacle/restricted outline(s) read from the drawing are not confirmed "
                        "and were not used – confirm them on the drawing check screen")
    n_sugg = sum(1 for p in list(model.locations) + list(model.destinations) if p.status == "proposed")
    if n_sugg:
        warnings.append(f"{n_sugg} suggested start/muster point(s) are not confirmed and were not used")

    diagnostics = _gap_diagnostics(model, nodes, eligible, edge_lines, mpu, settings, snap_units)
    for g in diagnostics["possible_gaps"][:20]:
        warnings.append(
            f"Possible drawing gap: segment end at node {g['node_id']} stops {g['gap_m']:.1f} m from segment "
            f"{g['near_edge_id']} without connecting to it – check the route network"
        )
    if len(diagnostics["possible_gaps"]) > 20:
        warnings.append(f"… {len(diagnostics['possible_gaps']) - 20} further possible drawing gaps not listed")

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
        seg_delay = e.delay_s
        allow_fwd = allow_bwd = True
        if e.kind == "ladder":
            seg_delay += settings.vertical.ladder_transfer_s
            if settings.vertical.ladder_direction == "down_only":
                if rise_total > 0:
                    allow_fwd = False  # a→b climbs
                elif rise_total < 0:
                    allow_bwd = False
                else:
                    warnings.append(f"Ladder {e.id} has no rise – the down-only ladder rule cannot be applied to it")
        # attachment positions are clamped into the segment: a projection a hair beyond an end (float
        # round-off) would otherwise give a slightly negative piece length and break the shortest-path search
        stops = [(0.0, e.a)] + sorted((min(max(s_, 0.0), total_units), v_) for s_, v_ in splits.get(e.id, [])) + [(total_units, e.b)]
        # collapse stops at identical positions into virtual nodes that link to the real node
        for i in range(len(stops) - 1):
            (s0, u), (s1, v) = stops[i], stops[i + 1]
            for vn, s in ((u, s0), (v, s1)):
                if vn not in G:
                    p = ls.interpolate(s)
                    pos[vn] = (p.x, p.y)
                    level_of[vn] = la if la == lb else (la if s < total_units / 2 else lb)
                    G.add_node(vn, kind="virtual")
            frac = max(0.0, s1 - s0) / total_units
            geom = _cut_polyline(pts, s0, s1) if s1 > s0 else [pos[u], pos[v]]
            base = dict(
                edge_id=e.id,
                kind=e.kind,
                plan_len_m=max(0.0, s1 - s0) * mpu,
                length_override_m=(e.length_override_m * frac) if e.length_override_m else None,
                width_m=e.width_m,
                speed_factor=e.speed_factor,
                provisional=e.status != "confirmed",
                label=e.label,
            )
            fwd = dict(base, rise_m=rise_total * frac, geom=geom, delay_s=seg_delay * frac)
            hd, hr = head_delay(v)
            fwd.update(head_delay_s=hd, head_delay_reason=hr, head=v)
            if allow_fwd:
                _add_arc(G, u, v, fwd)
            else:
                G.add_node(u, **({} if u in G else {"kind": "virtual"}))
                G.add_node(v, **({} if v in G else {"kind": "virtual"}))
            if allow_bwd and not (e.directed and settings.respect_direction):
                bwd = dict(base, rise_m=-rise_total * frac, geom=list(reversed(geom)), delay_s=seg_delay * frac)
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
        path = list(att.path) if att.path and len(att.path) > 2 else None
        if path is not None:
            leg["detour"] = True  # the leg walks around a wall or obstacle
            leg["label"] = "Access leg (around wall/obstacle)"
        if att.kind == "location":
            leg["geom"] = (path[:-1] + [pos[att.graph_node]]) if path else [(src.x, src.y), pos[att.graph_node]]
            leg["head"] = att.graph_node
            _add_arc(G, node_id, att.graph_node, leg)
            for k, (alt_v, eid2, dist_m) in enumerate(att.alternatives, 1):
                alt_node = f"location_alt:{pid}#{k}"
                pos[alt_node] = (src.x, src.y)
                level_of[alt_node] = src.level
                G.add_node(alt_node, kind="location_alt", ref=pid)
                ap = att.alt_paths[k - 1] if k - 1 < len(att.alt_paths) else None
                geom = (list(ap[:-1]) + [pos[alt_v]]) if ap and len(ap) > 2 else [(src.x, src.y), pos[alt_v]]
                _add_arc(G, alt_node, alt_v, dict(leg, edge_id=f"access_alt:{pid}#{k}", plan_len_m=dist_m,
                                                  geom=geom, head=alt_v))
        else:
            leg["geom"] = ([pos[att.graph_node]] + list(reversed(path))[1:]) if path else [pos[att.graph_node], (src.x, src.y)]
            leg["head"] = node_id
            _add_arc(G, att.graph_node, node_id, leg)
            # Alternative connections end in separate dead-end nodes: they are never routing targets,
            # only used by routing.connection_check to compare the route via each candidate segment.
            for k, (alt_v, eid2, dist_m) in enumerate(att.alternatives, 1):
                alt_node = f"destination_alt:{pid}#{k}"
                pos[alt_node] = (src.x, src.y)
                level_of[alt_node] = src.level
                G.add_node(alt_node, kind="destination_alt", ref=pid)
                ap = att.alt_paths[k - 1] if k - 1 < len(att.alt_paths) else None
                geom = ([pos[alt_v]] + list(reversed(ap))[1:]) if ap and len(ap) > 2 else [pos[alt_v], (src.x, src.y)]
                _add_arc(G, alt_v, alt_node, dict(leg, edge_id=f"access_alt:{pid}#{k}", plan_len_m=dist_m,
                                                  geom=geom, head=alt_node))
        if att.outside_walkable:
            warnings.append(f"{att.kind.title()} {pid} lies outside the verified walkable area – results provisional")

    for pid, att in attachments.items():
        if att.problem:
            warnings.append(f"{att.kind.title()} {pid}: {att.problem}")

    net = Network(G, mpu, pos, level_of, attachments, warnings, excluded, used, proposed_edges, diagnostics)
    net.barriers = barriers
    return net


def _check_rise(e, la: str, lb: str, elev: dict, settings, warnings: list[str]) -> None:
    """Warn when a stair/ladder/ramp has no rise, or a rise that does not match its levels."""
    lvl_rise = elev.get(lb, 0.0) - elev.get(la, 0.0)
    tol = settings.vertical.rise_tolerance_m
    if e.rise_m is not None and la != lb and abs(e.rise_m - lvl_rise) > tol:
        warnings.append(f"{e.kind.title()} {e.id}: entered rise {e.rise_m:g} m differs from the level elevations "
                        f"({la}→{lb}: {lvl_rise:g} m) – check the levels or the rise")
    rise = e.rise_m if e.rise_m is not None else lvl_rise
    if e.kind in ("stair", "ladder") and abs(rise) < 1e-6:
        warnings.append(f"{e.kind.title()} {e.id} has no rise (same level and no rise entered) – vertical time is "
                        "not counted; enter the rise or the levels")


def _gap_diagnostics(model, nodes, eligible, edge_lines, mpu, settings, snap_units) -> dict:
    """Report segment ends that stop close to another segment without joining it.

    A dangling segment end (connected to only one segment) lying within the snap
    tolerance of a segment it is not connected to is a typical drawing gap: the
    two were probably meant to join. Ends that serve a starting location or a
    destination are deliberate terminals and are not reported.
    """
    degree: dict[str, int] = {}
    incident: dict[str, set[str]] = {}
    adj: dict[str, set[str]] = {}
    for e in eligible:
        for n in (e.a, e.b):
            degree[n] = degree.get(n, 0) + 1
            incident.setdefault(n, set()).add(e.id)
        adj.setdefault(e.a, set()).add(e.b)
        adj.setdefault(e.b, set()).add(e.a)
    terminals = [(p.x, p.y, p.level) for p in list(model.locations) + list(model.destinations) if p.status == "confirmed"]
    term_tol = 0.5 / mpu
    gaps = []
    for nid, deg in degree.items():
        if deg != 1:
            continue
        n = nodes[nid]
        P = Point(n.x, n.y)
        if any(lv == n.level and math.dist((n.x, n.y), (tx, ty)) <= term_tol for tx, ty, lv in terminals):
            continue
        best = None
        for eid, (ls, _pts, lvl) in edge_lines.items():
            if lvl != n.level or eid in incident[nid]:
                continue
            d = ls.distance(P)
            if d <= snap_units and d > 1e-9 and (best is None or d < best[0]):
                best = (d, eid)
        if best:
            gaps.append(dict(node_id=nid, near_edge_id=best[1], gap_m=round(best[0] * mpu, 2)))
    # connected parts of the segment network
    seen: set[str] = set()
    parts = 0
    for start in adj:
        if start in seen:
            continue
        parts += 1
        stack = [start]
        while stack:
            u = stack.pop()
            if u in seen:
                continue
            seen.add(u)
            stack.extend(adj[u] - seen)
    return dict(possible_gaps=sorted(gaps, key=lambda g: g["gap_m"]), network_parts=parts)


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
