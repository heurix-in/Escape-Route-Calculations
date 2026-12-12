"""Phase 5 – agent-based simulation beside the hydraulic model.

Benchmarks compare the agent model with the existing hydraulic engine on cases
where both should agree (single person, flow through an opening, the demo
plant), and check behaviour only the agent model has (overtaking rules,
counter-flow, rerouting, person categories, Monte Carlo). The cases follow the
style of the NIST TN 1822 verification tests (simple geometry, known answer);
they are not that document's tests and passing them is no claim of compliance
or validation.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_phase1_regression import CAL, corridor, door_model  # noqa: E402

from evaq import demo  # noqa: E402
from evaq.engine.agents import run_monte_carlo, simulate_agents  # noqa: E402
from evaq.engine.congestion import simulate  # noqa: E402
from evaq.models import (AgentCategory, Calibration, Destination, Distribution, DrawingModel, Edge,  # noqa: E402
                         Location, Node, ResponderTeam, Settings)

DEMO_CAL = Calibration(status="confirmed", metres_per_unit=demo.MPU, method="two_point", confidence="high")


def fixed(v):
    return Distribution(kind="fixed", mean=v)


# ---------------------------------------------------------------------------
# agreement with the hydraulic model
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("nseg", [1, 4, 12])
@pytest.mark.parametrize("dt", [0.1, 0.25, 1.0])
def test_single_person_equals_free_flow(nseg, dt):
    """60 m at 1.2 m/s = 50.0 s, whatever the segments or time step (same answer as the hydraulic model)."""
    st = Settings()
    st.agents.dt_s = dt
    r = simulate_agents(corridor(nseg), CAL, st, deterministic=True)
    assert r["clearance_time_s"] == pytest.approx(50.0, abs=0.05)
    assert r["clearance_time_s"] == pytest.approx(simulate(corridor(nseg), CAL, Settings())["clearance_time_s"], abs=0.05)


def test_uncongested_group_close_to_hydraulic():
    """10 people on a 3 m wide walkway. Hydraulic: 50 s + 9 / 3.38 p/s entry headway = 52.7 s. The agent
    model is 1-2 s slower: people who have just entered are about 0.35 m apart and feel that local
    density over the next 2 m (about 1 p/m²), while the hydraulic model spreads them over the whole
    walkway. The difference stays within 4 %."""
    m = corridor(1, people=10)
    h = simulate(m, CAL, Settings())["clearance_time_s"]
    r = simulate_agents(m, CAL, Settings(), deterministic=True)
    assert h == pytest.approx(50.0 + 9 / 3.38, abs=0.1)
    assert r["clearance_time_s"] == pytest.approx(h, rel=0.04)
    assert r["clearance_time_s"] >= h


def test_door_flow_matches_hydraulic():
    """100 people through a 1.2 m door: 1.3 p/s/m x 0.9 m = 1.17 p/s -> 85 s of discharge plus walking.
    Agent and hydraulic results agree within 3 %; the queue is reported at the door."""
    m = door_model(100)
    h = simulate(m, CAL, Settings())["clearance_time_s"]
    a = simulate_agents(m, CAL, Settings(), deterministic=True)
    assert a["clearance_time_s"] == pytest.approx(h, rel=0.03)
    door_q = [q for q in a["queues"] if q["door"] == "D"]
    assert door_q and door_q[0]["queue_at"] == "door/gate D" and door_q[0]["total_wait_person_s"] > 500


def test_door_flow_independent_of_time_step():
    vals = []
    for dt in (0.1, 0.25, 0.5):
        st = Settings()
        st.agents.dt_s = dt
        vals.append(simulate_agents(door_model(100), CAL, st, deterministic=True)["clearance_time_s"])
    assert max(vals) - min(vals) <= 0.02 * min(vals)


def test_single_lane_crowd_independent_of_segment_count_and_time_step():
    vals = []
    for nseg in (1, 10, 20):
        for dt in (0.1, 0.5):
            st = Settings()
            st.agents.dt_s = dt
            vals.append(simulate_agents(corridor(nseg, people=60, width=1.5), CAL, st,
                                        deterministic=True)["clearance_time_s"])
    assert max(vals) - min(vals) <= 0.01 * min(vals)


def test_dense_stream_on_long_walkway_is_slower_than_hydraulic_average():
    """Known model difference (reported, not hidden). 60 people enter a 60 m x 3.0 m walkway at its full
    flow rate (3.38 p/s). The hydraulic model averages density over the whole walkway (60 / 156 m² =
    0.38 p/m², free speed) and gives 50 + 59 / 3.38 = 67.5 s. In the agent model each person feels the
    density over the next 2 m: a stream at full flow is about 1.1 p/m², which on the same speed-density
    line is about 1.0 m/s. The agent result is therefore about 11 % longer, and stable over time steps
    and segment counts."""
    m = corridor(1, people=60, width=3.0)
    h = simulate(m, CAL, Settings())["clearance_time_s"]
    assert h == pytest.approx(67.5, abs=0.1)
    vals = []
    for nseg in (1, 5, 20):
        for dt in (0.1, 0.5):
            st = Settings()
            st.agents.dt_s = dt
            vals.append(simulate_agents(corridor(nseg, people=60, width=3.0), CAL, st,
                                        deterministic=True)["clearance_time_s"])
    assert max(vals) - min(vals) <= 0.01 * min(vals)
    assert h * 1.05 < min(vals) and max(vals) < h * 1.15


@pytest.mark.parametrize("rev", ["A", "B"])
def test_demo_plant_agrees_with_hydraulic(rev):
    m = demo.demo_model(rev)
    h = simulate(m, DEMO_CAL, Settings())
    a = simulate_agents(m, DEMO_CAL, Settings(), deterministic=True)
    assert a["complete"] and a["population"] == h["population"]
    assert a["clearance_time_s"] == pytest.approx(h["clearance_time_s"], rel=0.02)
    assert a["mean_arrival_s"] == pytest.approx(h["mean_arrival_s"], rel=0.02)


def test_demo_plant_free_flow_times_unchanged():
    """Each location's free-flow time in the agent record equals the hydraulic model's (same routes)."""
    m = demo.demo_model("A")
    h = {x["location_id"]: x["free_flow_total_s"] for x in simulate(m, DEMO_CAL, Settings())["locations"]}
    a = {x["location_id"]: x["free_flow_total_s"] for x in simulate_agents(m, DEMO_CAL, Settings())["locations"]}
    assert a == h


# ---------------------------------------------------------------------------
# behaviour of individuals
# ---------------------------------------------------------------------------


def two_speeds(width):
    """A slow person (0.5 x speed) starts first; a fast one (1.0 x) starts 1 s later on a 60 m walkway."""
    st = Settings()
    st.agents.categories = {
        "slow": AgentCategory(id="slow", name="slow", speed_factor=fixed(0.5)),
        "fast": AgentCategory(id="fast", name="fast", speed_factor=fixed(1.0), extra_start_s=1.0),
    }
    st.agents.mix = {"slow": 1, "fast": 1}
    r = simulate_agents(corridor(1, people=2, width=width), CAL, st)
    by = {x["category"]: x["arrival_s"] for x in r["agent_index"]}
    return by


def test_wide_walkway_allows_overtaking():
    by = two_speeds(3.0)
    assert by["fast"] == pytest.approx(51.0, abs=0.1)
    assert by["slow"] == pytest.approx(100.0, abs=0.1)


def test_single_lane_walkway_has_no_overtaking():
    """1.0 m walkway (0.6 m effective): one lane, the fast person stays behind the slow one."""
    by = two_speeds(1.0)
    assert by["slow"] == pytest.approx(100.0, abs=0.1)
    assert by["fast"] >= by["slow"]
    assert by["fast"] <= by["slow"] + 1.5


def test_speed_distribution_spreads_arrivals():
    st = Settings()
    r = simulate_agents(corridor(1, people=200, width=6.0), CAL, st, seed=7)
    arr = [x["arrival_s"] for x in r["agent_index"]]
    factors = [x["speed_factor"] for x in r["agent_index"]]
    assert 0.95 < sum(factors) / len(factors) < 1.05
    assert min(factors) >= 0.65 and max(factors) <= 1.35
    assert max(arr) - min(arr) > 15   # 50 s / 0.65 vs 50 s / 1.35


def test_categories_change_the_result():
    """Mobility-impaired persons use their own speed profile and take more space."""
    base = simulate_agents(corridor(1, people=20, width=1.5), CAL, Settings(), deterministic=True)
    st = Settings()
    st.agents.mix = {"mobility_impaired": 1.0}
    mi = simulate_agents(corridor(1, people=20, width=1.5), CAL, st, deterministic=True)
    assert mi["clearance_time_s"] > base["clearance_time_s"] * 1.3
    assert mi["categories"][0]["category"] == "mobility_impaired"


def test_visitor_extra_start_time():
    st = Settings()
    st.agents.location_mix = {"L": {"visitor": 1.0}}
    st.agents.categories["visitor"].speed_factor = fixed(1.0)
    r = simulate_agents(corridor(1), CAL, st)
    assert r["clearance_time_s"] == pytest.approx(80.0, abs=0.05)   # 30 s later + 50 s walk


# ---------------------------------------------------------------------------
# counter-flow, rerouting, stranded persons
# ---------------------------------------------------------------------------


def test_counterflow_slows_evacuees_and_responders_arrive():
    m = corridor(1, people=60, width=1.6)
    base = simulate_agents(m, CAL, Settings(), deterministic=True)
    st = Settings()
    st.agents.responders = [ResponderTeam(id="T1", name="Fire team", count=12, from_destination="M",
                                          to_location="L", start_s=5.0)]
    cf = simulate_agents(m, CAL, st, deterministic=True)
    assert cf["clearance_time_s"] > base["clearance_time_s"] + 2
    team = cf["responders"][0]
    assert team["status"] == "ok" and team["arrived"] == 12
    assert team["path_length_m"] == pytest.approx(60.0, abs=0.5)
    assert any(q["max_oncoming"] > 0 for q in cf["queues"])
    assert cf["evacuated"] == 60   # responders are not counted as evacuated


def bottleneck_or_detour(n=200):
    """Short route (40 m) through a 0.8 m door, or a 100 m detour on a wide walkway, to the same muster."""
    nodes = [Node(id="A", x=0, y=0, status="confirmed"),
             Node(id="D", x=20, y=0, status="confirmed", type="door", width_m=0.8),
             Node(id="B", x=40, y=0, status="confirmed"),
             Node(id="P", x=0, y=30, status="confirmed"), Node(id="Q", x=40, y=30, status="confirmed")]
    edges = [Edge(id="AD", a="A", b="D", status="confirmed", width_m=3.0),
             Edge(id="DB", a="D", b="B", status="confirmed", width_m=3.0),
             Edge(id="AP", a="A", b="P", status="confirmed", width_m=3.0),
             Edge(id="PQ", a="P", b="Q", status="confirmed", width_m=3.0),
             Edge(id="QB", a="Q", b="B", status="confirmed", width_m=3.0)]
    return DrawingModel(nodes=nodes, edges=edges, locations=[Location(id="L", name="W", x=0, y=0, personnel=n)],
                        destinations=[Destination(id="M", name="M", x=40, y=0)])


def test_rerouting_uses_the_detour_when_the_door_queues():
    m = bottleneck_or_detour()
    off = Settings()
    off.agents.rerouting = False
    on = Settings()
    r_off = simulate_agents(m, CAL, off, deterministic=True)
    r_on = simulate_agents(m, CAL, on, deterministic=True)
    assert r_off["rerouting"]["persons_rerouted"] == 0
    assert r_on["rerouting"]["persons_rerouted"] > 20
    assert r_on["clearance_time_s"] < r_off["clearance_time_s"] * 0.8


def test_visitors_keep_their_route():
    st = Settings()
    st.agents.mix = {"visitor": 1.0}
    r = simulate_agents(bottleneck_or_detour(), CAL, st, deterministic=True)
    assert r["rerouting"]["persons_rerouted"] == 0


def test_stranded_persons_are_reported_and_clearance_withheld():
    m = corridor(1, people=5)
    m.locations.append(Location(id="X", name="Island", x=500, y=500, personnel=3))
    r = simulate_agents(m, CAL, Settings())
    assert r["stranded_persons"] == 3 and not r["complete"] and r["clearance_time_s"] is None
    assert r["evacuated_clearance_time_s"] is not None
    assert "INCOMPLETE" in r["status"]


def test_provisional_geometry_is_carried():
    st = Settings()
    st.include_proposed = True
    r = simulate_agents(corridor(2, status="proposed"), CAL, st)
    assert r["provisional"] and r["status"].startswith("PROVISIONAL")
    assert any(w.startswith("PROVISIONAL") for w in r["warnings"])


# ---------------------------------------------------------------------------
# Monte Carlo and playback frames
# ---------------------------------------------------------------------------


def test_monte_carlo_is_repeatable_and_ordered():
    st = Settings()
    st.agents.iterations = 8
    m = door_model(60)
    a = run_monte_carlo(m, CAL, st)
    b = run_monte_carlo(m, CAL, st)
    c = a["clearance"]
    assert c == b["clearance"]
    assert c["p50"] <= c["p90"] <= c["p95"] <= c["max"]
    assert a["representative"]["frames"]


def test_monte_carlo_samples_pre_movement_when_enabled():
    st = Settings()
    st.response.enabled = True
    st.response.default_pre_movement_s = 60.0
    st.response.default_distribution = Distribution(kind="uniform", min=30.0, max=90.0)
    st.agents.iterations = 6
    r = run_monte_carlo(corridor(1, people=20, width=6.0), CAL, st)
    starts = [x["start_s"] for x in r["representative"]["agent_index"]]
    assert max(starts) - min(starts) > 20


def test_frames_follow_the_drawn_geometry():
    r = simulate_agents(corridor(3, people=3), CAL, Settings(), deterministic=True)
    fr = [f for f in r["frames"] if f["agents"]]
    assert fr, "frames recorded"
    for f in fr:
        for _id, x, y, level, waiting, _frac, z in f["agents"]:
            assert -0.01 <= x <= 60.01 and abs(y) < 0.01 and level == "L0" and z == 0.0
    assert r["frames"][-1]["evacuated"] == 3


# ---------------------------------------------------------------------------
# API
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


def test_api_agent_simulation_saved_with_comparison(client):
    d = client.post("/api/demo").json()
    pid, did = d["project"]["id"], d["drawings"]["A"]
    r = client.post(f"/api/projects/{pid}/drawings/{did}/agent-simulate", json={"monte_carlo": True, "iterations": 4})
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["kind"] == "agent_simulation" and rec["monte_carlo"]["iterations"] == 4
    assert rec["hydraulic"]["clearance_time_s"] is not None
    assert rec["summary"]["p90_s"] is not None and rec["frames"]
    runs = client.get(f"/api/projects/{pid}/runs", params={"kind": "agent_simulation"}).json()
    assert len(runs) == 1
    single = client.post(f"/api/projects/{pid}/drawings/{did}/agent-simulate", json={"save": False}).json()
    assert "monte_carlo" not in single and single["complete"]
