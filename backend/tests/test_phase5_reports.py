"""Phase 5 – professional report and document control: branding, report revisions pinned to their records,
prepared -> checked -> approved, registers, calculation sheets, scenario matrix, action register, and the
Word / PDF / Excel / plot plan exports."""
import io
import json
import zipfile
from pathlib import Path

import pytest

TPL = Path(__file__).resolve().parents[2] / "docs" / "phase4" / "hazard-import-templates"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import importlib
    import os

    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("p5rep"))
    import evaq.main as main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    c = TestClient(main.app)
    c.main = main
    return c


@pytest.fixture(scope="module")
def demo(client):
    d = client.post("/api/demo").json()
    pid, did = d["project"]["id"], d["drawings"]["A"]
    run = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={"label": "A"}).json()
    base = f"/api/projects/{pid}/drawings/{did}"
    loc = max(run["results"], key=lambda r: r.get("total_time_s") or 0)
    mid = loc["path_coords"][len(loc["path_coords"]) // 2]
    sc = client.post(f"{base}/scenarios", json={
        "name": "Jet fire", "time_dependent": False,
        "limits": [{"hazard_type": "thermal_radiation", "value": 12.5, "unit": "kW/m2"}],
        "mapping": {"units": "m", "origin_page": mid, "ref_file": [1045, 2000], "y_up": True}}).json()
    client.post(f"{base}/scenarios/{sc['id']}/import",
                files={"file": ("h.csv", (TPL / "hazard_contours.csv").read_bytes(), "text/csv")})
    srun = client.post(f"{base}/scenarios/{sc['id']}/assess", json={"label": "JF"}).json()
    unc = client.post(f"{base}/uncertainty", json={
        "scenario_id": sc["id"], "include_sensitivity": True,
        "settings": {"uncertainty": {"iterations": 30, "clearance_iterations": 3}}}).json()
    return dict(pid=pid, did=did, run=run, scenario=sc, srun=srun, unc=unc, base=base)


def _docx_text(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text for c in row.cells))
    for s in doc.sections:
        parts += [p.text for p in s.header.paragraphs] + [p.text for p in s.footer.paragraphs]
    return "\n".join(parts)


def _png(w=120, h=40):
    import cv2
    import numpy as np

    ok, buf = cv2.imencode(".png", np.full((h, w, 3), (30, 90, 200), np.uint8))
    return buf.tobytes()


def test_document_settings_and_logo(client, demo):
    pid = demo["pid"]
    dc = client.get(f"/api/projects/{pid}/document").json()
    assert dc["revisions"] == [] and dc["branding"]["primary_color"] == "#101C32"
    r = client.put(f"/api/projects/{pid}/document", json={"primary_color": "red"})
    assert r.status_code == 422
    r = client.put(f"/api/projects/{pid}/document", json={"actions": [{"id": "X", "description": "a"},
                                                                      {"id": "X", "description": "b"}]})
    assert r.status_code == 422
    r = client.put(f"/api/projects/{pid}/document", json={
        "document_number": "HX-EVQ-CAL-001", "document_title": "Escape and Evacuation Study",
        "company_name": "Heurix Test Co", "primary_color": "#123456", "accent_color": "#0A7A70",
        "references": [{"id": "R01", "title": "Basis of design", "document_number": "BOD-001", "revision": "2"}],
        "assumptions": ["All personnel are trained and familiar with the plant."]})
    assert r.status_code == 200, r.text
    assert r.json()["document_number"] == "HX-EVQ-CAL-001" and r.json()["branding"]["company_name"] == "Heurix Test Co"
    # a partial update keeps the other fields
    r = client.put(f"/api/projects/{pid}/document", json={"footer_text": "Internal"}).json()
    assert r["document_number"] == "HX-EVQ-CAL-001" and r["branding"]["accent_color"] == "#0A7A70"
    bad = client.post(f"/api/projects/{pid}/document/logo", files={"file": ("l.txt", b"not an image", "text/plain")})
    assert bad.status_code == 400
    ok = client.post(f"/api/projects/{pid}/document/logo", files={"file": ("logo.png", _png(), "image/png")})
    assert ok.status_code == 200 and ok.json()["branding"]["logo_file"] == "logo.png"
    assert client.get(f"/api/projects/{pid}/document/logo").content[:4] == b"\x89PNG"


def test_unissued_report_is_marked_draft(client, demo):
    pid = demo["pid"]
    q = dict(run_id=demo["run"]["id"])
    docx = client.get(f"/api/projects/{pid}/reports/docx", params=q)
    assert docx.status_code == 200, docx.text
    t = _docx_text(docx.content)
    assert "DRAFT – NOT ISSUED" in t and "not an approved issue" in t
    pdf = client.get(f"/api/projects/{pid}/reports/pdf", params=q)
    from evaq.pdf.reader import open_document

    txt = "".join(p.get_text() for p in open_document(pdf.content))
    assert "NOT AN APPROVED ISSUE" in txt and "Document control" in txt


def test_revision_workflow_order_and_people(client, demo):
    pid = demo["pid"]
    url = f"/api/projects/{pid}/document/revisions"
    r = client.post(url, json={"revision": "A", "purpose": "Issued for review", "run_id": demo["run"]["id"]})
    assert r.status_code == 200, r.text
    rr = r.json()
    assert rr["status"] == "draft" and rr["run_id"] == demo["run"]["id"]
    assert rr["scenario_run_ids"] == [demo["srun"]["id"]] and rr["uncertainty_run_id"] == demo["unc"]["id"]
    assert len(rr["snapshot_hash"]) == 64
    assert client.post(url, json={"revision": "B"}).status_code == 409  # A still in review
    assert client.post(url, json={"revision": "A"}).status_code == 409  # duplicate label
    sign = f"{url}/A/sign"
    assert client.post(sign, json={"step": "check", "name": "Bob"}).status_code == 409  # not prepared yet
    assert client.post(sign, json={"step": "prepare", "name": ""}).status_code == 422
    assert client.post(sign, json={"step": "prepare", "name": "Ann Lee"}).json()["status"] == "prepared"
    r = client.post(sign, json={"step": "check", "name": "ann lee"})
    assert r.status_code == 409 and "different person" in r.text
    assert client.post(sign, json={"step": "approve", "name": "Cat"}).status_code == 409  # not checked yet
    # the checker returns it for correction: back to draft, the signatures are cleared, the comment is kept
    r = client.post(sign, json={"step": "return", "name": "Bob", "comment": "Add the BOD reference"}).json()
    assert r["status"] == "draft" and r["prepared"] is None and r["returned"][0]["comment"] == "Add the BOD reference"
    for step, name in (("prepare", "Ann Lee"), ("check", "Bob"), ("approve", "Ann Lee")):
        r = client.post(sign, json={"step": step, "name": name})
    assert r.status_code == 409  # approver = preparer
    r = client.post(sign, json={"step": "approve", "name": "Cat"}).json()
    assert r["status"] == "approved" and r["approved"]["name"] == "Cat"
    assert client.post(sign, json={"step": "return", "name": "Bob"}).status_code == 409  # approved is frozen
    acts = [a["action"] for a in client.get(f"/api/projects/{pid}/audit").json()]
    assert {"document.revision", "document.prepare", "document.check", "document.approve", "document.return"} <= set(acts)


def test_issued_report_contents(client, demo):
    pid = demo["pid"]
    r = client.get(f"/api/projects/{pid}/reports/docx", params=dict(revision="A"))
    assert r.status_code == 200, r.text
    assert 'filename="HX-EVQ-CAL-001_RevA.docx"' in r.headers["content-disposition"]
    t = _docx_text(r.content)
    for s in ("Escape and Evacuation Study", "Heurix Test Co", "HX-EVQ-CAL-001", "APPROVED", "Ann Lee", "Bob", "Cat",
              "Calculation Input Register", "Assumptions and References", "Scenario Comparison Matrix", "Sensitivity",
              "Action Register", "Annotated Plot Plan", "Appendix A – Route Calculation Sheets",
              "Appendix B – Snapshot Reference", "BOD-001", "All personnel are trained", "Jet fire",
              "EVAQ default – confirm in the basis of design", "Internal"):
        assert s in t, s
    for res in demo["run"]["results"]:
        assert f"Calculation sheet {res['location_id']}" in t
        if res.get("total_time_s") is not None:
            assert f"= {res['total_time_s']:.1f} s" in t
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert sum(n.startswith("word/media/") for n in z.namelist()) >= 2  # logo + plot plan
    assert "PAGE" in z.read("word/footer1.xml").decode()
    rr = client.get(f"/api/projects/{pid}/document").json()["revisions"][0]
    assert rr["snapshot_hash"] in t
    # PDF and Excel carry the same document control
    from openpyxl import load_workbook

    from evaq.pdf.reader import open_document

    pdf = client.get(f"/api/projects/{pid}/reports/pdf", params=dict(revision="A"))
    assert pdf.status_code == 200
    txt = "".join(p.get_text() for p in open_document(pdf.content))
    for s in ("HX-EVQ-CAL-001 Rev A", "APPROVED", "Calculation Input Register", "Assumptions and References Register",
              "Scenario Comparison Matrix", "Annotated Plot Plan", "Action Register", rr["snapshot_hash"]):
        assert s in txt, s
    assert "NOT AN APPROVED ISSUE" not in txt
    xl = client.get(f"/api/projects/{pid}/reports/xlsx", params=dict(revision="A"))
    wb = load_workbook(io.BytesIO(xl.content))
    assert {"Document Control", "Revision History", "Input Register", "Assumptions Register", "References",
            "Calculation Sheets", "Scenario Matrix", "Action Register"} <= set(wb.sheetnames)
    assert wb["Input Register"]["A1"].fill.fgColor.rgb.endswith("0A7A70")  # branded header
    vals = {r_[0]: r_[1] for r_ in wb["Document Control"].iter_rows(min_row=2, values_only=True)}
    assert vals["Status"] == "APPROVED" and vals["Snapshot (SHA-256)"] == rr["snapshot_hash"]


def test_calculation_sheets_add_up(client, demo):
    from evaq.reports import content as C

    ctx = client.main._doc_ctx(demo["pid"], revision="A")
    for sh in C.route_sheets(ctx):
        res = next(r for r in ctx["run"]["results"] if r["location_id"] == sh["id"])
        if res.get("total_time_s") is None:
            continue
        segs = [r for r in sh["rows"][1:-1] if r[2] != "allowance"]
        assert sum(r[3] for r in segs) == pytest.approx(res["distance_m"], abs=0.05 * max(1, len(segs)))
        assert sum(r[6] for r in segs) == pytest.approx(res["walk_time_s"], abs=0.05 * max(1, len(segs)))


def test_scenario_matrix_and_input_register(client, demo):
    from evaq.reports import content as C

    ctx = client.main._doc_ctx(demo["pid"], revision="A")
    mx = C.scenario_matrix(ctx)
    assert mx[0][:4] == ["Location", "Persons", "Normal (s)", "P90 (s)"] and "Jet fire (s)" in mx[0]
    col = mx[0].index("Jet fire margin (s)")
    for row in mx[1:]:
        lid = row[0].split()[0]
        x = next(r for r in demo["srun"]["locations"] if r["location_id"] == lid)
        if x.get("margin_s") is not None:
            assert row[col] == pytest.approx(round(x["margin_s"], 1))
    reg = C.input_register(ctx)
    names = [r[1] for r in reg]
    assert any(n.startswith("Walking speed – Normal walking") for n in names)
    assert any("Jet fire" in n and "limit" in n for n in names)
    assert all(r[3] for r in reg[1:])
    assert len({r[0] for r in reg[1:]}) == len(reg) - 1  # unique input IDs


def test_input_register_marks_project_inputs(client, demo):
    pid, did = demo["pid"], demo["did"]
    s = client.get(f"/api/projects/{pid}/settings").json()
    s["delays"]["door_opening_s"] = 3.0
    s["speed_profiles"]["normal"]["horizontal"] = 1.0
    assert client.put(f"/api/projects/{pid}/settings", json=s).status_code == 200
    run2 = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={"label": "B"}).json()
    from evaq.reports import content as C

    ctx = client.main._doc_ctx(pid, run_id=run2["id"])
    reg = {r[1]: r for r in C.input_register(ctx)}
    assert reg["delays.door_opening_s"][2] == "3.0" and reg["delays.door_opening_s"][3] == "project input"
    assert reg["delays.reaction_s"][3].startswith("EVAQ default")
    assert reg["Walking speed – Normal walking"][3] == "project input"
    demo["run2"] = run2


def test_issued_revision_stays_pinned(client, demo):
    """A new calculation, a new scenario assessment and a new revision B do not change what revision A shows."""
    pid, base = demo["pid"], demo["base"]
    before = _docx_text(client.get(f"/api/projects/{pid}/reports/docx", params=dict(revision="A")).content)
    client.post(f"{base}/scenarios/{demo['scenario']['id']}/assess", json={"label": "JF2"})
    after = _docx_text(client.get(f"/api/projects/{pid}/reports/docx", params=dict(revision="A")).content)
    strip = lambda t: "\n".join(l for l in t.splitlines() if not l.startswith("Generated"))  # noqa: E731
    assert strip(before) == strip(after)
    assert demo["run"]["id"] in after and demo["run2"]["id"] not in after
    r = client.post(f"/api/projects/{pid}/document/revisions", json={"revision": "B", "run_id": demo["run2"]["id"],
                                                                      "purpose": "Issued for construction"})
    assert r.status_code == 200, r.text
    for step, name in (("prepare", "Ann Lee"), ("check", "Bob"), ("approve", "Cat")):
        client.post(f"/api/projects/{pid}/document/revisions/B/sign", json={"step": step, "name": name})
    revs = {r_["revision"]: r_["status"] for r_ in client.get(f"/api/projects/{pid}/document").json()["revisions"]}
    assert revs == {"A": "superseded", "B": "approved"}
    t = _docx_text(client.get(f"/api/projects/{pid}/reports/docx", params=dict(revision="A")).content)
    assert "SUPERSEDED" in t and "Issued for construction" in t  # revision history lists B
    assert client.get(f"/api/projects/{pid}/reports/docx", params=dict(revision="Z")).status_code == 404


def test_altered_record_blocks_the_revision(client, demo):
    pid = demo["pid"]
    main = client.main
    key = main.store._key(main.store._p(pid) / "runs" / f"{demo['unc']['id']}.json")  # file or database record
    original = main.store.records.read(key)
    data = json.loads(json.dumps(original))
    data["clearance"]["p90"] = 1.0
    main.store.records.write(key, data)
    try:
        r = client.get(f"/api/projects/{pid}/reports/pdf", params=dict(revision="A"))
        assert r.status_code == 409
    finally:
        main.store.records.write(key, original)
    assert client.get(f"/api/projects/{pid}/reports/pdf", params=dict(revision="A")).status_code == 200


def test_action_register_answers_findings(client, demo):
    from evaq.reports import content as C

    pid = demo["pid"]
    ctx = client.main._doc_ctx(pid, revision="A")
    fs = C.findings(ctx)
    assert fs and len({f["key"] for f in fs}) == len(fs)
    key = fs[0]["key"]
    client.put(f"/api/projects/{pid}/document", json={"actions": [
        {"id": "AC-01", "description": "Provide a second exit", "owner": "Layout team", "due": "2027-01-31",
         "finding": key}]})
    ctx = client.main._doc_ctx(pid, revision="A")
    reg = C.action_register(ctx)
    assert reg[1][0] == "AC-01" and reg[1][5] == key
    assert key not in [r[5] for r in reg[2:]]  # the answered finding is not listed again
    assert len(reg) - 1 == len(fs)  # one action + the other findings
    got = client.get(f"/api/projects/{pid}/document/findings", params=dict(revision="A")).json()
    assert [f["key"] for f in got] == [f["key"] for f in fs]


def test_plot_plan_export(client, demo):
    pid = demo["pid"]
    assert client.get(f"/api/projects/{pid}/reports/plan.png", params=dict(revision="A", dpi=1000)).status_code == 422
    import cv2
    import numpy as np

    lo = client.get(f"/api/projects/{pid}/reports/plan.png", params=dict(revision="A", dpi=100))
    hi = client.get(f"/api/projects/{pid}/reports/plan.png", params=dict(revision="A", dpi=300))
    a = cv2.imdecode(np.frombuffer(lo.content, np.uint8), cv2.IMREAD_COLOR)
    b = cv2.imdecode(np.frombuffer(hi.content, np.uint8), cv2.IMREAD_COLOR)
    assert b.shape[1] == pytest.approx(3 * a.shape[1], rel=0.02)
    assert b.shape[1] >= 4000
