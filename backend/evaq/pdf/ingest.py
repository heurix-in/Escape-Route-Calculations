"""PDF ingestion: page inventory, vector/text/image extraction, rendering.

All returned coordinates are in *displayed page units* – PyMuPDF's unrotated
extraction coordinates are transformed with ``page.rotation_matrix`` so they
match the rendered image (pixel / zoom) and PDF.js' default viewport.
"""
from __future__ import annotations

import re
import shutil
from typing import Optional

import cv2
import numpy as np
import pymupdf as fitz

from ..calibration import detect_paper_size, suggestions
from ..models import DrawingMeta, PageInfo

GREEN_HUE = (0.20, 0.47)  # fraction of hue circle (~72°–170°)


def open_pdf(path: str) -> fitz.Document:
    doc = fitz.open(path)
    if not doc.is_pdf:
        raise ValueError("Uploaded file is not a PDF")
    if doc.page_count == 0:
        raise ValueError("PDF has no pages")
    return doc


def is_green(rgb) -> bool:
    if not rgb or len(rgb) < 3:
        return False
    import colorsys

    h, s, v = colorsys.rgb_to_hsv(*rgb[:3])
    return GREEN_HUE[0] <= h <= GREEN_HUE[1] and s >= 0.35 and v >= 0.25


def _tp(m: fitz.Matrix, p) -> tuple[float, float]:
    q = fitz.Point(p) * m
    return (q.x, q.y)


def page_info(page: fitz.Page) -> PageInfo:
    drawings = page.get_drawings()
    words = page.get_text("words")
    images = page.get_images(full=True)
    green = sum(1 for d in drawings if is_green(d.get("color")) or is_green(d.get("fill")))
    area = page.rect.width * page.rect.height
    img_cover = 0.0
    for img in images:
        try:
            for r in page.get_image_rects(img[0]):
                img_cover += abs(r.width * r.height)
        except Exception:
            pass
    is_raster = (len(drawings) < 20 and img_cover > 0.5 * area) or (len(drawings) == 0 and len(images) > 0)
    return PageInfo(
        index=page.number,
        width=page.rect.width,
        height=page.rect.height,
        rotation=page.rotation,
        vector_count=len(drawings),
        text_count=len(words),
        image_count=len(images),
        green_vector_count=green,
        is_raster=bool(is_raster),
    )


def extract_page(page: fitz.Page, max_paths: int = 60000) -> dict:
    """Vector paths, line segments, text and annotations in displayed page units."""
    m = page.rotation_matrix
    texts = []
    for b in page.get_text("dict").get("blocks", []):
        for line in b.get("lines", []):
            spans = line.get("spans", [])
            txt = " ".join(s["text"] for s in spans).strip()
            if not txt:
                continue
            r = fitz.Rect(line["bbox"]) * m
            color = spans[0].get("color", 0) if spans else 0
            texts.append(dict(text=txt, bbox=[r.x0, r.y0, r.x1, r.y1], size=spans[0].get("size", 0) if spans else 0,
                              color="#%06x" % color, dir=list(line.get("dir", (1, 0)))))
    paths = []
    segments = []
    for i, d in enumerate(page.get_drawings()):
        if i >= max_paths:
            break
        items = []
        for it in d["items"]:
            op = it[0]
            if op == "l":
                a, b = _tp(m, it[1]), _tp(m, it[2])
                items.append(("l", [a, b]))
                segments.append((a[0], a[1], b[0], b[1]))
            elif op == "c":
                pts = [_tp(m, p) for p in it[1:5]]
                items.append(("c", pts))
            elif op == "re":
                r = fitz.Rect(it[1]) * m
                items.append(("re", [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]))
            elif op == "qu":
                q = it[1]
                items.append(("qu", [_tp(m, q.ul), _tp(m, q.ur), _tp(m, q.lr), _tp(m, q.ll)]))
        color = d.get("color")
        fill = d.get("fill")
        paths.append(dict(
            items=items,
            color=list(color) if color else None,
            fill=list(fill) if fill else None,
            width=d.get("width") or 0,
            closed=bool(d.get("closePath")),
            rect=list(fitz.Rect(d["rect"]) * m),
            green=is_green(color) or is_green(fill),
        ))
    annots = []
    for a in page.annots() or []:
        r = a.rect * m
        annots.append(dict(type=a.type[1], content=(a.info or {}).get("content", ""), rect=[r.x0, r.y0, r.x1, r.y1]))
    return dict(texts=texts, paths=paths, segments=segments, annotations=annots)


def render_page(page: fitz.Page, dpi: float = 150) -> tuple[np.ndarray, float]:
    """Render to a BGR image. Returns (image, zoom) where pixel = page_unit × zoom."""
    zoom = dpi / 72.0
    # guard against enormous sheets
    max_px = 9000
    longest = max(page.rect.width, page.rect.height) * zoom
    if longest > max_px:
        zoom *= max_px / longest
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    else:
        img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    return np.ascontiguousarray(img), zoom


REV_RE = re.compile(r"\bREV(?:ISION)?\.?\s*[:#]?\s*([A-Z]?\d{0,2}[A-Z]?)\b", re.IGNORECASE)
DWG_RE = re.compile(r"\b(?:DWG|DRAWING)\s*(?:NO|NUMBER|#)\.?\s*[:]?\s*([A-Z0-9][A-Z0-9\-_/.]{3,})", re.IGNORECASE)


def detect_meta(doc: fitz.Document, page: fitz.Page, texts: list[dict]) -> DrawingMeta:
    md = doc.metadata or {}
    rev = ""
    dwg = ""
    scale = ""
    for t in texts:
        s = t["text"]
        if not rev:
            m = REV_RE.search(s)
            if m and m.group(1):
                rev = m.group(1).upper()
        if not dwg:
            m = DWG_RE.search(s)
            if m:
                dwg = m.group(1)
        if not scale and "SCALE" in s.upper():
            scale = s.strip()[:80]
    title = md.get("title") or ""
    if not title:
        big = sorted(texts, key=lambda t: -t.get("size", 0))
        title = big[0]["text"][:120] if big else ""
    return DrawingMeta(
        title=title,
        drawing_number=dwg,
        revision_text=rev,
        scale_text=scale,
        paper_size=detect_paper_size((page.rect.width, page.rect.height)),
        producer=md.get("producer") or "",
    )


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_page(img_bgr: np.ndarray, zoom: float) -> list[dict]:
    """OCR words (only when Tesseract is installed). Returns text items in page units."""
    if not ocr_available():
        return []
    import pytesseract

    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    data = pytesseract.image_to_data(gray, output_type=pytesseract.Output.DICT)
    out = []
    for i, txt in enumerate(data["text"]):
        txt = (txt or "").strip()
        if not txt or float(data["conf"][i]) < 50:
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        out.append(dict(text=txt, bbox=[x / zoom, y / zoom, (x + w) / zoom, (y + h) / zoom], size=h / zoom,
                        color="#000000", ocr=True, conf=float(data["conf"][i])))
    return out


def preprocess_scan(img_bgr: np.ndarray) -> tuple[np.ndarray, dict]:
    """Deskew, denoise, contrast-normalise and (if low resolution) upscale a scanned drawing."""
    info: dict = {}
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    if max(h, w) < 2000:
        f = 2000 / max(h, w)
        img_bgr = cv2.resize(img_bgr, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        info["upscaled"] = round(f, 2)
    den = cv2.fastNlMeansDenoising(gray, None, 10, 7, 21)
    thr = cv2.adaptiveThreshold(den, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10)
    angle = estimate_skew(thr)
    info["skew_deg"] = round(angle, 2)
    if abs(angle) > 0.1:
        M = cv2.getRotationMatrix2D((img_bgr.shape[1] / 2, img_bgr.shape[0] / 2), angle, 1.0)
        img_bgr = cv2.warpAffine(img_bgr, M, (img_bgr.shape[1], img_bgr.shape[0]), flags=cv2.INTER_LINEAR,
                                 borderValue=(255, 255, 255))
        info["deskewed"] = True
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l)
    img_bgr = cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)
    return img_bgr, info


def estimate_skew(binary: np.ndarray) -> float:
    """Dominant small-angle line orientation (degrees) from Hough lines on ink pixels."""
    ink = 255 - binary
    lines = cv2.HoughLinesP(ink, 1, np.pi / 720, threshold=200, minLineLength=max(100, binary.shape[1] // 10), maxLineGap=5)
    if lines is None:
        return 0.0
    angles = []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        a = ((a + 45) % 90) - 45
        if abs(a) < 10:
            angles.append(a)
    return float(np.median(angles)) if angles else 0.0


def ingest(path: str) -> dict:
    """Inventory every page, and derive metadata + calibration suggestions for the first page."""
    doc = open_pdf(path)
    pages = [page_info(p) for p in doc]
    best = max(range(len(pages)), key=lambda i: (pages[i].vector_count + 50 * pages[i].green_vector_count + pages[i].image_count))
    analysis = analyse_page(doc, best)
    doc.close()
    return dict(pages=pages, default_page=best, **analysis)


def analyse_page(doc: fitz.Document, index: int) -> dict:
    page = doc[index]
    ex = extract_page(page)
    texts = ex["texts"]
    ocr_used = False
    info = page_info(page)
    if info.is_raster and len(texts) < 5 and ocr_available():
        img, zoom = render_page(page, 200)
        texts = ocr_page(img, zoom)
        ocr_used = True
    meta = detect_meta(doc, page, texts)
    cands, suggested = suggestions(texts, ex["segments"], (page.rect.width, page.rect.height))
    return dict(
        meta=meta,
        calibration=suggested,
        calibration_candidates=cands,
        texts=texts,
        annotations=ex["annotations"],
        ocr_used=ocr_used,
        ocr_available=ocr_available(),
        stats=dict(paths=len(ex["paths"]), segments=len(ex["segments"]), texts=len(texts),
                   green_paths=sum(1 for p in ex["paths"] if p["green"])),
    )


def page_png(path: str, index: int, dpi: float = 110, max_px: Optional[int] = None) -> bytes:
    doc = open_pdf(path)
    page = doc[index]
    zoom = dpi / 72
    if max_px:
        zoom = min(zoom, max_px / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    data = pix.tobytes("png")
    doc.close()
    return data
