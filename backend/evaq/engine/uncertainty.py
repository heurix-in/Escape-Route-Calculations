"""Uncertainty runs (Monte Carlo) and one-at-a-time sensitivity.

Sampled inputs (all user inputs, fixed random seed so a run can be repeated):

* walking-speed factor per person – multiplies every walking, stair and ladder
  speed of the person's profile,
* pre-movement time per person – from the person category's distribution
  (response time line), when enabled,
* head count per location – varied uniformly by ± a percentage (clearance only).

Individual escape time (one sample per location and run) = departure (start
delay + detection + alarm + sampled pre-movement + other allowances) + travel
at the sampled speed + route delays. With a hazard scenario the route is
checked against the hazard at the sampled times and re-routed when it is
blocked; a sample with no viable route is counted, not given a time.

Clearance: the crowd simulation is run ``clearance_iterations`` times with
per-person start times and speeds (and varied head counts). Under a scenario
the scenario routes of the deterministic case are used (people re-route in the
simulation only when dynamic rerouting is on).

Percentiles use linear interpolation between order statistics (numpy default).
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Optional

import numpy as np

from .. import ENGINE_NAME, ENGINE_VERSION
from ..calibration import require_confirmed
from ..models import Calibration, Distribution, DrawingModel, HazardScenario, Settings
from .hazard import HazardField, path_timeline, scenario_route, td_dijkstra
from .network import Overrides, build_network
from .routing import model_hash, route_location
from .timing import MOBILITY_LIMITED, arc_cost, pre_movement_delays, resolve_profile, response_times


def sample(dist: Distribution, base: float, n: int, rng: np.random.Generator) -> np.ndarray:
    """n samples; 'fixed' (or missing parameters) returns the deterministic value ``base``."""
    k = dist.kind
    if k == "fixed":
        return np.full(n, float(base))
    if k == "normal":
        mu = dist.mean if dist.mean is not None else base
        sd = dist.sd or 0.0
        x = rng.normal(mu, sd, n)
        lo = 0.0 if dist.min is None else dist.min
        return np.clip(x, lo, dist.max if dist.max is not None else np.inf)
    if k == "lognormal":
        m = dist.mean if dist.mean is not None else base
        sd = dist.sd or 0.0
        if m <= 0:
            return np.zeros(n)
        s2 = math.log(1.0 + (sd / m) ** 2)
        x = rng.lognormal(math.log(m) - s2 / 2.0, math.sqrt(s2), n)
        if dist.max is not None:
            x = np.minimum(x, dist.max)
        return x
    if k == "uniform":
        return rng.uniform(dist.min, dist.max, n)
    if k == "triangular":
        return rng.triangular(dist.min, dist.mode, dist.max, n)
    raise ValueError(f"Unknown distribution {k}")


def describe(dist: Distribution, base: float) -> str:
    if dist.kind == "fixed":
        return f"fixed {base:g}"
    if dist.kind in ("normal", "lognormal"):
        return f"{dist.kind} mean {dist.mean if dist.mean is not None else base:g}, sd {dist.sd or 0:g}" + (
            f", limits {dist.min if dist.min is not None else 0:g}–{dist.max:g}" if dist.max is not None else "")
    if dist.kind == "uniform":
        return f"uniform {dist.min:g}–{dist.max:g}"
    return f"triangular {dist.min:g} / {dist.mode:g} / {dist.max:g}"


def _pct(x: list[float], ps: list[float]) -> dict:
    if not x:
        return {f"p{p:g}": None for p in ps}
    a = np.asarray(x, dtype=float)
    return {f"p{p:g}": round(float(np.percentile(a, p)), 1) for p in ps}


class _Case:
    """Deterministic pieces for one location."""

    def __init__(self, loc, settings, net, field, model, ov):
        self.loc = loc
        self.profile = resolve_profile(loc.category, settings)
        self.no_ladder = loc.category in MOBILITY_LIMITED or self.profile.id in MOBILITY_LIMITED
        allow = pre_movement_delays(settings, loc.category)
        self.allow_total = sum(v for _, v in allow)
        if settings.response.enabled:
            rt = response_times(settings, loc.category)
            self.det_alarm = rt["detection_s"] + rt["alarm_s"]
            self.pre = rt["pre_movement_s"]
            self.pre_dist = rt["distribution"]
        else:
            self.det_alarm = 0.0
            self.pre = 0.0
            self.pre_dist = Distribution()
        self.other = self.allow_total - self.det_alarm - self.pre  # older allowances or local/other delays
        self.normal = route_location(net, loc, model, settings, ov, with_alternatives=False, keep_path=True)
        self.scen = scenario_route(net, field, loc, model, settings, ov, self.normal) if field is not None else None
        r = self.scen if self.scen is not None else self.normal
        self.path = r.get("node_path")
        self.move = self.delay = 0.0
        if self.path:
            for u, v in zip(self.path, self.path[1:]):
                c = arc_cost(net.G.edges[u, v], self.profile, settings)
                self.move += c.walk_time_s + c.vertical_time_s
                self.delay += c.delay_s
        self.targets = set()
        if field is not None:
            from .routing import destination_allowed

            for d in model.destinations:
                a = net.attachments.get(d.id)
                if d.available and d.id not in ov.unavailable_destinations and a and a.graph_node \
                        and destination_allowed(d, self.profile.id, loc.category) and field.destination_usable(d.id):
                    self.targets.add(f"destination:{d.id}")
            if settings.destination_mode == "assigned" and loc.assigned_destination \
                    and f"destination:{loc.assigned_destination}" in self.targets:
                self.targets = {f"destination:{loc.assigned_destination}"}

    def departure(self, pre: float, det_scale: float = 1.0) -> float:
        return self.loc.start_delay_s + self.other + self.det_alarm * det_scale + pre

    def escape_time(self, t_dep: float, f: float, net, field, settings) -> Optional[float]:
        if not self.path:
            return None
        if field is None or field.empty:
            return t_dep + self.move / f + self.delay
        if field.impaired_time(self.loc.x, self.loc.y, [self.loc.level]) <= t_dep:
            return None
        tl = path_timeline(net, field, self.path, t_dep, self.profile, settings, speed_factor=f)
        if tl["first_block"] is None:
            return tl["arrival_s"]
        arr, _ = td_dijkstra(net, field, f"location:{self.loc.id}", t_dep, self.targets, self.profile, settings,
                             self.no_ladder, allow_ladder=False, speed_factor=f)
        if arr is None and not self.no_ladder and settings.vertical.ladder_use != "never":
            arr, _ = td_dijkstra(net, field, f"location:{self.loc.id}", t_dep, self.targets, self.profile, settings,
                                 self.no_ladder, allow_ladder=True, speed_factor=f)
        return arr


def run(model: DrawingModel, calibration: Calibration, settings: Settings,
        scenario: Optional[HazardScenario] = None, overrides: Optional[Overrides] = None,
        drawing_ref: Optional[dict] = None, include_sensitivity: bool = True) -> dict:
    from . import congestion

    us = settings.uncertainty
    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    net = build_network(model, mpu, settings, ov)
    field = None
    if scenario is not None:
        levels = {n.level for n in model.nodes} | {l.level for l in model.locations}
        field = HazardField(scenario, mpu, levels).attach(net, model, settings)
    locs = [l for l in model.locations if l.status == "confirmed"]
    cases = [_Case(l, settings, net, field, model, ov) for l in locs]
    rng = np.random.default_rng(us.seed)
    N = us.iterations
    ps = list(us.percentiles)

    # ---- individual escape times ----------------------------------------------
    per_loc = []
    worst_samples = np.full(N, -np.inf)
    worst_none = np.zeros(N, dtype=bool)
    for c in cases:
        f = sample(us.speed_factor, 1.0, N, rng)
        f = np.maximum(f, 0.05)
        pre = sample(c.pre_dist, c.pre, N, rng) if (settings.response.enabled and us.sample_pre_movement) \
            else np.full(N, c.pre)
        times = []
        none = 0
        for i in range(N):
            t = c.escape_time(c.departure(float(pre[i])), float(f[i]), net, field, settings)
            if t is None:
                none += 1
                worst_none[i] = True
            else:
                times.append(t)
                worst_samples[i] = max(worst_samples[i], t)
        det = c.escape_time(c.departure(c.pre), 1.0, net, field, settings)
        row = dict(location_id=c.loc.id, name=c.loc.name, personnel=c.loc.personnel, category=c.loc.category,
                   deterministic_s=round(det, 1) if det is not None else None,
                   samples=len(times), no_viable_route=none,
                   no_viable_route_pct=round(100.0 * none / N, 1),
                   mean_s=round(float(np.mean(times)), 1) if times else None,
                   min_s=round(min(times), 1) if times else None, max_s=round(max(times), 1) if times else None,
                   **_pct(times, ps))
        if times and N >= 20:
            half = _pct(times[: len(times) // 2], [90.0])["p90"]
            row["p90_half_runs_s"] = half
        per_loc.append(row)
    worst = [float(x) for x, bad in zip(worst_samples, worst_none) if not bad and np.isfinite(x)]

    # ---- clearance ------------------------------------------------------------------
    routes = None
    if field is not None:
        routes = {}
        for c in cases:
            r = dict(c.scen)
            if "node_path" not in r:
                r.setdefault("warnings", []).insert(0, r.get("reason") or r.get("scenario_status", "no route"))
            routes[c.loc.id] = r

    def person_params(speed_k=1.0, pre_k=1.0, det_k=1.0, people_k=1.0, rnd: Optional[np.random.Generator] = None):
        out = {}
        for c in cases:
            n = c.loc.personnel
            if rnd is not None and us.people_variation_pct > 0:
                v = us.people_variation_pct / 100.0
                n = int(round(n * rnd.uniform(1 - v, 1 + v)))
            n = max(0, int(round(n * people_k)))
            if rnd is not None:
                f = np.maximum(sample(us.speed_factor, 1.0, n, rnd), 0.05) if n else np.zeros(0)
                pre = (sample(c.pre_dist, c.pre, n, rnd) if (settings.response.enabled and us.sample_pre_movement)
                       else np.full(n, c.pre))
            else:
                f = np.ones(n)
                pre = np.full(n, c.pre)
            out[c.loc.id] = [dict(start_s=c.departure(float(pre[i]) * pre_k, det_k), speed_factor=float(f[i]) * speed_k)
                             for i in range(n)]
        return out

    def sim(pp):
        return congestion.simulate(model, calibration, settings, ov, routes=routes, person_params=pp, hazard=field,
                                   net=net)

    clear, clear_ev, incomplete, caught = [], [], 0, []
    K = us.clearance_iterations
    rng2 = np.random.default_rng(us.seed + 1)
    for _ in range(K):
        r = sim(person_params(rnd=rng2))
        if r["clearance_time_s"] is not None:
            clear.append(r["clearance_time_s"])
        else:
            incomplete += 1
        if r.get("evacuated_clearance_time_s") is not None:
            clear_ev.append(r["evacuated_clearance_time_s"])
        if field is not None:
            caught.append(r.get("caught_by_hazard") or 0)
    det_sim = sim(person_params()) if locs else None
    clearance = dict(
        iterations=K, complete_runs=len(clear), incomplete_runs=incomplete,
        deterministic_s=det_sim["clearance_time_s"] if det_sim else None,
        mean_s=round(float(np.mean(clear)), 1) if clear else None,
        min_s=round(min(clear), 1) if clear else None, max_s=round(max(clear), 1) if clear else None,
        **_pct(clear, ps),
        evacuated_only=_pct(clear_ev, ps) if incomplete else None,
        runs_with_people_caught=sum(1 for x in caught if x) if field is not None else None,
        max_caught=max(caught) if caught else None,
    )

    # ---- one-at-a-time sensitivity -----------------------------------------------------
    sens = []
    if include_sensitivity and locs:
        def max_ind(speed_k=1.0, pre_k=1.0, det_k=1.0):
            vals, nr = [], 0
            for c in cases:
                t = c.escape_time(c.departure(c.pre * pre_k, det_k), speed_k, net, field, settings)
                if t is None:
                    nr += 1
                else:
                    vals.append(t)
            return (round(max(vals), 1) if vals else None), nr

        base_ind, base_nr = max_ind()
        base_cl = det_sim["clearance_time_s"] if det_sim else None
        items = [("Walking speed", "speed_k", us.sensitivity_speed_pct),
                 ("Pre-movement time", "pre_k", us.sensitivity_pre_movement_pct),
                 ("Detection + alarm time", "det_k", us.sensitivity_response_pct),
                 ("Head count", "people_k", us.sensitivity_people_pct)]
        for label, key, pct in items:
            row = dict(input=label, change_pct=pct, base_max_individual_s=round(base_ind, 1) if base_ind else None,
                       base_clearance_s=base_cl)
            for side, k in (("low", 1 - pct / 100.0), ("high", 1 + pct / 100.0)):
                kw = {key: k}
                if key != "people_k":
                    ind, nr = max_ind(**kw)
                    row[f"{side}_max_individual_s"] = ind
                    row[f"{side}_no_viable_route"] = nr
                else:
                    row[f"{side}_max_individual_s"] = round(base_ind, 1) if base_ind else None
                r = sim(person_params(**kw))
                row[f"{side}_clearance_s"] = r["clearance_time_s"]
            ci = [row.get("low_clearance_s"), row.get("high_clearance_s")]
            row["clearance_swing_s"] = round(abs(ci[1] - ci[0]), 1) if None not in ci else None
            ii = [row.get("low_max_individual_s"), row.get("high_max_individual_s")]
            row["individual_swing_s"] = round(abs(ii[1] - ii[0]), 1) if None not in ii else None
            sens.append(row)
        sens.sort(key=lambda r: -(r["clearance_swing_s"] or r["individual_swing_s"] or 0))

    inputs = dict(
        iterations=N, clearance_iterations=K, seed=us.seed, percentiles=ps,
        speed_factor=describe(us.speed_factor, 1.0),
        pre_movement=([dict(category=c.loc.category, value_s=c.pre, distribution=describe(c.pre_dist, c.pre))
                       for c in {c.loc.category: c for c in cases}.values()] if settings.response.enabled else []),
        sample_pre_movement=us.sample_pre_movement and settings.response.enabled,
        people_variation_pct=us.people_variation_pct,
    )
    warnings = []
    if us.speed_factor.kind == "fixed" and not (settings.response.enabled and us.sample_pre_movement and any(
            c.pre_dist.kind != "fixed" for c in cases)) and us.people_variation_pct == 0:
        warnings.append("No input has a spread: every run gives the same result. Set a speed-factor or pre-movement "
                        "distribution to sample.")
    if N < 100:
        warnings.append(f"Only {N} runs: P90/P95 are rough estimates – compare with the P90 from half the runs")
    if K and K < 30:
        warnings.append(f"Only {K} crowd simulations for the clearance percentiles: treat P90/P95 as rough estimates")
    for row in per_loc:
        if row.get("p90_half_runs_s") and row.get("p90") and abs(row["p90_half_runs_s"] - row["p90"]) > 0.05 * row["p90"]:
            warnings.append(f"{row['name']}: P90 changes by more than 5% between half and all runs – use more runs")
    if field is not None:
        warnings += field.warnings
    return dict(
        kind_detail="uncertainty",
        engine=dict(name=ENGINE_NAME, version=ENGINE_VERSION),
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        drawing=drawing_ref or {}, model_hash=model_hash(model),
        calibration=calibration.model_dump(), settings=settings.model_dump(),
        scenario=scenario.model_dump() if scenario is not None else None,
        inputs=inputs,
        summary=dict(iterations=N, clearance_iterations=K, seed=us.seed,
                     clearance_p50_s=clearance.get("p50"), clearance_p90_s=clearance.get("p90"),
                     clearance_p95_s=clearance.get("p95"),
                     worst_individual_p90_s=_pct(worst, [90.0])["p90"],
                     scenario=scenario.name if scenario is not None else None),
        individual=per_loc,
        worst_individual=dict(samples=len(worst), runs_with_no_viable_route=int(worst_none.sum()), **_pct(worst, ps)),
        clearance=clearance,
        sensitivity=sens,
        warnings=warnings,
        assumptions=[
            "Fixed random seed: the same inputs give the same results.",
            "Each sample of an individual escape time is one person from that location; percentiles are over runs.",
            "Walking-speed factor multiplies all walking, stair and ladder speeds of the person's profile.",
            "Percentiles use linear interpolation between ordered samples.",
            "Sensitivity changes one input at a time from the deterministic case; it does not show interactions.",
            "Distributions are user inputs; the tool has no built-in data for them.",
        ],
    )
