"""Open items: crowd simulation of the demo plant (Rev A and B), queue space on and off.

Usage (from the backend folder): PYTHONPATH=. python ../tools/open_items/demo_simulation.py > out.json
"""
import json, os, sys, tempfile
os.environ["EVAQ_DATA_DIR"] = tempfile.mkdtemp()
from fastapi.testclient import TestClient
from evaq.main import app
c = TestClient(app)
p = c.post("/api/demo").json()
pid = p.get("id") or p.get("project", {}).get("id")
proj = c.get(f"/api/projects/{pid}").json()
drs = proj.get("drawings") or proj.get("project", {}).get("drawings")
out = {}
for d in drs:
    settings = c.get(f"/api/projects/{pid}/settings").json()
    variants = [("default", settings)]
    if "model_queue_space" in settings.get("congestion", {}):
        off = json.loads(json.dumps(settings)); off["congestion"]["model_queue_space"] = False
        variants.append(("queue_space_off", off))
    for name, st in variants:
        r = c.post(f"/api/projects/{pid}/drawings/{d['id']}/simulate", json=dict(settings=st, save=False)).json()
        b = r.get("bottlenecks", [])
        out[f"{d.get('revision_label', d['id'])}/{name}"] = dict(
            clearance_time_s=r["clearance_time_s"], free_flow_max_s=r["free_flow_max_s"], population=r["population"],
            evacuated=r["evacuated"], stranded=r["stranded_persons"], status=r["status"],
            full_segments=[x.get("edge_id") or x.get("link") for x in b if x.get("full")],
            max_queue_persons=max([x.get("max_queue_on_link", 0) or 0 for x in b] or [0]),
            spill_back_warnings=[w for w in r.get("warnings", []) if "spill-back" in w.lower()])
print(json.dumps(out, indent=1))
