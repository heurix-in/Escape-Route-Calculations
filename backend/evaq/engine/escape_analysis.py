"""Phase 3 – professional escape route analysis.

Runs after the per-location routing of a calculation and adds:

* **Areas and the farthest credible occupied point.** For each occupied area
  outline, start points are sampled on the route network inside the area, at
  the outline's corners and on a grid of interior points (never inside an
  obstacle or restricted zone, and only within the snap tolerance of a route).
  The point with the longest escape time is routed in full and reported as the
  area's worst case.
* **Dead ends.** A dead end is a branch of the walkable network (direction of
  travel ignored) that has no destination on it and joins the rest of the
  network at one point only, so a person in it can leave in one direction
  only. Found by repeatedly removing segment ends that touch one segment and
  are not destinations. Its length runs from the tip to the joining point.
* **Common path of travel.** The distance along the chosen route, from the
  start, before two routes that share no junction and no segment (other than
  within ``independence_merge_m`` of a destination) become available.
* **Independent routes and single points of failure.** The number of such
  junction-independent routes from the start, and every junction, door, gate,
  stair landing or segment on the chosen route whose loss leaves no route at
  all. Routes that look different but share one of these are reported as
  sharing it.
* **Vertical travel.** Levels passed, ascent, descent, stairs and ladders used.
* **Acceptance criteria and pass/fail.** Criteria sets are user inputs (no
  regulatory values are built in). Each location and area gets a verdict with
  every check, its limit, the value, the margin and what drives it.

Definitions are EVAQ's own working definitions for screening; they are not a
claim of compliance with any standard.
"""
from __future__ import annotations

import math
from typing import Optional

import networkx as nx
from networkx.algorithms.connectivity import build_auxiliary_node_connectivity, local_node_connectivity
from networkx.algorithms.flow import build_residual_network
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from ..models import Area, CriteriaSet, Criteria, DrawingModel, Location, Settings
from .network import SINK, Network, Overrides, build_network
from .access import access_legs
from .timing import MOBILITY_LIMITED, arc_cost, pre_movement_delays, resolve_profile

SKIP_KINDS = {"location", "location_alt", "destination_alt"}
PROBE_PREFIX = "AREA:"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def arc_distance(d: dict) -> float:
    """Travel distance of an arc, independent of who walks it (for dead-end and common-path lengths)."""
    if d.get("length_override_m"):
        return float(d["length_override_m"])
    plan, rise = d.get("plan_len_m", 0.0), d.get("rise_m", 0.0) or 0.0
    if d.get("kind") in ("stair", "ramp"):
        return math.hypot(plan, rise)
    if d.get("kind") == "ladder":
        return max(abs(rise), plan)
    return plan


def _point_name(net: Network, model_nodes: dict, v: str) -> str:
    n = model_nodes.get(v)
    if n is not None:
        return f"{n.type.replace('_', ' ')} {n.id}" + (f" ({n.label})" if n.label else "")
    if v.startswith("destination:"):
        return f"destination {v.split(':', 1)[1]}"
    for _u, _v, d in net.G.in_edges(v, data=True):
        if d.get("edge_id") and not d.get("connector"):
            return f"a point on segment {d['edge_id']}"
    for _u, _v, d in net.G.out_edges(v, data=True):
        if d.get("edge_id") and not d.get("connector"):
            return f"a point on segment {d['edge_id']}"
    return v


def _blocking(model: DrawingModel, settings: Settings) -> dict[str, list]:
    out: dict[str, list] = {}
    for z in model.zones:
        if len(z.points) < 3 or z.status == "rejected" or z.kind not in ("obstacle", "restricted"):
            continue
        if z.status == "proposed" and not settings.include_proposed:
            continue
        try:
            out.setdefault(z.level, []).append(Polygon(z.points).buffer(0))
        except Exception:
            continue
    return out


def available_destinations(model: DrawingModel, net: Network, ov: Overrides, profile_id: str, category: str,
                           only: Optional[str] = None) -> list[str]:
    from .routing import destination_allowed

    out = []
    for d in model.destinations:
        if not d.available or d.id in ov.unavailable_destinations or d.status != "confirmed":
            continue
        if only and d.id != only:
            continue
        if not destination_allowed(d, profile_id, category):
            continue
        if f"destination:{d.id}" in net.G:
            out.append(d.id)
    return out


# ---------------------------------------------------------------------------
# dead ends (network property)
# ---------------------------------------------------------------------------


def find_dead_ends(net: Network, model: DrawingModel, ov: Overrides, settings: Optional[Settings] = None,
                   mpu: float = 1.0) -> dict:
    """Dead-end branches of the usable network (direction of travel ignored)."""
    U = nx.Graph()
    for u, v, d in net.G.edges(data=True):
        if net.G.nodes[u].get("kind") in SKIP_KINDS or net.G.nodes[v].get("kind") in SKIP_KINDS:
            continue
        L = arc_distance(d)
        if U.has_edge(u, v):
            U[u][v]["w"] = min(U[u][v]["w"], L)
        else:
            U.add_edge(u, v, w=L, edge_id=d.get("edge_id"), connector=bool(d.get("connector")))
    anchors = {f"destination:{d.id}" for d in model.destinations
               if d.available and d.id not in ov.unavailable_destinations} & set(U.nodes)
    # Walk in from every free end, through points that only continue the walkway (two connections),
    # and stop at the first branch point (three or more connections) or destination: from there a
    # person has a choice of direction, so the dead end ends there.
    deg = dict(U.degree())
    orig = dict(deg)
    pruned: set[str] = set()
    stack = [n for n, k in deg.items() if k <= 1 and n not in anchors]
    while stack:
        n = stack.pop()
        if n in pruned:
            continue
        pruned.add(n)
        for m in U.neighbors(n):
            if m in pruned:
                continue
            deg[m] -= 1
            if deg[m] <= 1 and orig[m] <= 2 and m not in anchors:
                stack.append(m)
    model_nodes = {n.id: n for n in model.nodes}
    raw = []
    isolated = []
    for comp in nx.connected_components(U.subgraph(pruned)):
        comp = set(comp)
        junctions = {m for n in comp for m in U.neighbors(n) if m not in comp}
        edge_ids = sorted({U[a][b]["edge_id"] for a in comp for b in U.neighbors(a)
                           if (b in comp or b in junctions) and not U[a][b]["connector"] and U[a][b]["edge_id"]})
        if not junctions:
            isolated.append(dict(segments=edge_ids))
            continue
        j = next(iter(junctions))
        if _near_destination(j, net, model, ov, settings, mpu, anchors):
            # the branch leads straight to a place of safety: a single route, not a dead end
            continue
        sub = U.subgraph(comp | {j})
        dist = nx.single_source_dijkstra_path_length(sub, j, weight="w")
        tip = max(sorted(comp), key=lambda n: dist.get(n, 0.0))
        if dist.get(tip, 0.0) < 0.05:
            continue
        raw.append((net.level_of.get(tip, "L0"), edge_ids, tip, j, comp, dist))
    raw.sort(key=lambda t: (t[0], t[1], t[2]))
    branches = []
    node_branch: dict[str, tuple[int, float]] = {}  # node -> (branch index, distance to junction)
    for idx, (level, edge_ids, tip, j, comp, dist) in enumerate(raw):
        for n in comp:
            node_branch[n] = (idx, dist.get(n, 0.0))
        tip_pos, j_pos = net.pos.get(tip), net.pos.get(j)
        branches.append(dict(
            id=f"DE-{idx + 1}",
            junction=_point_name(net, model_nodes, j),
            junction_node=j,
            tip=_point_name(net, model_nodes, tip),
            tip_node=tip,
            length_m=round(dist.get(tip, 0.0), 2),
            segments=edge_ids,
            level=level,
            tip_xy=list(tip_pos) if tip_pos else None,
            junction_xy=list(j_pos) if j_pos else None,
            ends_at_door=bool(model_nodes.get(tip) and model_nodes[tip].type in ("door", "gate")),
            occupied_by=[],
        ))
    isolated.sort(key=lambda d: d["segments"])
    return dict(branches=branches, node_branch=node_branch, isolated_parts=isolated)


def _near_destination(v: str, net: Network, model: DrawingModel, ov: Overrides, settings, mpu: float,
                      anchors: set[str]) -> bool:
    if v in anchors:
        return True
    p, lvl = net.pos.get(v), net.level_of.get(v)
    if p is None:
        return False
    tol = (settings.escape.independence_merge_m if settings else 5.0) / mpu
    for d in model.destinations:
        if not d.available or d.id in ov.unavailable_destinations or d.level != lvl:
            continue
        if math.dist(p, (d.x, d.y)) <= tol + 1e-9:
            return True
    return False


# ---------------------------------------------------------------------------
# independence, common path and single points of failure
# ---------------------------------------------------------------------------


class _IndepGraph:
    """Usable arcs for one person category, with destinations merged into one sink."""

    def __init__(self, net: Network, model: DrawingModel, settings: Settings, ov: Overrides, category: str,
                 only_destination: Optional[str], mpu: float):
        from .routing import _weight_fn

        profile = resolve_profile(category, settings)
        w = _weight_fn(net, profile, settings, category=category)
        H = nx.DiGraph()
        for u, v, d in net.G.edges(data=True):
            if net.G.nodes[u].get("kind") in SKIP_KINDS or net.G.nodes[v].get("kind") in SKIP_KINDS:
                continue
            if w(u, v, d) is None:
                continue
            H.add_edge(u, v, edge_id=d.get("edge_id"), dist=arc_distance(d))
        H.add_node(SINK)
        dests = available_destinations(model, net, ov, profile.id, category, only_destination)
        dpos = {d.id: (d.x, d.y, d.level) for d in model.destinations if d.id in dests}
        merge_units = settings.escape.independence_merge_m / mpu
        self.merged: set[str] = set()
        self.merged_to: dict[str, str] = {}
        for did in dests:
            dn = f"destination:{did}"
            if dn in H:
                H.add_edge(dn, SINK, edge_id="__sink__", dist=0.0)
                self.merged.add(dn)
                self.merged_to[dn] = did
        if merge_units > 0:
            for n in list(H.nodes):
                if n == SINK or n in self.merged:
                    continue
                p, lvl = net.pos.get(n), net.level_of.get(n)
                if p is None:
                    continue
                for did, (x, y, dl) in dpos.items():
                    if dl == lvl and math.dist(p, (x, y)) <= merge_units:
                        H.add_edge(n, SINK, edge_id="__sink__", dist=0.0)
                        self.merged.add(n)
                        self.merged_to[n] = did
                        break
        self.H = H
        self.dests = dests
        self.by_edge: dict[str, list[tuple[str, str]]] = {}
        for u, v, d in H.edges(data=True):
            self.by_edge.setdefault(d["edge_id"], []).append((u, v))
        self._aux = None

    def _aux_res(self):
        if self._aux is None:
            A = build_auxiliary_node_connectivity(self.H)
            self._aux = (A, build_residual_network(A, "capacity"))
        return self._aux

    def node_connectivity(self, v: str, cutoff: int) -> int:
        if v not in self.H or not self.dests:
            return 0
        if v in self.merged:
            return cutoff
        if self.H.out_degree(v) < 2:
            return 1 if nx.has_path(self.H, v, SINK) else 0
        A, R = self._aux_res()
        try:
            return int(local_node_connectivity(self.H, v, SINK, auxiliary=A, residual=R, cutoff=cutoff))
        except (nx.NetworkXError, nx.NetworkXUnbounded):
            return 0

    def reaches_without(self, src: str, nodes: set[str] = frozenset(), edge_id: Optional[str] = None) -> bool:
        arcs = self.by_edge.get(edge_id, []) if edge_id else []
        V = nx.restricted_view(self.H, list(nodes), arcs)
        return src in V and nx.has_path(V, src, SINK)


def route_escape_metrics(net: Network, model: DrawingModel, settings: Settings, ov: Overrides, res: dict,
                         dead: dict, ig: _IndepGraph) -> dict:
    """Common path, independence, single points of failure, dead-end position and vertical travel of one route."""
    model_nodes = {n.id: n for n in model.nodes}
    model_edges = {e.id: e for e in model.edges}
    path = res.get("node_path") or []
    out: dict = dict(common_path_m=None, common_path_end=None, node_independent_routes=0,
                     single_points_of_failure=[], dead_end_m=0.0, dead_end_id=None, vertical={},
                     widths={}, shares_critical_with_alternatives=[])
    att = net.attachments.get(res["location_id"])
    if not path or att is None or att.graph_node is None:
        return out
    entry = att.graph_node
    # --- dead end position --------------------------------------------------
    nb = dead["node_branch"].get(entry)
    if nb is not None:
        b = dead["branches"][nb[0]]
        out["dead_end_m"] = round(nb[1] + att.distance_m, 2)
        out["dead_end_id"] = b["id"]
        b["occupied_by"].append(dict(id=res["location_id"], name=res["name"], distance_to_junction_m=out["dead_end_m"]))
    # --- common path ----------------------------------------------------------
    acc = att.distance_m
    out["node_independent_routes"] = ig.node_connectivity(entry, cutoff=5)
    common = None
    for i in range(1, len(path)):
        v = path[i]
        if i > 1:
            u = path[i - 1]
            if ig.H.has_edge(u, v):
                acc += ig.H.edges[u, v]["dist"]
            elif net.G.has_edge(u, v):
                acc += arc_distance(net.G.edges[u, v])
        if v == SINK or v.startswith("destination:") or v in ig.merged:
            common = (acc, v, "reached destination")
            break
        if ig.node_connectivity(v, cutoff=2) >= 2:
            common = (acc, v, "two independent routes")
            break
    if common is None:
        common = (acc, path[-1], "reached destination")
    out["common_path_m"] = round(common[0], 2)
    end = common[1]
    if end in ig.merged_to and not end.startswith("destination:"):
        out["common_path_end"] = (f"destination {ig.merged_to[end]} (within "
                                  f"{settings.escape.independence_merge_m:g} m)")
    else:
        out["common_path_end"] = _point_name(net, model_nodes, end)
    out["common_path_ends_by"] = common[2]
    # --- single points of failure on the chosen route ---------------------------
    spof = []
    if entry in ig.H and nx.has_path(ig.H, entry, SINK):
        seen_nodes = set()
        for v in path[2:]:
            if v in seen_nodes or v not in model_nodes or v in ig.merged or v == entry:
                continue
            seen_nodes.add(v)
            if not ig.reaches_without(entry, nodes={v}):
                n = model_nodes[v]
                spof.append(dict(kind="node", id=v, type=n.type, label=n.label or ""))
        for eid in dict.fromkeys(res.get("edge_ids", [])):
            if eid == att.edge_id or eid not in model_edges:
                continue
            if not ig.reaches_without(entry, edge_id=eid):
                e = model_edges[eid]
                spof.append(dict(kind="segment", id=eid, type=e.kind, label=e.label or ""))
    out["single_points_of_failure"] = spof
    crit_ids = {s["id"] for s in spof}
    for alt in res.get("alternatives", []):
        shared = sorted(crit_ids & (set(alt.get("edge_ids", [])) | set(_alt_nodes(alt, net))))
        alt["shares_critical"] = shared
        out["shares_critical_with_alternatives"].append(dict(rank=alt["rank"], shared=shared))
    # --- vertical travel -----------------------------------------------------------
    segs = res.get("segments", [])
    ascent = sum(s["rise_m"] for s in segs if s["rise_m"] > 0)
    descent = -sum(s["rise_m"] for s in segs if s["rise_m"] < 0)
    levels = []
    for v in path:
        lv = net.level_of.get(v)
        if lv and (not levels or levels[-1] != lv):
            levels.append(lv)
    out["vertical"] = dict(
        levels=levels,
        ascent_m=round(ascent, 2),
        descent_m=round(descent, 2),
        stairs=[s["edge_id"] for s in segs if s["kind"] == "stair"],
        ladders=[s["edge_id"] for s in segs if s["kind"] == "ladder"],
        ladder_rise_m=round(sum(abs(s["rise_m"]) for s in segs if s["kind"] == "ladder"), 2),
        vertical_time_s=round(sum(s["vertical_time_s"] for s in segs), 2),
    )
    # --- widths ----------------------------------------------------------------------
    known, unknown = [], []
    for s in segs:
        if s["kind"] == "access_leg":
            continue
        e = model_edges.get(s["edge_id"])
        if e is None:
            continue
        (known if e.width_m is not None else unknown).append((e.width_m, e.id))
    doors_known, doors_unknown = [], []
    for v in dict.fromkeys(path):
        n = model_nodes.get(v)
        if n is not None and n.type in ("door", "gate"):
            (doors_known if n.width_m is not None else doors_unknown).append((n.width_m, n.id))
    out["widths"] = dict(
        narrowest_segment=dict(width_m=min(known)[0], id=min(known)[1]) if known else None,
        segments_without_width=sorted({i for _w, i in unknown}),
        narrowest_door=dict(width_m=min(doors_known)[0], id=min(doors_known)[1]) if doors_known else None,
        doors_without_width=sorted({i for _w, i in doors_unknown}),
    )
    return out


def _alt_nodes(alt: dict, net: Network) -> list[str]:
    # alternatives keep only segment ids; the junctions they pass are the segment ends
    return list(alt.get("node_ids", []))


# ---------------------------------------------------------------------------
# areas
# ---------------------------------------------------------------------------


def _times_to_destination(net: Network, model: DrawingModel, settings: Settings, ov: Overrides, category: str,
                          only: Optional[str]):
    from .routing import _weight_fn

    profile = resolve_profile(category, settings)
    w = _weight_fn(net, profile, settings, category=category)
    sources = [f"destination:{d}" for d in available_destinations(model, net, ov, profile.id, category, only)]
    R = net.G.reverse(copy=False)
    tnode = nx.multi_source_dijkstra_path_length(R, sources, weight=lambda u, v, d: w(v, u, d)) if sources else {}
    return profile, w, tnode


def sample_area(net: Network, model: DrawingModel, settings: Settings, ov: Overrides, area: Area, mpu: float,
                blocking: dict) -> dict:
    """Credible start points in an area and the escape time estimate from each."""
    only = area.assigned_destination if settings.destination_mode == "assigned" else None
    profile, w, tnode = _times_to_destination(net, model, settings, ov, area.person_category, only)
    try:
        poly = Polygon(area.points).buffer(0)
    except Exception:
        return dict(points=[], problem="area outline is not a valid polygon")
    if poly.is_empty or poly.area <= 0:
        return dict(points=[], problem="area outline is not a valid polygon")
    blk = unary_union(blocking.get(area.level, [])) if blocking.get(area.level) else None
    inside = poly.buffer(1e-6)
    vis = settings.conditions.visibility_factor if settings.conditions.reduced_visibility else 1.0
    v_h = profile.horizontal * vis
    arcs = []
    done = set()
    for u, v, d in net.G.edges(data=True):
        if d.get("connector") or net.level_of.get(u) != area.level or (v, u) in done:
            continue
        if net.G.nodes[u].get("kind") in SKIP_KINDS or net.G.nodes[v].get("kind") in SKIP_KINDS:
            continue
        done.add((u, v))
        geom = d.get("geom") or [net.pos[u], net.pos[v]]
        if len(geom) < 2:
            continue
        ls = LineString(geom)
        if ls.length <= 0:
            continue
        c_uv = w(u, v, d)
        back = net.G.edges[v, u] if net.G.has_edge(v, u) else None
        c_vu = w(v, u, back) if back is not None else None
        arcs.append((ls, u, v, c_uv, c_vu, d.get("edge_id")))

    def value_at(arc, s_units: float) -> Optional[float]:
        ls, u, v, c_uv, c_vu, _eid = arc
        f = min(max(s_units / ls.length, 0.0), 1.0)
        cands = []
        if c_uv is not None and v in tnode:
            cands.append(tnode[v] + (1 - f) * c_uv)
        if c_vu is not None and u in tnode:
            cands.append(tnode[u] + f * c_vu)
        return min(cands) if cands else None

    pts = []
    step = max(settings.escape.area_sample_step_m / mpu, 1e-6)
    for arc in arcs:
        ls = arc[0]
        if not ls.intersects(inside):
            continue
        n = max(1, int(ls.length / step))
        for i in range(n + 1):
            s = ls.length * i / n
            p = ls.interpolate(s)
            if not inside.contains(p):
                continue
            pts.append(dict(xy=[p.x, p.y], source="route", time_s=value_at(arc, s), leg_m=0.0, edge_id=arc[5]))
    extra = []
    if area.sample_corners:
        extra += [("corner", (float(x), float(y))) for x, y in list(poly.exterior.coords)[:-1]]
    if area.sample_grid:
        g = max(settings.escape.area_grid_step_m / mpu, 1e-6)
        x0, y0, x1, y1 = poly.bounds
        nx_, ny_ = int((x1 - x0) / g), int((y1 - y0) / g)
        for i in range(nx_ + 1):
            for j in range(ny_ + 1):
                p = (x0 + (i + 0.5) * g if nx_ else (x0 + x1) / 2, y0 + (j + 0.5) * g if ny_ else (y0 + y1) / 2)
                if inside.contains(Point(p)):
                    extra.append(("grid", p))
    snap = settings.snap_tolerance_m / mpu
    unconnected = 0
    in_obstacle = 0
    no_access = 0
    no_access_xy = []
    bars = getattr(net, "barriers", None)
    lb = bars.get(area.level) if bars is not None else None
    if lb is None:
        from .access import LevelBarriers
        lb = LevelBarriers()
    for src, (x, y) in extra:
        P = Point(x, y)
        if (blk is not None and blk.buffer(-1e-6).contains(P)) or lb.inside((x, y)):
            in_obstacle += 1
            continue
        near = {k: arc[0] for k, arc in enumerate(arcs) if arc[0].distance(P) <= snap}
        if not near:
            unconnected += 1
            continue
        # walked access leg: straight when clear, around obstacles / walls (through door gaps) otherwise
        legs = access_legs((x, y), near, lb, snap)
        if not legs:
            no_access += 1
            no_access_xy.append([round(x, 2), round(y, 2)])
            continue
        k, (walked, path, s) = min(legs.items(), key=lambda kv: (kv[1][0], arcs[kv[0]][0].distance(P)))
        arc = arcs[k]
        t = value_at(arc, s)
        leg_m = walked * mpu
        pts.append(dict(xy=[x, y], source=src, time_s=(t + leg_m / v_h) if t is not None else None,
                        leg_m=round(leg_m, 2), edge_id=arc[5], leg_detour=len(path) > 2))
    return dict(points=pts, unconnected_points=unconnected, points_in_obstacles=in_obstacle,
                no_clear_access=no_access, no_clear_access_points=no_access_xy[:50],
                profile=profile.id)


# ---------------------------------------------------------------------------
# criteria and verdicts
# ---------------------------------------------------------------------------


def _legacy_set(c: Criteria) -> Optional[CriteriaSet]:
    if c.max_travel_time_s is None and c.max_distance_m is None:
        return None
    return CriteriaSet(id="__project__", name="Project criterion", basis=c.basis,
                       max_travel_time_s=c.max_travel_time_s, max_distance_m=c.max_distance_m)


def resolve_criteria(settings: Settings, area: Optional[Area], explicit: Optional[str]) -> tuple[Optional[CriteriaSet], str]:
    sets = {c.id: c for c in settings.escape.criteria_sets}
    es = settings.escape
    for cid, why in ((explicit, "set on the location"),
                     (area.criteria_id if area else None, f"set on area '{area.name}'" if area else ""),
                     (es.area_category_criteria.get(area.category) if area else None,
                      f"for area category '{area.category}'" if area else ""),
                     (es.default_criteria_id, "project default")):
        if cid and cid in sets:
            return sets[cid], why
    leg = _legacy_set(settings.criteria)
    return (leg, "project criterion (time / distance)") if leg else (None, "no criteria set")


def _check(checks, key, label, value, limit, passed, unit, driver="", detail=""):
    margin = None
    if value is not None and limit is not None and isinstance(value, (int, float)):
        margin = round(value - limit, 2)
    checks.append(dict(check=key, label=label, value=value, limit=limit, unit=unit, margin=margin,
                       result=passed, driver=driver, detail=detail))


def assess_route(res: dict, m: dict, crit: Optional[CriteriaSet], why: str, dest_over: dict) -> dict:
    """Verdict for one routed start point (a location or an area's farthest point)."""
    checks: list[dict] = []
    if res.get("total_time_s") is None:
        _check(checks, "route", "Escape route", None, None, "fail", "",
               detail="; ".join(res.get("warnings", [])[:2]) or "no viable route")
        return _verdict(checks, crit, why, res)
    segs = [s for s in res.get("segments", [])]
    if crit is not None:
        if crit.max_travel_time_s is not None:
            t = res["total_time_s"]
            top = max(segs, key=lambda s: s["time_s"]) if segs else None
            drv = (f"longest part: segment {top['edge_id']} ({top['kind']}, {top['time_s']:.1f} s)" if top else "")
            if res.get("pre_movement_s"):
                drv += f"; pre-movement allowances {res['pre_movement_s']:.1f} s"
            _check(checks, "time", "Escape time", t, crit.max_travel_time_s, "pass" if t <= crit.max_travel_time_s else "fail",
                   "s", drv)
        if crit.max_distance_m is not None:
            dd = res["distance_m"]
            top = max(segs, key=lambda s: s["distance_m"]) if segs else None
            _check(checks, "distance", "Travel distance", dd, crit.max_distance_m,
                   "pass" if dd <= crit.max_distance_m else "fail", "m",
                   f"longest part: segment {top['edge_id']} ({top['distance_m']:.1f} m)" if top else "")
        if crit.max_dead_end_m is not None:
            de = m.get("dead_end_m") or 0.0
            _check(checks, "dead_end", "Dead-end travel", de, crit.max_dead_end_m,
                   "pass" if de <= crit.max_dead_end_m else "fail", "m",
                   f"in dead end {m['dead_end_id']}" if m.get("dead_end_id") else "not in a dead end")
        if crit.max_common_path_m is not None and m.get("common_path_m") is not None:
            cp = m["common_path_m"]
            _check(checks, "common_path", "Common path of travel", cp, crit.max_common_path_m,
                   "pass" if cp <= crit.max_common_path_m else "fail", "m",
                   (f"no second independent route before {m.get('common_path_end')}"
                    if m.get("common_path_ends_by") == "reached destination"
                    else f"two independent routes start at {m.get('common_path_end')}"))
        if crit.min_independent_routes is not None:
            k = m.get("node_independent_routes", 0)
            sp = m.get("single_points_of_failure", [])
            _check(checks, "independent_routes", "Independent routes", k, crit.min_independent_routes,
                   "pass" if k >= crit.min_independent_routes else "fail", "routes",
                   ("all routes pass " + ", ".join(f"{s['type'].replace('_', ' ')} {s['id']}" for s in sp[:4])) if sp else "")
        if crit.min_route_width_m is not None:
            w = m.get("widths", {})
            nar, unk = w.get("narrowest_segment"), w.get("segments_without_width", [])
            if nar and nar["width_m"] < crit.min_route_width_m:
                _check(checks, "route_width", "Narrowest route segment", nar["width_m"], crit.min_route_width_m, "fail", "m",
                       f"segment {nar['id']}")
            elif unk:
                _check(checks, "route_width", "Narrowest route segment", nar["width_m"] if nar else None,
                       crit.min_route_width_m, "not_checked", "m",
                       f"no width entered for {', '.join(unk[:5])}{'…' if len(unk) > 5 else ''}")
            else:
                _check(checks, "route_width", "Narrowest route segment", nar["width_m"] if nar else None,
                       crit.min_route_width_m, "pass", "m", f"segment {nar['id']}" if nar else "")
        if crit.min_door_width_m is not None:
            w = m.get("widths", {})
            nar, unk = w.get("narrowest_door"), w.get("doors_without_width", [])
            if nar and nar["width_m"] < crit.min_door_width_m:
                _check(checks, "door_width", "Narrowest door / gate", nar["width_m"], crit.min_door_width_m, "fail", "m",
                       f"{nar['id']}")
            elif unk:
                _check(checks, "door_width", "Narrowest door / gate", nar["width_m"] if nar else None, crit.min_door_width_m,
                       "not_checked", "m", f"no width entered for {', '.join(unk[:5])}")
            elif nar:
                _check(checks, "door_width", "Narrowest door / gate", nar["width_m"], crit.min_door_width_m, "pass", "m",
                       nar["id"])
        v = m.get("vertical", {})
        if not crit.allow_ladder and v.get("ladders"):
            _check(checks, "ladder", "Ladder on escape route", ", ".join(v["ladders"]), "not allowed", "fail", "",
                   "the chosen route uses a ladder")
        if not crit.allow_upward_travel and v.get("ascent_m", 0) > 0.01:
            _check(checks, "upward", "Upward travel", v["ascent_m"], 0, "fail", "m", "the chosen route climbs")
    did = res.get("destination_id")
    if did in dest_over:
        o = dest_over[did]
        _check(checks, "destination_capacity", "Destination capacity", o["assigned"], o["capacity"], "fail", "persons",
               f"'{o['name']}' is assigned {o['assigned']} persons for {o['capacity']} places")
    return _verdict(checks, crit, why, res)


def _verdict(checks: list[dict], crit, why: str, res: dict) -> dict:
    fails = [c for c in checks if c["result"] == "fail"]
    unchecked = [c for c in checks if c["result"] == "not_checked"]
    review_flags = [f for f in ("provisional", "connection_check_required") if f in res.get("flags", [])]
    if fails:
        verdict = "fail"
    elif crit is None and not checks:
        verdict = "not_assessed"
    elif unchecked or review_flags:
        verdict = "review"
    elif crit is None:
        verdict = "not_assessed"
    else:
        verdict = "pass"
    reasons = [_reason(c) for c in fails] + [_reason(c) for c in unchecked]
    if review_flags:
        reasons.append("Result is PROVISIONAL (" + ", ".join(f.replace("_", " ") for f in review_flags) +
                       ") – it cannot pass until the drawing and connections are confirmed")
    if verdict == "pass":
        reasons = ["Meets every check in '" + crit.name + "'"]
    if verdict == "not_assessed":
        reasons = ["No acceptance criteria apply – set criteria for the project, the area or the location"]
    return dict(verdict=verdict, criteria_id=crit.id if crit else None, criteria_name=crit.name if crit else None,
                criteria_basis=crit.basis if crit else None, criteria_source=why, checks=checks, reasons=reasons)


def _reason(c: dict) -> str:
    if c["check"] == "route":
        return f"No viable escape route ({c['detail']})"
    if c["result"] == "not_checked":
        return f"{c['label']} not checked: {c['detail']}"
    unit = f" {c['unit']}" if c["unit"] and c["unit"] != "routes" else ""
    val, lim = c["value"], c["limit"]
    if c["check"] in ("independent_routes", "route_width", "door_width"):
        txt = f"{c['label']} {_f(val)}{unit} is below the minimum {_f(lim)}{unit}"
    elif c["check"] == "ladder":
        txt = f"Route uses ladder {val}, which this criteria set does not allow"
    elif c["check"] == "upward":
        txt = f"Route climbs {_f(val)} m, which this criteria set does not allow"
    elif c["check"] == "destination_capacity":
        txt = f"Destination over capacity: {c['driver']}"
        return txt
    else:
        pct = f", {100 * (val - lim) / lim:+.0f}%" if lim else ""
        txt = f"{c['label']} {_f(val)}{unit} exceeds {_f(lim)}{unit} by {_f(val - lim)}{unit}{pct}"
    return txt + (f" – {c['driver']}" if c.get("driver") else "")


def _f(x) -> str:
    if isinstance(x, float):
        return f"{x:.1f}"
    return str(x)


VERDICT_ORDER = {"fail": 0, "review": 1, "pass": 2, "not_assessed": 3}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def _area_of(loc: Location, areas: list[Area], polys: dict) -> Optional[Area]:
    if loc.area_id:
        return next((a for a in areas if a.id == loc.area_id), None)
    for a in areas:
        p = polys.get(a.id)
        if p is not None and a.level == loc.level and p.buffer(1e-6).contains(Point(loc.x, loc.y)):
            return a
    return None


def run(model: DrawingModel, mpu: float, settings: Settings, ov: Overrides, net: Network, results: list[dict],
        destination_loads: list[dict]) -> dict:
    """Adds Phase 3 metrics and verdicts to ``results`` (in place) and returns the run-level analysis."""
    from .routing import route_location

    areas = [a for a in model.areas if a.status == "confirmed" and len(a.points) >= 3]
    polys = {}
    for a in areas:
        try:
            polys[a.id] = Polygon(a.points).buffer(0)
        except Exception:
            pass
    locs = {l.id: l for l in model.locations}
    dead = find_dead_ends(net, model, ov, settings, mpu)
    igs: dict = {}

    def ig_for(category: str, only: Optional[str], network: Network):
        key = (id(network), resolve_profile(category, settings).id, category in MOBILITY_LIMITED, only)
        if key not in igs:
            igs[key] = _IndepGraph(network, model, settings, ov, category, only, mpu)
        return igs[key]

    def only_for(r: dict, assigned: Optional[str]) -> Optional[str]:
        if settings.destination_mode == "assigned" and assigned and "assigned_destination_unavailable" not in r.get("flags", []):
            return assigned
        return None

    for r in results:
        loc = locs.get(r["location_id"])
        if r.get("total_time_s") is None or loc is None:
            r["escape"] = dict(common_path_m=None, node_independent_routes=0, single_points_of_failure=[],
                               dead_end_m=None, vertical={}, widths={})
            continue
        r["escape"] = route_escape_metrics(net, model, settings, ov, r,
                                           dead, ig_for(loc.category, only_for(r, loc.assigned_destination), net))

    # --- areas: farthest credible occupied point -----------------------------------------
    blocking = _blocking(model, settings)
    area_rows = []
    probes = []
    for a in areas:
        smp = sample_area(net, model, settings, ov, a, mpu, blocking)
        pts = smp.get("points", [])
        timed = [p for p in pts if p["time_s"] is not None]
        worst = max(timed, key=lambda p: p["time_s"]) if timed else None
        row = dict(area_id=a.id, name=a.name, level=a.level, category=a.category, personnel=a.personnel,
                   person_category=a.person_category, points_sampled=len(pts),
                   points_without_route=len(pts) - len(timed),
                   interior_points_beyond_snap=smp.get("unconnected_points", 0),
                   points_in_obstacles=smp.get("points_in_obstacles", 0),
                   points_without_clear_access=smp.get("no_clear_access", 0),
                   no_clear_access_points=smp.get("no_clear_access_points", []),
                   problem=smp.get("problem"), worst_point=None, worst=None, locations=[])
        if worst:
            row["worst_point"] = dict(xy=[round(worst["xy"][0], 2), round(worst["xy"][1], 2)], source=worst["source"],
                                      estimated_time_s=round(worst["time_s"], 1), access_leg_m=worst["leg_m"])
            pid = f"{PROBE_PREFIX}{a.id}"
            probes.append(Location(id=pid, name=f"{a.name} – farthest point", x=worst["xy"][0], y=worst["xy"][1],
                                   level=a.level, personnel=0, category=a.person_category,
                                   assigned_destination=a.assigned_destination))
        area_rows.append(row)

    net2 = None
    if probes:
        m2 = model.model_copy(deep=True)
        m2.locations = list(m2.locations) + probes
        net2 = build_network(m2, mpu, settings, ov)
        dead2 = find_dead_ends(net2, m2, ov, settings, mpu)
        by_area = {r["area_id"]: r for r in area_rows}
        for p in probes:
            r = route_location(net2, p, m2, settings, ov, keep_path=True)
            r["escape"] = route_escape_metrics(net2, m2, settings, ov, r, dead2,
                                               ig_for(p.category, only_for(r, p.assigned_destination), net2))
            r.pop("node_path", None)
            by_area[p.id[len(PROBE_PREFIX):]]["worst"] = r

    # --- loads with area personnel ----------------------------------------------------------------
    loads = {d["destination_id"]: dict(d, assigned_from_areas=0) for d in destination_loads}
    area_by_id = {a.id: a for a in areas}
    for row in area_rows:
        a = area_by_id[row["area_id"]]
        has_locs = any(l.status == "confirmed" and _area_of(l, areas, polys) is a for l in model.locations)
        w = row.get("worst")
        if a.personnel and not has_locs and w and w.get("destination_id") in loads:
            L = loads[w["destination_id"]]
            L["assigned"] += a.personnel
            L["assigned_from_areas"] += a.personnel
            row["personnel_counted_at"] = w["destination_id"]
    for L in loads.values():
        cap = L.get("capacity")
        L["remaining_capacity"] = (cap - L["assigned"]) if cap is not None else None
        L["utilisation_pct"] = round(100.0 * L["assigned"] / cap, 1) if cap else None
        L["over_capacity"] = cap is not None and L["assigned"] > cap
    over = {k: v for k, v in loads.items() if v["over_capacity"]}

    # --- verdicts ---------------------------------------------------------------------------------
    for r in results:
        loc = locs.get(r["location_id"])
        area = _area_of(loc, areas, polys) if loc else None
        r["area_id"] = area.id if area else None
        crit, why = resolve_criteria(settings, area, loc.criteria_id if loc else None)
        r["assessment"] = assess_route(r, r.get("escape", {}), crit, why, over)
        if r["assessment"]["verdict"] == "fail" and r.get("total_time_s") is not None:
            if "exceeds_criteria" not in r["flags"]:
                r["flags"].append("exceeds_criteria")
                r["warnings"].append("Fails acceptance criteria: " + "; ".join(r["assessment"]["reasons"]))
            r["status"] = "exceeds_criteria"
        if area:
            next(x for x in area_rows if x["area_id"] == area.id)["locations"].append(r["location_id"])

    res_by_id = {r["location_id"]: r for r in results}
    for row in area_rows:
        a = area_by_id[row["area_id"]]
        crit, why = resolve_criteria(settings, a, None)
        verdicts = []
        w = row.get("worst")
        if w is not None:
            w["assessment"] = assess_route(w, w.get("escape", {}), crit, why, over)
            verdicts.append(("farthest point", w["assessment"]))
        for lid in row["locations"]:
            verdicts.append((f"location {lid}", res_by_id[lid]["assessment"]))
        extra_checks = []
        if crit is not None and crit.max_dead_end_m is not None and a.id in polys:
            exposure = [b for b in dead["branches"] if b["level"] == a.level and _branch_in(b, polys[a.id], net)]
            worst_b = max(exposure, key=lambda b: b["length_m"]) if exposure else None
            if worst_b:
                _check(extra_checks, "area_dead_end", "Longest dead end in the area", worst_b["length_m"],
                       crit.max_dead_end_m, "pass" if worst_b["length_m"] <= crit.max_dead_end_m else "fail", "m",
                       f"dead end {worst_b['id']} from {worst_b['tip']} to {worst_b['junction']}")
        if row["interior_points_beyond_snap"]:
            _check(extra_checks, "coverage", "Area coverage", row["interior_points_beyond_snap"], 0, "not_checked", "points",
                   detail=f"{row['interior_points_beyond_snap']} sampled point(s) inside the area are more than "
                          f"{settings.snap_tolerance_m:g} m from any route")
        if row.get("points_without_clear_access"):
            n = row["points_without_clear_access"]
            _check(extra_checks, "access", "Clear access to a route", n, 0, "not_checked", "points",
                   detail=f"{n} sampled point(s) inside the area cannot reach a route within "
                          f"{settings.snap_tolerance_m:g} m without crossing an obstacle, restricted zone or wall "
                          "(no marked door)")
        if not row["points_sampled"] and not row["locations"]:
            _check(extra_checks, "route", "Escape route", None, None, "fail", "",
                   detail=row.get("problem") or "no route segment inside or near the area")
        row["assessment"] = _combine(verdicts, extra_checks, crit, why)
        if w is not None:
            w.pop("per_destination", None)

    # --- network-wide single points of failure -----------------------------------------------------
    spof: dict[str, dict] = {}
    for who, r in [(r["location_id"], r) for r in results] + [
            (f"area {row['area_id']}", row["worst"]) for row in area_rows if row.get("worst")]:
        for s in (r.get("escape") or {}).get("single_points_of_failure", []):
            k = f"{s['kind']}:{s['id']}"
            e = spof.setdefault(k, dict(s, used_by=[], personnel=0))
            e["used_by"].append(who)
            e["personnel"] += r.get("personnel", 0) or 0
    for row in area_rows:
        if row.get("personnel") and row.get("worst"):
            for s in row["worst"].get("escape", {}).get("single_points_of_failure", []):
                spof[f"{s['kind']}:{s['id']}"]["personnel"] += row["personnel"] if row.get("personnel_counted_at") else 0
    spof_list = sorted(spof.values(), key=lambda s: (-len(s["used_by"]), s["id"]))

    counts = {k: 0 for k in VERDICT_ORDER}
    for r in results:
        counts[r["assessment"]["verdict"]] += 1
    area_counts = {k: 0 for k in VERDICT_ORDER}
    for row in area_rows:
        area_counts[row["assessment"]["verdict"]] += 1
    for b in dead["branches"]:
        b.pop("junction_node", None)
        b.pop("tip_node", None)
    return dict(
        definitions=DEFINITIONS,
        settings=dict(independence_merge_m=settings.escape.independence_merge_m,
                      area_sample_step_m=settings.escape.area_sample_step_m,
                      area_grid_step_m=settings.escape.area_grid_step_m),
        criteria_sets=[c.model_dump() for c in settings.escape.criteria_sets],
        verdicts=counts,
        area_verdicts=area_counts,
        areas=area_rows,
        dead_ends=dead["branches"],
        isolated_parts=dead["isolated_parts"],
        single_points_of_failure=spof_list,
        destinations=list(loads.values()),
    )


def _branch_in(b: dict, poly, net: Network) -> bool:
    pts = [p for p in (b.get("tip_xy"), b.get("junction_xy")) if p]
    return any(poly.buffer(1e-6).contains(Point(p)) for p in pts)


def _combine(verdicts: list[tuple[str, dict]], extra_checks: list[dict], crit, why: str) -> dict:
    checks = list(extra_checks)
    reasons = []
    worst = "not_assessed"
    for who, a in verdicts:
        if VERDICT_ORDER[a["verdict"]] < VERDICT_ORDER[worst]:
            worst = a["verdict"]
        if a["verdict"] in ("fail", "review"):
            reasons += [f"{who}: {x}" for x in a["reasons"]]
    for c in extra_checks:
        if c["result"] == "fail":
            worst = "fail"
            reasons.append(_reason(c) if c["check"] != "route" else f"No viable escape route ({c['detail']})")
        elif c["result"] == "not_checked":
            if worst in ("pass", "not_assessed"):
                worst = "review"
            reasons.append(c["detail"])
        elif c["result"] == "pass" and worst == "not_assessed":
            worst = "pass"
    if worst == "pass":
        reasons = [f"Farthest point and every location meet '{crit.name}'" if crit else "Meets the checks made"]
    if worst == "not_assessed":
        reasons = ["No acceptance criteria apply to this area"]
    return dict(verdict=worst, criteria_id=crit.id if crit else None, criteria_name=crit.name if crit else None,
                criteria_basis=crit.basis if crit else None, criteria_source=why, checks=checks, reasons=reasons,
                parts=[dict(part=who, verdict=a["verdict"]) for who, a in verdicts])


DEFINITIONS = {
    "farthest_point": "Start points are sampled on the route network inside the area, at its corners and on a grid of "
                      "interior points within the snap tolerance of a route (never inside an obstacle or restricted "
                      "zone). Each corner or grid point reaches the route by the shortest walk that goes around "
                      "obstacles, restricted zones and walls (through marked doors only); a point with no such walk "
                      "within the snap tolerance is counted as having no clear access. The point with the longest "
                      "escape time is routed in full.",
    "dead_end": "A length of walkway, measured from a free end, along which a person can move in one direction only "
                "(direction arrows ignored) until the first branch point where a choice of direction exists. A "
                "length that leads straight to a destination is a single route, not a dead end. Length is measured "
                "from its tip to the branch point. A start point's dead-end travel is its distance to that point, including "
                "its access leg.",
    "common_path": "Distance along the chosen route, from the start point, before two routes that share no junction "
                   "and no segment become available (routes may meet within the merge distance of a destination).",
    "independent_routes": "Number of routes from the start point's place on the network that share no junction and no "
                          "segment.",
    "single_point_of_failure": "A junction, door, gate, stair landing or segment on the chosen route whose loss leaves "
                               "no route to any available destination.",
    "criteria": "Acceptance criteria are user inputs for the project's basis of design. EVAQ contains no regulatory "
                "values and makes no claim of compliance with any standard.",
}
