"""Phase 3 escape route analysis regression tests.

Every case is a small drawing with a result that can be worked out by hand.
The expected value and how it was derived are written next to each check.

Units: 1 page unit = 1 m (calibration ``metres_per_unit=1.0``).
Default speeds (normal walking): horizontal 1.2 m/s, stair down 0.7 m/s along
the pitch, ladder 0.3 m/s vertical. Mobility-impaired: horizontal 0.5 m/s,
stair down 0.2 m/s, cannot use ladders.

Criteria values used here are arbitrary test inputs, not regulatory values.
"""
from __future__ import annotations

import pytest

from evaq.engine.routing import calculate
from evaq.models import (Area, Calibration, CriteriaSet, Destination, DrawingModel, Edge, Level, Location, Node,
                         Settings)

CAL = Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")


def N(i, x, y, level="L0", **k):
    return Node(id=i, x=x, y=y, level=level, status="confirmed", **k)


def E(i, a, b, **k):
    return Edge(id=i, a=a, b=b, status="confirmed", **k)


def run(model, settings=None, **kw):
    return calculate(model, CAL, settings or Settings(), **kw)


def res(r, loc="L"):
    return next(x for x in r["results"] if x["location_id"] == loc)


def with_criteria(*sets, default=None, **cat):
    s = Settings()
    s.escape.criteria_sets = list(sets)
    s.escape.default_criteria_id = default
    s.escape.area_category_criteria = dict(cat)
    return s


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------


def tee(loc_xy=(40, 20)):
    """A(0,0)–J(40,0)–B(80,0) walkway, muster at B; spur J–S(40,20).

    Dead ends (direction ignored, no destination on them):
      * J→S, 20 m (tip S)
      * J→A, 40 m (tip A)
    J→B leads to the muster point, so it is not a dead end.
    """
    return DrawingModel(
        nodes=[N("A", 0, 0), N("J", 40, 0), N("B", 80, 0), N("S", 40, 20, type="door", width_m=0.8)],
        edges=[E("AJ", "A", "J", width_m=2.0), E("JB", "J", "B", width_m=2.0), E("JS", "J", "S", width_m=1.0)],
        locations=[Location(id="L", name="Spur end", x=loc_xy[0], y=loc_xy[1], personnel=4)],
        destinations=[Destination(id="M", name="Muster", x=80, y=0, capacity=10)])


def ring(loc_xy=(-10, 0)):
    """Square ring J(0,0)–P(30,0)–Q(30,40)–R(0,40)–J, muster X(60,20) reached from P and from Q.

    P–X and Q–X are each √(30²+20²) = 36.056 m. A spur S(-10,0)–J of 10 m.
    From J there are two routes that share no junction: J–P–X and J–R–Q–X.
    """
    return DrawingModel(
        nodes=[N("S", -10, 0), N("J", 0, 0), N("P", 30, 0), N("Q", 30, 40), N("R", 0, 40), N("X", 60, 20)],
        edges=[E("SJ", "S", "J"), E("JP", "J", "P"), E("PQ", "P", "Q"), E("QR", "Q", "R"), E("RJ", "R", "J"),
               E("PX", "P", "X"), E("QX", "Q", "X")],
        locations=[Location(id="L", name="Start", x=loc_xy[0], y=loc_xy[1], personnel=2)],
        destinations=[Destination(id="M", name="Muster", x=60, y=0 + 20)])


def two_level(category="normal"):
    """Platform on L1 (+6 m) with a ladder at one end and a stair at the other; muster at the ladder foot.

    Platform P1(0,0)–P2(40,0) on L1; start X at (10,0) on L1.
    Ladder LAD: P1(0,0,L1) → G1(0,-8,L0): plan 8 m, rise 6 m, ladder travel = max(6, 8) = 8 m.
    Stair ST:   P2(40,0,L1) → G2(40,-8,L0): plan 8 m, rise 6 m, pitch √(8²+6²) = 10 m.
    Ground GW:  G2 → G1, 40 m. Muster at G1.

    Normal walking:
      ladder route = 10/1.2 + 8/0.3 = 8.333 + 26.667 = 35.000 s, 18 m
      stair route  = 30/1.2 + 10/0.7 + 40/1.2 = 25 + 14.286 + 33.333 = 72.619 s, 80 m
    Mobility-impaired (no ladder): 30/0.5 + 10/0.2 + 40/0.5 = 60 + 50 + 80 = 190.0 s
    """
    return DrawingModel(
        levels=[Level(id="L0", name="Grade", elevation_m=0.0), Level(id="L1", name="Platform", elevation_m=6.0)],
        nodes=[N("P1", 0, 0, "L1"), N("P2", 40, 0, "L1"), N("G1", 0, -8), N("G2", 40, -8)],
        edges=[E("PL", "P1", "P2", kind="platform", width_m=1.0), E("LAD", "P1", "G1", kind="ladder", width_m=0.6),
               E("ST", "P2", "G2", kind="stair", width_m=1.0), E("GW", "G2", "G1", width_m=2.0)],
        locations=[Location(id="L", name="Platform", x=10, y=0, level="L1", personnel=1, category=category)],
        destinations=[Destination(id="M", name="Muster", x=0, y=-8)])


def long_corridor(area_personnel=10, capacity=None, with_location=False):
    """Walkway A(0,0)–B(100,0), muster at B. Area outline (0,-5)–(20,-5)–(20,5)–(0,5) around A.

    Farthest credible point in the area: a far corner, (0,±5): 5 m access leg + 100 m
    = 105 m, 105/1.2 = 87.5 s. (The farthest point on the walkway, A, is 100 m = 83.33 s.)
    """
    locs = [Location(id="L", name="At A", x=0, y=0, personnel=3)] if with_location else []
    return DrawingModel(
        nodes=[N("A", 0, 0), N("B", 100, 0)], edges=[E("AB", "A", "B", width_m=3.0)],
        locations=locs,
        destinations=[Destination(id="M", name="Muster", x=100, y=0, capacity=capacity)],
        areas=[Area(id="AR", name="Process area", category="process", personnel=area_personnel,
                    points=[[0, -5], [20, -5], [20, 5], [0, 5]])])


# ---------------------------------------------------------------------------
# dead ends
# ---------------------------------------------------------------------------


def test_dead_ends_found_with_lengths():
    r = run(tee())
    de = {b["tip"]: b for b in r["escape_analysis"]["dead_ends"]}
    # J→S 20 m and J→A 40 m; J→B ends at the muster point and is not a dead end
    assert set(de) == {"door S", "junction A"}
    assert de["door S"]["length_m"] == pytest.approx(20.0, abs=0.01)
    assert de["junction A"]["length_m"] == pytest.approx(40.0, abs=0.01)
    assert de["door S"]["junction"] == "junction J"
    assert de["door S"]["ends_at_door"] is True
    assert [o["id"] for o in de["door S"]["occupied_by"]] == ["L"]
    assert de["junction A"]["occupied_by"] == []


def test_location_dead_end_travel_includes_access_leg():
    # start 5 m east of the spur end S: access leg 5 m + 20 m along the spur = 25 m
    r = run(tee(loc_xy=(45, 20)))
    e = res(r)["escape"]
    assert e["dead_end_m"] == pytest.approx(25.0, abs=0.01)


def test_branch_leading_to_destination_is_not_dead_end():
    # A single walkway to the muster point is a single route (common path), not a dead end.
    m = DrawingModel(nodes=[N("A", 0, 0), N("B", 50, 0)], edges=[E("AB", "A", "B")],
                     locations=[Location(id="L", name="A", x=0, y=0, personnel=1)],
                     destinations=[Destination(id="M", name="M", x=50, y=0)])
    r = run(m)
    assert r["escape_analysis"]["dead_ends"] == []
    assert res(r)["escape"]["dead_end_m"] == 0.0
    assert res(r)["escape"]["common_path_m"] == pytest.approx(50.0, abs=0.01)


# ---------------------------------------------------------------------------
# common path, independent routes, single points of failure
# ---------------------------------------------------------------------------


def test_common_path_ends_where_two_independent_routes_start():
    # From S the only way is the 10 m spur to J; from J two routes share no junction.
    r = run(ring())
    e = res(r)["escape"]
    assert e["common_path_m"] == pytest.approx(10.0, abs=0.01)
    assert e["common_path_end"] == "junction J"
    assert e["node_independent_routes"] == 1
    assert [(s["kind"], s["id"]) for s in e["single_points_of_failure"]] == [("node", "J")]


def test_start_on_ring_has_two_independent_routes():
    r = run(ring(loc_xy=(15, 0)))  # on J–P, halfway
    e = res(r)["escape"]
    assert e["node_independent_routes"] == 2
    assert e["common_path_m"] == pytest.approx(0.0, abs=0.01)
    assert e["single_points_of_failure"] == []
    assert r["escape_analysis"]["single_points_of_failure"] == []


def test_single_route_common_path_runs_to_destination():
    # Tee: from S the route is S→J→B. From J the only way on is J→B (A is a dead end),
    # so the common path is the whole route: 20 + 40 = 60 m.
    r = run(tee())
    e = res(r)["escape"]
    assert e["common_path_m"] == pytest.approx(60.0, abs=0.01)
    assert e["common_path_ends_by"] == "reached destination"
    assert e["node_independent_routes"] == 1
    spof = [(s["kind"], s["id"]) for s in e["single_points_of_failure"]]
    assert ("node", "J") in spof and ("segment", "JB") in spof
    net_spof = {s["id"]: s for s in r["escape_analysis"]["single_points_of_failure"]}
    assert net_spof["J"]["used_by"] == ["L"] and net_spof["J"]["personnel"] == 4


def test_closed_junction_changes_independence():
    from evaq.engine.network import Overrides

    # Closing R leaves only J–P–X (and P–Q–X, which also passes P): independence from J drops to 1.
    r = run(ring(loc_xy=(0, 0)), overrides=Overrides(closed_nodes={"R"}))
    e = res(r)["escape"]
    assert e["node_independent_routes"] == 1
    assert ("node", "P") in [(s["kind"], s["id"]) for s in e["single_points_of_failure"]]


# ---------------------------------------------------------------------------
# stairs, ladders and levels
# ---------------------------------------------------------------------------


def test_ladder_route_and_vertical_summary():
    r = run(two_level())
    x = res(r)
    assert x["total_time_s"] == pytest.approx(35.0, abs=0.01)
    assert x["distance_m"] == pytest.approx(18.0, abs=0.01)
    v = x["escape"]["vertical"]
    assert v["levels"] == ["L1", "L0"]
    assert v["descent_m"] == pytest.approx(6.0) and v["ascent_m"] == 0
    assert v["ladders"] == ["LAD"] and v["stairs"] == []
    # ladder and stair give two routes that share no junction
    assert x["escape"]["node_independent_routes"] == 2


def test_ladder_last_resort_and_not_allowed():
    s = Settings()
    s.vertical.ladder_use = "last_resort"  # ladder weighed x3 for route choice: 8.333 + 80 = 88.3 > 72.6
    x = res(run(two_level(), s))
    assert x["total_time_s"] == pytest.approx(72.62, abs=0.01)  # reported time is the real time of the stair route
    assert x["escape"]["vertical"]["stairs"] == ["ST"]
    s = Settings()
    s.vertical.ladder_use = "not_allowed"
    r = run(two_level(), s)
    assert res(r)["total_time_s"] == pytest.approx(72.62, abs=0.01)
    assert "LAD" in r["network"]["segments_excluded"]


def test_mobility_impaired_never_uses_ladder():
    x = res(run(two_level(category="mobility_impaired")))
    assert x["total_time_s"] == pytest.approx(190.0, abs=0.01)
    assert x["escape"]["vertical"]["ladders"] == []
    # for this person only the stair route exists, so the start has one usable route
    assert x["escape"]["node_independent_routes"] == 1


def test_ladder_transfer_time_and_down_only():
    s = Settings()
    s.vertical.ladder_transfer_s = 5.0
    assert res(run(two_level(), s))["total_time_s"] == pytest.approx(40.0, abs=0.01)
    # down-only ladder: someone on the ground cannot climb it; muster on the platform at P2
    m = two_level()
    m.locations = [Location(id="L", name="Ground", x=0, y=-8, personnel=1)]
    m.destinations = [Destination(id="M", name="Platform muster", x=40, y=0, level="L1")]
    s = Settings()
    s.vertical.ladder_direction = "down_only"
    x = res(run(m, s))
    # only G1→G2 (40 m, 33.333 s) then up the stair: 10 m / 0.5 m/s = 20 s → 53.33 s
    assert x["total_time_s"] == pytest.approx(53.33, abs=0.01)
    assert x["escape"]["vertical"]["ascent_m"] == pytest.approx(6.0)


def test_rise_mismatch_warning():
    m = two_level()
    m.edges = [e if e.id != "ST" else E("ST", "P2", "G2", kind="stair", rise_m=-4.0) for e in m.edges]
    r = run(m)
    assert any("ST" in w and "differs from the level elevations" in w for w in r["warnings"])


# ---------------------------------------------------------------------------
# areas – farthest credible occupied point
# ---------------------------------------------------------------------------


def test_area_farthest_point_is_far_corner():
    r = run(long_corridor())
    a = r["escape_analysis"]["areas"][0]
    wp = a["worst_point"]
    assert wp["source"] == "corner" and wp["xy"][0] == 0 and abs(wp["xy"][1]) == 5
    assert wp["estimated_time_s"] == pytest.approx(87.5, abs=0.05)
    w = a["worst"]
    assert w["distance_m"] == pytest.approx(105.0, abs=0.01)
    assert w["total_time_s"] == pytest.approx(87.5, abs=0.01)
    assert a["interior_points_beyond_snap"] == 0


def test_area_worst_point_drives_verdict_and_capacity():
    crit = CriteriaSet(id="C", name="Test 85 s", max_travel_time_s=85)
    # location at A: 100 m = 83.33 s passes; the far corner (87.5 s) fails
    r = run(long_corridor(area_personnel=0, with_location=True), with_criteria(crit, default="C"))
    assert res(r)["assessment"]["verdict"] == "pass"
    a = r["escape_analysis"]["areas"][0]
    assert a["assessment"]["verdict"] == "fail"
    assert any("Escape time 87.5 s exceeds 85.0 s by 2.5 s" in t for t in a["assessment"]["reasons"])
    # area head count with no locations is counted at the destination the worst point uses
    r = run(long_corridor(area_personnel=10, capacity=8), with_criteria(crit, default="C"))
    d = r["destinations"][0]
    assert d["assigned"] == 10 and d["assigned_from_areas"] == 10 and d["over_capacity"]
    assert any("includes 10 from area head counts" in w for w in r["warnings"])


def test_area_points_beyond_snap_need_review():
    s = with_criteria(CriteriaSet(id="C", name="Test", max_travel_time_s=500), default="C")
    s.snap_tolerance_m = 3.0  # corners and grid points 5 m from the walkway are now out of reach
    m = long_corridor()
    m.areas[0].points = [[0, -5], [20, -5], [20, 5], [0, 5]]
    r = run(m, s)
    a = r["escape_analysis"]["areas"][0]
    assert a["interior_points_beyond_snap"] == 4  # the four corners; grid points (5,0) and (15,0) lie on the walkway
    assert a["assessment"]["verdict"] == "review"


# ---------------------------------------------------------------------------
# criteria and pass/fail with reasons
# ---------------------------------------------------------------------------


def corridor60():
    return DrawingModel(nodes=[N("A", 0, 0), N("B", 60, 0)], edges=[E("E0", "A", "B", width_m=3.0)],
                        locations=[Location(id="L", name="Start", x=0, y=0, personnel=1)],
                        destinations=[Destination(id="M", name="Muster", x=60, y=0)])


def test_time_criterion_fail_reason_and_margin():
    # 60 m / 1.2 m/s = 50.0 s against 45 s: +5.0 s, +11 %
    r = run(corridor60(), with_criteria(CriteriaSet(id="C", name="Test 45 s", max_travel_time_s=45), default="C"))
    x = res(r)
    a = x["assessment"]
    assert a["verdict"] == "fail" and x["status"] == "exceeds_criteria"
    chk = next(c for c in a["checks"] if c["check"] == "time")
    assert chk["value"] == pytest.approx(50.0) and chk["limit"] == 45 and chk["margin"] == pytest.approx(5.0)
    assert a["reasons"][0].startswith("Escape time 50.0 s exceeds 45.0 s by 5.0 s, +11%")
    assert "segment E0" in a["reasons"][0]
    assert r["summary"]["verdict_fail"] == 1


def test_time_criterion_pass():
    r = run(corridor60(), with_criteria(CriteriaSet(id="C", name="Test 60 s", max_travel_time_s=60), default="C"))
    assert res(r)["assessment"]["verdict"] == "pass"
    assert res(r)["status"] == "ok"


def test_no_criteria_is_not_assessed_and_old_results_unchanged():
    r = run(corridor60())
    x = res(r)
    assert x["assessment"]["verdict"] == "not_assessed"
    assert x["status"] == "ok" and x["total_time_s"] == pytest.approx(50.0)


def test_dead_end_and_common_path_criteria():
    c = CriteriaSet(id="C", name="Test", max_dead_end_m=15, max_common_path_m=50)
    r = run(tee(), with_criteria(c, default="C"))
    a = res(r)["assessment"]
    # dead end 20 m > 15 m; common path 60 m > 50 m
    by = {k["check"]: k for k in a["checks"]}
    assert by["dead_end"]["result"] == "fail" and by["dead_end"]["margin"] == pytest.approx(5.0)
    assert by["common_path"]["result"] == "fail" and by["common_path"]["margin"] == pytest.approx(10.0)
    assert a["verdict"] == "fail" and len(a["reasons"]) == 2


def test_independent_routes_criterion():
    c = CriteriaSet(id="C", name="Two routes", min_independent_routes=2)
    assert res(run(ring(loc_xy=(15, 0)), with_criteria(c, default="C")))["assessment"]["verdict"] == "pass"
    a = res(run(ring(), with_criteria(c, default="C")))["assessment"]
    assert a["verdict"] == "fail"
    assert "Independent routes 1 is below the minimum 2" in a["reasons"][0] and "junction J" in a["reasons"][0]


def test_width_checks():
    # route S→J→B: JS 1.0 m, JB 2.0 m
    c = CriteriaSet(id="C", name="Widths", min_route_width_m=1.2)
    a = res(run(tee(), with_criteria(c, default="C")))["assessment"]
    by = {k["check"]: k for k in a["checks"]}
    assert by["route_width"]["result"] == "fail" and by["route_width"]["value"] == 1.0 and "JS" in by["route_width"]["driver"]
    # a 0.8 m door half way along a 60 m walkway
    m = DrawingModel(nodes=[N("A", 0, 0), N("D", 30, 0, type="door", width_m=0.8), N("B", 60, 0)],
                     edges=[E("AD", "A", "D", width_m=3.0), E("DB", "D", "B", width_m=3.0)],
                     locations=[Location(id="L", name="Start", x=0, y=0, personnel=1)],
                     destinations=[Destination(id="M", name="Muster", x=60, y=0)])
    a = res(run(m, with_criteria(CriteriaSet(id="C", name="Doors", min_door_width_m=0.9), default="C")))["assessment"]
    by = {k["check"]: k for k in a["checks"]}
    assert by["door_width"]["result"] == "fail" and by["door_width"]["value"] == 0.8 and by["door_width"]["driver"] == "D"
    # widths not entered → review, not pass
    m = corridor60()
    m.edges[0].width_m = None
    a = res(run(m, with_criteria(CriteriaSet(id="C", name="W", min_route_width_m=1.0), default="C")))["assessment"]
    assert a["verdict"] == "review" and "not checked" in a["reasons"][0]


def test_ladder_and_upward_travel_criteria():
    c = CriteriaSet(id="C", name="No ladders", allow_ladder=False)
    a = res(run(two_level(), with_criteria(c, default="C")))["assessment"]
    assert a["verdict"] == "fail" and "ladder LAD" in a["reasons"][0]


def test_provisional_result_cannot_pass():
    m = corridor60()
    m.edges[0].status = "proposed"
    s = with_criteria(CriteriaSet(id="C", name="Test 60 s", max_travel_time_s=60), default="C")
    s.include_proposed = True
    a = res(run(m, s))["assessment"]
    assert a["verdict"] == "review"
    assert any("PROVISIONAL" in t for t in a["reasons"])


def test_destination_over_capacity_fails_location():
    m = tee()
    m.destinations[0].capacity = 3  # 4 persons assigned
    a = res(run(m))["assessment"]
    assert a["verdict"] == "fail"
    assert any("Destination over capacity" in t for t in a["reasons"])


def test_criteria_resolution_order():
    sets = [CriteriaSet(id=i, name=i, max_travel_time_s=t) for i, t in
            (("LOC", 10), ("AREA", 20), ("CAT", 30), ("DEF", 40))]
    m = long_corridor(area_personnel=0, with_location=True)
    s = with_criteria(*sets, default="DEF", process="CAT")
    assert res(run(m, s))["assessment"]["criteria_id"] == "CAT"
    m.areas[0].criteria_id = "AREA"
    assert res(run(m, s))["assessment"]["criteria_id"] == "AREA"
    m.locations[0].criteria_id = "LOC"
    assert res(run(m, s))["assessment"]["criteria_id"] == "LOC"
    m2 = corridor60()
    assert res(run(m2, s))["assessment"]["criteria_id"] == "DEF"
    s2 = Settings()
    s2.criteria.max_travel_time_s = 45  # legacy project criterion still applies when no sets exist
    a = res(run(m2, s2))["assessment"]
    assert a["criteria_id"] == "__project__" and a["verdict"] == "fail"


def test_demo_plant_phase3():
    from evaq.demo import MPU, demo_escape_settings, demo_model

    cal = Calibration(status="confirmed", metres_per_unit=MPU, method="two_point", confidence="high")
    s = Settings()
    demo_escape_settings(s)
    r = calculate(demo_model("A"), cal, s)
    ea = r["escape_analysis"]
    # compressor house: every route passes road junction J2
    loc1 = res(r, "LOC-01")
    assert [x["id"] for x in loc1["escape"]["single_points_of_failure"]] == ["J2"]
    # four building doors at the end of a single walkway are dead ends; MRW end of road R1 is the fifth
    assert len(ea["dead_ends"]) == 5
    assert {a["area_id"] for a in ea["areas"]} == {"A-COMP", "A-PUMP", "A-PR"}
    for a in ea["areas"]:
        assert a["worst"]["total_time_s"] >= max(res(r, l)["total_time_s"] for l in a["locations"])


# ---------------------------------------------------------------------------
# Reports carry the Phase 3 results
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def p3_client(tmp_path_factory):
    import importlib
    import os

    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("p3data"))
    import evaq.main as main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    return TestClient(main.app)


def test_reports_show_verdicts_and_escape_sheets(p3_client):
    """The demo plant gets example criteria sets; the XLSX has the new sheets,
    the results sheet and the CSV carry a verdict and reason for each location,
    and the PDF renders."""
    import csv
    import io

    from openpyxl import load_workbook

    c = p3_client
    d = c.post("/api/demo").json()
    pid, ids = d["project"]["id"], d["drawings"]
    run = c.post(f"/api/projects/{pid}/drawings/{ids['A']}/calculate", json={"label": "A"}).json()
    assert run["escape_analysis"]["verdicts"]["fail"] >= 1
    loc1 = next(r for r in run["results"] if r["location_id"] == "LOC-01")
    assert loc1["assessment"]["verdict"] == "fail"
    assert loc1["escape"]["single_points_of_failure"][0]["id"] == "J2"
    x = c.get(f"/api/projects/{pid}/reports/xlsx", params=dict(run_id=run["id"])).content
    wb = load_workbook(io.BytesIO(x))
    for name in ("Criteria Checks", "Areas", "Dead Ends", "Single Points of Failure", "Criteria Sets"):
        assert name in wb.sheetnames
    header = [cell.value for cell in next(wb["Results"].iter_rows(max_row=1))]
    assert "Verdict" in header and "Reason(s)" in header
    rows = list(csv.reader(io.StringIO(c.get(f"/api/projects/{pid}/reports/csv", params=dict(run_id=run["id"])).text)))
    hdr = next(r for r in rows if "Verdict" in r)
    row = next(r for r in rows if r and r[0] == "LOC-01")
    assert row[hdr.index("Verdict")] == "FAIL" and "common path" in row[hdr.index("Reason(s)")].lower()
    pdf = c.get(f"/api/projects/{pid}/reports/pdf", params=dict(run_id=run["id"]))
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
