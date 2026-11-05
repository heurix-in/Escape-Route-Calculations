import io

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os

    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("data"))
    import importlib

    import evaq.main as main

    importlib.reload(main)
    return TestClient(main.app)


def test_full_workflow(client):
    from evaq.demo import draw_plant

    assert client.get("/api/health").json()["status"] == "ok"
    p = client.post("/api/projects", json={"name": "Test Plant", "facility": "Unit 1"}).json()
    pid = p["id"]
    up = client.post(f"/api/projects/{pid}/drawings", files={"file": ("rev_a.pdf", draw_plant("A"), "application/pdf")},
                     data={"revision_label": "A"})
    assert up.status_code == 200, up.text
    d = up.json()["drawing"]
    did = d["id"]
    # scale detected from title block but not confirmed
    assert d["calibration"]["status"] == "suggested"
    assert d["calibration"]["scale_ratio"] == pytest.approx(500, rel=0.01)
    assert d["meta"]["revision_text"] == "A"
    # calculation blocked until calibration confirmed
    r = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={})
    assert r.status_code == 409
    # detect arrows and apply as proposed
    g = client.post(f"/api/projects/{pid}/drawings/{did}/interpret/green-routes", json={"apply": True}).json()
    assert g["result"]["stats"]["edges"] >= 10
    assert g["result"]["stats"]["arrowheads"] > 20
    m = client.get(f"/api/projects/{pid}/drawings/{did}/model").json()
    assert all(e["status"] == "proposed" for e in m["model"]["edges"])
    # features
    f = client.post(f"/api/projects/{pid}/drawings/{did}/interpret/features").json()
    assert any("MUSTER" in x["text"] for x in f["destinations"])
    # confirm calibration
    c = client.post(f"/api/projects/{pid}/drawings/{did}/calibration", json={"method": "confirm_suggested"}).json()
    assert c["status"] == "confirmed"
    # add locations / destination; verify network
    model = m["model"]
    for e in model["edges"]:
        e["status"] = "confirmed"
    for n in model["nodes"]:
        n["status"] = "confirmed"
    model["destinations"] = [{"id": "MP1", "name": "Muster 1", "x": 960, "y": 400}]
    model["locations"] = [{"id": "L1", "name": "Pump House", "x": 680, "y": 235, "personnel": 4}]
    r = client.put(f"/api/projects/{pid}/drawings/{did}/model", json={"model": model, "version": m["version"]})
    assert r.status_code == 200
    stale = client.put(f"/api/projects/{pid}/drawings/{did}/model", json={"model": model, "version": m["version"]})
    assert stale.status_code == 409
    run = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={}).json()
    res = run["results"][0]
    assert res["status"] == "ok"
    # (680,235)->(680,400)->(960,400) = 445 page units at 1:500
    assert res["distance_m"] == pytest.approx(445 * 25.4 / 72 * 0.5, rel=0.03)
    hm = client.post(f"/api/projects/{pid}/drawings/{did}/heatmap", json={}).json()
    assert hm["segments"]
    sim = client.post(f"/api/projects/{pid}/drawings/{did}/simulate", json={}).json()
    assert sim["evacuated"] == 4
    # CSV import
    csv_data = "name,x,y,personnel\nControl Room,890,262,3\nNo coords,,,2\n"
    imp = client.post(f"/api/projects/{pid}/drawings/{did}/locations/import",
                      files={"file": ("locs.csv", csv_data.encode(), "text/csv")}).json()
    assert len(imp["created"]) == 1 and len(imp["unplaced"]) == 1
    # reports
    for kind in ("pdf", "xlsx", "csv"):
        rr = client.get(f"/api/projects/{pid}/reports/{kind}?drawing_id={did}")
        assert rr.status_code == 200, rr.text
        assert len(rr.content) > 200


def test_demo_and_revision_compare(client):
    demo = client.post("/api/demo").json()
    pid = demo["project"]["id"]
    a, b = demo["drawings"]["A"], demo["drawings"]["B"]
    cmp = client.post(f"/api/projects/{pid}/compare", json={"base_id": a, "revised_id": b}).json()
    rows = {r["name"]: r for r in cmp["results"]["rows"]}
    assert rows["Compressor Area"]["impact"] == "increased"
    assert any("relocated" in x for x in rows["Tank Farm"]["reasons"])
    assert cmp["network"]["summary"]["removed"] > 0
    assert client.get(f"/api/projects/{pid}/comparisons/{cmp['id']}/overlay.png").status_code == 200
    ap = client.post(f"/api/projects/{pid}/drawings/{b}/approve").json()
    assert ap["comparison_id"]
    dash = client.get("/api/dashboard").json()
    assert dash["totals"]["projects"] >= 1
    rep = client.get(f"/api/projects/{pid}/reports/pdf?drawing_id={b}")
    assert rep.status_code == 200 and rep.content[:4] == b"%PDF"
