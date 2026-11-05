"""Population evacuation model with congestion (mesoscopic, time-stepped).

Each person follows the free-flow optimal route of their starting location.
Movement interactions are represented with configurable hydraulic-model
relationships (SFPE-style):

* Effective width  We = clear width − 2 × boundary layer
* Speed–density    S  = k (1 − 0.266 D)   [m/s],  D = persons / (L × We)  [p/m²]
* Specific flow    Fs = S × D, capped at a configurable maximum [p/s/m]
* Flow capacity    Fc = Fs,max × We  [p/s] at the entry of every segment and
  at every door / gate; persons that cannot enter queue FIFO.

Streams from different locations merge naturally where routes share segments.
Outputs distinguish:

1. individual free-flow travel time (from the routing engine),
2. individual time with modelled congestion (this simulation),
3. total population clearance time.
"""
from __future__ import annotations

import math
from collections import defaultdict, deque
from typing import Optional

from ..calibration import require_confirmed
from ..models import Calibration, DrawingModel, Settings
from .network import Overrides, build_network
from .routing import route_location
from .timing import arc_cost, pre_movement_delays, resolve_profile

INF = float("inf")


def _effective_width(kind: str, width: Optional[float], cs) -> tuple[float, float]:
    if kind == "stair":
        w = width or cs.default_width_stair_m
        return w, max(0.3, w - 2 * cs.boundary_layer_stair_m)
    if kind == "ladder":
        w = width or cs.default_width_ladder_m
        return w, w
    w = width or cs.default_width_walkway_m
    return w, max(0.3, w - 2 * cs.boundary_layer_corridor_m)


def simulate(model: DrawingModel, calibration: Calibration, settings: Settings,
             overrides: Optional[Overrides] = None) -> dict:
    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    cs = settings.congestion
    net = build_network(model, mpu, settings, ov)
    G = net.G
    nodes = {n.id: n for n in model.nodes}

    pre = sum(v for _, v in pre_movement_delays(settings)) if cs.include_pre_movement else 0.0

    # ---- routes -----------------------------------------------------------
    persons = []
    loc_info = {}
    excluded_people = 0
    arcs: dict[tuple, dict] = {}
    for order, loc in enumerate(model.locations):
        r = route_location(net, loc, model, settings, ov, with_alternatives=False, keep_path=True)
        start = loc.start_delay_s + pre + order * cs.stagger_interval_s
        free = r.get("total_time_s")
        loc_info[loc.id] = dict(
            location_id=loc.id, name=loc.name, personnel=loc.personnel, status=r["status"],
            destination_id=r.get("destination_id"), destination_name=r.get("destination_name"),
            free_flow_travel_s=r.get("travel_time_s"),
            free_flow_total_s=(round(free - r.get("pre_movement_s", 0) + start, 2) if free is not None else None),
            start_time_s=round(start, 2), arrivals=[],
        )
        if "node_path" not in r:
            excluded_people += loc.personnel
            continue
        profile = resolve_profile(loc.category, settings)
        path = r["node_path"]
        route = []
        for u, v in zip(path, path[1:]):
            d = G.edges[u, v]
            c = arc_cost(d, profile, settings)
            key = (u, v)
            if key not in arcs:
                w, we = _effective_width(d["kind"], d.get("width_m"), cs)
                if d.get("connector"):
                    cap = INF
                elif d["kind"] == "ladder":
                    cap = cs.ladder_flow_pps
                elif d["kind"] == "stair":
                    cap = cs.max_specific_flow_stair * we
                else:
                    cap = cs.max_specific_flow_corridor * we
                head = d.get("head", v)
                hn = nodes.get(head)
                door_cap = None
                if hn is not None and hn.type in ("door", "gate"):
                    dw = hn.width_m or cs.default_width_door_m
                    door_cap = cs.max_specific_flow_door * max(0.3, dw - 2 * cs.boundary_layer_door_m)
                arcs[key] = dict(
                    edge_id=d["edge_id"], kind=d["kind"], width_m=w, eff_width_m=we, capacity_pps=cap,
                    length_m=max(c.distance_m, 1e-3), door=head if door_cap else None, door_capacity_pps=door_cap,
                    k=cs.k_stair if d["kind"] == "stair" else cs.k_corridor, connector=bool(d.get("connector")),
                    label=d.get("label", ""),
                )
            move_t = c.walk_time_s + c.vertical_time_s
            route.append(dict(key=key, free_speed=(c.distance_m / move_t) if move_t > 1e-9 else 1e3,
                              dwell=c.delay_s))
        for _ in range(loc.personnel):
            persons.append(dict(loc=loc.id, route=route, idx=0, s=0.0, state="start", t_ready=start, arrival=None,
                                dest=r["destination_id"]))

    # ---- simulation ---------------------------------------------------------
    dt = cs.dt_s
    tokens = {k: 1.0 for k in arcs}
    door_tokens = {a["door"]: 1.0 for a in arcs.values() if a["door"]}
    door_cap = {a["door"]: a["door_capacity_pps"] for a in arcs.values() if a["door"]}
    queues: dict[tuple, deque] = defaultdict(deque)
    on_arc: dict[tuple, int] = defaultdict(int)
    stats = {k: dict(max_queue=0, wait_ps=0.0, entered=0, peak_flow=0.0, first_entry=None, last_entry=None) for k in arcs}
    entries_window: dict[tuple, deque] = defaultdict(deque)
    timeline = []
    t = 0.0
    remaining = len(persons)
    next_sample = 0.0
    arrived = 0
    while remaining > 0 and t <= cs.max_time_s:
        # refill flow capacity
        for k, a in arcs.items():
            cap = a["capacity_pps"]
            tokens[k] = INF if math.isinf(cap) else min(tokens[k] + cap * dt, max(1.0, cap * dt))
        for dn, c in door_cap.items():
            door_tokens[dn] = min(door_tokens[dn] + c * dt, max(1.0, c * dt))
        # release persons whose start / dwell time has elapsed into queues
        for p in persons:
            if p["state"] in ("start", "dwell") and p["t_ready"] <= t + 1e-9:
                key = p["route"][p["idx"]]["key"]
                queues[key].append(p)
                p["state"] = "queued"
                p["q_since"] = t
        # admit from queues (FIFO)
        for key, q in queues.items():
            a = arcs[key]
            while q:
                if tokens[key] < 1.0:
                    break
                dn = _prev_door(q[0], arcs)
                if dn and door_tokens[dn] < 1.0:
                    break
                p = q.popleft()
                tokens[key] -= 0 if math.isinf(tokens[key]) else 1.0
                if dn:
                    door_tokens[dn] -= 1.0
                st = stats[key]
                st["wait_ps"] += t - p["q_since"]
                st["entered"] += 1
                st["first_entry"] = t if st["first_entry"] is None else st["first_entry"]
                st["last_entry"] = t
                entries_window[key].append(t)
                p["state"] = "moving"
                p["s"] = 0.0
                on_arc[key] += 1
            st = stats[key]
            st["max_queue"] = max(st["max_queue"], len(q))
            w = entries_window[key]
            while w and w[0] < t - 10.0:
                w.popleft()
            if w:
                st["peak_flow"] = max(st["peak_flow"], len(w) / 10.0)
        # move
        for p in persons:
            if p["state"] != "moving":
                continue
            seg = p["route"][p["idx"]]
            key = seg["key"]
            a = arcs[key]
            v = seg["free_speed"]
            if cs.use_density_speed and not a["connector"] and a["kind"] != "ladder":
                D = on_arc[key] / (a["length_m"] * a["eff_width_m"])
                if D > 0.54:
                    v = min(v, max(0.05, a["k"] * (1 - 0.266 * D)))
            p["s"] += v * dt
            if p["s"] >= a["length_m"]:
                on_arc[key] -= 1
                overshoot = (p["s"] - a["length_m"]) / v
                p["idx"] += 1
                if p["idx"] >= len(p["route"]):
                    p["state"] = "done"
                    p["arrival"] = t + dt - overshoot + seg["dwell"]
                    remaining -= 1
                    arrived += 1
                else:
                    p["state"] = "dwell"
                    p["t_ready"] = t + dt - overshoot + seg["dwell"]
        t += dt
        if t >= next_sample:
            timeline.append(dict(t=round(t, 1), evacuated=arrived, remaining=remaining))
            next_sample += 5.0

    unfinished = remaining
    for p in persons:
        if p["arrival"] is not None:
            loc_info[p["loc"]]["arrivals"].append(p["arrival"])

    loc_results = []
    for li in loc_info.values():
        arr = li.pop("arrivals")
        if arr:
            li["congested_mean_s"] = round(sum(arr) / len(arr), 1)
            li["congested_max_s"] = round(max(arr), 1)
            li["congested_first_s"] = round(min(arr), 1)
            if li["free_flow_total_s"] is not None:
                li["congestion_delay_s"] = round(li["congested_max_s"] - li["free_flow_total_s"], 1)
        loc_results.append(li)

    bottlenecks = []
    for k, st in stats.items():
        a = arcs[k]
        if a["connector"] or st["entered"] == 0:
            continue
        cap = a["capacity_pps"] if not a["door"] else min(a["capacity_pps"], a["door_capacity_pps"])
        bottlenecks.append(dict(
            edge_id=a["edge_id"], kind=a["kind"], label=a["label"], door=a["door"], width_m=round(a["width_m"], 2),
            effective_width_m=round(a["eff_width_m"], 2), capacity_pps=round(cap, 3) if not math.isinf(cap) else None,
            persons=st["entered"], max_queue=st["max_queue"], total_wait_person_s=round(st["wait_ps"], 1),
            mean_wait_s=round(st["wait_ps"] / st["entered"], 1), peak_flow_pps=round(st["peak_flow"], 2),
            min_passage_time_s=round(st["entered"] / cap, 1) if cap and not math.isinf(cap) else None,
            queue_formed=st["max_queue"] > 0,
        ))
    bottlenecks.sort(key=lambda b: -b["total_wait_person_s"])

    dest_load = defaultdict(int)
    for p in persons:
        if p["arrival"] is not None:
            dest_load[p["dest"]] += 1
    dest_report = []
    for d in model.destinations:
        n = dest_load.get(d.id, 0)
        dest_report.append(dict(destination_id=d.id, name=d.name, persons=n, capacity=d.capacity,
                                over_capacity=d.capacity is not None and n > d.capacity))

    arrivals = [p["arrival"] for p in persons if p["arrival"] is not None]
    warnings = list(net.warnings)
    if unfinished:
        warnings.append(f"{unfinished} persons had not reached a destination within {cs.max_time_s:g} s")
    if excluded_people:
        warnings.append(f"{excluded_people} persons excluded – no viable route from their starting location")
    for d in dest_report:
        if d["over_capacity"]:
            warnings.append(f"Destination '{d['name']}' receives {d['persons']} persons > capacity {d['capacity']}")
    free_max = max((li["free_flow_total_s"] for li in loc_results if li["free_flow_total_s"] is not None), default=None)
    return dict(
        model="mesoscopic hydraulic flow model (speed–density, specific-flow capacity, FIFO queues)",
        parameters=cs.model_dump(),
        population=len(persons),
        evacuated=len(arrivals),
        excluded_persons=excluded_people,
        clearance_time_s=round(max(arrivals), 1) if arrivals else None,
        free_flow_max_s=free_max,
        mean_arrival_s=round(sum(arrivals) / len(arrivals), 1) if arrivals else None,
        timeline=timeline,
        locations=loc_results,
        bottlenecks=bottlenecks,
        destinations=dest_report,
        warnings=warnings,
    )


def _prev_door(p, arcs) -> Optional[str]:
    """Door node the person is passing when entering the current arc (= head of previous arc)."""
    if p["idx"] == 0:
        return None
    prev = arcs[p["route"][p["idx"] - 1]["key"]]
    return prev["door"]
