"""Layout interpretation helpers: text/symbol feature candidates and merging of
detected geometry into a drawing model."""
from __future__ import annotations

import math
import re
from typing import Optional

from .models import DrawingModel, Edge, Node, Zone

DEST_RE = re.compile(r"\b(MUSTER|ASSEMBLY|REFUGE|SAFE\s*(AREA|HAVEN)|EMERGENCY\s*ASSEMBLY|\bAP\s*\d)", re.I)
STAIR_RE = re.compile(r"\b(STAIR(S|CASE)?|STAIRWAY)\b", re.I)
LADDER_RE = re.compile(r"\bLADDER\b", re.I)
EXIT_RE = re.compile(r"\b(EXIT|EMERGENCY\s*GATE|GATE\s*\d*|ESCAPE\s*DOOR)\b", re.I)
AREA_RE = re.compile(
    r"\b(HOUSE|ROOM|AREA|FARM|SUBSTATION|RACK|UNIT|COMPRESSOR|PUMP|WORKSHOP|BUILDING|SHELTER|SKID|"
    r"MODULE|PLATFORM|WAREHOUSE|LAB|OFFICE|PLANT|STATION|CONTROL)\b", re.I)


def feature_candidates(texts: list[dict], paths: list[dict]) -> dict:
    """Candidates found from drawing text and closed vector shapes. Never auto-applied."""
    dest, stairs, exits, areas, ladders = [], [], [], [], []
    for t in texts:
        s = t["text"].strip()
        if not s or len(s) > 60:
            continue
        x0, y0, x1, y1 = t["bbox"]
        c = dict(text=s, x=round((x0 + x1) / 2, 2), y=round((y0 + y1) / 2, 2), bbox=t["bbox"], ocr=t.get("ocr", False))
        if DEST_RE.search(s):
            dest.append(dict(c, suggestion="safe_destination"))
        elif STAIR_RE.search(s):
            stairs.append(dict(c, suggestion="staircase"))
        elif LADDER_RE.search(s):
            ladders.append(dict(c, suggestion="ladder"))
        elif EXIT_RE.search(s):
            exits.append(dict(c, suggestion="exit"))
        elif AREA_RE.search(s) and not s.upper().startswith(("DWG", "SCALE", "REV")):
            areas.append(dict(c, suggestion="personnel_location"))
    shapes = []
    for p in paths:
        if p.get("green"):
            continue
        r = p["rect"]
        w, h = abs(r[2] - r[0]), abs(r[3] - r[1])
        if w < 8 or h < 8:
            continue
        ops = [op for op, _ in p["items"]]
        if ops.count("c") >= 4 and abs(w - h) / max(w, h) < 0.1:
            cx, cy, rad = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2, w / 2
            pts = [[round(cx + rad * math.cos(a), 2), round(cy + rad * math.sin(a), 2)] for a in
                   [k * math.pi / 12 for k in range(24)]]
            shapes.append(dict(shape="circle", points=pts, area=math.pi * rad * rad, suggestion="obstacle",
                               note="circular outline (tank / vessel)"))
        elif "re" in ops or (p.get("closed") and ops.count("l") >= 3):
            pts = [[r[0], r[1]], [r[2], r[1]], [r[2], r[3]], [r[0], r[3]]]
            shapes.append(dict(shape="rect", points=pts, area=w * h, suggestion="unclassified",
                               note="closed rectangular outline (building / equipment)"))
    shapes.sort(key=lambda s: -s["area"])
    return dict(destinations=dest, stairs=stairs, ladders=ladders, exits=exits, areas=areas, shapes=shapes[:150])


def merge_detected(model: DrawingModel, det: dict, token: str, level: str = "L0", replace_sources: Optional[set] = None,
                   mpu: Optional[float] = None) -> dict:
    """Add detected nodes/edges/zones (status=proposed) to the model with unique IDs."""
    if replace_sources:
        drop_e = {e.id for e in model.edges if e.source in replace_sources and e.status != "confirmed"}
        model.edges = [e for e in model.edges if e.id not in drop_e]
        used = {e.a for e in model.edges} | {e.b for e in model.edges}
        model.nodes = [n for n in model.nodes if not (n.source in replace_sources and n.status != "confirmed" and n.id not in used)]
        model.zones = [z for z in model.zones if not (z.source in replace_sources and z.kind in ("walkable_proposed", "unclassified"))]
    idmap = {}
    added_n = added_e = added_z = 0
    for n in det.get("nodes", []):
        nid = f"{token}{n['id']}"
        idmap[n["id"]] = nid
        model.nodes.append(Node(id=nid, x=n["x"], y=n["y"], level=n.get("level", level), status="proposed",
                                source=det.get("source", "detected"), confidence=n.get("confidence", 0.6),
                                label=n.get("role", "") if n.get("role") in ("route_terminus", "route_origin", "anchor") else ""))
        added_n += 1
    for e in det.get("edges", []):
        if e["a"] not in idmap or e["b"] not in idmap:
            continue
        model.edges.append(Edge(
            id=f"{token}{e['id']}", a=idmap[e["a"]], b=idmap[e["b"]], kind=e.get("kind", "exit_route" if e.get("source") == "detected_arrow" else "walkway"),
            directed=bool(e.get("directed")), status="proposed", source=e.get("source", "detected"),
            confidence=e.get("confidence", 0.5), points=e.get("points", []), width_m=e.get("width_m"),
            label=e.get("label", ""), needs_review=bool(e.get("needs_review", True)),
        ))
        added_e += 1
    for z in det.get("zones", []):
        model.zones.append(Zone(id=f"{token}{z['id']}", kind=z["kind"], points=z["points"], level=z.get("level", level),
                                label=z.get("label", ""), source=z.get("source", "generated"), confidence=z.get("confidence", 0.5),
                                status=z.get("status", "proposed"), needs_review=bool(z.get("needs_review", True))))
        added_z += 1
    return dict(nodes=added_n, edges=added_e, zones=added_z)
