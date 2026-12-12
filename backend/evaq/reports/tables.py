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
    ("Verdict", None), ("Criteria Applied", None), ("Reason(s)", None), ("Common Path (m)", None),
    ("Dead-end Travel (m)", None), ("Junction-independent Routes", None), ("Single Points of Failure", None),
]


def escape_cells(r: dict) -> list:
    a = r.get("assessment") or {}
    e = r.get("escape") or {}
    return [
        (a.get("verdict") or "").replace("_", " ").upper(),
        a.get("criteria_name") or "–",
        " | ".join(a.get("reasons", [])),
        e.get("common_path_m"),
        e.get("dead_end_m"),
        e.get("node_independent_routes"),
        " ".join(f"{x['id']}" for x in e.get("single_points_of_failure", [])),
    ]


def _alt(r):
    if r.get("independent_routes", 0) >= 2:
        return "Yes (no shared segment)"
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
        row += [_alt(r), _status(r), (impacts or {}).get(r["location_id"], "")] + escape_cells(r)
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


def escape_sheets(wb, run: dict) -> None:
    ea = run.get("escape_analysis")
    if not ea:
        return
    rows = []
    for r in run["results"]:
        for c in (r.get("assessment") or {}).get("checks", []):
            rows.append([r["location_id"], r["name"], c["label"], c["value"], c["limit"], c["unit"], c["margin"],
                         c["result"].replace("_", " "), c.get("driver") or c.get("detail") or ""])
    for a in ea["areas"]:
        w = a.get("worst") or {}
        for c in (w.get("assessment") or {}).get("checks", []):
            rows.append([f"area {a['area_id']}", f"{a['name']} – farthest point", c["label"], c["value"], c["limit"],
                         c["unit"], c["margin"], c["result"].replace("_", " "), c.get("driver") or c.get("detail") or ""])
        for c in a["assessment"]["checks"]:
            rows.append([f"area {a['area_id']}", a["name"], c["label"], c["value"], c["limit"], c["unit"], c["margin"],
                         c["result"].replace("_", " "), c.get("driver") or c.get("detail") or ""])
    _sheet(wb, "Criteria Checks", ["Location / area", "Name", "Check", "Value", "Limit", "Unit", "Margin", "Result",
                                   "Driven by"], rows, {2: 30, 3: 28, 9: 70})
    _sheet(wb, "Areas", ["Area", "Name", "Level", "Category", "Head count", "Points sampled", "Points beyond snap",
                         "Farthest point (page x, y)", "Farthest point type", "Worst time (s)", "Worst distance (m)",
                         "Worst destination", "Common path (m)", "Dead end (m)", "Locations", "Verdict", "Criteria",
                         "Reason(s)"],
           [[a["area_id"], a["name"], a["level"], a["category"], a["personnel"], a["points_sampled"],
             a["interior_points_beyond_snap"], (a.get("worst_point") or {}).get("xy"),
             (a.get("worst_point") or {}).get("source"), (a.get("worst") or {}).get("total_time_s"),
             (a.get("worst") or {}).get("distance_m"), (a.get("worst") or {}).get("destination_name"),
             ((a.get("worst") or {}).get("escape") or {}).get("common_path_m"),
             ((a.get("worst") or {}).get("escape") or {}).get("dead_end_m"), " ".join(a["locations"]),
             a["assessment"]["verdict"].replace("_", " ").upper(), a["assessment"]["criteria_name"] or "–",
             " | ".join(a["assessment"]["reasons"])] for a in ea["areas"]], {2: 26, 18: 90})
    _sheet(wb, "Dead Ends", ["ID", "Level", "Tip", "Branch point", "Length (m)", "Segments", "Occupied by"],
           [[b["id"], b["level"], b["tip"], b["junction"], b["length_m"], " ".join(b["segments"]),
             "; ".join(f"{o['id']} ({o['distance_to_junction_m']} m)" for o in b["occupied_by"])] for b in ea["dead_ends"]],
           {3: 30, 4: 30, 7: 40})
    _sheet(wb, "Single Points of Failure", ["Type", "ID", "Kind", "Label", "Used by", "Persons"],
           [[s["kind"], s["id"], s["type"], s.get("label", ""), " ".join(s["used_by"]), s["personnel"]]
            for s in ea["single_points_of_failure"]])
    _sheet(wb, "Criteria Sets", ["ID", "Name", "Basis", "Max time (s)", "Max distance (m)", "Max dead end (m)",
                                 "Max common path (m)", "Min independent routes", "Min route width (m)",
                                 "Min door width (m)", "Ladders allowed", "Upward travel allowed"],
           [[c["id"], c["name"], c["basis"], c["max_travel_time_s"], c["max_distance_m"], c["max_dead_end_m"],
             c["max_common_path_m"], c["min_independent_routes"], c["min_route_width_m"], c["min_door_width_m"],
             c["allow_ladder"], c["allow_upward_travel"]] for c in ea["criteria_sets"]], {2: 30, 3: 60})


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
    _sheet(wb, "Results", [c for c, _ in RESULT_COLUMNS], result_rows(run, impacts), {2: 28, 4: 26, 12: 30, 15: 80})
    escape_sheets(wb, run)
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
    for k, sr in enumerate(ctx.get("scenario_runs") or [], 1):
        sc = sr["scenario"]
        title = f"Scenario {k}"
        rows = [[sc["name"], sr["id"], r["name"], r["personnel"], r.get("normal_time_s"), r.get("scenario_time_s"),
                 r.get("increase_s"), r["scenario_status"], r.get("scenario_destination") or r.get("reason"),
                 *(((r.get("rset") or {}).get(x)) for x in ("detection_s", "alarm_s", "pre_movement_s",
                                                             "other_allowances_s", "start_delay_s", "travel_s",
                                                             "route_delays_s", "congestion_s", "rset_s")),
                 r.get("aset_basis"), r.get("aset_s"), r.get("margin_s"), r.get("aset_arrival_s"),
                 r.get("margin_arrival_s"), r.get("aset_strict_s"), r.get("margin_strict_s"), r["aset_status"],
                 "; ".join(r.get("flags") or [])] for r in sr["locations"]]
        _sheet(wb, title, ["Scenario", "Scenario run", "Location", "Persons", "Normal (s)", "Scenario (s)",
                           "Increase (s)", "Status", "Destination / reason", "Detection (s)", "Alarm (s)",
                           "Pre-movement (s)", "Other allowances (s)", "Start delay (s)", "Travel (s)",
                           "Route delays (s)", "Congestion (s)", "RSET (s)", "ASET basis", "ASET (s)", "Margin (s)",
                           "ASET arrival (s)", "Margin arrival (s)", "ASET strict (s)", "Margin strict (s)",
                           "ASET/RSET status", "Flags"], rows, {1: 24, 3: 24, 9: 30})
        _sheet(wb, f"{title} Muster", ["Destination", "Impaired at (s)", "Usable", "Wind", "Persons normal",
                                       "Persons scenario", "Capacity", "Reason"],
               [[dd["name"], dd.get("impaired_s"), "yes" if dd["usable"] else "no", dd.get("wind"),
                 dd["persons_normal"], dd["persons_scenario"], dd.get("capacity"), dd.get("reason")]
                for dd in sr["destinations"]], {1: 24, 8: 40})
    unc = ctx.get("uncertainty")
    if unc:
        _sheet(wb, "Uncertainty", ["Location", "Persons", "Deterministic (s)", "Mean (s)", "P50 (s)", "P90 (s)",
                                   "P95 (s)", "No viable route (%)"],
               [[r["name"], r["personnel"], r.get("deterministic_s"), r.get("mean_s"), r.get("p50"), r.get("p90"),
                 r.get("p95"), r.get("no_viable_route_pct")] for r in unc["individual"]]
               + [["Clearance (crowd simulation)", None, unc["clearance"].get("deterministic_s"),
                   unc["clearance"].get("mean_s"), unc["clearance"].get("p50"), unc["clearance"].get("p90"),
                   unc["clearance"].get("p95"), None]], {1: 30})
        if unc.get("sensitivity"):
            _sheet(wb, "Sensitivity", ["Input", "Change (± %)", "Max individual low (s)", "Max individual high (s)",
                                       "Clearance low (s)", "Clearance high (s)", "Clearance swing (s)"],
                   [[r["input"], r["change_pct"], r.get("low_max_individual_s"), r.get("high_max_individual_s"),
                     r.get("low_clearance_s"), r.get("high_clearance_s"), r.get("clearance_swing_s")]
                    for r in unc["sensitivity"]], {1: 26})
    # ---- Phase 5: document control and registers ----
    from . import content as C

    meta = C.doc_meta(ctx)
    dcs = [["Document number", meta["document_number"]], ["Revision", meta["revision"]],
           ["Purpose", meta["purpose"]], ["Status", meta["status_label"]], ["Company", meta["company"]],
           ["Snapshot (SHA-256)", meta["snapshot_hash"]],
           ["Pinned at revision", meta["pinned_hash"] or "not an issued revision"]]
    dcs += [[f"{r[0]} by / date", f"{r[1]} / {r[2]}"] for r in C.signoff_rows(meta)[1:]]
    _sheet(wb, "Document Control", ["Item", "Value"], dcs, {1: 30, 2: 80})
    hist = C.revision_history(ctx)
    _sheet(wb, "Revision History", hist[0], hist[1:], {2: 30})
    reg = C.input_register(ctx)
    _sheet(wb, "Input Register", reg[0], reg[1:], {2: 50, 3: 40, 4: 40, 5: 60})
    reg = C.assumptions_register(ctx)
    _sheet(wb, "Assumptions Register", reg[0], reg[1:], {2: 120, 3: 30})
    reg = C.references_register(ctx)
    _sheet(wb, "References", reg[0], reg[1:], {2: 50, 3: 30, 5: 40})
    rows = []
    for sh in C.route_sheets(ctx):
        for r_ in sh["rows"][1:]:
            rows.append([sh["id"], *r_])
        for chk in sh["check"]:
            rows.append([sh["id"], "", "CHECK", chk])
    _sheet(wb, "Calculation Sheets", ["Location", *C.route_sheets(ctx)[0]["rows"][0]] if run["results"] else ["Location"],
           rows, {4: 60})
    mx = C.scenario_matrix(ctx)
    _sheet(wb, "Scenario Matrix", mx[0], mx[1:], {1: 30})
    reg = C.action_register(ctx)
    _sheet(wb, "Action Register", reg[0], reg[1:], {2: 90, 6: 30})
    _sheet(wb, "Audit Trail", ["Time (UTC)", "Action", "Detail"], [[a["at"], a["action"], a.get("detail", "")] for a in ctx.get("audit", [])], {3: 100})
    accent = meta["accent"].lstrip("#").upper()
    for ws_ in wb.worksheets[1:]:  # branded header rows
        for c in ws_[1]:
            c.fill = PatternFill("solid", fgColor=accent)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
