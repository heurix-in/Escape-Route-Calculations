"""Phase 5: Word (.docx) calculation report with document control (python-docx)."""
from __future__ import annotations

import io
from datetime import datetime, timezone

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from .. import ENGINE_NAME, ENGINE_VERSION
from . import content as C


def _rgb(h: str) -> RGBColor:
    h = h.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _shade(cell, hex_color: str):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color.lstrip("#"))
    tcPr.append(shd)


def _field(par, instr: str):
    """Insert a Word field (PAGE, NUMPAGES) into a paragraph."""
    r = par.add_run()
    for tag, txt in (("begin", None), (None, instr), ("separate", None), (None, "1"), ("end", None)):
        if tag:
            el = OxmlElement("w:fldChar")
            el.set(qn("w:fldCharType"), tag)
            r._r.append(el)
        elif txt == instr:
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {instr} "
            r._r.append(el)
        else:
            t = OxmlElement("w:t")
            t.text = txt
            r._r.append(t)


def _cell_text(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:,.1f}"
    return str(v)


class _W:
    def __init__(self, meta: dict):
        self.meta = meta
        self.doc = Document()
        st = self.doc.styles["Normal"]
        st.font.name = "Calibri"
        st.font.size = Pt(9)
        for name, size in (("Heading 1", 14), ("Heading 2", 11), ("Title", 22)):
            s = self.doc.styles[name]
            s.font.color.rgb = _rgb(meta["primary"])
            s.font.size = Pt(size)
        sec = self.doc.sections[0]
        sec.page_height, sec.page_width = Mm(297), Mm(210)
        sec.left_margin = sec.right_margin = Mm(18)
        sec.top_margin, sec.bottom_margin = Mm(22), Mm(18)
        self.n = 0

    def h1(self, text):
        self.n += 1
        self.doc.add_heading(f"{self.n}. {text}", level=1)

    def h2(self, text):
        self.doc.add_heading(text, level=2)

    def p(self, text, bold=False, color=None, size=None, italic=False):
        par = self.doc.add_paragraph()
        r = par.add_run(text)
        r.bold, r.italic = bold, italic
        if color:
            r.font.color.rgb = _rgb(color)
        if size:
            r.font.size = Pt(size)
        return par

    def table(self, rows: list[list], widths_mm=None, header=True, font=7.5):
        if not rows:
            return
        t = self.doc.add_table(rows=len(rows), cols=len(rows[0]))
        t.style = "Table Grid"
        t.autofit = False
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                c = t.cell(i, j)
                c.text = ""
                run = c.paragraphs[0].add_run(_cell_text(v))
                run.font.size = Pt(font)
                if header and i == 0:
                    run.bold = True
                    run.font.color.rgb = RGBColor(255, 255, 255)
                    _shade(c, self.meta["accent"])
        if header:  # repeat the header row on every page
            trPr = t.rows[0]._tr.get_or_add_trPr()
            el = OxmlElement("w:tblHeader")
            el.set(qn("w:val"), "true")
            trPr.append(el)
        if widths_mm:
            for j, w in enumerate(widths_mm):
                for cell in t.columns[j].cells:
                    cell.width = Mm(w)
        self.doc.add_paragraph()
        return t

    def kv(self, pairs):
        self.table([[k, _cell_text(v)] for k, v in pairs], [55, 119], header=False, font=8)


def _header_footer(w: _W, ctx: dict):
    m = w.meta
    sec = w.doc.sections[0]
    hp = sec.header.paragraphs[0]
    if m["logo_path"]:
        try:
            hp.add_run().add_picture(m["logo_path"], height=Mm(9))
            hp.add_run("   ")
        except Exception:  # pragma: no cover – unreadable logo is skipped, not fatal
            pass
    r = hp.add_run(f"{m['company'] + '  |  ' if m['company'] else ''}{m['title']}")
    r.font.size = Pt(8)
    r.bold = True
    hp2 = sec.header.add_paragraph()
    r = hp2.add_run(f"{m['document_number']}  Rev {m['revision']}  –  {m['status_label']}")
    r.font.size = Pt(7.5)
    r.font.color.rgb = _rgb(m["primary"])
    fp = sec.footer.paragraphs[0]
    r = fp.add_run(f"{ctx['project'].info.project_number}  |  drawing Rev {ctx['report_basis']['revision_label']}  |  "
                   f"run {ctx['run']['id']}  |  snapshot {m['snapshot_hash'][:12]}  |  {ENGINE_NAME} {ENGINE_VERSION}"
                   + (f"  |  {m['footer_text']}" if m["footer_text"] else "") + "     Page ")
    r.font.size = Pt(7)
    _field(fp, "PAGE")
    fp.add_run(" of ").font.size = Pt(7)
    _field(fp, "NUMPAGES")


def build_docx(ctx: dict) -> bytes:
    meta = C.doc_meta(ctx)
    w = _W(meta)
    _header_footer(w, ctx)
    p, d, run = ctx["project"], ctx["drawing"], ctx["run"]
    sim = ctx.get("simulation")
    sm = run["summary"]
    any_prov = bool(sm.get("provisional")) or bool(sim and sim.get("provisional"))

    # ---- cover ----------------------------------------------------------------
    if meta["logo_path"]:
        try:
            w.doc.add_picture(meta["logo_path"], height=Mm(22))
        except Exception:  # pragma: no cover
            pass
    if meta["company"]:
        w.p(meta["company"], bold=True, size=13, color=meta["primary"])
    w.doc.add_paragraph(meta["title"], style="Title")
    w.p(f"{p.info.name} – {p.info.facility}".strip(" –"), size=12)
    w.kv([("Document number", meta["document_number"]), ("Revision", meta["revision"]),
          ("Purpose of issue", meta["purpose"]), ("Status", meta["status_label"]),
          ("Project / number", f"{p.info.name} / {p.info.project_number}"), ("Client", p.info.client),
          ("Plot plan", f"{d.meta.drawing_number or d.filename} Rev {ctx['report_basis']['revision_label']}"),
          ("Calculation run", f"{run['id']} ({run['created_at']})"),
          ("Snapshot reference", meta["snapshot_hash"]),
          ("Generated (UTC)", datetime.now(timezone.utc).isoformat(timespec="seconds"))])
    if not meta["issued"]:
        w.p("This document is not an approved issue. Do not use it as a final engineering result until it has been "
            "prepared, checked and approved.", bold=True, color="#DC3545")
    if any_prov:
        w.p("PROVISIONAL: some results depend on unverified geometry or an unconfirmed network connection.",
            bold=True, color="#DC3545")
    w.h2("Document approval")
    w.table(C.signoff_rows(meta), [25, 45, 40, 64])
    hist = C.revision_history(ctx)
    if len(hist) > 1:
        w.h2("Revision history")
        w.table(hist, [12, 40, 20, 34, 24, 24, 24])
    w.doc.add_page_break()

    # ---- body -----------------------------------------------------------------
    w.h1("Summary of Results")
    w.kv([("Starting locations / personnel", f"{sm['total_locations']} / {sm['total_personnel']}"),
          ("Valid routes / no viable route", f"{sm['valid_routes']} / {sm['no_route']}"),
          ("Maximum estimated escape time (s)", sm["max_time_s"]),
          ("Locations exceeding criteria", sm["exceeding_criteria"]),
          ("Single-route-dependent locations", sm["single_route_dependent"]),
          ("Provisional results", sm["provisional"]),
          ("Population clearance (s)", (sim.get("clearance_time_s") if sim.get("complete", True) else
                                        f"not given – {sim['evacuated']} of {sim['population']} evacuated") if sim
           else "simulation not included")])
    rows = [["ID", "Location", "Persons", "Destination", "Distance (m)", "Time (s)", "Status"]]
    for r in run["results"]:
        rows.append([r["location_id"], r["name"], r["personnel"], r.get("destination_name") or "–",
                     r.get("distance_m"), r.get("total_time_s"),
                     r["status"].replace("_", " ") + (" (provisional)" if "provisional" in r["flags"] else "")])
    w.table(rows, [12, 40, 14, 36, 20, 18, 34])

    w.h1("Calculation Input Register")
    w.p("Every input used by the calculation run, with its value and whether it is a project input or an EVAQ "
        "default. EVAQ defaults are engineering starting values, not regulatory criteria: confirm each in the "
        "basis of design.", italic=True)
    w.table(C.input_register(ctx), [12, 52, 40, 30, 40], font=6.5)

    w.h1("Assumptions and References")
    w.h2("Assumptions")
    w.table(C.assumptions_register(ctx), [12, 130, 32])
    w.h2("References")
    w.table(C.references_register(ctx), [12, 60, 40, 16, 46])

    w.h1("Annotated Plot Plan")
    try:
        img = C.plan_png(ctx, dpi=150)
        w.doc.add_picture(io.BytesIO(img), width=Mm(174))
        w.p("Start points are labelled with their escape time and distance; squares are safe destinations. A "
            "high-resolution copy is available from the plot plan export.", italic=True, size=7.5)
    except Exception as e:  # pragma: no cover
        w.p(f"(plot plan unavailable: {e})")

    mx = C.scenario_matrix(ctx)
    w.h1("Scenario Comparison Matrix")
    if len(mx[0]) > 3:
        w.p("Escape time under normal conditions and in each hazard scenario; margin is ASET minus RSET on the "
            "scenario's ASET basis. Negative margins and missing routes are listed in the action register.", italic=True)
        w.table(mx, font=6.5)
    else:
        w.p("No hazard scenario or uncertainty run belongs to this calculation run.")

    w.h1("Sensitivity")
    sens = C.sensitivity_rows(ctx)
    unc = ctx.get("uncertainty")
    if unc:
        cl = unc["clearance"]
        w.p(f"Uncertainty run {unc['id']}: {unc['inputs']['iterations']} runs, seed {unc['inputs']['seed']}. "
            f"Clearance P50 / P90 / P95: {cl.get('p50')} / {cl.get('p90')} / {cl.get('p95')} s "
            f"(deterministic {cl.get('deterministic_s')} s).")
    if sens:
        w.table(sens, [40, 18, 40, 40, 30])
    elif not unc:
        w.p("No uncertainty or sensitivity run belongs to this calculation run.")

    w.h1("Action Register")
    w.p("Engineer-entered actions, and report findings that no action answers yet.", italic=True)
    w.table(C.action_register(ctx), [12, 82, 22, 18, 22, 22], font=7)

    w.h1("Limitations")
    for t in ("Results are only as accurate as the drawing calibration and the verified route network; field "
              "verification of route availability, widths and obstructions is recommended.",
              "Speeds, delays and criteria are project inputs and must be agreed in the basis of design.",
              "Automatically detected or generated geometry is proposed only; results that use it are provisional.",
              "This report makes no claim of compliance with any standard and has not been independently validated."):
        w.doc.add_paragraph(t, style="List Bullet")

    # ---- appendices -------------------------------------------------------------
    w.doc.add_page_break()
    w.doc.add_heading("Appendix A – Route Calculation Sheets", level=1)
    for sh in C.route_sheets(ctx):
        w.h2(sh["title"])
        w.kv(sh["head"])
        if len(sh["rows"]) > 1:
            w.table(sh["rows"], [8, 22, 16, 22, 16, 20, 22, 22, 26], font=7)
        for c in sh["check"]:
            w.p(c, size=8)
    w.doc.add_heading("Appendix B – Snapshot Reference", level=1)
    snap = meta["snapshot"]
    w.kv([("Snapshot hash (SHA-256)", meta["snapshot_hash"]),
          ("Pinned at revision", meta["pinned_hash"] or "not an issued revision"),
          ("Drawing / revision", f"{snap['drawing_id']} / Rev {snap['drawing_revision']}"),
          ("Calculation run / record hash", f"{snap['run_id']} / {snap['run_content_hash']}"),
          ("Model hash / settings hash", f"{snap['model_hash']} / {snap['settings_hash']}"),
          ("Simulation", " / ".join(map(str, snap["simulation"])) if snap["simulation"] else "not included"),
          ("Scenario runs", "; ".join(f"{a} / {b}" for a, b in snap["scenario_runs"]) or "none"),
          ("Uncertainty run", " / ".join(map(str, snap["uncertainty"])) if snap["uncertainty"] else "none"),
          ("Revision comparison", " / ".join(map(str, snap["comparison"])) if snap["comparison"] else "none"),
          ("Calculation engine", f"{run['engine']['name']} {run['engine']['version']}")])
    w.p("Records are stored with their SHA-256 content hash. A report revision can be regenerated only while every "
        "pinned record still matches its hash.", italic=True, size=7.5)
    buf = io.BytesIO()
    w.doc.save(buf)
    return buf.getvalue()
