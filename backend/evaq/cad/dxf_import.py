"""Phase 5: DXF import.

A DXF plot plan is drawn onto a vector PDF page with a known, exact mapping from drawing
units to page units. The PDF then goes through the same reading and drawing-check flow as
any uploaded PDF, so there is one interpretation path, not two.

What is carried over from the DXF:
  - model space only (paper space layouts, title blocks and viewports are not drawn);
  - LINE, LWPOLYLINE, POLYLINE, ARC, CIRCLE, ELLIPSE, SPLINE, SOLID/TRACE/3DFACE outlines;
  - block references (INSERT), nested, with their attributes; DIMENSION blocks;
  - HATCH: solid fills as filled areas, pattern fills as their pattern lines;
  - TEXT, MTEXT and ATTRIB as real (searchable) PDF text;
  - colour (ACI and true colour, BYLAYER and BYBLOCK resolved), line weight and line type
    (dashed / dash-dot / dotted kept as PDF dash patterns);
  - layers that are off or frozen are left out.
  - Entities on a layer whose name says escape route (ESCAPE, EGRESS, EVAC) are drawn green,
    so they are read as drawn escape routes. This is recorded and shown for review.

Scale: the drawing units come from the $INSUNITS header. When it is not set, no scale is
suggested and the engineer sets it, as for a PDF.

DWG is not read: the free DWG readers are either not licensed for redistribution (Open
Design Alliance libraries and File Converter) or GPL (LibreDWG), so EVAQ ships none.
Convert to DXF first (CAD "Save As DXF", or a converter on the user's own computer).
"""
from __future__ import annotations

import io
import math
import re
from typing import Iterable, Optional

UNIT_M = {1: 0.0254, 2: 0.3048, 3: 1609.344, 4: 0.001, 5: 0.01, 6: 1.0, 7: 1000.0, 8: 2.54e-8, 9: 2.54e-5,
          10: 0.9144, 11: 1e-10, 12: 1e-9, 13: 1e-6, 14: 0.1, 15: 10.0, 16: 100.0, 17: 1e9, 21: 0.3048006096}
UNIT_NAME = {0: "not set", 1: "inches", 2: "feet", 3: "miles", 4: "millimetres", 5: "centimetres", 6: "metres",
             7: "kilometres", 10: "yards", 14: "decimetres", 21: "US survey feet"}
ESCAPE_LAYER_RE = re.compile(r"ESCAPE|EGRESS|EVAC", re.I)
ESCAPE_GREEN = (0.10, 0.55, 0.20)
PAGE_LONG_PT = 2383.94  # A1 landscape long side
PAGE_SHORT_PT = 1683.78
MARGIN_PT = 40.0
MAX_PRIMITIVES = 400_000
MAX_HATCH_LINES = 20_000


class DxfError(Exception):
    pass


def sniff(data: bytes) -> Optional[str]:
    """'dxf', 'dwg', 'pdf' or None."""
    head = data[:2048]
    if head.lstrip().startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"AutoCAD Binary DXF"):
        return "dxf"
    if re.match(rb"AC10\d\d", head[:6]):
        return "dwg"
    txt = head.decode("latin-1", "replace")
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    # optional 999 comment, then "0" / "SECTION"
    while len(lines) >= 2 and lines[0] == "999":
        lines = lines[2:]
    if len(lines) >= 2 and lines[0] == "0" and lines[1].upper() == "SECTION":
        return "dxf"
    return None


DWG_MESSAGE = ("DWG files are not read directly. Save the drawing as DXF in your CAD tool (or convert it on your own "
               "computer) and upload the DXF. EVAQ ships no DWG reader because the free ones are either not licensed "
               "for redistribution or GPL-licensed.")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _load(data: bytes):
    from ezdxf import recover

    try:
        doc, auditor = recover.read(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001 – any parser failure is a bad upload
        raise DxfError(f"Could not read DXF: {e}") from e
    return doc, auditor


def _rgb_from_aci(aci: int):
    from ezdxf import colors

    if aci in (7, 255) or aci <= 0 or aci > 255:
        return (0.0, 0.0, 0.0)
    r, g, b = colors.aci2rgb(aci)
    c = (r / 255, g / 255, b / 255)
    if min(c) > 0.92:  # near-white on a white page
        return (0.0, 0.0, 0.0)
    return c


class _Style:
    __slots__ = ("layer", "rgb", "width_mm", "ltype")

    def __init__(self, layer, rgb, width_mm, ltype):
        self.layer, self.rgb, self.width_mm, self.ltype = layer, rgb, width_mm, ltype


def _resolve(e, doc, parent: Optional[_Style]) -> Optional[_Style]:
    layer_name = e.dxf.get("layer", "0")
    if layer_name == "0" and parent is not None:
        layer_name = parent.layer
    layer = doc.layers.get(layer_name) if layer_name in doc.layers else None
    if layer is not None and (layer.is_off() or layer.is_frozen()):
        return None
    # colour
    rgb = None
    tc = e.dxf.get("true_color", None)
    aci = e.dxf.get("color", 256)
    if tc is not None:
        rgb = ((tc >> 16) & 255) / 255, ((tc >> 8) & 255) / 255, (tc & 255) / 255
        if min(rgb) > 0.92:
            rgb = (0.0, 0.0, 0.0)
    elif aci == 0:
        rgb = parent.rgb if parent is not None else (0.0, 0.0, 0.0)
    elif aci == 256:
        if layer is not None:
            ltc = layer.dxf.get("true_color", None)
            if ltc is not None:
                rgb = ((ltc >> 16) & 255) / 255, ((ltc >> 8) & 255) / 255, (ltc & 255) / 255
            else:
                rgb = _rgb_from_aci(abs(layer.dxf.get("color", 7)))
        else:
            rgb = (0.0, 0.0, 0.0)
    else:
        rgb = _rgb_from_aci(aci)
    # line weight (1/100 mm); -1 BYLAYER, -2 BYBLOCK, -3 default
    lw = e.dxf.get("lineweight", -1)
    if lw == -2 and parent is not None:
        w = parent.width_mm
    else:
        if lw < 0:
            lw = layer.dxf.get("lineweight", -3) if layer is not None else -3
        w = 0.25 if lw is None or lw < 0 else lw / 100.0
    # line type
    lt = (e.dxf.get("linetype", "BYLAYER") or "BYLAYER").upper()
    if lt == "BYBLOCK":
        lt = parent.ltype if parent is not None else "CONTINUOUS"
    elif lt == "BYLAYER":
        lt = (layer.dxf.get("linetype", "CONTINUOUS") if layer is not None else "CONTINUOUS").upper()
    return _Style(layer_name, tuple(float(v) for v in rgb), float(w), lt)


def _dashes(ltype: str) -> Optional[str]:
    t = ltype.upper()
    if t in ("CONTINUOUS", "", "BYLAYER", "BYBLOCK"):
        return None
    if any(k in t for k in ("DASHDOT", "CENTER", "CENTRE", "PHANTOM", "DASH DOT", "CHAIN")):
        return "[12 4 2 4] 0"
    if "DOT" in t:
        return "[2 4] 0"
    if "HIDDEN" in t:
        return "[6 3] 0"
    return "[12 6] 0"


def _walk(entities: Iterable, doc, parent: Optional[_Style], out: dict, depth: int = 0):
    from ezdxf import path as dxfpath

    for e in entities:
        if len(out["prims"]) > MAX_PRIMITIVES:
            out["truncated"] = True
            return
        t = e.dxftype()
        if e.dxf.get("invisible", 0):
            continue
        st = _resolve(e, doc, parent)
        if st is None:
            out["hidden_layer_entities"] += 1
            continue
        out["types"][t] = out["types"].get(t, 0) + 1
        out["layers_used"][st.layer] = out["layers_used"].get(st.layer, 0) + 1
        try:
            if t == "INSERT":
                if depth > 12:
                    continue
                out["inserts"] += 1
                _walk(e.virtual_entities(), doc, st, out, depth + 1)
                for a in e.attribs:
                    sa = _resolve(a, doc, st)
                    if sa is not None and a.dxf.get("text", "").strip():
                        out["texts"].append(_text_rec(a.dxf.text, a.dxf.insert, a.dxf.get("height", 2.5),
                                                      a.dxf.get("rotation", 0.0), sa))
            elif t == "DIMENSION":
                _walk(e.virtual_entities(), doc, st, out, depth + 1)
            elif t in ("TEXT", "ATTRIB"):
                s = e.plain_text() if hasattr(e, "plain_text") else e.dxf.text
                if s.strip():
                    out["texts"].append(_text_rec(s, e.dxf.insert, e.dxf.get("height", 2.5), e.dxf.get("rotation", 0.0), st))
            elif t == "MTEXT":
                s = e.plain_text()
                h = e.dxf.get("char_height", 2.5)
                rot = e.get_rotation() if hasattr(e, "get_rotation") else e.dxf.get("rotation", 0.0)
                ins = e.dxf.insert
                for k, line in enumerate(l for l in s.splitlines()):
                    if not line.strip():
                        continue
                    dy = (k + 1) * h * 1.6
                    a = math.radians(rot)
                    p = (ins[0] + dy * math.sin(a), ins[1] - dy * math.cos(a))
                    out["texts"].append(_text_rec(line, p, h, rot, st))
            elif t == "HATCH":
                solid = bool(e.dxf.get("solid_fill", 0))
                for p in dxfpath.from_hatch(e):
                    pts = [(v.x, v.y) for v in p.flattening(out["tol"])]
                    if len(pts) >= 3:
                        out["prims"].append(dict(pts=pts, st=st, fill=solid, closed=True))
                if not solid:
                    try:
                        from ezdxf.render import hatching

                        n = 0
                        for a, b in hatching.hatch_entity(e):
                            out["prims"].append(dict(pts=[(a.x, a.y), (b.x, b.y)], st=st,
                                                     fill=False, closed=False, thin=True))
                            n += 1
                            if n > MAX_HATCH_LINES:
                                break
                    except Exception:  # noqa: BLE001 – pattern lines are cosmetic
                        pass
            elif t in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE", "SOLID", "TRACE",
                       "3DFACE", "HELIX"):
                p = dxfpath.make_path(e)
                pts = [(v.x, v.y) for v in p.flattening(out["tol"])]
                if len(pts) >= 2:
                    closed = t in ("CIRCLE", "SOLID", "TRACE", "3DFACE") or bool(getattr(e, "closed", False)) or (
                        t == "POLYLINE" and e.is_closed) or (len(pts) > 2 and math.dist(pts[0], pts[-1]) < 1e-9)
                    fill = t in ("SOLID", "TRACE")
                    out["prims"].append(dict(pts=pts, st=st, fill=fill, closed=closed))
            elif t == "POINT":
                pass
            else:
                out["skipped"][t] = out["skipped"].get(t, 0) + 1
        except Exception as ex:  # noqa: BLE001 – one bad entity must not stop the import
            out["errors"].append(f"{t}: {ex}"[:120])


def _text_rec(s: str, ins, h: float, rot: float, st: _Style) -> dict:
    return dict(text=str(s).strip(), x=float(ins[0]), y=float(ins[1]), h=float(h or 2.5), rot=float(rot or 0.0), st=st)


def _extents(prims: list, texts: list):
    import numpy as np

    xs, ys = [], []
    for p in prims:
        for x, y in p["pts"]:
            xs.append(x)
            ys.append(y)
    for t in texts:
        xs.append(t["x"])
        ys.append(t["y"])
    if not xs:
        raise DxfError("The DXF model space has nothing to draw")
    X, Y = np.asarray(xs), np.asarray(ys)
    full = (X.min(), Y.min(), X.max(), Y.max())
    lo = (np.percentile(X, 0.5), np.percentile(Y, 0.5))
    hi = (np.percentile(X, 99.5), np.percentile(Y, 99.5))
    w, h = max(hi[0] - lo[0], 1e-9), max(hi[1] - lo[1], 1e-9)
    if (full[2] - full[0]) <= 1.5 * w and (full[3] - full[1]) <= 1.5 * h:
        return full, False
    # stray entities far from the plant (e.g. at 0,0): frame the main drawing, report the rest
    return (lo[0] - 0.05 * w, lo[1] - 0.05 * h, hi[0] + 0.05 * w, hi[1] + 0.05 * h), True


def dxf_to_pdf(data: bytes) -> tuple[bytes, dict]:
    """Draw the DXF model space onto one vector PDF page. Returns the PDF and an import record."""
    import pymupdf as fitz

    doc, auditor = _load(data)
    msp = doc.modelspace()
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    m_per_du = UNIT_M.get(insunits)
    # rough flattening tolerance: 0.05 m, or 1/20000 of the drawing when units are unknown
    try:
        emin, emax = doc.header.get("$EXTMIN"), doc.header.get("$EXTMAX")
        span = max(abs(emax[0] - emin[0]), abs(emax[1] - emin[1])) if emin and emax else 0
    except Exception:  # noqa: BLE001
        span = 0
    tol = 0.05 / m_per_du if m_per_du else (span / 20000 if span and span < 1e12 else 0.01)
    out = dict(prims=[], texts=[], types={}, layers_used={}, skipped={}, errors=[], inserts=0, hidden_layer_entities=0,
               truncated=False, tol=tol)
    _walk(msp, doc, None, out)
    (x0, y0, x1, y1), stray = _extents(out["prims"], out["texts"])
    w, h = max(x1 - x0, 1e-9), max(y1 - y0, 1e-9)
    landscape = w >= h
    pw, ph = (PAGE_LONG_PT, PAGE_SHORT_PT) if landscape else (PAGE_SHORT_PT, PAGE_LONG_PT)
    s = min((pw - 2 * MARGIN_PT) / w, (ph - 2 * MARGIN_PT) / h)  # page points per drawing unit
    ox = MARGIN_PT + ((pw - 2 * MARGIN_PT) - w * s) / 2
    oy = MARGIN_PT + ((ph - 2 * MARGIN_PT) - h * s) / 2

    def P(x, y):
        return fitz.Point(ox + (x - x0) * s, oy + (y1 - y) * s)

    pdf = fitz.open()
    page = pdf.new_page(width=pw, height=ph)
    shape = page.new_shape()
    escape_entities = 0
    # fills first, then lines, so outlines stay visible
    order = sorted(out["prims"], key=lambda p: (not p["fill"], p.get("thin", False)))
    pending = None
    for p in order:
        st: _Style = p["st"]
        rgb = st.rgb
        if ESCAPE_LAYER_RE.search(st.layer) and not p["fill"]:
            rgb = ESCAPE_GREEN
            escape_entities += 1
        pts = [P(*q) for q in p["pts"]]
        if p["closed"] and math.dist(p["pts"][0], p["pts"][-1]) > 1e-9:
            pts.append(pts[0])
        width = 0.3 if p.get("thin") else max(0.25, st.width_mm * 72 / 25.4)
        key = (rgb, round(width, 2), _dashes(st.ltype) if not p["fill"] else None, p["fill"])
        if pending is not None and pending != key:
            _finish(shape, pending)
        if p["fill"]:
            shape.draw_polyline(pts)
        else:
            shape.draw_polyline(pts)
        pending = key
    if pending is not None:
        _finish(shape, pending)
    shape.commit()
    n_text = 0
    for t in out["texts"]:
        fs = max(1.5, t["h"] * s / 0.72)
        rgb = t["st"].rgb
        rot = t["rot"] % 360
        q = P(t["x"], t["y"])
        try:
            r90 = round(rot / 90) * 90 % 360
            if abs(rot - r90) < 1.0 or abs(rot - r90 - 360) < 1.0:
                page.insert_text(q, t["text"], fontsize=fs, color=rgb, rotate=r90)
            else:
                page.insert_text(q, t["text"], fontsize=fs, color=rgb, morph=(q, fitz.Matrix(-rot)))
            n_text += 1
        except Exception as ex:  # noqa: BLE001
            out["errors"].append(f"text: {ex}"[:120])
    pdf.set_metadata(dict(producer="EVAQ DXF import", title="DXF import"))
    pdf_bytes = pdf.tobytes(deflate=True)
    pdf.close()
    layers = []
    for lay in doc.layers:
        name = lay.dxf.name
        layers.append(dict(name=name, entities=out["layers_used"].get(name, 0), off=lay.is_off(), frozen=lay.is_frozen(),
                           escape_route_by_name=bool(ESCAPE_LAYER_RE.search(name))))
    info = dict(
        format="dxf",
        dxf_version=doc.dxfversion,
        insunits=insunits,
        units=UNIT_NAME.get(insunits, f"code {insunits}"),
        metres_per_drawing_unit=m_per_du,
        page_points_per_drawing_unit=float(s),
        metres_per_page_unit=float(m_per_du / s) if m_per_du else None,
        transform=dict(x0=float(x0), y1=float(y1), s=float(s), ox=float(ox), oy=float(oy)),
        extents=[float(x0), float(y0), float(x1), float(y1)],
        stray_entities_outside_page=stray,
        layers=sorted(layers, key=lambda l: -l["entities"]),
        entity_counts=out["types"],
        block_references=out["inserts"],
        texts=n_text,
        primitives=len(out["prims"]),
        hidden_layer_entities=out["hidden_layer_entities"],
        escape_layer_entities=escape_entities,
        skipped_types=out["skipped"],
        errors=out["errors"][:20],
        recovered_errors=len(auditor.errors) if auditor is not None else 0,
        truncated=out["truncated"],
        notes=_notes(insunits, m_per_du, escape_entities, out, stray),
    )
    return pdf_bytes, info


def _finish(shape, key):
    rgb, width, dashes, fill = key
    if fill:
        shape.finish(color=rgb, fill=rgb, width=0.2, closePath=True)
    else:
        shape.finish(color=rgb, width=width, dashes=dashes, closePath=False)


def _notes(insunits, m_per_du, escape_entities, out, stray) -> list[str]:
    n = []
    if m_per_du:
        n.append(f"Scale from the DXF header: drawing units are {UNIT_NAME.get(insunits, insunits)}. Confirm before use.")
    else:
        n.append("The DXF does not say what its drawing units are ($INSUNITS not set). Set the scale by two points or a "
                 "known dimension, as for a PDF.")
    if escape_entities:
        n.append(f"{escape_entities} lines on layers named as escape routes were drawn green so they are read as escape "
                 "routes. Check them on the drawing check screen.")
    if out["hidden_layer_entities"]:
        n.append(f"{out['hidden_layer_entities']} entities on layers that are off or frozen were left out.")
    if out["skipped"]:
        n.append("Not drawn: " + ", ".join(f"{k} ({v})" for k, v in sorted(out["skipped"].items())) + ".")
    if stray:
        n.append("Some entities lie far outside the main drawing and are off the page. Check the DXF for stray objects.")
    if out["truncated"]:
        n.append(f"The drawing is very large; only the first {MAX_PRIMITIVES} objects were drawn.")
    if out["errors"]:
        n.append(f"{len(out['errors'])} entities could not be drawn.")
    n.append("Model space only; paper space layouts and title blocks are not read.")
    return n


def calibration_from_import(info: dict):
    """Suggested calibration from the DXF units (engineer confirms, as for any suggestion)."""
    from ..models import Calibration

    mpu = info.get("metres_per_page_unit")
    if not mpu:
        return Calibration()
    return Calibration(status="suggested", metres_per_unit=mpu, method="cad_units", confidence="high",
                       note=f"From the DXF units ({info['units']}): 1 page unit = {mpu:.6g} m.")


def page_to_drawing(info: dict, x: float, y: float) -> tuple[float, float]:
    """Page point back to DXF drawing coordinates (for reports and exports)."""
    t = info["transform"]
    return t["x0"] + (x - t["ox"]) / t["s"], t["y1"] - (y - t["oy"]) / t["s"]


def drawing_to_page(info: dict, x: float, y: float) -> tuple[float, float]:
    t = info["transform"]
    return t["ox"] + (x - t["x0"]) * t["s"], t["oy"] + (t["y1"] - y) * t["s"]
