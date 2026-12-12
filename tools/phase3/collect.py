"""Collect calculation results for the Phase 3 before/after comparison.

Usage (from the backend folder of the code version to measure):
    PYTHONPATH=. python ../tools/phase3/collect.py <phase2 test-plan folder> <out.json>

Runs the demo plant (Rev A and Rev B, through the API, as a user would) and the
six Phase 2 synthetic test plans (start and muster points placed at the truth
positions, drawing checked and signed off) and stores every route result.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("EVAQ_DATA_DIR", tempfile.mkdtemp())
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "phase2"))

from fastapi.testclient import TestClient  # noqa: E402

import evaq  # noqa: E402

try:  # Phase 3 and later: example acceptance criteria (user inputs, not regulation)
    from evaq.demo import demo_escape_settings
    from evaq.models import Settings
except ImportError:
    demo_escape_settings = None
from evaq.main import app  # noqa: E402


class Recorder(TestClient):
    """TestClient that keeps the last calculation response."""

    last_run = None
    last_call = None

    def post(self, url, *a, **kw):
        r = super().post(url, *a, **kw)
        if str(url).endswith("/calculate") and r.status_code == 200:
            Recorder.last_run = r.json()
            Recorder.last_call = (url, kw.get("json") or {})
        return r


KEEP = ("location_id", "name", "status", "flags", "destination_id", "distance_m", "total_time_s",
        "independent_routes", "escape", "assessment")


def slim(run):
    out = dict(summary=run.get("summary"), warnings=run.get("warnings", []),
               destinations=run.get("destinations"),
               results=[{k: r.get(k) for k in KEEP} for r in run["results"]])
    ea = run.get("escape_analysis")
    if ea:
        out["escape_analysis"] = dict(
            verdicts=ea["verdicts"], area_verdicts=ea["area_verdicts"],
            dead_ends=[{k: d[k] for k in ("id", "tip", "junction", "length_m", "occupied_by")} for d in ea["dead_ends"]],
            spof=[{k: s.get(k) for k in ("id", "type", "used_by", "personnel")} for s in ea["single_points_of_failure"]],
            areas=[dict(area_id=a["area_id"], name=a["name"], points=a["points_sampled"],
                        beyond_snap=a["interior_points_beyond_snap"], worst_point=a["worst_point"],
                        worst_time_s=(a["worst"] or {}).get("total_time_s"), worst_distance_m=(a["worst"] or {}).get("distance_m"),
                        verdict=a["assessment"]["verdict"], reasons=a["assessment"]["reasons"]) for a in ea["areas"]])
    return out


def main():
    plan_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    c = Recorder(app)
    data = dict(engine=getattr(evaq, "ENGINE_VERSION", "?"), demo={}, plans={})
    d = c.post("/api/demo").json()
    pid, ids = d["project"]["id"], d["drawings"]
    for rev in ("A", "B"):
        run = c.post(f"/api/projects/{pid}/drawings/{ids[rev]}/calculate", json={"label": rev, "save": False}).json()
        data["demo"][rev] = slim(run)
    import measure
    import run_all

    for name, pdf, truth in run_all.plans(plan_dir):
        Recorder.last_run = None
        m = measure.measure(str(pdf), str(truth), "auto", "truth", client=c)
        entry = dict(measure={k: m[k] for k in ("starts_routed", "within_5pct", "mean_abs_error_pct", "results")},
                     run=slim(Recorder.last_run) if Recorder.last_run else None)
        if demo_escape_settings and Recorder.last_call:
            # same drawing, same settings, plus the demo's example criteria sets
            url, body = Recorder.last_call
            st = Settings(**body["settings"])
            demo_escape_settings(st)
            r = c.post(url, json=dict(body, settings=st.model_dump(mode="json")))
            entry["run_example_criteria"] = slim(r.json())
        data["plans"][name] = entry
    out.write_text(json.dumps(data, indent=1))
    print("wrote", out)


if __name__ == "__main__":
    main()
