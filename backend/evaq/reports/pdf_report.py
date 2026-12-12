"""Engineering calculation report (PDF, ReportLab)."""
from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timezone

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (CondPageBreak, Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

import contextvars

from .. import ENGINE_NAME, ENGINE_VERSION
from . import content as C
from . import render

_HDR = contextvars.ContextVar("evaq_pdf_header_colour", default=None)

NAVY = colors.HexColor("#101C32")
BLUE = colors.HexColor("#183B64")
TEAL = colors.HexColor("#00A99D")
LIGHT = colors.HexColor("#F4F7FB")
RED = colors.HexColor("#DC3545")
ORANGE = colors.HexColor("#F59E0B")

ss = getSampleStyleSheet()
H1 = ParagraphStyle("H1", parent=ss["Heading1"], fontSize=14, textColor=NAVY, spaceBefore=10, spaceAfter=6)
H2 = ParagraphStyle("H2", parent=ss["Heading2"], fontSize=11, textColor=BLUE, spaceBefore=6, spaceAfter=4)
BODY = ParagraphStyle("B", parent=ss["BodyText"], fontSize=8.5, leading=11, alignment=TA_LEFT)
SMALL = ParagraphStyle("S", parent=BODY, fontSize=7, leading=8.5)
CELL = ParagraphStyle("C", parent=BODY, fontSize=7, leading=8.4)


def _f(v, nd=1, unit=""):
    if v is None:
        return "–"
    if isinstance(v, (int, float)):
        return f"{v:,.{nd}f}{unit}"
    return str(v)


def _table(rows, widths=None, header=True, zebra=True, font=7):
    data = [[Paragraph(str(c), CELL) if isinstance(c, str) and len(c) > 18 else c for c in r] for r in rows]
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    st = [("FONT", (0, 0), (-1, -1), "Helvetica", font), ("VALIGN", (0, 0), (-1, -1), "TOP"),
          ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#CBD5E1")),
          ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
          ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), _HDR.get() or BLUE), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
               ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", font)]
    if zebra:
        for i in range(1 if header else 0, len(rows)):
            if i % 2 == 0:
                st.append(("BACKGROUND", (0, i), (-1, i), LIGHT))
    t.setStyle(TableStyle(st))
    return t


def _kv(pairs, w1=55 * mm, w2=115 * mm):
    return _table([[k, Paragraph(str(v if v not in (None, "") else "–"), CELL)] for k, v in pairs], [w1, w2], header=False)


def _img(jpeg: bytes, width=170 * mm):
    from reportlab.lib.utils import ImageReader

    ir = ImageReader(io.BytesIO(jpeg))
    w, h = ir.getSize()
    return Image(io.BytesIO(jpeg), width=width, height=width * h / w)


def _decode(png: bytes):
    import cv2
    import numpy as np

    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)


def _status_label(r):
    s = r["status"]
    return {"ok": "OK", "exceeds_criteria": "EXCEEDS CRITERIA", "no_route": "NO VIABLE ROUTE",
            "not_connected": "NOT CONNECTED", "invalid_start": "INVALID START"}.get(s, s) + (
        " (PROVISIONAL)" if "provisional" in r["flags"] else "")


def build_pdf(ctx: dict) -> bytes:
    p, d, m, run = ctx["project"], ctx["drawing"], ctx["model"], ctx["run"]
    sim, cmp, hm = ctx.get("simulation"), ctx.get("comparison"), ctx.get("heatmap")
    basis = ctx.get("report_basis") or {}
    rev = basis.get("revision_label", d.revision_label)
    s = run["settings"]
    sim_prov = bool(sim and sim.get("provisional"))
    any_prov = bool(run["summary"].get("provisional")) or sim_prov or bool(hm and hm.get("provisional"))
    sim_incomplete = bool(sim and sim.get("complete") is False)
    buf = io.BytesIO()
    meta = C.doc_meta(ctx)
    tok = _HDR.set(colors.HexColor(meta["accent"]))
    try:
        return _build_pdf(ctx, p, d, m, run, sim, cmp, hm, basis, rev, s, sim_prov, any_prov, sim_incomplete, buf, meta)
    finally:
        _HDR.reset(tok)


def _build_pdf(ctx, p, d, m, run, sim, cmp, hm, basis, rev, s, sim_prov, any_prov, sim_incomplete, buf, meta):
    title = f"Escape Route & Evacuation Time Analysis – {p.info.name}"
    bar = colors.HexColor(meta["primary"])
    logo = None
    if meta["logo_path"]:
        try:
            from reportlab.lib.utils import ImageReader

            logo = ImageReader(meta["logo_path"])
        except Exception:  # pragma: no cover – an unreadable logo is left out
            logo = None

    def on_page(c, doc):
        c.saveState()
        c.setFillColor(bar)
        c.rect(0, A4[1] - 14 * mm, A4[0], 14 * mm, fill=1, stroke=0)
        x0 = 15 * mm
        if logo is not None:
            iw, ih = logo.getSize()
            c.setFillColor(colors.white)
            c.rect(x0 - 1 * mm, A4[1] - 13 * mm, 10 * mm * iw / ih + 2 * mm, 12 * mm, fill=1, stroke=0)
            c.drawImage(logo, x0, A4[1] - 12 * mm, height=10 * mm, width=10 * mm * iw / ih, mask="auto")
            x0 += 10 * mm * iw / ih + 4 * mm
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(x0, A4[1] - 9 * mm, (meta["company"] or "EVAQ")[:40])
        c.setFont("Helvetica", 8)
        right = f"{meta['document_number']} Rev {meta['revision']} – {meta['status_label']}"[:70]
        rw = c.stringWidth(right, "Helvetica", 8)
        c.drawRightString(A4[0] - 15 * mm, A4[1] - 9 * mm, right)
        tx = x0 + c.stringWidth((meta["company"] or "EVAQ")[:40], "Helvetica-Bold", 9) + 6 * mm
        room = A4[0] - 15 * mm - rw - 6 * mm - tx
        t_ = meta["title"]
        while t_ and c.stringWidth(t_, "Helvetica", 8) > room:
            t_ = t_[:-2]
        c.drawString(tx, A4[1] - 9 * mm, t_ if t_ == meta["title"] else t_.rstrip() + "…")
        c.setFillColor(colors.HexColor("#475569"))
        c.setFont("Helvetica", 7)
        c.drawString(15 * mm, 8 * mm, f"{p.info.project_number}  |  Drawing {d.meta.drawing_number or d.filename} Rev {rev}"
                                     f"  |  Run {run['id']}  |  snapshot {meta['snapshot_hash'][:12]}  |  {ENGINE_NAME} {ENGINE_VERSION}"
                                     + ("  |  PROVISIONAL" if any_prov else "")
                                     + (f"  |  {meta['footer_text']}" if meta["footer_text"] else ""))
        c.drawRightString(A4[0] - 15 * mm, 8 * mm, f"Page {doc.page}")
        c.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=20 * mm,
                            bottomMargin=15 * mm, title=title, author="EVAQ")
    S: list = []
    # ---- cover ----
    S += [Spacer(1, 20 * mm), Paragraph("ESCAPE ROUTE &amp; EVACUATION TIME ANALYSIS", ParagraphStyle(
        "T", parent=H1, fontSize=20, leading=24)), Paragraph("Engineering Calculation Report", H2), Spacer(1, 6 * mm)]
    sm = run["summary"]
    S.append(_kv([
        ("Project", p.info.name), ("Facility", p.info.facility), ("Project number", p.info.project_number),
        ("Drawing", f"{d.meta.drawing_number or d.filename} – Rev {rev} ({d.status})"),
        ("Calculation run", f"{run['id']} – {run['created_at']}"),
        ("Starting locations / personnel", f"{sm['total_locations']} / {sm['total_personnel']}"),
        ("Valid routes / no viable route", f"{sm['valid_routes']} / {sm['no_route']}"),
        ("Maximum estimated escape time", _f(sm["max_time_s"], 1, " s")),
        ("Locations exceeding criteria", sm["exceeding_criteria"]),
        ("Single-route-dependent locations", sm["single_route_dependent"]),
        ("Provisional results (unverified geometry or connection)", sm["provisional"]),
        ("Network connections needing confirmation", sm.get("connection_check_required", 0)),
        ("Population simulation", (sim.get("status") or "–") if sim else "not included"),
        ("Report generated", datetime.now(timezone.utc).isoformat(timespec="seconds")),
    ]))
    if any_prov:
        S += [Spacer(1, 4 * mm), Paragraph(
            "<font color='#DC3545'><b>PROVISIONAL:</b> Some results depend on unverified (proposed) route geometry or an "
            "unconfirmed network connection"
            + (" (route results" + (", population simulation" if sim_prov else "")
               + (", heatmap" if hm and hm.get("provisional") else "") + ")")
            + ". They must not be used as final engineering results until the geometry is verified.</font>", BODY)]
    if sim_incomplete:
        S += [Spacer(1, 2 * mm), Paragraph(
            f"<font color='#DC3545'><b>INCOMPLETE EVACUATION:</b> {sim['evacuated']} of {sim['population']} persons reach a "
            f"destination in the simulation ({sim.get('stranded_persons', 0)} without a viable route, "
            f"{sim.get('not_finished_persons', 0)} not finished). No total clearance time is given.</font>", BODY)]
    for n_ in basis.get("notes", []):
        S += [Spacer(1, 2 * mm), Paragraph(n_, SMALL)]
    S += [Spacer(1, 4 * mm), Paragraph("Document control", H2), _kv([
        ("Document number / revision", f"{meta['document_number']} Rev {meta['revision']}"),
        ("Purpose of issue", meta["purpose"]), ("Status", meta["status_label"]),
        ("Snapshot reference (SHA-256)", meta["snapshot_hash"])]), Spacer(1, 2 * mm),
        _table(C.signoff_rows(meta), [25 * mm, 45 * mm, 45 * mm, 65 * mm])]
    if not meta["issued"]:
        S += [Spacer(1, 2 * mm), Paragraph("<font color='#DC3545'><b>NOT AN APPROVED ISSUE</b> – do not use as a final "
                                           "engineering result until prepared, checked and approved.</font>", BODY)]
    hist = C.revision_history(ctx)
    if len(hist) > 1:
        S += [Spacer(1, 2 * mm), Paragraph("Revision history", H2),
              _table(hist, [12 * mm, 36 * mm, 18 * mm, 34 * mm, 26 * mm, 26 * mm, 28 * mm])]
    S.append(PageBreak())

    sec = [0]

    def H(text):
        sec[0] += 1
        S.append(CondPageBreak(40 * mm))
        S.append(Paragraph(f"{sec[0]}. {text}", H1))

    H("Project Information")
    S.append(_kv([("Project name", p.info.name), ("Project number", p.info.project_number), ("Client", p.info.client),
                  ("Responsible engineer", p.info.engineer), ("Description", p.info.description)]))
    H("Facility Information")
    S.append(_kv([("Facility", p.info.facility), ("Location", p.info.location),
                  ("Levels modelled", ", ".join(f"{l.name} ({l.id}, EL {l.elevation_m:+.2f} m)" for l in m.levels))]))
    H("Drawing Information")
    pg = d.pages[d.page_index]
    S.append(_kv([("File", d.filename), ("Title", d.meta.title), ("Drawing number", d.meta.drawing_number),
                  ("Sheet", f"{d.page_index + 1} of {len(d.pages)}"), ("Page size", f"{pg.width:.0f} × {pg.height:.0f} pt ({d.meta.paper_size})"),
                  ("Rotation", f"{pg.rotation}°"), ("Content", "raster / scanned" if pg.is_raster else f"vector ({pg.vector_count} paths, {pg.text_count} words)"),
                  ("Scale text found", d.meta.scale_text)]))
    H("Drawing Revision")
    S.append(_kv([("Revision", rev), ("Revision text on drawing", d.meta.revision_text), ("Status", d.status),
                  ("Approved", d.approved_at), ("Parent revision", d.parent_id), ("Model version", d.model_version),
                  ("Model hash (SHA-256/16)", run["model_hash"])]))
    H("Scale Calibration")
    c = run["calibration"]
    S.append(_kv([("Status", c["status"]), ("Method", c["method"]), ("Metres per page unit", _f(c["metres_per_unit"], 6)),
                  ("Equivalent scale (at PDF page size)", f"1:{c['scale_ratio']:.1f}" if c.get("scale_ratio") else "–"),
                  ("Confidence", c["confidence"]), ("Reference", f"{_f(c.get('measured_units'), 2)} units = {_f(c.get('known_distance_m'), 3)} m" if c.get("known_distance_m") else "–"),
                  ("Note", c["note"]), ("Confirmed", c.get("confirmed_at"))]))
    H("Calculation Methodology")
    for t in [
        "The plant escape network is represented as a weighted, directed graph. Nodes are junctions, doors, stair landings, "
        "access points, starting locations and safe destinations; edges are verified walkable route segments carrying their "
        "physical length (from the calibrated drawing), type, width, vertical rise and direction restrictions.",
        f"Routes are optimised by Dijkstra's algorithm for minimum estimated {'travel time' if s['objective'] == 'time' else 'distance'}. "
        "Each segment is evaluated independently: travel time = segment distance / applicable speed. Stair segments use the "
        "distance along the pitch with ascent/descent speeds; ladders use vertical travel speed. Segment times are summed.",
        "Total estimated individual escape time = A (horizontal walking time) + B (vertical movement time) + C (additional "
        "configured delays: doors, access restrictions, and – only if enabled – pre-movement allowances).",
        "Alternative routes are found by penalising segments of previously found routes. The number of edge-independent routes "
        "is the maximum flow (unit capacity) between the starting location and the set of available destinations; one "
        "independent route means single-route dependency, with the critical segment(s) given by the minimum cut.",
        "Population congestion effects, where assessed, are evaluated separately (Section 14) and are not included in the "
        "individual free-flow times.",
    ]:
        S.append(Paragraph(t, BODY))
        S.append(Spacer(1, 2))
    H("Assumptions")
    for a in run["assumptions"]:
        S.append(Paragraph("• " + a, BODY))
    if run["warnings"]:
        S.append(Paragraph("Model validation warnings", H2))
        for w in run["warnings"][:60]:
            S.append(Paragraph("• " + w, SMALL))
    H("Walking Speed Parameters")
    rows = [["Profile", "Horizontal (m/s)", "Stair up (m/s)", "Stair down (m/s)", "Ladder (m/s)", "Ramp (m/s)"]]
    for sp in s["speed_profiles"].values():
        rows.append([sp["name"], _f(sp["horizontal"], 2), _f(sp["stair_up"], 2), _f(sp["stair_down"], 2),
                     _f(sp["ladder"], 2) if sp["ladder"] else "not permitted", _f(sp.get("ramp"), 2)])
    S.append(_table(rows))
    dl = s["delays"]
    S.append(Spacer(1, 3))
    S.append(_kv([("Profile override", s["conditions"]["profile_override"] or "none (per personnel category)"),
                  ("Reduced visibility", f"{'yes' if s['conditions']['reduced_visibility'] else 'no'} (factor {s['conditions']['visibility_factor']})"),
                  ("Pre-movement allowances included", "yes" if dl["include_pre_movement"] else "no"),
                  ("Reaction / alarm / decision / PPE", f"{dl['reaction_s']} / {dl['alarm_recognition_s']} / {dl['decision_s']} / {dl['ppe_s']} s"),
                  ("Door opening per door", f"{dl['door_opening_s']} s"), ("Local congestion allowance", f"{dl['local_congestion_s']} s"),
                  ("Criteria", f"time ≤ {s['criteria']['max_travel_time_s'] or '–'} s, distance ≤ {s['criteria']['max_distance_m'] or '–'} m ({s['criteria']['basis']})")]))
    S.append(Paragraph("Speeds are user-configurable engineering inputs and do not represent regulatory criteria.", SMALL))

    H("Starting Location Register")
    rows = [["ID", "Name", "Level", "Personnel", "Category", "X (m)", "Y (m)", "Assigned dest."]]
    mpu = c["metres_per_unit"]
    for l in m.locations:
        rows.append([l.id, l.name, l.level, l.personnel, l.category, _f(l.x * mpu, 1), _f(l.y * mpu, 1), l.assigned_destination or "–"])
    S.append(_table(rows, [18 * mm, 45 * mm, 12 * mm, 16 * mm, 25 * mm, 16 * mm, 16 * mm, 22 * mm]))
    S.append(Paragraph("Coordinates in metres from the top-left corner of the calibrated sheet.", SMALL))
    H("Safe Destination Register")
    rows = [["ID", "Name", "Category", "Level", "Capacity", "Available", "Accessible", "X (m)", "Y (m)"]]
    for t in m.destinations:
        rows.append([t.id, t.name, t.category.replace("_", " "), t.level, t.capacity or "–", "yes" if t.available else "NO",
                     "yes" if t.accessible else "no", _f(t.x * mpu, 1), _f(t.y * mpu, 1)])
    S.append(_table(rows))

    # route overview image
    try:
        img, z = render.base_image(ctx["pdf_path"], d.page_index)
        render.draw_network(img, m, z)
        render.draw_routes(img, run, m, z)
        S += [Spacer(1, 4), Paragraph("Figure 1 – Verified route network and calculated escape routes", H2), _img(render.to_jpeg(img))]
    except Exception as e:  # pragma: no cover
        S.append(Paragraph(f"(route figure unavailable: {e})", SMALL))

    res = run["results"]
    sheets = {sh["id"]: sh["check"] for sh in C.route_sheets(ctx)}
    H("Escape Route Distance Calculations")
    rows = [["ID", "Location", "Destination", "Route distance (m)", "Access leg (m)", "Segments", "Status"]]
    for r in res:
        rows.append([r["location_id"], r["name"], r.get("destination_name") or "–", _f(r.get("distance_m"), 1),
                     _f(r.get("access_leg_m"), 1), len(r.get("segments", [])), _status_label(r)])
    S.append(_table(rows, [16 * mm, 38 * mm, 35 * mm, 22 * mm, 18 * mm, 14 * mm, 37 * mm]))
    H("Individual Travel Time Calculations")
    rows = [["ID", "Location", "A Walk (s)", "B Vertical (s)", "C Delay (s)", "Total (s)", "Criteria"]]
    for r in res:
        rows.append([r["location_id"], r["name"], _f(r.get("walk_time_s")), _f(r.get("vertical_time_s")),
                     _f(r.get("additional_delay_s")), _f(r.get("total_time_s")),
                     "EXCEEDS" if "exceeds_criteria" in r["flags"] else ("–" if r.get("total_time_s") is None else "within")])
    S.append(_table(rows, [16 * mm, 46 * mm, 20 * mm, 22 * mm, 20 * mm, 20 * mm, 36 * mm]))
    for r in res:
        if not r.get("segments"):
            continue
        rows = [["#", "Segment", "Type", "Dist. (m)", "Rise (m)", "Speed (m/s)", "Walk (s)", "Vert. (s)", "Delay (s)"]]
        for sg in r["segments"]:
            rows.append([sg["seq"], sg["edge_id"], sg["kind"], _f(sg["distance_m"], 2), _f(sg["rise_m"], 2),
                         _f(sg["speed_mps"], 2), _f(sg["walk_time_s"]), _f(sg["vertical_time_s"]),
                         _f(sg["delay_s"]) + (f" ({'; '.join(sg['delay_reasons'])})" if sg["delay_reasons"] else "")])
        for pm in r.get("pre_movement", []):
            rows.append(["", pm["label"], "allowance", "", "", "", "", "", _f(pm["seconds"])])
        rows.append(["", "TOTAL", "", _f(r["distance_m"], 2), "", "", _f(r["walk_time_s"]), _f(r["vertical_time_s"]),
                     _f(r["additional_delay_s"])])
        S.append(KeepTogether([Paragraph(f"{r['location_id']} {r['name']} → {r['destination_name']}: "
                                         f"total {r['total_time_s']:.1f} s", H2), _table(rows)]))
        for chk in sheets.get(r["location_id"], [])[:3]:
            S.append(Paragraph(chk, SMALL))
    H("Vertical Movement Calculations")
    rows = [["Location", "Segment", "Type", "Rise (m)", "Travel length (m)", "Speed (m/s)", "Time (s)"]]
    for r in res:
        for sg in r.get("segments", []):
            if sg["kind"] in ("stair", "ladder", "ramp"):
                rows.append([r["name"], sg["edge_id"], sg["kind"], _f(sg["rise_m"], 2), _f(sg["distance_m"], 2),
                             _f(sg["speed_mps"], 2), _f(sg["vertical_time_s"] or sg["walk_time_s"])])
    S.append(_table(rows) if len(rows) > 1 else Paragraph("No vertical movement on calculated routes.", BODY))
    H("Congestion Analysis")
    if sim:
        if sim_prov:
            S.append(Paragraph("<font color='#DC3545'><b>PROVISIONAL</b> – the simulation uses routes that rely on unverified "
                               "geometry or an unconfirmed network connection.</font>", BODY))
        if sim.get("complete", True):
            clr = f"Total population clearance time <b>{_f(sim['clearance_time_s'])} s</b>"
        else:
            clr = (f"<font color='#DC3545'><b>INCOMPLETE EVACUATION – {sim['evacuated']} of {sim['population']} evacuated.</b> "
                   f"No total clearance time is given; the last evacuated person arrives at "
                   f"{_f(sim.get('evacuated_clearance_time_s'))} s ({sim.get('stranded_persons', 0)} stranded, "
                   f"{sim.get('not_finished_persons', 0)} not finished)</font>")
        S.append(Paragraph(f"Model: {sim['model']}. Simulation {sim['id']} (same model version as run {run['id']}). "
                           f"Population {sim['population']}, evacuated {sim['evacuated']}. {clr} "
                           f"(maximum individual free-flow time {_f(sim['free_flow_max_s'])} s).", BODY))
        rows = [["Location", "Persons", "Free-flow (s)", "Congested mean (s)", "Congested last (s)", "Congestion delay (s)"]]
        for l in sim["locations"]:
            rows.append([l["name"], l["personnel"], _f(l.get("free_flow_total_s")), _f(l.get("congested_mean_s")),
                         _f(l.get("congested_max_s")), _f(l.get("congestion_delay_s"))])
        S.append(_table(rows))
        rows = [["Segment", "Type", "Eff. width (m)", "Capacity (p/s)", "Persons", "Max queue", "Mean wait (s)"]]
        for b in sim["bottlenecks"][:15]:
            rows.append([b["edge_id"] + (f" / door {b['door']}" if b["door"] else ""), b["kind"], _f(b["effective_width_m"], 2),
                         _f(b["capacity_pps"], 2), b["persons"], b["max_queue"], _f(b["mean_wait_s"])])
        S += [Spacer(1, 3), Paragraph("Bottlenecks (ranked by total waiting time)", H2), _table(rows)]
        rows = [["Destination", "Assigned", "Arrived", "Capacity", "Remaining", "Utilisation", "Capacity reached (s)"]]
        for dd in sim.get("destinations", []):
            rows.append([dd["name"], dd.get("assigned", "–"), dd["persons"], _f(dd.get("capacity"), 0),
                         _f(dd.get("remaining_capacity"), 0), _f(dd.get("utilisation_pct"), 1, " %"),
                         _f(dd.get("capacity_reached_at_s"))])
        S += [Spacer(1, 3), Paragraph("Muster point capacity", H2), _table(rows)]
        for w in sim["warnings"][:10]:
            S.append(Paragraph("• " + w, SMALL))
    else:
        S.append(Paragraph("Population congestion modelling was not performed for this revision.", BODY))
    H("Alternative Escape Route Analysis")
    S.append(Paragraph("Routes here are counted as independent when they share no segment. Routes that share no junction "
                       "are counted in the Escape Route Analysis section; a junction both routes pass through is a single point of failure.", SMALL))
    rows = [["Location", "Routes, no shared segment", "Primary (m / s)", "Alternatives (dest, m, s, overlap)", "Critical segment(s)"]]
    for r in res:
        alts = "; ".join(f"{a['destination_name']}: {a['distance_m']:.0f} m / {a['total_time_s']:.0f} s ({a['overlap_with_primary'] * 100:.0f}%)"
                         for a in r.get("alternatives", [])) or "none"
        rows.append([r["name"], r["independent_routes"] if r["independent_routes"] < 99 else "≥2",
                     f"{_f(r.get('distance_m'), 0)} / {_f(r.get('total_time_s'), 0)}", alts, ", ".join(r["critical_edges"]) or "–"])
    S.append(_table(rows, [32 * mm, 20 * mm, 22 * mm, 72 * mm, 34 * mm]))
    pd_rows = [["Location"] + [t.name for t in m.destinations]]
    for r in res:
        pdm = {x["destination_id"]: x for x in r.get("per_destination", [])}
        pd_rows.append([r["name"]] + [(f"{pdm[t.id]['distance_m']:.0f} m / {pdm[t.id]['total_time_s']:.0f} s" if t.id in pdm and pdm[t.id]["reachable"] else "not reachable") for t in m.destinations])
    S += [Spacer(1, 3), Paragraph("Primary / secondary destination comparison", H2), _table(pd_rows)]
    if run["overrides"]["closed_edges"] or run["overrides"]["unavailable_destinations"]:
        S.append(Paragraph(f"Closure scenario: closed segments {run['overrides']['closed_edges']}, unavailable destinations "
                           f"{run['overrides']['unavailable_destinations']}.", BODY))
    ea = run.get("escape_analysis")
    H("Escape Route Analysis and Acceptance Criteria")
    if ea:
        for t in (ea["definitions"]["criteria"], "Dead end: " + ea["definitions"]["dead_end"],
                  "Common path of travel: " + ea["definitions"]["common_path"],
                  "Single point of failure: " + ea["definitions"]["single_point_of_failure"],
                  "Area worst case: " + ea["definitions"]["farthest_point"]):
            S.append(Paragraph(t, SMALL))
        if ea["criteria_sets"]:
            rows = [["Criteria set", "Time (s)", "Dist. (m)", "Dead end (m)", "Common path (m)", "Indep. routes",
                     "Width (m)", "Door (m)", "Ladder", "Basis"]]
            for c_ in ea["criteria_sets"]:
                rows.append([Paragraph(c_["name"], CELL), _f(c_["max_travel_time_s"], 0), _f(c_["max_distance_m"], 0),
                             _f(c_["max_dead_end_m"], 0), _f(c_["max_common_path_m"], 0),
                             c_["min_independent_routes"] or "–", _f(c_["min_route_width_m"], 2),
                             _f(c_["min_door_width_m"], 2), "yes" if c_["allow_ladder"] else "no",
                             Paragraph(c_["basis"], CELL)])
            S += [Spacer(1, 2), Paragraph("Acceptance criteria sets (user inputs)", H2),
                  _table(rows, [30 * mm, 12 * mm, 12 * mm, 14 * mm, 16 * mm, 13 * mm, 12 * mm, 12 * mm, 11 * mm, 48 * mm])]
        rows = [["Location", "Verdict", "Common path (m)", "Dead end (m)", "Indep. routes", "Reason(s)"]]
        for r in res:
            a_, e_ = r.get("assessment") or {}, r.get("escape") or {}
            rows.append([Paragraph(f"{r['location_id']} {r['name']}", CELL), (a_.get("verdict") or "").replace("_", " ").upper(),
                         _f(e_.get("common_path_m")), _f(e_.get("dead_end_m")), e_.get("node_independent_routes", "–"),
                         Paragraph("<br/>".join(a_.get("reasons", [])) + (f"<br/><i>{a_['criteria_name']} – {a_['criteria_source']}</i>"
                                   if a_.get("criteria_name") else ""), CELL)])
        S += [Spacer(1, 2), Paragraph("Pass / fail per location", H2),
              _table(rows, [32 * mm, 16 * mm, 18 * mm, 16 * mm, 14 * mm, 84 * mm])]
        if ea["areas"]:
            rows = [["Area", "Farthest point", "Time (s)", "Dist. (m)", "Verdict", "Reason(s)"]]
            for a_ in ea["areas"]:
                w_ = a_.get("worst") or {}
                wp = a_.get("worst_point") or {}
                rows.append([Paragraph(f"{a_['area_id']} {a_['name']} ({a_['category'].replace('_', ' ')}, {a_['level']})", CELL),
                             Paragraph(f"{wp.get('source', '–')} at {_f(wp['xy'][0] * mpu)}, {_f(wp['xy'][1] * mpu)} m"
                                       if wp else (a_.get("problem") or "none"), CELL),
                             _f(w_.get("total_time_s")), _f(w_.get("distance_m")),
                             a_["assessment"]["verdict"].replace("_", " ").upper(),
                             Paragraph("<br/>".join(a_["assessment"]["reasons"]), CELL)])
            S += [Spacer(1, 2), Paragraph("Areas – farthest credible occupied point", H2),
                  _table(rows, [34 * mm, 30 * mm, 14 * mm, 14 * mm, 16 * mm, 72 * mm])]
        if ea["dead_ends"]:
            rows = [["ID", "Tip", "Branch point", "Length (m)", "Segments", "Occupied by"]]
            for b in ea["dead_ends"]:
                rows.append([b["id"], Paragraph(b["tip"], CELL), Paragraph(b["junction"], CELL), _f(b["length_m"]),
                             " ".join(b["segments"]),
                             Paragraph(", ".join(f"{o['id']} ({o['distance_to_junction_m']:.1f} m)" for o in b["occupied_by"]) or "–", CELL)])
            S += [Spacer(1, 2), Paragraph("Dead ends", H2), _table(rows, [14 * mm, 40 * mm, 34 * mm, 18 * mm, 30 * mm, 44 * mm])]
        if ea["single_points_of_failure"]:
            rows = [["Item", "Type", "Routes depending on it", "Persons"]]
            for x in ea["single_points_of_failure"]:
                rows.append([f"{x['kind']} {x['id']}", x["type"].replace("_", " "), Paragraph(", ".join(x["used_by"]), CELL),
                             x["personnel"]])
            S += [Spacer(1, 2), Paragraph("Single points of failure (loss leaves no route)", H2),
                  _table(rows, [30 * mm, 30 * mm, 100 * mm, 20 * mm])]
    else:
        S.append(Paragraph("Escape route analysis was not run for this calculation.", BODY))
    H("Critical Locations")
    crit = [r for r in res if r["status"] != "ok" or r["single_route_dependent"] or "provisional" in r["flags"]]
    if crit:
        rows = [["Location", "Personnel", "Issue(s)"]]
        for r in crit:
            rows.append([r["name"], r["personnel"], Paragraph("<br/>".join(r["warnings"]) or _status_label(r), CELL)])
        S.append(_table(rows, [45 * mm, 20 * mm, 115 * mm]))
    else:
        S.append(Paragraph("No critical locations identified for the configured criteria.", BODY))
    H("Escape Route Heatmap")
    if hm:
        try:
            img, z = render.base_image(ctx["pdf_path"], d.page_index)
            render.draw_heatmap(img, hm, m, z)
            S.append(_img(render.to_jpeg(img)))
            if hm.get("provisional"):
                S.append(Paragraph("<font color='#DC3545'><b>PROVISIONAL</b> – the heatmap includes unverified route "
                                   "segments.</font>", SMALL))
            S.append(Paragraph("Bands (visualisation only, not acceptance limits): " + ", ".join(
                f"<font color='{b['color']}'>■</font> {b['label']}" for b in hm["bands"]) + ". Values exist only on the "
                "verified route network; open or non-walkable areas are not coloured.", SMALL))
        except Exception as e:  # pragma: no cover
            S.append(Paragraph(f"(heatmap unavailable: {e})", SMALL))
    else:
        S.append(Paragraph("Heatmap not available (calibration not confirmed).", BODY))
    H("Drawing Revision Comparison")
    if cmp:
        S.append(Paragraph(f"Rev {cmp['base']['revision_label']} ({cmp['base']['filename']}) compared with Rev "
                           f"{cmp['revised']['revision_label']} ({cmp['revised']['filename']}). Registration: "
                           f"{cmp['visual']['registration']['method']} (quality {cmp['visual']['registration']['quality']}).", BODY))
        if ctx.get("comparison_png") and ctx.get("comparison_base_pdf"):
            jpg = render.comparison_image(ctx["comparison_base_pdf"], ctx.get("comparison_base_page", 0), ctx["comparison_png"])
            if jpg:
                S.append(_img(jpg))
                col = cmp["colors"]
                S.append(Paragraph(f"<font color='{col['added']}'>■</font> new geometry  <font color='{col['removed']}'>■</font> removed  "
                                   f"<font color='{col['modified']}'>■</font> modified  <font color='{col['unchanged']}'>■</font> unchanged", SMALL))
        ns = cmp["network"]["summary"]
        S.append(Paragraph(f"Route network: {ns['added']} segments added, {ns['removed']} removed, {ns['modified']} modified, "
                           f"{ns['unchanged']} unchanged.", BODY))
        rows = [["Element", "ID", "Change", "Detail"]]
        for e in cmp["network"]["edges"]:
            if e["cls"] != "unchanged":
                rows.append(["segment", e["id"], e["cls"], f"{e['kind']} {', '.join(e.get('changes', []))}"])
        for z in cmp["network"]["zones"]:
            rows.append(["zone", z["id"], z["cls"], f"{z['kind']} {z['label']}"])
        for t in cmp["network"]["destinations"]:
            if t["cls"] != "unchanged":
                rows.append(["destination", t["id"], t["cls"], ", ".join(t.get("changes", []))])
        if len(rows) > 1:
            S.append(_table(rows, [25 * mm, 25 * mm, 22 * mm, 108 * mm]))
    else:
        S.append(Paragraph("No revision comparison available for this drawing.", BODY))
    H("Before-and-After Calculation Results")
    if cmp:
        rows = [["Location", "Prev. dist (m)", "Rev. dist (m)", "Prev. time (s)", "Rev. time (s)", "Δ (s)", "Δ %", "Reason(s)"]]
        for r in cmp["results"]["rows"]:
            rows.append([r["name"], _f(r.get("previous_distance_m")), _f(r.get("revised_distance_m")), _f(r.get("previous_time_s")),
                         _f(r.get("revised_time_s")), _f(r.get("delta_time_s")), _f(r.get("pct_change"), 1),
                         Paragraph("; ".join(r["reasons"]) or r["impact"], CELL)])
        S.append(_table(rows, [28 * mm, 16 * mm, 16 * mm, 16 * mm, 16 * mm, 13 * mm, 12 * mm, 63 * mm]))
    else:
        S.append(Paragraph("Not applicable.", BODY))
    for sr in ctx.get("scenario_runs") or []:
        H(f"Hazard Scenario – {sr['scenario']['name']}")
        sc, ss_ = sr["scenario"], sr["summary"]
        if sr.get("provisional"):
            S.append(Paragraph("<font color='#DC3545'><b>PROVISIONAL</b> – based on unverified geometry or a drawing "
                               "that has not been checked.</font>", BODY))
        S.append(_kv([
            ("Scenario run / record hash", f"{sr['id']} / {sr.get('content_hash') or '–'}"),
            ("Release time / weather / wind", f"{sc['release_time_s']:g} s / {sc.get('weather') or '–'} / "
             + (f"from {sc['wind_from_deg']:g}°" if sc.get("wind_from_deg") is not None else "–")
             + (f" {sc['wind_label']}" if sc.get("wind_label") else "")),
            ("Time-dependent", "yes" if sc["time_dependent"] else "no – worst-case envelope from the release"),
            ("Source files", ", ".join(sc.get("source_files") or []) or "–"),
            ("Impairment limits (user inputs)", "; ".join(
                f"{b['hazard_type']}: {b['note']}" for b in sr["hazard"]["basis"]) or "none entered"),
            ("Result", f"{ss_['unaffected']} unaffected, {ss_['rerouted']} rerouted, {ss_['no_viable_route']} without "
                       f"a viable route; {ss_['below_margin']} below the ASET/RSET margin"),
            ("ASET basis", "arrival – margin = least time by which people clear each point of their route before "
             "it is impaired; ASET = RSET + margin (strict margin shown alongside)"
             if ss_.get("aset_basis", "arrival") == "arrival" else
             "strict – ASET = first impairment of the location or any point of its route, even behind the person "
             "(arrival-based margin shown alongside)"),
            ("Clearance with congestion", f"{ss_['clearance_time_s']} s" if ss_.get("clearance_time_s") is not None
             else "not given"),
        ]))
        rows = [["Location", "Persons", "Normal (s)", "Scenario (s)", "Incr. (s)", "Status", "Destination"]]
        for r in sr["locations"]:
            rows.append([Paragraph(r["name"], CELL), r["personnel"], _f(r.get("normal_time_s")),
                         _f(r.get("scenario_time_s")), _f(r.get("increase_s")), r["scenario_status"],
                         Paragraph(r.get("scenario_destination") or (r.get("reason") or "–"), CELL)])
        S += [Spacer(1, 3), _table(rows, [34 * mm, 14 * mm, 18 * mm, 18 * mm, 14 * mm, 28 * mm, 54 * mm])]
        strict = ss_.get("aset_basis", "arrival") == "strict"
        other = "Arrival m." if strict else "Strict m."
        rows = [["Location", "Detect.", "Alarm", "Pre-mov.", "Travel", "Delays", "Congest.", "RSET", "ASET", "Margin",
                 other, "Status"]]
        for r in sr["locations"]:
            b = r.get("rset") or {}
            om = r.get("margin_arrival_s") if strict else r.get("margin_strict_s")
            rows.append([Paragraph(r["name"], CELL), _f(b.get("detection_s")), _f(b.get("alarm_s")),
                         _f((b.get("pre_movement_s") or 0) + (b.get("other_allowances_s") or 0) + (b.get("start_delay_s") or 0))
                         if b else "–",
                         _f(b.get("travel_s")), _f(b.get("route_delays_s")), _f(b.get("congestion_s")),
                         _f(b.get("rset_s")), _f(r.get("aset_s")) if r.get("aset_s") is not None else "not reached",
                         _f(r.get("margin_s")), _f(om), r["aset_status"]])
        S += [Spacer(1, 3), Paragraph("ASET / RSET (seconds from the start of the event; ASET basis: "
                                      + ("strict" if strict else "arrival") + ")", H2),
              _table(rows, [28 * mm, 11 * mm, 11 * mm, 13 * mm, 12 * mm, 12 * mm, 13 * mm, 13 * mm, 15 * mm, 13 * mm,
                            15 * mm, 24 * mm])]
        rows = [["Destination", "Impaired at (s)", "Usable", "Wind", "Persons N/S", "Capacity"]]
        for dd in sr["destinations"]:
            rows.append([dd["name"], _f(dd.get("impaired_s")) if dd.get("impaired_s") is not None else "not reached",
                         "yes" if dd["usable"] else "NO", dd.get("wind") or "–",
                         f"{dd['persons_normal']} / {dd['persons_scenario']}", dd.get("capacity") or "–"])
        S += [Spacer(1, 3), _table(rows, [45 * mm, 25 * mm, 15 * mm, 22 * mm, 40 * mm, 20 * mm])]
        for w in sr.get("warnings", [])[:12]:
            S.append(Paragraph("• " + w, SMALL))
        for a in sr.get("assumptions", []):
            S.append(Paragraph("– " + a, SMALL))
    unc = ctx.get("uncertainty")
    if unc:
        H("Uncertainty and Sensitivity")
        inp = unc["inputs"]
        cl = unc["clearance"]
        S.append(_kv([
            ("Uncertainty run / record hash", f"{unc['id']} / {unc.get('content_hash') or '–'}"),
            ("Runs / crowd simulations / seed", f"{inp['iterations']} / {inp['clearance_iterations']} / {inp['seed']}"),
            ("Scenario", (unc.get("scenario") or {}).get("name") or "normal conditions"),
            ("Walking-speed factor", inp["speed_factor"]),
            ("Pre-movement", "; ".join(f"{x['category']}: {x['distribution']}" for x in inp["pre_movement"]) or "not sampled"),
            ("Head count variation", f"± {inp['people_variation_pct']:g} %"),
            ("Clearance P50 / P90 / P95", f"{cl.get('p50')} / {cl.get('p90')} / {cl.get('p95')} s "
                                          f"(deterministic {cl.get('deterministic_s')} s)"),
        ]))
        rows = [["Location", "Deterministic (s)", "P50", "P90", "P95", "No route (%)"]]
        for r in unc["individual"]:
            rows.append([Paragraph(r["name"], CELL), _f(r.get("deterministic_s")), _f(r.get("p50")), _f(r.get("p90")),
                         _f(r.get("p95")), _f(r.get("no_viable_route_pct"))])
        S += [Spacer(1, 3), _table(rows, [50 * mm, 26 * mm, 20 * mm, 20 * mm, 20 * mm, 30 * mm])]
        if unc.get("sensitivity"):
            rows = [["Input (± %)", "Max ind. low/high", "Clearance low/high", "Swing (s)"]]
            for r in unc["sensitivity"]:
                rows.append([f"{r['input']} (± {r['change_pct']:g})",
                             f"{_f(r.get('low_max_individual_s'))} / {_f(r.get('high_max_individual_s'))}",
                             f"{_f(r.get('low_clearance_s'))} / {_f(r.get('high_clearance_s'))}",
                             _f(r.get("clearance_swing_s"))])
            S += [Spacer(1, 3), Paragraph("One-at-a-time sensitivity", H2),
                  _table(rows, [50 * mm, 45 * mm, 45 * mm, 25 * mm])]
        for w in unc.get("warnings", [])[:8]:
            S.append(Paragraph("• " + w, SMALL))
    H("Calculation Input Register")
    S.append(Paragraph("Every input used by the calculation run. EVAQ defaults are engineering starting values, not "
                       "regulatory criteria: confirm each in the basis of design.", SMALL))
    S.append(_table(C.input_register(ctx), [12 * mm, 52 * mm, 46 * mm, 32 * mm, 38 * mm], font=6.5))
    H("Assumptions and References Register")
    S.append(_table(C.assumptions_register(ctx), [12 * mm, 135 * mm, 33 * mm]))
    S += [Spacer(1, 3), _table(C.references_register(ctx), [12 * mm, 60 * mm, 40 * mm, 16 * mm, 52 * mm])]
    H("Scenario Comparison Matrix")
    mx = C.scenario_matrix(ctx)
    if len(mx[0]) > 3:
        S.append(_table(mx, font=6.5))
    else:
        S.append(Paragraph("No hazard scenario or uncertainty run belongs to this calculation run.", BODY))
    H("Annotated Plot Plan")
    try:
        S.append(_img(render.to_jpeg(_decode(C.plan_png(ctx, dpi=150)), 2600)))
        S.append(Paragraph("Start points labelled with escape time and distance; squares are safe destinations.", SMALL))
    except Exception as e:  # pragma: no cover
        S.append(Paragraph(f"(plot plan unavailable: {e})", SMALL))
    H("Action Register")
    S.append(Paragraph("Engineer-entered actions, and report findings that no action answers yet.", SMALL))
    S.append(_table(C.action_register(ctx), [12 * mm, 80 * mm, 20 * mm, 16 * mm, 24 * mm, 28 * mm]))
    H("Engineering Observations")
    obs = []
    if sm["max_time_s"] is not None:
        worst = max((r for r in res if r.get("total_time_s") is not None), key=lambda r: r["total_time_s"])
        obs.append(f"The longest estimated individual escape time is {worst['total_time_s']:.0f} s from {worst['name']} "
                   f"to {worst['destination_name']} ({worst['distance_m']:.0f} m).")
    for r in res:
        if r["status"] in ("no_route", "not_connected", "invalid_start"):
            obs.append(f"{r['name']}: no viable escape route – {'; '.join(r['warnings'])}.")
        if "exceeds_criteria" in r["flags"]:
            obs.append(f"{r['name']} exceeds the project criterion ({r['total_time_s']:.0f} s).")
    if ea:
        nf = sum(1 for r in res if (r.get("assessment") or {}).get("verdict") == "fail")
        if nf:
            obs.append(f"{nf} location(s) fail the applied acceptance criteria (user inputs); reasons in the escape route "
                       "analysis section.")
        occ = [b for b in ea["dead_ends"] if b["occupied_by"]]
        if occ:
            obs.append(f"{len(occ)} occupied dead end(s): " + ", ".join(f"{b['id']} {b['length_m']:.0f} m" for b in occ) + ".")
        if ea["single_points_of_failure"]:
            top = ea["single_points_of_failure"][0]
            obs.append(f"Single point of failure used by most routes: {top['kind']} {top['id']} "
                       f"({len(top['used_by'])} route(s), {top['personnel']} persons).")
    if sm["single_route_dependent"]:
        obs.append(f"{sm['single_route_dependent']} location(s) rely on a single escape route; provision of an independent "
                   "alternative route should be reviewed.")
    if sim and sim.get("complete") is False:
        obs.append(f"The population simulation is INCOMPLETE: {sim['evacuated']} of {sim['population']} persons reach a "
                   "destination; no total clearance time can be stated until every person has a viable route.")
    if sim and sim.get("complete", True) and sim.get("clearance_time_s") and sim.get("free_flow_max_s"):
        obs.append(f"Population clearance time ({sim['clearance_time_s']:.0f} s) vs. longest free-flow time "
                   f"({sim['free_flow_max_s']:.0f} s) indicates the effect of congestion and bottlenecks.")
    if cmp:
        cs = cmp["results"]["summary"]
        obs.append(f"Revision impact: {cs['increased']} location(s) increased, {cs['decreased']} decreased, "
                   f"{cs['became_inaccessible']} became inaccessible; {cs['affected_personnel']} personnel affected.")
    for o in obs or ["No specific observations."]:
        S.append(Paragraph("• " + o, BODY))
    H("Limitations and Recommendations")
    for t in [
        "Results are only as accurate as the drawing calibration and the verified route network. Field verification of "
        "escape route availability, widths and obstructions is recommended.",
        "Individual travel times assume unimpeded movement at the configured speeds; congestion is addressed only where the "
        "population model has been run.",
        "Automatically detected or generated geometry is proposed only; any result using it is marked provisional.",
        "Movement speeds, delays and criteria are project inputs and should be agreed in the basis of design.",
        "Re-run the analysis after any layout revision; use the revision comparison to confirm acceptability of changes.",
    ]:
        S.append(Paragraph("• " + t, BODY))
    # audit trail
    S.append(PageBreak())
    S.append(Paragraph("Appendix – Calculation Audit Trail", H1))
    settings_hash = hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest()[:16]
    S.append(_kv([("Calculation engine", f"{run['engine']['name']} {run['engine']['version']}"), ("Run ID", run["id"]),
                  ("Run timestamp (UTC)", run["created_at"]), ("Drawing ID / revision", f"{d.id} / Rev {rev}"),
                  ("Run record hash (SHA-256)", run.get("content_hash") or "–"),
                  ("Model used for this report", basis.get("model_snapshot", "–")),
                  ("Simulation ID / record hash", f"{sim['id']} / {sim.get('content_hash') or '–'}" if sim else "not included"),
                  ("Model version / hash", f"{run['drawing'].get('model_version')} / {run['model_hash']}"),
                  ("Settings hash", settings_hash),
                  ("Segments used / excluded", f"{run['network']['segments_used']} / {len(run['network']['segments_excluded'])}"),
                  ("Proposed segments used", ", ".join(run["network"]["proposed_segments_used"]) or "none"),
                  ("Report snapshot (SHA-256)", meta["snapshot_hash"]),
                  ("Snapshot pinned at revision", meta["pinned_hash"] or "not an issued revision"),
                  ("Scenario runs / record hash", "; ".join(f"{a} / {b}" for a, b in meta["snapshot"]["scenario_runs"]) or "none"),
                  ("Uncertainty run / record hash", " / ".join(map(str, meta["snapshot"]["uncertainty"]))
                   if meta["snapshot"]["uncertainty"] else "none")]))
    rows = [["Location", "Start (page units)", "Destination (page units)", "Route segments"]]
    for r in res:
        rows.append([r["location_id"], f"{r['start_xy'][0]:.1f}, {r['start_xy'][1]:.1f}",
                     f"{r['destination_xy'][0]:.1f}, {r['destination_xy'][1]:.1f}" if r.get("destination_xy") else "–",
                     Paragraph(" → ".join(sg["edge_id"] for sg in r.get("segments", [])) or "–", CELL)])
    S += [Spacer(1, 3), _table(rows, [22 * mm, 30 * mm, 32 * mm, 96 * mm])]
    rows = [["Time (UTC)", "Action", "Detail"]]
    for a in ctx.get("audit", [])[:40]:
        rows.append([a["at"], a["action"], Paragraph(str(a.get("detail", ""))[:200], CELL)])
    S += [Spacer(1, 3), Paragraph("Project activity log (latest)", H2), _table(rows, [35 * mm, 35 * mm, 110 * mm])]
    doc.build(S, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
