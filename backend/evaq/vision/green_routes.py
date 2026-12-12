"""Automatic detection of green escape-route markings.

Two pipelines produce the same primitive set (route polylines + arrows):

* **vector** – green stroked paths and green filled arrowheads read directly
  from the PDF (exact geometry);
* **raster** – HSV colour segmentation of the rendered sheet, skeletonisation,
  stroke-width analysis for arrowheads and triangle recognition (scans).

Not every green item is an escape route: primitives are validated by length,
elongation, presence of arrowheads, geometric continuity and proximity to
legend text. Uncertain items are returned for manual verification, never
silently accepted. All results carry ``status = "proposed"``.
"""
from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np
from shapely.geometry import Point, Polygon
from skimage.morphology import skeletonize

from ..pdf.ingest import extract_page, render_page
from .graphbuild import assemble, bridge_gaps, prune_spurs, skeleton_polylines, to_units

LEGEND_WORDS = ("LEGEND", "KEY", "SYMBOL", "ESCAPE ROUTE", "NOTES")


def _arrow_from_triangle(pts: list[tuple[float, float]]) -> Optional[dict]:
    """Tip = vertex opposite the shortest side (isosceles arrowhead); tail = base midpoint."""
    if len(pts) != 3:
        return None
    sides = [(math.dist(pts[(i + 1) % 3], pts[(i + 2) % 3]), i) for i in range(3)]
    sides.sort()
    (s0, tip_i), (s1, _), (s2, _) = sides
    if s0 <= 0:
        return None
    tip = pts[tip_i]
    b1, b2 = pts[(tip_i + 1) % 3], pts[(tip_i + 2) % 3]
    base = ((b1[0] + b2[0]) / 2, (b1[1] + b2[1]) / 2)
    aspect = s1 / s0
    # near-equilateral triangles carry weak direction information
    conf = 0.9 if aspect > 1.15 else 0.6
    return dict(tail=base, tip=tip, confidence=conf, size=s2)


def _block_arrow(poly: list[tuple[float, float]]) -> Optional[dict]:
    """Block arrow polygon (shaft + head): principal axis; the head is the wider end."""
    P = np.array(poly, dtype=float)
    if len(P) < 6:
        return None
    c = P.mean(axis=0)
    u, s, vt = np.linalg.svd(P - c)
    axis = vt[0]
    perp = vt[1]
    t = (P - c) @ axis
    w = np.abs((P - c) @ perp)
    L = t.max() - t.min()
    W = 2 * w.max()
    if L < 2 * W * 0.8:
        return None
    lo = t < t.min() + 0.35 * L
    hi = t > t.max() - 0.35 * L
    if not lo.any() or not hi.any():
        return None
    wl, wh = w[lo].max(), w[hi].max()
    if max(wl, wh) < 1.3 * min(wl, wh):
        return None
    sign = 1 if wh > wl else -1
    tip = c + axis * (t.max() if sign > 0 else t.min())
    tail = c + axis * (t.min() if sign > 0 else t.max())
    return dict(tail=(tail[0], tail[1]), tip=(tip[0], tip[1]), confidence=0.85, size=L)


def _near_legend(p, texts, radius) -> bool:
    for t in texts:
        if any(w in t["text"].upper() for w in LEGEND_WORDS):
            x0, y0, x1, y1 = t["bbox"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if math.dist(p, (cx, cy)) < radius:
                return True
    return False


def detect_vector(page, min_len: float = 6.0) -> dict:
    ex = extract_page(page)
    texts = ex["texts"]
    lines, arrows, rejected, markers = [], [], [], []
    for path in ex["paths"]:
        if not path["green"]:
            continue
        stroked = path["color"] is not None and not path["fill"]
        if stroked and any(op in ("re", "qu") for op, _ in path["items"]):
            r = path["rect"]
            markers.append(dict(x=(r[0] + r[2]) / 2, y=(r[1] + r[3]) / 2, rect=r, reason="green marker symbol (possible muster point)"))
            continue
        for op, pts in path["items"]:
            if op == "l":
                lines.append(dict(coords=list(pts), confidence=0.75, src="vector_line"))
            elif op == "c":
                lines.append(dict(coords=[pts[0], pts[3]], confidence=0.7, src="vector_curve"))
        if path["fill"] is not None:
            vertices = []
            for op, pts in path["items"]:
                if op == "l":
                    if not vertices:
                        vertices.append(pts[0])
                    vertices.append(pts[1])
                elif op in ("re", "qu"):
                    vertices.extend(pts)
            uniq = []
            for v in vertices:
                if not uniq or math.dist(v, uniq[-1]) > 1e-3:
                    uniq.append(v)
            if len(uniq) > 1 and math.dist(uniq[0], uniq[-1]) < 1e-3:
                uniq = uniq[:-1]
            ar = _arrow_from_triangle(uniq) if len(uniq) == 3 else _block_arrow(uniq) if len(uniq) >= 6 else None
            if ar:
                # drop the polygon outline lines we added above for filled shapes
                n_items = sum(1 for op, _ in path["items"] if op in ("l", "c"))
                if n_items:
                    del lines[-n_items:]
                arrows.append(ar)
                lines.append(dict(coords=[ar["tail"], ar["tip"]], confidence=ar["confidence"], src="arrow_shaft",
                                  direction=(ar["tip"][0] - ar["tail"][0], ar["tip"][1] - ar["tail"][1])))
            elif len(uniq) >= 3 and not stroked:
                n_items = sum(1 for op, _ in path["items"] if op in ("l", "c"))
                if n_items:
                    del lines[-n_items:]
                rejected.append(dict(reason="green filled area – not a route symbol", rect=path["rect"]))
    # symbol linework inside a marker box (the cross of a muster-point symbol) is part of the symbol,
    # not a route: left in, its arms get extended onto the route as false diagonal joins
    if markers:
        def _in_box(pt, r, m=2.0):
            return r[0] - m <= pt[0] <= r[2] + m and r[1] - m <= pt[1] <= r[3] + m

        kept = []
        for l in lines:
            if any(all(_in_box(p, mk["rect"]) for p in l["coords"]) for mk in markers):
                rejected.append(dict(reason="line inside a green marker symbol – part of the symbol, not a route",
                                     rect=[min(p[0] for p in l["coords"]), min(p[1] for p in l["coords"]),
                                           max(p[0] for p in l["coords"]), max(p[1] for p in l["coords"])]))
                continue
            kept.append(l)
        lines = kept
    out = _finish(lines, arrows, rejected, texts, page, min_len, method="vector")
    diag = math.hypot(page.rect.width, page.rect.height)
    markers = [m for m in markers if not _near_legend((m["x"], m["y"]), texts, diag * 0.04)]
    out["markers"] = markers
    out["stats"]["markers"] = len(markers)
    out["suggested_destinations"] += [dict(x=m["x"], y=m["y"], reason=m["reason"]) for m in markers]
    return out


def green_mask(img_bgr: np.ndarray, h_range=(35, 90), s_min=60, v_min=50) -> np.ndarray:
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (h_range[0], s_min, v_min), (h_range[1], 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    return mask


def detect_raster(page, dpi: float = 150, img: Optional[np.ndarray] = None, zoom: Optional[float] = None,
                  hsv: Optional[dict] = None) -> dict:
    """Raster pipeline for scanned / image drawings.

    1. HSV segmentation of green ink.
    2. Stroke width from the distance transform on the skeleton.
    3. Arrowheads = blobs surviving a morphological opening wider than the
       stroke (thin lines vanish, solid heads remain) → triangle fit → tip.
    4. Route centre-lines = skeleton of the mask, spurs shorter than an
       arrowhead pruned.
    5. Compact closed outlines (squares/circles) are reported as possible
       muster-point markers, not routes.
    """
    if img is None:
        img, zoom = render_page(page, dpi)
    hsv = hsv or {}
    mask = green_mask(img, tuple(hsv.get("h_range", (35, 90))), hsv.get("s_min", 60), hsv.get("v_min", 50))
    texts = extract_page(page)["texts"] if page is not None else []
    lines, arrows, rejected, markers = [], [], [], []
    if not mask.any():
        out = _finish(lines, arrows, rejected, texts, page, 6.0, method="raster", zoom=zoom)
        out["markers"] = markers
        return out
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    skel_all = skeletonize(mask > 0)
    sw = float(np.median(dist[skel_all])) if skel_all.any() else 1.0
    k = max(3, int(round(3.0 * sw)) | 1)  # disk slightly wider than the stroke
    heads = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    hn, hl, hs, _ = cv2.connectedComponentsWithStats(heads, 8)
    head_size = []
    for i in range(1, hn):
        x, y, w, h, area = hs[i]
        if area < k * k * 0.4:
            continue
        comp = (hl == i).astype(np.uint8)
        cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        cnt = max(cnts, key=cv2.contourArea)
        ok, tri = cv2.minEnclosingTriangle(cnt.astype(np.float32))
        if not ok or tri is None:
            continue
        tri = tri.reshape(-1, 2)
        fill_ratio = cv2.contourArea(cnt) / max(1.0, cv2.contourArea(tri.astype(np.float32)))
        if fill_ratio < 0.55:
            rejected.append(dict(reason="solid green area – not an arrowhead", rect=[x / zoom, y / zoom, (x + w) / zoom, (y + h) / zoom]))
            continue
        ar = _arrow_from_triangle([(float(px) / zoom, float(py) / zoom) for px, py in tri])
        if ar:
            ar["confidence"] = round(ar["confidence"] * min(1.0, fill_ratio + 0.2), 3)
            arrows.append(ar)
            head_size.append(max(w, h))
    spur = max(4.0, 3.0 * sw, (float(np.median(head_size)) * 1.5) if head_size else 0.0)

    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    min_area = max(12, int((1.2 * zoom) ** 2))
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < min_area:
            continue
        comp = (labels[y:y + h, x:x + w] == i).astype(np.uint8)
        offs = (x, y)
        sk = skel_all[y:y + h, x:x + w] & (comp > 0)
        polys = skeleton_polylines(sk.astype(np.uint8), min_len_px=0)
        polys = prune_spurs(polys, min_spur=spur)
        total_len = sum(sum(math.dist(p[j], p[j + 1]) for j in range(len(p) - 1)) for p in polys)
        rect = [x / zoom, y / zoom, (x + w) / zoom, (y + h) / zoom]
        # compact closed outline → marker symbol (e.g. muster point square)
        closed = len(polys) >= 1 and all(math.dist(p[0], p[-1]) < 2 * sw + 2 for p in polys)
        aspect = max(w, h) / max(1, min(w, h))
        if closed and aspect < 1.6 and total_len < 8 * max(w, h):
            markers.append(dict(x=(x + w / 2) / zoom, y=(y + h / 2) / zoom, rect=rect, reason="green closed marker (possible muster point)"))
            continue
        elong = total_len / max(1.0, math.sqrt(area))
        if total_len < 6 * zoom or elong < 2.0:
            # a lone arrowhead is still useful direction evidence (kept in `arrows`)
            rejected.append(dict(reason="green blob – not elongated (text, symbol or fill)", rect=rect))
            continue
        for p in polys:
            lines.append(dict(coords=to_units([(px + offs[0], py + offs[1]) for px, py in p], zoom),
                              confidence=0.75 if elong > 6 else 0.6, src="raster_skeleton"))
    # arrowheads detached from any line (series of discrete arrows) become short directed strokes
    from shapely.geometry import LineString as _LS
    route_geoms = [_LS(l["coords"]) for l in lines if len(l["coords"]) >= 2]
    for ar in arrows:
        if any(g.distance(Point(ar["tip"])) < 3 * sw / zoom + ar.get("size", 0) for g in route_geoms):
            continue
        lines.append(dict(coords=[ar["tail"], ar["tip"]], confidence=ar["confidence"] * 0.9, src="raster_arrowhead",
                          direction=(ar["tip"][0] - ar["tail"][0], ar["tip"][1] - ar["tail"][1])))
    out = _finish(lines, arrows, rejected, texts, page, 6.0, method="raster", zoom=zoom)
    out["markers"] = markers
    out["stats"]["stroke_width_px"] = round(2 * sw, 2)
    out["stats"]["markers"] = len(markers)
    out["suggested_destinations"] += [dict(x=m["x"], y=m["y"], reason=m["reason"]) for m in markers]
    return out


def _raster_arrowheads(mask: np.ndarray, zoom: float) -> tuple[list, list, float]:
    """Arrowheads in a green mask: blobs that survive an opening wider than the stroke, fitted with a triangle."""
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    skel_all = skeletonize(mask > 0)
    sw = float(np.median(dist[skel_all])) if skel_all.any() else 1.0
    k = max(3, int(round(3.0 * sw)) | 1)
    heads = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    hn, hl, hs, _ = cv2.connectedComponentsWithStats(heads, 8)
    arrows, rejected = [], []
    for i in range(1, hn):
        x, y, w, h, area = hs[i]
        if area < k * k * 0.4:
            continue
        comp = (hl[y:y + h, x:x + w] == i).astype(np.uint8)
        cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        cnt = max(cnts, key=cv2.contourArea)
        ok, tri = cv2.minEnclosingTriangle(cnt.astype(np.float32))
        if not ok or tri is None:
            continue
        tri = tri.reshape(-1, 2)
        fill_ratio = cv2.contourArea(cnt) / max(1.0, cv2.contourArea(tri.astype(np.float32)))
        if fill_ratio < 0.55:
            rejected.append(dict(reason="solid green area – not an arrowhead", rect=[x / zoom, y / zoom, (x + w) / zoom, (y + h) / zoom]))
            continue
        ar = _arrow_from_triangle([(float(px + x) / zoom, float(py + y) / zoom) for px, py in tri])
        if ar:
            ar["confidence"] = round(ar["confidence"] * min(1.0, fill_ratio + 0.2), 3)
            arrows.append(ar)
    return arrows, rejected, sw


def _rect_markers(segs, max_side: float, tol: float):
    """Find small axis-aligned-ish boxes built from four segments (muster-point / legend symbols)."""
    from .segments import angle_diff, seg_angle, seg_len

    hz = [s for s in segs if angle_diff(seg_angle(s), 0) < 8]
    vt = [s for s in segs if angle_diff(seg_angle(s), 90) < 8]
    used, boxes = set(), []
    for i, h1 in enumerate(hz):
        for j, h2 in enumerate(hz):
            if j <= i:
                continue
            x0 = max(min(h1[0][0], h1[1][0]), min(h2[0][0], h2[1][0]))
            x1 = min(max(h1[0][0], h1[1][0]), max(h2[0][0], h2[1][0]))
            if x1 - x0 < 0.6 * max(seg_len(h1), seg_len(h2)):
                continue
            y1, y2 = sorted([(h1[0][1] + h1[1][1]) / 2, (h2[0][1] + h2[1][1]) / 2])
            if not (tol * 2 < y2 - y1 <= max_side) or seg_len(h1) > max_side:
                continue
            sides = [k for k, v in enumerate(vt) if abs(min(v[0][1], v[1][1]) - y1) < tol * 2 and abs(max(v[0][1], v[1][1]) - y2) < tol * 2
                     and (abs((v[0][0] + v[1][0]) / 2 - x0) < tol * 2 or abs((v[0][0] + v[1][0]) / 2 - x1) < tol * 2)]
            if len(sides) >= 2:
                used.update({("h", i), ("h", j)} | {("v", k) for k in sides})
                boxes.append([x0, y1, x1, y2])
    def on_box(s):
        for x0, y0, x1, y1 in boxes:
            ok = True
            for p in s:
                dx = min(abs(p[0] - x0), abs(p[0] - x1)) if y0 - tol <= p[1] <= y1 + tol else 1e9
                dy = min(abs(p[1] - y0), abs(p[1] - y1)) if x0 - tol <= p[0] <= x1 + tol else 1e9
                if min(dx, dy) > tol * 1.5:
                    ok = False
            if ok:
                return True
        return False

    return [s for s in segs if not on_box(s)], boxes


def detect_raster_lines(page, dpi: float = 150, img: Optional[np.ndarray] = None, zoom: Optional[float] = None,
                        hsv: Optional[dict] = None, texts: Optional[list] = None) -> dict:
    """Phase 2 raster pipeline (scans): straight segments instead of pixel skeletons.

    Green ink → probabilistic Hough segments (the allowed gap bridges dashes and scan drop-outs) →
    collinear merge → small boxes become muster-point markers → arrowheads give direction →
    the shared assembly (gap bridging with confidence, T-joins, direction votes).
    """
    from .segments import hough_segments, merge_collinear, node_segments, seg_len

    if img is None:
        img, zoom = render_page(page, dpi)
    hsv = hsv or {}
    mask = green_mask(img, tuple(hsv.get("h_range", (35, 90))), hsv.get("s_min", 60), hsv.get("v_min", 50))
    if texts is None:
        texts = extract_page(page)["texts"] if page is not None else []
    if not mask.any():
        out = _finish([], [], [], texts, page, 6.0, method="raster", zoom=zoom)
        out["markers"] = []
        return out
    arrows, rejected, sw = _raster_arrowheads(mask, zoom)
    stroke = max(1.0, 2 * sw / zoom)
    gap_px = max(12, int(round(10.0 * zoom)))  # dash gaps up to ~10 pt
    # remove arrowheads before line finding: their sides would otherwise become short stray segments
    lines_mask = mask.copy()
    k = max(3, int(round(3.0 * sw)) | 1)
    heads = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    heads = cv2.dilate(heads, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    lines_mask[heads > 0] = 0
    head_px = max([a.get("size", 0) * zoom for a in arrows] + [0])
    gap_px = max(gap_px, int(1.4 * head_px))
    raw = hough_segments(lines_mask, zoom, min_len_px=max(10, int(5 * zoom)), max_gap_px=gap_px, threshold=max(15, int(4 * zoom)))
    segs = merge_collinear(raw, ang_tol=2.5, off_tol=max(2.0, 1.5 * stroke), gap_tol=10.0)
    segs = merge_collinear(segs, ang_tol=6.0, off_tol=max(2.0, 1.5 * stroke), gap_tol=10.0)
    head = float(np.median([a.get("size", 6.0) for a in arrows])) if arrows else 6.0
    segs = [s for s in segs if seg_len(s) >= max(8.0, 1.2 * head)]
    segs, boxes = _rect_markers(segs, max_side=150.0, tol=max(3.0, 2 * stroke))
    markers = [dict(x=(b[0] + b[2]) / 2, y=(b[1] + b[3]) / 2, rect=b, reason="green box symbol (possible muster point)") for b in boxes]
    # node the clean segments here (crossings, T-joins, short gaps) so the shared assembly needs no wide bridging
    net = node_segments(segs, join_tol=max(25.0, 2.5 * head), snap_tol=max(1.5, stroke))
    lines = []
    for u, v, gap in net["edges"]:
        a, b = net["nodes"][u], net["nodes"][v]
        conf = 0.75 if math.dist(a, b) > 30 else 0.6
        if gap > 0:
            conf = min(conf, 0.6 if gap < 15 else 0.5)
        lines.append(dict(coords=[list(a), list(b)], confidence=conf, src="raster_line", bridge=gap > 0))
    out = _finish(lines, arrows, rejected, texts, page, 6.0, method="raster_lines", zoom=zoom)
    out["method"] = "raster"
    diag = math.hypot(page.rect.width, page.rect.height) if page is not None else 2000
    markers = [m for m in markers if not (texts and _near_legend((m["x"], m["y"]), texts, diag * 0.04))]
    out["markers"] = markers
    out["stats"]["stroke_width_px"] = round(2 * sw, 2)
    out["stats"]["markers"] = len(markers)
    out["stats"]["line_segments"] = len(segs)
    out["suggested_destinations"] += [dict(x=m["x"], y=m["y"], reason=m["reason"]) for m in markers]
    return out


def _finish(lines, arrows, rejected, texts, page, min_len, method, zoom=None) -> dict:
    diag = math.hypot(page.rect.width, page.rect.height) if page is not None else 2000
    snap = max(1.5, diag * 0.002)
    # legend symbols: isolated items near legend text
    keep, legend = [], []
    for l in lines:
        mid = l["coords"][len(l["coords"]) // 2]
        if texts and _near_legend(mid, texts, radius=diag * 0.04):
            legend.append(l)
        else:
            keep.append(l)
    for l in legend:
        rejected.append(dict(reason="green symbol next to legend/notes text – treated as legend, not route",
                             rect=[min(p[0] for p in l["coords"]), min(p[1] for p in l["coords"]),
                                   max(p[0] for p in l["coords"]), max(p[1] for p in l["coords"])]))
    arrows = [a for a in arrows if not (texts and _near_legend(a["tip"], texts, radius=diag * 0.04))]
    keep = [l for l in keep if sum(math.dist(l["coords"][i], l["coords"][i + 1]) for i in range(len(l["coords"]) - 1)) > 0.2]
    bridges = [] if method == "raster_lines" else bridge_gaps(keep, max_gap=diag * 0.03, t_join_tol=snap * 2)
    head = max([a.get("size", 0) for a in arrows] + [0])
    net = assemble(keep + bridges, arrows, snap_tol=snap, id_prefix="g", source="detected_arrow",
                   min_edge_len=min_len * 0.25,
                   merge_len=snap * 2 if method in ("vector", "raster_lines") else max(snap * 2, head * 1.5))
    # remove tiny isolated fragments (single short edge, both ends dangling)
    deg = {}
    for e in net["edges"]:
        deg[e["a"]] = deg.get(e["a"], 0) + 1
        deg[e["b"]] = deg.get(e["b"], 0) + 1
    pos = {n["id"]: (n["x"], n["y"]) for n in net["nodes"]}
    edges = []
    for e in net["edges"]:
        L = math.dist(pos[e["a"]], pos[e["b"]])
        if deg[e["a"]] == 1 and deg[e["b"]] == 1 and L < min_len:
            rejected.append(dict(reason="isolated short green fragment", rect=[*pos[e["a"]], *pos[e["b"]]]))
            continue
        edges.append(e)
    used = {e["a"] for e in edges} | {e["b"] for e in edges}
    nodes = [n for n in net["nodes"] if n["id"] in used]
    suggestions = [dict(x=n["x"], y=n["y"], reason="escape-route arrow terminus")
                   for n in nodes if n["role"] == "route_terminus"]
    return dict(
        method=method,
        nodes=nodes,
        edges=edges,
        arrows=[dict(tail=list(a["tail"]), tip=list(a["tip"]), confidence=a["confidence"]) for a in arrows],
        rejected=rejected,
        suggested_destinations=suggestions,
        stats=dict(
            primitives=len(lines), arrowheads=len(arrows), bridges=len(bridges), edges=len(edges), nodes=len(nodes),
            directed_edges=sum(1 for e in edges if e["directed"]),
            needs_review=sum(1 for e in edges if e["needs_review"]), rejected=len(rejected),
        ),
    )


def detect(page, prefer: str = "auto", dpi: float = 150, hsv: Optional[dict] = None) -> dict:
    """Run vector detection if the page has green vector content, else raster."""
    if prefer in ("auto", "vector"):
        v = detect_vector(page)
        if v["edges"] or prefer == "vector":
            return v
    return detect_raster_lines(page, dpi=dpi, hsv=hsv)
