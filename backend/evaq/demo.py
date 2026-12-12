"""Demo plant: generates plot-plan PDFs (Rev A / Rev B, with and without escape arrows)
and matching verified route models. Used for onboarding and automated tests."""
from __future__ import annotations

import math

import pymupdf as fitz

from .models import Area, CriteriaSet, Destination, DrawingModel, Edge, Level, Location, Node, Zone

A3 = (1190.55, 841.89)
SCALE = 500  # 1:500 @ A3
MPU = 25.4 / 72 * SCALE / 1000  # metres per page unit
GREEN = (0.0, 0.62, 0.30)
BLACK = (0, 0, 0)
GREY = (0.45, 0.45, 0.45)


def _arrowhead(page, tip, direction, size=9):
    dx, dy = direction
    n = math.hypot(dx, dy) or 1
    dx, dy = dx / n, dy / n
    bx, by = tip[0] - dx * size, tip[1] - dy * size
    px, py = -dy * size * 0.45, dx * size * 0.45
    page.draw_polyline([tip, (bx + px, by + py), (bx - px, by - py)], color=None, fill=GREEN, closePath=True)


def _route(page, pts, spacing=90):
    page.draw_polyline(pts, color=GREEN, width=2.2)
    acc = 0.0
    next_head = spacing * 0.6
    for i in range(len(pts) - 1):
        p, q = pts[i], pts[i + 1]
        L = math.dist(p, q)
        while acc + L >= next_head and next_head < acc + L - 4:
            t = (next_head - acc) / L
            tip = (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
            _arrowhead(page, tip, (q[0] - p[0], q[1] - p[1]))
            next_head += spacing
        acc += L
    p, q = pts[-2], pts[-1]
    _arrowhead(page, q, (q[0] - p[0], q[1] - p[1]))


def _dim(page, x0, x1, y, text):
    page.draw_line((x0, y), (x1, y), color=GREY, width=0.5)
    for x in (x0, x1):
        page.draw_line((x, y - 4), (x, y + 4), color=GREY, width=0.5)
    page.insert_text(((x0 + x1) / 2 - len(text) * 2.2, y - 3), text, fontsize=7, color=GREY)


def draw_plant(rev: str = "A", arrows: bool = True) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=A3[0], height=A3[1])
    # frame + plant boundary
    page.draw_rect(fitz.Rect(15, 15, A3[0] - 15, A3[1] - 15), color=BLACK, width=1.2)
    page.draw_rect(fitz.Rect(40, 40, 1000, 800), color=BLACK, width=1.5, dashes="[8 4] 0")
    # roads (double lines)
    for y in (380, 420):
        page.draw_line((40, y), (1000, y), color=GREY, width=0.8)
    for x in (500, 540):
        page.draw_line((x, 40), (x, 380), color=GREY, width=0.8)
        page.draw_line((x, 420), (x, 800), color=GREY, width=0.8)
    # buildings
    bld = [((100, 100, 300, 250), "COMPRESSOR HOUSE"), ((600, 100, 760, 220), "PUMP HOUSE"),
           ((820, 100, 960, 250), "CONTROL ROOM"), ((620, 560, 760, 700), "ELECTRICAL SUBSTATION")]
    for (x0, y0, x1, y1), name in bld:
        page.draw_rect(fitz.Rect(x0, y0, x1, y1), color=BLACK, width=1.2, fill=(0.93, 0.94, 0.96))
        page.insert_text((x0 + 6, y0 + 16), name, fontsize=8)
    # doors (gaps marked)
    for x, y in ((200, 250), (200, 100), (680, 220), (890, 250), (620, 640)):
        page.draw_rect(fitz.Rect(x - 5, y - 2, x + 5, y + 2), color=BLACK, fill=(1, 1, 1), width=0.6)
    # tank farm
    page.draw_rect(fitz.Rect(90, 500, 320, 740), color=BLACK, width=1.0)
    page.insert_text((96, 494), "TANK FARM (BUNDED)", fontsize=8)
    for cx, cy in ((150, 560), (260, 560), (150, 680), (260, 680)):
        page.draw_circle((cx, cy), 40, color=BLACK, width=1.0)
    # pipe rack platform (+6.0 m)
    page.draw_rect(fitz.Rect(330, 305, 460, 325), color=BLACK, width=0.8, fill=(0.97, 0.95, 0.88))
    page.insert_text((332, 300), "PIPE RACK PLATFORM EL +6.0 m", fontsize=6.5)
    # stair symbol
    page.draw_rect(fitz.Rect(450, 325, 470, 350), color=BLACK, width=0.6)
    for k in range(6):
        page.draw_line((450, 328 + 4 * k), (470, 328 + 4 * k), color=BLACK, width=0.4)
    page.insert_text((472, 342), "STAIR", fontsize=6)
    if rev == "A":
        page.draw_line((340, 325), (340, 350), color=BLACK, width=0.6)
        page.draw_line((344, 325), (344, 350), color=BLACK, width=0.6)
        page.insert_text((347, 342), "LADDER", fontsize=6)
    # muster points
    mp2 = (520, 760) if rev == "A" else (440, 760)
    for (x, y), name in (((960, 400), "MUSTER POINT 1"), (mp2, "ASSEMBLY POINT 2")):
        page.draw_rect(fitz.Rect(x - 10, y - 10, x + 10, y + 10), color=GREEN, width=1.5)
        page.insert_text((x - 30, y + 22), name, fontsize=7)
    # revision B changes
    if rev == "B":
        page.draw_rect(fitz.Rect(330, 370, 420, 430), color=BLACK, width=1.2, fill=(0.85, 0.85, 0.85))
        page.insert_text((332, 440), "NEW SKID K-102", fontsize=7)
        page.draw_rect(fitz.Rect(495, 450, 545, 560), color=(0.8, 0, 0), width=1.0, dashes="[3 3] 0")
        page.insert_text((548, 500), "RESTRICTED – PIPE RACK FDN", fontsize=6.5, color=(0.8, 0, 0))
    # dimensions (mm) for calibration detection
    _dim(page, 100, 300, 85, f"{200 * MPU * 1000:.0f}")
    _dim(page, 600, 760, 85, f"{160 * MPU * 1000:.0f}")
    _dim(page, 820, 960, 85, f"{140 * MPU * 1000:.0f}")
    # escape routes
    if arrows:
        if rev == "A":
            _route(page, [(60, 400), (960, 400)])
            _route(page, [(520, 60), (520, 380)])
            _route(page, [(520, 420), (520, 745)])
        else:
            _route(page, [(60, 400), (320, 400)])
            _route(page, [(430, 400), (960, 400)])
            _route(page, [(520, 60), (520, 380)])
            _route(page, [(200, 300), (505, 300)])
            _route(page, [(520, 570), (520, 760), (455, 760)])
        _route(page, [(200, 255), (200, 385)] if rev == "A" else [(200, 255), (200, 295)])
        _route(page, [(200, 95), (200, 70), (505, 70)])
        _route(page, [(680, 225), (680, 385)])
        _route(page, [(890, 255), (890, 385)])
        _route(page, [(330, 620), (505, 620)])
        _route(page, [(615, 640), (535, 640)])
    # legend + title block
    page.draw_rect(fitz.Rect(1010, 40, 1175, 800), color=BLACK, width=1.0)
    page.insert_text((1020, 60), "LEGEND", fontsize=9)
    if arrows:
        page.draw_line((1020, 80), (1060, 80), color=GREEN, width=2.2)
        _arrowhead(page, (1068, 80), (1, 0))
        page.insert_text((1074, 83), "ESCAPE ROUTE", fontsize=7)
    page.insert_text((1020, 100), "MUSTER / ASSEMBLY POINT", fontsize=7)
    # scale bar 20 m
    L = 20 / MPU
    page.draw_line((1020, 650), (1020 + L, 650), color=BLACK, width=1.0)
    page.insert_text((1018, 664), "0", fontsize=7)
    page.insert_text((1020 + L - 8, 664), "20 m", fontsize=7)
    page.insert_text((1020, 700), "EVAQ DEMO PLANT", fontsize=10)
    page.insert_text((1020, 714), "OVERALL PLOT PLAN", fontsize=8)
    page.insert_text((1020, 732), "DWG NO: DEMO-PP-001", fontsize=7)
    page.insert_text((1020, 746), f"REV: {rev}", fontsize=7)
    page.insert_text((1020, 760), "SCALE 1:500 @ A3", fontsize=7)
    doc.set_metadata({"title": f"EVAQ Demo Plant – Plot Plan Rev {rev}", "producer": "EVAQ demo generator"})
    data = doc.tobytes()
    doc.close()
    return data


def demo_model(rev: str = "A") -> DrawingModel:
    c = "confirmed"

    def n(i, x, y, level="L0", **k):
        return Node(id=i, x=x, y=y, level=level, status=c, source="demo", **k)

    def e(i, a, b, kind="walkway", directed=True, **k):
        return Edge(id=i, a=a, b=b, kind=kind, directed=directed, status=c, source="demo", **k)

    nodes = [
        n("MRW", 60, 400), n("J1", 200, 400), n("J6", 340, 400), n("J5", 470, 400), n("J2", 520, 400),
        n("J3", 680, 400), n("J4", 890, 400), n("MP1N", 960, 400, type="exit"),
        n("C1", 200, 255, type="door", width_m=1.2, label="Compressor house south door"),
        n("C2", 200, 100, type="door", width_m=1.0, label="Compressor house north door"),
        n("CI", 200, 180, label="Compressor house aisle"),
        n("V0", 520, 60), n("T1", 520, 620), n("S1", 520, 640),
        n("MP2N", 520, 760) if rev == "A" else n("MP2N", 440, 760),
        n("P1", 680, 225, type="door", width_m=1.0, label="Pump house door"),
        n("CR", 890, 255, type="door", width_m=1.0, label="Control room door"),
        n("TF", 330, 620, type="gate", width_m=1.5, label="Bund access"),
        n("SS", 615, 640, type="door", width_m=1.0, label="Substation door"),
        n("PR1", 340, 315, level="L1"), n("PR2", 450, 315, level="L1"),
        n("ST1", 455, 325, level="L1", type="stair_landing"), n("ST0", 465, 350, type="stair_landing"),
    ]
    edges = [
        e("R1", "MRW", "J1", kind="road", width_m=6), e("R2", "J1", "J6", kind="road", width_m=6),
        e("R3", "J6", "J5", kind="road", width_m=6), e("R4", "J5", "J2", kind="road", width_m=6),
        e("R5", "J2", "J3", kind="road", width_m=6), e("R6", "J3", "J4", kind="road", width_m=6),
        e("R7", "J4", "MP1N", kind="road", width_m=6),
        e("V1", "V0", "J2", kind="road", width_m=6),
        e("V2", "J2", "T1", kind="road", width_m=6), e("V3", "T1", "S1", kind="road", width_m=6),
        e("V4", "S1", "MP2N", kind="road", width_m=6, points=[] if rev == "A" else [[520, 760]]),
        e("W1", "C1", "J1", width_m=1.5),
        e("CH1", "CI", "C1", kind="corridor", directed=False, width_m=1.2, label="Compressor house aisle"),
        e("CH2", "CI", "C2", kind="corridor", directed=False, width_m=1.2, label="Compressor house aisle"),
        e("W8", "C2", "V0", width_m=1.2, points=[[200, 70], [520, 70]], label="North escape walkway"), e("W2", "P1", "J3", width_m=1.2), e("W3", "CR", "J4", width_m=1.2),
        e("W4", "TF", "T1", width_m=1.2), e("W5", "SS", "S1", width_m=1.2),
        e("PL1", "PR1", "PR2", kind="platform", directed=False, width_m=1.0),
        e("PL2", "PR2", "ST1", kind="platform", directed=False, width_m=1.0),
        e("ST", "ST1", "ST0", kind="stair", directed=False, width_m=1.0, label="Pipe rack stair"),
        e("W6", "ST0", "J5", width_m=1.0),
    ]
    zones = [
        Zone(id="Z-TANKS", kind="obstacle", points=[[110, 520], [300, 520], [300, 720], [110, 720]], label="Tank bund interior"),
    ]
    if rev == "A":
        nodes.append(n("LD0", 340, 350))
        nodes.append(n("LD1", 340, 325, level="L1", type="ladder_landing"))
        edges += [
            e("PL0", "PR1", "LD1", kind="platform", directed=False, width_m=1.0),
            e("LAD", "LD1", "LD0", kind="ladder", directed=False, width_m=0.6, label="Escape ladder"),
            e("W7", "LD0", "J6", width_m=1.0),
        ]
    else:
        edges = [x for x in edges if x.id not in ("R3", "V2")]
        nodes += [n("K1", 200, 300), n("K2", 520, 300)]
        edges = [x for x in edges if x.id not in ("W1", "V1")]
        edges += [
            e("W1A", "C1", "K1", width_m=1.5), e("W1B", "K1", "J1", width_m=1.5),
            e("K12", "K1", "K2", width_m=1.5, label="New compressor escape walkway"),
            e("V1A", "V0", "K2", kind="road", width_m=6), e("V1B", "K2", "J2", kind="road", width_m=6),
        ]
        zones += [
            Zone(id="Z-SKID", kind="obstacle", points=[[330, 370], [420, 370], [420, 430], [330, 430]], label="New skid K-102"),
            Zone(id="Z-FDN", kind="restricted", points=[[495, 450], [545, 450], [545, 560], [495, 560]], label="Pipe rack foundation works"),
        ]
    locations = [
        Location(id="LOC-01", name="Compressor Area", x=200, y=180, personnel=5),
        Location(id="LOC-02", name="Pump House", x=680, y=235, personnel=4),
        Location(id="LOC-03", name="Control Room", x=890, y=262, personnel=3),
        Location(id="LOC-04", name="Tank Farm", x=345, y=620, personnel=8),
        Location(id="LOC-05", name="Pipe Rack Level 2", x=395, y=315, level="L1", personnel=6),
        Location(id="LOC-06", name="Electrical Substation", x=605, y=640, personnel=2),
    ]
    mp2 = (520, 760) if rev == "A" else (440, 760)
    destinations = [
        Destination(id="MP1", name="Primary Muster Point", x=960, y=400, category="primary_muster", capacity=40),
        Destination(id="MP2", name="Secondary Assembly Point", x=mp2[0], y=mp2[1], category="secondary_muster", capacity=30),
    ]
    areas = [
        Area(id="A-COMP", name="Compressor house", category="building",
             points=[[170, 90], [230, 90], [230, 265], [170, 265]], criteria_id=None),
        Area(id="A-PUMP", name="Pump house", category="process",
             points=[[650, 205], [710, 205], [710, 260], [650, 260]]),
        Area(id="A-PR", name="Pipe rack platform", category="platform", level="L1",
             points=[[330, 305], [465, 305], [465, 335], [330, 335]]),
    ]
    return DrawingModel(
        levels=[Level(id="L0", name="Grade", elevation_m=0.0), Level(id="L1", name="Pipe rack platform", elevation_m=6.0)],
        nodes=nodes, edges=edges, zones=zones, locations=locations, destinations=destinations, areas=areas,
    )


EXAMPLE_BASIS = ("Example values for the demo only – user input, not a regulatory value. "
                 "Replace with the project's basis of design.")


def demo_criteria_sets() -> list[CriteriaSet]:
    """Example acceptance criteria for the demo project (user inputs, not regulatory values)."""
    return [
        CriteriaSet(id="EX-OUTDOOR", name="Example – outdoor process area", basis=EXAMPLE_BASIS,
                    max_travel_time_s=150, max_dead_end_m=30, max_common_path_m=60),
        CriteriaSet(id="EX-BUILDING", name="Example – occupied building", basis=EXAMPLE_BASIS,
                    max_travel_time_s=150, max_dead_end_m=15, max_common_path_m=30, min_door_width_m=0.9),
        CriteriaSet(id="EX-ELEVATED", name="Example – elevated platform", basis=EXAMPLE_BASIS,
                    max_travel_time_s=150, max_dead_end_m=15, min_independent_routes=2, min_route_width_m=0.8),
    ]


def demo_escape_settings(settings) -> None:
    settings.escape.criteria_sets = demo_criteria_sets()
    settings.escape.area_category_criteria = {"building": "EX-BUILDING", "platform": "EX-ELEVATED",
                                              "pipe_rack": "EX-ELEVATED"}
    settings.escape.default_criteria_id = "EX-OUTDOOR"
