"""Scan fix: suggested start points on scanned plans, and sloping roads read from scans.

All sheets are synthetic. The scanned sheets go through the same print-and-scan imitation
as the earlier test plans (``tools/phase2/plotgen.scan``: 150 dpi, 0.8 deg skew, blur,
noise, JPEG). Scale: 1 page unit = 1 m unless stated.

What the tests pin down (each failed on the Phase 4 code, commit 197fa10):
  1. A road drawn at a slope on a scan is read (only horizontal and vertical roads were).
  2. A start point at a building door gets one access leg, towards the nearest road. A second,
     longer leg along the wall to a road further away gave the Plant B CCR route 29 % short.
  3. A label inside a building outline does not add a second start point inside the building
     (legacy SS-2: the label point was inside the building and could not be routed).
  4. A label point never stays inside an obstacle, and every suggested point carries review flags.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pymupdf as fitz
import pytest
from shapely.geometry import LineString, Polygon, box

from evaq.models import Destination, DrawingModel, Edge, Location, Node, Zone
from evaq.vision import plotplan
from evaq.vision.raster_lines import read_raster

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "phase2"
sys.path.insert(0, str(TOOLS))
W, H = 1190.0, 842.0
SKEW = 0.8
SLOPE_DEG = 25.0


# ---------------------------------------------------------------------------
# 1. Sloping roads on a scan
# ---------------------------------------------------------------------------
# Hand-worked sheet (page units = m): a horizontal road, edges y = 600 and 610, x = 100 to 1100
# (centre y = 605), and a sloping road 10 m wide whose centre-line runs from (200, 595) up
# and to the right at 25 deg for 600 m, ending at about (743.8, 341.4). Its edges are the
# centre-line moved 5 m either side, square to its direction.


def _slope_dir():
    a = math.radians(SLOPE_DEG)
    return (math.cos(a), -math.sin(a))


def _sloping_centre():
    ux, uy = _slope_dir()
    a = (200.0, 595.0)
    return a, (a[0] + 600 * ux, a[1] + 600 * uy)


def _sloping_sheet() -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    sh = page.new_shape()

    def line(a, b, w=1.0):
        sh.draw_line(a, b)
        sh.finish(color=(0, 0, 0), width=w)

    for y in (600, 610):
        line((100, y), (1100, y))
    (ax, ay), (bx, by) = _sloping_centre()
    ux, uy = _slope_dir()
    nx_, ny_ = -uy, ux
    for s in (-5, 5):
        line((ax + s * nx_, ay + s * ny_), (bx + s * nx_, by + s * ny_))
    # a building with a diagonal hatch must not give sloping roads
    sh.draw_rect(fitz.Rect(850, 150, 1000, 260))
    sh.finish(color=(0, 0, 0), width=1.0)
    for k in range(0, 250, 12):
        sh.draw_line((850 + max(0, k - 110), 150 + min(k, 110)), (850 + min(k, 150), 150 + max(0, k - 150)))
        sh.finish(color=(0, 0, 0), width=0.5)
    sh.commit()
    return doc


@pytest.fixture(scope="module")
def sloping_scan():
    import plotgen

    return plotgen.scan(_sloping_sheet(), dpi=150, skew_deg=SKEW, seed=5)


def _turn(p):
    a = math.radians(SKEW)
    cx, cy = W / 2, H / 2
    dx, dy = p[0] - cx, p[1] - cy
    return (cx + dx * math.cos(a) + dy * math.sin(a), cy - dx * math.sin(a) + dy * math.cos(a))


def _roads(page, **kw):
    v = read_raster(page, **kw)
    px = 72.0 / 150
    roads = plotplan.find_roads(v["segs"], 1.0, [], merge_off_tol=plotplan.SCAN_MERGE_OFF_PX * px,
                                merge_gap_tol=plotplan.SCAN_MERGE_GAP_PX * px,
                                pair_offset_tol_m=plotplan.SCAN_PAIR_OFFSET_M, between_any_style=True)
    return v, roads


def _d(p, r):
    return LineString([r["a"], r["b"]]).distance(LineString([p, p]).centroid)


def test_sloping_road_read_from_scan(sloping_scan):
    v, roads = _roads(sloping_scan[0])
    assert v["sloping_lines"] >= 2
    (ax, ay), _ = _sloping_centre()
    ux, uy = _slope_dir()
    # centre-line points every 50 m from 50 m to 550 m along the sloping road
    for s in range(50, 600, 50):
        q = _turn((ax + s * ux, ay + s * uy))
        d = min(_d(q, r) for r in roads)
        assert d <= 1.5, (s, d)
    sloped = [r for r in roads if 10 < abs(math.degrees(math.atan2(r["b"][1] - r["a"][1], r["b"][0] - r["a"][0]))) % 180 < 170]
    assert sloped, "no sloping road read"
    for r in sloped:
        assert 9.0 <= r["width_m"] <= 11.0, r
    # the horizontal road is still read
    for x in range(250, 1100, 150):
        assert min(_d(_turn((x, 605)), r) for r in roads) <= 1.5, x


def test_hatching_does_not_give_sloping_roads(sloping_scan):
    _, roads = _roads(sloping_scan[0])
    inside = box(860, 160, 990, 250)
    for r in roads:
        assert not LineString([r["a"], r["b"]]).intersects(inside), r


def test_sloping_reading_can_be_switched_off(sloping_scan):
    v = read_raster(sloping_scan[0], sloping=False)
    assert v["sloping_lines"] == 0
    assert not any(s.get("sloping") for s in v["segs"])


def test_scan_summary_no_longer_says_only_horizontal_and_vertical(sloping_scan):
    r = plotplan.read_plot_plan(sloping_scan[0], [], 1.0, True, 150)
    notes = " ".join(r["summary"]["notes"])
    assert "only horizontal and vertical roads" not in notes
    assert "curved roads are not read from scans" in notes
    pos = {n["id"]: (n["x"], n["y"]) for n in r["nodes"]}
    total = sum(math.dist(pos[e["a"]], pos[e["b"]]) for e in r["edges"])
    # 1000 m horizontal + 600 m sloping road, within 5 % (the sloping road ends on the horizontal one)
    assert abs(total - 1600) / 1600 < 0.05, total


# ---------------------------------------------------------------------------
# 2. Access legs from a building door
# ---------------------------------------------------------------------------


def _ccr_model():
    """Like the Plant B CCR, in metres: building x 490-535, y 200-240, door on the west wall at (490, 210).
    Road RC runs north-south at x = 470 (20 m west of the wall); road RA runs east-west at y = 180
    (30 m north of the door). Old rule: second leg kept when it is within max(1.5 x nearest, nearest + 20 m)
    = 39 m, so a 30 m leg along the wall to RA was added and the route skipped the walk out to RC."""
    nodes = [Node(id="ra0", x=400, y=180, status="confirmed"), Node(id="ra1", x=470, y=180, status="confirmed"),
             Node(id="ra2", x=540, y=180, status="confirmed"), Node(id="rc1", x=470, y=300, status="confirmed")]
    edges = [Edge(id="RA1", a="ra0", b="ra1", kind="road", status="confirmed"),
             Edge(id="RA2", a="ra1", b="ra2", kind="road", status="confirmed"),
             Edge(id="RC", a="ra1", b="rc1", kind="road", status="confirmed")]
    ccr = Zone(id="CCR", kind="obstacle", points=[[490, 200], [535, 200], [535, 240], [490, 240]], label="CCR")
    return DrawingModel(nodes=nodes, edges=edges, zones=[ccr],
                        locations=[Location(id="L", name="CCR", x=490.0, y=210.0)],
                        destinations=[Destination(id="D", name="MP-1", x=530, y=180)])


def test_door_point_gets_one_leg_towards_the_nearest_road():
    m = _ccr_model()
    res = plotplan.connect_points(m, 1.0, token="t", which="locations")
    legs = [d for d in res["details"] if d["point"] == "CCR"]
    assert len(legs) == 1, legs
    leg = next(e for e in m.edges if e.source == "generated_access")
    pos = {n.id: (n.x, n.y) for n in m.nodes}
    end = pos[leg.b]
    assert end[0] == pytest.approx(470, abs=0.5) and end[1] == pytest.approx(210, abs=0.5)
    assert legs[0]["length_m"] == pytest.approx(20.0, abs=1.0)


def test_point_away_from_a_building_still_gets_two_legs():
    """Open ground (no building): the second leg is kept, as before."""
    m = _ccr_model()
    m.zones = []
    m.locations = [Location(id="L", name="Yard", x=480.0, y=200.0)]
    res = plotplan.connect_points(m, 1.0, token="t", which="locations")
    assert res["legs"] == 2


# ---------------------------------------------------------------------------
# 3 and 4. Label points
# ---------------------------------------------------------------------------


def _text(s, x, y, w=60, h=8):
    return dict(text=s, bbox=(x - w / 2, y - h / 2, x + w / 2, y + h / 2))


def test_label_inside_building_adds_no_second_point_inside_it():
    """Legacy SS-2: the building outline answers for the label; no point is left inside the building."""
    bldg = Polygon([(100, 100), (160, 100), (160, 140), (100, 140)])
    classes = dict(areas=[], doors=[], obstacles=[dict(kind="building", label="SUBSTATION SS-2", poly=bldg)])
    blk = plotplan.Blocker([bldg], 1.0)
    res = plotplan.suggest_points(classes, [_text("SUBSTATION SS-2", 130, 120)], [], 1.0, [], [], [], blk,
                                  from_labels=True)
    assert len(res["locations"]) == 1
    assert res["skipped_labels"] and res["skipped_labels"][0]["name"] == "SUBSTATION SS-2"


def test_label_point_moved_out_of_an_obstacle_and_flagged():
    vessel = Polygon([(195, 195), (215, 195), (215, 215), (195, 215)])
    classes = dict(areas=[], doors=[], obstacles=[dict(kind="equipment", label="", poly=vessel)])
    blk = plotplan.Blocker([vessel], 1.0)
    res = plotplan.suggest_points(classes, [_text("UNIT-400 SEPARATION", 205, 205)], [], 1.0, [], [], [], blk,
                                  from_labels=True)
    (loc,) = res["locations"]
    assert blk.free_point((loc["x"], loc["y"]))
    assert "moved_out_of_obstacle" in loc["review_flags"] and "label_position_only" in loc["review_flags"]
    assert loc["confidence"] <= 0.35


def test_two_label_lines_of_one_unit_give_one_point():
    blk = plotplan.Blocker([], 1.0)
    classes = dict(areas=[], doors=[], obstacles=[])
    res = plotplan.suggest_points(classes, [_text("UNIT-200", 300, 300), _text("DEHYDRATION", 300, 312)], [], 1.0,
                                  [], [], [], blk, from_labels=True)
    assert len(res["locations"]) == 1
    assert "UNIT-200" in res["locations"][0]["name"] and "DEHYDRATION" in res["locations"][0]["name"]


def test_check_suggestions_flags_problems_and_lowers_confidence():
    vessel = Polygon([(40, -10), (60, -10), (60, 10), (40, 10)])
    blk = plotplan.Blocker([vessel], 1.0)
    net = [LineString([(0, 50), (200, 50)]), LineString([(300, -50), (300, -200)])]
    pts = [dict(x=50, y=0, name="in vessel", confidence=0.6, reason="r"),
           dict(x=150, y=45, name="good", confidence=0.6, reason="r"),
           dict(x=50, y=-30, name="behind vessel", confidence=0.6, reason="r")]
    plotplan.check_suggestions(pts, net, blk, 1.0)
    a, b, c = pts
    assert "inside_obstacle" in a["review_flags"] and a["confidence"] < 0.6
    assert b["review_flags"] == [] and b["confidence"] == 0.6 and b["access_m"] == 5.0
    assert "far_from_network" in c["review_flags"]
    assert "straight_join_crosses_obstacle" in c["review_flags"]
    assert "check:" in c["reason"]


def test_review_flags_reach_the_model_and_default_empty():
    assert Location(id="x", name="x", x=0, y=0).review_flags == []
    assert Destination(id="x", name="x", x=0, y=0, review_flags=["far_from_network"]).review_flags == ["far_from_network"]
