"""Proposed walkable network for drawings without escape-route markings.

Pipeline
--------
1. Render the sheet; build an *ink* mask (walls, equipment outlines, roads),
   ignoring text and green route markings; close small gaps (dashed lines).
2. Closed outlines below a size limit (equipment, buildings, tanks) are filled
   as physical obstacles. Engineer-defined obstacle / restricted zones are
   added; confirmed walkable zones (if any) bound the free space.
3. Free space is eroded by the minimum clearance (half the minimum passage
   width) – passages narrower than that are not proposed.
4. Free-space components containing personnel locations / destinations (or the
   largest one) are kept; others are reported as *unclassified*.
5. Medial-axis skeletonisation → route centre-lines with clear width from the
   distance transform; optional visibility-graph shortcuts across open areas.

Everything produced here is ``proposed`` and must be verified by an engineer.
"""
from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.prepared import prep
from skimage.morphology import medial_axis

from ..models import DrawingModel
from ..pdf.ingest import extract_page, render_page
from .graphbuild import assemble, prune_spurs, simplify, skeleton_polylines, to_units
from .green_routes import green_mask


def _contours_to_polys(mask: np.ndarray, zoom: float, min_area_px: float, eps_px: float, limit: int = 200,
                       min_solidity: float = 0.0):
    """External contours as page-unit polygons. ``min_solidity`` drops ring-like regions whose
    outline would enclose far more than the region itself (polygons carry no holes)."""
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cnts = sorted(cnts, key=cv2.contourArea, reverse=True)
    out = []
    for c in cnts[:limit]:
        ca = cv2.contourArea(c)
        if ca < min_area_px:
            continue
        if min_solidity > 0:
            x, y, w, h = cv2.boundingRect(c)
            tmp = np.zeros((h, w), np.uint8)
            cv2.drawContours(tmp, [c - [x, y]], -1, 255, -1)
            inside = np.count_nonzero((tmp > 0) & (mask[y:y + h, x:x + w] > 0))
            if inside / max(ca, 1.0) < min_solidity:
                continue
        a = cv2.approxPolyDP(c, eps_px, True).reshape(-1, 2)
        if len(a) >= 3:
            out.append([[round(float(x) / zoom, 2), round(float(y) / zoom, 2)] for x, y in a])
    return out


def _mask_region(mask: np.ndarray, zoom: float, eps_px: float):
    """Mask → shapely (Multi)Polygon in page units, holes included."""
    from shapely.ops import unary_union

    cnts, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hier is None:
        return None
    hier = hier[0]
    polys = []
    for i, c in enumerate(cnts):
        if hier[i][3] != -1 or cv2.contourArea(c) < 20:
            continue
        outer = cv2.approxPolyDP(c, eps_px, True).reshape(-1, 2) / zoom
        holes = []
        ch = hier[i][2]
        while ch != -1:
            h = cv2.approxPolyDP(cnts[ch], eps_px, True).reshape(-1, 2) / zoom
            if len(h) >= 3:
                holes.append(h.tolist())
            ch = hier[ch][0]
        if len(outer) >= 3:
            polys.append(Polygon(outer.tolist(), holes).buffer(0))
    return unary_union(polys) if polys else None


def generate(
    page,
    model: Optional[DrawingModel] = None,
    mpu: Optional[float] = None,
    clearance_m: float = 0.5,
    max_obstacle_m2: float = 2500.0,
    max_obstacle_aspect: float = 6.0,
    mode: str = "hybrid",
    visibility_max_m: float = 50.0,
    level: str = "L0",
    dpi: Optional[float] = None,
    ink_threshold: int = 110,
) -> dict:
    warnings = [f"Linework lighter than grey level {ink_threshold}/255 treated as crossable markings (road edges, grids, dimensions)."]
    if mpu:
        zoom = float(np.clip(mpu / 0.25, 0.6, 4.0))  # ≈ 0.25 m per pixel
    else:
        zoom = (dpi or 100) / 72
        warnings.append("Drawing not calibrated – clearance and widths estimated in drawing units (assumed 1:500 @ A3).")
        mpu = 25.4 / 72 * 500 / 1000
    # ink is detected at ≥144 dpi so thin linework survives, then area-downsampled
    hi, zoom_hi = render_page(page, max(zoom, 2.0) * 72)
    img, zoom = render_page(page, zoom * 72)
    m_per_px = mpu / zoom
    H, W = img.shape[:2]
    gray_hi = cv2.cvtColor(hi, cv2.COLOR_BGR2GRAY)
    # dark linework = physical boundaries; light/grey linework (road edges, grid and
    # dimension lines) is treated as crossable marking – configurable via ink_threshold
    ink_hi = (gray_hi < ink_threshold).astype(np.uint8) * 255
    ink_hi[green_mask(hi) > 0] = 0
    ex = extract_page(page)
    for t in ex["texts"]:
        x0, y0, x1, y1 = (int(v * zoom_hi) for v in t["bbox"])
        ink_hi[max(0, y0 - 1):y1 + 2, max(0, x0 - 1):x1 + 2] = 0
    ink = (cv2.resize(ink_hi, (W, H), interpolation=cv2.INTER_AREA) > 30).astype(np.uint8) * 255
    # close dash gaps (≈ 1.5 m)
    k = max(3, int(round(1.5 / m_per_px)) | 1)
    ink_c = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))

    # fill enclosed free regions that look like equipment / buildings: small, compact and solid.
    # Rings (e.g. between frame and plot boundary) and long strips (roads, corridors) are kept free.
    filled = np.zeros_like(ink)
    max_px = max_obstacle_m2 / (m_per_px ** 2)
    nfree, flab, fst, _ = cv2.connectedComponentsWithStats(cv2.bitwise_not(ink_c), 4)
    for i in range(1, nfree):
        x, y, w, h, area = fst[i]
        if area > max_px or area < 4 or x == 0 or y == 0 or x + w >= ink_c.shape[1] or y + h >= ink_c.shape[0]:
            continue
        comp = (flab[y:y + h, x:x + w] == i).astype(np.uint8)
        cnts_i, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        (_, _), (rw, rh), _ = cv2.minAreaRect(max(cnts_i, key=cv2.contourArea))
        if max(rw, rh) / max(1.0, min(rw, rh)) > max_obstacle_aspect:
            continue  # long thin enclosed strip = road / corridor
        if area / max(1.0, rw * rh) < 0.35:
            continue  # ring / irregular band, not a solid footprint
        filled[y:y + h, x:x + w][comp > 0] = 255
    obstacle = cv2.bitwise_or(filled, ink_c)

    walk_bounds = None
    if model:
        for z in model.zones:
            if z.level != level or len(z.points) < 3:
                continue
            pts = (np.array(z.points) * zoom).astype(np.int32)
            if z.kind in ("obstacle", "restricted"):
                cv2.fillPoly(obstacle, [pts], 255)
            elif z.kind == "walkable_confirmed":
                if walk_bounds is None:
                    walk_bounds = np.zeros_like(ink)
                cv2.fillPoly(walk_bounds, [pts], 255)
    free = cv2.bitwise_not(obstacle)
    if walk_bounds is not None:
        free = cv2.bitwise_and(free, walk_bounds)
    # page border region is never walkable
    free[:2, :] = 0
    free[-2:, :] = 0
    free[:, :2] = 0
    free[:, -2:] = 0
    r = max(1, int(round(clearance_m / m_per_px)))
    free_e = cv2.erode(free, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))

    n, lab, stats, _ = cv2.connectedComponentsWithStats(free_e, 8)
    anchors = []
    if model:
        anchors = [(p.x, p.y) for p in list(model.locations) + list(model.destinations) if p.level == level]
    keep = set()
    for (x, y) in anchors:
        px, py = int(x * zoom), int(y * zoom)
        if 0 <= px < W and 0 <= py < H:
            # nearest kept component within clearance search radius
            win = lab[max(0, py - 3 * r):py + 3 * r + 1, max(0, px - 3 * r):px + 3 * r + 1]
            ids = [v for v in np.unique(win) if v]
            keep.update(ids)
    if not keep and n > 1:
        # touching the border = outside the drawing frame; choose largest interior region
        cand = [i for i in range(1, n)]
        cand.sort(key=lambda i: -stats[i][4])
        # skip the ring between frame and boundary if it is the largest but thin
        keep.add(cand[0])
        if len(cand) > 1 and stats[cand[1]][4] > 0.5 * stats[cand[0]][4]:
            keep.add(cand[1])
            warnings.append("Two large free-space regions found – both proposed; verify which is inside the plant boundary.")
    keep_mask = np.isin(lab, list(keep)).astype(np.uint8) * 255
    unclassified_mask = ((free_e > 0) & (keep_mask == 0)).astype(np.uint8) * 255

    # medial axis on the eroded free space, distances on the uneroded one
    # Fixed seed: medial_axis breaks ties at random, so without it the suggested walkways (and the
    # resulting distances) could differ from one run to the next.
    skel, _ = medial_axis(keep_mask > 0, return_distance=True, rng=0)
    dist_full = cv2.distanceTransform((free > 0).astype(np.uint8), cv2.DIST_L2, 5)
    polys = skeleton_polylines(skel.astype(np.uint8), min_len_px=2)
    polys = prune_spurs(polys, min_spur=max(6.0, 4.0 / m_per_px))
    lines = []
    for p in polys:
        if len(p) < 2:
            continue
        lines.append(dict(coords=to_units(p, zoom), confidence=0.5))
    snap = max(1.0, 1.0 / mpu)
    net = assemble(lines, [], snap_tol=snap, id_prefix="w", source="generated_skeleton",
                   min_edge_len=2.0 / mpu, merge_len=3.0 / mpu)

    # widths from distance transform at segment samples
    pos = {nd["id"]: (nd["x"], nd["y"]) for nd in net["nodes"]}
    for e in net["edges"]:
        coords = [pos[e["a"]]] + [tuple(p) for p in e["points"]] + [pos[e["b"]]]
        ls = LineString(coords)
        ws = []
        for f in np.linspace(0.1, 0.9, 7):
            q = ls.interpolate(f, normalized=True)
            px, py = int(q.x * zoom), int(q.y * zoom)
            if 0 <= px < W and 0 <= py < H:
                ws.append(2 * dist_full[py, px] * m_per_px)
        w = float(min(ws)) if ws else None
        e["width_m"] = round(w, 2) if w else None
        e["kind"] = "walkway" if (w or 0) < 4 else "road"
        e["confidence"] = 0.55 if (w or 0) >= 1.2 else 0.4
        e["needs_review"] = True
        notes = ["generated from free-space skeleton"]
        if w and w > 30:
            notes.append("open area – verify accessibility")
        if w and w < 1.0:
            notes.append(f"narrow passage {w:.2f} m")
        e["label"] = "; ".join(notes)

    vis_edges = []
    if mode in ("hybrid", "visibility") and net["nodes"]:
        import networkx as nx

        region = _mask_region(keep_mask, zoom, 1.5)
        if region is not None and not region.is_empty:
            pr = prep(region)
            Gs = nx.Graph()
            for e in net["edges"]:
                coords = [pos[e["a"]]] + [tuple(p) for p in e["points"]] + [pos[e["b"]]]
                Gs.add_edge(e["a"], e["b"], w=LineString(coords).length)
            maxu = visibility_max_m / mpu
            key_nodes = [(nd["id"], (nd["x"], nd["y"])) for nd in net["nodes"] if nd["degree"] != 2]
            sp_cache: dict = {}

            def net_dist(a, b):
                if a not in sp_cache:
                    sp_cache[a] = nx.single_source_dijkstra_path_length(Gs, a, cutoff=3 * maxu, weight="w") if a in Gs else {}
                return sp_cache[a].get(b, math.inf)

            cands = []
            for i in range(len(key_nodes)):
                for j in range(i + 1, len(key_nodes)):
                    (ia, pa), (ib, pb) = key_nodes[i], key_nodes[j]
                    d = math.dist(pa, pb)
                    if d < 3 / mpu or d > maxu:
                        continue
                    if d > 0.75 * net_dist(ia, ib):
                        continue  # network already offers a near-direct path
                    if pr.contains(LineString([pa, pb])):
                        cands.append((d, ia, ib))
            new_nodes = []
            for k_, (px, py) in enumerate(anchors):
                vis = sorted(
                    (math.dist((px, py), p), nid) for nid, p in key_nodes
                    if math.dist((px, py), p) <= maxu and pr.contains(LineString([(px, py), p]))
                )[:2]
                if vis:
                    aid = f"wa{k_}"
                    new_nodes.append(dict(id=aid, x=round(px, 2), y=round(py, 2), role="anchor", degree=len(vis)))
                    for d, nid in vis:
                        cands.append((d, aid, nid))
            per_node: dict = {}
            for d, a_, b_ in sorted(cands):
                if per_node.get(a_, 0) >= 3 or per_node.get(b_, 0) >= 3:
                    continue
                per_node[a_] = per_node.get(a_, 0) + 1
                per_node[b_] = per_node.get(b_, 0) + 1
                vis_edges.append(dict(id=f"wv{len(vis_edges)}", a=a_, b=b_, points=[], directed=False,
                                      confidence=0.45, needs_review=True, source="generated_visibility",
                                      label="visibility-graph shortcut across open area", kind="walkway", width_m=None))
            used = {e["a"] for e in vis_edges} | {e["b"] for e in vis_edges}
            net["nodes"] += [n_ for n_ in new_nodes if n_["id"] in used]

    eps = max(1.0, 0.5 / m_per_px)
    zones = []
    for i, p in enumerate(_contours_to_polys(keep_mask, zoom, 100, eps, 30)):
        zones.append(dict(id=f"wz{i}", kind="walkable_proposed", points=p, level=level, label="Proposed free space",
                          source="generated", confidence=0.5))
    # only genuinely enclosed outlines (equipment, buildings, bunds) become obstacle zones
    obst_only = cv2.morphologyEx(filled, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    for i, p in enumerate(_contours_to_polys(obst_only, zoom, (25 / m_per_px ** 2), eps, 80)):
        zones.append(dict(id=f"oz{i}", kind="obstacle", points=p, level=level, label="Detected enclosed outline",
                          source="generated", confidence=0.5))
    for i, p in enumerate(_contours_to_polys(unclassified_mask, zoom, (100 / m_per_px ** 2), eps, 20, min_solidity=0.5)):
        zones.append(dict(id=f"uz{i}", kind="unclassified", points=p, level=level,
                          label="Free space not connected to locations – verify", source="generated", confidence=0.3))
    edges = net["edges"] + vis_edges
    for nd in net["nodes"]:
        nd["level"] = level
    return dict(
        method=f"free-space skeleton{' + visibility graph' if vis_edges else ''}",
        nodes=net["nodes"],
        edges=edges,
        zones=zones,
        warnings=warnings,
        stats=dict(
            resolution_m_per_px=round(m_per_px, 3), clearance_m=clearance_m, skeleton_segments=len(net["edges"]),
            visibility_segments=len(vis_edges), proposed_zones=sum(1 for z in zones if z["kind"] == "walkable_proposed"),
            obstacle_zones=sum(1 for z in zones if z["kind"] == "obstacle"),
            unclassified_zones=sum(1 for z in zones if z["kind"] == "unclassified"),
        ),
    )
