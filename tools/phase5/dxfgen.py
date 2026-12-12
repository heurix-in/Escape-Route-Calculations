"""Phase 5: synthetic Plant B as a DXF, for testing DXF import.

Same plant layout as tools/phase2/plotgen.py (``plant_b()``), drawn the way a CAD plot plan
usually is: in metres ($INSUNITS = 6), in site coordinates (east 1000 m / north 2400 m
offset, y up), on layers, with block references for vessels, doors and muster symbols,
real DIMENSION entities, a solid hatch on buildings, a pattern hatch on the transformer
yard, dash-dot unit battery limits, TEXT and MTEXT labels, and an off layer that must not
be drawn. Escape routes (variant "routes") are on layer ESCAPE-ROUTE with a green layer
colour; variant "layer-only" puts them on that layer in the default (white/black) colour,
so only the layer name says what they are; variant "unmarked" has no routes.

The truth file is the Phase 2 truth with every page coordinate moved to where the DXF
import draws it, so the Phase 2 measuring tool can be used unchanged.

Usage: python dxfgen.py OUT_DIR
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "phase2"))
import plotgen  # noqa: E402

E0, N0 = 1000.0, 2400.0


def W(p):
    """Layout metres (y down) -> DXF site coordinates (y up)."""
    return (E0 + p[0], N0 - p[1])


def make(L: dict, variant: str = "routes"):
    import ezdxf
    from ezdxf.enums import TextEntityAlignment

    doc = ezdxf.new("R2013", setup=True)
    doc.header["$INSUNITS"] = 6
    doc.header["$MEASUREMENT"] = 1
    msp = doc.modelspace()
    lay = doc.layers
    lay.add("ROAD", color=8)
    lay.add("UNIT-BL", color=250, linetype="DASHDOT")
    lay.add("BUND", color=7)
    lay.add("EQUIPMENT", color=7)
    lay.add("BUILDING", color=7)
    lay.add("BUILDING-FILL", color=9)
    lay.add("RESTRICTED", color=7)
    lay.add("DIMS", color=7)
    lay.add("MUSTER", color=3)
    lay.add("TEXT", color=7)
    lay.add("BOUNDARY", color=7, linetype="PHANTOM")
    lay.add("GRID", color=254)
    off = lay.add("XREF-UNDERGROUND", color=1)
    off.off()
    lay.add("ESCAPE-ROUTE", color=3 if variant == "routes" else 7, linetype="DASHED")
    # blocks
    v = doc.blocks.new("VESSEL")
    v.add_circle((0, 0), 1.0)
    d = doc.blocks.new("DOOR")
    d.add_lwpolyline([(-1.5, -0.8), (1.5, -0.8), (1.5, 0.8), (-1.5, 0.8)], close=True)
    m = doc.blocks.new("MUSTER-SYM")
    m.add_lwpolyline([(-3, -3), (3, -3), (3, 3), (-3, 3)], close=True, dxfattribs=dict(color=0, lineweight=50))
    m.add_line((-3, -3), (3, 3), dxfattribs=dict(color=0))
    m.add_line((-3, 3), (3, -3), dxfattribs=dict(color=0))
    m.add_attdef("NAME", (4, -1), dxfattribs=dict(height=2.0))
    # boundary and grid
    sx0, sy0, sx1, sy1 = L["site"]
    msp.add_lwpolyline([W((sx0 - 5, sy0 - 5)), W((sx1 + 5, sy0 - 5)), W((sx1 + 5, sy1 + 5)), W((sx0 - 5, sy1 + 5))],
                       close=True, dxfattribs=dict(layer="BOUNDARY", lineweight=50))
    for gx in range(0, int(sx1) + 1, 50):
        msp.add_line(W((gx, sy0 - 15)), W((gx, sy1 + 10)), dxfattribs=dict(layer="GRID", lineweight=9))
    for gy in range(0, int(sy1) + 1, 50):
        msp.add_line(W((sx0 - 15, gy)), W((sx1 + 10, gy)), dxfattribs=dict(layer="GRID", lineweight=9))
    for gx in range(0, int(sx1) + 1, 100):
        msp.add_text(f"E {int(E0 + gx)}", height=1.6, dxfattribs=dict(layer="GRID")).set_placement(W((gx + 1, sy0 - 9)))
    # roads: edge lines broken at crossings (as in the PDF test plans)
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    rw = L["road_w"] / 2
    road_polys = unary_union([LineString(r["pts"]).buffer(rw, cap_style=2) for r in L["roads"]])
    for poly in getattr(road_polys, "geoms", [road_polys]):
        for ring in [poly.exterior] + list(poly.interiors):
            c = list(ring.coords)
            for i in range(len(c) - 1):
                msp.add_line(W(c[i]), W(c[i + 1]), dxfattribs=dict(layer="ROAD", lineweight=25))
    # units
    for u in L["units"]:
        x0, y0, x1, y1 = u["rect"]
        msp.add_lwpolyline([W((x0, y0)), W((x1, y0)), W((x1, y1)), W((x0, y1))], close=True,
                           dxfattribs=dict(layer="UNIT-BL", lineweight=25))
        msp.add_text(u["label"], height=2.6, dxfattribs=dict(layer="TEXT")).set_placement(W((x0 + 3, y0 + 8)))
    b = L["bund"]["rect"]
    for k in (0, 1.5):
        msp.add_lwpolyline([W((b[0] + k, b[1] + k)), W((b[2] - k, b[1] + k)), W((b[2] - k, b[3] - k)), W((b[0] + k, b[3] - k))],
                           close=True, dxfattribs=dict(layer="BUND", lineweight=50 if k == 0 else 18))
    msp.add_mtext(L["bund"]["label"], dxfattribs=dict(layer="TEXT", char_height=2.6, insert=W((b[0] + 3, b[1] + 6))))
    # equipment: vessels as block references, skids as polylines
    for e in L["equipment"]:
        if "c" in e:
            msp.add_blockref("VESSEL", W(e["c"]), dxfattribs=dict(layer="EQUIPMENT", xscale=e["r"], yscale=e["r"]))
            msp.add_text(e["tag"], height=1.6, dxfattribs=dict(layer="TEXT")).set_placement(W((e["c"][0] + e["r"] + 1, e["c"][1])))
        else:
            x0, y0, x1, y1 = e["rect"]
            msp.add_lwpolyline([W((x0, y0)), W((x1, y0)), W((x1, y1)), W((x0, y1))], close=True,
                               dxfattribs=dict(layer="EQUIPMENT", lineweight=25))
            msp.add_text(e["tag"], height=1.6, dxfattribs=dict(layer="TEXT")).set_placement(W((x1 + 1, y0 + 3)))
    # buildings: solid hatch + outline + door block
    for bl in L["buildings"]:
        x0, y0, x1, y1 = bl["rect"]
        pts = [W((x0, y0)), W((x1, y0)), W((x1, y1)), W((x0, y1))]
        h = msp.add_hatch(color=254, dxfattribs=dict(layer="BUILDING-FILL"))
        h.paths.add_polyline_path(pts, is_closed=True)
        msp.add_lwpolyline(pts, close=True, dxfattribs=dict(layer="BUILDING", lineweight=40))
        rot = 90 if bl["door"][0] in (x0, x1) else 0
        msp.add_blockref("DOOR", W(bl["door"]), dxfattribs=dict(layer="BUILDING", rotation=rot))
        msp.add_text(bl["label"], height=2.0, dxfattribs=dict(layer="TEXT")).set_placement(W((x0 + 2, (y0 + y1) / 2)))
    # restricted yard: outline + ANSI31 pattern
    x0, y0, x1, y1 = L["restricted"]["rect"]
    pts = [W((x0, y0)), W((x1, y0)), W((x1, y1)), W((x0, y1))]
    msp.add_lwpolyline(pts, close=True, dxfattribs=dict(layer="RESTRICTED", lineweight=35))
    hh = msp.add_hatch(dxfattribs=dict(layer="RESTRICTED"))
    hh.set_pattern_fill("ANSI31", scale=1.0)
    hh.paths.add_polyline_path(pts, is_closed=True)
    msp.add_text(L["restricted"]["label"], height=2.0, dxfattribs=dict(layer="TEXT")).set_placement(W((x0, y1 + 7)))
    # dimensions (real DIMENSION entities, rendered to their blocks)
    for dm in L["dims"]:
        a, b2 = W(dm["a"]), W(dm["b"])
        if dm.get("vertical"):
            dim = msp.add_linear_dim(base=(a[0] - 3, (a[1] + b2[1]) / 2), p1=a, p2=b2, angle=90,
                                     dxfattribs=dict(layer="DIMS"), override=dict(dimtxt=2.0, dimasz=1.5, dimlfac=1.0, dimpost="<> m", dimdec=1))
        else:
            dim = msp.add_linear_dim(base=((a[0] + b2[0]) / 2, a[1] + 3), p1=a, p2=b2,
                                     dxfattribs=dict(layer="DIMS"), override=dict(dimtxt=2.0, dimasz=1.5, dimlfac=1.0, dimpost="<> m", dimdec=1))
        dim.render()
    # muster symbols with an attribute for the name
    for mu in L["musters"]:
        ref = msp.add_blockref("MUSTER-SYM", W(mu["pos"]), dxfattribs=dict(layer="MUSTER"))
        ref.add_auto_attribs(dict(NAME=mu["label"]))
    # something on an off layer: must not be drawn (it would otherwise cut across the plant)
    msp.add_line(W((0, 190)), W((540, 190)), dxfattribs=dict(layer="XREF-UNDERGROUND", lineweight=70))
    # escape routes (dashed, on their own layer)
    if variant in ("routes", "layer-only"):
        G = plotgen._truth_graph(L)
        for a, b2 in G.edges():
            if math.dist(a, b2) < 0.5:
                continue
            msp.add_line(W(a), W(b2), dxfattribs=dict(layer="ESCAPE-ROUTE", lineweight=70))
    return doc


def write(out: Path, variant: str = "routes") -> tuple[Path, Path]:
    """Write plant-b-<variant>.dxf and its truth file (page coordinates as the DXF import draws them)."""
    sys.path.insert(0, str(HERE.parents[1] / "backend"))
    from evaq.cad import dxf_import

    out.mkdir(parents=True, exist_ok=True)
    L = plotgen.plant_b()
    doc = make(L, variant)
    dxf = out / f"plant-b-{variant}.dxf"
    doc.saveas(dxf)
    _, info = dxf_import.dxf_to_pdf(dxf.read_bytes())
    T = plotgen.truth(L)
    pl = plotgen.Plant(L["ratio"])

    def move(p):  # plotgen page -> layout metres -> DXF -> DXF-import page
        xm, ym = (p[0] - pl.x0) * pl.mpu, (p[1] - pl.y0) * pl.mpu
        return [round(v, 2) for v in dxf_import.drawing_to_page(info, *W((xm, ym)))]

    def walk(o, key=""):
        if isinstance(o, dict):
            return {k: (walk(v, k) if k != "r" else (v * pl.mpu / info["metres_per_page_unit"] if v else v))
                    for k, v in o.items()}
        if isinstance(o, list):
            if len(o) == 2 and all(isinstance(v, (int, float)) for v in o) and ("page" in key or key in ("c", "pts")):
                return move(o)
            if len(o) == 4 and all(isinstance(v, (int, float)) for v in o) and key in ("rect", "restricted_page"):
                a, b = move(o[:2]), move(o[2:])
                return [min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])]
            return [walk(v, key) for v in o]
        return o

    T2 = walk(T)
    T2["metres_per_unit"] = info["metres_per_page_unit"]
    T2["scale_ratio"] = info["metres_per_page_unit"] * 1000 / (25.4 / 72)
    T2["page_origin"] = None
    T2["source"] = f"Phase 2 plant B truth, moved to the DXF import page ({variant})"
    truth_path = out / "plant-b-dxf-truth.json"
    truth_path.write_text(json.dumps(T2, indent=1))
    return dxf, truth_path


if __name__ == "__main__":
    o = Path(sys.argv[1])
    for var in ("routes", "layer-only", "unmarked"):
        print(write(o, var))
