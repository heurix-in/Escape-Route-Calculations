"""Phase 4 – API: scenario set-up, import, assessment, uncertainty and the report sections."""
import io
from pathlib import Path

import pytest

TPL = Path(__file__).resolve().parents[2] / "docs" / "phase4" / "hazard-import-templates"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import importlib
    import os

    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("p4data"))
    import evaq.main as main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    return TestClient(main.app)


@pytest.fixture(scope="module")
def demo(client):
    d = client.post("/api/demo").json()
    pid, did = d["project"]["id"], d["drawings"]["A"]
    run = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={"label": "A"}).json()
    return pid, did, run


def test_scenario_workflow_and_report(client, demo):
    pid, did, run = demo
    base = f"/api/projects/{pid}/drawings/{did}"
    loc = max(run["results"], key=lambda r: r.get("total_time_s") or 0)
    pts = loc["path_coords"]
    mid = pts[len(pts) // 2]
    sc = client.post(f"{base}/scenarios", json={
        "name": "Jet fire on the main walkway", "weather": "D5", "wind_from_deg": 270, "time_dependent": False,
        "limits": [{"hazard_type": "thermal_radiation", "value": 12.5, "unit": "kW/m2"}],
        "mapping": {"units": "m", "origin_page": mid, "ref_file": [1045, 2000], "y_up": True}}).json()
    sid = sc["id"]
    # partial update keeps the other fields
    up = client.put(f"{base}/scenarios/{sid}", json={"weather": "F2"}).json()
    assert up["name"] == "Jet fire on the main walkway" and up["weather"] == "F2" and up["wind_from_deg"] == 270
    bad = client.post(f"{base}/scenarios/{sid}/import", files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")})
    assert bad.status_code == 422
    imp = client.post(f"{base}/scenarios/{sid}/import",
                      files={"file": ("hazard_contours.csv", (TPL / "hazard_contours.csv").read_bytes(), "text/csv")})
    assert imp.status_code == 200, imp.text
    assert imp.json()["imported"] == 3
    zones = client.get(f"{base}/scenarios/{sid}/zones").json()
    assert zones["regions"] and zones["regions"][0]["note"].startswith("contour 12.5")
    res = client.post(f"{base}/scenarios/{sid}/assess", json={"label": "JF"})
    assert res.status_code == 200, res.text
    a = res.json()
    assert a["kind"] == "scenario" and a["content_hash"]
    row = next(r for r in a["locations"] if r["location_id"] == loc["location_id"])
    assert row["scenario_status"] in ("Rerouted", "No viable route")
    assert row["normal_time_s"] == pytest.approx(loc["total_time_s"], abs=0.11)
    assert {"locations", "destinations", "summary", "hazard", "assumptions"} <= set(a)
    unc = client.post(f"{base}/uncertainty", json={"scenario_id": sid, "include_sensitivity": True,
                                                   "settings": {"uncertainty": {"iterations": 50,
                                                                                "clearance_iterations": 5}}})
    assert unc.status_code == 200, unc.text
    u = unc.json()
    assert u["kind"] == "uncertainty" and u["sensitivity"]
    # one location has no viable route, so no run is complete: clearance P90 is not given, only for those evacuated
    assert a["summary"]["no_viable_route"] >= 1
    assert u["clearance"]["p90"] is None and u["clearance"]["evacuated_only"]["p90"] is not None
    pdf = client.get(f"/api/projects/{pid}/reports/pdf", params=dict(run_id=run["id"]))
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    xl = client.get(f"/api/projects/{pid}/reports/xlsx", params=dict(run_id=run["id"]))
    assert xl.status_code == 200
    from openpyxl import load_workbook

    names = load_workbook(io.BytesIO(xl.content)).sheetnames
    assert {"Scenario 1", "Scenario 1 Muster", "Uncertainty", "Sensitivity"} <= set(names)
    audit = client.get(f"/api/projects/{pid}/audit").json()
    acts = {x["action"] for x in (audit if isinstance(audit, list) else audit.get("entries", []))}
    assert {"scenario.create", "scenario.import", "scenario.assess", "uncertainty.run"} <= acts


def test_two_point_mapping_endpoint(client, demo):
    pid, did, _ = demo
    base = f"/api/projects/{pid}/drawings/{did}"
    sid = client.post(f"{base}/scenarios", json={"name": "map"}).json()["id"]
    r = client.post(f"{base}/scenarios/{sid}/mapping/two-point",
                    json={"file_points": [[0, 0], [100, 0]], "page_points": [[10, 10], [210, 10]]})
    assert r.status_code == 200, r.text
    m = r.json()["mapping"]
    assert m["units"] == "m" and m["rotation_deg"] == pytest.approx(0.0, abs=1e-9)
    same = client.post(f"{base}/scenarios/{sid}/mapping/two-point",
                       json={"file_points": [[0, 0], [0, 0]], "page_points": [[10, 10], [210, 10]]})
    assert same.status_code == 422
    assert client.delete(f"{base}/scenarios/{sid}").json()["ok"]
    assert client.get(f"{base}/scenarios/{sid}").status_code == 404


def test_report_leaves_out_scenarios_of_another_model_version(client, demo):
    pid, did, _ = demo
    base = f"/api/projects/{pid}/drawings/{did}"
    m = client.get(f"{base}/model").json()
    m["model"]["locations"][0]["personnel"] += 1
    assert client.put(f"{base}/model", json={"model": m["model"], "version": m["version"]}).status_code == 200
    run2 = client.post(f"{base}/calculate", json={"label": "after change"}).json()
    xl = client.get(f"/api/projects/{pid}/reports/xlsx", params=dict(run_id=run2["id"]))
    from openpyxl import load_workbook

    assert "Scenario 1" not in load_workbook(io.BytesIO(xl.content)).sheetnames
