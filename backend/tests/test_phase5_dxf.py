"""Phase 5 item 1: DXF import.

The test plan is the synthetic Plant B (tools/phase2/plotgen.py) written as a CAD-style DXF
by tools/phase5/dxfgen.py: metres, site coordinates (E 1000 / N 2400 offset, y up), layers,
block references, DIMENSION entities, hatches, TEXT/MTEXT/ATTRIB, an off layer. Its truth
is the Phase 2 truth moved to the page the DXF import draws. No real drawings are used.
"""
from __future__ import annotations

import importlib
import io
import json
import math
import os
import sys
from pathlib import Path

import ezdxf
import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from evaq.cad import dxf_import

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "phase2"))
sys.path.insert(0, str(ROOT / "tools" / "phase5"))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("data"))
    import evaq.main as main

    importlib.reload(main)
    return TestClient(main.app)


@pytest.fixture(scope="module")
def plans(tmp_path_factory):
    import dxfgen

    out = tmp_path_factory.mktemp("dxf")
    for v in ("routes", "layer-only", "unmarked"):
        dxfgen.write(out, v)
    return out


def _bytes(doc) -> bytes:
    s = io.StringIO()
    doc.write(s)
    return s.getvalue().encode("utf-8")


def _upload(client, data: bytes, name="plan.dxf"):
    pid = client.post("/api/projects", json=dict(name="dxf")).json()["id"]
    r = client.post(f"/api/projects/{pid}/drawings", files=dict(file=(name, data, "application/octet-stream")),
                    data=dict(revision_label="A"))
    return pid, r


# ---------------------------------------------------------------------------
# File type
# ---------------------------------------------------------------------------


def test_sniff_tells_dxf_dwg_and_pdf_apart():
    doc = ezdxf.new()
    assert dxf_import.sniff(_bytes(doc)) == "dxf"
    assert dxf_import.sniff(b"999\nmade by x\n  0\nSECTION\n  2\nHEADER\n") == "dxf"
    assert dxf_import.sniff(b"AC1032\x00\x00\x00binary") == "dwg"
    assert dxf_import.sniff(b"%PDF-1.7\n") == "pdf"
    assert dxf_import.sniff(b"hello") is None


def test_dwg_upload_is_refused_with_convert_to_dxf_advice(client):
    _, r = _upload(client, b"AC1027" + b"\x00" * 200, "plan.dwg")
    assert r.status_code == 400
    assert "Save the drawing as DXF" in r.json()["detail"]


def test_other_files_still_refused(client):
    _, r = _upload(client, b"not a drawing", "x.txt")
    assert r.status_code == 400 and "PDF or DXF" in r.json()["detail"]


# ---------------------------------------------------------------------------
# End to end: the same reading and drawing check flow as a PDF
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("variant,placement", [("routes", "truth"), ("routes", "suggested"), ("layer-only", "suggested"),
                                               ("unmarked", "truth"), ("unmarked", "suggested")])
def test_plant_b_dxf_reads_and_routes_every_start(client, plans, variant, placement):
    import measure

    r = measure.measure(str(plans / f"plant-b-{variant}.dxf"), str(plans / "plant-b-dxf-truth.json"), mode="auto",
                        placement=placement, client=client)
    assert r["scale"]["result"] == "suggested scale correct"
    assert r["starts_routed"] == "7/7"
    assert r["within_5pct"] == "7/7"
    assert r["mean_abs_error_pct"] <= 1.0
    assert r["route_coverage_pct"] >= 95
    assert r["provisional_results"] == 0
    if variant != "unmarked":
        assert r["interpretation"]["mode"] == "green_routes"
        assert r["spurious_length_pct"] <= 2


def test_dxf_upload_record(client, plans):
    data = (plans / "plant-b-routes.dxf").read_bytes()
    pid, r = _upload(client, data)
    assert r.status_code == 200, r.text
    d = r.json()["drawing"]
    assert d["source_format"] == "dxf"
    cal = d["calibration"]
    assert cal["status"] == "suggested" and cal["method"] == "cad_units" and cal["confidence"] == "high"
    ci = d["cad_import"]
    assert ci["units"] == "metres" and ci["metres_per_drawing_unit"] == 1.0
    assert cal["metres_per_unit"] == pytest.approx(ci["metres_per_page_unit"])
    names = {l["name"]: l for l in ci["layers"]}
    assert names["ESCAPE-ROUTE"]["escape_route_by_name"] and names["ESCAPE-ROUTE"]["entities"] > 0
    assert names["XREF-UNDERGROUND"]["off"] and ci["hidden_layer_entities"] == 1
    assert ci["block_references"] >= 20 and ci["entity_counts"].get("DIMENSION") == 4
    assert any("Confirm before use" in n for n in ci["notes"])
    # the original DXF is kept next to the drawn PDF
    import evaq.main as main

    assert Path(main.store.pdf_path(pid, d["id"])).with_name("source.dxf").read_bytes() == data
    # labels, attributes and dimension text are real text on the page
    pdf = fitz.open(main.store.pdf_path(pid, d["id"]))
    words = pdf[0].get_text()
    for s in ("UNIT-100 GAS COMPRESSION", "TANK FARM", "CCR / CONTROL BUILDING", "MP-1 MUSTER POINT", "220"):
        assert s in words, s


def test_off_layer_is_not_drawn(plans):
    pdf_bytes, info = dxf_import.dxf_to_pdf((plans / "plant-b-unmarked.dxf").read_bytes())
    page = fitz.open(stream=pdf_bytes)[0]
    # the off-layer line runs east-west at layout y = 190 m (N 2210); it is red and 0.7 mm wide
    for dr in page.get_drawings():
        c = dr.get("color") or (0, 0, 0)
        assert not (c[0] > 0.9 and c[1] < 0.2 and c[2] < 0.2), dr


def test_layer_name_makes_routes_green_and_says_so(plans):
    _, info = dxf_import.dxf_to_pdf((plans / "plant-b-layer-only.dxf").read_bytes())
    assert info["escape_layer_entities"] > 0
    assert any("layers named as escape routes" in n for n in info["notes"])
    _, info2 = dxf_import.dxf_to_pdf((plans / "plant-b-unmarked.dxf").read_bytes())
    assert info2["escape_layer_entities"] == 0


# ---------------------------------------------------------------------------
# Units, mapping and entity handling
# ---------------------------------------------------------------------------


def _line_doc(insunits: int, length: float):
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = insunits
    msp = doc.modelspace()
    msp.add_line((0, 0), (length, 0))
    msp.add_line((0, 0), (0, length / 2))
    return doc


@pytest.mark.parametrize("code,length,metres", [(6, 100.0, 100.0), (4, 100000.0, 100.0), (2, 328.084, 100.0)])
def test_units_give_true_metres(code, length, metres):
    pdf_bytes, info = dxf_import.dxf_to_pdf(_bytes(_line_doc(code, length)))
    page = fitz.open(stream=pdf_bytes)[0]
    # the longest drawn line, measured on the page and turned into metres with the suggested scale
    longest = 0.0
    for dr in page.get_drawings():
        for it in dr["items"]:
            if it[0] == "l":
                longest = max(longest, math.dist(it[1], it[2]))
    assert longest * info["metres_per_page_unit"] == pytest.approx(metres, rel=1e-3)
    cal = dxf_import.calibration_from_import(info)
    assert cal.status == "suggested" and cal.metres_per_unit == pytest.approx(info["metres_per_page_unit"])


def test_unitless_dxf_suggests_no_scale():
    _, info = dxf_import.dxf_to_pdf(_bytes(_line_doc(0, 100.0)))
    assert info["metres_per_page_unit"] is None
    assert dxf_import.calibration_from_import(info).status == "uncalibrated"
    assert any("does not say what its drawing units are" in n for n in info["notes"])


def test_page_mapping_round_trip():
    _, info = dxf_import.dxf_to_pdf(_bytes(_line_doc(6, 100.0)))
    for p in [(0, 0), (100, 0), (37.5, 12.25)]:
        q = dxf_import.drawing_to_page(info, *p)
        back = dxf_import.page_to_drawing(info, *q)
        assert back == pytest.approx(p, abs=1e-9)
    # y is up in the DXF and down on the page
    assert dxf_import.drawing_to_page(info, 0, 50)[1] < dxf_import.drawing_to_page(info, 0, 0)[1]


def test_byblock_colour_nested_blocks_mtext_and_rotated_text():
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = 6
    inner = doc.blocks.new("INNER")
    inner.add_line((0, 0), (10, 0), dxfattribs=dict(color=0))  # BYBLOCK
    outer = doc.blocks.new("OUTER")
    outer.add_blockref("INNER", (0, 0), dxfattribs=dict(color=0))  # BYBLOCK all the way down
    msp = doc.modelspace()
    doc.layers.add("ROUTE-EGRESS", color=7)
    msp.add_blockref("OUTER", (50, 50), dxfattribs=dict(color=1, rotation=90))  # red, turned 90 deg
    msp.add_mtext("UNIT-900\\PSEPARATION", dxfattribs=dict(char_height=2.0, insert=(0, 100)))
    msp.add_text("SUBSTATION SS-9", height=2.0, rotation=90).set_placement((120, 0))
    msp.add_line((0, 0), (150, 0), dxfattribs=dict(layer="ROUTE-EGRESS"))
    pdf_bytes, info = dxf_import.dxf_to_pdf(_bytes(doc))
    page = fitz.open(stream=pdf_bytes)[0]
    text = page.get_text()
    assert "UNIT-900" in text and "SEPARATION" in text and "SUBSTATION SS-9" in text
    reds = [d for d in page.get_drawings() if d.get("color") and d["color"][0] > 0.9 and d["color"][1] < 0.1]
    assert reds, "BYBLOCK line inside a red block reference should be red"
    # turned 90 deg: the 10 m inner line is vertical on the page
    (it,) = [i for d in reds for i in d["items"] if i[0] == "l"]
    assert abs(it[1].x - it[2].x) < 1e-6 and abs(it[1].y - it[2].y) * info["metres_per_page_unit"] == pytest.approx(10, rel=1e-3)
    # rotated text runs up the page
    spans = [s for b in page.get_text("dict")["blocks"] for l in b.get("lines", []) for s in l["spans"]
             if "SS-9" in s["text"]]
    assert spans
    assert info["escape_layer_entities"] == 1  # layer name contains EGRESS


def test_stray_entity_far_away_is_reported_not_framed():
    doc = _line_doc(6, 100.0)
    msp = doc.modelspace()
    for k in range(400):
        msp.add_line((k % 20 * 5, k // 20 * 2.5), (k % 20 * 5 + 2, k // 20 * 2.5))
    msp.add_point((1e6, 1e6))
    msp.add_line((1e6, 1e6), (1e6 + 1, 1e6))
    _, info = dxf_import.dxf_to_pdf(_bytes(doc))
    assert info["stray_entities_outside_page"]
    assert info["extents"][2] < 1000
    assert any("far outside" in n for n in info["notes"])


def test_empty_dxf_gives_clear_error(client):
    _, r = _upload(client, _bytes(ezdxf.new()))
    assert r.status_code == 400 and "nothing to draw" in r.json()["detail"]
