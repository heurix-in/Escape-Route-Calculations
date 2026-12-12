"""Agent-based (microscopic) evacuation simulation on the escape route network.

Runs beside the mesoscopic hydraulic model in ``congestion.py`` and uses the same
network, routes, walking-speed profiles, widths, door and segment capacities, so the
two can be compared case by case. What the agent model adds:

* **Individuals.** Every person is an agent with their own speed (sampled from their
  category's distribution), body size and start time. Categories (worker, heavy PPE,
  visitor, mobility-impaired, responder) are editable inputs.
* **Positions.** Each agent has a position along the segment it walks. Walking speed
  is the agent's own free speed, reduced by the crowd density *ahead of that agent*
  (same speed–density line as the hydraulic model, S = k(1 − 0.266 D), over the next
  ``look_ahead_m``) – not the average density of the whole segment.
* **Lanes.** Walkways narrower than two lanes (``lane_width_m``) allow no
  overtaking: a fast person stays ``personal_space_m`` behind a slow one. Wider
  walkways allow passing.
* **Spatial queues and merging.** Entry to a segment is limited by its flow capacity
  (and any door at its start) and by the space left on it. People who cannot enter
  wait at the end of the segment they are on, so queues take up space and back up
  through junctions. Streams merging at a junction are served first come, first
  served.
* **Counter-flow.** Responder teams walk *into* the plant from a destination to a
  location. Oncoming people count ``counterflow_weight`` times in the density.
* **Rerouting.** At a junction, an agent whose next segment has a long queue
  compares the rest of the route with the best alternative (using the queues it can
  see) and switches when it saves more than the threshold. Visitors and
  mobility-impaired persons keep their route by default.
* **Monte Carlo.** ``run_monte_carlo`` repeats the simulation with new samples of
  speed and pre-movement and reports P50 / P90 / P95.

Time is advanced in steps of ``dt_s``; within a step each agent carries an exact
clock, so a single person's time equals the routing engine's free-flow time
whatever the step and however the walkway is split into segments.

This is a network-based microscopic model (positions along walkways), not a
two-dimensional model of open areas. Results are engineering estimates.
"""
from __future__ import annotations

import bisect
import heapq
import math
from collections import defaultdict
from typing import Optional

import numpy as np

from ..calibration import require_confirmed
from ..models import DrawingModel, Settings
from .congestion import _make_arc, _timeline, location_start_s
from .network import Overrides, build_network
from .routing import destination_allowed, route_location
from .timing import MOBILITY_LIMITED, arc_cost, resolve_profile, response_times
from .uncertainty import sample

INF = float("inf")
MODEL_NAME = "agent-based network model (individual speeds and positions, lanes, spatial queues, counter-flow)"


def _split(n: int, mix: dict[str, float], cats: dict) -> list[tuple[str, int]]:
    """Largest-remainder split of n persons over the category shares."""
    shares = {k: max(0.0, float(v)) for k, v in mix.items() if k in cats and v and v > 0}
    if not shares:
        shares = {"worker": 1.0} if "worker" in cats else {next(iter(cats)): 1.0}
    tot = sum(shares.values())
    raw = {k: n * v / tot for k, v in shares.items()}
    out = {k: int(math.floor(x)) for k, x in raw.items()}
    rest = n - sum(out.values())
    for k in sorted(raw, key=lambda k: -(raw[k] - out[k]))[:rest]:
        out[k] += 1
    return [(k, c) for k, c in out.items() if c > 0]


def _central(d) -> float:
    """Central value of a speed-factor distribution (fixed: its mean, or 1.0 when none is given)."""
    if d.kind in ("fixed", "normal", "lognormal"):
        return float(d.mean) if d.mean is not None else 1.0
    if d.kind == "triangular":
        return float(d.mode)
    return (float(d.min) + float(d.max)) / 2.0


def _geom_len(geom) -> float:
    return sum(math.dist(a, b) for a, b in zip(geom, geom[1:])) if geom and len(geom) > 1 else 0.0


def _point_on(geom, frac: float):
    if not geom:
        return None
    if len(geom) == 1:
        return tuple(geom[0])
    total = _geom_len(geom)
    if total <= 0:
        return tuple(geom[0])
    target = max(0.0, min(1.0, frac)) * total
    acc = 0.0
    for a, b in zip(geom, geom[1:]):
        seg = math.dist(a, b)
        if acc + seg >= target - 1e-12:
            r = (target - acc) / seg if seg > 0 else 0.0
            return (a[0] + (b[0] - a[0]) * r, a[1] + (b[1] - a[1]) * r)
        acc += seg
    return tuple(geom[-1])


def _node_elevations(net, model: DrawingModel) -> dict:
    """Elevation (m) of every network node: drawn nodes take their level's elevation; points the program
    adds along a stair, ramp or ladder take the rise of the pieces that lead to them (3D playback)."""
    elev = {l.id: l.elevation_m for l in model.levels}
    G = net.G
    z = {n.id: elev.get(n.level, 0.0) for n in model.nodes if n.id in G}
    todo = list(z)
    while todo:
        u = todo.pop()
        for _u, v, d in G.out_edges(u, data=True):
            if v not in z:
                z[v] = z[u] + (d.get("rise_m") or 0.0)
                todo.append(v)
        for w, _u, d in G.in_edges(u, data=True):
            if w not in z:
                z[w] = z[u] - (d.get("rise_m") or 0.0)
                todo.append(w)
    for n in G.nodes:
        if n not in z:
            z[n] = elev.get(net.level_of.get(n), 0.0)
    return z


class _World:
    """Arcs of the network with the agent-model data: capacity, storage, lanes, geometry."""

    def __init__(self, net, model: DrawingModel, settings: Settings):
        self.net, self.G, self.settings = net, net.G, settings
        self.cs, self.ag = settings.congestion, settings.agents
        self.nodes = {n.id: n for n in model.nodes}
        self.arcs: dict[tuple, dict] = {}
        self.cost: dict[tuple, object] = {}
        self.reverse_data: dict[tuple, dict] = {}
        self._pt: dict = {}
        self.z = _node_elevations(net, model)

    def pass_through(self, prev_key, key) -> bool:
        """True when `prev_key` and `key` are one walkway drawn as two segments: the node between them is a
        plain node with exactly two neighbours and both segments have the same kind and width. Entry
        capacity is then not applied again (splitting a walkway must not change the result)."""
        v = prev_key[1]
        if v != key[0]:
            return False
        ck = (prev_key, key)
        hit = self._pt.get(ck)
        if hit is None:
            n = self.nodes.get(v)
            G = self.G
            ok = (n is None or n.type in ("junction", "node", None, "")) and G.nodes[v].get("kind") in ("node", "virtual")
            if ok:
                nb = {w for w in G.successors(v) if not G.edges[v, w].get("connector")}
                nb |= {w for w in G.predecessors(v) if not G.edges[w, v].get("connector")}
                ok = len(nb) == 2
            a, b = self.arcs[prev_key], self.arcs[key]
            ok = ok and not a["connector"] and not b["connector"] and a["kind"] == b["kind"] \
                and abs(a["eff_width_m"] - b["eff_width_m"]) < 1e-6 and not a["door"]
            self._pt[ck] = hit = ok
        return hit

    def data(self, key):
        u, v = key
        return self.G.edges[u, v] if self.G.has_edge(u, v) else self.reverse_data[key]

    def arc_cost(self, key, profile):
        ck = (key, profile.id)
        if ck not in self.cost:
            self.cost[ck] = arc_cost(self.data(key), profile, self.settings)
        return self.cost[ck]

    def arc(self, key, profile) -> dict:
        a = self.arcs.get(key)
        if a is None:
            d = self.data(key)
            c = self.arc_cost(key, profile)
            a = _make_arc(dict(d, head=d.get("head", key[1])), c, self.cs, self.nodes)
            we = a["eff_width_m"]
            a["lanes"] = max(1, int(math.floor(we / self.ag.lane_width_m + 1e-9)))
            if a["kind"] == "ladder":
                a["lanes"] = 1
            if a["connector"]:
                a["lanes"] = 99   # access legs and joins drawn by the program are not walkways
            a["storage"] = INF if a["connector"] else max(1.0, a["length_m"] * we * self.cs.jam_density_ppm2)
            a["geom"] = d.get("geom") or [self.net.pos.get(key[0]), self.net.pos.get(key[1])]
            a["level"] = self.net.level_of.get(key[0], "L0")
            a["level_to"] = self.net.level_of.get(key[1], a["level"])
            a["against_arrow"] = not self.G.has_edge(*key)
            a["z0"] = self.z.get(key[0], 0.0)
            a["z1"] = self.z.get(key[1], a["z0"])
            self.arcs[key] = a
        return a

    def free_speed(self, key, profile) -> Optional[float]:
        c = self.arc_cost(key, profile)
        if c is None:
            return None
        move = c.walk_time_s + c.vertical_time_s
        return c.distance_m / move if move > 1e-9 else 1e3

    def dwell(self, key, profile) -> float:
        c = self.arc_cost(key, profile)
        return c.delay_s if c is not None else 0.0

    def inbound_arcs(self, u):
        """Arcs leaving u for a person moving against the escape direction too (responders)."""
        out = [(u, v) for v in self.G.successors(u)]
        for w in self.G.predecessors(u):
            if not self.G.has_edge(u, w):
                key = (u, w)
                if key not in self.reverse_data:
                    d = dict(self.G.edges[w, u])
                    d["geom"] = list(reversed(d.get("geom") or [self.net.pos.get(w), self.net.pos.get(u)]))
                    if d.get("rise_m"):
                        d["rise_m"] = -d["rise_m"]
                    d["head"] = w
                    d["head_delay_s"] = 0.0
                    self.reverse_data[key] = d
                out.append(key)
        return out


def _responder_path(world: _World, src: str, targets: set, profile) -> Optional[list]:
    best = {src: 0.0}
    back = {}
    hq = [(0.0, src)]
    done = set()
    while hq:
        t, u = heapq.heappop(hq)
        if u in done:
            continue
        done.add(u)
        if u in targets:
            path = [u]
            while path[-1] != src:
                path.append(back[path[-1]])
            path.reverse()
            return list(zip(path, path[1:]))
        for key in world.inbound_arcs(u):
            v = key[1]
            if str(v).startswith(("location:", "location_alt:", "destination:", "destination_alt:")):
                continue
            fs = world.free_speed(key, profile)
            if fs is None:
                continue
            c = world.arc_cost(key, profile)
            tv = t + c.distance_m / fs + c.delay_s
            if tv < best.get(v, INF) - 1e-12:
                best[v], back[v] = tv, u
                heapq.heappush(hq, (tv, v))
    return None


def simulate_agents(model: DrawingModel, calibration, settings: Settings, overrides: Optional[Overrides] = None, *,
                    seed: Optional[int] = None, net=None, record_frames: bool = True,
                    deterministic: bool = False) -> dict:
    """One agent-based run. ``deterministic`` uses each category's mean speed factor and no sampled
    pre-movement (for comparing with the hydraulic model)."""
    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    cs, ag = settings.congestion, settings.agents
    if net is None:
        net = build_network(model, mpu, settings, ov)
    world = _World(net, model, settings)
    cats = ag.categories
    rng = np.random.default_rng(ag.seed if seed is None else seed)

    agents: list[dict] = []
    loc_info: dict[str, dict] = {}
    provisional_locs: list[str] = []
    stranded = 0
    route_cache: dict = {}
    profiles_by_loc: dict = {}

    def speed_factors(cat, n):
        d = cat.speed_factor
        if deterministic or d.kind == "fixed":
            return np.full(n, _central(d))
        return sample(d, _central(d), n, rng)

    confirmed = [l for l in model.locations if l.status == "confirmed"]
    for order, loc in enumerate(confirmed):
        mix = ag.location_mix.get(loc.id) or ag.mix
        if loc.category in MOBILITY_LIMITED:
            mix = {"mobility_impaired": 1.0} if "mobility_impaired" in cats else mix
        base_start = location_start_s(loc, settings) + order * cs.stagger_interval_s
        info = dict(location_id=loc.id, name=loc.name, personnel=loc.personnel, start_time_s=round(base_start, 2),
                    categories={}, arrivals=[], status="ok", destination_id=None, free_flow_total_s=None, flags=[])
        loc_info[loc.id] = info
        pre_dist = None
        if settings.response.enabled and ag.sample_pre_movement and not deterministic:
            rt = response_times(settings, loc.category)
            pre_dist = (rt["distribution"], rt["pre_movement_s"])
        for cat_id, n in _split(loc.personnel, mix, cats):
            cat = cats[cat_id]
            prof_id = loc.category if loc.category in MOBILITY_LIMITED else cat.profile
            profile = resolve_profile(prof_id, settings)
            rk = (loc.id, profile.id)
            if rk not in route_cache:
                lc = loc.model_copy(update={"category": prof_id})
                route_cache[rk] = route_location(net, lc, model, settings, ov, with_alternatives=False, keep_path=True)
            r = route_cache[rk]
            info["categories"][cat_id] = info["categories"].get(cat_id, 0) + n
            if "provisional" in r.get("flags", []) and loc.id not in provisional_locs:
                provisional_locs.append(loc.id)
            info["flags"] = sorted(set(info["flags"]) | set(r.get("flags", [])))
            if "node_path" not in r:
                stranded += n
                info["stranded"] = info.get("stranded", 0) + n
                info["reason"] = "; ".join(w for w in r.get("warnings", []) if w) or r["status"]
                info["status"] = r["status"]
                continue
            if info["destination_id"] is None:
                info["destination_id"] = r.get("destination_id")
                if r.get("total_time_s") is not None:
                    info["free_flow_total_s"] = round(r["total_time_s"] - r.get("pre_movement_s", 0) + base_start
                                                      - r.get("start_offset_s", 0.0), 2)
            path = list(zip(r["node_path"], r["node_path"][1:]))
            for key in path:
                world.arc(key, profile)
            profiles_by_loc.setdefault(loc.id, profile)
            fs = speed_factors(cat, n)
            pres = sample(pre_dist[0], pre_dist[1], n, rng) if pre_dist else None
            for j in range(n):
                st = base_start + cat.extra_start_s
                if pres is not None:
                    st += float(pres[j]) - pre_dist[1]
                agents.append(dict(id=len(agents), loc=loc.id, cat=cat_id, profile=profile, f=float(fs[j]),
                                   body=cat.body_factor, start=max(0.0, st), path=path, i=-1, x=0.0,
                                   state="pending", clock=max(0.0, st), arrival=None, rem_after=0.0, dwell=0.0, switches=0,
                                   reroutes=cat.reroutes and ag.rerouting, role="evacuee",
                                   dest=r.get("destination_id"), team=None, wait_s=0.0))

    # ---- responder teams (counter-flow) ----------------------------------------
    team_info = []
    for tm in ag.responders:
        cat = cats.get(tm.category) or cats.get("responder") or next(iter(cats.values()))
        profile = resolve_profile(cat.profile, settings)
        src_att = net.attachments.get(tm.from_destination)
        dst_att = net.attachments.get(tm.to_location)
        tinfo = dict(team_id=tm.id, name=tm.name or tm.id, count=tm.count, from_destination=tm.from_destination,
                     to_location=tm.to_location, start_s=tm.start_s, arrivals=[], status="ok")
        team_info.append(tinfo)
        if not src_att or not src_att.graph_node or not dst_att or not dst_att.graph_node:
            tinfo["status"] = "no route (start or target not connected to the network)"
            continue
        path = _responder_path(world, src_att.graph_node, {dst_att.graph_node}, profile)
        if not path:
            tinfo["status"] = "no route"
            continue
        for key in path:
            world.arc(key, profile)
        tinfo["path_length_m"] = round(sum(world.arcs[k]["length_m"] for k in path), 1)
        tinfo["against_escape_arrows_m"] = round(sum(world.arcs[k]["length_m"] for k in path
                                                     if world.arcs[k]["against_arrow"]), 1)
        fs = speed_factors(cat, tm.count)
        for j in range(tm.count):
            agents.append(dict(id=len(agents), loc=None, cat=cat.id, profile=profile, f=float(fs[j]),
                               body=cat.body_factor, start=tm.start_s, path=path, i=-1, x=0.0, state="pending",
                               clock=tm.start_s, rem_after=0.0, arrival=None, dwell=0.0, switches=0, reroutes=False,
                               role="responder", dest=None, team=tm.id, wait_s=0.0))

    # ---- state ----------------------------------------------------------------------
    on_arc: dict[tuple, dict] = defaultdict(dict)   # arc -> {agent id: agent}
    next_free_arc: dict[tuple, float] = defaultdict(float)
    next_free_door: dict[str, float] = defaultdict(float)
    waiting_for: dict[tuple, float] = defaultdict(float)   # bodies waiting to enter each arc
    stand: dict[tuple, float] = defaultdict(float)         # bodies queuing at the end of each arc
    occ: dict[tuple, float] = defaultdict(float)
    stats: dict[tuple, dict] = defaultdict(lambda: dict(entered=0, wait_ps=0.0, max_wait_count=0.0, max_occ=0.0,
                                                        space_blocked=0, max_density=0.0, oncoming_max=0.0))
    reroute_switches = 0
    rerouted = set()
    allowed_targets: dict = {}

    def targets_for(a):
        k = (a["loc"], a["profile"].id)
        if k not in allowed_targets:
            ok = set()
            loc = next(l for l in model.locations if l.id == a["loc"])
            for d in model.destinations:
                att = net.attachments.get(d.id)
                if d.available and d.id not in ov.unavailable_destinations and att and att.graph_node \
                        and destination_allowed(d, a["profile"].id, loc.category):
                    ok.add(f"destination:{d.id}")
            if settings.destination_mode == "assigned" and loc.assigned_destination \
                    and f"destination:{loc.assigned_destination}" in ok:
                ok = {f"destination:{loc.assigned_destination}"}
            allowed_targets[k] = ok
        return allowed_targets[k]

    def headway(a, key):
        arc = world.arcs[key]
        h = 0.0
        if not math.isinf(arc["capacity_pps"]):
            h = a["body"] / arc["capacity_pps"]
        return h

    def entry_wait(key, t):
        arc = world.arcs.get(key)
        if arc is None:
            return 0.0
        w = max(0.0, next_free_arc[key] - t)
        if not math.isinf(arc["capacity_pps"]):
            w += waiting_for[key] / arc["capacity_pps"]
        return w

    snap: dict[tuple, tuple] = {}   # arc -> (sorted positions, prefix sums of bodies) at the start of the step
    rear: dict[tuple, dict] = {}    # arc -> the person who entered it last (the back of a single-lane queue)

    def take_snapshot():
        snap.clear()
        for key, lst in on_arc.items():
            if not lst:
                continue
            pairs = sorted((b["x"], b["body"]) for b in lst.values())
            xs = [p[0] for p in pairs]
            pre = [0.0]
            for p in pairs:
                pre.append(pre[-1] + p[1])
            snap[key] = (xs, pre)

    def _range(key, lo, hi):
        sp = snap.get(key)
        if not sp:
            return 0.0
        xs, pre = sp
        return pre[bisect.bisect_right(xs, hi + 1e-9)] - pre[bisect.bisect_left(xs, lo - 1e-9)]

    def _count(key, lo, hi, a):
        """Bodies on arc `key` between lo and hi (m from its start), not counting `a`, and oncoming bodies."""
        tot = _range(key, lo, hi)
        if a.get("_snap_key") == key and lo - 1e-9 <= a["_snap_x"] <= hi + 1e-9:
            tot -= a["body"]
        L = world.arcs[key]["length_m"]
        oncoming = _range((key[1], key[0]), L - hi, L - lo)
        return max(0.0, tot), oncoming

    def density_ahead(a, key, x):
        """Density over the next look_ahead_m, continuing onto the next segment of the route."""
        arc = world.arcs[key]
        if arc["connector"] or arc["kind"] == "ladder" or not cs.use_density_speed:
            return 0.0
        L = arc["length_m"]
        win = ag.look_ahead_m
        tot, oncoming = _count(key, x, min(L, x + win), a)
        spill = x + win - L
        j = a["i"] + 1
        if spill > 0 and a["role"] is not None and j < len(a["path"]):
            nk = a["path"][j]
            if nk in world.arcs and not world.arcs[nk]["connector"]:
                t2, o2 = _count(nk, 0.0, spill, a)
                tot += t2
                oncoming += o2
        tot += ag.counterflow_weight * oncoming
        st = stats[key]
        st["oncoming_max"] = max(st["oncoming_max"], oncoming)
        d = tot / (win * arc["eff_width_m"])
        st["max_density"] = max(st["max_density"], d)
        return d

    def speed(a, key):
        arc = world.arcs[key]
        v = world.free_speed(key, a["profile"]) * a["f"]
        D = density_ahead(a, key, a["x"])
        if D > 0:
            v = min(v, max(0.05, arc["k"] * (1 - 0.266 * D)))
        a["v"] = v
        return v

    def leader_limit(a, key):
        """How far the agent may walk on a single-lane segment without closing on the person ahead
        (including someone just past the end of the segment). In one lane nobody overtakes, so the
        person ahead is the one who entered the segment before."""
        arc = world.arcs[key]
        L = arc["length_m"]
        if arc["lanes"] > 1:
            return L
        lim = L
        b = a.get("_ahead")
        if b is not None and b["state"] != "done" and b["i"] >= 0 and b["path"][b["i"]] == key:
            lim = min(lim, b["x"] - ag.personal_space_m * (a["body"] + b["body"]) / 2.0)
        j = a["i"] + 1
        if j < len(a["path"]):
            b = rear.get(a["path"][j])
            if b is not None and b["state"] != "done" and b["i"] >= 0 and b["path"][b["i"]] == a["path"][j]:
                lim = min(lim, L + b["x"] - ag.personal_space_m * (a["body"] + b["body"]) / 2.0)
        return lim

    def drain_of(key):
        arc = world.arcs[key]
        drain = arc["door_capacity_pps"] if arc["door"] else arc["capacity_pps"]
        return None if drain is None or math.isinf(drain) else drain

    def end_wait(key, travel=0.0):
        """Expected wait at the end of arc `key` for someone who needs `travel` s to get there: everyone
        already on the arc passes its end first, at the door's (or the arc's) flow rate."""
        drain = drain_of(key)
        if drain is None or occ.get(key, 0.0) <= 0:
            return 0.0
        return max(0.0, occ[key] / drain - travel)

    def remaining(a, t, keys):
        prof = a["profile"]
        cur = t
        for key in keys:
            cur += entry_wait(key, cur)
            walk = world.arcs[key]["length_m"] / (world.free_speed(key, prof) * a["f"])
            cur += walk + world.dwell(key, prof) + end_wait(key, walk)
        return cur

    def maybe_reroute(a, t):
        nonlocal reroute_switches
        if not a["reroutes"] or a["switches"] >= ag.max_reroutes or a["role"] != "evacuee":
            return
        if t < a.get("_next_check", 0.0):
            return
        a["_next_check"] = t + 5.0
        i = a["i"]
        rest = a["path"][i + 1:]
        prof = a["profile"]
        free = t + sum(world.arcs[k]["length_m"] / (world.free_speed(k, prof) * a["f"]) + world.dwell(k, prof)
                       for k in rest)
        here_wait = 0.0
        if i >= 0:
            d0 = drain_of(a["path"][i])
            here_wait = stand.get(a["path"][i], 0.0) / d0 if d0 else 0.0   # people queuing ahead of me here
        cur = remaining(a, t + here_wait, rest)
        if cur - free <= ag.reroute_threshold_s:
            return
        u0 = a["path"][i][1] if i >= 0 else a["path"][0][0]
        targets = targets_for(a)
        best = {u0: t}
        back = {}
        hq = [(t, u0)]
        done = set()
        goal = None
        G = world.G
        while hq:
            tu, u = heapq.heappop(hq)
            if u in done:
                continue
            done.add(u)
            if u in targets:
                goal = u
                break
            for v in G.successors(u):
                key = (u, v)
                if str(v).startswith("location") and v != u0:
                    continue
                fs = world.free_speed(key, prof)
                if fs is None:
                    continue
                world.arc(key, prof)
                walk = world.arcs[key]["length_m"] / (fs * a["f"])
                tv = tu + entry_wait(key, tu) + walk + world.dwell(key, prof) + end_wait(key, walk)
                if u == u0 and i >= 0 and v != a["path"][i][0]:
                    tv += here_wait   # going on through the door / bottleneck here, not turning back
                if tv < best.get(v, INF) - 1e-12:
                    best[v], back[v] = tv, u
                    heapq.heappush(hq, (tv, v))
        if goal is None or best[goal] >= cur - ag.reroute_threshold_s:
            return
        nodes_ = [goal]
        while nodes_[-1] != u0:
            nodes_.append(back[nodes_[-1]])
        nodes_.reverse()
        new = list(zip(nodes_, nodes_[1:]))
        if new == rest:
            return
        a["path"] = a["path"][:i + 1] + new
        a["dest"] = goal.split(":", 1)[1]
        a["switches"] += 1
        reroute_switches += 1
        rerouted.add(a["id"])

    def try_enter(a, key, t_end) -> bool:
        """Enter arc `key` at the agent's clock if capacity and space allow; True when entered."""
        arc = world.arcs[key]
        if occ[key] + a["body"] > arc["storage"] + 1e-9 and occ[key] > 0:
            stats[key]["space_blocked"] += 1 if not a.get("_blocked") == key else 0
            a["_blocked"] = key
            return False
        # a door or gate sits at the head of the arc the agent is leaving: it limits passage into the next arc
        prev_arc = world.arcs[a["path"][a["i"]]] if a["i"] >= 0 else None
        door = prev_arc["door"] if prev_arc else None
        te = a["clock"] if prev_arc is not None and world.pass_through(a["path"][a["i"]], key) \
            else max(a["clock"], next_free_arc[key])
        if door:
            te = max(te, next_free_door[door])
        if te > t_end + 1e-12:
            return False
        a["wait_s"] += te - a["clock"]
        stats[a["path"][a["i"]] if a["i"] >= 0 else key]["wait_ps"] += te - a["clock"]
        a["clock"] = te
        if prev_arc is None or not world.pass_through(a["path"][a["i"]], key):
            next_free_arc[key] = te + headway(a, key)
        if door:
            next_free_door[door] = te + a["body"] / prev_arc["door_capacity_pps"]
        if a["i"] >= 0:
            prev = a["path"][a["i"]]
            del on_arc[prev][a["id"]]
            occ[prev] -= a["body"]
        if a.get("_waiting"):
            waiting_for[a["_waiting"]] -= a["body"]
            stand[a["_stand"]] -= a["body"]
            a["_waiting"] = None
        a["_blocked"] = None
        a["_next_check"] = 0.0
        a["i"] += 1
        a["x"] = 0.0
        a["dwell"] = world.dwell(key, a["profile"])
        a["rem_after"] = sum(world.arcs[k]["length_m"] for k in a["path"][a["i"] + 1:])
        a["state"] = "walking"
        on_arc[key][a["id"]] = a
        a["_ahead"] = rear.get(key)
        rear[key] = a
        occ[key] += a["body"]
        st = stats[key]
        st["entered"] += 1
        st["max_occ"] = max(st["max_occ"], occ[key])
        return True

    def finish(a):
        key = a["path"][a["i"]]
        del on_arc[key][a["id"]]
        occ[key] -= a["body"]
        a["state"] = "done"
        a["arrival"] = a["clock"]

    def advance(a, t_end):
        guard = 0
        while a["clock"] < t_end - 1e-9 and a["state"] != "done":
            guard += 1
            if guard > 10000:
                break
            if a["state"] in ("pending", "at_end"):
                if a["state"] == "at_end" and a["i"] + 1 >= len(a["path"]):
                    finish(a)
                    return
                maybe_reroute(a, a["clock"])
                nxt = a["path"][a["i"] + 1]
                if not try_enter(a, nxt, t_end):
                    here = a["path"][a["i"]] if a["i"] >= 0 else nxt   # where the agent stands while waiting
                    if not a.get("_waiting"):
                        a["_waiting"] = nxt
                        waiting_for[nxt] += a["body"]
                        stand[here] += a["body"]
                        a["_stand"] = here
                        stats[here]["max_wait_count"] = max(stats[here]["max_wait_count"], stand[here])
                    a["v"] = 0.0
                    a["wait_s"] += t_end - a["clock"]
                    stats[here]["wait_ps"] += t_end - a["clock"]
                    a["clock"] = t_end
                    return
                continue
            key = a["path"][a["i"]]
            arc = world.arcs[key]
            L = arc["length_m"]
            if a["x"] >= L - 1e-9:
                if a["dwell"] > 0:
                    use = min(a["dwell"], t_end - a["clock"])
                    a["dwell"] -= use
                    a["clock"] += use
                    continue
                a["state"] = "at_end"
                continue
            v = speed(a, key)
            target = min(L, leader_limit(a, key))
            if target <= a["x"] + 1e-9:
                a["clock"] = t_end
                return
            need = (target - a["x"]) / v
            if a["clock"] + need <= t_end + 1e-12:
                a["x"] = target
                a["clock"] += need
                if target < L - 1e-9:
                    a["clock"] = t_end   # held behind the person in front
                    return
            else:
                a["x"] += v * (t_end - a["clock"])
                a["clock"] = t_end
                return

    # ---- frames for playback -------------------------------------------------------
    frames = []
    frame_dt = ag.frame_dt_s
    if record_frames and len(agents) > 0:
        frame_dt = max(frame_dt, len(agents) / 2000.0)   # keep frames small for big populations

    def snapshot(t):
        out = []
        for a in agents:
            if a["state"] in ("pending",) or a["i"] < 0:
                continue
            key = a["path"][a["i"]]
            arc = world.arcs[key]
            if a["state"] == "done":
                continue
            frac = a["x"] / arc["length_m"] if arc["length_m"] > 0 else 1.0
            pt = _point_on(arc["geom"], frac)
            if pt is None:
                continue
            lvl = arc["level"] if frac < 0.5 else arc["level_to"]
            out.append([a["id"], round(pt[0], 2), round(pt[1], 2), lvl,
                        1 if a.get("_waiting") else 0, round(frac, 3) if arc["level"] != arc["level_to"] else None,
                        round(arc["z0"] + (arc["z1"] - arc["z0"]) * min(1.0, max(0.0, frac)), 2)])
        frames.append(dict(t=round(t, 2), agents=out, evacuated=sum(1 for a in agents
                                                                   if a["state"] == "done" and a["role"] == "evacuee")))

    # ---- time loop --------------------------------------------------------------------
    dt = ag.dt_s
    t = 0.0
    next_frame = 0.0
    live = [a for a in agents]
    while live and t < ag.max_time_s - 1e-9:
        t_end = min(t + dt, ag.max_time_s)
        if record_frames and t >= next_frame - 1e-9:
            snapshot(t)
            next_frame += frame_dt
        # leaders first on every arc, then those waiting at arc ends, then new starters
        # people nearest their destination move first, so nobody reacts to where the person ahead was a step ago
        take_snapshot()
        for a in live:
            if a["i"] >= 0 and a["state"] != "pending":
                a["_snap_key"] = a["path"][a["i"]]
                a["_snap_x"] = a["x"]
            else:
                a["_snap_key"] = None
        live.sort(key=lambda a: (1, 0.0, a["clock"]) if a["state"] == "pending" else
                  (0, a["rem_after"] + world.arcs[a["path"][a["i"]]]["length_m"] - a["x"], a["clock"]))
        for a in live:
            if a["state"] == "pending" and a["start"] >= t_end:
                continue
            if a["clock"] < t:
                a["clock"] = t
            advance(a, t_end)
        live = [a for a in live if a["state"] != "done"]
        t = t_end
    if record_frames:
        snapshot(t)

    # ---- results ----------------------------------------------------------------------
    evac = [a for a in agents if a["role"] == "evacuee"]
    population = sum(l.personnel for l in confirmed)
    arrivals = sorted(a["arrival"] for a in evac if a["arrival"] is not None)
    unfinished = sum(1 for a in evac if a["arrival"] is None)
    for a in evac:
        if a["arrival"] is not None:
            loc_info[a["loc"]]["arrivals"].append(a["arrival"])
    loc_results = []
    for li in loc_info.values():
        arr = sorted(li.pop("arrivals"))
        li.update(evacuated=len(arr), agent_first_s=round(arr[0], 1) if arr else None,
                  agent_last_s=round(arr[-1], 1) if arr else None,
                  agent_mean_s=round(sum(arr) / len(arr), 1) if arr else None,
                  agent_p90_s=round(float(np.percentile(arr, 90)), 1) if arr else None)
        loc_results.append(li)
    cat_results = []
    for cid in cats:
        mine = [a for a in agents if a["cat"] == cid]
        if not mine:
            continue
        done = [a["arrival"] - a["start"] for a in mine if a["arrival"] is not None]
        cat_results.append(dict(category=cid, name=cats[cid].name, persons=len(mine),
                                responders=sum(1 for a in mine if a["role"] == "responder"),
                                speed_factor_mean=round(float(np.mean([a["f"] for a in mine])), 3),
                                travel_mean_s=round(float(np.mean(done)), 1) if done else None,
                                travel_max_s=round(max(done), 1) if done else None,
                                wait_mean_s=round(float(np.mean([a["wait_s"] for a in mine])), 1)))
    for tinfo in team_info:
        arr = sorted(a["arrival"] for a in agents if a["team"] == tinfo["team_id"] and a["arrival"] is not None)
        tinfo.update(arrived=len(arr), first_arrival_s=round(arr[0], 1) if arr else None,
                     last_arrival_s=round(arr[-1], 1) if arr else None)
        tinfo.pop("arrivals", None)
    queues = []
    for key, st in stats.items():
        arc = world.arcs.get(key)
        if arc is None or (st["wait_ps"] < 0.5 and st["max_wait_count"] == 0 and st["oncoming_max"] == 0):
            continue
        queues.append(dict(edge_id=arc["edge_id"], kind=arc["kind"], label=arc["label"], door=arc["door"],
                           queue_at=(f"door/gate {arc['door']}" if arc["door"] else
                                     f"leaving start point {key[0].split(':', 1)[1]}" if str(key[0]).startswith("location:")
                                     else f"end of segment {arc['edge_id']}"),
                           from_node=key[0], to_node=key[1], lanes=arc["lanes"],
                           effective_width_m=round(arc["eff_width_m"], 2), length_m=round(arc["length_m"], 1),
                           persons=st["entered"], total_wait_person_s=round(st["wait_ps"], 1),
                           max_waiting=round(st["max_wait_count"], 1), max_occupancy=round(st["max_occ"], 1),
                           storage=None if math.isinf(arc["storage"]) else round(arc["storage"], 1),
                           max_density_ppm2=round(st["max_density"], 2), max_oncoming=round(st["oncoming_max"], 1),
                           against_escape_arrows=arc["against_arrow"]))
    queues.sort(key=lambda q: -q["total_wait_person_s"])
    complete = stranded == 0 and unfinished == 0
    warnings = list(net.warnings)
    provisional = bool(provisional_locs)
    if provisional:
        warnings.insert(0, "PROVISIONAL – agents use routes that rely on unverified geometry or an unconfirmed "
                           "network connection (" + ", ".join(provisional_locs) + ")")
    if stranded:
        warnings.append(f"{stranded} of {population} persons have no viable route (stranded) – evacuation is INCOMPLETE "
                        "and no total clearance time is given")
    if unfinished:
        warnings.append(f"{unfinished} persons had not reached a destination within {ag.max_time_s:g} s – "
                        "evacuation is INCOMPLETE")
    for tinfo in team_info:
        if tinfo["status"] != "ok":
            warnings.append(f"Responder team {tinfo['name']}: {tinfo['status']}")
    last = arrivals[-1] if arrivals else None
    status = "COMPLETE" if complete else f"INCOMPLETE EVACUATION – {len(arrivals)} of {population} evacuated"
    if provisional:
        status = "PROVISIONAL · " + status
    return dict(
        model=MODEL_NAME,
        population=population, agents=len(agents), evacuated=len(arrivals), stranded_persons=stranded,
        not_finished_persons=unfinished, complete=complete, provisional=provisional,
        provisional_locations=provisional_locs, status=status,
        clearance_time_s=round(last, 1) if complete and last is not None else None,
        evacuated_clearance_time_s=round(last, 1) if last is not None else None,
        mean_arrival_s=round(sum(arrivals) / len(arrivals), 1) if arrivals else None,
        timeline=_timeline(arrivals, population),
        locations=loc_results, categories=cat_results, responders=team_info, queues=queues[:50],
        rerouting=dict(enabled=ag.rerouting, threshold_s=ag.reroute_threshold_s, persons_rerouted=len(rerouted),
                       switches=reroute_switches),
        warnings=warnings,
        arrivals=[round(x, 2) for x in arrivals],
        frames=frames if record_frames else [],
        frame_dt_s=frame_dt,
        agent_index=[dict(id=a["id"], category=a["cat"], role=a["role"], location=a["loc"], team=a["team"],
                          speed_factor=round(a["f"], 3), start_s=round(a["start"], 1),
                          arrival_s=round(a["arrival"], 1) if a["arrival"] is not None else None)
                     for a in agents] if record_frames else [],
    )


def _percentiles(x: list[float], ps: list[float]) -> dict:
    if not x:
        return {f"p{p:g}": None for p in ps}
    return {f"p{p:g}": round(float(np.percentile(x, p)), 1) for p in ps}


def run_monte_carlo(model: DrawingModel, calibration, settings: Settings, overrides: Optional[Overrides] = None,
                    iterations: Optional[int] = None) -> dict:
    """Repeat the agent simulation with new samples. Keeps the full record (with playback frames) of the
    run whose clearance time is closest to the median."""
    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    ag = settings.agents
    n = iterations or ag.iterations
    net = build_network(model, mpu, settings, ov)
    ss = np.random.SeedSequence(ag.seed)
    seeds = [int(s.generate_state(1)[0]) for s in ss.spawn(n)]
    runs = []
    for i, sd in enumerate(seeds):
        r = simulate_agents(model, calibration, settings, ov, seed=sd, net=net, record_frames=False)
        runs.append(dict(iteration=i + 1, seed=sd, clearance_time_s=r["clearance_time_s"],
                         evacuated_clearance_time_s=r["evacuated_clearance_time_s"], complete=r["complete"],
                         mean_arrival_s=r["mean_arrival_s"], evacuated=r["evacuated"],
                         persons_rerouted=r["rerouting"]["persons_rerouted"],
                         locations={l["location_id"]: l["agent_last_s"] for l in r["locations"]}))
    ps = settings.uncertainty.percentiles
    clear = [r["clearance_time_s"] for r in runs if r["clearance_time_s"] is not None]
    incomplete = sum(1 for r in runs if not r["complete"])
    pct = _percentiles(clear, ps)
    loc_pct = {}
    for lid in runs[0]["locations"] if runs else []:
        vals = [r["locations"][lid] for r in runs if r["locations"].get(lid) is not None]
        loc_pct[lid] = _percentiles(vals, ps)
    med = float(np.median(clear)) if clear else None
    rep_i = min(range(len(runs)), key=lambda k: abs((runs[k]["clearance_time_s"] or INF) - (med or 0))) if runs else 0
    rep = simulate_agents(model, calibration, settings, ov, seed=seeds[rep_i], net=net, record_frames=True)
    return dict(
        model=MODEL_NAME, iterations=n, seed=ag.seed, percentiles=ps,
        clearance=dict(**pct, mean=round(float(np.mean(clear)), 1) if clear else None,
                       min=round(min(clear), 1) if clear else None, max=round(max(clear), 1) if clear else None,
                       incomplete_runs=incomplete),
        locations=loc_pct, runs=runs, representative_iteration=rep_i + 1, representative=rep)
