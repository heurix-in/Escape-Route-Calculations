"""Phase 4 – hazard scenarios: contour selection, time-dependent blocking, re-routing,
muster availability and ASET/RSET. Hand-worked case in tests/phase4_cases.py."""
import pytest

from evaq.engine.hazard import HazardField, effective_limit, solve_two_point, to_page
from evaq.engine.scenario import assess
from evaq.models import CoordinateMapping, HazardFootprint, HazardScenario, ImpairmentLimit

from .phase4_cases import cal, jet_fire, plan, settings, sq


def row_of(r):
    return r["locations"][0]


# ---- time-dependent blocking and re-routing ---------------------------------------------
@pytest.mark.parametrize("split", [False, True])
def test_fire_before_person_passes_reroutes(split):
    # fire reaches the strip x = 40..50 at 70 s; the person would leave it at 71.7 s -> route B blocked
    r = assess(plan(split), cal(), settings(), jet_fire(70))
    x = row_of(r)
    assert x["scenario_status"] == "Rerouted"
    assert x["normal_time_s"] == pytest.approx(80.0)      # 30 + 60/1.2
    assert x["scenario_time_s"] == pytest.approx(100.0)   # 30 + 84/1.2
    assert x["increase_s"] == pytest.approx(20.0)
    assert x["scenario_destination"] == "Muster 2"
    assert x["normal_route_block"] is not None


@pytest.mark.parametrize("split", [False, True])
def test_fire_after_person_passes_keeps_route(split):
    # fire at 75 s: the person is past x = 50 at 71.7 s -> normal route kept
    r = assess(plan(split), cal(), settings(), jet_fire(75))
    x = row_of(r)
    assert x["scenario_status"] == "Unaffected"
    assert x["scenario_time_s"] == pytest.approx(80.0)
    assert x["increase_s"] == pytest.approx(0.0)
    assert x["rset"]["rset_s"] == pytest.approx(80.0)
    # arrival basis (default): the person leaves x = 50 at 30 + 50/1.2 = 71.67 s, the fire reaches it at
    # 75 s -> margin 3.33 s (the tightest point on the route); ASET = RSET + margin = 83.33 s
    slack = 75 - 50 / 1.2 - 30
    assert x["aset_basis"] == "arrival"
    assert x["margin_s"] == pytest.approx(slack, abs=0.06)
    assert x["aset_s"] == pytest.approx(80.0 + slack, abs=0.06)
    assert x["margin_along_route_s"] == x["margin_arrival_s"] == x["margin_s"]
    assert x["aset_status"] == "OK"
    # strict figure still reported: first impairment anywhere on the route = 75 s -> margin -5 s
    assert x["aset_strict_s"] == pytest.approx(75.0) and x["margin_strict_s"] == pytest.approx(-5.0)


@pytest.mark.parametrize("split", [False, True])
def test_strict_basis_is_an_option(split):
    s = settings()
    s.aset_rset.basis = "strict"
    r = assess(plan(split), cal(), s, jet_fire(75))
    x = row_of(r)
    assert x["aset_basis"] == "strict" and r["summary"]["aset_basis"] == "strict"
    assert x["aset_s"] == pytest.approx(75.0) and x["margin_s"] == pytest.approx(-5.0)
    assert x["aset_status"] == "Negative margin"
    # the other basis is still reported
    assert x["margin_arrival_s"] == pytest.approx(75 - 50 / 1.2 - 30, abs=0.06)
    assert any("ASET basis 'strict'" in a for a in r["assumptions"])
    assert r["summary"]["min_margin_strict_s"] == pytest.approx(-5.0)


def test_strict_margin_never_above_arrival_margin():
    for t in (72, 75, 80, 90, 120, 300):
        x = row_of(assess(plan(), cal(), settings(), jet_fire(t)))
        if x.get("margin_strict_s") is not None:
            assert x["margin_strict_s"] <= x["margin_arrival_s"] + 1e-9, t


def test_subdivision_does_not_change_scenario_results():
    for t in (20, 70, 72, 75, 90):
        a, b = row_of(assess(plan(False), cal(), settings(), jet_fire(t))), \
            row_of(assess(plan(True), cal(), settings(), jet_fire(t)))
        for k in ("scenario_status", "scenario_time_s", "aset_s", "margin_s", "margin_along_route_s",
                  "aset_strict_s", "margin_strict_s"):
            assert a[k] == b[k], (t, k)


def test_release_time_shifts_footprints():
    # release at 50 s + footprint time 25 s = 75 s, same as the 75 s case
    x = row_of(assess(plan(), cal(), settings(), jet_fire(25, release=50)))
    assert x["scenario_status"] == "Unaffected" and x["aset_strict_s"] == pytest.approx(75.0)
    assert x["margin_s"] == pytest.approx(75 - 50 / 1.2 - 30, abs=0.06)


def test_not_time_dependent_applies_every_footprint_from_release():
    r = assess(plan(), cal(), settings(), jet_fire(500, time_dependent=False))
    assert row_of(r)["scenario_status"] == "Rerouted"
    assert any("not time-dependent" in w for w in r["warnings"])


def test_aset_rset_breakdown_and_margin_states():
    s = settings()
    s.aset_rset.min_margin_s = 15
    x = row_of(assess(plan(), cal(), s, jet_fire(90)))
    b = x["rset"]
    assert (b["detection_s"], b["alarm_s"], b["pre_movement_s"], b["travel_s"], b["congestion_s"]) == (10, 5, 15, 50, 0)
    assert b["rset_s"] == pytest.approx(80.0)
    # arrival basis: fire reaches x = 50 at 90 s, the person leaves it at 71.67 s -> margin 18.33 s, ASET 98.33 s
    assert x["margin_s"] == pytest.approx(90 - 50 / 1.2 - 30, abs=0.06)
    assert x["aset_s"] == pytest.approx(80 + 90 - 50 / 1.2 - 30, abs=0.06)
    assert x["aset_status"] == "OK"                      # 18.33 >= 15
    s.aset_rset.min_margin_s = 20
    assert row_of(assess(plan(), cal(), s, jet_fire(90)))["aset_status"] == "Margin below limit"
    # strict basis: ASET 90 s, margin 10 s -> below the 15 s limit, OK with limit 0
    s.aset_rset.basis = "strict"
    s.aset_rset.min_margin_s = 15
    x = row_of(assess(plan(), cal(), s, jet_fire(90)))
    assert x["aset_s"] == pytest.approx(90.0) and x["margin_s"] == pytest.approx(10.0)
    assert x["aset_status"] == "Margin below limit"
    s.aset_rset.min_margin_s = 0
    assert row_of(assess(plan(), cal(), s, jet_fire(90)))["aset_status"] == "OK"


def test_arrival_margin_includes_congestion_delay():
    x = row_of(assess(plan(personnel=2), cal(), settings(), jet_fire(90)))
    c = x["rset"]["congestion_s"]
    assert c > 0
    assert x["margin_s"] == pytest.approx(90 - 50 / 1.2 - 30 - c, abs=0.06)
    assert x["aset_s"] == pytest.approx(x["rset"]["rset_s"] + x["margin_s"], abs=0.06)


def test_congestion_adds_to_rset():
    # two people: the second one is 1 s behind the first in the crowd model
    x = row_of(assess(plan(personnel=2), cal(), settings(), jet_fire(90)))
    assert x["rset"]["congestion_s"] > 0
    assert x["rset"]["rset_s"] == pytest.approx(80.0 + x["rset"]["congestion_s"])


def test_location_inside_zone_before_departure_has_no_viable_route():
    origin = HazardFootprint(id="o", hazard_type="thermal_radiation", value=12.5, unit="kW/m2", time_s=0,
                             points=sq(0, 0, 3))
    r = assess(plan(), cal(), settings(), jet_fire(20, extra=[origin]))
    x = row_of(r)
    assert x["scenario_status"] == "No viable route"
    assert x["aset_s"] == pytest.approx(0.0)
    assert r["summary"]["no_viable_route"] == 1 and r["summary"]["stranded"] == 1


# ---- muster availability ----------------------------------------------------------------
def test_muster_rule_any_time_vs_on_arrival():
    late = HazardFootprint(id="m", hazard_type="thermal_radiation", value=12.5, unit="kW/m2", time_s=200,
                           points=sq(36, 48, 3))
    sc = jet_fire(20, extra=[late])
    sc.destination_rule = "any_time"
    r = assess(plan(), cal(), settings(), sc)
    assert row_of(r)["scenario_status"] == "No viable route"
    m2 = next(d for d in r["destinations"] if d["name"] == "Muster 2")
    assert not m2["usable"] and m2["impaired_s"] == pytest.approx(200.0)
    sc.destination_rule = "on_arrival"
    r = assess(plan(), cal(), settings(), sc)
    x = row_of(r)
    assert x["scenario_status"] == "Rerouted" and x["scenario_time_s"] == pytest.approx(100.0)
    # the muster point is on the route and impaired at 200 s: ASET 200, margin 100
    assert x["aset_s"] == pytest.approx(200.0) and x["margin_s"] == pytest.approx(100.0)
    assert x["aset_strict_s"] == pytest.approx(200.0) and x["margin_strict_s"] == pytest.approx(100.0)


def test_wind_relation_of_muster_points():
    sc = jet_fire(20)
    sc.wind_from_deg = 270.0     # wind from the west, drawing north = page up
    sc.drawing_north_deg = 0.0
    r = assess(plan(), cal(), settings(), sc)
    w = {d["name"]: d["wind"] for d in r["destinations"]}
    assert w["Muster 1"] == "downwind"   # due east of the fire
    assert w["Muster 2"] != "downwind"


# ---- impairment limits and contour selection ----------------------------------------------
@pytest.mark.parametrize("limit,expected,warn", [(12.5, "contour 12.5", False), (10, "contour 5", False),
                                                 (50, "contour 37.5", False), (3, "contour 5", True)])
def test_conservative_contour_selection(limit, expected, warn):
    r = assess(plan(), cal(), settings(), jet_fire(70, limit=limit))
    assert r["hazard"]["regions"][0]["note"].startswith(expected)
    assert any("outermost contour" in w for w in r["warnings"]) == warn


def test_no_limit_means_not_assessed():
    sc = jet_fire(20)
    sc.limits = []
    r = assess(plan(), cal(), settings(), sc)
    assert row_of(r)["scenario_status"] == "Unaffected"
    assert any("not assessed" in w for w in r["warnings"])


def test_units_convert_to_base():
    lim = ImpairmentLimit(hazard_type="overpressure", value=1.45038, unit="psi")
    v, _ = effective_limit(lim)
    assert v == pytest.approx(0.1, rel=1e-4)   # bar
    lim = ImpairmentLimit(hazard_type="thermal_radiation", value=12500, unit="W/m2")
    assert effective_limit(lim)[0] == pytest.approx(12.5)


def test_toxic_load_gives_equivalent_concentration():
    # TL = C^n · t  ->  C = (TL / t)^(1/n) = (100000 / 10)^(1/2) = 100 ppm
    lim = ImpairmentLimit(hazard_type="toxic", unit="ppm", toxic_mode="toxic_load", toxic_load=100000, toxic_exponent_n=2,
                          exposure_time_s=600)
    c, note = effective_limit(lim)
    assert c == pytest.approx(100.0)
    assert "100 ppm" in note
    fps = [HazardFootprint(id=f"t{v}", hazard_type="toxic", value=v, unit="ppm", time_s=70, points=sq(45, 0, h))
           for v, h in ((50, 10), (100, 5), (300, 2))]
    sc = HazardScenario(id="tx", name="H2S", footprints=fps, mapping=CoordinateMapping(units="page"), limits=[lim])
    r = assess(plan(), cal(), settings(), sc)
    assert r["hazard"]["regions"][0]["note"].startswith("contour 100")
    assert row_of(r)["scenario_status"] == "Rerouted"


def test_visibility_lower_is_worse():
    fps = [HazardFootprint(id=f"v{v}", hazard_type="smoke_visibility", value=v, unit="m", time_s=70,
                           points=sq(45, 0, h)) for v, h in ((20, 10), (10, 5), (3, 2))]
    sc = HazardScenario(id="sm", name="Smoke", footprints=fps, mapping=CoordinateMapping(units="page"),
                        limits=[ImpairmentLimit(hazard_type="smoke_visibility", value=10, unit="m")])
    r = assess(plan(), cal(), settings(), sc)
    # visibility ≤ 10 m is impaired: the 10 m contour (smallest value at or above the limit)
    assert r["hazard"]["regions"][0]["note"].startswith("contour 10")
    assert row_of(r)["scenario_status"] == "Rerouted"


def test_grid_compared_cell_by_cell():
    vals = [13.0, 13.0, 13.0, 13.0, 13.0, 12.0]   # cells centred x = 41..51 (2 m), last one below the limit
    fp = HazardFootprint(id="g", hazard_type="thermal_radiation", value=0, unit="kW/m2", time_s=70, shape="grid",
                         grid=dict(x0=41, y0=0, dx=2, dy=2, nx=6, ny=1, values=vals))
    sc = HazardScenario(id="g", name="Grid", footprints=[fp], mapping=CoordinateMapping(units="page"),
                        limits=[ImpairmentLimit(hazard_type="thermal_radiation", value=12.5, unit="kW/m2")])
    f = HazardField(sc, 1.0)
    assert f.impaired_time(45, 0) == pytest.approx(70.0)
    assert f.impaired_time(51, 0) == float("inf")
    assert row_of(assess(plan(), cal(), settings(), sc))["scenario_status"] == "Rerouted"


def test_zones_only_grow():
    small = HazardFootprint(id="a", hazard_type="thermal_radiation", value=12.5, unit="kW/m2", time_s=10,
                            points=sq(45, 0, 5))
    later = HazardFootprint(id="b", hazard_type="thermal_radiation", value=12.5, unit="kW/m2", time_s=100,
                            points=sq(100, 100, 1))   # later data no longer covers the first area
    sc = HazardScenario(id="c", name="c", footprints=[small, later], mapping=CoordinateMapping(units="page"),
                        limits=[ImpairmentLimit(hazard_type="thermal_radiation", value=12.5, unit="kW/m2")])
    f = HazardField(sc, 1.0)
    assert f.impaired_time(45, 0) == pytest.approx(10.0)


# ---- coordinate mapping -------------------------------------------------------------------
def test_mapping_metres_rotation_and_y_up():
    m = CoordinateMapping(units="m", origin_page=[100, 200], ref_file=[1000, 2000], rotation_deg=90, y_up=True)
    # 10 m east in the file, turned 90° anticlockwise on the drawing = 10 m towards page-up, 0.5 m per unit
    (x, y), = to_page(m, 0.5, [(1010, 2000)])
    assert (x, y) == pytest.approx((100, 180))
    m0 = CoordinateMapping(units="m", origin_page=[0, 0], ref_file=[1000, 2000], y_up=True)
    (x, y), = to_page(m0, 1.0, [(1045, 2003)])
    assert (x, y) == pytest.approx((45, -3))   # y up in the file -> page y down


def test_two_point_mapping_round_trip():
    filep = [(500.0, 800.0), (560.0, 880.0)]
    pagep = [(20.0, 300.0), (220.0, 300.0)]
    m = solve_two_point(filep, pagep, 0.5, y_up=True)
    out = to_page(m, 0.5, filep + [(530.0, 840.0)])
    assert out[0] == pytest.approx(pagep[0]) and out[1] == pytest.approx(pagep[1])
    assert out[2] == pytest.approx((120.0, 300.0))   # midpoint maps to the midpoint
