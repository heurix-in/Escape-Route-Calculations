"""Phase 2 regression tests: reading plot plans and the drawing check.

All drawings here are synthetic (made by ``tools/phase2/plotgen.py`` or drawn in
the test). No real company drawings are used. The plant B truth uses the same
"straight access leg to the nearest route" rule as the reader, so the distance
checks show the reader rebuilds the drawn network; they are not an independent
validation of evacuation distances.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from evaq.engine.network import build_network
from evaq.engine.routing import calculate
from evaq.models import Calibration, Destination, Drawing, DrawingModel, Edge, Location, Node, Settings, Zone
from evaq.vision import green_routes, plotplan
from evaq import verification

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "phase2"
sys.path.insert(0, str(TOOLS))
CAL1 = Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")
GREEN = (0.10, 0.55, 0.20)


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("data"))
    import evaq.main as main

    importlib.reload(main)
    return TestClient(main.app)


@pytest.fixture(scope="module")
def plant_b(tmp_path_factory):
    import plotgen

    out = tmp_path_factory.mktemp("plans")
    L = plotgen.plant_b()
    plotgen.draw(L, routes=True).save(out / "b-vector.pdf")
    plotgen.draw(L, routes=False).save(out / "b-unmarked.pdf")
    (out / "truth.json").write_text(json.dumps(plotgen.truth(L)))
    return out


def _measure(client, pdf, truth, placement):
    import measure

    return measure.measure(str(pdf), str(truth), mode="auto", placement=placement, client=client)


def _drawing(model_version=1, **kw) -> Drawing:
    return Drawing(id="d", project_id="p", filename="x.pdf", uploaded_at="2026-12-12T00:00:00Z", calibration=CAL1,
                   model_version=model_version, **kw)


# ---------------------------------------------------------------------------
# 1. Reading routes and roads (end to end through the API)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["b-vector", "b-unmarked"])
def test_plant_b_read_check_and_route_all_starts(client, plant_b, variant):
    """Upload, confirm scale, read drawing, accept, sign off: all 7 starts route within 5 % of the drawn network."""
    r = _measure(client, plant_b / f"{variant}.pdf", plant_b / "truth.json", "truth")
    assert r["starts_routed"] == "7/7"
    assert r["within_5pct"] == "7/7"
    assert r["route_coverage_pct"] >= 95
    assert r["provisional_results"] == 0          # checked drawing -> not provisional
    assert r["drawing_check"]["issue_counts"]["blocker"] == 0
    if variant == "b-unmarked":
        assert r["interpretation"]["mode"] == "roads"
        assert 15 <= r["segments"] <= 60          # a small network, not hundreds of skeleton pieces
    else:
        assert r["interpretation"]["mode"] == "green_routes"


def test_plant_b_suggested_points_cover_every_start(client, plant_b):
    """With suggested start and muster points accepted in one bulk action, no point is placed by hand."""
    r = _measure(client, plant_b / "b-vector.pdf", plant_b / "truth.json", "suggested")
    assert r["starts_routed"] == "7/7" and r["within_5pct"] == "7/7"
    assert not any(s.startswith("place ") for s in r["steps"])
    assert r["manual_steps"] <= 5


# ---------------------------------------------------------------------------
# 2. Suggestions are proposals only
# ---------------------------------------------------------------------------


def _new_read(client, pdf: Path, ratio=None):
    pid = client.post("/api/projects", json=dict(name="t")).json()["id"]
    with open(pdf, "rb") as fh:
        d = client.post(f"/api/projects/{pid}/drawings", files=dict(file=(pdf.name, fh, "application/pdf")),
                        data=dict(revision_label="A")).json()["drawing"]
    did = d["id"]
    body = dict(method="scale_ratio", ratio=ratio) if ratio else dict(method="confirm_suggested")
    assert client.post(f"/api/projects/{pid}/drawings/{did}/calibration", json=body).status_code == 200
    r = client.post(f"/api/projects/{pid}/drawings/{did}/interpret/auto", json=dict(apply=True))
    assert r.status_code == 200, r.text
    return pid, did, r.json()


def test_suggested_points_are_proposed_and_not_used_until_accepted(client, plant_b):
    T = json.loads((plant_b / "truth.json").read_text())
    pid, did, res = _new_read(client, plant_b / "b-vector.pdf", T["scale_ratio"])
    m = client.get(f"/api/projects/{pid}/drawings/{did}/model").json()["model"]
    assert m["locations"] and m["destinations"]
    assert all(x["status"] == "proposed" and x["source"] == "drawing" and x["reason"] for x in m["locations"] + m["destinations"])
    assert all(e["status"] == "proposed" for e in m["edges"])
    s = client.get(f"/api/projects/{pid}/settings").json()
    s["include_proposed"] = True
    run = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json=dict(settings=s, save=False)).json()
    assert run["summary"]["total_locations"] == 0   # nothing suggested is calculated before it is accepted


# ---------------------------------------------------------------------------
# 3. Drawing check gating: provisional until signed off, approval blocked
# ---------------------------------------------------------------------------


def test_results_provisional_until_checked_and_again_after_any_change(client, plant_b):
    T = json.loads((plant_b / "truth.json").read_text())
    pid, did, _ = _new_read(client, plant_b / "b-vector.pdf", T["scale_ratio"])
    base = f"/api/projects/{pid}/drawings/{did}"
    r = client.post(f"{base}/verification/bulk", json=dict(action="accept")).json()
    assert r["changed"]["total"] > 0
    run = client.post(f"{base}/calculate", json=dict(save=False)).json()
    assert run["drawing_check"]["status"] == "not_checked"
    assert run["results"] and all("drawing_not_checked" in x["flags"] and "provisional" in x["flags"] for x in run["results"])
    assert run["warnings"][0].startswith("PROVISIONAL")
    assert client.post(f"{base}/approve").status_code == 409
    v = client.get(f"{base}/verification").json()
    assert v["can_verify"]
    if v["needs_acknowledgement"]:
        assert client.post(f"{base}/verification/verify", json=dict(note="")).status_code == 409
    ok = client.post(f"{base}/verification/verify", json=dict(note="checked against sheet", acknowledge_review_items=True))
    assert ok.status_code == 200, ok.text
    run = client.post(f"{base}/calculate", json=dict(save=False)).json()
    assert run["drawing_check"]["status"] == "checked"
    assert not any("drawing_not_checked" in x["flags"] for x in run["results"])
    assert client.post(f"{base}/approve").status_code == 200
    # any later save of the model makes results provisional again
    mm = client.get(f"{base}/model").json()
    client.put(f"{base}/model", json=dict(model=mm["model"], version=mm["version"]))
    run = client.post(f"{base}/calculate", json=dict(save=False)).json()
    assert run["drawing_check"]["status"] == "not_checked"


def test_verify_refused_while_items_undecided(client, plant_b):
    T = json.loads((plant_b / "truth.json").read_text())
    pid, did, _ = _new_read(client, plant_b / "b-unmarked.pdf", T["scale_ratio"])
    base = f"/api/projects/{pid}/drawings/{did}"
    v = client.get(f"{base}/verification").json()
    assert not v["can_verify"] and any(i["kind"] == "undecided" for i in v["issues"])
    r = client.post(f"{base}/verification/verify", json=dict(note="x", acknowledge_review_items=True))
    assert r.status_code == 409


def test_hand_drawn_model_needs_no_drawing_check():
    m = DrawingModel(nodes=[Node(id="a", x=0, y=0, status="confirmed"), Node(id="b", x=60, y=0, status="confirmed")],
                     edges=[Edge(id="e", a="a", b="b", status="confirmed")],
                     locations=[Location(id="L", name="L", x=0, y=0)], destinations=[Destination(id="D", name="D", x=60, y=0)])
    g = verification.gate(_drawing(), m)
    assert g["status"] == "not_required"
    run = calculate(m, CAL1, Settings())
    verification.apply_gate_to_run(run, g)
    assert "drawing_not_checked" not in run["results"][0]["flags"]


# ---------------------------------------------------------------------------
# 4. Bulk review by confidence and by area
# ---------------------------------------------------------------------------


def _bulk_model():
    nodes = [Node(id=f"n{i}", x=i * 10.0, y=0, source="detected_road") for i in range(5)]
    confs = [0.9, 0.8, 0.6, 0.3]
    edges = [Edge(id=f"e{i}", a=f"n{i}", b=f"n{i + 1}", source="detected_road", confidence=c) for i, c in enumerate(confs)]
    locs = [Location(id="L1", name="s", x=5, y=0, status="proposed", source="drawing", confidence=0.8)]
    return DrawingModel(nodes=nodes, edges=edges, locations=locs)


def test_bulk_accept_by_confidence():
    m = _bulk_model()
    ch = verification.bulk(m, "accept", min_confidence=0.75)
    assert sorted(ch["edges"]) == ["e0", "e1"] and ch["locations"] == ["L1"]
    st = {e.id: e.status for e in m.edges}
    assert st == {"e0": "confirmed", "e1": "confirmed", "e2": "proposed", "e3": "proposed"}
    assert {n.id for n in m.nodes if n.status == "confirmed"} == {"n0", "n1", "n2"}
    ch = verification.bulk(m, "reject", max_confidence=0.5)
    assert ch["edges"] == ["e3"]


def test_bulk_by_area_only_touches_items_inside():
    m = _bulk_model()
    ch = verification.bulk(m, "reject", kinds=["edges"], rect=[15, -5, 45, 5])
    assert sorted(ch["edges"]) == ["e2", "e3"]        # both ends inside the area
    assert m.locations[0].status == "proposed"


# ---------------------------------------------------------------------------
# 5. What the check reports
# ---------------------------------------------------------------------------


def test_check_reports_gap_overlap_disconnected_crossing_and_obstacle():
    N = lambda i, x, y: Node(id=i, x=x, y=y, status="confirmed")  # noqa: E731
    nodes = [N("n1", 0, 0), N("n2", 100, 0), N("n3", 200, 0),
             N("n4", 50, 5), N("n5", 50, 40),            # stub 5 m from the main line, not joined
             N("n6", 120, 0.5), N("n7", 180, 0.5),       # duplicate on top of the main line
             N("n8", 150, -30), N("n9", 150, 30)]        # crosses the main line without a junction
    E = lambda i, a, b: Edge(id=i, a=a, b=b, status="confirmed")  # noqa: E731
    edges = [E("m1", "n1", "n2"), E("m2", "n2", "n3"), E("g", "n4", "n5"), E("o", "n6", "n7"), E("x", "n8", "n9")]
    zones = [Zone(id="z", kind="obstacle", points=[[145, 15], [155, 15], [155, 25], [145, 25]])]
    m = DrawingModel(nodes=nodes, edges=edges, zones=zones, locations=[Location(id="L", name="L", x=0, y=0)],
                     destinations=[Destination(id="D", name="D", x=200, y=0)])
    v = verification.check(m, _drawing(), Settings())
    kinds = {i["kind"] for i in v["issues"]}
    assert {"possible_gap", "overlap", "disconnected", "crossing_no_junction", "through_obstacle"} <= kinds
    gap = next(i for i in v["issues"] if i["kind"] == "possible_gap" and "n4" in i["element_ids"])
    assert "5.0 m" in gap["message"]
    assert v["can_verify"]                              # nothing proposed, so nothing blocks sign-off
    assert v["needs_acknowledgement"]


def test_separate_network_with_own_muster_is_information_only():
    nodes = [Node(id=f"n{i}", x=x, y=0, status="confirmed") for i, x in enumerate([0, 50, 500, 550])]
    edges = [Edge(id="a", a="n0", b="n1", status="confirmed"), Edge(id="b", a="n2", b="n3", status="confirmed")]
    m = DrawingModel(nodes=nodes, edges=edges, locations=[Location(id="L", name="L", x=0, y=0)],
                     destinations=[Destination(id="D1", name="D1", x=50, y=0), Destination(id="D2", name="D2", x=550, y=0)])
    v = verification.check(m, _drawing(), Settings())
    assert any(i["kind"] == "separate_network" and i["severity"] == "info" for i in v["issues"])
    assert not any(i["kind"] == "disconnected" for i in v["issues"])


def test_scale_check_flags_disagreeing_sources():
    cands = [dict(method="pdf_annotation", label="SCALE 1:1000 (A1)", metres_per_unit=0.35278),
             dict(method="dimension", label="dimension 100 m", metres_per_unit=0.3175)]
    sc = plotplan.scale_check(cands, [], confirmed_mpu=0.35278)
    assert sc["status"] == "disagree" and sc["issues"]
    sc = plotplan.scale_check(cands[:1] + [dict(cands[1], metres_per_unit=0.3530)], [], confirmed_mpu=0.35278)
    assert sc["status"] == "agree"
    assert plotplan.scale_check(cands[:1], [], None)["status"] == "single_source"


# ---------------------------------------------------------------------------
# 6. Reader details
# ---------------------------------------------------------------------------


def test_arrow_shaft_drawn_over_route_is_not_a_dead_end():
    nodes = [dict(id="a", x=0, y=0), dict(id="b", x=100, y=0), dict(id="c", x=80, y=0), dict(id="d", x=100, y=50)]
    edges = [dict(id="r", a="a", b="b"), dict(id="s", a="c", b="b"), dict(id="t", a="b", b="d")]
    n2, e2 = plotplan.drop_covered_stubs(nodes, edges, mpu=1.0)
    assert {e["id"] for e in e2} == {"r", "t"} and {n["id"] for n in n2} == {"a", "b", "d"}


def test_muster_symbol_cross_is_not_read_as_route():
    doc = fitz.open()
    pg = doc.new_page(width=600, height=400)
    sh = pg.new_shape()
    sh.draw_line(fitz.Point(50, 200), fitz.Point(450, 200)); sh.finish(color=GREEN, width=3)
    c = fitz.Point(470, 200)
    sh.draw_rect(fitz.Rect(c.x - 12, c.y - 12, c.x + 12, c.y + 12)); sh.finish(color=GREEN, width=2)
    sh.draw_line(fitz.Point(c.x - 12, c.y - 12), fitz.Point(c.x + 12, c.y + 12))
    sh.draw_line(fitz.Point(c.x - 12, c.y + 12), fitz.Point(c.x + 12, c.y - 12)); sh.finish(color=GREEN, width=1.2)
    sh.commit()
    g = green_routes.detect_vector(doc[0])
    pos = {n["id"]: (n["x"], n["y"]) for n in g["nodes"]}
    for e in g["edges"]:
        (x0, y0), (x1, y1) = pos[e["a"]], pos[e["b"]]
        assert abs(y1 - y0) < 1.0, "no diagonal pieces from the symbol's cross"
        assert not (x0 > 455 and x1 > 455), "nothing inside the symbol"


def test_roads_read_from_parallel_kerb_lines():
    doc = fitz.open()
    pg = doc.new_page(width=800, height=500)
    sh = pg.new_shape()
    for y in (200, 230):                     # two kerb lines 30 pt apart = 10.6 m at 1:1000 on A1-equivalent mpu
        sh.draw_line(fitz.Point(50, y), fitz.Point(750, y))
    sh.finish(color=(0.3, 0.3, 0.3), width=0.6)
    sh.commit()
    mpu = 0.35278
    vec = plotplan.read_vector(doc[0])
    roads = plotplan.find_roads(vec["segs"], mpu, [])
    assert len(roads) == 1
    assert roads[0]["width_m"] == pytest.approx(30 * mpu, rel=0.05)


def test_access_leg_steps_out_of_building_wall_and_goes_around():
    """A start point on the far wall of a building joins the road without a leg through the building."""
    nodes = [Node(id="a", x=-20, y=-30, status="confirmed"), Node(id="b", x=80, y=-30, status="confirmed")]
    edges = [Edge(id="road", a="a", b="b", status="confirmed")]
    bldg = Zone(id="B", kind="obstacle", points=[[0, 0], [40, 0], [40, 30], [0, 30]], label="BUILDING")
    m = DrawingModel(nodes=nodes, edges=edges, zones=[bldg], locations=[Location(id="L", name="L", x=20, y=30)],
                     destinations=[Destination(id="D", name="D", x=80, y=-30)])
    res = plotplan.connect_points(m, 1.0, token="t")
    assert res["legs"] >= 1
    s = Settings(include_proposed=True)
    net = build_network(m, 1.0, s)
    assert not [e for e in net.excluded_edges if e.startswith("t")], net.excluded_edges
    run = calculate(m, CAL1, s)
    r = run["results"][0]
    assert r["total_time_s"] is not None
    assert r["distance_m"] > 30 + 20 + 60      # around the building, not straight through it


def test_start_exactly_at_segment_end_routes_without_error():
    """Regression: split positions are clamped, so a point at a segment end no longer gives a negative piece."""
    nodes = [Node(id="a", x=0, y=0, status="confirmed"), Node(id="b", x=0.1 + 1e-15, y=0, status="confirmed"),
             Node(id="c", x=60, y=0, status="confirmed")]
    edges = [Edge(id="e1", a="a", b="b", status="confirmed"), Edge(id="e2", a="b", b="c", status="confirmed")]
    m = DrawingModel(nodes=nodes, edges=edges, locations=[Location(id="L", name="L", x=0.1, y=0)],
                     destinations=[Destination(id="D", name="D", x=60, y=0)])
    r = calculate(m, CAL1, Settings())["results"][0]
    assert r["distance_m"] == pytest.approx(59.9, abs=0.05)
