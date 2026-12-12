"""EVAQ Phase 1 defect cases: runs every defect case against a given backend and
prints the results as JSON. Used to record BEFORE (original commit 45ea4b6)
and AFTER (Phase 1 branch) numbers with the same inputs.

usage: python phase1_cases.py <path-to-backend> <out.json>
"""
import json
import os
import sys
import tempfile

backend = os.path.abspath(sys.argv[1])
out_path = sys.argv[2]
sys.path.insert(0, backend)
os.environ["EVAQ_DATA_DIR"] = tempfile.mkdtemp(prefix="evaq-cases-")

from evaq.engine.congestion import simulate  # noqa: E402
from evaq.engine.routing import calculate, heatmap  # noqa: E402
from evaq.models import Calibration, Destination, DrawingModel, Edge, Location, Node, Settings, Zone  # noqa: E402

CAL = Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")
out: dict = {}


def corridor(nseg, people=1, status="confirmed", length=60.0, width=3.0):
    nodes = [Node(id=f"N{i}", x=length * i / nseg, y=0, status=status) for i in range(nseg + 1)]
    edges = [Edge(id=f"E{i}", a=f"N{i}", b=f"N{i+1}", status=status, width_m=width) for i in range(nseg)]
    return DrawingModel(nodes=nodes, edges=edges,
                        locations=[Location(id="L", name="Start", x=0, y=0, personnel=people)],
                        destinations=[Destination(id="M", name="Muster", x=length, y=0)])


def door_model(n=100, w=1.2):
    return DrawingModel(
        nodes=[Node(id="A", x=0, y=0, status="confirmed"), Node(id="D", x=20, y=0, status="confirmed", type="door", width_m=w),
               Node(id="B", x=60, y=0, status="confirmed")],
        edges=[Edge(id="AD", a="A", b="D", status="confirmed", width_m=3.0),
               Edge(id="DB", a="D", b="B", status="confirmed", width_m=3.0)],
        locations=[Location(id="L", name="W", x=0, y=0, personnel=n)],
        destinations=[Destination(id="M", name="M", x=60, y=0)])


def u_route(gap):
    """Two parallel walkways 5 m apart joined at the far end (U shape).
    The location is at the open end of the left walkway; the muster point at the
    open end of the right walkway. Correct route: 50 + 5 + 50 = 105 m.
    `gap` removes the first `gap` metres of the left walkway (drawing gap)."""
    nodes = [Node(id="LA", x=0, y=gap, status="confirmed"), Node(id="LB", x=0, y=50, status="confirmed"),
             Node(id="RB", x=5, y=50, status="confirmed"), Node(id="RA", x=5, y=0, status="confirmed")]
    edges = [Edge(id="LEFT", a="LA", b="LB", status="confirmed"), Edge(id="TOP", a="LB", b="RB", status="confirmed"),
             Edge(id="RIGHT", a="RB", b="RA", status="confirmed")]
    return DrawingModel(nodes=nodes, edges=edges,
                        locations=[Location(id="L", name="Start", x=0, y=0, personnel=1)],
                        destinations=[Destination(id="M", name="Muster", x=5, y=0)])


def res_brief(r):
    return dict(status=r.get("status"), distance_m=r.get("distance_m"), total_time_s=r.get("total_time_s"),
                flags=r.get("flags"), warnings=r.get("warnings"))


# 1. network gap / snap shortcut ------------------------------------------------
for gap in (0, 3, 6):
    run = calculate(u_route(gap), CAL, Settings())
    out[f"1_gap_{gap}m"] = dict(result=res_brief(run["results"][0]), network_warnings=run["warnings"],
                                diagnostics=run["network"].get("diagnostics"))

# 2. obstacle / restricted zone across an existing segment ------------------------
for kind in ("obstacle", "restricted"):
    m = corridor(1)
    m.zones = [Zone(id="Z", kind=kind, points=[[28, -5], [32, -5], [32, 5], [28, 5]])]
    run = calculate(m, CAL, Settings())
    out[f"2_{kind}_across_route"] = dict(result=res_brief(run["results"][0]), excluded=run["network"]["segments_excluded"])

# 3. segment-count independence (1 person, 60 m at 1.2 m/s -> 50.0 s) ---------------
for dt in (0.5, 0.1):
    for n in (1, 10, 60, 100):
        st = Settings()
        st.congestion.dt_s = dt
        sim = simulate(corridor(n), CAL, st)
        out[f"3_dt{dt}_segments{n}"] = sim["clearance_time_s"]
# crowd version: 100 people in the same corridor, 1 vs 100 segments
for n in (1, 10, 100):
    sim = simulate(corridor(n, people=100), CAL, Settings())
    out[f"3_crowd100_segments{n}"] = sim["clearance_time_s"]

# 4. time-step convergence (100 people, 20 m corridor + 1.2 m door + 40 m) ------------
for dt in (1.0, 0.5, 0.25, 0.1, 0.05, 0.02):
    st = Settings()
    st.congestion.dt_s = dt
    out[f"4_door100_dt{dt}"] = simulate(door_model(), CAL, st)["clearance_time_s"]

# 5. stranded people ------------------------------------------------------------------
m = corridor(1, people=10)
m.locations.append(Location(id="X", name="Isolated", x=0, y=500, personnel=5))
sim = simulate(m, CAL, Settings())
out["5_stranded"] = {k: sim.get(k) for k in ("population", "evacuated", "excluded_persons", "stranded_persons", "complete",
                                             "status", "clearance_time_s", "warnings")}

# 6. provisional status carried into simulation and heatmap ----------------------------
st = Settings()
st.include_proposed = True
m = corridor(1, status="proposed")
sim = simulate(m, CAL, st)
calc = calculate(m, CAL, st)
hm = heatmap(m, CAL, st)
out["6_provisional"] = dict(calc_flags=calc["results"][0]["flags"], calc_provisional_count=calc["summary"]["provisional"],
                            sim_provisional=sim.get("provisional"), sim_warnings=sim["warnings"],
                            heatmap_provisional=hm.get("provisional"), heatmap_warnings=hm["warnings"])

# 7. accessibility: heatmap vs routing for mobility-impaired --------------------------
m = corridor(1)
m.destinations[0].accessible = False
m.locations[0].category = "mobility_impaired"
r = calculate(m, CAL, Settings())["results"][0]
hm = heatmap(m, CAL, Settings(), category="mobility_impaired")
out["7_accessibility"] = dict(route_status=r["status"], heatmap_max_s=hm["max_s"], heatmap_unreachable_samples=hm["unreachable_samples"])

# 10. timeline reconciliation + muster capacity -----------------------------------------
for n in (1, 7, 28, 100):
    sim = simulate(door_model(n), CAL, Settings())
    out[f"10_timeline_n{n}"] = dict(evacuated=sim["evacuated"], clearance=sim["clearance_time_s"], last_point=sim["timeline"][-1])
m = door_model(28)
m.destinations[0].capacity = 20
sim = simulate(m, CAL, Settings())
calc = calculate(m, CAL, Settings())
out["10_muster_capacity"] = dict(sim_destinations=sim["destinations"],
                                 sim_capacity_warnings=[w for w in sim["warnings"] if "capacity" in w],
                                 calc_destinations=calc.get("destinations"))

# 8. report tied to its run and revision (API) ------------------------------------------
from fastapi.testclient import TestClient  # noqa: E402
import evaq.main as main  # noqa: E402

c = TestClient(main.app)
demo = c.post("/api/demo").json()
pid, ids = demo["project"]["id"], demo["drawings"]
runA = c.post(f"/api/projects/{pid}/drawings/{ids['A']}/calculate", json={"label": "A"}).json()
runB = c.post(f"/api/projects/{pid}/drawings/{ids['B']}/calculate", json={"label": "B"}).json()
simA = c.post(f"/api/projects/{pid}/drawings/{ids['A']}/simulate", json={}).json()
simB = c.post(f"/api/projects/{pid}/drawings/{ids['B']}/simulate", json={}).json()
rep = c.get(f"/api/projects/{pid}/reports/pdf", params=dict(drawing_id=ids["B"], run_id=runA["id"]))
rep_x = c.get(f"/api/projects/{pid}/reports/xlsx", params=dict(drawing_id=ids["B"], run_id=runA["id"]))
rep_s = c.get(f"/api/projects/{pid}/reports/pdf", params=dict(drawing_id=ids["B"], run_id=runB["id"], simulation_id=simA["id"]))
rep_ok = c.get(f"/api/projects/{pid}/reports/pdf", params=dict(drawing_id=ids["B"], run_id=runB["id"], simulation_id=simB["id"]))
out["8_report_mismatch"] = dict(
    revA_max_s=runA["summary"]["max_time_s"], revB_max_s=runB["summary"]["max_time_s"],
    pdf_revB_with_revA_run=dict(status=rep.status_code, filename=rep.headers.get("content-disposition"),
                                detail=(rep.json().get("detail") if rep.headers.get("content-type", "").startswith("application/json") else None)),
    xlsx_revB_with_revA_run=dict(status=rep_x.status_code, filename=rep_x.headers.get("content-disposition")),
    pdf_revB_run_with_revA_sim=dict(status=rep_s.status_code,
                                    detail=(rep_s.json().get("detail") if rep_s.headers.get("content-type", "").startswith("application/json") else None)),
    pdf_matching=dict(status=rep_ok.status_code, filename=rep_ok.headers.get("content-disposition"), bytes=len(rep_ok.content)),
    run_has_model_snapshot="model_snapshot" in runA,
    run_content_hash=runA.get("content_hash"),
)

# Demo plant Rev A / Rev B ---------------------------------------------------------------
for rev, run, sim in (("A", runA, simA), ("B", runB, simB)):
    out[f"demo_rev{rev}"] = dict(
        summary=run["summary"], network_warnings=run["warnings"],
        locations={r["location_id"]: dict(status=r["status"], distance_m=r.get("distance_m"), total_time_s=r.get("total_time_s"),
                                          flags=r["flags"]) for r in run["results"]},
        simulation=dict(population=sim["population"], evacuated=sim["evacuated"], clearance_time_s=sim["clearance_time_s"],
                        mean_arrival_s=sim["mean_arrival_s"], free_flow_max_s=sim["free_flow_max_s"],
                        complete=sim.get("complete"), provisional=sim.get("provisional"),
                        last_timeline_point=sim["timeline"][-1], destinations=sim["destinations"]),
    )

with open(out_path, "w") as f:
    json.dump(out, f, indent=1, default=str)
print("wrote", out_path)
