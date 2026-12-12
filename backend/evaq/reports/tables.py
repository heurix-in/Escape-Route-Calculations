"""Excel and CSV exports."""
from __future__ import annotations

import csv
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

RESULT_COLUMNS = [
    ("Location ID", "location_id"), ("Location Name", "name"), ("Personnel Count", "personnel"),
    ("Destination", "destination_name"), ("Escape Route Distance (m)", "distance_m"),
    ("Horizontal Travel Time (s)", "walk_time_s"), ("Vertical Movement Time (s)", "vertical_time_s"),
    ("Additional Delay (s)", "additional_delay_s"), ("Total Estimated Travel Time (s)", "total_time_s"),
    ("Alternative Route Available", None), ("Route Status", None), ("Revision Impact", None),
]


def _alt(r):
    if r.get("independent_routes", 0) >= 2:
        return "Yes (independent)"
    if r.get("alternatives"):
        return "Partial (shares critical segment)"
    return "No"


def _status(r):
    s = r["status"].replace("_", " ").upper()
    return s + (" (PROVISIONAL)" if "provisional" in r.get("flags", []) else "")


def result_rows(run: dict, impacts: dict | None = None) -> list[list]:
    out = []
    for r in run["results"]:
        row = []
        for _, k in RESULT_COLUMNS:
            if k:
                row.append(r.get(k))
        row += [_alt(r), _status(r), (impacts or {}).get(r["location_id"], "")]
        out.append(row)
    return out


def build_csv(run: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    prov = run["summary"].get("provisional", 0)
    w.writerow([f"# EVAQ results – drawing Rev {run['drawing'].get('revision_label')} – run {run['id']} – model {run['model_hash']}"
                + (f" – PROVISIONAL: {prov} result(s) rely on unverified geometry or an unconfirmed connection" if prov else "")])
    w.writerow([c for c, _ in RESULT_COLUMNS] + ["Single Route Dependent", "Critical Segments", "Warnings"])
    for r, row in zip(run["results"], result_rows(run)):
        w.writerow(row + [r["single_route_dependent"], " ".join(r["critical_edges"]), " | ".join(r["warnings"])])
    return buf.getvalue()


def _sheet(wb, title, header, rows, widths=None):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="183B64")
        c.alignment = Alignment(wrap_text=True, vertical="top")
    for r in rows:
        ws.append([v if not isinstance(v, (list, dict)) else str(v) for v in r])
    ws.freeze_panes = "A2"
    for i, h in enumerate(header, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(i, max(12, min(40, len(str(h)) + 2)))
    if rows:
        ws.auto_filter.ref = ws.dimensions
    return ws


def build_xlsx(ctx: dict) -> bytes:
    p, d, m, run = ctx["project"], ctx["drawing"], ctx["model"], ctx["run"]
    sim, cmp = ctx.get("simulation"), ctx.get("comparison")
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    sm = run["summary"]
    basis = ctx.get("report_basis") or {}
    any_prov = bool(sm.get("provisional")) or bool(sim and sim.get("provisional"))
    info = [
        ("Status", "PROVISIONAL – contains results based on unverified geometry or an unconfirmed connection"
         if any_prov else "Results based on verified geometry"),
        ("Project", p.info.name), ("Facility", p.info.facility), ("Project number", p.info.project_number),
        ("Drawing", d.filename), ("Revision", basis.get("revision_label", d.revision_label)), ("Run ID", run["id"]),
        ("Run record hash", run.get("content_hash")), ("Run time (UTC)", run["created_at"]),
        ("Simulation", f"{sim['id']} – {sim.get('status', '')}" if sim else "not included"),
        ("Simulation population / evacuated / stranded",
         f"{sim['population']} / {sim['evacuated']} / {sim.get('stranded_persons', 0)}" if sim else "–"),
        ("Simulation total clearance time (s)",
         (sim["clearance_time_s"] if sim.get("complete", True) else "not given – incomplete evacuation") if sim else "–"),
        ("Engine", f"{run['engine']['name']} {run['engine']['version']}"), ("Model hash", run["model_hash"]),
        ("Calibration", f"{run['calibration']['method']} {run['calibration']['metres_per_unit']:.6f} m/unit ({run['calibration']['confidence']})"),
    ] + [(k.replace("_", " ").capitalize(), v) for k, v in sm.items()]
    for k, v in info:
        ws.append([k, v])
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 60
    for c in ws["A"]:
        c.font = Font(bold=True)
    impacts = {}
    if cmp:
        for r in cmp["results"]["rows"]:
            if r.get("delta_time_s") is not None:
                impacts[r["location_id"]] = f"{r['impact']} {r['delta_time_s']:+.1f} s ({r.get('pct_change') or 0:+.1f}%)"
            else:
                impacts[r["location_id"]] = r["impact"]
    _sheet(wb, "Results", [c for c, _ in RESULT_COLUMNS], result_rows(run, impacts), {2: 28, 4: 26, 12: 30})
    rows = []
    for r in run["results"]:
        for sg in r.get("segments", []):
            rows.append([r["location_id"], r["name"], sg["seq"], sg["edge_id"], sg["kind"], sg["distance_m"], sg["plan_length_m"],
                         sg["rise_m"], sg["speed_mps"], sg["walk_time_s"], sg["vertical_time_s"], sg["delay_s"],
                         "; ".join(sg["delay_reasons"]), sg["provisional"]])
    _sheet(wb, "Route Segments", ["Location ID", "Location", "Seq", "Segment", "Type", "Distance (m)", "Plan length (m)",
                                  "Rise (m)", "Speed (m/s)", "Walk (s)", "Vertical (s)", "Delay (s)", "Delay reasons", "Provisional"], rows)
    rows = []
    for r in run["results"]:
        for a in r.get("alternatives", []):
            rows.append([r["location_id"], r["name"], a["rank"], a["destination_name"], a["distance_m"], a["total_time_s"],
                         a["overlap_with_primary"], " ".join(a["edge_ids"])])
    _sheet(wb, "Alternatives", ["Location ID", "Location", "Rank", "Destination", "Distance (m)", "Total time (s)",
                                "Overlap with primary", "Segments"], rows)
    _sheet(wb, "Locations", ["ID", "Name", "Level", "Personnel", "Category", "X (page)", "Y (page)", "Assigned destination", "Start delay (s)"],
           [[l.id, l.name, l.level, l.personnel, l.category, l.x, l.y, l.assigned_destination, l.start_delay_s] for l in m.locations])
    _sheet(wb, "Destinations", ["ID", "Name", "Category", "Level", "Capacity", "Available", "Accessible", "X (page)", "Y (page)"],
           [[t.id, t.name, t.category, t.level, t.capacity, t.available, t.accessible, t.x, t.y] for t in m.destinations])
    s = run["settings"]
    _sheet(wb, "Speed Parameters", ["Profile", "Horizontal", "Stair up", "Stair down", "Ladder", "Ramp"],
           [[v["name"], v["horizontal"], v["stair_up"], v["stair_down"], v["ladder"], v.get("ramp")] for v in s["speed_profiles"].values()])
    if sim:
        _sheet(wb, "Congestion", ["Location", "Persons", "Evacuated", "Stranded", "Start (s)", "Free-flow (s)",
                                  "Congested mean (s)", "Congested last (s)", "Delay (s)", "Status"],
               [[l["name"], l["personnel"], l.get("evacuated"), l.get("stranded", 0), l["start_time_s"], l.get("free_flow_total_s"),
                 l.get("congested_mean_s"), l.get("congested_max_s"), l.get("congestion_delay_s"),
                 ("PROVISIONAL" if "provisional" in l.get("flags", []) else "") + (" STRANDED" if l.get("stranded") else "")]
                for l in sim["locations"]])
        _sheet(wb, "Muster Capacity", ["Destination", "Assigned", "Arrived", "Capacity", "Remaining", "Utilisation (%)",
                                       "Capacity reached (s)", "Over capacity"],
               [[x["name"], x.get("assigned"), x["persons"], x.get("capacity"), x.get("remaining_capacity"),
                 x.get("utilisation_pct"), x.get("capacity_reached_at_s"), x["over_capacity"]] for x in sim["destinations"]])
        _sheet(wb, "Bottlenecks", ["Segment", "Door", "Type", "Width (m)", "Eff. width (m)", "Capacity (p/s)", "Persons",
                                   "Max queue", "Total wait (p·s)", "Mean wait (s)", "Peak flow (p/s)"],
               [[b["edge_id"], b["door"], b["kind"], b["width_m"], b["effective_width_m"], b["capacity_pps"], b["persons"],
                 b["max_queue"], b["total_wait_person_s"], b["mean_wait_s"], b["peak_flow_pps"]] for b in sim["bottlenecks"]])
    if cmp:
        _sheet(wb, "Revision Comparison", ["Location ID", "Location", "Impact", "Prev. distance (m)", "Rev. distance (m)",
                                           "Prev. time (s)", "Rev. time (s)", "Δ time (s)", "Δ %", "Prev. destination",
                                           "Rev. destination", "Reasons"],
               [[r["location_id"], r["name"], r["impact"], r.get("previous_distance_m"), r.get("revised_distance_m"),
                 r.get("previous_time_s"), r.get("revised_time_s"), r.get("delta_time_s"), r.get("pct_change"),
                 r.get("previous_destination"), r.get("revised_destination"), "; ".join(r["reasons"])] for r in cmp["results"]["rows"]],
               {12: 80})
    _sheet(wb, "Assumptions", ["Assumption"], [[a] for a in run["assumptions"]] + [["WARNING: " + w] for w in run["warnings"]]
           + ([["SIMULATION WARNING: " + w] for w in sim["warnings"]] if sim else []), {1: 120})
    _sheet(wb, "Audit Trail", ["Time (UTC)", "Action", "Detail"], [[a["at"], a["action"], a.get("detail", "")] for a in ctx.get("audit", [])], {3: 100})
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
