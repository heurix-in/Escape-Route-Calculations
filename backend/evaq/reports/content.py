"""Phase 5: report content shared by the Word, PDF and Excel exports.

Every function here reads only the report context built by ``main._report_ctx`` (one stored calculation run and
the records that belong to it) plus the project's document control record. Nothing is recalculated.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from pydantic import BaseModel

from ..models import DocumentControl, ReportRevision, Settings

COSMETIC = ("heat_bands", "diff_colors")
DEFAULT_NOTE = "EVAQ default – confirm in the basis of design"


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


# ---------------------------------------------------------------------------
# Snapshot (what a report revision is pinned to)
# ---------------------------------------------------------------------------

def snapshot_of(ctx: dict) -> dict:
    run, sim, cmp, unc = ctx["run"], ctx.get("simulation"), ctx.get("comparison"), ctx.get("uncertainty")
    return {
        "drawing_id": ctx["drawing"].id,
        "drawing_revision": ctx["report_basis"]["revision_label"],
        "run_id": run["id"],
        "run_content_hash": run.get("content_hash"),
        "model_hash": run["model_hash"],
        "settings_hash": _h(run["settings"])[:16],
        "simulation": [sim["id"], sim.get("content_hash")] if sim else None,
        "scenario_runs": [[r["id"], r.get("content_hash")] for r in ctx.get("scenario_runs") or []],
        "uncertainty": [unc["id"], unc.get("content_hash")] if unc else None,
        "comparison": [cmp["id"], _h(cmp.get("results"))[:16]] if cmp else None,
    }


def snapshot_hash(snap: dict) -> str:
    return _h(snap)


# ---------------------------------------------------------------------------
# Document block
# ---------------------------------------------------------------------------

def doc_meta(ctx: dict) -> dict:
    dc: DocumentControl = ctx.get("document_control") or DocumentControl()
    rev: Optional[ReportRevision] = ctx.get("report_revision")
    p = ctx["project"]
    issued = rev is not None
    status = rev.status if rev else "draft"
    snap = snapshot_of(ctx)
    return dict(
        title=dc.document_title or "Escape Route and Evacuation Time Analysis",
        document_number=dc.document_number or "(no document number)",
        revision=rev.revision if rev else "DRAFT",
        purpose=rev.purpose if rev else "Working copy – not an issued revision",
        status=status,
        status_label={"draft": "DRAFT – NOT ISSUED" if not issued else "DRAFT – awaiting preparer",
                      "prepared": "PREPARED – awaiting check", "checked": "CHECKED – awaiting approval",
                      "approved": "APPROVED", "superseded": "SUPERSEDED"}[status],
        issued=issued and status == "approved",
        company=dc.branding.company_name or p.info.client or "",
        primary=dc.branding.primary_color, accent=dc.branding.accent_color,
        footer_text=dc.branding.footer_text,
        logo_path=ctx.get("logo_path"),
        prepared=rev.prepared if rev else None, checked=rev.checked if rev else None,
        approved=rev.approved if rev else None,
        snapshot=snap, snapshot_hash=snapshot_hash(snap),
        pinned_hash=rev.snapshot_hash if rev else None,
    )


def signoff_rows(meta: dict) -> list[list]:
    rows = [["Step", "Name", "Date (UTC)", "Comment"]]
    for step, key in (("Prepared", "prepared"), ("Checked", "checked"), ("Approved", "approved")):
        s = meta[key]
        rows.append([step, s.name if s else "–", s.at if s else "–", (s.comment if s else "") or "–"])
    return rows


def revision_history(ctx: dict) -> list[list]:
    dc: DocumentControl = ctx.get("document_control") or DocumentControl()
    rows = [["Rev", "Purpose", "Status", "Drawing rev / run", "Prepared", "Checked", "Approved"]]
    for r in dc.revisions:
        rows.append([r.revision, r.purpose, r.status, f"{r.snapshot.get('drawing_revision', '–')} / {r.run_id}",
                     _so(r.prepared), _so(r.checked), _so(r.approved)])
    return rows


def _so(s) -> str:
    return f"{s.name} {s.at[:10]}" if s else "–"


# ---------------------------------------------------------------------------
# Calculation input register
# ---------------------------------------------------------------------------

def _descr(model_cls, path: list[str]) -> str:
    cls = model_cls
    f = None
    for part in path:
        if not (isinstance(cls, type) and issubclass(cls, BaseModel)) or part not in cls.model_fields:
            return ""
        f = cls.model_fields[part]
        cls = f.annotation
    return (f.description or "") if f else ""


def _flatten(prefix, v, out):
    if isinstance(v, dict) and v and all(isinstance(k, str) for k in v):
        for k, x in v.items():
            _flatten(prefix + [k], x, out)
    else:
        out.append((prefix, v))


def _val(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str)[:160] if v else "none"
    return str(v)


def input_register(ctx: dict) -> list[list]:
    """Every calculation input with its value, and whether it is a project input or an EVAQ default."""
    run = ctx["run"]
    s = run["settings"]
    default = Settings().model_dump()
    rows = [["ID", "Input", "Value", "Source", "Description"]]
    n = 0

    def add(name, value, source, descr=""):
        nonlocal n
        n += 1
        rows.append([f"I{n:03d}", name, _val(value), source, descr])

    c = run["calibration"]
    add("Scale – metres per page unit", round(c["metres_per_unit"], 6), f"calibration ({c['method']}, {c['status']})", c.get("note") or "")
    if c.get("known_distance_m"):
        add("Scale – reference distance", f"{c.get('measured_units')} units = {c['known_distance_m']} m", "engineer entry")
    for pid_, sp in s["speed_profiles"].items():
        dsp = default["speed_profiles"].get(pid_)
        add(f"Walking speed – {sp['name']}",
            f"{sp['horizontal']} / {sp['stair_up']} / {sp['stair_down']} / {sp['ladder'] if sp['ladder'] else 'no ladder'}"
            f" / {sp.get('ramp')} m/s", DEFAULT_NOTE if dsp == sp else "project input",
            "horizontal / stair up / stair down / ladder / ramp")
    flat: list = []
    for k, v in s.items():
        if k in COSMETIC or k == "speed_profiles":
            continue
        _flatten([k], v, flat)
    dflat = {}
    for k, v in default.items():
        tmp: list = []
        _flatten([k], v, tmp)
        for p_, x in tmp:
            dflat[".".join(p_)] = x
    for path, v in flat:
        key = ".".join(path)
        same = key in dflat and dflat[key] == v
        src = DEFAULT_NOTE if same else ("project input" if key in dflat else "project input (added)")
        add(key, v, src, _descr(Settings, path))
    m = ctx["model"]
    for l in m.locations:
        add(f"Location {l.id} {l.name}", f"{l.personnel} persons, {l.category}, level {l.level}"
            + (f", start delay {l.start_delay_s} s" if l.start_delay_s else ""), "engineer entry (model)")
    for t in m.destinations:
        add(f"Destination {t.id} {t.name}", f"{t.category}, capacity {t.capacity or '–'}, "
            f"{'available' if t.available else 'NOT available'}", "engineer entry (model)")
    for sr in ctx.get("scenario_runs") or []:
        sc = sr["scenario"]
        add(f"Scenario '{sc['name']}' – release time", f"{sc['release_time_s']} s", "scenario input")
        for b in sr["hazard"]["basis"]:
            add(f"Scenario '{sc['name']}' – {b['hazard_type']} limit", b["note"], "scenario input")
        for f_ in sc.get("source_files") or []:
            add(f"Scenario '{sc['name']}' – source file", f_, "imported consequence data")
    unc = ctx.get("uncertainty")
    if unc:
        inp = unc["inputs"]
        add("Uncertainty – runs / seed", f"{inp['iterations']} / {inp['seed']}", "uncertainty input")
        add("Uncertainty – walking speed factor", inp["speed_factor"], "uncertainty input")
        for x in inp.get("pre_movement") or []:
            add(f"Uncertainty – pre-movement {x['category']}", x["distribution"], "uncertainty input")
        add("Uncertainty – head count variation", f"± {inp['people_variation_pct']} %", "uncertainty input")
    return rows


# ---------------------------------------------------------------------------
# Assumptions and references
# ---------------------------------------------------------------------------

def assumptions_register(ctx: dict) -> list[list]:
    dc: DocumentControl = ctx.get("document_control") or DocumentControl()
    rows = [["ID", "Assumption", "Source"]]
    n = 0
    for a in dc.assumptions:
        n += 1
        rows.append([f"A{n:02d}", a, "engineer"])
    for a in ctx["run"]["assumptions"]:
        n += 1
        rows.append([f"A{n:02d}", a, "EVAQ calculation run"])
    for sr in ctx.get("scenario_runs") or []:
        for a in sr.get("assumptions", []):
            n += 1
            rows.append([f"A{n:02d}", a, f"scenario '{sr['scenario']['name']}'"])
    return rows


def references_register(ctx: dict) -> list[list]:
    dc: DocumentControl = ctx.get("document_control") or DocumentControl()
    d = ctx["drawing"]
    rows = [["ID", "Title", "Document number", "Revision", "Note"]]
    rows.append(["R00", d.meta.title or d.filename, d.meta.drawing_number or d.filename,
                 ctx["report_basis"]["revision_label"], "plot plan used for this calculation"])
    for r in dc.references:
        rows.append([r.id, r.title, r.document_number, r.revision, r.note])
    return rows


# ---------------------------------------------------------------------------
# Per-route calculation sheets
# ---------------------------------------------------------------------------

def route_sheets(ctx: dict) -> list[dict]:
    run = ctx["run"]
    crit = run["settings"]["criteria"]
    locs = {l.id: l for l in ctx["model"].locations}
    out = []
    for r in run["results"]:
        l = locs.get(r["location_id"])
        head = [
            ("Location", f"{r['location_id']} {r['name']}"),
            ("Persons / category", f"{r['personnel']} / {l.category if l else '–'}"),
            ("Destination", r.get("destination_name") or "–"),
            ("Status", r["status"].replace("_", " ") + (" (PROVISIONAL)" if "provisional" in r["flags"] else "")),
        ]
        rows = [["#", "Segment", "Type", "Distance d (m)", "Rise h (m)", "Speed v (m/s)", "Walk d/v (s)",
                 "Vertical (s)", "Delay (s)"]]
        for sg in r.get("segments", []):
            rows.append([sg["seq"], sg["edge_id"], sg["kind"], round(sg["distance_m"], 2), round(sg["rise_m"], 2),
                         round(sg["speed_mps"], 2), round(sg["walk_time_s"], 1), round(sg["vertical_time_s"], 1),
                         round(sg["delay_s"], 1)])
        for pm in r.get("pre_movement", []):
            rows.append(["", pm["label"], "allowance", "", "", "", "", "", round(pm["seconds"], 1)])
        tot = None
        if r.get("total_time_s") is not None:
            tot = ["", "TOTAL", "", round(r["distance_m"], 2), "", "", round(r["walk_time_s"], 1),
                   round(r["vertical_time_s"], 1), round(r["additional_delay_s"], 1)]
            rows.append(tot)
        check = []
        if r.get("total_time_s") is not None:
            check.append(f"T = A + B + C = {r['walk_time_s']:.1f} + {r['vertical_time_s']:.1f} + "
                         f"{r['additional_delay_s']:.1f} = {r['total_time_s']:.1f} s")
            if crit.get("max_travel_time_s"):
                ok = r["total_time_s"] <= crit["max_travel_time_s"]
                check.append(f"Criterion T ≤ {crit['max_travel_time_s']:g} s: {'within' if ok else 'EXCEEDS'}")
            if crit.get("max_distance_m"):
                ok = r["distance_m"] <= crit["max_distance_m"]
                check.append(f"Criterion D ≤ {crit['max_distance_m']:g} m: {'within' if ok else 'EXCEEDS'}")
        a = r.get("assessment") or {}
        if a.get("verdict"):
            check.append(f"Escape analysis verdict: {a['verdict'].replace('_', ' ').upper()}"
                         + (f" – {'; '.join(a.get('reasons', []))}" if a.get("reasons") else ""))
        check += r.get("warnings", [])
        out.append(dict(id=r["location_id"], title=f"Calculation sheet {r['location_id']} – {r['name']}",
                        head=head, rows=rows, check=check))
    return out


# ---------------------------------------------------------------------------
# Scenario comparison matrix
# ---------------------------------------------------------------------------

def scenario_matrix(ctx: dict) -> list[list]:
    run = ctx["run"]
    srs = ctx.get("scenario_runs") or []
    unc = ctx.get("uncertainty")
    hdr = ["Location", "Persons", "Normal (s)"]
    if unc:
        hdr += ["P90 (s)"]
    for sr in srs:
        hdr += [f"{sr['scenario']['name']} (s)", f"{sr['scenario']['name']} margin (s)"]
    rows = [hdr]
    p90 = {r["location_id"]: r.get("p90") for r in (unc or {}).get("individual", [])} if unc else {}
    by = [{x["location_id"]: x for x in sr["locations"]} for sr in srs]
    for r in run["results"]:
        row: list[Any] = [f"{r['location_id']} {r['name']}", r["personnel"],
                          round(r["total_time_s"], 1) if r.get("total_time_s") is not None else "no route"]
        if unc:
            row.append(p90.get(r["location_id"], "–"))
        for b in by:
            x = b.get(r["location_id"])
            if not x:
                row += ["–", "–"]
                continue
            row.append(round(x["scenario_time_s"], 1) if x.get("scenario_time_s") is not None
                       else x["scenario_status"].replace("_", " "))
            row.append(round(x["margin_s"], 1) if x.get("margin_s") is not None else x["aset_status"].replace("_", " "))
        rows.append(row)
    return rows


def sensitivity_rows(ctx: dict) -> list[list]:
    unc = ctx.get("uncertainty")
    if not unc or not unc.get("sensitivity"):
        return []
    rows = [["Input", "Change (± %)", "Max individual low / high (s)", "Clearance low / high (s)", "Clearance swing (s)"]]
    for r in unc["sensitivity"]:
        rows.append([r["input"], r["change_pct"], f"{r.get('low_max_individual_s')} / {r.get('high_max_individual_s')}",
                     f"{r.get('low_clearance_s')} / {r.get('high_clearance_s')}", r.get("clearance_swing_s")])
    return rows


# ---------------------------------------------------------------------------
# Findings and the action register
# ---------------------------------------------------------------------------

def findings(ctx: dict) -> list[dict]:
    """Report findings that call for an engineering action. Each has a stable key an action can answer."""
    run = ctx["run"]
    out: list[dict] = []

    def add(key, severity, text):
        out.append(dict(key=key, severity=severity, text=text))

    for r in run["results"]:
        lid, nm = r["location_id"], r["name"]
        if r["status"] in ("no_route", "not_connected", "invalid_start"):
            add(f"noroute:{lid}", "high", f"{lid} {nm}: no viable escape route ({'; '.join(r['warnings'][:2])})")
        if "exceeds_criteria" in r["flags"]:
            add(f"criteria:{lid}", "high", f"{lid} {nm}: exceeds the project time/distance criterion")
        if (r.get("assessment") or {}).get("verdict") == "fail":
            add(f"fail:{lid}", "high", f"{lid} {nm}: fails the applied acceptance criteria – "
                + "; ".join((r["assessment"].get("reasons") or [])[:2]))
        if r.get("single_route_dependent"):
            add(f"single:{lid}", "medium", f"{lid} {nm}: relies on a single escape route")
        if "provisional" in r["flags"]:
            add(f"provisional:{lid}", "medium", f"{lid} {nm}: result uses unverified geometry or connection")
    ea = run.get("escape_analysis") or {}
    for b in ea.get("dead_ends", []):
        if b["occupied_by"]:
            add(f"deadend:{b['id']}", "medium", f"Occupied dead end {b['id']} ({b['length_m']:.0f} m)")
    for x in ea.get("single_points_of_failure", [])[:10]:
        add(f"spof:{x['id']}", "medium", f"Single point of failure {x['kind']} {x['id']} used by {len(x['used_by'])} route(s)")
    sim = ctx.get("simulation")
    if sim and sim.get("complete") is False:
        add("sim:incomplete", "high", f"Population simulation incomplete: {sim['evacuated']} of {sim['population']} evacuated")
    for dd in (sim or {}).get("destinations", []):
        if dd.get("over_capacity"):
            add(f"capacity:{dd.get('id', dd['name'])}", "high", f"Muster point {dd['name']} over capacity")
    for sr in ctx.get("scenario_runs") or []:
        sc = sr["scenario"]["name"]
        for x in sr["locations"]:
            if x["scenario_status"] == "no_viable_route":
                add(f"scenario:{sr['scenario']['id']}:{x['location_id']}", "high",
                    f"Scenario '{sc}': {x['location_id']} {x['name']} has no viable route")
            elif x.get("margin_s") is not None and x["margin_s"] < 0:
                add(f"margin:{sr['scenario']['id']}:{x['location_id']}", "high",
                    f"Scenario '{sc}': {x['location_id']} {x['name']} ASET/RSET margin {x['margin_s']:.1f} s")
    return out


def action_register(ctx: dict) -> list[list]:
    dc: DocumentControl = ctx.get("document_control") or DocumentControl()
    rows = [["ID", "Finding / action", "Owner", "Due", "Status", "Answers finding"]]
    answered = {a.finding for a in dc.actions if a.finding}
    for a in dc.actions:
        rows.append([a.id, a.description + (f" ({a.note})" if a.note else ""), a.owner or "–", a.due or "–",
                     a.status.replace("_", " "), a.finding or "–"])
    for i, f in enumerate(findings(ctx), 1):
        if f["key"] not in answered:
            rows.append([f"F{i:02d}", f"{f['text']}", "–", "–", f"no action assigned ({f['severity']})", f["key"]])
    return rows


def plan_png(ctx: dict, dpi: float = 200) -> bytes:
    """High-resolution annotated plot plan: verified network, routes, start labels with time, destinations."""
    import cv2

    from . import render

    img, z = render.base_image(ctx["pdf_path"], ctx["drawing"].page_index, dpi=dpi)
    render.draw_network(img, ctx["model"], z)
    render.draw_routes(img, ctx["run"], ctx["model"], z)
    render.annotate(img, ctx["run"], ctx["model"], z, scale=dpi / 110)
    meta = doc_meta(ctx)
    img = render.title_strip(img, [meta["company"], meta["title"], f"{meta['document_number']} Rev {meta['revision']} "
                             f"({meta['status_label']})",
                             f"Drawing {ctx['drawing'].meta.drawing_number or ctx['drawing'].filename} Rev "
                             f"{ctx['report_basis']['revision_label']} · run {ctx['run']['id']} · snapshot "
                             f"{meta['snapshot_hash'][:12]}"], meta["primary"], scale=dpi / 110)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()
