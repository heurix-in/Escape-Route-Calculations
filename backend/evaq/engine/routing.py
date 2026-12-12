"""Escape-route calculation engine.

Weighted directed graph + Dijkstra. For each starting location the engine
computes:

* the optimal valid route to an available destination (objective: minimum
  estimated time, or minimum distance – configurable);
* a per-destination comparison (route to every available destination);
* alternative routes (penalty method – routes that avoid the primary route
  where the network allows);
* the number of edge-independent routes (max-flow / min-cut) and therefore
  single-route dependency, naming the critical segment(s).
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from typing import Callable, Optional

import networkx as nx

from .. import ENGINE_NAME, ENGINE_VERSION
from ..models import Calibration, DrawingModel, Location, Settings
from .network import ON_SEGMENT_M, SINK, Network, Overrides, build_network
from .timing import MOBILITY_LIMITED, arc_cost, pre_movement_delays, resolve_profile

ALT_PENALTY = 6.0


def model_hash(model: DrawingModel) -> str:
    return hashlib.sha256(json.dumps(model.model_dump(), sort_keys=True).encode()).hexdigest()[:16]


def _weight_fn(net: Network, profile, settings: Settings, penalty: Optional[dict] = None,
               category: Optional[str] = None) -> Callable:
    cache: dict = {}
    use_time = settings.objective == "time"
    no_ladder = category in MOBILITY_LIMITED  # mobility-limited persons never use ladders, whatever speed profile applies
    ladder_factor = settings.vertical.ladder_penalty_factor if settings.vertical.ladder_use == "last_resort" else 1.0

    def w(u, v, d):
        key = (u, v)
        if key in cache:
            c = cache[key]
        else:
            c = arc_cost(d, profile, settings)
            if c is not None and no_ladder and d.get("kind") == "ladder":
                c = None
            cache[key] = c
        if c is None:
            return None
        val = c.time_s if use_time else c.distance_m + 1e-6 * c.time_s
        if d.get("kind") == "ladder" and ladder_factor != 1.0:
            val *= ladder_factor  # route choice only; reported times use the real arc cost
        if penalty and d.get("edge_id") in penalty:
            val *= penalty[d["edge_id"]]
        return val

    return w


def destination_allowed(dest, profile_id: str, category: str) -> bool:
    """Accessibility rule shared by routing, simulation and the heatmap.

    Mobility-limited personnel (by category or by the resolved speed profile,
    including a global profile override) may only be sent to destinations
    marked accessible.
    """
    if profile_id in MOBILITY_LIMITED or category in MOBILITY_LIMITED:
        return bool(dest.accessible)
    return True


def _sink_graph(net: Network, targets: list[str]) -> nx.DiGraph:
    H = net.G.copy(as_view=False)
    H.add_node(SINK)
    for t in targets:
        H.add_edge(f"destination:{t}", SINK, edge_id="__sink__", kind="sink", plan_len_m=0.0, sink=True, geom=[])
    return H


def _sink_weight(base: Callable) -> Callable:
    def w(u, v, d):
        if d.get("sink"):
            return 0.0
        return base(u, v, d)

    return w


def describe_path(net: Network, G: nx.DiGraph, path: list[str], profile, settings: Settings, nodes_by_id) -> dict:
    """Break a node path into merged route segments with distance & time components."""
    segs: list[dict] = []
    coords: list[list[float]] = []
    provisional = False
    for u, v in zip(path, path[1:]):
        if v == SINK:
            break
        d = G.edges[u, v]
        c = arc_cost(d, profile, settings)
        provisional |= bool(d.get("provisional"))
        g = d.get("geom") or [net.pos[u], net.pos[v]]
        if coords:
            coords.extend([list(p) for p in g[1:]])
        else:
            coords.extend([list(p) for p in g])
        prev = segs[-1] if segs else None
        if prev and prev["edge_id"] == d["edge_id"] and not d.get("connector"):
            prev["distance_m"] += c.distance_m
            prev["plan_length_m"] += d["plan_len_m"]
            prev["rise_m"] += d.get("rise_m", 0.0)
            prev["walk_time_s"] += c.walk_time_s
            prev["vertical_time_s"] += c.vertical_time_s
            prev["delay_s"] += c.delay_s
            prev["delay_reasons"] += c.delay_reasons
            prev["to_node"] = d.get("head", v)
        else:
            segs.append(
                dict(
                    edge_id=d["edge_id"],
                    kind="access_leg" if d.get("connector") else d["kind"],
                    label=d.get("label", ""),
                    from_node=u,
                    to_node=d.get("head", v),
                    distance_m=c.distance_m,
                    plan_length_m=d["plan_len_m"],
                    rise_m=d.get("rise_m", 0.0),
                    speed_mps=c.speed_mps,
                    walk_time_s=c.walk_time_s,
                    vertical_time_s=c.vertical_time_s,
                    delay_s=c.delay_s,
                    delay_reasons=list(c.delay_reasons),
                    provisional=bool(d.get("provisional")),
                )
            )
    for i, s in enumerate(segs, 1):
        s["seq"] = i
        s["time_s"] = s["walk_time_s"] + s["vertical_time_s"] + s["delay_s"]
        s["delay_reasons"] = sorted(set(s["delay_reasons"]))
        for k in ("distance_m", "plan_length_m", "rise_m", "walk_time_s", "vertical_time_s", "delay_s", "time_s"):
            s[k] = round(s[k], 3)
    dist = sum(s["distance_m"] for s in segs)
    walk = sum(s["walk_time_s"] for s in segs)
    vert = sum(s["vertical_time_s"] for s in segs)
    rdel = sum(s["delay_s"] for s in segs)
    return dict(
        segments=segs,
        path_coords=coords,
        distance_m=round(dist, 2),
        walk_time_s=round(walk, 2),
        vertical_time_s=round(vert, 2),
        route_delay_s=round(rdel, 2),
        edge_ids=[s["edge_id"] for s in segs if not s["edge_id"].startswith("access:")],
        provisional=provisional,
    )


def _overlap(a: dict, b: dict) -> float:
    """Fraction of route b's distance that is shared with route a."""
    ids = set(a["edge_ids"])
    shared = sum(s["distance_m"] for s in b["segments"] if s["edge_id"] in ids)
    return shared / b["distance_m"] if b["distance_m"] > 0 else 1.0


def _independent_routes(H: nx.DiGraph, src: str, w: Callable) -> tuple[int, list[str]]:
    """Edge-independent routes from src to SINK (max-flow) and the critical segment(s) if only one."""
    F = nx.DiGraph()
    for u, v, d in H.edges(data=True):
        if w(u, v, d) is None:
            continue
        cap = math.inf if (d.get("connector") or d.get("sink")) else 1.0
        if F.has_edge(u, v):
            continue
        F.add_edge(u, v, capacity=cap, edge_id=d.get("edge_id"))
    if src not in F or SINK not in F:
        return 0, []
    try:
        value, (reach, non_reach) = nx.minimum_cut(F, src, SINK, capacity="capacity")
    except nx.NetworkXUnbounded:
        return 99, []
    except nx.NetworkXError:
        return 0, []
    if math.isinf(value):
        return 99, []
    critical = []
    if value == 1:
        for u in reach:
            for v in F.successors(u):
                if v in non_reach:
                    critical.append(F.edges[u, v]["edge_id"])
    return int(value), sorted(set(critical))


def route_location(
    net: Network,
    loc: Location,
    model: DrawingModel,
    settings: Settings,
    overrides: Overrides,
    with_alternatives: bool = True,
    keep_path: bool = False,
) -> dict:
    nodes_by_id = {n.id: n for n in model.nodes}
    dsts = {d.id: d for d in model.destinations}
    profile = resolve_profile(loc.category, settings)
    pre = pre_movement_delays(settings, loc.category)
    pre_total = sum(v for _, v in pre)
    res: dict = dict(
        location_id=loc.id,
        name=loc.name,
        personnel=loc.personnel,
        category=loc.category,
        level=loc.level,
        profile=profile.id,
        start_xy=[loc.x, loc.y],
        status="ok",
        flags=[],
        warnings=[],
        alternatives=[],
        per_destination=[],
        independent_routes=0,
        single_route_dependent=False,
        critical_edges=[],
        pre_movement=[{"label": l, "seconds": v} for l, v in pre],
    )
    att = net.attachments.get(loc.id)
    if att is None or att.graph_node is None:
        problem = att.problem if att else "not attached"
        res["status"] = "invalid_start" if problem and problem.startswith("inside") else "not_connected"
        res["warnings"].append(problem)
        return res
    src = f"location:{loc.id}"

    # available target destinations
    available = []
    for d in model.destinations:
        if not d.available or d.id in overrides.unavailable_destinations:
            continue
        if not destination_allowed(d, profile.id, loc.category):
            continue
        a = net.attachments.get(d.id)
        if a and a.graph_node:
            available.append(d.id)
    if not available:
        res["status"] = "no_route"
        res["warnings"].append("No available, connected safe destination")
        return res

    base_w = _weight_fn(net, profile, settings, category=loc.category)
    try:
        lengths, paths = nx.single_source_dijkstra(net.G, src, weight=base_w)
    except nx.NodeNotFound:
        res["status"] = "not_connected"
        return res

    for did in available:
        dn = f"destination:{did}"
        reachable = dn in lengths
        entry = dict(destination_id=did, name=dsts[did].name, category=dsts[did].category, reachable=reachable)
        if reachable:
            info = describe_path(net, net.G, paths[dn], profile, settings, nodes_by_id)
            entry.update(
                distance_m=info["distance_m"],
                travel_time_s=round(info["walk_time_s"] + info["vertical_time_s"], 2),
                total_time_s=round(info["walk_time_s"] + info["vertical_time_s"] + info["route_delay_s"] + pre_total, 2),
            )
        res["per_destination"].append(entry)

    targets = available
    if settings.destination_mode == "assigned" and loc.assigned_destination:
        if loc.assigned_destination in available:
            targets = [loc.assigned_destination]
        else:
            res["flags"].append("assigned_destination_unavailable")
            res["warnings"].append(
                f"Assigned destination '{loc.assigned_destination}' unavailable or unreachable – nearest valid destination used"
            )
    reach = [t for t in targets if f"destination:{t}" in lengths]
    if not reach:
        res["status"] = "no_route"
        res["warnings"].append("No viable escape route to any available destination")
        return res
    best = min(reach, key=lambda t: lengths[f"destination:{t}"])
    path = paths[f"destination:{best}"]
    info = describe_path(net, net.G, path, profile, settings, nodes_by_id)
    dst = dsts[best]
    travel = info["walk_time_s"] + info["vertical_time_s"]
    additional = info["route_delay_s"] + pre_total
    res.update(
        destination_id=best,
        destination_name=dst.name,
        destination_xy=[dst.x, dst.y],
        distance_m=info["distance_m"],
        walk_time_s=info["walk_time_s"],
        vertical_time_s=info["vertical_time_s"],
        route_delay_s=info["route_delay_s"],
        pre_movement_s=round(pre_total, 2),
        additional_delay_s=round(additional, 2),
        travel_time_s=round(travel, 2),
        total_time_s=round(travel + additional, 2),
        segments=info["segments"],
        path_coords=info["path_coords"],
        edge_ids=info["edge_ids"],
        access_leg_m=round(att.distance_m, 2),
    )
    if keep_path:
        res["node_path"] = path
    if info["provisional"] or att.outside_walkable:
        res["flags"].append("provisional")
        res["warnings"].append("Route relies on unverified (proposed) geometry or an unverified start area")
    _connection_check(net, loc, att, res, reach, base_w, profile, settings, nodes_by_id)
    _destination_connection_check(net, best, res, lengths, paths, profile, settings, nodes_by_id)

    crit = settings.criteria
    exceeds = []
    if crit.max_travel_time_s is not None and res["total_time_s"] > crit.max_travel_time_s:
        exceeds.append(f"time {res['total_time_s']:.0f} s > {crit.max_travel_time_s:g} s")
    if crit.max_distance_m is not None and res["distance_m"] > crit.max_distance_m:
        exceeds.append(f"distance {res['distance_m']:.0f} m > {crit.max_distance_m:g} m")
    if exceeds:
        res["flags"].append("exceeds_criteria")
        res["status"] = "exceeds_criteria"
        res["warnings"].append("Exceeds user-defined criteria: " + "; ".join(exceeds))

    if with_alternatives:
        H = _sink_graph(net, reach)
        k, crit_edges = _independent_routes(H, src, _sink_weight(base_w))
        res["independent_routes"] = k
        res["critical_edges"] = crit_edges
        if k <= 1:
            res["single_route_dependent"] = True
            res["flags"].append("single_route_dependency")
            res["warnings"].append(
                "Single-route dependency – all routes share segment(s) "
                + (", ".join(crit_edges) if crit_edges else "(unidentified)")
                + "; engineering review required"
            )
        primary = dict(info, destination_id=best)
        found = [primary]
        penalty: dict[str, float] = {}
        for _ in range(max(0, settings.alternatives_k - 1)):
            for eid in found[-1]["edge_ids"]:
                penalty[eid] = penalty.get(eid, 1.0) * ALT_PENALTY
            pw = _sink_weight(_weight_fn(net, profile, settings, penalty, category=loc.category))
            try:
                p = nx.dijkstra_path(H, src, SINK, weight=pw)
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                break
            alt = describe_path(net, H, p, profile, settings, nodes_by_id)
            alt["destination_id"] = p[-2].split(":", 1)[1]
            if any(alt["edge_ids"] == f["edge_ids"] for f in found):
                break
            found.append(alt)
        for rank, alt in enumerate(found[1:], 2):
            t = alt["walk_time_s"] + alt["vertical_time_s"]
            res["alternatives"].append(
                dict(
                    rank=rank,
                    destination_id=alt["destination_id"],
                    destination_name=dsts[alt["destination_id"]].name,
                    distance_m=alt["distance_m"],
                    travel_time_s=round(t, 2),
                    total_time_s=round(t + alt["route_delay_s"] + pre_total, 2),
                    overlap_with_primary=round(_overlap(primary, alt), 3),
                    edge_ids=alt["edge_ids"],
                    path_coords=alt["path_coords"],
                    provisional=alt["provisional"],
                )
            )
    return res


def _connection_check(net: Network, loc: Location, att, res: dict, reach: list[str], base_w, profile,
                      settings: Settings, nodes_by_id) -> None:
    """Compare the chosen network connection with other segments inside the snap tolerance.

    Snapping a start point to the nearest segment can silently create a
    shortcut when the drawing has a gap (e.g. the nearest segment belongs to a
    different walkway that is not connected where it looks connected). For each
    other segment within the snap tolerance the route is recomputed; when the
    route through the chosen connection is much shorter than through another
    nearby segment, the result is flagged and marked provisional until an
    engineer confirms the connection (``Location.attach_edge``).
    """
    res["connection_check"] = dict(
        status="confirmed" if att.confirmed else ("single_candidate" if not att.alternatives else "checked"),
        chosen_edge_id=att.edge_id, access_leg_m=round(att.distance_m, 2), alternatives=[],
    )
    if att.confirmed or not att.alternatives or not settings.connection_check:
        return
    chosen = res["distance_m"]
    tol_m, ratio = settings.connection_shortcut_tolerance_m, settings.connection_shortcut_ratio
    sinks = [f"destination:{t}" for t in reach]
    for k, (_alt_v, eid2, d2) in enumerate(att.alternatives, 1):
        src2 = f"location_alt:{loc.id}#{k}"
        if src2 not in net.G:
            continue
        lengths2, paths2 = nx.single_source_dijkstra(net.G, src2, weight=base_w)
        reached = [t for t in sinks if t in lengths2]
        entry = dict(edge_id=eid2, access_leg_m=round(d2, 2), distance_m=None)
        res["connection_check"]["alternatives"].append(entry)
        if not reached:
            continue
        t2 = min(reached, key=lambda t: lengths2[t])
        alt_dist = describe_path(net, net.G, paths2[t2], profile, settings, nodes_by_id)["distance_m"]
        entry["distance_m"] = alt_dist
        margin = max(tol_m, ratio * max(alt_dist, chosen))
        if alt_dist - chosen > margin:
            entry["finding"] = "chosen_connection_much_shorter"
            if "connection_check_required" not in res["flags"]:
                res["flags"].append("connection_check_required")
            if "provisional" not in res["flags"]:
                res["flags"].append("provisional")
            res["warnings"].append(
                f"Connection check required: the route uses the nearest segment {att.edge_id} ({att.distance_m:.1f} m away) "
                f"and is {chosen:.1f} m, but connecting to segment {eid2} ({d2:.1f} m away) gives {alt_dist:.1f} m. "
                "The short route may cross a drawing gap – confirm the connection. Result is PROVISIONAL."
            )
        elif chosen - alt_dist > margin:
            # Conservative direction (nearest connection gives the longer route): recorded for review, not flagged.
            entry["finding"] = "chosen_connection_longer_conservative"
    res["connection_check"]["status"] = (
        "review_required" if "connection_check_required" in res["flags"] else "checked"
    )


def _destination_connection_check(net: Network, dest_id: str, res: dict, lengths: dict, paths: dict, profile,
                                  settings: Settings, nodes_by_id) -> None:
    """The same connection check for the destination (muster point / safe area) of the chosen route.

    A destination snapped to the nearest segment can create the same false
    shortcut as a start point: the nearest segment may be a different walkway
    that is not connected where it looks connected, while the walkway the
    destination really belongs to stops short of it. For every other segment
    within the snap tolerance of the destination, the route from the same start
    point to the destination connected via that segment is computed; when the
    route through the chosen connection is much shorter, the result is flagged
    ``connection_check_required`` and PROVISIONAL until an engineer confirms the
    connection (``Destination.attach_edge``). The same thresholds as for start
    points apply. A destination drawn on a segment (access leg ≤ 0.05 m) is
    taken as joined to it by the drawing and is not compared (status
    ``on_segment``).
    """
    datt = net.attachments.get(dest_id)
    if datt is None or datt.graph_node is None:
        return
    entry = dict(
        destination_id=dest_id,
        status="confirmed" if datt.confirmed else (
            "checked" if datt.alternatives else ("on_segment" if datt.distance_m <= ON_SEGMENT_M else "single_candidate")),
        chosen_edge_id=datt.edge_id, access_leg_m=round(datt.distance_m, 2), alternatives=[],
    )
    res.setdefault("connection_check", {})["destination"] = entry
    if datt.confirmed or not datt.alternatives or not settings.connection_check:
        return
    chosen = res["distance_m"]
    tol_m, ratio = settings.connection_shortcut_tolerance_m, settings.connection_shortcut_ratio
    flagged = False
    for k, (_alt_v, eid2, d2) in enumerate(datt.alternatives, 1):
        tgt = f"destination_alt:{dest_id}#{k}"
        alt = dict(edge_id=eid2, access_leg_m=round(d2, 2), distance_m=None)
        entry["alternatives"].append(alt)
        if tgt not in lengths:
            continue
        alt_dist = describe_path(net, net.G, paths[tgt], profile, settings, nodes_by_id)["distance_m"]
        alt["distance_m"] = alt_dist
        margin = max(tol_m, ratio * max(alt_dist, chosen))
        if alt_dist - chosen > margin:
            alt["finding"] = "chosen_connection_much_shorter"
            flagged = True
            res["warnings"].append(
                f"Connection check required: muster point / safe destination '{res.get('destination_name') or dest_id}' "
                f"connects to the nearest segment {datt.edge_id} ({datt.distance_m:.1f} m away) and the route is "
                f"{chosen:.1f} m, but connecting it to segment {eid2} ({d2:.1f} m away) gives {alt_dist:.1f} m. "
                "The short route may cross a drawing gap – confirm the connection. Result is PROVISIONAL."
            )
        elif chosen - alt_dist > margin:
            # Conservative direction (nearest connection gives the longer route): recorded for review, not flagged.
            alt["finding"] = "chosen_connection_longer_conservative"
    entry["status"] = "review_required" if flagged else "checked"
    if flagged:
        for f in ("connection_check_required", "provisional"):
            if f not in res["flags"]:
                res["flags"].append(f)
        res["connection_check"]["status"] = "review_required"


def summarize(results: list[dict], model: DrawingModel) -> dict:
    ok = [r for r in results if r.get("total_time_s") is not None]
    times = [r["total_time_s"] for r in ok]
    return dict(
        total_locations=len(results),
        total_personnel=sum(r["personnel"] for r in results),
        total_destinations=len(model.destinations),
        available_destinations=sum(1 for d in model.destinations if d.available),
        valid_routes=len(ok),
        no_route=sum(1 for r in results if r.get("total_time_s") is None),
        average_time_s=round(sum(times) / len(times), 1) if times else None,
        max_time_s=round(max(times), 1) if times else None,
        max_distance_m=round(max(r["distance_m"] for r in ok), 1) if ok else None,
        exceeding_criteria=sum(1 for r in results if "exceeds_criteria" in r["flags"]),
        single_route_dependent=sum(1 for r in results if r["single_route_dependent"]),
        provisional=sum(1 for r in results if "provisional" in r["flags"]),
        connection_check_required=sum(1 for r in results if "connection_check_required" in r["flags"]),
        personnel_without_route=sum(r["personnel"] for r in results if r.get("total_time_s") is None),
    )


def calculate(
    model: DrawingModel,
    calibration: Calibration,
    settings: Settings,
    overrides: Optional[Overrides] = None,
    drawing_ref: Optional[dict] = None,
    location_ids: Optional[list[str]] = None,
) -> dict:
    from ..calibration import require_confirmed

    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    net = build_network(model, mpu, settings, ov)
    locs = [l for l in model.locations if (not location_ids or l.id in location_ids) and l.status == "confirmed"]
    results = [route_location(net, l, model, settings, ov, keep_path=True) for l in locs]
    nodes_by_id = {n.id: n for n in model.nodes}
    assumptions = build_assumptions(settings, calibration, net)
    dests = destination_loads(results, model)
    escape = None
    if settings.escape.enabled:
        from . import escape_analysis

        escape = escape_analysis.run(model, mpu, settings, ov, net, results, dests)
        dests = escape.pop("destinations")
        assumptions += escape_assumptions(settings, escape)
    for r in results:
        r.pop("node_path", None)
    summary = summarize(results, model)
    if escape is not None:
        summary.update(
            verdict_pass=escape["verdicts"]["pass"],
            verdict_fail=escape["verdicts"]["fail"],
            verdict_review=escape["verdicts"]["review"],
            verdict_not_assessed=escape["verdicts"]["not_assessed"],
            areas=len(escape["areas"]),
            area_fail=escape["area_verdicts"]["fail"],
            dead_ends=len(escape["dead_ends"]),
            occupied_dead_ends=sum(1 for b in escape["dead_ends"] if b["occupied_by"]),
            single_points_of_failure=len(escape["single_points_of_failure"]),
        )
    cap_warn = [f"Destination '{d['name']}' is assigned {d['assigned']} persons > capacity {d['capacity']}"
                + (f" (includes {d['assigned_from_areas']} from area head counts)" if d.get("assigned_from_areas") else "")
                for d in dests if d["over_capacity"]]
    return dict(
        engine=dict(name=ENGINE_NAME, version=ENGINE_VERSION),
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        drawing=drawing_ref or {},
        model_hash=model_hash(model),
        calibration=calibration.model_dump(),
        settings=settings.model_dump(),
        overrides=dict(
            closed_edges=sorted(ov.closed_edges),
            closed_nodes=sorted(ov.closed_nodes),
            unavailable_destinations=sorted(ov.unavailable_destinations),
        ),
        network=dict(
            nodes=sum(1 for n in nodes_by_id.values() if n.status != "rejected"),
            segments_used=len(net.used_edges),
            segments_excluded=net.excluded_edges,
            proposed_segments_used=sorted(net.proposed_edges & net.used_edges),
            diagnostics=net.diagnostics,
        ),
        warnings=net.warnings + cap_warn,
        assumptions=assumptions,
        summary=summary,
        destinations=dests,
        escape_analysis=escape,
        results=results,
    )


def escape_assumptions(settings: Settings, escape: dict) -> list[str]:
    es = settings.escape
    a = [
        "Escape route analysis (screening definitions, not a compliance check): " + escape["definitions"]["dead_end"],
        "Common path of travel: " + escape["definitions"]["common_path"]
        + f" Merge distance at destinations: {es.independence_merge_m:g} m.",
        "Single point of failure: " + escape["definitions"]["single_point_of_failure"],
    ]
    if escape["areas"]:
        a.append("Area worst case: " + escape["definitions"]["farthest_point"]
                 + f" Spacing: {es.area_sample_step_m:g} m along routes, {es.area_grid_step_m:g} m grid.")
    if es.criteria_sets:
        a.append("Acceptance criteria sets are user inputs: " + "; ".join(
            f"'{c.name}'" for c in es.criteria_sets) + ". EVAQ contains no regulatory values.")
    v = settings.vertical
    a.append(f"Ladders: {v.ladder_use.replace('_', ' ')}"
             + (f" (route choice weight x{v.ladder_penalty_factor:g})" if v.ladder_use == "last_resort" else "")
             + f", direction {'down only' if v.ladder_direction == 'down_only' else 'both ways'}, "
             f"{v.ladder_transfer_s:g} s transfer time per ladder; never used by mobility-impaired or assisted persons.")
    return a


def destination_loads(results: list[dict], model: DrawingModel) -> list[dict]:
    """Personnel assigned to each destination by the free-flow routes, against its capacity."""
    load: dict[str, int] = {}
    for r in results:
        if r.get("destination_id") and r.get("total_time_s") is not None:
            load[r["destination_id"]] = load.get(r["destination_id"], 0) + r["personnel"]
    out = []
    for d in model.destinations:
        n = load.get(d.id, 0)
        out.append(dict(destination_id=d.id, name=d.name, assigned=n, capacity=d.capacity,
                        remaining_capacity=(d.capacity - n) if d.capacity is not None else None,
                        utilisation_pct=round(100.0 * n / d.capacity, 1) if d.capacity else None,
                        over_capacity=d.capacity is not None and n > d.capacity))
    return out


def _capacity_warnings(results: list[dict], model: DrawingModel) -> list[str]:
    return [f"Destination '{d['name']}' is assigned {d['assigned']} persons > capacity {d['capacity']}"
            for d in destination_loads(results, model) if d["over_capacity"]]


def build_assumptions(settings: Settings, cal: Calibration, net: Network) -> list[str]:
    a = [
        f"Distances derived from confirmed drawing calibration ({cal.method}, {cal.metres_per_unit:.6f} m per page unit, "
        f"confidence {cal.confidence}).",
        "Travel time per segment = segment travel distance / applicable movement speed; segment times are summed.",
        "Stair travel distance is measured along the pitch: √(plan length² + rise²) unless a measured length is entered.",
        f"Route optimisation objective: minimum estimated {'travel time' if settings.objective == 'time' else 'distance'}.",
        f"Destination selection: {'nearest available valid destination' if settings.destination_mode == 'nearest' else 'user-assigned destination (nearest used if unavailable)'}.",
        f"Starting locations and destinations connect to the route network by an access leg whose walked length is ≤ {settings.snap_tolerance_m:g} m. The leg is straight when clear; otherwise it walks around obstacle and restricted zones and around walls and building outlines, passing only through marked doors (door gap snap {settings.access.door_gap_snap_m:g} m, wall thickness {settings.access.wall_thickness_m:g} m). A point with no such leg is reported as having no clear access.",
        "Every route segment is checked against obstacle and restricted zones on its level; segments passing through "
        "one are excluded unless confirmed by the engineer.",
        "Where a starting location or a destination lies within the snap tolerance of more than one segment, the route "
        "via each connection is compared; much shorter routes via the nearest connection are flagged PROVISIONAL "
        "(possible drawing gap).",
        "Only confirmed route segments are used." if not settings.include_proposed else
        "Unverified (proposed) segments permitted – affected results are flagged PROVISIONAL and are not final engineering results.",
        "Escape-arrow directions are respected." if settings.respect_direction else "Segment direction restrictions ignored.",
        "Movement speeds are user-configurable engineering inputs, not regulatory criteria.",
        "Individual free-flow travel times exclude congestion and queuing; see evacuation simulation for population effects.",
    ]
    if settings.conditions.profile_override:
        a.append(f"All personnel evaluated with the '{settings.conditions.profile_override}' speed profile.")
    if settings.conditions.reduced_visibility:
        a.append(f"Reduced-visibility speed factor {settings.conditions.visibility_factor:g} applied to all segments.")
    pre = pre_movement_delays(settings)
    if settings.response.enabled:
        r = settings.response
        a.append("Response time line (from the start of the release, t = 0): detection "
                 f"{r.detection_s:g} s, alarm {r.alarm_s:g} s, pre-movement per person category ("
                 + ", ".join(f"{p.category} {p.pre_movement_s:g} s" for p in r.pre_movement)
                 + (", " if r.pre_movement else "") + f"other categories {r.default_pre_movement_s:g} s). "
                 "These replace the older reaction/alarm/decision/PPE allowances, which are not added again.")
        if settings.delays.include_pre_movement:
            a.append("The older pre-movement allowances are switched on but ignored because the response time line "
                     "is enabled (no double counting).")
        extra = [(l, v) for l, v in pre if l not in ("Detection", "Alarm") and not l.startswith("Pre-movement (")]
        if extra:
            a.append("Additional delays included: " + ", ".join(f"{l} {v:g} s" for l, v in extra) + ".")
    elif pre:
        a.append("Additional delays included: " + ", ".join(f"{l} {v:g} s" for l, v in pre) + ".")
    else:
        a.append("No pre-movement (alarm, reaction, decision) allowance included.")
    if settings.delays.door_opening_s:
        a.append(f"Door/gate opening delay {settings.delays.door_opening_s:g} s per door passed.")
    return a


# ---------------------------------------------------------------------------
# Heatmap & point queries
# ---------------------------------------------------------------------------


def heatmap(model: DrawingModel, calibration: Calibration, settings: Settings, overrides: Optional[Overrides] = None,
            category: str = "normal", include_pre_movement: bool = False) -> dict:
    """Travel time to the nearest available destination along every walkable segment.

    Values exist only on the verified route network – never in open or
    non-walkable areas.
    """
    from ..calibration import require_confirmed

    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    net = build_network(model, mpu, settings, ov)
    profile = resolve_profile(category, settings)
    w = _weight_fn(net, profile, settings, category=category)
    sources = [
        f"destination:{d.id}"
        for d in model.destinations
        if d.available and d.id not in ov.unavailable_destinations and f"destination:{d.id}" in net.G
        and destination_allowed(d, profile.id, category)
    ]
    excluded_inaccessible = [
        d.id for d in model.destinations
        if d.available and d.id not in ov.unavailable_destinations and not destination_allowed(d, profile.id, category)
    ]
    pre = sum(v for _, v in pre_movement_delays(settings, category)) if include_pre_movement else 0.0
    R = net.G.reverse(copy=False)

    def rw(u, v, d):  # reversed view: arc v->u in G
        return w(v, u, d)

    tnode = nx.multi_source_dijkstra_path_length(R, sources, weight=rw) if sources else {}
    step_units = max(settings.heat_step_m / mpu, 1e-6)
    out = []
    done = set()
    for u, v, d in net.G.edges(data=True):
        if d.get("connector") or (v, u) in done:
            continue
        done.add((u, v))
        geom = d["geom"]
        L = sum(math.dist(geom[i], geom[i + 1]) for i in range(len(geom) - 1))
        n = max(1, int(L / step_units))
        c_uv = w(u, v, d)
        back = net.G.edges[v, u] if net.G.has_edge(v, u) else None
        c_vu = w(v, u, back) if back is not None else None
        pts, vals = [], []
        for i in range(n + 1):
            f = i / n
            p = _interp(geom, f * L)
            cands = []
            if c_uv is not None and v in tnode:
                cands.append(tnode[v] + (1 - f) * c_uv)
            if c_vu is not None and u in tnode:
                cands.append(tnode[u] + f * c_vu)
            pts.append([round(p[0], 2), round(p[1], 2)])
            vals.append(round(min(cands) + pre, 1) if cands else None)
        out.append(dict(edge_id=d["edge_id"], level=net.level_of.get(u, "L0"), points=pts, values=vals,
                        directed=back is None, provisional=bool(d.get("provisional"))))
    finite = [x for s in out for x in s["values"] if x is not None]
    provisional_segments = sorted({s_["edge_id"] for s_ in out if s_["provisional"]})
    provisional = bool(provisional_segments) or bool(net.proposed_edges & net.used_edges)
    warnings = list(net.warnings)
    if provisional:
        warnings.insert(0, "PROVISIONAL – heatmap includes unverified (proposed) route segments: "
                           + ", ".join(provisional_segments[:10]) + ("…" if len(provisional_segments) > 10 else ""))
    if excluded_inaccessible:
        warnings.append(f"Destinations not accessible for '{profile.id}' personnel excluded: " + ", ".join(excluded_inaccessible))
    if not sources:
        warnings.append(f"No available destination is accessible and connected for '{profile.id}' personnel – "
                        "no travel times shown")
    return dict(
        category=profile.id,
        requested_category=category,
        include_pre_movement=include_pre_movement,
        bands=[b.model_dump() for b in settings.heat_bands],
        segments=out,
        max_s=max(finite) if finite else None,
        unreachable_samples=sum(1 for s in out for x in s["values"] if x is None),
        destinations_used=[x.split(":", 1)[1] for x in sources],
        destinations_excluded_inaccessible=excluded_inaccessible,
        provisional=provisional,
        provisional_segments=provisional_segments,
        model_hash=model_hash(model),
        warnings=warnings,
    )


def _interp(geom, s):
    acc = 0.0
    for i in range(len(geom) - 1):
        L = math.dist(geom[i], geom[i + 1])
        if acc + L >= s and L > 0:
            t = (s - acc) / L
            return (geom[i][0] + (geom[i + 1][0] - geom[i][0]) * t, geom[i][1] + (geom[i + 1][1] - geom[i][1]) * t)
        acc += L
    return geom[-1]


def route_from_point(model: DrawingModel, calibration: Calibration, settings: Settings, x: float, y: float,
                     level: str = "L0", category: str = "normal", overrides: Optional[Overrides] = None) -> dict:
    probe = Location(id="__probe__", name="Selected point", x=x, y=y, level=level, personnel=1, category=category)
    m = model.model_copy(deep=True)
    m.locations = [probe]
    run = calculate(m, calibration, settings, overrides)
    return run["results"][0]
