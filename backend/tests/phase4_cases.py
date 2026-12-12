"""Shared hand-worked cases for the Phase 4 tests.

Plan (1 page unit = 1 m, walking 1.2 m/s, no density slowdown):

    S(0,0) --A 30 m-- J1(30,0) --B 30 m-- M1 (60,0)          normal route 60 m = 50 s
    |
    C 48 m
    |
    U(0,48) --D 36 m-- M2 (36,48)                             other route 84 m = 70 s

Response time line: detection 10 s + alarm 5 s + pre-movement 15 s = leave at t = 30 s.
Normal escape time 30 + 50 = 80 s; other route 30 + 70 = 100 s.

Jet fire: thermal contours 5 / 12.5 / 37.5 kW/m2 as squares centred on (45, 0) with half-sides 10 / 5 / 2 m.
With a 12.5 kW/m2 limit the impaired strip on route B is x = 40 … 50 m. Walking the normal route a person
is at x = 40 m at 30 + 40/1.2 = 63.3 s and at x = 50 m at 30 + 50/1.2 = 71.7 s, so the normal route stays
usable only if the fire reaches the strip after 71.7 s.
"""
from evaq.models import (Calibration, CoordinateMapping, Destination, DrawingModel, Edge, HazardFootprint,
                         HazardScenario, ImpairmentLimit, Location, Node, Settings)


def cal():
    return Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")


def N(i, x, y, **k):
    return Node(id=i, x=x, y=y, status="confirmed", **k)


def E(i, a, b, **k):
    return Edge(id=i, a=a, b=b, status="confirmed", **k)


def plan(split=False, personnel=1, category=None):
    nodes = [N("S", 0, 0), N("J1", 30, 0), N("M1n", 60, 0), N("U", 0, 48), N("M2n", 36, 48)]
    if split:  # same geometry, route B cut into three segments inside/around the hazard strip
        nodes += [N("X1", 38, 0), N("X2", 45, 0)]
        edges = [E("A", "S", "J1"), E("B1", "J1", "X1"), E("B2", "X1", "X2"), E("B3", "X2", "M1n")]
    else:
        edges = [E("A", "S", "J1"), E("B", "J1", "M1n")]
    edges += [E("C", "S", "U"), E("D", "U", "M2n")]
    kw = {"category": category} if category else {}
    return DrawingModel(
        nodes=nodes, edges=edges,
        locations=[Location(id="L1", name="Pump", x=0, y=0, personnel=personnel, **kw)],
        destinations=[Destination(id="M1", name="Muster 1", x=60, y=0),
                      Destination(id="M2", name="Muster 2", x=36, y=48)])


def sq(cx, cy, h):
    return [[cx - h, cy - h], [cx + h, cy - h], [cx + h, cy + h], [cx - h, cy + h]]


def jet_fire(t, limit=12.5, release=0.0, time_dependent=True, extra=()):
    fps = [HazardFootprint(id=f"f{v}", hazard_type="thermal_radiation", value=v, unit="kW/m2", time_s=t,
                           points=sq(45, 0, h)) for v, h in ((5, 10), (12.5, 5), (37.5, 2))]
    fps += list(extra)
    return HazardScenario(id="s1", name="Jet fire", footprints=fps, mapping=CoordinateMapping(units="page"),
                          release_time_s=release, time_dependent=time_dependent,
                          limits=[ImpairmentLimit(hazard_type="thermal_radiation", value=limit, unit="kW/m2")])


def settings(response=True):
    s = Settings()
    s.congestion.use_density_speed = False
    if response:
        s.response.enabled = True
        s.response.detection_s = 10
        s.response.alarm_s = 5
        s.response.default_pre_movement_s = 15
    return s
