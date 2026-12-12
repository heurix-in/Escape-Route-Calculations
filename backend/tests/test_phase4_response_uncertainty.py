"""Phase 4 – response time line, uncertainty (P50/P90/P95), sensitivity and congestion-based rerouting."""
import pytest

from evaq.engine.congestion import simulate
from evaq.engine.network import Overrides, build_network
from evaq.engine.routing import route_location
from evaq.engine.uncertainty import run
from evaq.models import Destination, Distribution, DrawingModel, Location, PreMovement, Settings

from .phase4_cases import E, N, cal, jet_fire, plan, settings


def normal_time(model, s):
    net = build_network(model, 1.0, s)
    return route_location(net, model.locations[0], model, s, Overrides())["total_time_s"]


# ---- response time line -----------------------------------------------------------------
def test_response_time_line_replaces_older_allowances():
    s = settings()
    s.delays.include_pre_movement = True
    s.delays.reaction_s = 20
    s.delays.decision_s = 40
    # detection 10 + alarm 5 + pre-movement 15 + 60 m / 1.2 m/s; the older 60 s of allowances are not added
    assert normal_time(plan(), s) == pytest.approx(80.0)
    s.response.enabled = False
    assert normal_time(plan(), s) == pytest.approx(50.0 + 60.0)   # old behaviour unchanged


def test_pre_movement_per_category():
    s = settings()
    s.response.pre_movement = [PreMovement(category="contractor", pre_movement_s=45)]
    assert normal_time(plan(category="contractor"), s) == pytest.approx(10 + 5 + 45 + 50)
    assert normal_time(plan(), s) == pytest.approx(80.0)   # default for categories not listed


def test_local_allowance_added_once():
    s = settings()
    s.delays.local_congestion_s = 7
    assert normal_time(plan(), s) == pytest.approx(87.0)


def test_response_off_keeps_earlier_results():
    s = Settings()
    assert normal_time(plan(), s) == pytest.approx(50.0)


def test_crowd_simulation_starts_at_departure():
    s = settings()
    r = simulate(plan(), cal(), s)
    assert r["clearance_time_s"] == pytest.approx(80.0, abs=0.1)


# ---- uncertainty -----------------------------------------------------------------------
def test_fixed_inputs_give_the_deterministic_result():
    u = run(plan(), cal(), settings(), None)
    x = u["individual"][0]
    assert x["deterministic_s"] == x["p50"] == x["p90"] == x["p95"] == pytest.approx(80.0)
    assert u["clearance"]["p90"] == pytest.approx(80.0)
    assert any("No input has a spread" in w for w in u["warnings"])


def test_uniform_speed_percentiles_match_hand_calculation():
    # t = 30 + 50 / f with f uniform 0.8 … 1.2. Slower is longer, so P90 of t is at the 10th
    # percentile of f = 0.84 -> 30 + 59.52 = 89.5 s; P50 at f = 1.0 -> 80 s; P95 at f = 0.82 -> 91.0 s.
    s = settings()
    s.uncertainty.iterations = 2000
    s.uncertainty.clearance_iterations = 10
    s.uncertainty.speed_factor = Distribution(kind="uniform", min=0.8, max=1.2)
    x = run(plan(), cal(), s, None, include_sensitivity=False)["individual"][0]
    assert x["p50"] == pytest.approx(80.0, abs=0.8)
    assert x["p90"] == pytest.approx(30 + 50 / 0.84, abs=0.8)
    assert x["p95"] == pytest.approx(30 + 50 / 0.82, abs=0.8)
    assert x["min_s"] >= 30 + 50 / 1.2 - 1e-6 and x["max_s"] <= 30 + 50 / 0.8 + 1e-6


def test_fixed_seed_repeats_and_other_seed_differs():
    s = settings()
    s.uncertainty.speed_factor = Distribution(kind="normal", mean=1.0, sd=0.15, min=0.5, max=1.5)
    s.response.default_distribution = Distribution(kind="lognormal", mean=15, sd=8)
    s.uncertainty.clearance_iterations = 10
    a, b = run(plan(2), cal(), s, None), run(plan(2), cal(), s, None)
    assert a["individual"] == b["individual"] and a["clearance"] == b["clearance"]
    s.uncertainty.seed = 7
    c = run(plan(2), cal(), s, None)
    assert c["individual"][0]["p90"] != a["individual"][0]["p90"]


def test_sensitivity_one_at_a_time():
    sens = {r["input"]: r for r in run(plan(), cal(), settings(), None)["sensitivity"]}
    sp = sens["Walking speed"]   # ±20 %: 30 + 50/0.8 = 92.5, 30 + 50/1.2 = 71.7
    assert sp["low_max_individual_s"] == pytest.approx(92.5) and sp["high_max_individual_s"] == pytest.approx(71.7)
    pm = sens["Pre-movement time"]   # ±50 % of 15 s
    assert pm["low_max_individual_s"] == pytest.approx(72.5) and pm["high_max_individual_s"] == pytest.approx(87.5)
    da = sens["Detection + alarm time"]   # ±50 % of 15 s
    assert da["low_clearance_s"] == pytest.approx(72.5) and da["high_clearance_s"] == pytest.approx(87.5)


def test_uncertainty_with_scenario_counts_runs_without_route():
    # the fire reaches the strip at 72 s; fast walkers pass before it, slow walkers must take the long route
    s = settings()
    s.uncertainty.iterations = 400
    s.uncertainty.clearance_iterations = 10
    s.uncertainty.speed_factor = Distribution(kind="uniform", min=0.8, max=1.2)
    u = run(plan(), cal(), s, jet_fire(72), include_sensitivity=False)
    x = u["individual"][0]
    assert x["min_s"] == pytest.approx(30 + 50 / 1.2, abs=0.2)     # fastest keeps the 60 m route
    assert x["max_s"] == pytest.approx(30 + 70 / 0.8, abs=0.5)     # slowest diverted to the 84 m route
    assert u["summary"]["scenario"] == "Jet fire"


# ---- congestion-based rerouting -----------------------------------------------------------
def door_model(n=200):
    return DrawingModel(
        nodes=[N("S", 0, 0), N("D", 10, 0, type="door", width_m=0.8), N("Mn", 40, 0), N("U", 0, 20), N("V", 40, 20)],
        edges=[E("SD", "S", "D", width_m=3), E("DM", "D", "Mn", width_m=3), E("SU", "S", "U", width_m=3),
               E("UV", "U", "V", width_m=3)],
        locations=[Location(id="L", name="Hall", x=0, y=0, personnel=n)],
        destinations=[Destination(id="M1", name="M1", x=40, y=0), Destination(id="M2", name="M2", x=40, y=20)])


def test_rerouting_off_by_default_and_unchanged():
    s = settings()
    a = simulate(door_model(), cal(), s)
    assert "rerouting" not in a
    s.rerouting.threshold_s = 1.0   # changing an unused setting changes nothing
    b = simulate(door_model(), cal(), s)
    assert a["clearance_time_s"] == b["clearance_time_s"]


def test_rerouting_moves_people_away_from_a_queue():
    s = settings()
    off = simulate(door_model(), cal(), s)
    s.rerouting.enabled = True
    on = simulate(door_model(), cal(), s)
    assert on["evacuated"] == off["evacuated"] == 200
    assert on["rerouting"]["persons_rerouted"] > 0
    assert on["rerouting"]["switches"] <= 200 * s.rerouting.max_switches
    assert on["clearance_time_s"] < off["clearance_time_s"]


def test_rerouting_without_queue_changes_nothing():
    s = settings()
    off = simulate(plan(), cal(), s)
    s.rerouting.enabled = True
    on = simulate(plan(), cal(), s)
    assert on["clearance_time_s"] == off["clearance_time_s"] and on["rerouting"]["persons_rerouted"] == 0


@pytest.mark.parametrize("dt", [0.25, 1.0])
def test_rerouting_independent_of_time_step(dt):
    s = settings()
    s.rerouting.enabled = True
    ref = simulate(door_model(), cal(), s)["clearance_time_s"]
    s.congestion.dt_s = dt
    assert simulate(door_model(), cal(), s)["clearance_time_s"] == pytest.approx(ref, abs=0.01)
