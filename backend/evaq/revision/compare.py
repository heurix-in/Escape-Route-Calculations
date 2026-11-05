"""Drawing revision comparison and before/after impact analysis.

* **Image registration** – ORB features + RANSAC homography align the revised
  sheet to the base sheet (falls back to identity when the sheets already
  coincide). Ink differences are classified as added / removed / modified.
* **Network comparison** – route segments, nodes, zones and destinations are
  matched by ID (revisions cloned from a previous one keep IDs) and otherwise
  by geometry; classified as unchanged / modified / added / removed.
* **Result comparison** – per starting location: previous vs revised distance
  and time, delta, % change, status change and an explanation of the cause.
"""
from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np
from shapely.geometry import LineString, Point, Polygon

from ..models import DiffColors, DrawingModel


def _hex_bgr(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b, g, r)


# ---------------------------------------------------------------------------
# Image registration & visual diff
# ---------------------------------------------------------------------------


def register(base_gray: np.ndarray, rev_gray: np.ndarray) -> tuple[np.ndarray, dict]:
    """Homography mapping revised-image pixels onto base-image pixels."""
    info = dict(method="identity", inliers=0, matches=0, quality="n/a")
    if base_gray.shape == rev_gray.shape:
        diff = np.mean(cv2.absdiff(base_gray, rev_gray) > 40)
        if diff < 0.02:
            info.update(method="identity (sheets coincide)", quality="high")
            return np.eye(3), info
    orb = cv2.ORB_create(5000)
    k1, d1 = orb.detectAndCompute(base_gray, None)
    k2, d2 = orb.detectAndCompute(rev_gray, None)
    if d1 is None or d2 is None or len(k1) < 10 or len(k2) < 10:
        info["quality"] = "low – insufficient features, identity assumed"
        return np.eye(3), info
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = sorted(bf.match(d2, d1), key=lambda m: m.distance)[:1500]
    info["matches"] = len(matches)
    if len(matches) < 12:
        info["quality"] = "low – too few matches, identity assumed"
        return np.eye(3), info
    src = np.float32([k2[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
    dst = np.float32([k1[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    if H is None:
        info["quality"] = "low – homography failed, identity assumed"
        return np.eye(3), info
    inl = int(mask.sum())
    info.update(method="ORB + RANSAC homography", inliers=inl,
                quality="high" if inl > 100 else "medium" if inl > 30 else "low")
    if inl < 15:
        return np.eye(3), info
    return H, info


def visual_diff(base_bgr: np.ndarray, rev_bgr: np.ndarray, colors: DiffColors, zoom: float) -> dict:
    """Overlay image (in base frame) + classified change regions (page units of base)."""
    bg = cv2.cvtColor(base_bgr, cv2.COLOR_BGR2GRAY)
    rg = cv2.cvtColor(rev_bgr, cv2.COLOR_BGR2GRAY)
    H, info = register(bg, rg)
    h, w = bg.shape
    rg_w = cv2.warpPerspective(rg, H, (w, h), borderValue=255)
    rev_w = cv2.warpPerspective(rev_bgr, H, (w, h), borderValue=(255, 255, 255))
    ink_b = (bg < 200).astype(np.uint8)
    ink_r = (rg_w < 200).astype(np.uint8)
    # colour changes of identical geometry (e.g. route marking colour) count as modifications
    col_change = (np.max(cv2.absdiff(base_bgr, rev_w), axis=2) > 80).astype(np.uint8) & ink_b & ink_r
    k = np.ones((3, 3), np.uint8)
    db, dr = cv2.dilate(ink_b, k), cv2.dilate(ink_r, k)
    added = (ink_r & (1 - db)).astype(np.uint8)
    removed = (ink_b & (1 - dr)).astype(np.uint8)
    unchanged = (ink_b & ink_r).astype(np.uint8)
    # modified = added and removed ink close together, or colour change
    near = int(max(3, 2.0 * zoom * 2))
    kk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * near + 1, 2 * near + 1))
    ra, rr = cv2.dilate(added, kk), cv2.dilate(removed, kk)
    modified = ((added & rr) | (removed & ra) | col_change).astype(np.uint8)
    added_only = added & (1 - modified)
    removed_only = removed & (1 - modified)
    over = np.full((h, w, 4), 0, np.uint8)
    for m, c, a in ((unchanged, colors.unchanged, 110), (added_only, colors.added, 255),
                    (removed_only, colors.removed, 255), (modified, colors.modified, 255)):
        b, g, r = _hex_bgr(c)
        over[m > 0] = (b, g, r, a)
    regions = []
    for m, cls in ((added_only, "added"), (removed_only, "removed"), (modified, "modified")):
        mm = cv2.dilate(m, np.ones((9, 9), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(mm, 8)
        for i in range(1, n):
            x, y, ww, hh, area = st[i]
            if area < 40:
                continue
            regions.append(dict(cls=cls, bbox=[x / zoom, y / zoom, (x + ww) / zoom, (y + hh) / zoom],
                                pixels=int((m[y:y + hh, x:x + ww] > 0).sum())))
    regions.sort(key=lambda r: -r["pixels"])
    ok, png = cv2.imencode(".png", over)
    stats = dict(
        added_px=int(added_only.sum()), removed_px=int(removed_only.sum()), modified_px=int(modified.sum()),
        unchanged_px=int(unchanged.sum()),
    )
    return dict(overlay_png=png.tobytes(), registration=info, homography=H.tolist(), regions=regions[:200], stats=stats)


def transform_points(H_px: list, zoom_from: float, zoom_to: float, pts: list[list[float]]) -> list[list[float]]:
    """Map page-unit points through a pixel homography rendered at the given zooms."""
    Hm = np.array(H_px, dtype=float)
    out = []
    for x, y in pts:
        v = Hm @ np.array([x * zoom_from, y * zoom_from, 1.0])
        out.append([v[0] / v[2] / zoom_to, v[1] / v[2] / zoom_to])
    return out


# ---------------------------------------------------------------------------
# Network comparison
# ---------------------------------------------------------------------------


def _edge_line(m: DrawingModel, e) -> Optional[LineString]:
    nodes = {n.id: n for n in m.nodes}
    a, b = nodes.get(e.a), nodes.get(e.b)
    if not a or not b:
        return None
    return LineString([(a.x, a.y)] + [tuple(p) for p in e.points] + [(b.x, b.y)])


def network_diff(base: DrawingModel, rev: DrawingModel, tol: float = 3.0) -> dict:
    out = dict(edges=[], nodes=[], zones=[], destinations=[], locations=[])
    be = {e.id: e for e in base.edges if e.status != "rejected"}
    re_ = {e.id: e for e in rev.edges if e.status != "rejected"}
    bl = {k: _edge_line(base, e) for k, e in be.items()}
    rl = {k: _edge_line(rev, e) for k, e in re_.items()}
    matched_r = set()
    for k, e in be.items():
        g = bl[k]
        if k in re_:
            matched_r.add(k)
            o = re_[k]
            g2 = rl[k]
            changes = []
            if g is not None and g2 is not None and g.hausdorff_distance(g2) > tol:
                changes.append("geometry")
            for f in ("kind", "directed", "status", "width_m", "closed", "rise_m", "length_override_m", "speed_factor", "delay_s"):
                if getattr(e, f) != getattr(o, f):
                    changes.append(f)
            if (e.a, e.b) != (o.a, o.b):
                changes.append("connectivity")
            out["edges"].append(dict(id=k, cls="modified" if changes else "unchanged", changes=changes, kind=o.kind,
                                     coords=list(g2.coords) if g2 is not None else []))
            continue
        # geometric match
        hit = None
        if g is not None:
            for k2, g2 in rl.items():
                if k2 in matched_r or k2 in be or g2 is None:
                    continue
                if g.hausdorff_distance(g2) <= tol:
                    hit = k2
                    break
        if hit:
            matched_r.add(hit)
            out["edges"].append(dict(id=hit, base_id=k, cls="unchanged", changes=["renamed"], kind=re_[hit].kind,
                                     coords=list(rl[hit].coords)))
        else:
            out["edges"].append(dict(id=k, cls="removed", changes=[], kind=e.kind, coords=list(g.coords) if g is not None else []))
    for k, e in re_.items():
        if k not in matched_r:
            g = rl[k]
            out["edges"].append(dict(id=k, cls="added", changes=[], kind=e.kind, coords=list(g.coords) if g is not None else []))

    def pt_diff(bs, rs, key):
        bm, rm = {x.id: x for x in bs}, {x.id: x for x in rs}
        res = []
        for k, x in bm.items():
            if k not in rm:
                res.append(dict(id=k, name=getattr(x, "name", getattr(x, "label", "")), cls="removed", xy=[x.x, x.y]))
                continue
            y = rm[k]
            ch = []
            if math.dist((x.x, x.y), (y.x, y.y)) > tol:
                ch.append("relocated")
            for f in ("available", "capacity", "category", "level", "personnel", "type", "accessible"):
                if hasattr(x, f) and getattr(x, f) != getattr(y, f):
                    ch.append(f)
            res.append(dict(id=k, name=getattr(y, "name", getattr(y, "label", "")), cls="modified" if ch else "unchanged",
                            changes=ch, xy=[y.x, y.y], base_xy=[x.x, x.y]))
        for k, y in rm.items():
            if k not in bm:
                res.append(dict(id=k, name=getattr(y, "name", getattr(y, "label", "")), cls="added", xy=[y.x, y.y]))
        return res

    out["nodes"] = [n for n in pt_diff(base.nodes, rev.nodes, "nodes") if n["cls"] != "unchanged"]
    out["destinations"] = pt_diff(base.destinations, rev.destinations, "destinations")
    out["locations"] = [l for l in pt_diff(base.locations, rev.locations, "locations") if l["cls"] != "unchanged"]
    bz, rz = {z.id: z for z in base.zones}, {z.id: z for z in rev.zones}
    for k, z in rz.items():
        if k not in bz:
            out["zones"].append(dict(id=k, cls="added", kind=z.kind, label=z.label, points=z.points))
        elif bz[k].points != z.points or bz[k].kind != z.kind:
            out["zones"].append(dict(id=k, cls="modified", kind=z.kind, label=z.label, points=z.points))
    for k, z in bz.items():
        if k not in rz:
            out["zones"].append(dict(id=k, cls="removed", kind=z.kind, label=z.label, points=z.points))
    out["summary"] = {c: sum(1 for e in out["edges"] if e["cls"] == c) for c in ("added", "removed", "modified", "unchanged")}
    return out


# ---------------------------------------------------------------------------
# Result comparison with explanations
# ---------------------------------------------------------------------------


def _route_line(r: dict) -> Optional[LineString]:
    c = r.get("path_coords") or []
    return LineString(c) if len(c) >= 2 else None


def compare_results(base_run: dict, rev_run: dict, base_model: DrawingModel, rev_model: DrawingModel,
                    ndiff: dict) -> dict:
    by_id_b = {r["location_id"]: r for r in base_run["results"]}
    by_name_b = {r["name"].lower(): r for r in base_run["results"]}
    edge_cls = {e["id"]: e for e in ndiff["edges"]}
    removed_edges = {e["id"]: e for e in ndiff["edges"] if e["cls"] == "removed"}
    base_edges = {e.id: e for e in base_model.edges}
    rev_edges = {e.id: e for e in rev_model.edges}
    new_block = []
    for z in ndiff["zones"]:
        if z["cls"] in ("added", "modified") and z["kind"] in ("obstacle", "restricted") and len(z["points"]) >= 3:
            new_block.append((z, Polygon(z["points"]).buffer(0)))
    dst_changes = {d["id"]: d for d in ndiff["destinations"] if d["cls"] != "unchanged"}
    rows = []
    for r in rev_run["results"]:
        b = by_id_b.get(r["location_id"]) or by_name_b.get(r["name"].lower())
        row = dict(location_id=r["location_id"], name=r["name"], personnel=r["personnel"])
        bt, rt = (b or {}).get("total_time_s"), r.get("total_time_s")
        bd, rd = (b or {}).get("distance_m"), r.get("distance_m")
        row.update(previous_distance_m=bd, revised_distance_m=rd, previous_time_s=bt, revised_time_s=rt,
                   previous_destination=(b or {}).get("destination_name"), revised_destination=r.get("destination_name"),
                   previous_status=(b or {}).get("status"), revised_status=r["status"])
        reasons: list[str] = []
        if b is None:
            impact = "new_location"
            reasons.append("Starting location added in revision")
        elif bt is None and rt is None:
            impact = "still_inaccessible"
        elif rt is None:
            impact = "became_inaccessible"
            reasons.append("Loss of route connectivity – no viable escape route in revised layout")
        elif bt is None:
            impact = "newly_accessible"
            reasons.append("Route connectivity established in revised layout")
        else:
            dt = rt - bt
            row["delta_time_s"] = round(dt, 2)
            row["delta_distance_m"] = round((rd or 0) - (bd or 0), 2)
            row["pct_change"] = round(100 * dt / bt, 1) if bt else None
            impact = "increased" if dt > 0.5 else "decreased" if dt < -0.5 else "unchanged"
        if b is not None:
            old_ids = [e for e in b.get("edge_ids", [])]
            new_ids = set(r.get("edge_ids", []))
            for eid in old_ids:
                if eid in removed_edges:
                    kind = base_edges[eid].kind if eid in base_edges else removed_edges[eid]["kind"]
                    if kind == "stair":
                        reasons.append(f"Removal of staircase {eid} used by previous route")
                    elif kind == "ladder":
                        reasons.append(f"Removal of ladder {eid} used by previous route")
                    else:
                        reasons.append(f"Previous route segment {eid} ({kind}) removed / blocked")
                elif eid in rev_edges and rev_edges[eid].closed:
                    reasons.append(f"Blocked walkway – segment {eid} closed")
                elif eid in edge_cls and edge_cls[eid]["cls"] == "modified":
                    reasons.append(f"Segment {eid} modified ({', '.join(edge_cls[eid]['changes'])})")
            ol = _route_line(b)
            if ol is not None:
                for z, poly in new_block:
                    if poly.intersects(ol):
                        reasons.append(f"New {z['kind']} '{z['label'] or z['id']}' intersects previous route")
            if b.get("destination_id") and r.get("destination_id") and b["destination_id"] != r["destination_id"]:
                reasons.append(f"Change in destination: {b.get('destination_name')} → {r.get('destination_name')}")
            for did in {b.get("destination_id"), r.get("destination_id")} - {None}:
                if did in dst_changes:
                    dc = dst_changes[did]
                    if "relocated" in dc.get("changes", []):
                        reasons.append(f"Destination '{dc['name']}' relocated")
                    elif dc["cls"] == "removed":
                        reasons.append(f"Destination '{dc['name']}' removed")
                    elif "available" in dc.get("changes", []):
                        reasons.append(f"Destination '{dc['name']}' availability changed")
            added_used = [eid for eid in new_ids if eid in edge_cls and edge_cls[eid]["cls"] == "added"]
            if added_used and impact in ("decreased", "increased", "newly_accessible"):
                reasons.append("Uses new route segment(s): " + ", ".join(sorted(added_used)))
            if impact == "increased" and not reasons:
                reasons.append("Route extension")
            if impact == "decreased" and not reasons:
                reasons.append("Shorter valid route available")
            if b.get("single_route_dependent") != r.get("single_route_dependent"):
                reasons.append("Single-route dependency " + ("introduced" if r.get("single_route_dependent") else "removed"))
            if impact == "unchanged" and set(old_ids) != new_ids and not reasons:
                reasons.append("Route geometry changed with equivalent travel time")
        row["impact"] = impact
        row["reasons"] = list(dict.fromkeys(reasons))
        row["route_previous"] = (b or {}).get("path_coords")
        row["route_revised"] = r.get("path_coords")
        rows.append(row)
    for k, b in by_id_b.items():
        if not any(r["location_id"] == k for r in rev_run["results"]):
            rows.append(dict(location_id=k, name=b["name"], personnel=b["personnel"], impact="location_removed",
                             previous_time_s=b.get("total_time_s"), previous_distance_m=b.get("distance_m"),
                             reasons=["Starting location removed in revision"]))
    summary = {k: sum(1 for r in rows if r["impact"] == k) for k in
               ("increased", "decreased", "unchanged", "became_inaccessible", "newly_accessible", "still_inaccessible",
                "new_location", "location_removed")}
    crit = rev_run["settings"]["criteria"].get("max_travel_time_s")
    summary["newly_exceeding_criteria"] = sum(
        1 for r in rows if crit is not None and (r.get("revised_time_s") or 0) > crit and (r.get("previous_time_s") or 0) <= crit
    )
    summary["affected_personnel"] = sum(r["personnel"] for r in rows if r["impact"] not in ("unchanged",))
    return dict(rows=rows, summary=summary)
