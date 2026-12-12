"""Raster renderings of the drawing with analysis overlays (for reports)."""
from __future__ import annotations

from typing import Optional

import cv2
import numpy as np
import pymupdf as fitz

from ..models import DrawingModel
from ..pdf.ingest import render_page

PALETTE = [(0xD6, 0x5F, 0x1F), (0x2E, 0x8B, 0x22), (0x99, 0x33, 0xCC), (0x00, 0x88, 0xCC), (0xC0, 0x39, 0x2B),
           (0x16, 0xA0, 0x85), (0x8E, 0x44, 0xAD), (0xD3, 0x54, 0x00), (0x27, 0xAE, 0x60), (0x29, 0x80, 0xB9)]


def _bgr(rgb):
    return (rgb[2], rgb[1], rgb[0])


def _hex(h: str):
    h = h.lstrip("#")
    return (int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16))


def base_image(pdf_path: str, page_index: int, dpi: float = 110, fade: float = 0.45) -> tuple[np.ndarray, float]:
    doc = fitz.open(pdf_path)
    img, zoom = render_page(doc[page_index], dpi)
    doc.close()
    white = np.full_like(img, 255)
    return cv2.addWeighted(img, 1 - fade, white, fade, 0), zoom


def _pts(coords, z):
    return (np.array(coords, dtype=float) * z).astype(np.int32).reshape(-1, 1, 2)


def draw_network(img, model: DrawingModel, z: float, level: Optional[str] = None):
    nodes = {n.id: n for n in model.nodes}
    over = img.copy()
    for zn in model.zones:
        if len(zn.points) < 3:
            continue
        col = {"obstacle": (60, 60, 60), "restricted": (53, 53, 220), "walkable_confirmed": (102, 163, 33),
               "walkable_proposed": (11, 158, 245), "unclassified": (180, 180, 180)}[zn.kind]
        cv2.fillPoly(over, [_pts(zn.points, z)], col)
    cv2.addWeighted(over, 0.18, img, 0.82, 0, img)
    for e in model.edges:
        if e.status == "rejected" or e.a not in nodes or e.b not in nodes:
            continue
        a, b = nodes[e.a], nodes[e.b]
        pts = [(a.x, a.y)] + [tuple(p) for p in e.points] + [(b.x, b.y)]
        col = (100, 59, 24) if e.status == "confirmed" else (11, 158, 245)
        if e.closed:
            col = (53, 53, 220)
        cv2.polylines(img, [_pts(pts, z)], False, col, 2 if e.status == "confirmed" else 1, cv2.LINE_AA)
    return img


def draw_routes(img, run: dict, model: DrawingModel, z: float, highlight: Optional[str] = None):
    for i, r in enumerate(run["results"]):
        col = _bgr(PALETTE[i % len(PALETTE)])
        if r.get("path_coords") and (highlight is None or r["location_id"] == highlight):
            cv2.polylines(img, [_pts(r["path_coords"], z)], False, col, 4, cv2.LINE_AA)
        x, y = int(r["start_xy"][0] * z), int(r["start_xy"][1] * z)
        cv2.circle(img, (x, y), 8, col, -1, cv2.LINE_AA)
        cv2.circle(img, (x, y), 8, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(img, r["location_id"], (x + 10, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (20, 20, 20), 2, cv2.LINE_AA)
        cv2.putText(img, r["location_id"], (x + 10, y - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1, cv2.LINE_AA)
    _destinations(img, model, z)
    return img


def _destinations(img, model, z):
    for d in model.destinations:
        x, y = int(d.x * z), int(d.y * z)
        col = (102, 163, 33) if d.available else (120, 120, 120)
        cv2.rectangle(img, (x - 10, y - 10), (x + 10, y + 10), col, -1)
        cv2.rectangle(img, (x - 10, y - 10), (x + 10, y + 10), (255, 255, 255), 2)
        cv2.putText(img, d.id, (x + 13, y + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (20, 20, 20), 2, cv2.LINE_AA)


def draw_heatmap(img, hm: dict, model: DrawingModel, z: float):
    bands = hm["bands"]

    def color(v):
        if v is None:
            return (90, 30, 90)
        for b in bands:
            if b["max_s"] is None or v <= b["max_s"]:
                return _hex(b["color"])
        return _hex(bands[-1]["color"])

    for seg in hm["segments"]:
        pts, vals = seg["points"], seg["values"]
        for i in range(len(pts) - 1):
            v = None if vals[i] is None or vals[i + 1] is None else (vals[i] + vals[i + 1]) / 2
            p, q = pts[i], pts[i + 1]
            cv2.line(img, (int(p[0] * z), int(p[1] * z)), (int(q[0] * z), int(q[1] * z)), color(v), 6, cv2.LINE_AA)
    _destinations(img, model, z)
    return img


def to_jpeg(img, max_w: int = 2200) -> bytes:
    h, w = img.shape[:2]
    if w > max_w:
        img = cv2.resize(img, (max_w, int(h * max_w / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes()


def comparison_image(pdf_path: str, page_index: int, overlay_png_path: str) -> Optional[bytes]:
    try:
        over = cv2.imread(overlay_png_path, cv2.IMREAD_UNCHANGED)
    except Exception:
        return None
    if over is None:
        return None
    base, _ = base_image(pdf_path, page_index, 100, fade=0.8)
    if base.shape[:2] != over.shape[:2]:
        base = cv2.resize(base, (over.shape[1], over.shape[0]))
    a = over[:, :, 3:4].astype(float) / 255
    out = (base * (1 - a) + over[:, :, :3] * a).astype(np.uint8)
    return to_jpeg(out)


def _label(img, text, x, y, fg, scale=1.0):
    fs = 0.45 * scale
    th = max(1, int(round(scale)))
    (w, h), b = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, fs, th)
    pad = int(3 * scale)
    cv2.rectangle(img, (x - pad, y - h - pad), (x + w + pad, y + b + pad), (255, 255, 255), -1)
    cv2.rectangle(img, (x - pad, y - h - pad), (x + w + pad, y + b + pad), fg, max(1, th))
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, fs, (20, 20, 20), th, cv2.LINE_AA)


def annotate(img, run: dict, model: DrawingModel, z: float, scale: float = 1.0):
    """Label every start point with its ID, time and distance, and every destination with its name."""
    for i, r in enumerate(run["results"]):
        col = _bgr(PALETTE[i % len(PALETTE)])
        x, y = int(r["start_xy"][0] * z), int(r["start_xy"][1] * z)
        t = (f"{r['location_id']}  {r['total_time_s']:.0f} s / {r['distance_m']:.0f} m"
             if r.get("total_time_s") is not None else f"{r['location_id']}  NO ROUTE")
        _label(img, t, x + int(12 * scale), y + int(22 * scale), col, scale)
    for d in model.destinations:
        x, y = int(d.x * z), int(d.y * z)
        _label(img, f"{d.id} {d.name}", x + int(14 * scale), y - int(14 * scale),
               (102, 163, 33) if d.available else (120, 120, 120), scale)
    return img


def title_strip(img, lines: list[str], color_hex: str, scale: float = 1.0):
    """Add a document title strip along the bottom of an exported plot plan image."""
    h = int((18 + 22 * len(lines)) * scale)
    H, W = img.shape[:2]
    strip = np.full((h, W, 3), 255, np.uint8)
    cv2.rectangle(strip, (0, 0), (W - 1, int(6 * scale)), _hex(color_hex), -1)
    for i, t in enumerate(l for l in lines if l):
        cv2.putText(strip, t, (int(14 * scale), int((30 + 22 * i) * scale)), cv2.FONT_HERSHEY_SIMPLEX, 0.55 * scale,
                    (20, 20, 20), max(1, int(round(scale))), cv2.LINE_AA)
    img_out = np.vstack([img, strip])
    return img_out
