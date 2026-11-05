import math

import pytest

from evaq.calibration import CalibrationError, from_scale_ratio, two_point
from evaq.engine.network import Overrides
from evaq.engine.routing import calculate, heatmap, route_from_point
from evaq.models import Calibration, Destination, DrawingModel, Edge, Level, Location, Node, Settings, Zone


def cal(mpu=1.0):
    return Calibration(status="confirmed", metres_per_unit=mpu, method="two_point", confidence="high")


def grid_model():
    """
    A(0,0) --100-- B(100,0) --100-- C(200,0)=muster M1
    |                                |
    D(0,100) ------- 200 ---------- E(200,100)
    Location L1 at (10,0)
    """
    n = lambda i, x, y, **k: Node(id=i, x=x, y=y, status="confirmed", **k)
    e = lambda i, a, b, **k: Edge(id=i, a=a, b=b, status="confirmed", **k)
    return DrawingModel(
        nodes=[n("A", 0, 0), n("B", 100, 0), n("C", 200, 0), n("D", 0, 100), n("E", 200, 100)],
        edges=[e("AB", "A", "B"), e("BC", "B", "C"), e("AD", "A", "D"), e("DE", "D", "E"), e("EC", "E", "C")],
        locations=[Location(id="L1", name="Compressor Area", x=10, y=0, personnel=5)],
        destinations=[Destination(id="M1", name="Primary Muster", x=200, y=0)],
    )


def test_basic_travel_time_equation():
    s = Settings()
    s.speed_profiles["normal"].horizontal = 1.0
    m = DrawingModel(
        nodes=[Node(id="A", x=0, y=0, status="confirmed"), Node(id="B", x=120, y=0, status="confirmed")],
        edges=[Edge(id="AB", a="A", b="B", status="confirmed")],
        locations=[Location(id="L", name="Pump", x=0, y=0)],
        destinations=[Destination(id="M", name="Muster", x=120, y=0)],
    )
    r = calculate(m, cal(), s)["results"][0]
    assert r["distance_m"] == pytest.approx(120)
    assert r["travel_time_s"] == pytest.approx(120)
    assert r["total_time_s"] == pytest.approx(120)


def test_uncalibrated_refused():
    with pytest.raises(CalibrationError):
        calculate(grid_model(), Calibration(), Settings())
    with pytest.raises(CalibrationError):
        calculate(grid_model(), Calibration(status="suggested", metres_per_unit=0.1), Settings())


def test_two_point_calibration_example():
    c = two_point([0, 0], [50, 0], 10.0)
    assert c.metres_per_unit == pytest.approx(0.2)
    assert c.status == "confirmed"


def test_scale_ratio_with_paper_correction():
    # 1:100 on an A1 sheet printed to A3 (half the long side) → effective 1:200
    a3 = (420 / 25.4 * 72, 297 / 25.4 * 72)
    c = from_scale_ratio(100, a3, "A1")
    assert c.scale_ratio == pytest.approx(200, rel=0.01)
    assert c.metres_per_unit == pytest.approx(25.4 / 72 * 200 / 1000, rel=0.01)


def test_shortest_route_alternative_and_dependency():
    s = Settings()
    run = calculate(grid_model(), cal(), s)
    r = run["results"][0]
    assert r["status"] == "ok"
    assert r["distance_m"] == pytest.approx(190)
    assert r["independent_routes"] == 2
    assert not r["single_route_dependent"]
    assert r["alternatives"], "expected loop route as alternative"
    assert r["alternatives"][0]["distance_m"] == pytest.approx(10 + 100 + 200 + 100)


def test_closure_reroutes_and_single_dependency():
    s = Settings()
    run = calculate(grid_model(), cal(), s, Overrides(closed_edges={"BC"}))
    r = run["results"][0]
    assert r["distance_m"] == pytest.approx(410)
    assert r["single_route_dependent"]
    assert "single_route_dependency" in r["flags"]


def test_no_route_when_disconnected():
    m = grid_model()
    m.edges = [e for e in m.edges if e.id not in ("BC", "EC")]
    r = calculate(m, cal(), Settings())["results"][0]
    assert r["status"] == "no_route"
    assert r.get("total_time_s") is None


def test_proposed_geometry_excluded_unless_allowed():
    m = grid_model()
    for e in m.edges:
        e.status = "proposed"
    r = calculate(m, cal(), Settings())["results"][0]
    assert r["status"] in ("not_connected", "no_route")
    s = Settings(include_proposed=True)
    r = calculate(m, cal(), s)["results"][0]
    assert r["status"] == "ok"
    assert "provisional" in r["flags"]


def test_direction_respected():
    m = grid_model()
    for e in m.edges:
        if e.id == "BC":
            e.directed = True
            e.a, e.b = "C", "B"  # arrow pointing away from muster
    r = calculate(m, cal(), Settings())["results"][0]
    assert r["distance_m"] == pytest.approx(410)


def test_stair_vertical_movement_and_level_rule():
    s = Settings()
    s.speed_profiles["normal"].horizontal = 1.0
    s.speed_profiles["normal"].stair_down = 0.5
    m = DrawingModel(
        levels=[Level(id="L0", name="Grade", elevation_m=0), Level(id="L1", name="Platform", elevation_m=6)],
        nodes=[
            Node(id="P", x=0, y=0, level="L1", status="confirmed"),
            Node(id="S1", x=20, y=0, level="L1", status="confirmed", type="stair_landing"),
            Node(id="S0", x=28, y=0, level="L0", status="confirmed", type="stair_landing"),
            Node(id="G", x=58, y=0, level="L0", status="confirmed"),
        ],
        edges=[
            Edge(id="E1", a="P", b="S1", status="confirmed"),
            Edge(id="ST", a="S1", b="S0", kind="stair", status="confirmed"),
            Edge(id="E2", a="S0", b="G", status="confirmed"),
            Edge(id="BAD", a="P", b="G", status="confirmed"),  # walkway across levels → excluded
        ],
        locations=[Location(id="L", name="Pipe Rack L2", x=0, y=0, level="L1")],
        destinations=[Destination(id="M", name="Muster", x=58, y=0, level="L0")],
    )
    run = calculate(m, cal(), s)
    r = run["results"][0]
    assert "BAD" in run["network"]["segments_excluded"]
    assert r["distance_m"] == pytest.approx(20 + 10 + 30)  # stair pitch √(8²+6²)=10
    assert r["vertical_time_s"] == pytest.approx(10 / 0.5)
    assert r["walk_time_s"] == pytest.approx(50)


def test_delays_reported_separately():
    s = Settings()
    s.speed_profiles["normal"].horizontal = 1.0
    s.delays.door_opening_s = 3
    s.delays.include_pre_movement = True
    s.delays.reaction_s = 30
    m = grid_model()
    m.nodes[1].type = "door"  # B
    r = calculate(m, cal(), s)["results"][0]
    assert r["travel_time_s"] == pytest.approx(190)
    assert r["route_delay_s"] == pytest.approx(3)
    assert r["additional_delay_s"] == pytest.approx(33)
    assert r["total_time_s"] == pytest.approx(223)


def test_obstacle_blocks_access_and_invalid_start():
    m = grid_model()
    m.zones = [Zone(id="Z", kind="obstacle", points=[[-50, -20], [60, -20], [60, -5], [-50, -5]])]
    m.nodes.append(Node(id="F", x=80, y=-30, status="confirmed"))
    m.edges.append(Edge(id="BF", a="B", b="F", status="confirmed"))
    m.locations.append(Location(id="L2", name="In tank", x=10, y=-10))
    m.locations.append(Location(id="L3", name="Behind tank", x=10, y=-30))
    run = calculate(m, cal(), Settings(snap_tolerance_m=80))
    by = {r["location_id"]: r for r in run["results"]}
    assert by["L2"]["status"] == "invalid_start"
    assert by["L3"]["status"] == "ok"
    # access leg cannot pass through the obstacle straight down; it must use another segment
    assert by["L3"]["segments"][0]["kind"] == "access_leg"
    assert by["L3"]["access_leg_m"] == pytest.approx(70)


def test_mobility_impaired_and_assigned_destination():
    m = grid_model()
    m.destinations.append(Destination(id="M2", name="Secondary", x=0, y=100, category="secondary_muster", accessible=False))
    m.locations[0].assigned_destination = "M2"
    s = Settings(destination_mode="assigned")
    r = calculate(m, cal(), s)["results"][0]
    assert r["destination_id"] == "M2"
    m.locations[0].category = "mobility_impaired"
    r = calculate(m, cal(), s)["results"][0]
    assert r["destination_id"] == "M1"
    assert "assigned_destination_unavailable" in r["flags"]


def test_heatmap_values_on_network_only():
    hm = heatmap(grid_model(), cal(), Settings())
    assert hm["segments"]
    for seg in hm["segments"]:
        assert len(seg["points"]) == len(seg["values"])
    vals = [v for s in hm["segments"] for v in s["values"] if v is not None]
    assert min(vals) == pytest.approx(0, abs=1e-6)
    assert max(vals) == pytest.approx(300 / 1.2, rel=0.02)


def test_point_query():
    r = route_from_point(grid_model(), cal(), Settings(), 100, 100)
    assert r["status"] == "ok"
    assert r["distance_m"] == pytest.approx(200)


def test_criteria_flag():
    s = Settings()
    s.criteria.max_travel_time_s = 100
    r = calculate(grid_model(), cal(), s)["results"][0]
    assert "exceeds_criteria" in r["flags"]
