"""Phase 2 plot-plan reader: one pass from a drawing to a reviewable route network.

The reader works on what plot plans are made of – straight lines, closed outlines
and labels – and returns everything as *proposals* for the engineer to check:

* **Escape routes drawn in green** (vector or scanned): read with the green-route
  readers; joins across gaps carry a confidence and the gap length.
* **No routes drawn**: roads are found as pairs of parallel lines of the same
  line style, 3–25 m apart and much longer than wide; their centre-lines form the
  network. Crossing and T-junction roads are joined (joins are recorded).
* **Obstacles and areas** from closed outlines: filled or labelled buildings and
  small closed equipment outlines become proposed obstacle zones, hatched outlines
  or 'NO ACCESS' labels become restricted zones, large or dashed outlines (units,
  tank farms, battery limits) are areas – crossable, and used for start points.
* **Access legs**: start and muster points are joined to the nearest one or two
  roads by a straight leg, an L-shaped leg or a short grid path around obstacles.
* **Suggestions**: start points (units, tank farms, occupied buildings – at a
  door marker where one is drawn) and muster points (MUSTER / ASSEMBLY / MP / EAA
  labels and green box symbols). They are *proposed* and never used in a
  calculation until confirmed.

Nothing here is accepted automatically. Every item carries ``status='proposed'``,
a ``confidence`` and, where relevant, the reason it needs review.
"""
from __future__ import annotations

import heapq
import math
import re
from typing import Optional

import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.prepared import prep

from .segments import angle_diff, merge_collinear, node_segments, seg_angle, seg_len

# scanned sheets (open items): looser tolerances for lines read from pixels
SCAN_MERGE_OFF_PX = 3.0  # collinear merge: lines within 3 px of each other
SCAN_MERGE_GAP_PX = 12.0  # collinear merge: bridge breaks up to 12 px (scan drop-outs, crossing lines)
SCAN_PAIR_OFFSET_M = 1.0  # two road edges may differ in offset along their length by up to 1 m

BUILDING_RE = re.compile(
    r"\b(CCR|CONTROL\s*(ROOM|BUILDING|BLDG)?|SUB-?\s?STATION|SS-?\d+|MCC|WORKSHOP|WAREHOUSE|OFFICE|BUILDING|BLDG|"
    r"LAB(ORATORY)?|CANTEEN|GUARD\s*HOUSE|SATELLITE|PIB|SHELTER|CLINIC|FIRE\s*STATION)\b", re.I)
AREA_RE = re.compile(r"\b(UNIT[- ]?\d+|U-?\d{3}|AREA|PLANT|TRAIN|TANK\s*FARM|TANKAGE|BUND|COMPRESSION|PROCESS|"
                     r"DEHYDRATION|STABILI[SZ]ATION|SEPARATION|UTILIT(Y|IES)|PIPE\s*RACK|MANIFOLD|SKID\s*AREA)\b", re.I)
MUSTER_RE = re.compile(r"(MUSTER|ASSEMBLY|\bEAA\b|\bEAA-?\d+|\bMP-?\d+\b|\bAP-?\d+\b|REFUGE|SAFE\s*HAVEN|ASSY\s*P)", re.I)
SHEET_RE = re.compile(r"\b(LEGEND|SCALE|DWG|DRAWING\s*(NO|NUMBER)|TITLE|REV(ISION)?|NOTES|KEY\s*PLAN|CLIENT|APPROVED|CHECKED)\b", re.I)
RESTRICT_RE = re.compile(r"NO\s*ACCESS|RESTRICTED|NO\s*ENTRY|PROHIBITED|KEEP\s*OUT|TRANSFORMER\s*YARD|FLARE", re.I)
NOT_AREA_LABEL_RE = re.compile(r"^(E|N)\s*\d+$", re.I)  # grid labels


# ---------------------------------------------------------------------------
# Vector primitives
# ---------------------------------------------------------------------------


def _style(d) -> tuple:
    c = d.get("color")
    return (tuple(round(v, 2) for v in c) if c else None, round(float(d.get("width") or 0), 1), str(d.get("dashes") or "[] 0"))


def _is_green(rgb) -> bool:
    from ..pdf.ingest import is_green

    return is_green(rgb)


def _bezier(p0, p1, p2, p3, n=6):
    out = []
    for i in range(1, n + 1):
        t = i / n
        mt = 1 - t
        out.append((mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
                    mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1]))
    return out


def read_vector(page) -> dict:
    """Line segments (with line style) and closed outlines from the PDF content stream."""
    m = page.rotation_matrix
    tp = lambda p: (float((p * m).x), float((p * m).y))  # noqa: E731
    segs, shapes = [], []
    for di, d in enumerate(page.get_drawings()):
        st = _style(d)
        fill = d.get("fill")
        green = _is_green(d.get("color")) or _is_green(fill)
        ring: list = []
        rings: list = []
        for it in d["items"]:
            op = it[0]
            if op == "l":
                a, b = tp(it[1]), tp(it[2])
                if d.get("color") is not None:
                    segs.append(dict(a=a, b=b, style=st, op="l", di=di, green=green))
                if ring and math.dist(ring[-1], a) < 0.5:
                    ring.append(b)
                else:
                    if len(ring) > 2:
                        rings.append(ring)
                    ring = [a, b]
            elif op == "c":
                pts = [tp(p) for p in it[1:5]]
                if ring and math.dist(ring[-1], pts[0]) < 0.5:
                    ring += _bezier(*pts)
                else:
                    if len(ring) > 2:
                        rings.append(ring)
                    ring = [pts[0]] + _bezier(*pts)
            elif op in ("re", "qu"):
                if op == "re":
                    import pymupdf as fitz

                    r = fitz.Rect(it[1]) * m
                    q = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
                else:
                    qq = it[1]
                    q = [tp(qq.ul), tp(qq.ur), tp(qq.lr), tp(qq.ll)]
                rings.append(q + [q[0]])
                if d.get("color") is not None:
                    for k in range(4):
                        segs.append(dict(a=q[k], b=q[(k + 1) % 4], style=st, op="re", di=di, green=green))
        if len(ring) > 2:
            rings.append(ring)
        for rg in rings:
            closed = math.dist(rg[0], rg[-1]) < 1.0 or bool(d.get("closePath"))
            if not closed or len(rg) < 4:
                continue
            try:
                poly = Polygon(rg).buffer(0)
            except Exception:
                continue
            if poly.is_empty or poly.area < 1.0:
                continue
            shapes.append(dict(poly=poly, style=st, fill=list(fill) if fill else None, di=di, green=green,
                               dashed=st[2] not in ("[] 0", "[] 0.0", "None")))
    return dict(segs=segs, shapes=shapes)


def _white(fill) -> bool:
    return fill is None or min(fill[:3]) > 0.97


# ---------------------------------------------------------------------------
# Sheet layout: frame, title block and legend are not part of the plant
# ---------------------------------------------------------------------------


def sheet_exclusions(page, shapes: list[dict], texts: list[dict]) -> list:
    W, H = page.rect.width, page.rect.height
    out = []
    for s in shapes:
        x0, y0, x1, y1 = s["poly"].bounds
        w, h = x1 - x0, y1 - y0
        if w > 0.9 * W and h > 0.9 * H:
            continue  # sheet frame
        if w < 0.35 * W and h > 0.4 * H or (w < 0.45 * W and h < 0.3 * H and (x0 > 0.6 * W or y0 > 0.7 * H)):
            inside = [t for t in texts if s["poly"].contains(Point(_tc(t)))]
            if any(SHEET_RE.search(t["text"]) for t in inside):
                out.append(s["poly"].buffer(2))
    # a legend without its own box: a region around the word LEGEND
    for t in texts:
        if re.fullmatch(r"\s*(LEGEND|KEY)\s*", t["text"], re.I) and not any(p.contains(Point(_tc(t))) for p in out):
            x0, y0, x1, y1 = t["bbox"]
            out.append(box(x0 - 20, y0 - 10, x0 + 0.12 * W, y0 + 0.12 * H))
    return out


def group_words(texts: list[dict]) -> list[dict]:
    """Join OCR words that sit on one line next to each other into phrases ('UNIT-200' 'DEHYDRATION')."""
    items = sorted(texts, key=lambda t: (round((t["bbox"][1] + t["bbox"][3]) / 2 / 4), t["bbox"][0]))
    out: list[dict] = []
    for t in items:
        x0, y0, x1, y1 = t["bbox"]
        h = max(1.0, y1 - y0)
        if out:
            o = out[-1]
            ox0, oy0, ox1, oy1 = o["bbox"]
            same_line = abs((y0 + y1) / 2 - (oy0 + oy1) / 2) < 0.5 * h
            if same_line and 0 <= x0 - ox1 < 1.2 * h:
                o["text"] = o["text"] + " " + t["text"]
                o["bbox"] = [min(ox0, x0), min(oy0, y0), max(ox1, x1), max(oy1, y1)]
                continue
        out.append(dict(t, bbox=list(t["bbox"])))
    return out


def raster_sheet_exclusions(page, texts: list[dict]) -> list:
    """Title block / legend on a scan: the column at the right (or band at the bottom) holding sheet words."""
    W, H = page.rect.width, page.rect.height
    right = [t for t in texts if SHEET_RE.search(t["text"]) and t["bbox"][0] > 0.7 * W]
    out = []
    if right:
        x0 = min(t["bbox"][0] for t in right) - 15
        out.append(box(x0, 0, W, H))
    bottom = [t for t in texts if SHEET_RE.search(t["text"]) and t["bbox"][1] > 0.8 * H and t["bbox"][0] <= 0.7 * W]
    if bottom:
        y0 = min(t["bbox"][1] for t in bottom) - 15
        out.append(box(0, y0, W, H))
    return out


def _tc(t) -> tuple[float, float]:
    x0, y0, x1, y1 = t["bbox"]
    return ((x0 + x1) / 2, (y0 + y1) / 2)


def _in_any(p, polys) -> bool:
    P = Point(p)
    return any(g.contains(P) for g in polys)


def _text_excluded(t, polys) -> bool:
    """A label is sheet furniture only when it lies wholly inside the title block / legend."""
    x0, y0, x1, y1 = t["bbox"]
    b = box(x0, y0, x1, y1)
    return any(g.contains(b) for g in polys)


# ---------------------------------------------------------------------------
# Roads from parallel line pairs
# ---------------------------------------------------------------------------


def find_roads(segs: list[dict], mpu: float, excl: list, min_w_m=3.0, max_w_m=25.0,
               merge_off_tol: float = 0.3, merge_gap_tol: float = 0.5, pair_offset_tol_m: float = 0.5,
               between_any_style: bool = False) -> list[dict]:
    """Road centre-lines from pairs of parallel same-style lines (double-line roads).

    The merge and pairing tolerances default to the vector values; scanned sheets pass looser ones
    (page units for the merge, metres for the pair offset). With ``between_any_style`` a parallel line of
    any line style between the two edges (e.g. the pipes of a pipe rack, read as lighter lines from a
    scan) stops the pair being taken as one road."""
    cand_by_style: dict = {}
    for s in segs:
        if s["green"] or s["op"] != "l" or s["style"][0] is None:
            continue
        L = math.dist(s["a"], s["b"]) * mpu
        if L < 10:
            continue
        mid = ((s["a"][0] + s["b"][0]) / 2, (s["a"][1] + s["b"][1]) / 2)
        if _in_any(mid, excl):
            continue
        cand_by_style.setdefault(s["style"], []).append((s["a"], s["b"]))
    roads = []
    all_lines = []
    if between_any_style:
        for lst in cand_by_style.values():
            all_lines += merge_collinear(lst, ang_tol=1.0, off_tol=merge_off_tol, gap_tol=merge_gap_tol)
    for style, lst in cand_by_style.items():
        if "[] 0" not in style[2] and style[2] not in ("None",):
            continue  # dashed / chain lines are boundaries, grid or centre-lines – not road edges
        lines = merge_collinear(lst, ang_tol=1.0, off_tol=merge_off_tol, gap_tol=merge_gap_tol)
        lines = [l for l in lines if seg_len(l) * mpu >= 15]
        check_lines = all_lines if between_any_style else lines
        pairs = []
        for i in range(len(lines)):
            a, b = lines[i]
            Li = seg_len(lines[i])
            ux, uy = (b[0] - a[0]) / Li, (b[1] - a[1]) / Li
            nx, ny = -uy, ux
            for j in range(i + 1, len(lines)):
                if angle_diff(seg_angle(lines[i]), seg_angle(lines[j])) > 1.5:
                    continue
                c, d = lines[j]
                oc = (c[0] - a[0]) * nx + (c[1] - a[1]) * ny
                od = (d[0] - a[0]) * nx + (d[1] - a[1]) * ny
                if abs(oc - od) * mpu > pair_offset_tol_m:
                    continue
                sep = (oc + od) / 2
                if not (min_w_m <= abs(sep) * mpu <= max_w_m):
                    continue
                tc = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
                td = (d[0] - a[0]) * ux + (d[1] - a[1]) * uy
                s0, s1 = max(0.0, min(tc, td)), min(Li, max(tc, td))
                ov = (s1 - s0) * mpu
                if ov < max(15.0, 4 * abs(sep) * mpu):
                    continue
                pairs.append((abs(sep), i, j, s0, s1, sep, (a, ux, uy, nx, ny)))
        pairs.sort()
        used: dict[int, list] = {}

        def free(k, lo, hi, line_k):
            # interval of line k in its own parameter, projected via endpoints
            for (u0, u1) in used.get(k, []):
                if min(hi, u1) - max(lo, u0) > 0.5 * (hi - lo):
                    return False
            return True

        for sep_abs, i, j, s0, s1, sep, (a, ux, uy, nx, ny) in pairs:
            # parameters on line j for the overlap
            c, d = lines[j]
            Lj = seg_len(lines[j])
            vx, vy = (d[0] - c[0]) / Lj, (d[1] - c[1]) / Lj
            p0 = (a[0] + ux * s0 + nx * sep, a[1] + uy * s0 + ny * sep)
            p1 = (a[0] + ux * s1 + nx * sep, a[1] + uy * s1 + ny * sep)
            t0 = (p0[0] - c[0]) * vx + (p0[1] - c[1]) * vy
            t1 = (p1[0] - c[0]) * vx + (p1[1] - c[1]) * vy
            if not free(i, s0, s1, lines[i]) or not free(j, min(t0, t1), max(t0, t1), lines[j]):
                continue
            # another parallel line strictly between the two edges means this is not one road
            between = False
            inner_cover = 0.0  # length of broken inner lines (scans), added up
            for k, other in enumerate(check_lines):
                if (not between_any_style and k in (i, j)) or angle_diff(seg_angle(other), seg_angle(lines[i])) > 1.5:
                    continue
                oo = [((q[0] - a[0]) * nx + (q[1] - a[1]) * ny) for q in other]
                if all(0.15 * abs(sep) < abs(o) < 0.85 * abs(sep) and o * sep > 0 for o in oo):
                    to = sorted(((q[0] - a[0]) * ux + (q[1] - a[1]) * uy) for q in other)
                    ov_k = min(to[1], s1) - max(to[0], s0)
                    if ov_k > 0.3 * (s1 - s0):
                        between = True
                        break
                    if between_any_style and ov_k > 0:
                        inner_cover += ov_k
            if between_any_style and inner_cover > 0.3 * (s1 - s0):
                between = True
            if between:
                continue
            used.setdefault(i, []).append((s0, s1))
            used.setdefault(j, []).append((min(t0, t1), max(t0, t1)))
            h = sep / 2
            roads.append(dict(a=(a[0] + ux * s0 + nx * h, a[1] + uy * s0 + ny * h),
                              b=(a[0] + ux * s1 + nx * h, a[1] + uy * s1 + ny * h),
                              width_m=round(abs(sep) * mpu, 2), style=style))
    return roads


def road_network(roads: list[dict], mpu: float) -> dict:
    """Join road centre-line pieces: collinear pieces across junctions, dangling ends onto crossing roads."""
    if not roads:
        return dict(nodes=[], edges=[])
    wmax = max(r["width_m"] for r in roads)
    cl = merge_collinear([(r["a"], r["b"]) for r in roads], ang_tol=2.0, off_tol=1.5 / mpu, gap_tol=1.3 * wmax / mpu)
    net = node_segments(cl, join_tol=(0.8 * wmax + 2.0) / mpu, snap_tol=0.5 / mpu)
    # width per edge: nearest road piece
    widths = []
    for u, v, _g in net["edges"]:
        a, b = net["nodes"][u], net["nodes"][v]
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        best = min(roads, key=lambda r: LineString([r["a"], r["b"]]).distance(Point(mid)))
        widths.append(best["width_m"])
    net["widths"] = widths
    return net


# ---------------------------------------------------------------------------
# Obstacles, restricted zones, areas, door markers
# ---------------------------------------------------------------------------


def classify_shapes(shapes: list[dict], segs: list[dict], texts: list[dict], mpu: float, excl: list,
                    page_area: float) -> dict:
    a2 = mpu * mpu
    cands = []
    for s in shapes:
        if s["green"]:
            continue
        poly = s["poly"]
        area_m2 = poly.area * a2
        if area_m2 < 3.0 or poly.area > 0.5 * page_area:
            continue
        if _in_any(poly.representative_point().coords[0], excl):
            continue
        cands.append(dict(s, area_m2=area_m2))
    # remove duplicates (inner wall of a double outline, same rectangle drawn twice)
    cands.sort(key=lambda s: -s["poly"].area)
    # door markers: tiny outlines sitting on the outline of a larger one
    doors, rest = [], []
    for s in cands:
        x0, y0, x1, y1 = s["poly"].bounds
        if s["area_m2"] < 30 and max(x1 - x0, y1 - y0) * mpu < 8:
            host = next((o for o in cands if o is not s and o["area_m2"] > 4 * s["area_m2"]
                         and o["poly"].exterior.distance(s["poly"].centroid) < 2.0 / mpu), None)
            if host is not None:
                doors.append(dict(x=s["poly"].centroid.x, y=s["poly"].centroid.y, host=id(host)))
                continue
        rest.append(s)
    # labels
    lab = [t for t in texts if not _text_excluded(t, excl)]
    out_obst, out_restr, areas = [], [], []
    seen_polys: list = []
    shape_dis = {sh["di"] for sh in shapes}
    for s in rest:
        poly = s["poly"]
        dup = False
        for q in seen_polys:
            inter = q.intersection(poly).area
            if inter > 0.85 * poly.area and q.area < 1.25 * poly.area:
                dup = True
                break
        if dup:
            continue
        seen_polys.append(poly)
        inside = [t for t in lab if poly.contains(Point(_tc(t)))]
        # labels just outside a small outline (equipment tags) belong to it only for naming
        names = [t["text"] for t in inside]
        texts_up = " ".join(names)
        # hatching: several short parallel lines inside the outline
        # hatching: several loose (not part of an outline) diagonal parallel lines inside the outline
        inner = [g for g in segs if g["di"] != s["di"] and not g["green"] and g["op"] == "l" and g["di"] not in shape_dis
                 and poly.buffer(0.5).contains(Point(g["a"])) and poly.buffer(0.5).contains(Point(g["b"]))]
        hatch = 5 if s.get("hatched") else 0  # scans: hatching found on the image
        if not hatch and len(inner) >= 5:
            angs = [round(seg_angle((g["a"], g["b"])) / 5) for g in inner
                    if 20 <= seg_angle((g["a"], g["b"])) % 90 <= 70]
            hatch = max([angs.count(v) for v in set(angs)] + [0])
        outline_kind = "rect" if len(poly.exterior.coords) <= 6 else "round" if poly.area / max(poly.convex_hull.area, 1e-9) > 0.97 and len(poly.exterior.coords) > 12 else "poly"
        filled = not _white(s["fill"])
        named = [n for n in names if AREA_RE.search(n) or BUILDING_RE.search(n) or RESTRICT_RE.search(n)]
        label = (named[0] if named else ", ".join(n for n in names if not NOT_AREA_LABEL_RE.match(n)))[:80]
        nearby_restrict = [t for t in lab if RESTRICT_RE.search(t["text"]) and poly.exterior.distance(Point(_tc(t))) < 12.0 / mpu]
        base = dict(poly=poly, area_m2=round(s["area_m2"], 1), label=label, id=id(s), di=s["di"])
        if hatch >= 5 or (RESTRICT_RE.search(texts_up) or nearby_restrict) and s["area_m2"] < 20000:
            why = "hatched outline" if hatch >= 5 else "labelled no access / restricted"
            if nearby_restrict and not label:
                base["label"] = nearby_restrict[0]["text"][:80]
            out_restr.append(dict(base, kind="restricted", confidence=0.7 if hatch >= 5 else 0.6, reason=why))
        elif s["dashed"] and s["area_m2"] > 200:
            areas.append(dict(base, kind="area", reason="dashed outline (battery limit)"))
        elif BUILDING_RE.search(texts_up) and s["area_m2"] < 20000:
            out_obst.append(dict(base, kind="building", confidence=0.75, reason="outline labelled as a building"))
        elif AREA_RE.search(texts_up):
            areas.append(dict(base, kind="area", reason="labelled area"))
        elif filled and s["area_m2"] < 20000:
            out_obst.append(dict(base, kind="building", confidence=0.65, reason="filled outline (building)"))
        elif s["area_m2"] <= 3000:
            out_obst.append(dict(base, kind="equipment", confidence=0.6 if outline_kind != "poly" else 0.5,
                                 reason=f"closed {'circular' if outline_kind == 'round' else 'rectangular' if outline_kind == 'rect' else ''} outline (equipment)".replace("  ", " ")))
        else:
            areas.append(dict(base, kind="area", reason="large closed outline"))
    # doors belong to buildings or areas
    for dd in doors:
        dd["host_poly"] = next((s["poly"] for s in cands if id(s) == dd["host"]), None)
    return dict(obstacles=out_obst, restricted=out_restr, areas=areas, doors=doors)


# ---------------------------------------------------------------------------
# Access legs (start / muster point → network)
# ---------------------------------------------------------------------------


class Blocker:
    def __init__(self, polys: list, mpu: float, clearance_m: float = 0.5):
        self.polys = polys
        self.mpu = mpu
        self.union = unary_union(polys) if polys else None
        self.inflated = self.union.buffer(clearance_m / mpu) if self.union is not None else None
        self._prep = prep(self.inflated) if self.inflated is not None else None

    def blocked_line(self, pts, ignore=None) -> bool:
        if self.inflated is None:
            return False
        ls = LineString(pts)
        geom = self.inflated if ignore is None else self.inflated.difference(ignore)
        return ls.intersection(geom).length * self.mpu > 0.05

    def free_point(self, p, ignore=None) -> bool:
        if self.inflated is None:
            return True
        geom = self.inflated if ignore is None else self.inflated.difference(ignore)
        return not geom.contains(Point(p))


def _grid_path(p, q, blk: Blocker, ignore, cell_u: float, margin_u: float, max_cells: int = 250000):
    """A* on a coarse grid between p and q avoiding inflated obstacles; result string-pulled."""
    x0, y0 = min(p[0], q[0]) - margin_u, min(p[1], q[1]) - margin_u
    x1, y1 = max(p[0], q[0]) + margin_u, max(p[1], q[1]) + margin_u
    nx_, ny_ = int((x1 - x0) / cell_u) + 1, int((y1 - y0) / cell_u) + 1
    if nx_ * ny_ > max_cells:
        return None
    geom = blk.inflated if ignore is None else blk.inflated.difference(ignore)
    pg = prep(geom)
    occ = np.zeros((ny_, nx_), bool)
    # rasterise obstacle polygons cheaply: test cell centres inside the bounding boxes of each obstacle
    for poly in getattr(geom, "geoms", [geom]):
        bx0, by0, bx1, by1 = poly.bounds
        i0, i1 = max(0, int((bx0 - x0) / cell_u)), min(nx_ - 1, int((bx1 - x0) / cell_u) + 1)
        j0, j1 = max(0, int((by0 - y0) / cell_u)), min(ny_ - 1, int((by1 - y0) / cell_u) + 1)
        pp = prep(poly)
        for j in range(j0, j1 + 1):
            for i in range(i0, i1 + 1):
                if pp.contains(Point(x0 + (i + 0.5) * cell_u, y0 + (j + 0.5) * cell_u)):
                    occ[j, i] = True

    def cell(pt):
        return (min(ny_ - 1, max(0, int((pt[1] - y0) / cell_u))), min(nx_ - 1, max(0, int((pt[0] - x0) / cell_u))))

    s, g = cell(p), cell(q)
    occ[s] = False
    occ[g] = False
    openh = [(0.0, s)]
    cost = {s: 0.0}
    prev = {}
    steps = [(-1, 0, 1), (1, 0, 1), (0, -1, 1), (0, 1, 1), (-1, -1, 1.414), (-1, 1, 1.414), (1, -1, 1.414), (1, 1, 1.414)]
    while openh:
        _, c = heapq.heappop(openh)
        if c == g:
            break
        for dj, di, w in steps:
            n = (c[0] + dj, c[1] + di)
            if not (0 <= n[0] < ny_ and 0 <= n[1] < nx_) or occ[n]:
                continue
            nc = cost[c] + w
            if nc < cost.get(n, 1e18):
                cost[n] = nc
                prev[n] = c
                heapq.heappush(openh, (nc + math.hypot(n[0] - g[0], n[1] - g[1]), n))
    if g not in prev and g != s:
        return None
    path = [g]
    while path[-1] != s:
        path.append(prev[path[-1]])
    path.reverse()
    pts = [p] + [(x0 + (c[1] + 0.5) * cell_u, y0 + (c[0] + 0.5) * cell_u) for c in path[1:-1]] + [q]
    # string pulling
    out = [pts[0]]
    k = 0
    while k < len(pts) - 1:
        nxt = len(pts) - 1
        while nxt > k + 1 and blk.blocked_line([pts[k], pts[nxt]], ignore):
            nxt -= 1
        out.append(pts[nxt])
        k = nxt
    del pg
    return out


def plan_leg(p, net_lines: list, blk: Blocker, mpu: float, max_leg_m: float = 300.0, own=None, max_legs: int = 2) -> list[dict]:
    """Access legs from point p to the nearest one or two network segments that can be reached."""
    P = Point(p)
    cands = []
    for k, ls in enumerate(net_lines):
        t = ls.project(P)
        q = ls.interpolate(t)
        if t <= 1e-6 or t >= ls.length - 1e-6:
            # foot of the perpendicular is off this piece: if the end joins another piece, that piece
            # (or the junction itself) gives the true nearest point – skip to avoid diagonal short-cuts
            dk = ls.distance(P)
            if any(j != k and other.distance(q) < 1e-3 and other.distance(P) < dk - 1e-6
                   for j, other in enumerate(net_lines)):
                continue
        cands.append((ls.distance(P), k, (q.x, q.y)))
    cands.sort()
    if not cands:
        return []
    dmin = cands[0][0]
    legs: list[dict] = []
    tried_pts: list = []
    for d, k, q in cands:
        if d * mpu > max_leg_m or (legs and d > max(1.5 * dmin, dmin + 20.0 / mpu)):
            break
        if any(math.dist(q, t) * mpu < 15 for t in tried_pts):
            continue
        tried_pts.append(q)
        if d * mpu < 0.5:
            legs.append(dict(edge=k, q=q, path=[p, q], kind="on_route"))
            break
        path = None
        kind = "straight"
        if not blk.blocked_line([p, q], own):
            path = [p, q]
        else:
            for corner in ((q[0], p[1]), (p[0], q[1])):
                if not blk.blocked_line([p, corner, q], own):
                    path, kind = [p, corner, q], "L-shaped"
                    break
        if path is None:
            path = _grid_path(p, q, blk, own, cell_u=2.0 / mpu, margin_u=max(40.0 / mpu, 0.5 * d))
            kind = "around obstacles"
        if path is None:
            continue
        L = sum(math.dist(a, b) for a, b in zip(path, path[1:])) * mpu
        if L > max_leg_m:
            continue
        legs.append(dict(edge=k, q=q, path=path, kind=kind, length_m=round(L, 1)))
        if len(legs) >= max_legs:
            break
    return legs


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------


def suggest_points(classes: dict, texts: list[dict], excl: list, mpu: float, green_markers: list[dict],
                   green_termini: list[dict], shapes: list[dict], blk: Blocker, route_ends: Optional[list] = None,
                   from_labels: bool = False) -> dict:
    locs, dests = [], []
    skipped_labels: list = []
    lab = [t for t in texts if not _text_excluded(t, excl)]
    # --- muster points
    small_shapes = [s for s in shapes if s["poly"].area * mpu * mpu < 2500 and not _in_any(s["poly"].centroid.coords[0], excl)]
    for t in lab:
        if not MUSTER_RE.search(t["text"]):
            continue
        c = _tc(t)
        near = [s for s in small_shapes if s["poly"].distance(Point(c)) < 15.0 / mpu]
        near.sort(key=lambda s: (not s["green"], s["poly"].distance(Point(c))))
        if near:
            pt = near[0]["poly"].centroid
            dests.append(dict(x=pt.x, y=pt.y, name=t["text"].strip()[:60], confidence=0.85 if near[0]["green"] else 0.75,
                              reason=f"label '{t['text'].strip()[:40]}' with symbol"))
        else:
            dests.append(dict(x=c[0], y=c[1], name=t["text"].strip()[:60], confidence=0.6,
                              reason=f"label '{t['text'].strip()[:40]}' (no symbol found)"))
    for m in green_markers:
        if _in_any((m["x"], m["y"]), excl):
            continue
        if any(math.dist((m["x"], m["y"]), (d["x"], d["y"])) * mpu < 30 for d in dests):
            for d in dests:
                if math.dist((m["x"], m["y"]), (d["x"], d["y"])) * mpu < 30 and d["confidence"] < 0.85:
                    d.update(x=m["x"], y=m["y"], confidence=0.85, reason=d["reason"].replace("(no symbol found)", "with green symbol"))
            continue
        dests.append(dict(x=m["x"], y=m["y"], name="Muster point (symbol)", confidence=0.55, reason="green box symbol without label"))
    for tnode in green_termini:
        if any(math.dist((tnode["x"], tnode["y"]), (d["x"], d["y"])) * mpu < 40 for d in dests):
            continue
        dests.append(dict(x=tnode["x"], y=tnode["y"], name="End of escape route", confidence=0.4,
                          reason="escape-route arrows end here, no muster label found"))
    # merge duplicates
    merged = []
    for d in sorted(dests, key=lambda d: -d["confidence"]):
        if any(math.dist((d["x"], d["y"]), (o["x"], o["y"])) * mpu < 25 for o in merged):
            continue
        merged.append(d)
    dests = merged

    # --- start points
    def door_for(poly):
        best = None
        for dd in classes["doors"]:
            if dd.get("host_poly") is not None and dd["host_poly"].equals(poly):
                best = dd
                break
        return best

    route_ends = route_ends or []

    def route_start_in(poly, margin_m=10.0):
        near = [q for q in route_ends if poly.buffer(margin_m / mpu).contains(Point(q))]
        if not near:
            return None
        c = poly.centroid
        return min(near, key=lambda q: math.dist(q, (c.x, c.y)))

    for a in classes["areas"]:
        lbl = a["label"]
        if not lbl or not AREA_RE.search(lbl) or re.search(r"PIPE\s*RACK", lbl, re.I):
            continue
        if any(a["poly"].contains(Point(d["x"], d["y"])) for d in dests):
            continue
        rs = route_start_in(a["poly"])
        if rs:
            locs.append(dict(x=rs[0], y=rs[1], name=lbl, confidence=0.75, reason="start of the drawn escape route in this area"))
            continue
        dd = door_for(a["poly"])
        if dd:
            locs.append(dict(x=dd["x"], y=dd["y"], name=lbl, confidence=0.8, reason="area exit marked on the drawing"))
            continue
        c = a["poly"].centroid
        p = (c.x, c.y)
        if not blk.free_point(p):
            # nearest free point inside the area
            for r in np.linspace(2, 60, 30) / mpu:
                ring = [(c.x + r * math.cos(t), c.y + r * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 16, endpoint=False)]
                ok = [q for q in ring if a["poly"].contains(Point(q)) and blk.free_point(q)]
                if ok:
                    p = ok[0]
                    break
        locs.append(dict(x=p[0], y=p[1], name=lbl, confidence=0.6, reason="centre of labelled area – move to the most remote working position if needed"))
    for b in classes["obstacles"]:
        if b["kind"] != "building" or not b["label"]:
            continue
        rs = route_start_in(b["poly"], 5.0)
        if rs:
            locs.append(dict(x=rs[0], y=rs[1], name=b["label"], confidence=0.75,
                             reason="start of the drawn escape route at this building"))
            continue
        dd = door_for(b["poly"])
        if dd:
            ox, oy = outside_point(b["poly"], (dd["x"], dd["y"]), mpu)
            locs.append(dict(x=ox, y=oy, name=b["label"], confidence=0.8,
                             reason="outside the building door marked on the drawing", building=True))
        else:
            locs.append(dict(x=b["poly"].centroid.x, y=b["poly"].centroid.y, name=b["label"], confidence=0.55,
                             reason="occupied building – door not marked, exit placed on the side nearest a route", building=True,
                             poly=b["poly"]))
    if from_labels and route_ends:
        # scanned sheet with drawn escape routes: every route start is a start point, named after the
        # nearest area / building label
        names = [t for t in lab if len(t["text"].strip()) <= 50 and not MUSTER_RE.search(t["text"])
                 and (AREA_RE.search(t["text"]) or BUILDING_RE.search(t["text"]))]
        for q in route_ends:
            if any(math.dist(q, (d["x"], d["y"])) * mpu < 30 for d in dests):
                continue
            near = min(names, key=lambda t: math.dist(_tc(t), q), default=None)
            dist_m = math.dist(_tc(near), q) * mpu if near else None
            nm = near["text"].strip() if near is not None and dist_m <= 150 else "Escape route start"
            locs.append(dict(x=q[0], y=q[1], name=nm, confidence=0.6 if nm != "Escape route start" else 0.45,
                             reason="start of a drawn escape route" + (f", nearest label '{nm}' {dist_m:.0f} m away"
                                                                       if nm != "Escape route start" else "")))
    elif from_labels:
        # no drawn routes (scanned sheet): labels that no outline answered for. Scan fix: a label inside an
        # area or building outline, or naming a point already suggested from an outline, adds nothing (it
        # used to add a second, lower-confidence point at the label itself, which could sit inside the
        # building and give an access leg straight through it). A label point is never left inside an
        # obstacle: it moves to the nearest free spot within LABEL_FREE_SEARCH_M or is dropped.
        outline_polys = [a["poly"] for a in classes["areas"]] + [b["poly"] for b in classes["obstacles"]
                                                                  if b["kind"] == "building"]
        label_pts: list = []
        for t in lab:
            txt = t["text"].strip()
            if len(txt) > 40 or MUSTER_RE.search(txt) or not (AREA_RE.search(txt) or BUILDING_RE.search(txt)):
                continue
            if re.search(r"PIPE\s*RACK|LEGEND|SCALE", txt, re.I):
                continue
            c = _tc(t)
            near = [q for q in route_ends if math.dist(q, c) * mpu <= 60]
            if near:
                q = min(near, key=lambda q: math.dist(q, c))
                locs.append(dict(x=q[0], y=q[1], name=txt, confidence=0.6,
                                 reason=f"start of the drawn escape route nearest the label '{txt}'"))
                continue
            if any(g.buffer(5.0 / mpu).contains(Point(c)) for g in outline_polys):
                skipped_labels.append(dict(name=txt, why="inside an outline that has its own suggestion"))
                continue
            if any(_same_name(txt, l["name"]) and math.dist(c, (l["x"], l["y"])) * mpu <= 200 for l in locs):
                skipped_labels.append(dict(name=txt, why="names a point already suggested"))
                continue
            flags = ["label_position_only"]
            p = c
            if not blk.free_point(p):
                p = _nearest_free(c, blk, mpu, LABEL_FREE_SEARCH_M)
                if p is None:
                    skipped_labels.append(dict(name=txt, why="label lies inside an obstacle with no free space near it"))
                    continue
                flags.append("moved_out_of_obstacle")
            label_pts.append(dict(x=p[0], y=p[1], name=txt, confidence=0.35, review_flags=flags,
                                  reason=f"position of the label '{txt}' – no outline found; move to the working position"))
        # two label lines of one unit ('UNIT-200' above 'DEHYDRATION') give one point
        for lp in label_pts:
            other = next((o for o in locs if o.get("review_flags") and "label_position_only" in o["review_flags"]
                          and math.dist((o["x"], o["y"]), (lp["x"], lp["y"])) * mpu <= LABEL_JOIN_M), None)
            if other is not None:
                if lp["name"] not in other["name"]:
                    other["name"] = (other["name"] + " " + lp["name"])[:60]
                continue
            locs.append(lp)
    merged_l = []
    for l in sorted(locs, key=lambda l: -l["confidence"]):
        if any(math.dist((l["x"], l["y"]), (o["x"], o["y"])) * mpu < 15 for o in merged_l):
            continue
        merged_l.append(l)
    return dict(locations=merged_l, destinations=dests, skipped_labels=skipped_labels)


LABEL_FREE_SEARCH_M = 30.0  # a label point inside an obstacle moves to the nearest free spot within this distance
LABEL_JOIN_M = 25.0  # label-only points of one unit closer than this are one point
SUGGEST_LONG_LEG_M = 25.0  # suggested point further than this from any route or road: flagged for review
SUGGEST_AMBIGUOUS_M = 5.0  # two unconnected routes within this distance of each other from the point: flagged

_NAME_STOP = {"UNIT", "AREA", "BUILDING", "THE", "AND", "OF", "PLANT", "/", "-", "&"}


def _name_words(s: str) -> set:
    return {w for w in re.split(r"[\s/,()]+", s.upper()) if len(w) >= 2 and w not in _NAME_STOP}


def _same_name(a: str, b: str) -> bool:
    """Two labels name the same unit when one's significant words are mostly in the other."""
    A, B = _name_words(a), _name_words(b)
    if not A or not B:
        return False
    return len(A & B) / min(len(A), len(B)) >= 0.5


def _nearest_free(c, blk: "Blocker", mpu: float, max_m: float):
    for r in np.linspace(1.0, max_m, int(max_m)) / mpu:
        ring = [(c[0] + r * math.cos(t), c[1] + r * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 24, endpoint=False)]
        ok = [q for q in ring if blk.free_point(q)]
        if ok:
            return ok[0]
    return None


def check_suggestions(points: list[dict], net_lines: list, blk: "Blocker", mpu: float) -> None:
    """Scan fix: flag each suggested point for the engineer, using the same ideas as the Phase 1 connection
    check – how far the point is from the network, whether the straight join crosses an obstacle, and whether
    two different routes are about equally near (a snap to the wrong one changes the route). Confidence drops
    by 0.1 per flag; nothing is moved or accepted."""
    for p in points:
        flags = list(p.get("review_flags") or [])
        if not blk.free_point((p["x"], p["y"])):
            flags.append("inside_obstacle")
        if net_lines:
            P = Point(p["x"], p["y"])
            ds = sorted(((ls.distance(P) * mpu, k) for k, ls in enumerate(net_lines)))
            d0, k0 = ds[0]
            p["access_m"] = round(d0, 1)
            if d0 > SUGGEST_LONG_LEG_M:
                flags.append("far_from_network")
            q = net_lines[k0].interpolate(net_lines[k0].project(P))
            if blk.blocked_line([(p["x"], p["y"]), (q.x, q.y)]):
                flags.append("straight_join_crosses_obstacle")
            for d1, k1 in ds[1:]:
                if d1 - d0 > SUGGEST_AMBIGUOUS_M:
                    break
                if net_lines[k1].distance(net_lines[k0]) * mpu > 1.0:
                    flags.append("two_routes_equally_near")
                    break
        else:
            flags.append("no_network_read")
        p["review_flags"] = list(dict.fromkeys(flags))
        hard = [f for f in p["review_flags"] if f not in ("label_position_only",)]
        p["confidence"] = round(max(0.1, p["confidence"] - 0.1 * len(hard)), 2)
        if hard:
            p["reason"] = p["reason"] + " – check: " + ", ".join(f.replace("_", " ") for f in hard)


def outside_point(poly, pt, mpu: float, dist_m: float = 1.5):
    """Point dist_m outside the outline, straight out from the wall nearest pt."""
    q0 = poly.exterior.interpolate(poly.exterior.project(Point(pt)))
    coords = list(poly.exterior.coords)
    k = min(range(len(coords) - 1), key=lambda i: LineString([coords[i], coords[i + 1]]).distance(q0))
    (ax, ay), (bx, by) = coords[k], coords[k + 1]
    L = math.hypot(bx - ax, by - ay) or 1.0
    nx_, ny_ = -(by - ay) / L, (bx - ax) / L
    d = dist_m / mpu
    out = (q0.x + nx_ * d, q0.y + ny_ * d)
    if poly.contains(Point(out)):
        out = (q0.x - nx_ * d, q0.y - ny_ * d)
    return out


def building_exit(poly, net_lines: list, mpu: float):
    """Point on a building outline nearest to the network, pushed 1 m outside."""
    best = None
    for ls in net_lines:
        q = ls.interpolate(ls.project(poly.centroid))
        d = poly.exterior.distance(q)
        if best is None or d < best[0]:
            best = (d, q)
    if best is None:
        return poly.centroid.x, poly.centroid.y
    q = best[1]
    ext = poly.exterior
    p = ext.interpolate(ext.project(q))
    dx, dy = q.x - p.x, q.y - p.y
    n = math.hypot(dx, dy) or 1.0
    return p.x + dx / n * 1.0 / mpu, p.y + dy / n * 1.0 / mpu


# ---------------------------------------------------------------------------
# Scale cross-check
# ---------------------------------------------------------------------------

SCALEBAR_RE = re.compile(r"^\s*(\d{1,4})\s*(m|metres|meters)?\s*$", re.I)


def scale_bar(texts: list[dict]) -> Optional[dict]:
    """Scale bar from its '0' and 'N m' labels on one line (approximate: label centres ≈ ticks)."""
    zeros = [t for t in texts if t["text"].strip() == "0"]
    best = None
    for t in texts:
        m = SCALEBAR_RE.match(t["text"])
        if not m:
            continue
        n = float(m.group(1))
        if n <= 0:
            continue
        cx, cy = _tc(t)
        for z in zeros:
            zx, zy = _tc(z)
            if abs(zy - cy) < 6 and cx - zx > 20:
                # use the left edge of the number label + half of its digits' width as the tick
                mpu = n / (cx - zx)
                if best is None or n > best["length_m"]:
                    best = dict(mpu=mpu, length_m=n, text=f"scale bar 0 – {t['text'].strip()}" + ("" if m.group(2) else " m"))
    return best


def scale_check(candidates: list[dict], texts: list[dict], confirmed_mpu: Optional[float]) -> dict:
    """Compare every scale source found on the sheet; flag disagreement above 2 % (scale bar 4 %)."""
    sources = []
    for c in candidates or []:
        if c.get("metres_per_unit"):
            sources.append(dict(kind="statement" if c["method"] == "pdf_annotation" else "dimensions",
                                label=c["label"], mpu=c["metres_per_unit"], tol=0.02))
    sb = scale_bar(texts)
    if sb:
        sources.append(dict(kind="scale_bar", label=sb["text"], mpu=sb["mpu"], tol=0.04))
    ref = confirmed_mpu or (sources[0]["mpu"] if sources else None)
    issues = []
    for s in sources:
        s["differs_pct"] = round(100 * (s["mpu"] / ref - 1), 2) if ref else None
        s["agrees"] = ref is not None and abs(s["mpu"] / ref - 1) <= s["tol"]
        if ref and not s["agrees"]:
            issues.append(f"{s['label']} gives {s['mpu']:.5f} m per unit, {s['differs_pct']:+.1f}% from "
                          f"{'the confirmed scale' if confirmed_mpu else 'the first scale found'}")
    kinds = {s["kind"] for s in sources}
    if len(sources) < 2:
        status = "single_source" if sources else "none"
    else:
        status = "agree" if not issues else "disagree"
    return dict(status=status, reference_mpu=ref, sources=sources, issues=issues,
                note=("Only one scale source on the sheet – check one known distance by hand." if status == "single_source"
                      else "No scale found – calibrate by hand." if status == "none" else ""), kinds=sorted(kinds))


# ---------------------------------------------------------------------------
# Joining points to the network on a stored model
# ---------------------------------------------------------------------------


def _edge_coords(model, e, pos):
    return [pos[e.a]] + [tuple(p) for p in e.points] + [pos[e.b]]


def model_blocker(model, mpu: float, include_proposed: bool = True) -> tuple[Blocker, list]:
    polys = []
    for z in model.zones:
        if z.kind not in ("obstacle", "restricted") or z.status == "rejected" or len(z.points) < 3:
            continue
        if z.status == "proposed" and not include_proposed:
            continue
        try:
            polys.append(Polygon(z.points).buffer(0))
        except Exception:
            continue
    return Blocker(polys, mpu), polys


def _split_edge(model, e, q, token: str, k: int):
    """Split edge e at point q (on its polyline); returns the new node id."""
    from ..models import Edge, Node

    pos = {n.id: (n.x, n.y) for n in model.nodes}
    coords = _edge_coords(model, e, pos)
    ls = LineString(coords)
    t = ls.project(Point(q))
    # end close to a node: reuse
    if t < 1e-6 or ls.length - t < 1e-6:
        return e.a if t < 1e-6 else e.b
    acc = 0.0
    idx = 0
    for i in range(len(coords) - 1):
        L = math.dist(coords[i], coords[i + 1])
        if acc + L >= t:
            idx = i
            break
        acc += L
    nid = f"{token}j{k}"
    lvl = next(n.level for n in model.nodes if n.id == e.a)
    model.nodes.append(Node(id=nid, x=q[0], y=q[1], level=lvl, status=e.status if e.status != "rejected" else "proposed",
                            source="generated_access", confidence=e.confidence))
    pts_a = [list(p) for p in coords[1:idx + 1]]
    pts_b = [list(p) for p in coords[idx + 1:-1]]
    data = e.model_dump()
    model.edges.remove(e)
    e1 = Edge(**dict(data, id=f"{e.id}~{k}a", b=nid, points=pts_a, length_override_m=None))
    e2 = Edge(**dict(data, id=f"{e.id}~{k}b", a=nid, points=pts_b, length_override_m=None))
    model.edges += [e1, e2]
    return nid


def connect_points(model, mpu: float, token: str, level: str = "L0", min_gap_m: float = 2.0,
                   max_leg_m: float = 300.0, which: str = "all", replace: bool = True) -> dict:
    """Join start and muster points to the network with access legs (status proposed, needs review)."""
    from ..models import Edge, Node

    if replace:
        drop = {e.id for e in model.edges if e.source == "generated_access" and e.status != "confirmed"}
        model.edges = [e for e in model.edges if e.id not in drop]
        used = {e.a for e in model.edges} | {e.b for e in model.edges}
        model.nodes = [n for n in model.nodes if not (n.source == "generated_access" and n.id not in used)]
    blk, polys = model_blocker(model, mpu)
    pts = []
    if which in ("all", "locations"):
        pts += [("L", p) for p in model.locations if p.level == level]
    if which in ("all", "destinations"):
        pts += [("D", p) for p in model.destinations if p.level == level]
    out = dict(legs=0, points_joined=0, points_unreachable=[], details=[])
    k = 0
    for kind, p in pts:
        pos = {n.id: (n.x, n.y) for n in model.nodes}
        targets = [e for e in model.edges if e.status != "rejected" and not e.closed and e.source != "generated_access"
                   and e.a in pos and e.b in pos and next((n.level for n in model.nodes if n.id == e.a), level) == level]
        if not targets:
            break
        lines = [LineString(_edge_coords(model, e, pos)) for e in targets]
        P = Point(p.x, p.y)
        dmin = min(l.distance(P) for l in lines)
        if dmin * mpu <= min_gap_m:
            continue
        own = next((g for g in polys if g.buffer(1.0 / mpu).contains(P)), None)
        start = (p.x, p.y)
        at_door = False
        if own is not None and own.exterior.distance(P) * mpu <= 1.5:
            at_door = True
            # point at a door on the outline: step 1 m straight out of the wall, then route around the building
            q0 = own.exterior.interpolate(own.exterior.project(P))
            coords = list(own.exterior.coords)
            k_ = min(range(len(coords) - 1), key=lambda i: LineString([coords[i], coords[i + 1]]).distance(q0))
            (ax, ay), (bx, by) = coords[k_], coords[k_ + 1]
            L_ = math.hypot(bx - ax, by - ay) or 1.0
            nxv, nyv = -(by - ay) / L_, (bx - ax) / L_
            step = 1.0 / mpu
            out_pt = (q0.x + nxv * step, q0.y + nyv * step)
            if own.contains(Point(out_pt)):
                out_pt = (q0.x - nxv * step, q0.y - nyv * step)
            start = out_pt
            own = None
        elif own is not None:
            ext = own.exterior
            q0 = ext.interpolate(ext.project(P))
            # step out through the side nearest the network
            best = min(lines, key=lambda l: l.distance(own))
            qq = best.interpolate(best.project(own.centroid))
            q0 = ext.interpolate(ext.project(qq))
            dx, dy = qq.x - q0.x, qq.y - q0.y
            nn = math.hypot(dx, dy) or 1.0
            start = (q0.x + dx / nn * 1.0 / mpu, q0.y + dy / nn * 1.0 / mpu)
        # from a door, people leave towards the nearest road; a second, longer leg across open ground
        # (e.g. along the building wall to a road further away) is not added – an engineer can draw one
        legs = plan_leg(start, lines, blk, mpu, max_leg_m=max_leg_m, own=own.buffer(0.5 / mpu) if own is not None else None,
                        max_legs=1 if at_door else 2)
        if not legs:
            out["points_unreachable"].append(p.name)
            continue
        pid_node = f"{token}p{k}"
        model.nodes.append(Node(id=pid_node, x=p.x, y=p.y, level=level, status="proposed", source="generated_access",
                                confidence=0.6, label=f"access {p.name}"[:60]))
        prefix = [] if start == (p.x, p.y) else [list(start)]
        for leg in legs:
            k += 1
            e = targets[leg["edge"]]
            if e not in model.edges:  # split already this round – find the piece that now holds q
                pos = {n.id: (n.x, n.y) for n in model.nodes}
                cand = [x for x in model.edges if x.id.startswith(e.id + "~")]
                if not cand:
                    continue
                e = min(cand, key=lambda x: LineString(_edge_coords(model, x, pos)).distance(Point(leg["q"])))
            nid = _split_edge(model, e, leg["q"], token, k)
            mid = [list(v) for v in leg["path"][1:-1]]
            L = (sum(math.dist(a, b) for a, b in zip([(p.x, p.y)] + [tuple(v) for v in prefix] + [tuple(v) for v in leg["path"]][1:],
                                                       [tuple(v) for v in prefix] + [tuple(v) for v in leg["path"]][1:])) * mpu)
            conf = 0.65 if leg["kind"] == "straight" else 0.55 if leg["kind"] == "L-shaped" else 0.45
            model.edges.append(Edge(id=f"{token}a{k}", a=pid_node, b=nid, kind="walkway", status="proposed",
                                    source="generated_access", confidence=conf, points=prefix + mid,
                                    label=f"access leg ({leg['kind']})", needs_review=True))
            out["legs"] += 1
            out["details"].append(dict(point=p.name, kind=leg["kind"], length_m=round(L, 1)))
        out["points_joined"] += 1
    return out


# ---------------------------------------------------------------------------
# The whole pass
# ---------------------------------------------------------------------------


def drop_covered_stubs(nodes: list[dict], edges: list[dict], mpu: float, tol_m: float = 1.0,
                       cover: float = 0.9) -> tuple[list[dict], list[dict]]:
    """Remove dead-end segments that lie on top of another segment (e.g. an arrow shaft drawn over the route).

    Such a stub adds nothing to the network but shows up as a dead end and an overlap on the drawing check.
    """
    from shapely.geometry import LineString

    pos = {n["id"]: (n["x"], n["y"]) for n in nodes}

    def line(e):
        return LineString([pos[e["a"]], *[tuple(p[:2]) for p in e.get("points", [])], pos[e["b"]]])

    removed = 0
    changed = True
    while changed:
        changed = False
        deg: dict = {}
        for e in edges:
            deg[e["a"]] = deg.get(e["a"], 0) + 1
            deg[e["b"]] = deg.get(e["b"], 0) + 1
        for e in edges:
            if deg[e["a"]] != 1 and deg[e["b"]] != 1:
                continue
            ln = line(e)
            if ln.length == 0:
                continue
            others = [line(o) for o in edges if o is not e]
            if not others:
                continue
            from shapely.ops import unary_union

            near = unary_union([o.buffer(tol_m / mpu, cap_style=2) for o in others if o.distance(ln) <= tol_m / mpu])
            if near.is_empty:
                continue
            if ln.intersection(near).length >= cover * ln.length:
                edges = [o for o in edges if o is not e]
                removed += 1
                changed = True
                break
    used = {e["a"] for e in edges} | {e["b"] for e in edges}
    return [n for n in nodes if n["id"] in used], edges


def read_plot_plan(page, texts: list[dict], mpu: float, is_raster: bool, dpi: float = 150,
                   candidates: Optional[list] = None, confirmed_mpu: Optional[float] = None) -> dict:
    """Read a plot plan into proposed network, zones and suggested points.

    Returns a detection dict for ``merge_detected`` plus ``locations``, ``destinations``,
    ``scale`` and a ``summary`` of what was found and what needs review.
    """
    from . import green_routes

    W, H = page.rect.width, page.rect.height
    # scans: the image is read for lines and outlines only when no green routes are found (below)
    vec = dict(segs=[], shapes=[]) if is_raster else read_vector(page)
    if is_raster:
        texts = group_words(texts)
        excl = raster_sheet_exclusions(page, texts)
    else:
        excl = sheet_exclusions(page, vec["shapes"], texts)
    # 1. escape routes drawn in green
    if is_raster:
        g = green_routes.detect_raster_lines(page, dpi=dpi, texts=texts)
    else:
        g = green_routes.detect_vector(page)
    rects = [m["rect"] for m in g.get("markers", []) if m.get("rect")]

    def in_marker(pt):
        return any(r[0] - 3 <= pt[0] <= r[2] + 3 and r[1] - 3 <= pt[1] <= r[3] + 3 for r in rects)

    gpos = {n["id"]: (n["x"], n["y"]) for n in g["nodes"]}
    g_edges = [e for e in g["edges"] if not (in_marker(gpos[e["a"]]) and in_marker(gpos[e["b"]]))]
    g_len = sum(math.dist(gpos[e["a"]], gpos[e["b"]]) for e in g_edges) * mpu
    mode = "green_routes" if len(g_edges) >= 3 and g_len >= 60 else "roads"
    nodes, edges, zones = [], [], []
    summary = dict(mode=mode, notes=[])
    if mode == "green_routes":
        for n in g["nodes"]:
            nodes.append(dict(n))
        for e in g_edges:
            edges.append(dict(e, kind="exit_route", source="detected_arrow"))
        nodes, edges = drop_covered_stubs(nodes, edges, mpu)
        summary["notes"].append(f"{len(g_edges)} escape-route segments read from green linework, "
                                f"{sum(1 for e in g_edges if e.get('directed'))} with arrow direction")
    else:
        if is_raster:
            from .raster_lines import read_raster

            vec = read_raster(page, dpi=dpi, texts=texts)
            # scans: lines are a pixel or two off and slightly wavy – looser merge and pairing tolerances
            px = 72.0 / dpi
            roads = find_roads(vec["segs"], mpu, excl, merge_off_tol=SCAN_MERGE_OFF_PX * px,
                               merge_gap_tol=SCAN_MERGE_GAP_PX * px, pair_offset_tol_m=SCAN_PAIR_OFFSET_M,
                               between_any_style=True)
        else:
            roads = find_roads(vec["segs"], mpu, excl)
        net = road_network(roads, mpu)
        src = "detected_road_scan" if is_raster else "detected_road"
        for i, (x, y) in enumerate(net["nodes"]):
            nodes.append(dict(id=f"r{i}", x=x, y=y, confidence=0.6 if is_raster else 0.7))
        for i, (u, v, gap) in enumerate(net["edges"]):
            joined = gap > 0
            conf = (0.45 if joined else 0.6) if is_raster else (0.55 if joined else 0.75)
            edges.append(dict(id=f"re{i}", a=f"r{u}", b=f"r{v}", kind="road", directed=False, source=src,
                              confidence=conf, width_m=net["widths"][i],
                              needs_review=joined,
                              label=(f"road centre-line (joined across {gap * mpu:.1f} m)" if joined else "road centre-line")
                              + (" – read from scan" if is_raster else "")))
        if is_raster:
            summary["notes"].append(
                f"Scanned sheet without green escape routes: {len(roads)} road pieces read from parallel line pairs "
                f"on the image (sheet skew {vec.get('skew_deg', 0):+.2f}°), {len(edges)} centre-line segments – "
                "check every road against the drawing"
                + (f"; {vec.get('sloping_lines', 0)} sloping line(s) read" if vec.get("sloping_lines") else "")
                + (f"; {vec.get('dashed_outlines', 0)} dashed outline(s) read as unit limits" if vec.get("dashed_outlines") else "")
                + "; curved roads are not read from scans")
            summary["skew_deg"] = vec.get("skew_deg")
            # white road surfaces enclosed by the road edge lines are not outlines of anything
            if edges:
                pos_r = {n["id"]: (n["x"], n["y"]) for n in nodes}
                rl = [LineString([pos_r[e["a"]], pos_r[e["b"]]]) for e in edges]
                vec["shapes"] = [sh for sh in vec["shapes"]
                                 if sum(sh["poly"].intersection(l).length for l in rl) * mpu < 10.0]
        else:
            summary["notes"].append(f"No green escape routes; {len(roads)} road pieces found from parallel line pairs, "
                                    f"{len(edges)} centre-line segments")
    # 2. obstacles, restricted zones, areas
    classes = classify_shapes(vec["shapes"], vec["segs"] if not is_raster else [], texts, mpu, excl, W * H)
    zi = 0
    crossed = 0
    gpos2 = {n["id"]: (n["x"], n["y"]) for n in nodes}
    route_lines = [LineString([gpos2[e["a"]]] + [tuple(p) for p in e.get("points", [])] + [gpos2[e["b"]]])
                   for e in edges if e["a"] in gpos2 and e["b"] in gpos2] if mode == "green_routes" else []
    for o in classes["obstacles"] + classes["restricted"]:
        zi += 1
        poly = o["poly"].simplify(0.3)
        pts = [[round(x, 2), round(y, 2)] for x, y in list(poly.exterior.coords)[:-1]]
        kind = "obstacle" if o["kind"] != "restricted" else "restricted"
        reason = o["reason"]
        if route_lines and o["kind"] == "equipment":
            inner = o["poly"].buffer(-0.05 / mpu)
            if not inner.is_empty and any(l.intersection(inner).length * mpu > 0.05 for l in route_lines):
                # the engineer drew the escape route through this outline: a symbol on the route (bridge,
                # crossing, tag box) more likely than a blockage – keep it for review but do not block with it
                kind, crossed = "unclassified", crossed + 1
                reason = "drawn escape route passes through this outline – check whether it blocks the route"
        zones.append(dict(id=f"z{zi}", kind=kind, points=pts, label=(o["label"] or o["kind"])[:80],
                          source=f"detected_{o['kind']}", confidence=o["confidence"], reason=reason))
    if crossed:
        summary["notes"].append(f"{crossed} small outline(s) lie on drawn escape routes and were not made obstacles – check them")
    # 3. suggestions
    green_markers = g.get("markers", []) if mode == "green_routes" or g.get("markers") else []
    termini = [dict(x=n["x"], y=n["y"]) for n in g["nodes"] if n.get("role") == "route_terminus"] if mode == "green_routes" else []
    blk = Blocker([o["poly"] for o in classes["obstacles"] + classes["restricted"]], mpu)
    deg: dict = {}
    for e in edges:
        deg[e["a"]] = deg.get(e["a"], 0) + 1
        deg[e["b"]] = deg.get(e["b"], 0) + 1
    term_ids = {n["id"] for n in g["nodes"] if n.get("role") == "route_terminus"} if mode == "green_routes" else set()
    route_ends = [(n["x"], n["y"]) for n in nodes if deg.get(n["id"]) == 1 and n["id"] not in term_ids] \
        if mode == "green_routes" else []
    sug = suggest_points(classes, texts, excl, mpu, green_markers, termini, vec["shapes"], blk, route_ends=route_ends,
                         from_labels=is_raster)
    # buildings without door marker: exit on side nearest the network
    net_lines = []
    pos = {n["id"]: (n["x"], n["y"]) for n in nodes}
    for e in edges:
        if e["a"] in pos and e["b"] in pos:
            net_lines.append(LineString([pos[e["a"]]] + [tuple(p) for p in e.get("points", [])] + [pos[e["b"]]]))
    for l in sug["locations"]:
        if l.get("poly") is not None and net_lines:
            l["x"], l["y"] = building_exit(l.pop("poly"), net_lines, mpu)
        l.pop("poly", None)
        l.pop("building", None)
    if is_raster and mode == "roads":
        # scanned sheet read from roads: every suggestion is checked against the network before review
        check_suggestions(sug["locations"], net_lines, blk, mpu)
        check_suggestions(sug["destinations"], net_lines, blk, mpu)
        if sug.get("skipped_labels"):
            summary["notes"].append(f"{len(sug['skipped_labels'])} label(s) gave no extra start point "
                                    "(inside an outline already suggested, a repeat of a suggested name, or inside an obstacle)")
    # 4. scale
    scale = scale_check(candidates or [], texts, confirmed_mpu)
    summary.update(
        segments=len(edges), nodes=len(nodes), obstacles=sum(1 for z in zones if z["kind"] == "obstacle"),
        outlines_on_routes=crossed,
        restricted=sum(1 for z in zones if z["kind"] == "restricted"), areas=len(classes["areas"]),
        door_markers=len(classes["doors"]), suggested_locations=len(sug["locations"]),
        suggested_destinations=len(sug["destinations"]), excluded_sheet_regions=len(excl),
        suggestions_flagged=sum(1 for p in sug["locations"] + sug["destinations"]
                                if [f for f in p.get("review_flags", []) if f != "label_position_only"]),
        needs_review=sum(1 for e in edges if e.get("needs_review")), scale=scale["status"],
    )
    return dict(nodes=nodes, edges=edges, zones=zones, locations=sug["locations"], destinations=sug["destinations"],
                scale=scale, summary=summary, source="detected_arrow" if mode == "green_routes" else "detected_road",
                areas=[dict(label=a["label"], area_m2=a["area_m2"], reason=a["reason"]) for a in classes["areas"]])
