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

Timing (Phase 1 integrity rework): every person carries an exact clock.
Movement left over when a segment ends is carried into the next segment
within the same time step, and segment entries are scheduled at exact times
(``entry = max(ready, next free slot of the link, next free slot of the
door)``), so results do not depend on how a walkway is subdivided and converge
as the time step is reduced. The time step only controls how often the
crowd density (and so walking speed) is re-evaluated. Density is evaluated
over whole *links* – chains of segments joined at plain pass-through nodes
with the same kind and width – not over individual drawing segments.

Queue space (open items pass): a person who has finished a link and waits
to enter the next one still stands on the link they came from. Each link can
hold at most ``floor(length × effective width × jam density)`` persons (at
least one). A person may enter a link only while it has room at the moment of
entry; otherwise they wait at the end of their own link, which in turn fills
up and blocks the junction behind it (spill-back). Space freed by a person
leaving a link becomes available at the exact time they leave, so the
time-step and segment-split independence of the Phase 1 timing is kept. The
density used for walking speed is unchanged (persons walking on the link),
so results are identical to the earlier model whenever no link fills up.
Storage is counted per direction of travel; counter-flow on the same walkway
is not combined.

Phase 4 additions (all off unless asked for, so earlier results are unchanged):

* per-person parameters (start time, speed factor, head count) for the
  uncertainty runs,
* scenario routes and a hazard field: routes come from the time-dependent
  scenario routing, and anybody who enters a segment after the hazard has
  reached it is counted as "caught by the hazard",
* the Phase 4 response time line (detection + alarm + pre-movement per person
  category) sets each person's start when it is enabled,
* congestion-based (dynamic) rerouting: a person about to join a link whose
  expected entry wait is above a threshold compares the remaining route with
  the best alternative, using the waits known at that moment, and switches
  when the alternative saves more than the threshold (limited number of
  switches per person). Waits are evaluated at exact clock times, so the
  segment-split and time-step independence is kept.

Everybody is accounted for: persons without a viable route are reported as
stranded, and a total clearance time is only given when everybody reached a
destination.
Outputs distinguish:

1. individual free-flow travel time (from the routing engine),
2. individual time with modelled congestion (this simulation),
3. total population clearance time.
"""
from __future__ import annotations

import bisect
import heapq
import math
from collections import defaultdict
from typing import Optional

from ..calibration import require_confirmed
from ..models import Calibration, DrawingModel, Settings
from .network import Overrides, build_network
from .routing import route_location
from .timing import MOBILITY_LIMITED, arc_cost, pre_movement_delays, resolve_profile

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


def _make_arc(d: dict, c, cs, nodes) -> dict:
    w, we = _effective_width(d["kind"], d.get("width_m"), cs)
    if d.get("connector"):
        cap = INF
    elif d["kind"] == "ladder":
        cap = cs.ladder_flow_pps
    elif d["kind"] == "stair":
        cap = cs.max_specific_flow_stair * we
    else:
        cap = cs.max_specific_flow_corridor * we
    head = d.get("head")
    hn = nodes.get(head) if head else None
    door_cap = None
    if hn is not None and hn.type in ("door", "gate"):
        dw = hn.width_m or cs.default_width_door_m
        door_cap = cs.max_specific_flow_door * max(0.3, dw - 2 * cs.boundary_layer_door_m)
    return dict(
        edge_id=d["edge_id"], kind=d["kind"], width_m=w, eff_width_m=we, capacity_pps=cap,
        length_m=max(c.distance_m if c is not None else d["plan_len_m"], 1e-3), door=head if door_cap else None,
        door_capacity_pps=door_cap,
        k=cs.k_stair if d["kind"] == "stair" else cs.k_corridor, connector=bool(d.get("connector")),
        label=d.get("label", ""),
    )


def location_start_s(loc, settings: Settings) -> float:
    """Start of movement for a location, excluding any stagger (seconds from t = 0)."""
    cs = settings.congestion
    if settings.response.enabled:
        pre = sum(v for _, v in pre_movement_delays(settings, loc.category))
    else:
        pre = sum(v for _, v in pre_movement_delays(settings)) if cs.include_pre_movement else 0.0
    return loc.start_delay_s + pre


def simulate(model: DrawingModel, calibration: Calibration, settings: Settings,
             overrides: Optional[Overrides] = None, *, routes: Optional[dict] = None,
             person_params: Optional[dict] = None, hazard=None, net=None) -> dict:
    """Run the crowd simulation.

    ``routes``        – optional {location id: route result with node_path} (scenario routes)
    ``person_params`` – optional {location id: [{"start_s": .., "speed_factor": ..}, ...]}; the list length is
                        the head count used for that location (uncertainty runs)
    ``hazard``        – optional engine.hazard.HazardField; persons entering a segment the hazard has
                        reached are counted as caught by the hazard
    """
    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    cs = settings.congestion
    if net is None:
        net = build_network(model, mpu, settings, ov)
    G = net.G
    nodes = {n.id: n for n in model.nodes}
    rr = settings.rerouting

    # ---- routes -----------------------------------------------------------
    persons = []
    profiles: dict = {}
    no_ladder: dict = {}

    def _seg(key, c):
        move_t = c.walk_time_s + c.vertical_time_s
        return dict(key=key, free_speed=(c.distance_m / move_t) if move_t > 1e-9 else 1e3, dwell=c.delay_s)

    loc_info = {}
    excluded_people = 0
    provisional_locs: list[str] = []
    planned_dest: dict[str, int] = defaultdict(int)
    arcs: dict[tuple, dict] = {}
    for order, loc in enumerate([l for l in model.locations if l.status == "confirmed"]):
        if routes is not None and loc.id in routes:
            r = routes[loc.id]
        else:
            r = route_location(net, loc, model, settings, ov, with_alternatives=False, keep_path=True)
        start = location_start_s(loc, settings) + order * cs.stagger_interval_s
        free = r.get("total_time_s")
        loc_info[loc.id] = dict(
            location_id=loc.id, name=loc.name, personnel=loc.personnel, status=r["status"],
            destination_id=r.get("destination_id"), destination_name=r.get("destination_name"),
            free_flow_travel_s=r.get("travel_time_s"),
            free_flow_total_s=(round(free - r.get("pre_movement_s", 0) + start - r.get("start_offset_s", 0.0), 2)
                               if free is not None else None),
            start_time_s=round(start, 2), arrivals=[], flags=list(r.get("flags", [])),
        )
        if "provisional" in r.get("flags", []):
            provisional_locs.append(loc.id)
        pp = (person_params or {}).get(loc.id)
        head_count = len(pp) if pp is not None else loc.personnel
        loc_info[loc.id]["personnel"] = head_count
        if "node_path" not in r:
            excluded_people += head_count
            loc_info[loc.id]["stranded"] = head_count
            loc_info[loc.id]["reason"] = "; ".join(w for w in r.get("warnings", []) if w) or r["status"]
            continue
        planned_dest[r["destination_id"]] += head_count
        profile = resolve_profile(loc.category, settings)
        profiles[loc.id] = profile
        no_ladder[loc.id] = loc.category in MOBILITY_LIMITED or profile.id in MOBILITY_LIMITED
        path = r["node_path"]
        route = []
        for u, v in zip(path, path[1:]):
            d = G.edges[u, v]
            c = arc_cost(d, profile, settings)
            key = (u, v)
            if key not in arcs:
                arcs[key] = _make_arc(dict(d, head=d.get("head", v)), c, cs, nodes)
            route.append(_seg(key, c))
        if pp is None:
            pp = [dict(start_s=None, speed_factor=1.0)] * loc.personnel
        for prm in pp:
            st = start if prm.get("start_s") is None else prm["start_s"] + order * cs.stagger_interval_s
            persons.append(dict(loc=loc.id, route=route, idx=0, s=0.0, state="ready", clock=st, arrival=None,
                                dest=r["destination_id"], ready_since=st, on=None,
                                vf=float(prm.get("speed_factor", 1.0)), switches=0, caught=None))
        if pp and any(prm.get("start_s") is not None for prm in pp):
            starts = [prm["start_s"] + order * cs.stagger_interval_s for prm in pp if prm.get("start_s") is not None]
            loc_info[loc.id]["start_time_s"] = round(min(starts), 2)

    # ---- dynamic rerouting: every arc of the network is a candidate --------------
    allowed_dest: dict[str, set] = {}
    if rr.enabled:
        from .routing import destination_allowed

        for loc in model.locations:
            if loc.id not in profiles:
                continue
            prof = profiles[loc.id]
            ok = set()
            for dd in model.destinations:
                if not dd.available or dd.id in ov.unavailable_destinations:
                    continue
                if not destination_allowed(dd, prof.id, loc.category):
                    continue
                if hazard is not None and not hazard.destination_usable(dd.id):
                    continue
                ok.add(f"destination:{dd.id}")
            if settings.destination_mode == "assigned" and loc.assigned_destination \
                    and f"destination:{loc.assigned_destination}" in ok:
                ok = {f"destination:{loc.assigned_destination}"}
            allowed_dest[loc.id] = ok
        for u, v, d in G.edges(data=True):
            if (u, v) not in arcs:
                c0 = arc_cost(d, next(iter(profiles.values())) if profiles else resolve_profile("normal", settings),
                              settings)
                arcs[(u, v)] = _make_arc(dict(d, head=d.get("head", v)), c0, cs, nodes)

    # ---- links: chains of arcs through plain pass-through nodes -------------
    link_of = _build_links(G, arcs, nodes)
    rerouted_persons = 0
    switches_total = 0
    links: dict[tuple, dict] = {}
    for k, a in arcs.items():
        lk = link_of[k]
        L = links.setdefault(lk, dict(arcs=[], length_m=0.0, eff_width_m=a["eff_width_m"], first=lk))
        L["arcs"].append(k)
        L["length_m"] += a["length_m"]
        L["eff_width_m"] = min(L["eff_width_m"], a["eff_width_m"])
    entry_door: dict[tuple, str] = {}

    def _annotate(route, i0=0, prev_link=None, prev_key=None):
        for i in range(i0, len(route)):
            seg = route[i]
            lk = link_of[seg["key"]]
            seg["link"] = lk
            seg["entry"] = lk != prev_link
            pk = route[i - 1]["key"] if i > i0 else prev_key
            seg["door"] = arcs[pk]["door"] if pk is not None else None
            if seg["entry"] and seg["door"]:
                entry_door[lk] = seg["door"]
            prev_link = lk

    seen_routes = set()
    for p in persons:
        if id(p["route"]) not in seen_routes:
            seen_routes.add(id(p["route"]))
            _annotate(p["route"])

    def _reroute(p, c):
        """Return a new remaining route for person p at time c, or None to keep the current one."""
        i = p["idx"]
        u0 = p["route"][i]["key"][0]
        prof = profiles[p["loc"]]
        targets = allowed_dest.get(p["loc"], set())
        if not targets:
            return None

        def entry_wait(lk, t):
            return max(0.0, next_free_link[lk] - t)

        # remaining cost of the current route with the waits known now
        t = c
        prev = None
        for seg in p["route"][i:]:
            if seg["entry"] and seg["link"] != prev:
                t += entry_wait(seg["link"], t)
            t += arcs[seg["key"]]["length_m"] / (seg["free_speed"] * p["vf"]) + seg["dwell"]
            prev = seg["link"]
        current = t
        # best alternative: earliest-arrival search with the known entry waits (and the hazard, if any)
        best = {u0: c}
        back = {}
        hq = [(c, u0)]
        done = set()
        prev_link_at = {u0: link_of[p["route"][i - 1]["key"]] if i > 0 else None}
        goal = None
        while hq:
            tu, u = heapq.heappop(hq)
            if u in done:
                continue
            done.add(u)
            if u in targets:
                goal = u
                break
            for v in G.successors(u):
                d = G.edges[u, v]
                cst = arc_cost(d, prof, settings)
                if cst is None:
                    continue
                if d.get("kind") == "ladder" and no_ladder[p["loc"]]:
                    continue
                lk = link_of.get((u, v))
                if lk is None:
                    continue
                te = tu
                if lk != prev_link_at.get(u):
                    te += entry_wait(lk, tu)
                if hazard is not None and te >= hazard.latest_entry(u, v, prof, settings):
                    continue
                move = cst.walk_time_s + cst.vertical_time_s
                tv = te + move / p["vf"] + cst.delay_s
                if tv < best.get(v, INF) - 1e-12:
                    best[v] = tv
                    back[v] = u
                    prev_link_at[v] = lk
                    heapq.heappush(hq, (tv, v))
        if goal is None or best[goal] >= current - rr.threshold_s:
            return None
        path = [goal]
        while path[-1] != u0:
            path.append(back[path[-1]])
        path.reverse()
        new = [_seg((a, b), arc_cost(G.edges[a, b], prof, settings)) for a, b in zip(path, path[1:])]
        return new, goal

    # ---- simulation ---------------------------------------------------------
    dt = cs.dt_s
    next_free_link: dict[tuple, float] = defaultdict(lambda: -INF)
    next_free_door: dict[str, float] = defaultdict(lambda: -INF)
    door_cap = {a["door"]: a["door_capacity_pps"] for a in arcs.values() if a["door"]}
    on_link: dict[tuple, int] = defaultdict(int)
    stats = {lk: dict(max_queue=0, wait_ps=0.0, entered=0, entries=[], max_occ=0, space_blocked=0, space_wait_ps=0.0,
                      first_full=None, full_until=None, max_waiting_end=0) for lk in links}
    # ---- queue space: storage per link, occupancy and known release times ----
    storage: dict[tuple, float] = {}
    for lk, L in links.items():
        a0 = arcs[L["first"]]
        if a0["connector"] or not cs.model_queue_space or cs.jam_density_ppm2 <= 0:
            storage[lk] = INF
        else:
            storage[lk] = max(1, math.floor(L["length_m"] * L["eff_width_m"] * cs.jam_density_ppm2 + 1e-9))
        L["storage"] = storage[lk]
    occ: dict[tuple, int] = defaultdict(int)  # persons on the link (walking or waiting at its end) or reserved
    rel: dict[tuple, list] = defaultdict(list)  # sorted known times at which occupants leave the link
    blocked: dict[tuple, list] = defaultdict(list)  # persons waiting for space on a link (FIFO)
    t = 0.0
    active = list(range(len(persons)))
    arrivals_all: list[float] = []
    seq = 0
    while active and t < cs.max_time_s - 1e-9:
        t_end = min(t + dt, cs.max_time_s)
        dens = dict(on_link)  # density snapshot at the start of the step
        # releases that have happened: free the space for good
        for lk in list(rel):
            r = rel[lk]
            k = bisect.bisect_right(r, t + 1e-12)
            if k:
                occ[lk] -= k
                del r[:k]
        heap = []
        for i in active:
            heap.append((persons[i]["clock"], seq, i))
            seq += 1
        heapq.heapify(heap)
        still: list[int] = []
        waiting: dict[tuple, int] = defaultdict(int)
        blocked.clear()

        def release(lk, when):
            """An occupant leaves link ``lk`` at ``when``: record it and let people blocked on it try again."""
            nonlocal seq
            if lk is None or math.isinf(storage[lk]):
                return
            bisect.insort(rel[lk], when)
            for j in blocked.pop(lk, []):
                heapq.heappush(heap, (persons[j]["clock"], seq, j))
                seq += 1

        while heap:
            c, _, i = heapq.heappop(heap)
            p = persons[i]
            if c >= t_end - 1e-12:
                still.append(i)
                continue
            seg = p["route"][p["idx"]]
            key = seg["key"]
            a = arcs[key]
            if p["state"] == "ready":
                if rr.enabled and seg["entry"] and p["switches"] < rr.max_switches \
                        and max(0.0, next_free_link[seg["link"]] - c) > rr.threshold_s:
                    alt = _reroute(p, c)
                    if alt is not None:
                        new, goal = alt
                        i0 = p["idx"]
                        p["route"] = p["route"][:i0] + new
                        prev_lk = p["route"][i0 - 1]["link"] if i0 > 0 else None
                        prev_key = p["route"][i0 - 1]["key"] if i0 > 0 else None
                        _annotate(p["route"], i0, prev_lk, prev_key)
                        p["dest"] = goal.split(":", 1)[1]
                        if p["switches"] == 0:
                            rerouted_persons += 1
                        p["switches"] += 1
                        switches_total += 1
                        seg = p["route"][p["idx"]]
                        key = seg["key"]
                        a = arcs[key]
                e = c
                if seg["entry"]:
                    cap = arcs[links[seg["link"]]["first"]]["capacity_pps"]
                    e = max(e, next_free_link[seg["link"]])
                dn = seg["door"]
                if dn:
                    e = max(e, next_free_door[dn])
                e_flow = e
                tgt = seg["link"] if seg["entry"] else None
                if tgt is not None and not math.isinf(storage[tgt]):
                    need = occ[tgt] - int(storage[tgt]) + 1  # releases needed before entry
                    if need > 0:
                        r = rel[tgt]
                        if len(r) < need:
                            # the link is full and nobody on it has a known leaving time yet
                            blocked[tgt].append(i)
                            st = stats[tgt]
                            if st["first_full"] is None:
                                st["first_full"] = c
                            continue
                        e = max(e, r[need - 1])
                if e >= t_end - 1e-12:
                    waiting[seg["link"]] += 1
                    still.append(i)
                    continue
                if seg["entry"]:
                    next_free_link[seg["link"]] = e + (0.0 if math.isinf(cap) else 1.0 / cap)
                if dn:
                    next_free_door[dn] = e + 1.0 / door_cap[dn]
                if seg["entry"]:
                    st = stats[seg["link"]]
                    st["entered"] += 1
                    st["wait_ps"] += e - p["ready_since"]
                    st["entries"].append(e)
                    if e > e_flow + 1e-9:
                        st["space_blocked"] += 1
                        st["space_wait_ps"] += e - e_flow
                        if st["first_full"] is None:
                            st["first_full"] = e_flow
                        st["full_until"] = max(st["full_until"] or e, e)
                    # leave the previous link at the moment of entry
                    if p["on"] is not None:
                        release(p["on"], e)
                    if tgt is not None and not math.isinf(storage[tgt]):
                        r = rel[tgt]
                        here = occ[tgt] - bisect.bisect_right(r, e + 1e-12) + 1
                        st["max_occ"] = max(st["max_occ"], here)
                        occ[tgt] += 1
                        p["on"] = tgt
                    else:
                        p["on"] = None
                if hazard is not None and p["caught"] is None and e >= hazard.latest_entry(key[0], key[1], profiles[p["loc"]], settings):
                    p["caught"] = dict(time_s=round(e, 1), edge_id=a["edge_id"])
                p["state"] = "moving"
                p["s"] = 0.0
                p["clock"] = e
                on_link[seg["link"]] += 1
                heapq.heappush(heap, (e, seq, i))
                seq += 1
                continue
            # moving: walk until the end of the arc or the end of the step
            v = seg["free_speed"] * p["vf"]
            if cs.use_density_speed and not a["connector"] and a["kind"] != "ladder":
                L = links[seg["link"]]
                others = max(0, dens.get(seg["link"], 0) - 1)
                D = others / (L["length_m"] * L["eff_width_m"])
                if D > 0.54:
                    v = min(v, max(0.05, a["k"] * (1 - 0.266 * D)))
            rem = a["length_m"] - p["s"]
            if c + rem / v <= t_end + 1e-12:
                tf = c + rem / v
                on_link[seg["link"]] -= 1
                p["idx"] += 1
                done = tf + seg["dwell"]
                if p["idx"] >= len(p["route"]):
                    p["state"] = "done"
                    p["arrival"] = done
                    arrivals_all.append(done)
                    if p["on"] is not None:
                        release(p["on"], tf)
                        p["on"] = None
                    continue
                p["state"] = "ready"
                p["clock"] = done
                p["ready_since"] = done
                heapq.heappush(heap, (done, seq, i))
                seq += 1
            else:
                p["s"] += v * (t_end - c)
                p["clock"] = t_end
                still.append(i)
        for lk, lst in blocked.items():
            waiting[lk] += len(lst)
            still.extend(lst)
        blocked.clear()
        for lk, n in waiting.items():
            stats[lk]["max_queue"] = max(stats[lk]["max_queue"], n)
        # persons standing at the end of each link waiting to move on (physical queue on that link)
        at_end: dict[tuple, int] = defaultdict(int)
        for i in still:
            q = persons[i]
            if q["state"] == "ready" and q["on"] is not None:
                at_end[q["on"]] += 1
        for lk, n in at_end.items():
            stats[lk]["max_waiting_end"] = max(stats[lk]["max_waiting_end"], n)
        active = [i for i in still if persons[i]["state"] != "done"]
        t = t_end

    unfinished = len(active)
    stranded = excluded_people
    population = len(persons) + stranded
    caught_by_loc: dict[str, int] = defaultdict(int)
    for p in persons:
        if p["arrival"] is not None:
            loc_info[p["loc"]]["arrivals"].append(p["arrival"])
        if p.get("caught"):
            caught_by_loc[p["loc"]] += 1

    loc_results = []
    for li in loc_info.values():
        arr = li.pop("arrivals")
        li.setdefault("stranded", 0)
        li["evacuated"] = len(arr)
        if hazard is not None:
            li["caught_by_hazard"] = caught_by_loc.get(li["location_id"], 0)
        li["not_finished"] = (li["personnel"] - li["stranded"] - len(arr)) if li["stranded"] == 0 else 0
        if arr:
            li["congested_mean_s"] = round(sum(arr) / len(arr), 1)
            li["congested_max_s"] = round(max(arr), 1)
            li["congested_first_s"] = round(min(arr), 1)
            if li["free_flow_total_s"] is not None:
                li["congestion_delay_s"] = round(li["congested_max_s"] - li["free_flow_total_s"], 1)
        loc_results.append(li)

    bottlenecks = []
    for lk, st in stats.items():
        L = links[lk]
        a = arcs[L["first"]]
        if a["connector"] or st["entered"] == 0:
            continue
        dn = entry_door.get(lk)
        cap = a["capacity_pps"] if not dn else min(a["capacity_pps"], door_cap[dn])
        ent = sorted(st["entries"])
        peak, j = 0.0, 0
        for i2, x in enumerate(ent):
            while ent[j] < x - 10.0:
                j += 1
            peak = max(peak, (i2 - j + 1) / 10.0)
        edge_ids = []
        for k in L["arcs"]:
            if arcs[k]["edge_id"] not in edge_ids:
                edge_ids.append(arcs[k]["edge_id"])
        bottlenecks.append(dict(
            edge_id=a["edge_id"], edge_ids=edge_ids, kind=a["kind"], label=a["label"], door=dn,
            width_m=round(a["width_m"], 2), effective_width_m=round(L["eff_width_m"], 2),
            length_m=round(L["length_m"], 2),
            capacity_pps=round(cap, 3) if not math.isinf(cap) else None,
            persons=st["entered"], max_queue=st["max_queue"], total_wait_person_s=round(st["wait_ps"], 1),
            mean_wait_s=round(st["wait_ps"] / st["entered"], 1), peak_flow_pps=round(peak, 2),
            min_passage_time_s=round(st["entered"] / cap, 1) if cap and not math.isinf(cap) else None,
            queue_formed=st["max_queue"] > 0 or st["wait_ps"] > 1e-6,
            storage_persons=None if math.isinf(storage[lk]) else int(storage[lk]),
            max_occupancy=st["max_occ"],
            max_queue_on_link=st["max_waiting_end"],
            max_queue_length_m=(round(st["max_waiting_end"] / (L["eff_width_m"] * cs.jam_density_ppm2), 1)
                                if cs.jam_density_ppm2 > 0 and not math.isinf(storage[lk]) else None),
            full=st["space_blocked"] > 0 or st["first_full"] is not None,
            space_blocked_persons=st["space_blocked"],
            space_wait_person_s=round(st["space_wait_ps"], 1),
            full_from_s=round(st["first_full"], 1) if st["first_full"] is not None else None,
            full_until_s=round(st["full_until"], 1) if st["full_until"] is not None else None,
            blocks_junction=(L["first"][0] if (st["space_blocked"] > 0 or st["first_full"] is not None) else None),
        ))
    bottlenecks.sort(key=lambda b: -b["total_wait_person_s"])

    arrivals_by_dest: dict[str, list[float]] = defaultdict(list)
    for p in persons:
        if p["arrival"] is not None:
            arrivals_by_dest[p["dest"]].append(p["arrival"])
    dest_report = []
    for d in model.destinations:
        arr = sorted(arrivals_by_dest.get(d.id, []))
        n = len(arr)
        planned = planned_dest.get(d.id, 0)
        cap = d.capacity
        dest_report.append(dict(
            destination_id=d.id, name=d.name, persons=n, assigned=planned, capacity=cap,
            remaining_capacity=(cap - n) if cap is not None else None,
            utilisation_pct=round(100.0 * n / cap, 1) if cap else None,
            over_capacity=cap is not None and max(n, planned) > cap,
            capacity_reached_at_s=round(arr[cap - 1], 1) if cap is not None and 0 < cap <= n else None,
            last_arrival_s=round(arr[-1], 1) if arr else None,
        ))

    arrivals = sorted(arrivals_all)
    evacuated = len(arrivals)
    complete = stranded == 0 and unfinished == 0
    provisional = bool(provisional_locs)
    warnings = list(net.warnings)
    if provisional:
        warnings.insert(0, "PROVISIONAL – simulation uses routes that rely on unverified geometry or an unconfirmed "
                           "network connection (" + ", ".join(provisional_locs) + "); not a final engineering result")
    if stranded:
        warnings.append(f"{stranded} of {population} persons have no viable route (stranded) – "
                        "evacuation is INCOMPLETE and no total clearance time is given")
    if unfinished:
        warnings.append(f"{unfinished} persons had not reached a destination within {cs.max_time_s:g} s – "
                        "evacuation is INCOMPLETE")
    spill = [b for b in bottlenecks if b.get("full")]
    if spill:
        warnings.append("Queue spill-back: " + "; ".join(
            f"segment {b['edge_id']} filled up (holds {b['storage_persons']} persons) and held back "
            f"{b['space_blocked_persons']} persons for {b['space_wait_person_s']:g} person-s at its entry"
            for b in spill[:5]) + ("; …" if len(spill) > 5 else ""))
    if unfinished and spill:
        warnings.append("Some persons did not finish while segments were full – check for gridlock where queues "
                        "block each other")
    for d in dest_report:
        if d["over_capacity"]:
            warnings.append(f"Destination '{d['name']}' receives {max(d['persons'], d['assigned'])} persons > capacity {d['capacity']}")
    free_max = max((li["free_flow_total_s"] for li in loc_results if li["free_flow_total_s"] is not None), default=None)
    last = arrivals[-1] if arrivals else None
    status = ("COMPLETE" if complete else f"INCOMPLETE EVACUATION – {evacuated} of {population} evacuated")
    if provisional:
        status = "PROVISIONAL · " + status
    return dict(
        model=("mesoscopic hydraulic flow model (speed–density, specific-flow capacity, FIFO queues"
               + (", queue space and spill-back)" if cs.model_queue_space else ")")),
        engine_timing="exact per-person clocks; density re-evaluated every time step",
        parameters=cs.model_dump(),
        population=population,
        routed_persons=len(persons),
        evacuated=evacuated,
        stranded_persons=stranded,
        excluded_persons=stranded,
        not_finished_persons=unfinished,
        complete=complete,
        provisional=provisional,
        provisional_locations=provisional_locs,
        status=status,
        clearance_time_s=round(last, 1) if (complete and last is not None) else None,
        evacuated_clearance_time_s=round(last, 1) if last is not None else None,
        free_flow_max_s=free_max,
        mean_arrival_s=round(sum(arrivals) / len(arrivals), 1) if arrivals else None,
        timeline=_timeline(arrivals, population),
        locations=loc_results,
        bottlenecks=bottlenecks,
        destinations=dest_report,
        warnings=warnings,
        **({"rerouting": dict(enabled=True, threshold_s=rr.threshold_s, max_switches=rr.max_switches,
                              persons_rerouted=rerouted_persons, switches=switches_total)} if rr.enabled else {}),
        **({"caught_by_hazard": sum(caught_by_loc.values()),
            "caught_details": [dict(location_id=p["loc"], **p["caught"]) for p in persons if p.get("caught")][:200]}
           if hazard is not None else {}),
        **({"arrivals": arrivals} if person_params is not None else {}),
    )


def _timeline(arrivals: list[float], population: int, step: float = 5.0) -> list[dict]:
    """Evacuated / remaining counts every ``step`` seconds, ending exactly at the last arrival.

    The final point always equals the final head count, so the graph reconciles
    with the summary.
    """
    out = [dict(t=0.0, evacuated=0, remaining=population)]
    if not arrivals:
        return out
    last = arrivals[-1]
    j = 0
    t = step
    while t < last - 1e-9:
        while j < len(arrivals) and arrivals[j] <= t + 1e-9:
            j += 1
        out.append(dict(t=round(t, 1), evacuated=j, remaining=population - j))
        t += step
    out.append(dict(t=round(last, 1), evacuated=len(arrivals), remaining=population - len(arrivals)))
    return out


def _build_links(G, arcs: dict, nodes: dict) -> dict:
    """Group arcs into links: chains joined at plain pass-through nodes.

    A node is pass-through when it has exactly two neighbours in the network,
    is not a door, gate or other special node, and the two arcs meeting there
    are of the same kind and width. Splitting a walkway into many drawing
    segments therefore does not change the area used for crowd density.
    """
    parent = {k: k for k in arcs}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def plain(v):
        n = nodes.get(v)
        if n is not None and n.type not in ("junction", "node", None, ""):
            return False
        if G.nodes[v].get("kind") not in ("node", "virtual"):
            return False
        # neighbours over real route arcs (access legs of starting points / alternatives do not split a walkway)
        nb = {w for w in G.successors(v) if not G.edges[v, w].get("connector")}
        nb |= {w for w in G.predecessors(v) if not G.edges[w, v].get("connector")}
        return len(nb) == 2

    by_tail = defaultdict(list)
    for (u, v) in arcs:
        by_tail[u].append((u, v))
    for (u, v), a in arcs.items():
        if a["connector"] or not plain(v):
            continue
        for (v2, w) in by_tail.get(v, []):
            if w == u:
                continue
            b = arcs[(v2, w)]
            if b["connector"] or b["kind"] != a["kind"] or abs(b["width_m"] - a["width_m"]) > 1e-9 or a["door"]:
                continue
            ra, rb = find((u, v)), find((v2, w))
            if ra != rb:
                parent[rb] = ra
    # the link id is its upstream-most arc (an arc with no linked predecessor)
    roots: dict = {}
    has_pred = set()
    for (u, v), a in arcs.items():
        for (v2, w) in by_tail.get(v, []):
            if find((v2, w)) == find((u, v)) and w != u:
                has_pred.add((v2, w))
    for k in arcs:
        r = find(k)
        if k not in has_pred and r not in roots:
            roots[r] = k
    return {k: roots.get(find(k), find(k)) for k in arcs}

