"""Scenario assessment: normal vs scenario routes, muster availability and ASET/RSET.

RSET (required safe escape time) per location, from t = 0 (start of the event):

    RSET = detection + alarm + pre-movement(category) + location start delay
           + travel (walking + vertical) + route delays (doors) + congestion delay

ASET (available safe escape time) per location, from the same origin, on one of two bases
(settings.aset_rset.basis):

    arrival (default): the margin is the least time by which the person clears any point
        of their route (and their start point) before that point is impaired, using the
        time the person actually reaches it; ASET = RSET + margin.
    strict: ASET = earliest time the location or any point of its escape route is
        impaired, even a point the person has already passed; margin = ASET − RSET.

Both are always worked out and reported; the chosen basis gives the main figure and the
pass/flag status. The strict margin is never larger than the arrival margin.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Optional

from .. import ENGINE_NAME, ENGINE_VERSION
from ..calibration import require_confirmed
from ..models import Calibration, DrawingModel, HazardScenario, Settings
from .hazard import INF, HazardField, scenario_route
from .network import Overrides, build_network
from .routing import model_hash, route_location
from .timing import pre_movement_delays, response_times

STATUS_ORDER = ["Unaffected", "Rerouted", "No viable route", "No route in normal conditions"]


def _r(x, n=1):
    return None if x is None or (isinstance(x, float) and math.isinf(x)) else round(x, n)


def rset_breakdown(loc, settings: Settings, sres: dict, congestion_s: float) -> dict:
    if settings.response.enabled:
        rt = response_times(settings, loc.category)
        parts = dict(detection_s=rt["detection_s"], alarm_s=rt["alarm_s"], pre_movement_s=rt["pre_movement_s"])
        other = sum(v for l, v in pre_movement_delays(settings, loc.category)
                    if l not in ("Detection", "Alarm") and not l.startswith("Pre-movement ("))
    else:
        parts = dict(detection_s=0.0, alarm_s=0.0,
                     pre_movement_s=sum(v for _, v in pre_movement_delays(settings, loc.category)))
        other = 0.0
    parts.update(other_allowances_s=other, start_delay_s=loc.start_delay_s,
                 travel_s=sres.get("travel_time_s") or 0.0, route_delays_s=sres.get("route_delay_s") or 0.0,
                 congestion_s=max(0.0, congestion_s or 0.0))
    parts["rset_s"] = sum(parts.values())
    return {k: round(v, 1) for k, v in parts.items()}


def assess(model: DrawingModel, calibration: Calibration, settings: Settings, scenario: HazardScenario,
           overrides: Optional[Overrides] = None, include_congestion: bool = True,
           drawing_ref: Optional[dict] = None) -> dict:
    from . import congestion

    mpu = require_confirmed(calibration)
    ov = overrides or Overrides()
    net = build_network(model, mpu, settings, ov)
    levels = {n.level for n in model.nodes} | {l.level for l in model.locations}
    field = HazardField(scenario, mpu, levels).attach(net, model, settings)
    locs = [l for l in model.locations if l.status == "confirmed"]
    normal = {l.id: route_location(net, l, model, settings, ov, with_alternatives=False, keep_path=True) for l in locs}
    scen = {l.id: scenario_route(net, field, l, model, settings, ov, normal[l.id]) for l in locs}

    sim = None
    if include_congestion and locs:
        routes = {}
        for l in locs:
            r = dict(scen[l.id])
            if "node_path" not in r:
                r.setdefault("warnings", []).insert(0, r.get("reason") or r.get("scenario_status", "no route"))
            routes[l.id] = r
        sim = congestion.simulate(model, calibration, settings, ov, routes=routes, hazard=field, net=net)
    sim_loc = {li["location_id"]: li for li in (sim["locations"] if sim else [])}

    rows = []
    min_margin = settings.aset_rset.min_margin_s
    basis = settings.aset_rset.basis
    for l in locs:
        n, s = normal[l.id], scen[l.id]
        cong = (sim_loc.get(l.id) or {}).get("congestion_delay_s") or 0.0
        row = dict(
            location_id=l.id, name=l.name, personnel=l.personnel, category=l.category, level=l.level,
            normal_status=n["status"], normal_destination=n.get("destination_name"),
            normal_distance_m=n.get("distance_m"), normal_time_s=n.get("total_time_s"),
            scenario_status=s.get("scenario_status"), scenario_destination=s.get("destination_name"),
            scenario_distance_m=s.get("distance_m"), scenario_time_s=s.get("total_time_s"),
            departure_s=s.get("departure_s"), location_impaired_s=s.get("location_impaired_s"),
            route_first_impaired_s=s.get("route_first_impaired_s"),
            normal_route_block=s.get("normal_route_block"), reason=s.get("reason"),
            flags=list(s.get("flags", [])), warnings=list(s.get("warnings", [])),
            edge_ids=s.get("edge_ids"), path_coords=s.get("path_coords"),
            normal_edge_ids=n.get("edge_ids"), normal_path_coords=n.get("path_coords"),
            caught_by_hazard=(sim_loc.get(l.id) or {}).get("caught_by_hazard"),
        )
        if n.get("total_time_s") is not None and s.get("total_time_s") is not None:
            inc = s["total_time_s"] - n["total_time_s"]
            row["increase_s"] = round(inc, 1)
            row["increase_pct"] = round(100.0 * inc / n["total_time_s"], 1) if n["total_time_s"] > 0 else None
        if "node_path" in s:
            br = rset_breakdown(l, settings, s, cong)
            T_loc = s.get("location_impaired_s")
            T_rt = s.get("route_first_impaired_s")
            strict_aset = min(x for x in (T_loc, T_rt, INF) if x is not None)
            along = min((T_loc - s["departure_s"]) if T_loc is not None else INF,
                        s.get("route_slack_s") if s.get("route_slack_s") is not None else INF) - (cong or 0.0)
            strict_margin = None if math.isinf(strict_aset) else strict_aset - br["rset_s"]
            arrival_margin = None if math.isinf(along) else along
            arrival_aset = None if arrival_margin is None else br["rset_s"] + arrival_margin
            row["rset"] = br
            row["aset_basis"] = basis
            row["aset_strict_s"] = _r(strict_aset)
            row["margin_strict_s"] = _r(strict_margin) if strict_margin is not None else None
            row["aset_arrival_s"] = _r(arrival_aset) if arrival_aset is not None else None
            row["margin_arrival_s"] = _r(arrival_margin) if arrival_margin is not None else None
            row["margin_along_route_s"] = row["margin_arrival_s"]
            if basis == "strict":
                aset, margin = (None if math.isinf(strict_aset) else strict_aset), strict_margin
            else:
                aset, margin = arrival_aset, arrival_margin
            row["aset_s"] = _r(aset) if aset is not None else None
            row["margin_s"] = _r(margin) if margin is not None else None
            if margin is None:
                row["aset_status"] = "Not reached by the hazard"
            elif margin < min_margin:
                row["aset_status"] = "Margin below limit" if margin >= 0 else "Negative margin"
            else:
                row["aset_status"] = "OK"
            if row.get("caught_by_hazard"):
                row["aset_status"] = "Negative margin"
                row["warnings"].append(f"{row['caught_by_hazard']} person(s) reach a segment after the hazard does "
                                       "when congestion is included")
        else:
            row["aset_status"] = "No viable route"
            row["rset"] = None
            row["aset_s"] = _r(s.get("location_impaired_s") if s.get("location_impaired_s") is not None else INF)
        rows.append(row)

    # destinations / muster points
    dests = []
    n_load: dict = {}
    s_load: dict = {}
    for l in locs:
        if normal[l.id].get("destination_id"):
            n_load[normal[l.id]["destination_id"]] = n_load.get(normal[l.id]["destination_id"], 0) + l.personnel
        if scen[l.id].get("destination_id"):
            s_load[scen[l.id]["destination_id"]] = s_load.get(scen[l.id]["destination_id"], 0) + l.personnel
    for d in model.destinations:
        T = field.destination_time(d.id)
        usable = d.available and d.id not in ov.unavailable_destinations and field.destination_usable(d.id)
        cap = d.capacity
        dests.append(dict(
            destination_id=d.id, name=d.name, category=d.category, impaired_s=_r(T),
            usable=usable, rule=scenario.destination_rule,
            wind=field.wind_relation(*(net.pos.get(f"destination:{d.id}", (d.x, d.y)))),
            persons_normal=n_load.get(d.id, 0), persons_scenario=s_load.get(d.id, 0), capacity=cap,
            over_capacity=cap is not None and s_load.get(d.id, 0) > cap,
            reason=(None if usable else
                    ("not available" if not d.available or d.id in ov.unavailable_destinations else
                     f"inside the hazard zone from {T:.0f} s")),
        ))

    counts = {k: sum(1 for r in rows if r["scenario_status"] == k) for k in STATUS_ORDER}
    people = {k: sum(r["personnel"] for r in rows if r["scenario_status"] == k) for k in STATUS_ORDER}
    margins = [r["margin_s"] for r in rows if r.get("margin_s") is not None]
    warnings = list(field.warnings)
    if field.empty:
        warnings.insert(0, "No impaired area: no hazard data with an entered limit – every location is unaffected")
    if not scenario.time_dependent:
        warnings.append("Scenario is not time-dependent: every footprint is applied from the release time "
                        "(worst-case envelope)")
    if not settings.response.enabled:
        warnings.append("The response time line (detection, alarm, pre-movement) is off: people are assumed to leave "
                        "at t = 0 plus any older pre-movement allowances")
    unusable = [d["name"] for d in dests if not d["usable"]]
    if unusable:
        warnings.append("Muster points / destinations not usable in this scenario: " + ", ".join(unusable))
    for d in dests:
        if d["over_capacity"]:
            warnings.append(f"Destination '{d['name']}' receives {d['persons_scenario']} persons in this scenario > "
                            f"capacity {d['capacity']}")
    if sim and sim.get("caught_by_hazard"):
        warnings.append(f"{sim['caught_by_hazard']} person(s) are caught by the hazard when congestion is included")
    summary = dict(
        locations=len(rows),
        unaffected=counts["Unaffected"], rerouted=counts["Rerouted"],
        no_viable_route=counts["No viable route"], no_route_normal=counts["No route in normal conditions"],
        persons_unaffected=people["Unaffected"], persons_rerouted=people["Rerouted"],
        persons_no_viable_route=people["No viable route"],
        max_increase_s=max((r["increase_s"] for r in rows if r.get("increase_s") is not None), default=None),
        aset_basis=basis,
        min_margin_s=min(margins) if margins else None,
        min_margin_strict_s=min((r["margin_strict_s"] for r in rows if r.get("margin_strict_s") is not None),
                                default=None),
        min_margin_arrival_s=min((r["margin_arrival_s"] for r in rows if r.get("margin_arrival_s") is not None),
                                 default=None),
        negative_margin=sum(1 for r in rows if r["aset_status"] == "Negative margin"),
        below_margin=sum(1 for r in rows if r["aset_status"] in ("Margin below limit", "Negative margin")),
        destinations_unusable=len(unusable),
        clearance_time_s=sim["clearance_time_s"] if sim else None,
        evacuated=sim["evacuated"] if sim else None,
        stranded=sim["stranded_persons"] if sim else None,
        caught_by_hazard=sim.get("caught_by_hazard") if sim else None,
    )
    assumptions = [
        "Time origin t = 0 is the start of the event; hazard footprints apply at the scenario release time plus "
        "their own time; people leave at detection + alarm + pre-movement (+ any location start delay).",
        "Impairment limits are user inputs, not regulatory values; hazard types without a limit are not assessed.",
        "For contour data the contour at or just on the safe side of the limit is used (conservative); grid data "
        "is compared cell by cell.",
        "Once a point is impaired it stays impaired (clouds are not treated as clearing).",
        "Hazard data without a level applies to every level (plan view); give a level to limit it to one deck.",
        "A segment can be used only if the person reaches every point of it before that point is impaired; points "
        "on a zone boundary count as impaired.",
        "People keep their normal route when the hazard does not reach it before they pass; otherwise the fastest "
        "viable route is used (earliest arrival). Waiting never helps because zones only grow.",
        ("Muster points impaired at any time in the data are not used." if scenario.destination_rule == "any_time"
         else "Muster points may be used if people arrive before they are impaired."),
        ("ASET basis 'arrival': the margin is the least time by which the person clears any point of their "
         "route (and their start) before it is impaired, at the time they actually reach it; ASET = RSET + margin. "
         "The strict figure (first impairment anywhere on the route, even behind the person) is also reported."
         if basis == "arrival" else
         "ASET basis 'strict': ASET is the earliest time the location or any point of its route is impaired, even "
         "a point the person has already passed; margin = ASET − RSET. The arrival-based margin is also reported."),
        ("Congestion delay comes from the crowd simulation on the scenario routes; anybody who enters a segment "
         "after the hazard reached it is counted as caught by the hazard." if include_congestion else
         "Congestion is not included (free-flow times)."),
        "Hazard effects on walking speed (e.g. smoke) are not modelled beyond the general visibility factor.",
        "This is an engineering screening tool; results are not a validated consequence or evacuation model.",
    ]
    return dict(
        engine=dict(name=ENGINE_NAME, version=ENGINE_VERSION),
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        drawing=drawing_ref or {},
        model_hash=model_hash(model),
        calibration=calibration.model_dump(),
        settings=settings.model_dump(),
        overrides=dict(closed_edges=sorted(ov.closed_edges), closed_nodes=sorted(ov.closed_nodes),
                       unavailable_destinations=sorted(ov.unavailable_destinations)),
        scenario=scenario.model_dump(),
        hazard=field.summary(),
        summary=summary,
        locations=rows,
        destinations=dests,
        simulation=(dict(status=sim["status"], clearance_time_s=sim["clearance_time_s"],
                         evacuated=sim["evacuated"], population=sim["population"],
                         stranded=sim["stranded_persons"], caught_by_hazard=sim.get("caught_by_hazard"),
                         caught_details=sim.get("caught_details", [])[:50],
                         rerouting=sim.get("rerouting"), bottlenecks=sim["bottlenecks"][:10])
                    if sim else None),
        warnings=warnings,
        assumptions=assumptions,
    )
