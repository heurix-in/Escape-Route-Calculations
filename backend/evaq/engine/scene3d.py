"""Phase 5: 3D plant scene for playback.

Builds one plain description of the plant in metres from a drawing model, its calibration and (optionally)
a hazard scenario. The browser's 3D view and the headless video export both draw from it, so the two show
the same geometry, and both place people with the positions the agent-based simulation recorded.

Plant frame: e = east (m, drawing x to the right), n = north (m, drawing y upwards on the page), z = up (m).
A drawing point (x, y) in page units maps to e = (x - x0) * mpu, n = (y0 - y) * mpu.
"""
from __future__ import annotations

import math
from typing import Optional

from ..models import VERTICAL_KINDS, DrawingModel, HazardScenario

HAZARD_COLORS = {
    "thermal_radiation": "#F97316",
    "toxic": "#84CC16",
    "flammable": "#DC2626",
    "overpressure": "#7C3AED",
    "smoke_visibility": "#64748B",
}

# display heights only (the calculation does not use them)
OBSTACLE_HEIGHT_M = 3.0
BUILDING_HEIGHT_M = 4.0
WALL_HEIGHT_M = 3.0
HAZARD_HEIGHT_M = 2.5
DEFAULT_DISPLAY_WIDTH_M = 1.0


class PlantFrame:
    def __init__(self, x0: float, y0: float, mpu: float):
        self.x0, self.y0, self.mpu = x0, y0, mpu

    def en(self, x: float, y: float) -> list:
        return [round((x - self.x0) * self.mpu, 3), round((self.y0 - y) * self.mpu, 3)]

    def as_dict(self) -> dict:
        return dict(x0=self.x0, y0=self.y0, metres_per_unit=self.mpu,
                    note="e = (x - x0) * metres_per_unit, n = (y0 - y) * metres_per_unit, z = elevation")


def _frame(model: DrawingModel, mpu: float) -> PlantFrame:
    xs, ys = [], []
    for n in model.nodes:
        xs.append(n.x), ys.append(n.y)
    for e in model.edges:
        for p in e.points:
            xs.append(p[0]), ys.append(p[1])
    for z in model.zones:
        for p in z.points:
            xs.append(p[0]), ys.append(p[1])
    for o in list(model.locations) + list(model.destinations):
        xs.append(o.x), ys.append(o.y)
    if not xs:
        return PlantFrame(0.0, 0.0, mpu)
    return PlantFrame(min(xs), max(ys), mpu)


def _polyline_len(pts) -> float:
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def build_scene(model: DrawingModel, mpu: float, scenario: Optional[HazardScenario] = None) -> dict:
    """Geometry of the plant in metres for 3D display. Display heights of obstacles, buildings, walls and
    hazard zones are for the picture only."""
    fr = _frame(model, mpu)
    elev = {l.id: l.elevation_m for l in model.levels}
    warnings: list[str] = []
    nodes = {n.id: n for n in model.nodes}

    def lz(level: Optional[str]) -> float:
        if level not in elev:
            return 0.0
        return elev[level]

    edges = []
    for e in model.edges:
        a, b = nodes.get(e.a), nodes.get(e.b)
        if a is None or b is None:
            warnings.append(f"Segment {e.id} refers to a missing node and is not shown")
            continue
        pts = [[a.x, a.y]] + [list(p) for p in e.points] + [[b.x, b.y]]
        za = lz(a.level)
        rise = e.rise_m if e.rise_m is not None else lz(b.level) - za
        total = _polyline_len(pts)
        out, run = [], 0.0
        for i, p in enumerate(pts):
            if i:
                run += math.dist(pts[i - 1], p)
            frac = run / total if total > 0 else 0.0
            z = za + rise * frac if (e.kind in VERTICAL_KINDS or a.level != b.level) else za
            out.append(fr.en(p[0], p[1]) + [round(z, 3)])
        edges.append(dict(id=e.id, kind=e.kind, label=e.label, points=out,
                          width_m=e.width_m or DEFAULT_DISPLAY_WIDTH_M, width_given=e.width_m is not None,
                          directed=e.directed, closed=e.closed, provisional=e.status != "confirmed",
                          levels=[a.level, b.level]))

    zones = []
    for z in model.zones:
        if z.kind not in ("obstacle", "building", "wall", "restricted"):
            continue
        if len(z.points) < 2:
            continue
        h = dict(obstacle=OBSTACLE_HEIGHT_M, building=BUILDING_HEIGHT_M, wall=WALL_HEIGHT_M, restricted=0.05)[z.kind]
        zones.append(dict(id=z.id, kind=z.kind, label=z.label, level=z.level, z=lz(z.level), height_m=h,
                          closed=z.kind != "wall", outline=[fr.en(p[0], p[1]) for p in z.points],
                          proposed=z.status != "confirmed"))

    locations = [dict(id=l.id, name=l.name, level=l.level, personnel=l.personnel, category=l.category,
                      position=fr.en(l.x, l.y) + [lz(l.level)]) for l in model.locations]
    destinations = [dict(id=d.id, name=d.name, level=d.level, category=d.category, capacity=d.capacity,
                         available=d.available, position=fr.en(d.x, d.y) + [lz(d.level)])
                    for d in model.destinations]

    hazards = None
    if scenario is not None:
        hazards = hazard_overlay(scenario, mpu, fr, elev)
        warnings += hazards["warnings"]

    allp = [p for e in edges for p in e["points"]] + [l["position"] for l in locations] + \
           [d["position"] for d in destinations] + [p + [z["z"]] for z in zones for p in z["outline"]]
    if allp:
        bounds = dict(min=[min(p[i] for p in allp) for i in range(3)], max=[max(p[i] for p in allp) for i in range(3)])
        bounds["max"][2] = max(bounds["max"][2], bounds["min"][2] + max(
            [z["height_m"] for z in zones] + [0.0]))
    else:
        bounds = dict(min=[0.0, 0.0, 0.0], max=[1.0, 1.0, 1.0])
    return dict(
        units="m",
        frame=fr.as_dict(),
        levels=[dict(id=l.id, name=l.name, elevation_m=l.elevation_m) for l in model.levels],
        edges=edges, zones=zones, locations=locations, destinations=destinations,
        hazards=hazards, bounds=bounds, warnings=warnings,
        display_heights=dict(obstacle_m=OBSTACLE_HEIGHT_M, building_m=BUILDING_HEIGHT_M, wall_m=WALL_HEIGHT_M,
                             hazard_m=HAZARD_HEIGHT_M,
                             note="Heights of obstacles, buildings, walls and hazard zones are for display only"),
    )


def _polys(g) -> list:
    if g is None or g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    return [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]


def hazard_overlay(scenario: HazardScenario, mpu: float, fr: PlantFrame, elev: dict) -> dict:
    """Areas where the scenario's hazards reach the user's impairment limits, by time and level."""
    from .hazard import select_regions

    regions, warns, basis = select_regions(scenario, mpu)
    zmin = min(elev.values()) if elev else 0.0
    zmax = max(elev.values()) if elev else 0.0
    out = []
    for r in regions:
        lvl = r["level"]
        z0 = elev.get(lvl, 0.0) if lvl is not None else zmin
        z1 = (z0 if lvl is not None else zmax) + HAZARD_HEIGHT_M
        for poly in _polys(r["geom"]):
            out.append(dict(time_s=r["time_s"], level=lvl, hazard_type=r["hazard_type"],
                            color=HAZARD_COLORS.get(r["hazard_type"], "#F97316"),
                            z=round(z0, 3), top=round(z1, 3),
                            outline=[fr.en(x, y) for x, y in list(poly.exterior.coords)[:-1]],
                            holes=[[fr.en(x, y) for x, y in list(h.coords)[:-1]] for h in poly.interiors]))
    times = sorted({r["time_s"] for r in out})
    return dict(scenario_id=scenario.id, name=scenario.name, time_dependent=scenario.time_dependent,
                times_s=times, regions=out, basis=basis, warnings=list(warns),
                note="A zone shows from its own time once the hazard reaches the impairment limit "
                     "entered for the scenario")


def active_hazards(hazards: Optional[dict], t: float) -> list:
    """Hazard zones shown at playback time t (each zone from its own time onwards)."""
    if not hazards:
        return []
    return [r for r in hazards["regions"] if r["time_s"] <= t + 1e-9]


# ---------------------------------------------------------------------------
# people at a playback time
# ---------------------------------------------------------------------------
def positions_at(rec: dict, t: float, frame: dict, elevations: Optional[dict] = None) -> list:
    """People's positions in the plant frame at time t, interpolated between the two nearest recorded frames.

    Returns [id, e, n, z, waiting]. Elevation comes from the frame (index 6) when recorded, otherwise from
    the person's level."""
    fr = rec.get("frames") or []
    if not fr:
        return []
    x0, y0, mpu = frame["x0"], frame["y0"], frame["metres_per_unit"]
    elevations = elevations or {}
    lo, hi = 0, len(fr)
    while lo < hi:
        mid = (lo + hi) // 2
        if fr[mid]["t"] <= t:
            lo = mid + 1
        else:
            hi = mid
    i = lo
    a = fr[max(0, i - 1)]
    b = fr[min(len(fr) - 1, i)]
    w = min(1.0, max(0.0, (t - a["t"]) / (b["t"] - a["t"]))) if b["t"] > a["t"] else 0.0
    nb = {p[0]: p for p in b["agents"]}

    def zof(p):
        if len(p) > 6 and p[6] is not None:
            return p[6]
        return elevations.get(p[3], 0.0)

    out = []
    for p in a["agents"]:
        q = nb.get(p[0])
        x, y, z = p[1], p[2], zof(p)
        if q is not None and (q[3] == p[3] or (len(p) > 6 and len(q) > 6)):
            x += (q[1] - p[1]) * w
            y += (q[2] - p[2]) * w
            z += (zof(q) - z) * w
        out.append([p[0], (x - x0) * mpu, (y0 - y) * mpu, z, bool(p[4])])
    return out
