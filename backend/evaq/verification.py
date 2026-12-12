"""Drawing check (Phase 2).

Before any result from an automatically read plot plan is treated as final,
the engineer checks the proposed network on one screen.  This module produces
the list of things to look at (scale agreement, disconnected parts, possible
gaps, crossings without a junction, overlapping segments, segments through
obstacles, outlines on drawn routes, unconfirmed suggestions) and applies bulk
accept / reject decisions by confidence or by area.

Nothing here changes geometry; it only reports and changes review status.
A drawing counts as checked only for the exact model version the engineer
signed off.  Any later change to the model makes results PROVISIONAL again.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Iterable, Optional

import networkx as nx
from shapely.geometry import LineString, Point, Polygon

from .models import Drawing, DrawingModel, Settings

DRAWING_READ_SOURCES = {"detected_arrow", "detected_road", "detected_road_scan", "generated_access", "detected", "detected_walkable",
                        "drawing", "detected_obstacle", "detected_restricted", "detected_area"}

HIGH, MEDIUM = 0.75, 0.5
GAP_SEARCH_M = 10.0          # a dead end this close to another segment is reported as a possible gap
OVERLAP_MIN_M = 5.0          # parallel segments sharing more than this length are reported as overlapping
OVERLAP_OFFSET_M = 1.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def band(conf: float) -> str:
    return "high" if conf >= HIGH else ("medium" if conf >= MEDIUM else "low")


def is_drawing_read(model: DrawingModel, drawing: Optional[Drawing] = None) -> bool:
    """True when any part of the model came from automatic drawing reading."""
    if drawing is not None and drawing.drawing_read:
        return True
    for coll in (model.edges, model.nodes, model.zones, model.locations, model.destinations):
        for x in coll:
            src = getattr(x, "source", "manual") or "manual"
            if src in DRAWING_READ_SOURCES or src.startswith("detected"):
                return True
    return False


def gate(drawing: Drawing, model: DrawingModel) -> dict:
    """Is the drawing check required for this model, and is it done for the current version?"""
    required = is_drawing_read(model, drawing)
    verified = drawing.verified_model_version is not None and drawing.verified_model_version == drawing.model_version
    return dict(required=required, verified=verified, model_version=drawing.model_version,
                verified_model_version=drawing.verified_model_version, verified_at=drawing.verified_at,
                verified_note=drawing.verified_note,
                status="not_required" if not required else ("checked" if verified else "not_checked"))


def apply_gate_to_run(run: dict, g: dict) -> None:
    """Mark every result PROVISIONAL when the drawing check is required but not done for this model version."""
    run["drawing_check"] = g
    if not (g["required"] and not g["verified"]):
        return
    msg = (f"PROVISIONAL – the drawing check has not been completed for model version {g['model_version']}. "
           "The route network was read automatically from the drawing; check it on the Drawing check screen.")
    run.setdefault("warnings", []).insert(0, msg)
    for r in run.get("results", []):
        for f in ("provisional", "drawing_not_checked"):
            if f not in r["flags"]:
                r["flags"].append(f)
    if "summary" in run and "provisional" in run["summary"]:
        run["summary"]["provisional"] = sum(1 for r in run.get("results", []) if "provisional" in r["flags"])
    if "provisional" in run and not isinstance(run.get("provisional"), dict):
        run["provisional"] = True
        if "summary" in run:
            run["summary"]["provisional"] = True


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def _edge_line(e, nodes) -> Optional[LineString]:
    a, b = nodes.get(e.a), nodes.get(e.b)
    if a is None or b is None:
        return None
    pts = [(a.x, a.y)] + [tuple(p[:2]) for p in e.points] + [(b.x, b.y)]
    if len(pts) < 2 or LineString(pts).length == 0:
        return None
    return LineString(pts)


def _mid(line: LineString) -> list[float]:
    p = line.interpolate(0.5, normalized=True)
    return [round(p.x, 2), round(p.y, 2)]


def _issue(kind: str, severity: str, message: str, ids: Iterable[str] = (), at: Optional[list] = None) -> dict:
    ids = list(ids)
    return dict(id=f"{kind}:{'+'.join(ids) if ids else 'all'}", kind=kind, severity=severity, message=message,
                element_ids=ids, at=at)


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


def check(model: DrawingModel, drawing: Drawing, settings: Settings) -> dict:
    from .engine.network import build_network

    issues: list[dict] = []
    cal = drawing.calibration
    mpu = cal.metres_per_unit or 0.0
    nodes = {n.id: n for n in model.nodes}

    # --- scale ---------------------------------------------------------------
    read = drawing.drawing_read or {}
    scale = read.get("scale") or {}
    if cal.status != "confirmed":
        issues.append(_issue("scale_not_confirmed", "blocker",
                             "The drawing scale is not confirmed. Confirm it before any distance is used."))
    if scale.get("status") == "disagree":
        issues.append(_issue("scale_disagree", "review",
                             "The scale sources on the drawing disagree: " + "; ".join(scale.get("issues", [])[:3])))
    elif scale.get("status") == "single_source" and read:
        issues.append(_issue("scale_single_source", "info",
                             "Only one scale source was found on the drawing, so the scale could not be cross-checked."))

    live_edges = [e for e in model.edges if e.status != "rejected"]
    lines = {e.id: ln for e in live_edges if (ln := _edge_line(e, nodes)) is not None}

    # --- connectivity ----------------------------------------------------------
    G = nx.Graph()
    for e in live_edges:
        if e.id in lines:
            G.add_edge(e.a, e.b, id=e.id, length=lines[e.id].length)
    comps = sorted(nx.connected_components(G), key=lambda c: -sum(d["length"] for *_, d in G.subgraph(c).edges(data=True)))
    components = []
    for i, c in enumerate(comps):
        sub = G.subgraph(c)
        ln = sum(d["length"] for *_, d in sub.edges(data=True))
        components.append(dict(index=i, segments=sub.number_of_edges(), length_m=round(ln * mpu, 1) if mpu else None,
                               edge_ids=sorted(d["id"] for *_, d in sub.edges(data=True))))
    dests = [Point(t.x, t.y) for t in model.destinations if t.status != "rejected"]
    snap_u = (settings.snap_tolerance_m / mpu) if mpu else 0.0
    for comp in components:
        ids = comp["edge_ids"]
        comp_lines = [lines[i] for i in ids]
        comp["has_destination"] = any(any(ln.distance(p) <= snap_u for ln in comp_lines) for p in dests)
    for comp in components[1:]:
        ids = comp["edge_ids"]
        first = lines[ids[0]]
        if comp["has_destination"]:
            issues.append(_issue("separate_network", "info",
                                 f"{comp['segments']} segment(s) ({comp['length_m']} m) form a separate route network "
                                 "with its own muster point.", ids, _mid(first)))
        else:
            issues.append(_issue("disconnected", "review",
                                 f"{comp['segments']} segment(s) ({comp['length_m']} m) are not connected to the main route "
                                 "network and reach no muster point.", ids, _mid(first)))

    # --- possible gaps at dead ends --------------------------------------------
    point_xy = [(l.x, l.y) for l in model.locations if l.status != "rejected"] + \
               [(d.x, d.y) for d in model.destinations if d.status != "rejected"]
    if mpu:
        tol = GAP_SEARCH_M / mpu
        near_pt = 2.0 / mpu
        for n_id in [n for n in G.nodes if G.degree(n) == 1]:
            n = nodes[n_id]
            p = Point(n.x, n.y)
            if any(math.hypot(n.x - x, n.y - y) <= near_pt for x, y in point_xy):
                continue
            own = {d["id"] for *_, d in G.edges(n_id, data=True)}
            best = None
            for eid, ln in lines.items():
                if eid in own:
                    continue
                d = ln.distance(p)
                if d <= tol and (best is None or d < best[1]):
                    best = (eid, d)
            if best:
                issues.append(_issue("possible_gap", "review",
                                     f"A route end stops {best[1] * mpu:.1f} m from another segment without joining it. "
                                     "Join it if people can walk across, otherwise leave it.",
                                     [n_id, best[0]], [round(n.x, 2), round(n.y, 2)]))

    # --- crossings without a junction and overlaps ------------------------------
    from shapely.strtree import STRtree

    by_id = {e.id: e for e in live_edges}
    ids = list(lines)
    tree = STRtree([lines[i] for i in ids]) if ids else None
    for i, eid in enumerate(ids):
        ei, li = by_id[eid], lines[eid]
        lev_i = nodes[ei.a].level
        probe = li.buffer(OVERLAP_OFFSET_M / mpu, cap_style=2) if mpu else li
        for j in (tree.query(probe) if tree is not None else []):
            j = int(j)
            if j <= i:
                continue
            ej, lj = by_id[ids[j]], lines[ids[j]]
            same_level = lev_i == nodes[ej.a].level
            shared = {ei.a, ei.b} & {ej.a, ej.b}
            if mpu and same_level:
                ov = li.intersection(lj.buffer(OVERLAP_OFFSET_M / mpu, cap_style=2)).length * mpu
                if ov >= OVERLAP_MIN_M:
                    issues.append(_issue("overlap", "review",
                                         f"Two segments run on top of each other for {ov:.0f} m. Keep one and reject the other.",
                                         [ei.id, ej.id], _mid(li)))
                    continue
            if shared or not same_level:
                continue
            x = li.intersection(lj)
            if not x.is_empty and x.geom_type == "Point":
                issues.append(_issue("crossing_no_junction", "info",
                                     "Two segments cross without a junction, so people cannot change route there. "
                                     "Usual for a bridge or pipe rack; add a junction if they can.",
                                     [ei.id, ej.id], [round(x.x, 2), round(x.y, 2)]))

    # --- segments through obstacles (as the calculation will see them) ---------
    excluded = []
    if mpu:
        s = settings.model_copy(deep=True)
        s.include_proposed = True
        try:
            net = build_network(model, mpu, s)
            excluded = list(net.excluded_edges.items())
        except Exception:  # noqa: BLE001 - the check must never fail on a half-made model
            excluded = []
    for eid, reason in excluded:
        if eid not in lines or reason in ("rejected", "closed", "unverified (proposed)"):
            continue  # closed or rejected segments are not a drawing problem
        ln = lines.get(eid)
        issues.append(_issue("through_obstacle", "review",
                             f"A segment will not be used: {reason}",
                             [eid], _mid(ln) if ln else None))

    # --- outlines on drawn routes ---------------------------------------------
    for z in model.zones:
        if z.status == "proposed" and z.kind == "unclassified" and z.needs_review:
            c = Polygon(z.points).centroid if len(z.points) >= 3 else None
            issues.append(_issue("outline_on_route", "review",
                                 f"An outline ({z.label or 'unlabelled'}) lies on a drawn escape route. Mark it as an obstacle "
                                 "only if the route really goes around it.", [z.id], [round(c.x, 2), round(c.y, 2)] if c else None))

    # --- counts and undecided suggestions -------------------------------------
    def counts(coll):
        out = dict(confirmed=0, proposed=0, rejected=0, proposed_by_confidence=dict(high=0, medium=0, low=0))
        for x in coll:
            out[x.status] = out.get(x.status, 0) + 1
            if x.status == "proposed":
                out["proposed_by_confidence"][band(x.confidence)] += 1
        return out

    summary = dict(edges=counts(model.edges), nodes=counts(model.nodes), zones=counts(model.zones),
                   locations=counts(model.locations), destinations=counts(model.destinations))
    undecided = sum(summary[k]["proposed"] for k in ("edges", "zones", "locations", "destinations"))
    suggestions = [dict(id=x.id, type=t, name=x.name, x=x.x, y=x.y, confidence=x.confidence,
                        band=band(x.confidence), reason=x.reason)
                   for t, coll in (("location", model.locations), ("destination", model.destinations))
                   for x in coll if x.status == "proposed"]
    if undecided:
        issues.append(_issue("undecided", "blocker",
                             f"{undecided} proposed item(s) still need a decision (accept or reject). "
                             "Use bulk accept by confidence or by area to go faster."))
    if not any(l.status == "confirmed" for l in model.locations):
        issues.append(_issue("no_start_points", "blocker", "No confirmed start location."))
    if not any(d.status == "confirmed" for d in model.destinations):
        issues.append(_issue("no_destinations", "blocker", "No confirmed muster point or other destination."))

    g = gate(drawing, model)
    blockers = [i for i in issues if i["severity"] == "blocker"]
    reviews = [i for i in issues if i["severity"] == "review"]
    return dict(
        drawing_check=g,
        can_verify=not blockers,
        needs_acknowledgement=bool(reviews),
        issues=issues,
        issue_counts=dict(blocker=len(blockers), review=len(reviews),
                          info=sum(1 for i in issues if i["severity"] == "info")),
        components=[dict(c, edge_ids=c["edge_ids"][:50]) for c in components],
        summary=summary,
        suggestions=suggestions,
        scale=scale or None,
        reading=read.get("summary"),
        bands=dict(high=f">= {HIGH}", medium=f"{MEDIUM} to {HIGH}", low=f"< {MEDIUM}"),
    )


# ---------------------------------------------------------------------------
# Bulk review
# ---------------------------------------------------------------------------

KINDS = ("edges", "zones", "locations", "destinations")


def _in_rect(x, y, r) -> bool:
    x0, y0, x1, y1 = min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3])
    return x0 <= x <= x1 and y0 <= y <= y1


def bulk(model: DrawingModel, action: str, kinds: Iterable[str] = KINDS, min_confidence: Optional[float] = None,
         max_confidence: Optional[float] = None, rect: Optional[list[float]] = None,
         ids: Optional[Iterable[str]] = None, only_proposed: bool = True) -> dict:
    """Accept or reject many items at once.  Filters combine (AND): kinds, confidence range, area, ids."""
    assert action in ("accept", "reject", "reset")
    new_status = dict(accept="confirmed", reject="rejected", reset="proposed")[action]
    kinds = set(kinds)
    ids = set(ids) if ids else None
    nodes = {n.id: n for n in model.nodes}
    changed = dict(edges=[], zones=[], locations=[], destinations=[])

    def keep(x, xy) -> bool:
        if only_proposed and x.status != "proposed":
            return False
        if ids is not None and x.id not in ids:
            return False
        if min_confidence is not None and x.confidence < min_confidence:
            return False
        if max_confidence is not None and x.confidence >= max_confidence:
            return False
        if rect is not None and (xy is None or not _in_rect(xy[0], xy[1], rect)):
            return False
        return True

    if "edges" in kinds:
        for e in model.edges:
            a, b = nodes.get(e.a), nodes.get(e.b)
            if a is None or b is None:
                continue
            ok_rect = rect is None or (_in_rect(a.x, a.y, rect) and _in_rect(b.x, b.y, rect))
            if keep(e, (a.x, a.y)) and ok_rect:
                e.status = new_status
                e.needs_review = action == "reset"
                changed["edges"].append(e.id)
        # nodes follow the segments that use them
        status_of = {}
        for e in model.edges:
            for nid in (e.a, e.b):
                prev = status_of.get(nid)
                if e.status == "confirmed" or prev is None or (prev == "rejected" and e.status == "proposed"):
                    status_of[nid] = e.status
        for n in model.nodes:
            if n.id in status_of and n.status != status_of[n.id] and n.source != "manual":
                n.status = status_of[n.id]
    if "zones" in kinds:
        for z in model.zones:
            c = Polygon(z.points).centroid if len(z.points) >= 3 else None
            if keep(z, (c.x, c.y) if c else None):
                z.status = new_status
                z.needs_review = action == "reset"
                if action == "accept" and z.kind == "walkable_proposed":
                    z.kind = "walkable_confirmed"
                changed["zones"].append(z.id)
    for k, coll in (("locations", model.locations), ("destinations", model.destinations)):
        if k in kinds:
            for x in coll:
                if keep(x, (x.x, x.y)):
                    x.status = new_status
                    changed[k].append(x.id)
    changed["total"] = sum(len(v) for v in changed.values())
    return changed


def mark_verified(drawing: Drawing, note: str) -> None:
    drawing.verified_model_version = drawing.model_version
    drawing.verified_at = _now()
    drawing.verified_note = note
