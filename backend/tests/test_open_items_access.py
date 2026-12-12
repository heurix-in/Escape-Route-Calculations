"""Open item 1: wall- and obstacle-aware access legs (hand-worked cases).

Units: 1 page unit = 1 m. Walls are 0.1 m thick by default (half 0.05 m each
side); detour paths keep 0.01 m off barrier corners, so walked lengths below
are checked to 0.1 m.
"""
from __future__ import annotations

import math

import pytest

from evaq.engine.routing import calculate
from evaq.models import Area, Calibration, Destination, DrawingModel, Edge, Location, Node, Settings, Zone

CAL = Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")


def N(i, x, y, **k):
    return Node(id=i, x=x, y=y, status="confirmed", **k)


def walkway(**extra):
    """Walkway A(0,0)–B(100,0), muster M at B."""
    m = DrawingModel(nodes=[N("A", 0, 0), N("B", 100, 0)],
                     edges=[Edge(id="AB", a="A", b="B", status="confirmed", width_m=2.0)],
                     destinations=[Destination(id="M", name="Muster", x=100, y=0)])
    for k, v in extra.items():
        getattr(m, k).extend(v)
    return m


def settings(snap=20.0):
    s = Settings()
    s.snap_tolerance_m = snap
    return s


def res(r, loc="L"):
    return next(x for x in r["results"] if x["location_id"] == loc)


BUILDING = [[10, 5], [30, 5], [30, 25], [10, 25]]


def test_building_with_door_gives_straight_leg_through_door():
    # Location (20,15) inside a building whose south wall y=5 has a 1.0 m door at (20,5).
    # Straight leg to (20,0) passes the door: 15 m; then 80 m to the muster. Distance 95 m.
    m = walkway(zones=[Zone(id="BLD", kind="building", points=BUILDING)],
                locations=[Location(id="L", name="Inside", x=20, y=15)])
    m.nodes.append(N("D", 20, 5, type="door", width_m=1.0))
    r = res(calculate(m, CAL, settings()))
    assert r["distance_m"] == pytest.approx(95.0, abs=0.01)


def test_building_without_door_has_no_clear_access():
    # Same building, no door anywhere: the location is enclosed, so it must not connect.
    m = walkway(zones=[Zone(id="BLD", kind="building", points=BUILDING)],
                locations=[Location(id="L", name="Inside", x=20, y=15)])
    r = calculate(m, CAL, settings())
    rr = res(r)
    assert rr.get("total_time_s") is None
    text = " ".join([str(rr.get("problem") or "")] + [str(w) for w in r["warnings"]])
    assert "no clear access" in text


def test_door_away_from_straight_line_gives_walk_through_the_door():
    # Door 1.0 m wide at (12,5) (gap x 11.5..12.5). Location (20,15), snap 30 m.
    # Shortest walk: (20,15) -> door jamb near (12.5,5) -> straight down to (12.5,0).
    # = hypot(7.5,10) + 5 = 12.5 + 5 = 17.5 m (corner nudges change it by < 0.1 m).
    # Then 87.5 m along the walkway. Distance about 105 m.
    m = walkway(zones=[Zone(id="BLD", kind="building", points=BUILDING)],
                locations=[Location(id="L", name="Inside", x=20, y=15)])
    m.nodes.append(N("D", 12, 5, type="door", width_m=1.0))
    r = res(calculate(m, CAL, settings(30.0)))
    assert r["distance_m"] == pytest.approx(17.5 + 87.5, abs=0.15)


def test_obstacle_between_location_and_walkway_walks_around():
    # Obstacle x 15..25, y 2..6; location (20,8). Straight drop to (20,0) is blocked.
    # Around the west corner: (20,8) -> (15,6) -> (15,0) = hypot(5,2) + 6 = 11.385 m,
    # then 85 m to the muster: 96.385 m. (Before: "blocked", no route.)
    m = walkway(zones=[Zone(id="OB", kind="obstacle", points=[[15, 2], [25, 2], [25, 6], [15, 6]])],
                locations=[Location(id="L", name="Behind", x=20, y=8)])
    r = res(calculate(m, CAL, settings(15.0)))
    assert r["distance_m"] == pytest.approx(math.hypot(5, 2) + 6 + 85, abs=0.1)


def test_detour_longer_than_snap_is_no_clear_access():
    # Same obstacle; walk 11.4 m but snap 10 m -> no connection, reported as no clear access.
    m = walkway(zones=[Zone(id="OB", kind="obstacle", points=[[15, 2], [25, 2], [25, 6], [15, 6]])],
                locations=[Location(id="L", name="Behind", x=20, y=8)])
    r = calculate(m, CAL, settings(10.0))
    assert res(r).get("total_time_s") is None


def test_clear_straight_leg_unchanged():
    # No barriers: leg is the straight 8 m drop, distance 8 + 80 = 88 m, as before this change.
    m = walkway(locations=[Location(id="L", name="Open", x=20, y=8)])
    assert res(calculate(m, CAL, settings()))["distance_m"] == pytest.approx(88.0, abs=1e-6)


def test_segment_through_wall_without_door_is_warned_and_treated_as_opening():
    # A spur from (50,0) to (50,20) crosses wall y=10 (x 40..60) where no door is marked.
    m = walkway(zones=[Zone(id="W1", kind="wall", points=[[40, 10], [60, 10]])],
                locations=[Location(id="L", name="North", x=50, y=20)])
    m.nodes += [N("J", 50, 0), N("S", 50, 20)]
    m.edges = [Edge(id="AJ", a="A", b="J", status="confirmed"), Edge(id="JB", a="J", b="B", status="confirmed"),
               Edge(id="JS", a="J", b="S", status="confirmed")]
    r = calculate(m, CAL, settings())
    assert any("passes through the wall" in w and "JS" in w for w in r["warnings"])
    assert res(r)["distance_m"] == pytest.approx(20 + 50, abs=0.01)


def test_area_points_behind_wall():
    # Area x 10..30, y 2..12, corners only. Wall y=8 from x=0 to x=40.
    # Corners (10,2),(30,2): straight 2 m legs. Corners (10,12),(30,12): behind the wall.
    # Straight they are 12 m from the walkway (within a 15 m snap) but the wall is in the way;
    # their shortest walk goes round a wall end: hypot(10,4) + 8 = 18.77 m > 15 m.
    area = Area(id="AR", name="Unit", points=[[10, 2], [30, 2], [30, 12], [10, 12]], sample_grid=False)
    wall = Zone(id="W", kind="wall", points=[[0, 8], [40, 8]])
    r = calculate(walkway(areas=[area], zones=[wall]), CAL, settings(15.0))
    a = r["escape_analysis"]["areas"][0]
    assert a["points_without_clear_access"] == 2
    assert a["interior_points_beyond_snap"] == 0
    assert any(c["check"] == "access" for c in a["assessment"]["checks"])
    assert a["assessment"]["verdict"] == "review"
    r = calculate(walkway(areas=[area], zones=[wall]), CAL, settings(25.0))
    a = r["escape_analysis"]["areas"][0]
    assert a["points_without_clear_access"] == 0
    # With a 25 m snap both reach the walkway. Worst point (10,12): leg 18.77 m round the west
    # end to (0,0), then 100 m along the walkway (118.8 m). (30,12) goes round the east end to
    # (40,0) then 60 m (78.8 m); bottom corners are 2 + 90 or 2 + 70 m.
    wp = a["worst_point"]
    assert wp["xy"] == [10, 12]
    assert wp["access_leg_m"] == pytest.approx(math.hypot(10, 4) + 8, abs=0.1)
