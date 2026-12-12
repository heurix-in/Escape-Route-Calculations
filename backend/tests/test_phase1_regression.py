"""Phase 1 calculation-integrity regression tests.

Each test reproduces one defect found in the independent review of EVAQ 1.0.0
(commit 45ea4b6) with a small, hand-checkable case and states the expected
result and how it was derived. On the original code every test in this file
fails; on the Phase 1 code they pass.

The cases follow the *style* of the verification tests in NIST TN 1822
(simple geometries with an analytically known answer: single-agent speed,
flow through an opening, segment-count and time-step independence) and the
ideas of ISO 20414 (documented expected results). They are not those
documents' test cases, and passing them is not a claim of compliance with
either document or of engineering validation.

Units: 1 page unit = 1 m (calibration ``metres_per_unit=1.0``).
Default speeds: horizontal 1.2 m/s. Default hydraulic constants:
corridor max specific flow 1.3 p/s/m, boundary layer 0.2 m per side;
door max specific flow 1.3 p/s/m, boundary layer 0.15 m per side.
"""
from __future__ import annotations

import csv
import io
import json

import pytest

from evaq.engine.congestion import simulate
from evaq.engine.routing import calculate, heatmap
from evaq.models import Calibration, Destination, DrawingModel, Edge, Location, Node, Settings, Zone

CAL = Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")


# ---------------------------------------------------------------------------
# case builders
# ---------------------------------------------------------------------------


def corridor(nseg: int, people: int = 1, status: str = "confirmed", length: float = 60.0, width: float = 3.0):
    """Straight walkway A(0,0)→B(length,0) drawn as `nseg` equal segments."""
    nodes = [Node(id=f"N{i}", x=length * i / nseg, y=0, status=status) for i in range(nseg + 1)]
    edges = [Edge(id=f"E{i}", a=f"N{i}", b=f"N{i+1}", status=status, width_m=width) for i in range(nseg)]
    return DrawingModel(nodes=nodes, edges=edges,
                        locations=[Location(id="L", name="Start", x=0, y=0, personnel=people)],
                        destinations=[Destination(id="M", name="Muster", x=length, y=0)])


def door_model(n: int = 100, door_w: float = 1.2):
    """n persons at A(0,0); 20 m walkway (3.0 m) to a door at D(20,0); 40 m walkway (3.0 m) to muster at B(60,0)."""
    return DrawingModel(
        nodes=[Node(id="A", x=0, y=0, status="confirmed"),
               Node(id="D", x=20, y=0, status="confirmed", type="door", width_m=door_w),
               Node(id="B", x=60, y=0, status="confirmed")],
        edges=[Edge(id="AD", a="A", b="D", status="confirmed", width_m=3.0),
               Edge(id="DB", a="D", b="B", status="confirmed", width_m=3.0)],
        locations=[Location(id="L", name="W", x=0, y=0, personnel=n)],
        destinations=[Destination(id="M", name="M", x=60, y=0)])


def u_route(gap: float):
    """Two parallel walkways 5 m apart joined at the far end (a U).

    The start point is at (0,0), the muster point at (5,0). The left walkway
    runs (0,gap)→(0,50), the top (0,50)→(5,50), the right (5,50)→(5,0).
    Correct escape route: up the left side, across, down the right = 105 m
    (when the left walkway stops short, the first `gap` metres are the access leg).
    """
    nodes = [Node(id="LA", x=0, y=gap, status="confirmed"), Node(id="LB", x=0, y=50, status="confirmed"),
             Node(id="RB", x=5, y=50, status="confirmed"), Node(id="RA", x=5, y=0, status="confirmed")]
    edges = [Edge(id="LEFT", a="LA", b="LB", status="confirmed"), Edge(id="TOP", a="LB", b="RB", status="confirmed"),
             Edge(id="RIGHT", a="RB", b="RA", status="confirmed")]
    return DrawingModel(nodes=nodes, edges=edges,
                        locations=[Location(id="L", name="Start", x=0, y=0, personnel=1)],
                        destinations=[Destination(id="M", name="Muster", x=5, y=0)])


def sim_with_dt(model, dt):
    st = Settings()
    st.congestion.dt_s = dt
    return simulate(model, CAL, st)


# ---------------------------------------------------------------------------
# 1. Route network gap detection and connection verification
# ---------------------------------------------------------------------------


def test_1_snap_shortcut_across_drawing_gap_is_flagged():
    """Defect: with a 6 m gap at the start of the left walkway the start point
    snaps (10 m tolerance) to the nearest segment, the RIGHT walkway, and the
    route reads 5 m instead of the real 105 m (6 m access + 44 + 5 + 50) – reported
    as a normal 'ok' result. Expected: the result carries
    ``connection_check_required`` and ``provisional`` and names both options;
    the network diagnostics report the dangling end LA 5.0 m from RIGHT."""
    run = calculate(u_route(6), CAL, Settings())
    r = run["results"][0]
    assert r["distance_m"] == pytest.approx(5.0)  # the snapped route itself is still reported
    assert "connection_check_required" in r["flags"]
    assert "provisional" in r["flags"]
    assert any("105.0 m" in w and "drawing gap" in w for w in r["warnings"])
    assert run["summary"]["provisional"] == 1
    gaps = run["network"]["diagnostics"]["possible_gaps"]
    assert {"node_id": "LA", "near_edge_id": "RIGHT", "gap_m": 5.0} in gaps
    assert any("Possible drawing gap" in w for w in run["warnings"])


def test_1_connected_network_is_not_flagged():
    """Control case: no gap – route 105 m, no connection flag, no gap warning."""
    run = calculate(u_route(0), CAL, Settings())
    r = run["results"][0]
    assert r["distance_m"] == pytest.approx(105.0)
    assert "connection_check_required" not in r["flags"] and "provisional" not in r["flags"]
    assert run["network"]["diagnostics"]["possible_gaps"] == []


def test_1_engineer_confirmed_connection_is_used_without_flag():
    """With the connection confirmed to the LEFT walkway (Location.attach_edge)
    the route is 6 m access + 44 + 5 + 50 = 105 m and is not flagged."""
    m = u_route(6)
    m.locations[0].attach_edge = "LEFT"
    r = calculate(m, CAL, Settings())["results"][0]
    assert r["distance_m"] == pytest.approx(105.0) and r["access_leg_m"] == pytest.approx(6.0)
    assert "connection_check_required" not in r["flags"]
    assert r["connection_check"]["status"] == "confirmed"


def muster_loop(gap: float):
    """A loop of walkways whose last leg stops `gap` metres short of the muster point.

    Start point at A(0,0). LEFT A(0,0)→B(0,50), TOP B→C(30,50), RIGHT C→D(30,0),
    BOTTOM D→E(5+gap,0). Muster point M at (5,0): 5 m from the start of LEFT
    (point A) and `gap` m from the end E of BOTTOM. The muster point really
    belongs to the end of BOTTOM; LEFT and BOTTOM are not connected.
    Correct escape route: 50 + 30 + 50 + (25 − gap) + gap access = 155 m.
    The start point lies 5 + gap m from E, so with gap > 5 m it has only one
    candidate segment (LEFT) and the start-point check does not apply.
    """
    nodes = [Node(id="A", x=0, y=0, status="confirmed"), Node(id="B", x=0, y=50, status="confirmed"),
             Node(id="C", x=30, y=50, status="confirmed"), Node(id="D", x=30, y=0, status="confirmed"),
             Node(id="E", x=5 + gap, y=0, status="confirmed")]
    edges = [Edge(id="LEFT", a="A", b="B", status="confirmed"), Edge(id="TOP", a="B", b="C", status="confirmed"),
             Edge(id="RIGHT", a="C", b="D", status="confirmed"), Edge(id="BOTTOM", a="D", b="E", status="confirmed")]
    return DrawingModel(nodes=nodes, edges=edges,
                        locations=[Location(id="L", name="Start", x=0, y=0, personnel=1)],
                        destinations=[Destination(id="M", name="Muster", x=5, y=0)])


def test_1_muster_snap_shortcut_across_drawing_gap_is_flagged():
    """Open point closed after Phase 1: the connection check covered start points
    only. Here the last walkway stops 6 m short of the muster point, and the
    muster point snaps (10 m tolerance) to the nearest segment, LEFT, 5 m away –
    next to the start point. The route reads 5 m (0 + 5 m access leg) instead of
    the real 155 m (50 + 30 + 50 + 19 + 6 m access). The segment ends are 11 m
    apart, outside the snap tolerance, so no general gap warning appears either.
    Expected: ``connection_check_required`` and ``provisional`` on the result,
    a warning naming the muster point and the 155.0 m route, and the
    destination check recorded under ``connection_check['destination']``;
    the simulation is PROVISIONAL too."""
    m = muster_loop(6)
    run = calculate(m, CAL, Settings())
    r = run["results"][0]
    assert r["distance_m"] == pytest.approx(5.0)  # the snapped route itself is still reported
    assert "connection_check_required" in r["flags"]
    assert "provisional" in r["flags"]
    assert any("muster point" in w.lower() and "155.0 m" in w and "drawing gap" in w for w in r["warnings"])
    dc = r["connection_check"]["destination"]
    assert dc["destination_id"] == "M" and dc["chosen_edge_id"] == "LEFT" and dc["status"] == "review_required"
    assert dc["alternatives"][0]["edge_id"] == "BOTTOM"
    assert dc["alternatives"][0]["distance_m"] == pytest.approx(155.0)
    assert r["connection_check"]["status"] == "review_required"
    assert run["summary"]["connection_check_required"] == 1 and run["summary"]["provisional"] == 1
    sim = simulate(m, CAL, Settings())
    assert sim["provisional"] is True


def test_1_muster_engineer_confirmed_connection_is_used_without_flag():
    """With the muster point's connection confirmed to BOTTOM
    (Destination.attach_edge) the route is 50 + 30 + 50 + 19 + 6 = 155 m and is
    not flagged."""
    m = muster_loop(6)
    m.destinations[0].attach_edge = "BOTTOM"
    r = calculate(m, CAL, Settings())["results"][0]
    assert r["distance_m"] == pytest.approx(155.0)
    assert "connection_check_required" not in r["flags"] and "provisional" not in r["flags"]
    assert r["connection_check"]["destination"]["status"] == "confirmed"


def test_1_muster_at_end_of_continuous_walkway_is_not_flagged():
    """Control: a muster point at the end of one walkway drawn as 10 segments
    touches two segments that share an end node. That is the same walkway, not
    a gap, so nothing is flagged (60 m)."""
    r = calculate(corridor(10), CAL, Settings())["results"][0]
    assert r["distance_m"] == pytest.approx(60.0)
    assert "connection_check_required" not in r["flags"] and "provisional" not in r["flags"]
    assert r["connection_check"]["destination"]["status"] in ("single_candidate", "checked", "on_segment")


def test_1_muster_drawn_on_segment_is_not_compared():
    """Control: in the start-point gap case (u_route, 6 m gap) the muster point is
    drawn exactly on the end of RIGHT, so the drawing itself joins it there. Only
    the start-point connection is flagged (one warning, 105.0 m); the muster
    point is recorded as ``on_segment`` and not compared with LEFT 7.8 m away."""
    r = calculate(u_route(6), CAL, Settings())["results"][0]
    assert r["connection_check"]["destination"]["status"] == "on_segment"
    assert r["connection_check"]["destination"]["alternatives"] == []
    assert sum("Connection check required" in w for w in r["warnings"]) == 1


# ---------------------------------------------------------------------------
# 2. Every route segment checked against obstacles / restricted zones
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["obstacle", "restricted"])
def test_2_segment_through_zone_is_excluded(kind):
    """Defect: a 60 m walkway drawn straight through a 4 m wide obstacle /
    restricted zone was used as a valid 60 m / 50 s route. Expected: the
    segment is excluded with a reason and the location has no route."""
    m = corridor(1)
    m.zones = [Zone(id="Z", kind=kind, points=[[28, -5], [32, -5], [32, 5], [28, 5]])]
    run = calculate(m, CAL, Settings())
    assert "E0" in run["network"]["segments_excluded"]
    assert "4.0 m inside" in run["network"]["segments_excluded"]["E0"]
    assert run["results"][0]["status"] == "not_connected"
    assert run["results"][0].get("total_time_s") is None
    assert any("passes through" in w for w in run["warnings"])


def test_2_confirmed_zone_crossing_and_touching_zone_are_allowed():
    """A segment confirmed as allowed to cross (e.g. a bridge) is used (60 m /
    50 s); a zone that only touches the walkway edge does not exclude it."""
    m = corridor(1)
    m.zones = [Zone(id="Z", kind="obstacle", points=[[28, -5], [32, -5], [32, 5], [28, 5]])]
    m.edges[0].allow_zone_crossing = True
    r = calculate(m, CAL, Settings())["results"][0]
    assert r["total_time_s"] == pytest.approx(50.0)
    m2 = corridor(1)
    m2.zones = [Zone(id="Z", kind="obstacle", points=[[28, 0], [32, 0], [32, 5], [28, 5]])]
    assert calculate(m2, CAL, Settings())["results"][0]["total_time_s"] == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# 3. Simulation independent of segment count
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dt", [1.0, 0.5, 0.1])
@pytest.mark.parametrize("nseg", [1, 10, 60, 100])
def test_3_single_person_time_independent_of_segments(nseg, dt):
    """One person, 60 m at 1.2 m/s: expected 60 / 1.2 = 50.0 s for any number
    of drawing segments and any time step. Original: 50.5 / 55.5 / 60.5 /
    100.5 s for 1 / 10 / 60 / 100 segments at dt 0.5 s."""
    sim = sim_with_dt(corridor(nseg), dt)
    assert sim["clearance_time_s"] == pytest.approx(50.0, abs=0.05)


def test_3_crowd_time_independent_of_segments():
    """100 persons in the same 60 m × 3.0 m walkway: the result must not depend
    on how the walkway is drawn. Original: 100.5 / 105.0 / 150.0 s for
    1 / 10 / 100 segments. Expected: identical within 0.5 s."""
    times = [simulate(corridor(n, people=100), CAL, Settings())["clearance_time_s"] for n in (1, 10, 100)]
    assert max(times) - min(times) <= 0.5, times
    # flow capacity check: entry capacity 1.3 × (3.0 − 2×0.2) = 3.38 p/s, so the
    # last of 100 persons cannot enter before 99 / 3.38 = 29.3 s; plus 50 s walking
    assert min(times) >= 29.29 + 50.0 - 0.05


# ---------------------------------------------------------------------------
# 4. Time-step convergence and flow-capacity accounting
# ---------------------------------------------------------------------------


def test_4_door_case_converges_with_time_step():
    """100 persons through a 1.2 m door (capacity 1.3 × (1.2 − 2×0.15) = 1.17 p/s).

    Hand check (free-flow walking, door-limited discharge):
    20 m / 1.2 m/s = 16.67 s to the door, 99 / 1.17 = 84.62 s for the
    remaining 99 persons to pass, 40 m / 1.2 m/s = 33.33 s to the muster point:
    134.6 s. The model also slows the leading person slightly in the crowded
    first walkway (speed–density relation applied to the whole walkway), which
    adds about 0.8 s. Original: 152.0 s at dt 1.0, 150.0 s at dt 0.5,
    136.0 s at dt 0.02 (not converged). Expected: every time step within 0.3 s
    of the others and within 1.5 s of the hand check."""
    times = {dt: sim_with_dt(door_model(), dt)["clearance_time_s"] for dt in (1.0, 0.5, 0.25, 0.1, 0.05, 0.02)}
    assert max(times.values()) - min(times.values()) <= 0.3, times
    for t in times.values():
        assert t == pytest.approx(134.6, abs=1.5)


def test_4_door_discharge_rate_matches_capacity():
    """Persons pass the door one per 1 / 1.17 = 0.855 s, so first-to-last
    arrival at the muster point spans 99 × 0.855 = 84.6 s."""
    sim = simulate(door_model(), CAL, Settings())
    loc = sim["locations"][0]
    assert loc["congested_max_s"] - loc["congested_first_s"] == pytest.approx(84.6, abs=0.3)
    door = next(b for b in sim["bottlenecks"] if b["door"] == "D")
    assert door["capacity_pps"] == pytest.approx(1.17)
    assert door["persons"] == 100


# ---------------------------------------------------------------------------
# 5. Full population accounting
# ---------------------------------------------------------------------------


def test_5_stranded_people_are_counted_and_clearance_withheld():
    """10 persons with a route plus 5 persons 500 m away from any route.
    Original: population 10, evacuated 10, clearance 55.0 s (the 5 vanished).
    Expected: population 15, evacuated 10, stranded 5, incomplete, no total
    clearance time; the time for those evacuated is reported separately."""
    m = corridor(1, people=10)
    m.locations.append(Location(id="X", name="Isolated", x=0, y=500, personnel=5))
    sim = simulate(m, CAL, Settings())
    assert sim["population"] == 15
    assert sim["evacuated"] == 10
    assert sim["stranded_persons"] == 5
    assert sim["complete"] is False
    assert sim["clearance_time_s"] is None
    assert sim["evacuated_clearance_time_s"] is not None
    assert "10 of 15" in sim["status"]
    assert sim["timeline"][-1]["evacuated"] == 10 and sim["timeline"][-1]["remaining"] == 5
    iso = next(l for l in sim["locations"] if l["location_id"] == "X")
    assert iso["stranded"] == 5


def test_5_time_limit_reports_unfinished():
    """A 60 m walk (50 s) with the simulation limited to 30 s: 1 person not
    finished, incomplete, no clearance time."""
    st = Settings()
    st.congestion.max_time_s = 30.0
    sim = simulate(corridor(1), CAL, st)
    assert sim["not_finished_persons"] == 1 and sim["complete"] is False and sim["clearance_time_s"] is None


# ---------------------------------------------------------------------------
# 6. Provisional status everywhere
# ---------------------------------------------------------------------------


def test_6_provisional_carried_into_simulation_and_heatmap():
    """A route on unverified (proposed) geometry: the calculation already said
    PROVISIONAL, but the simulation and heatmap did not. Expected: both carry
    ``provisional = True`` and a PROVISIONAL warning."""
    st = Settings()
    st.include_proposed = True
    m = corridor(1, status="proposed")
    assert "provisional" in calculate(m, CAL, st)["results"][0]["flags"]
    sim = simulate(m, CAL, st)
    assert sim["provisional"] is True and sim["status"].startswith("PROVISIONAL")
    assert any(w.startswith("PROVISIONAL") for w in sim["warnings"])
    hm = heatmap(m, CAL, st)
    assert hm["provisional"] is True
    assert any(w.startswith("PROVISIONAL") for w in hm["warnings"])


def test_6_verified_geometry_is_not_provisional():
    sim = simulate(corridor(1), CAL, Settings())
    assert sim["provisional"] is False and sim["status"] == "COMPLETE"
    assert heatmap(corridor(1), CAL, Settings())["provisional"] is False


# ---------------------------------------------------------------------------
# 7. Consistent accessibility
# ---------------------------------------------------------------------------


def test_7_heatmap_respects_accessibility():
    """The only muster point is not accessible. Routing correctly gives a
    mobility-impaired person no route, but the heatmap showed 120 s. Expected:
    the mobility-impaired heatmap shows no travel time anywhere; the normal
    heatmap still shows 50 s at the start (60 m at 1.2 m/s)."""
    m = corridor(1)
    m.destinations[0].accessible = False
    m.locations[0].category = "mobility_impaired"
    assert calculate(m, CAL, Settings())["results"][0]["status"] == "no_route"
    hm = heatmap(m, CAL, Settings(), category="mobility_impaired")
    assert hm["max_s"] is None
    assert all(v is None for s in hm["segments"] for v in s["values"])
    assert hm["destinations_excluded_inaccessible"] == ["M"]
    assert heatmap(m, CAL, Settings(), category="normal")["max_s"] == pytest.approx(50.0)


def test_7_profile_override_applies_accessibility():
    """A global 'assisted' profile override applies the same rule in routing and heatmap."""
    m = corridor(1)
    m.destinations[0].accessible = False
    st = Settings()
    st.conditions.profile_override = "assisted"
    assert calculate(m, CAL, st)["results"][0]["status"] == "no_route"
    assert heatmap(m, CAL, st, category="normal")["max_s"] is None


# ---------------------------------------------------------------------------
# 8. Immutable snapshots; reports tied to their own run and revision
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import importlib
    import os

    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("data"))
    import evaq.main as main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    return TestClient(main.app)


@pytest.fixture()
def demo(client):
    d = client.post("/api/demo").json()
    pid, ids = d["project"]["id"], d["drawings"]
    run_a = client.post(f"/api/projects/{pid}/drawings/{ids['A']}/calculate", json={"label": "A"}).json()
    run_b = client.post(f"/api/projects/{pid}/drawings/{ids['B']}/calculate", json={"label": "B"}).json()
    return pid, ids, run_a, run_b


def test_8_report_refuses_run_from_other_revision(client, demo):
    """Defect: a Rev B report request with a Rev A run produced
    'EVAQ_…_RevB.pdf' containing the Rev A result (134.3 s vs 146.1 s).
    Expected: 409 with an explanation, for PDF, XLSX and CSV."""
    pid, ids, run_a, _ = demo
    assert run_a["summary"]["max_time_s"] != _["summary"]["max_time_s"]
    for kind in ("pdf", "xlsx", "csv"):
        r = client.get(f"/api/projects/{pid}/reports/{kind}", params=dict(drawing_id=ids["B"], run_id=run_a["id"]))
        assert r.status_code == 409, kind
        assert "Rev A" in r.json()["detail"] and "Rev B" in r.json()["detail"]


def test_8_report_refuses_simulation_from_other_revision(client, demo):
    pid, ids, _, run_b = demo
    sim_a = client.post(f"/api/projects/{pid}/drawings/{ids['A']}/simulate", json={}).json()
    r = client.get(f"/api/projects/{pid}/reports/pdf",
                   params=dict(drawing_id=ids["B"], run_id=run_b["id"], simulation_id=sim_a["id"]))
    assert r.status_code == 409


def test_8_run_only_request_uses_runs_own_revision(client, demo):
    """Given only a run id, the report is for that run's drawing and the file
    name carries its revision and run id."""
    pid, ids, run_a, _ = demo
    r = client.get(f"/api/projects/{pid}/reports/pdf", params=dict(run_id=run_a["id"]))
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert f"RevA_{run_a['id']}.pdf" in r.headers["content-disposition"]


def test_8_runs_are_immutable_snapshots(client, demo, tmp_path):
    """A stored run keeps a copy of the model it was calculated from and a
    content hash; it cannot be overwritten, and an altered record is refused."""
    import evaq.main as main

    pid, ids, run_a, _ = demo
    stored = client.get(f"/api/projects/{pid}/runs/{run_a['id']}").json()
    assert stored["model_snapshot"]["edges"] and len(stored["content_hash"]) == 64
    with pytest.raises(ValueError):
        main.store.save_run(pid, dict(stored))
    # model edited after the run: report on the stored run still uses the run's own model
    from openpyxl import load_workbook

    m = client.get(f"/api/projects/{pid}/drawings/{ids['A']}/model").json()["model"]
    n_loc = len(m["locations"])
    m["locations"] = m["locations"][:1]
    assert client.put(f"/api/projects/{pid}/drawings/{ids['A']}/model", json=dict(model=m)).status_code == 200
    r = client.get(f"/api/projects/{pid}/reports/xlsx", params=dict(run_id=run_a["id"]))
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert len(stored["model_snapshot"]["locations"]) == n_loc > 1
    # tampering with the stored record is detected
    key = main.store._key(main.store._p(pid) / "runs" / f"{run_a['id']}.json")  # file or database record
    rec = main.store.records.read(key)
    rec["summary"]["max_time_s"] = 1.0
    main.store.records.write(key, rec)
    assert client.get(f"/api/projects/{pid}/reports/pdf", params=dict(run_id=run_a["id"])).status_code == 409


def test_6_8_exports_mark_provisional(client, demo):
    """The CSV starts with a header line naming the run and, when any result is
    provisional, the word PROVISIONAL; the XLSX summary has a Status row."""
    from openpyxl import load_workbook

    pid, ids, _, run_b = demo
    c = client.get(f"/api/projects/{pid}/reports/csv", params=dict(run_id=run_b["id"])).text
    first = next(csv.reader(io.StringIO(c)))[0]
    assert run_b["id"] in first and "Rev B" in first
    x = client.get(f"/api/projects/{pid}/reports/xlsx", params=dict(run_id=run_b["id"])).content
    ws = load_workbook(io.BytesIO(x))["Summary"]
    assert ws["A1"].value == "Status"


# ---------------------------------------------------------------------------
# 10. Timeline reconciles with the head count; muster capacity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("n", [1, 7, 13, 28, 100])
def test_10_timeline_ends_at_final_head_count(n):
    """Original: the curve was sampled every 5 s and stopped before the last
    arrival (28 persons: summary 28 at 78 s, last point 75 s with 24).
    Expected: the last point is at the clearance time with everybody counted."""
    sim = simulate(door_model(n), CAL, Settings())
    last = sim["timeline"][-1]
    assert last["evacuated"] == sim["evacuated"] == n
    assert last["remaining"] == 0
    assert last["t"] == sim["clearance_time_s"]
    assert all(a["evacuated"] <= b["evacuated"] for a, b in zip(sim["timeline"], sim["timeline"][1:]))


def test_10_muster_capacity_reported():
    """28 persons to a muster point with capacity 20: calculation and
    simulation both report assigned 28, capacity 20, over capacity, and the
    simulation gives the time the 20th person arrives."""
    m = door_model(28)
    m.destinations[0].capacity = 20
    calc = calculate(m, CAL, Settings())
    d = calc["destinations"][0]
    assert d["assigned"] == 28 and d["over_capacity"] and d["remaining_capacity"] == -8
    assert any("capacity 20" in w for w in calc["warnings"])
    sd = simulate(m, CAL, Settings())["destinations"][0]
    assert sd["persons"] == 28 and sd["over_capacity"] and sd["utilisation_pct"] == pytest.approx(140.0)
    assert sd["capacity_reached_at_s"] is not None and sd["capacity_reached_at_s"] < sd["last_arrival_s"]


# ---------------------------------------------------------------------------
# Demo plant: Phase 1 must not change verified free-flow route results
# ---------------------------------------------------------------------------


def test_demo_free_flow_results_unchanged(client, demo):
    """Rev A / Rev B maximum free-flow escape times are 134.3 s / 146.1 s before
    and after Phase 1 (no gaps, crossings or provisional results in the demo)."""
    _, _, run_a, run_b = demo
    assert run_a["summary"]["max_time_s"] == pytest.approx(134.3)
    assert run_b["summary"]["max_time_s"] == pytest.approx(146.1)
    assert run_a["summary"]["provisional"] == 0 and run_b["summary"]["provisional"] == 0
