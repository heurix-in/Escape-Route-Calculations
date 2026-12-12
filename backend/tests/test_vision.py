import math

import pytest
from shapely.geometry import Polygon

from evaq.demo import MPU, demo_model, draw_plant
from evaq.pdf import ingest
from evaq.pdf.reader import open_document
from evaq.pdf.writer import SheetWriter
from evaq.vision import green_routes, walkable


def page_of(data: bytes):
    return open_document(data)[0]


@pytest.fixture(scope="module")
def rev_a():
    return page_of(draw_plant("A"))


def _near(nodes, xy, tol=20):
    return any(math.dist((n["x"], n["y"]), xy) < tol for n in nodes)


def test_vector_arrow_detection(rev_a):
    r = green_routes.detect_vector(rev_a)
    assert r["stats"]["arrowheads"] >= 30
    assert 12 <= r["stats"]["edges"] <= 18
    assert r["stats"]["directed_edges"] >= r["stats"]["edges"] - 2
    termini = [(s["x"], s["y"]) for s in r["suggested_destinations"]]
    assert any(math.dist(t, (960, 400)) < 20 for t in termini)
    # legend arrow is not part of the route network
    assert any("legend" in x["reason"] for x in r["rejected"])
    assert not _near(r["nodes"], (1040, 80))


def test_raster_arrow_detection_matches_vector(rev_a):
    v = green_routes.detect_vector(rev_a)
    r = green_routes.detect_raster(rev_a, dpi=150)
    assert abs(r["stats"]["arrowheads"] - v["stats"]["arrowheads"]) <= 4
    assert 10 <= r["stats"]["edges"] <= 20
    # main escape corridor junctions recovered
    for xy in ((520, 400), (680, 400), (890, 400)):
        assert _near(r["nodes"], xy), xy
    # direction along main road is eastwards (towards muster point 1)
    pos = {n["id"]: (n["x"], n["y"]) for n in r["nodes"]}
    east = [e for e in r["edges"] if e["directed"] and abs(pos[e["a"]][1] - 400) < 10 and abs(pos[e["b"]][1] - 400) < 10]
    assert east and all(pos[e["b"]][0] > pos[e["a"]][0] for e in east)


def test_no_arrows_detected_on_unmarked_drawing():
    r = green_routes.detect(page_of(draw_plant("A", arrows=False)))
    assert r["stats"]["edges"] == 0


def test_walkable_generation_unmarked_drawing():
    m = demo_model("A")
    m.nodes, m.edges, m.zones = [], [], []
    r = walkable.generate(page_of(draw_plant("A", arrows=False)), m, MPU)
    assert len(r["edges"]) > 10
    assert all(e["needs_review"] for e in r["edges"])
    obst = [Polygon(z["points"]).area * MPU ** 2 for z in r["zones"] if z["kind"] == "obstacle"]
    assert len(obst) >= 4
    assert max(obst) < 2500  # no page-covering pseudo obstacles
    # locations / destinations on open ground get an anchor connection; the compressor-house
    # location lies inside a detected building outline and is left for engineering verification
    anchors = [n for n in r["nodes"] if n.get("role") == "anchor"]
    assert len(anchors) >= 5
    from evaq.vision.walkable import Point
    house = [Polygon(z["points"]) for z in r["zones"] if z["kind"] == "obstacle"]
    assert any(h.contains(Point(200, 180)) for h in house)


def test_ingest_scale_and_meta(tmp_path):
    f = tmp_path / "a.pdf"
    f.write_bytes(draw_plant("B"))
    info = ingest.ingest(str(f))
    assert info["meta"].revision_text == "B"
    assert info["meta"].drawing_number == "DEMO-PP-001"
    assert info["calibration"].status == "suggested"
    assert info["calibration"].scale_ratio == pytest.approx(500, rel=0.01)
    methods = {c["method"] for c in info["calibration_candidates"]}
    assert "dimension" in methods  # dimension annotations agree with the stated scale
    dim = next(c for c in info["calibration_candidates"] if c["method"] == "dimension")
    assert dim["ratio"] == pytest.approx(500, rel=0.02)


def _scanned_pdf(angle_deg=0.6) -> bytes:
    import cv2
    import numpy as np

    src = page_of(draw_plant("A"))
    img, z = ingest.render_page(src, 120)
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle_deg, 1.0)
    img = cv2.warpAffine(img, M, (w, h), borderValue=(255, 255, 255))
    rng = np.random.default_rng(1)
    img = np.clip(img.astype(int) + rng.normal(0, 6, img.shape), 0, 255).astype(np.uint8)
    ok, png = cv2.imencode(".png", img)
    doc = SheetWriter()
    pg = doc.new_page(src.width, src.height)
    pg.image(0, 0, src.width, src.height, png.tobytes())
    return doc.tobytes()


def test_scanned_drawing_ingest_preprocess_and_detect(tmp_path):
    f = tmp_path / "scan.pdf"
    f.write_bytes(_scanned_pdf())
    info = ingest.ingest(str(f))
    assert info["pages"][0].is_raster
    # no text layer: without OCR the engineer must calibrate by hand; with Tesseract installed the scale
    # statement can be read from the image, but it is only ever a suggestion until confirmed
    assert info["calibration"].status == ("suggested" if ingest.ocr_available() else "uncalibrated")
    page = open_document(str(f))[0]
    img, z = ingest.render_page(page, 120)
    out, meta = ingest.preprocess_scan(img)
    assert abs(meta["skew_deg"] - 0.6) < 0.3 or abs(meta["skew_deg"] + 0.6) < 0.3
    r = green_routes.detect(page)
    assert r["method"] == "raster"
    assert r["stats"]["arrowheads"] >= 20
    assert r["stats"]["edges"] >= 8


def test_walkable_generation_is_repeatable():
    """The suggested walkways must be the same on every run and every computer (medial-axis tie-breaks
    used to be random, so edge counts and anchors could change between runs)."""
    page = page_of(draw_plant("A", arrows=False))
    out = []
    for _ in range(3):
        m = demo_model("A")
        m.nodes, m.edges, m.zones = [], [], []
        r = walkable.generate(page, m, MPU)
        out.append(([(n["id"], n["x"], n["y"]) for n in r["nodes"]], [(e["a"], e["b"]) for e in r["edges"]]))
    assert out[0] == out[1] == out[2]
