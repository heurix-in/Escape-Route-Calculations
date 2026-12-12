"""Open items: reading scanned plot plans that have no escape routes drawn.

The test sheet is drawn here and passed through the same print-and-scan imitation
used for the Phase 2 test plans (``tools/phase2/plotgen.scan``: 150 dpi, 0.8° skew,
blur, noise, JPEG). It holds a 10 m wide crossing road, a 9 m wide pipe rack with
pipes drawn between its edges, and one building. Scale: 1 page unit = 1 m.

Hand-worked expectations, in page units of the un-skewed sheet:
  - horizontal road edges y = 400 and y = 410, x = 100 to 1100 -> centre-line y = 405, width 10 m
  - vertical road edges x = 600 and x = 610, y = 100 to 750 -> centre-line x = 605, width 10 m
  - pipe rack edges y = 200 and y = 209 with pipes at y = 203 and y = 206 -> not a road
The scan turns the sheet by 0.8° about its centre, so expected points are turned the
same way before comparing. Positions must match within 1.5 m; widths within 1 m.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pymupdf as fitz
import pytest

from evaq.vision import plotplan
from evaq.vision.raster_lines import read_raster

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "phase2"
sys.path.insert(0, str(TOOLS))
W, H = 1190.0, 842.0
SKEW = 0.8


def _sheet() -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    sh = page.new_shape()

    def line(a, b, w=1.0, gray=0.0):
        sh.draw_line(a, b)
        sh.finish(color=(gray, gray, gray), width=w)

    # crossing road, edges broken at the junction
    for y in (400, 410):
        line((100, y), (600, y))
        line((610, y), (1100, y))
    for x in (600, 610):
        line((x, 100), (x, 400))
        line((x, 410), (x, 750))
    # pipe rack: two edges and two pipes between them
    for y in (200, 209):
        line((100, y), (500, y))
    for y in (203, 206):
        line((100, y), (500, y), w=0.6, gray=0.45)
    # a building
    sh.draw_rect(fitz.Rect(700, 230, 900, 350))
    sh.finish(color=(0, 0, 0), width=1.0)
    sh.commit()
    return doc


@pytest.fixture(scope="module")
def scanned():
    import plotgen

    return plotgen.scan(_sheet(), dpi=150, skew_deg=SKEW, seed=3)


def _turn(p):
    """Where a point of the un-skewed sheet lands on the scan (cv2 turns counter-clockwise on screen)."""
    a = math.radians(SKEW)
    cx, cy = W / 2, H / 2
    dx, dy = p[0] - cx, p[1] - cy
    return (cx + dx * math.cos(a) + dy * math.sin(a), cy - dx * math.sin(a) + dy * math.cos(a))


def _dist_to(p, a, b):
    ax, ay = a
    bx, by = b
    L2 = (bx - ax) ** 2 + (by - ay) ** 2
    t = max(0.0, min(1.0, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L2))
    return math.dist(p, (ax + t * (bx - ax), ay + t * (by - ay)))


def test_scan_skew_is_measured(scanned):
    v = read_raster(scanned[0])
    assert abs(abs(v["skew_deg"]) - SKEW) < 0.15


def test_scan_roads_found_and_pipe_rack_rejected(scanned):
    page = scanned[0]
    v = read_raster(page)
    px = 72.0 / 150
    roads = plotplan.find_roads(v["segs"], 1.0, [], merge_off_tol=plotplan.SCAN_MERGE_OFF_PX * px,
                                merge_gap_tol=plotplan.SCAN_MERGE_GAP_PX * px,
                                pair_offset_tol_m=plotplan.SCAN_PAIR_OFFSET_M, between_any_style=True)
    assert roads, "no road read from the scan"
    for r in roads:
        assert 9.0 <= r["width_m"] <= 11.0, r
    # every hand-worked centre-line point is on a read road
    expected = [(x, 405) for x in range(150, 1100, 100)] + [(605, y) for y in range(150, 750, 100)]
    for q in expected:
        tq = _turn(q)
        d = min(_dist_to(tq, r["a"], r["b"]) for r in roads)
        assert d <= 1.5, (q, d)
    # nothing is read along the pipe rack (centre y = 204.5)
    for x in range(150, 500, 50):
        tq = _turn((x, 204.5))
        assert min(_dist_to(tq, r["a"], r["b"]) for r in roads) > 5.0, x


def test_scan_read_plot_plan_marks_scan_reading_for_review(scanned):
    r = plotplan.read_plot_plan(scanned[0], [], 1.0, True, 150)
    assert r["summary"]["mode"] == "roads"
    assert r["edges"]
    for e in r["edges"]:
        assert e["source"] == "detected_road_scan"
        assert e["confidence"] <= 0.6
        assert "read from scan" in e["label"]
    assert abs(abs(r["summary"]["skew_deg"]) - SKEW) < 0.15
    assert any("Scanned sheet without green escape routes" in n for n in r["summary"]["notes"])
    # total centre-line length: 1000 m + 650 m, within 5 %
    pos = {n["id"]: (n["x"], n["y"]) for n in r["nodes"]}
    total = sum(math.dist(pos[e["a"]], pos[e["b"]]) for e in r["edges"])
    assert abs(total - 1650) / 1650 < 0.05, total


def test_vector_road_reading_unchanged_by_scan_option():
    """The scan-only option is off for vector sheets: a pair with a lighter inner line stays a road there."""
    segs = []

    def s(a, b, style):
        segs.append(dict(a=a, b=b, op="l", green=False, style=style))

    dark = ("vec", 1.0, "[] 0")
    light = ("vec", 0.5, "[] 0")
    s((0, 0), (200, 0), dark)
    s((0, 10), (200, 10), dark)
    s((0, 5), (200, 5), light)
    plain = plotplan.find_roads(segs, 1.0, [])
    assert len(plain) == 1 and abs(plain[0]["width_m"] - 10) < 1e-6
    scan_rule = plotplan.find_roads(segs, 1.0, [], between_any_style=True)
    assert scan_rule == []
