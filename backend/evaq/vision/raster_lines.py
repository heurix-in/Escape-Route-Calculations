"""Open items: read straight linework and closed outlines from a scanned sheet.

Scanned plot plans with no escape routes drawn give the reader only ink. This
module turns that ink into the same two things the vector reader gives
(``read_vector``): straight line segments with a line "style", and closed
outlines with their fill. The road, obstacle and area logic in ``plotplan`` is
then shared with vector sheets.

Pipeline (all steps on a page rendered at ``dpi``):

1. Ink mask: grey level below ``ink_threshold`` (light grid lines and light
   building fills stay out), green ink removed (muster symbols and escape
   routes are read elsewhere), specks removed.
2. Deskew: the median angle of long Hough lines near 0°/90° (scans are often
   a degree off); the mask is rotated back before the next steps.
3. Straight lines: morphological opening with long horizontal and vertical
   kernels (``min_line_mm`` of paper) keeps solid lines and drops dashes,
   chain lines, hatching, text and arcs. Each piece becomes a segment; its
   style is its ink darkness class (dark / grey) so dark building walls do not
   pair with grey road edges.
4. Closed outlines: white regions fully enclosed by ink (holes of the ink
   components) are outlines; their fill is the mean grey inside. Outlines
   containing several diagonal strokes are marked hatched.
5. Everything is mapped back to page units on the original (skewed) page.

Only horizontal and vertical lines (after deskew) are read: diagonal and
curved roads are not. Confidence is set lower than for vector sheets and all
results are proposed for the engineer to check.
"""
from __future__ import annotations

import math
from typing import Optional

import cv2
import numpy as np
from shapely.geometry import Polygon

from ..pdf.ingest import render_page

INK_THRESHOLD = 195  # 0-255; road edges ~165, grid lines and building fill ~215, paper ~249
MIN_LINE_MM = 12.0  # shortest straight run kept (mm of paper): drops dashes, text and arcs
DARK_SPLIT = 120  # ink darker than this is "dark" (walls), lighter is "grey" (road edges)
SPECK_PX = 6


def _rot(M, pts):
    pts = np.asarray(pts, float)
    return pts @ M[:, :2].T + M[:, 2]


def deskew_angle(mask: np.ndarray, zoom: float) -> float:
    """Skew of the sheet in degrees (positive = content rotated anticlockwise in the image)."""
    lines = cv2.HoughLinesP(mask, 1, np.pi / 1800, threshold=200, minLineLength=int(60 * zoom), maxLineGap=4)
    if lines is None:
        return 0.0
    angs, wts = [], []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        a = math.degrees(math.atan2(y2 - y1, x2 - x1))
        a = (a + 45) % 90 - 45  # fold to (-45, 45]
        if abs(a) <= 5:
            angs.append(a)
            wts.append(math.hypot(x2 - x1, y2 - y1))
    if not angs:
        return 0.0
    order = np.argsort(angs)
    cw = np.cumsum(np.asarray(wts)[order])
    return float(np.asarray(angs)[order][np.searchsorted(cw, cw[-1] / 2)])


def read_raster(page, dpi: float = 150, ink_threshold: int = INK_THRESHOLD, min_line_mm: float = MIN_LINE_MM,
                img: Optional[np.ndarray] = None, zoom: Optional[float] = None) -> dict:
    if img is None:
        img, zoom = render_page(page, dpi)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    b, g, r = [img[:, :, k].astype(np.int16) for k in range(3)]
    green = (g - r > 40) & (g - b > 20)
    ink = ((gray < ink_threshold) & ~green).astype(np.uint8)
    # specks
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, 8)
    small = st[:, cv2.CC_STAT_AREA] < SPECK_PX
    small[0] = False
    ink[small[lab]] = 0
    ink *= 255
    h, w = ink.shape
    skew = deskew_angle(ink, zoom)
    centre = (w / 2.0, h / 2.0)
    M = cv2.getRotationMatrix2D(centre, skew, 1.0)  # rotates content by +skew (opencv: anticlockwise)
    # we measured the content's angle in image coordinates (y down); undo it
    Mi = cv2.getRotationMatrix2D(centre, skew, 1.0)
    Mi_inv = cv2.invertAffineTransform(Mi)
    D = cv2.warpAffine(ink, Mi, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    Dg = cv2.warpAffine(gray, Mi, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
    del M

    def to_page(pts_px):
        p = _rot(Mi_inv, pts_px)
        return [(float(x) / zoom, float(y) / zoom) for x, y in p]

    # ---- straight horizontal / vertical lines ---------------------------------
    k = max(15, int(round(min_line_mm / 25.4 * 72 * zoom)))
    segs = []
    for orient in ("h", "v"):
        ker = cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1) if orient == "h" else (1, k))
        L = cv2.morphologyEx(D, cv2.MORPH_OPEN, ker)
        n, lab, st, _ = cv2.connectedComponentsWithStats(L, 8)
        for i in range(1, n):
            x, y, ww, hh, area = st[i]
            if (ww if orient == "h" else hh) < k:
                continue
            ys, xs = np.nonzero(lab[y:y + hh, x:x + ww] == i)
            ys = ys + y
            xs = xs + x
            dark = float(np.mean(np.sort(Dg[ys, xs])[: max(1, len(xs) // 2)]))
            thick = area / max(ww if orient == "h" else hh, 1)
            if orient == "h":
                c = float(np.mean(ys))
                a, b2 = (float(xs.min()), c), (float(xs.max()), c)
            else:
                c = float(np.mean(xs))
                a, b2 = (c, float(ys.min())), (c, float(ys.max()))
            pa, pb = to_page([a, b2])
            style = ("raster", "dark" if dark < DARK_SPLIT else "grey", "[] 0")
            segs.append(dict(a=pa, b=pb, style=style, op="l", di=-(len(segs) + 1), green=False,
                             darkness=round(dark, 1), thickness_px=round(thick, 1)))

    # ---- closed outlines: white regions enclosed by ink ------------------------
    closed = cv2.dilate(D, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    cnts, hier = cv2.findContours(closed, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    # diagonal strokes (hatching): opening with short diagonal line kernels
    kd = max(9, int(round(4.0 / 25.4 * 72 * zoom)))
    diag = np.zeros_like(D)
    for kern in (np.eye(kd, dtype=np.uint8), np.fliplr(np.eye(kd, dtype=np.uint8))):
        diag |= cv2.morphologyEx(D, cv2.MORPH_OPEN, kern)
    nd, dlab, dst, dcen = cv2.connectedComponentsWithStats(diag, 8)
    # which ink component each diagonal stroke belongs to, and its direction (kernel)
    n_ink, ink_lab = cv2.connectedComponents(closed, connectivity=8)
    stroke_owner: dict = {}
    for j in range(1, nd):
        x, y, ww, hh, _a = dst[j]
        ys, xs = np.nonzero(dlab[y:y + hh, x:x + ww] == j)
        lab_j = ink_lab[ys[0] + y, xs[0] + x]
        direction = 1 if (xs[-1] - xs[0]) * (ys[-1] - ys[0]) >= 0 else -1
        stroke_owner.setdefault((int(lab_j), direction), 0)
        stroke_owner[(int(lab_j), direction)] += 1
    dcen = dcen[1:]
    shapes = []
    min_px = 40
    page_px = w * h
    hatched_ids: set = set()
    if hier is not None:
        hier = hier[0]
        # ink components (outline + strokes joined to it) with at least five parallel diagonal strokes:
        # hatched outlines. Strokes of separate shapes (circles, text) inside do not count.
        for i, c in enumerate(cnts):
            if hier[i][3] != -1:
                continue
            xx, yy, ww, hh = cv2.boundingRect(c)
            if ww * hh < 2000:
                continue
            px0, py0 = c[0, 0]
            lab_i = int(ink_lab[py0, px0])
            if max(stroke_owner.get((lab_i, 1), 0), stroke_owner.get((lab_i, -1), 0)) >= 5:
                hatched_ids.add(i)
        for i, c in enumerate(cnts):
            parent = hier[i][3]
            is_hole = parent != -1
            if not is_hole and i not in hatched_ids:
                continue
            if is_hole and parent in hatched_ids:
                continue  # the gaps between hatching strokes
            area_px = cv2.contourArea(c)
            if area_px < min_px or area_px > 0.5 * page_px:
                continue
            approx = cv2.approxPolyDP(c, 1.5, True)[:, 0, :].astype(float)
            if len(approx) < 3:
                continue
            try:
                # holes are traced on the dilated ink: grow back so the outline sits on the drawn line
                poly_px = Polygon(approx).buffer(1.0 if is_hole else 0, join_style=2)
            except Exception:
                continue
            if poly_px.is_empty or poly_px.geom_type != "Polygon":
                continue
            xx, yy, ww, hh = cv2.boundingRect(c)
            m = np.zeros((hh, ww), np.uint8)
            cv2.drawContours(m, [c - np.array([xx, yy])], -1, 255, -1)
            m = cv2.erode(m, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
            vals = Dg[yy:yy + hh, xx:xx + ww][m > 0]
            if is_hole:
                vals = vals[vals >= ink_threshold - 40]  # fill tone, not text or equipment drawn inside
            mean = float(np.mean(vals)) / 255.0 if len(vals) else 1.0
            fill = [round(mean, 3)] * 3 if mean < 0.93 else None
            pts = to_page(list(poly_px.exterior.coords))
            try:
                poly = Polygon(pts).buffer(0)
            except Exception:
                continue
            if poly.is_empty:
                continue
            shapes.append(dict(poly=poly, style=("raster", "dark", "[] 0"), fill=fill, di=-(100000 + i), green=False,
                               dashed=False, hatched=i in hatched_ids))
    return dict(segs=segs, shapes=shapes, skew_deg=round(skew, 3), zoom=zoom, ink_threshold=ink_threshold,
                min_line_mm=min_line_mm)
