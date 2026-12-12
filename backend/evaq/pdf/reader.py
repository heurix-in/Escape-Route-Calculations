"""PDF reading on top of PDFium (pypdfium2, Apache-2.0 / BSD-3-Clause).

This module is the only place in EVAQ that talks to a PDF library when *reading* a drawing. It gives
the rest of the code a small, library-neutral page object:

* ``page.width`` / ``page.height`` / ``page.rect`` – the displayed (rotated) sheet size in points
* ``page.get_drawings()`` – vector paths, one dict per painted path (line art only, no text/images)
* ``page.text_lines()`` – text, grouped into lines, with a bounding box, size, colour and direction
* ``page.image_rects()`` / ``page.annotations()`` – raster images and annotations
* ``page.render(zoom)`` – a BGR image where pixel = page unit × zoom

All coordinates are **displayed page units**: origin at the top-left of the visible sheet, y down,
the page's /Rotate already applied, so they line up with the rendered image and with PDF.js.

Path items follow the conventions EVAQ used before (``("l", a, b)``, ``("c", p0, p1, p2, p3)``,
``("re", (x0, y0, x1, y1))`` and ``("qu", (ul, ur, ll, lr))``). Rectangles and closed four-sided
outlines are recognised with the same rules as before so the geometry the analysis sees is unchanged:
a closed sub-path of three lines that is an axis-parallel rectangle becomes ``re``; four consecutive
lines of a stroked path that close on themselves become ``qu``; a ``closepath`` that is not a
rectangle adds the closing line.
"""
from __future__ import annotations

import ctypes
import math
from dataclasses import dataclass
from typing import Iterator, Optional, Union

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as R

Pt = tuple[float, float]

ANNOT_NAMES = {
    1: "Text", 2: "Link", 3: "FreeText", 4: "Line", 5: "Square", 6: "Circle", 7: "Polygon", 8: "PolyLine",
    9: "Highlight", 10: "Underline", 11: "Squiggly", 12: "StrikeOut", 13: "Stamp", 14: "Caret", 15: "Ink",
    16: "Popup", 17: "FileAttachment", 18: "Sound", 19: "Movie", 20: "Widget", 21: "Screen", 22: "PrinterMark",
    23: "TrapNet", 24: "Watermark", 25: "3D", 26: "RichMedia", 27: "XFAWidget", 28: "Redact",
}
_SKIP_ANNOTS = {2, 16, 20}  # links, popups and form fields are not drawing content


class PdfError(ValueError):
    pass


@dataclass(frozen=True)
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def __iter__(self):
        return iter((self.x0, self.y0, self.x1, self.y1))


def _mat_mul(a, b):
    """Compose PDF matrices (a then b), each (a, b, c, d, e, f)."""
    a0, b0, c0, d0, e0, f0 = a
    a1, b1, c1, d1, e1, f1 = b
    return (a0 * a1 + b0 * c1, a0 * b1 + b0 * d1, c0 * a1 + d0 * c1, c0 * b1 + d0 * d1,
            e0 * a1 + f0 * c1 + e1, e0 * b1 + f0 * d1 + f1)


def _obj_matrix(h) -> tuple:
    m = R.FS_MATRIX()
    if not R.FPDFPageObj_GetMatrix(h, m):
        return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    return (m.a, m.b, m.c, m.d, m.e, m.f)


def _rgb(getter, h) -> Optional[tuple]:
    r, g, b, a = (ctypes.c_uint() for _ in range(4))
    if not getter(h, r, g, b, a):
        return None
    return (r.value / 255.0, g.value / 255.0, b.value / 255.0)


def _fmt_g(v: float) -> str:
    s = f"{v:g}"
    return s


class Page:
    """One page of an open :class:`Document`."""

    def __init__(self, doc: "Document", index: int):
        self.doc = doc
        self.number = index
        self._p = doc._pdf[index]
        self.rotation = int(self._p.get_rotation()) % 360
        cb = self._p.get_cropbox()  # falls back to the MediaBox
        self._box = tuple(float(v) for v in cb)
        bw, bh = self._box[2] - self._box[0], self._box[3] - self._box[1]
        self._uw, self._uh = bw, bh  # unrotated size
        if self.rotation in (90, 270):
            self.width, self.height = bh, bw
        else:
            self.width, self.height = bw, bh
        self.rect = Rect(0.0, 0.0, self.width, self.height)
        self._textpage = None
        self._annots = None
        self._flat = False

    def _content(self):
        """The page with annotation appearances merged into its content (read-only, in memory), so mark-ups
        drawn with a PDF editor count as drawing content, as they always have."""
        if not self._flat:
            self.annotations()  # read them before they are merged away
            if R.FPDFPage_GetAnnotCount(self._p.raw) > 0:
                if self._textpage is not None:
                    self._textpage.close()
                    self._textpage = None
                if R.FPDFPage_Flatten(self._p.raw, R.FLAT_NORMALDISPLAY) == R.FLATTEN_SUCCESS:
                    self._p.close()
                    self._p = self.doc._pdf[self.number]
            self._flat = True
        return self._p

    # -- coordinates -------------------------------------------------------------------------------
    def _to_unrotated(self, x: float, y: float) -> Pt:
        """PDF user space → unrotated sheet coordinates (top-left of the crop box, y down)."""
        return (x - self._box[0], self._box[3] - y)

    def _rot(self, p: Pt) -> Pt:
        """Unrotated sheet coordinates → displayed coordinates (the page's /Rotate applied)."""
        u, v = p
        r = self.rotation
        if r == 0:
            return (u, v)
        if r == 90:
            return (self._uh - v, u)
        if r == 180:
            return (self._uw - u, self._uh - v)
        return (v, self._uw - u)

    def _to_display(self, x: float, y: float) -> Pt:
        """PDF user space → displayed sheet coordinates (top-left origin, y down, rotation applied)."""
        return self._rot(self._to_unrotated(x, y))

    def _rect_display(self, l, b, r, t) -> Rect:
        pts = [self._to_display(l, b), self._to_display(r, t)]
        return Rect(min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))

    # -- page objects --------------------------------------------------------------------------------
    def _walk(self, handles, parent=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0), depth=0) -> Iterator[tuple]:
        for h in handles:
            t = R.FPDFPageObj_GetType(h)
            m = _mat_mul(_obj_matrix(h), parent)
            if t == R.FPDF_PAGEOBJ_FORM:
                if depth < 16:
                    n = R.FPDFFormObj_CountObjects(h)
                    yield from self._walk((R.FPDFFormObj_GetObject(h, i) for i in range(max(n, 0))), m, depth + 1)
            else:
                yield t, h, m

    def _objects(self):
        raw = self._content().raw
        n = R.FPDFPage_CountObjects(raw)
        return self._walk(R.FPDFPage_GetObject(raw, i) for i in range(n))

    def get_drawings(self) -> list[dict]:
        """Painted vector paths in paint order (clip-only and unpainted paths are left out)."""
        out = []
        x_ = ctypes.c_float()
        y_ = ctypes.c_float()
        for t, h, m in self._objects():
            if t != R.FPDF_PAGEOBJ_PATH:
                continue
            fillmode, stroke = ctypes.c_int(), ctypes.c_int()
            if not R.FPDFPath_GetDrawMode(h, fillmode, stroke):
                continue
            do_fill, do_stroke = fillmode.value != 0, bool(stroke.value)
            if not do_fill and not do_stroke:
                continue
            a, b, c, d, e, f = m

            def tp(px, py):  # rectangles are recognised before the page rotation is applied
                return self._to_unrotated(a * px + c * py + e, b * px + d * py + f)

            segs = []
            for i in range(R.FPDFPath_CountSegments(h)):
                s = R.FPDFPath_GetPathSegment(h, i)
                R.FPDFPathSegment_GetPoint(s, x_, y_)
                segs.append((R.FPDFPathSegment_GetType(s), tp(x_.value, y_.value), bool(R.FPDFPathSegment_GetClose(s))))
            items, closed_flag, bpts = _trace(segs, fill_only=do_fill and not do_stroke)
            if not items:
                continue
            if self.rotation:
                items = [_rotate_item(it, self._rot) for it in items]
                bpts = [self._rot(p) for p in bpts]
            xs = [p[0] for p in bpts]
            ys = [p[1] for p in bpts]
            factor = math.sqrt(abs(a * d - b * c))
            dd = dict(items=items, closePath=closed_flag, rect=(min(xs), min(ys), max(xs), max(ys)),
                      type="fs" if (do_fill and do_stroke) else ("f" if do_fill else "s"), even_odd=fillmode.value == 1)
            dd["fill"] = _rgb(R.FPDFPageObj_GetFillColor, h) if do_fill else None
            if do_stroke:
                dd["color"] = _rgb(R.FPDFPageObj_GetStrokeColor, h)
                w = ctypes.c_float()
                dd["width"] = factor * (w.value if R.FPDFPageObj_GetStrokeWidth(h, w) else 1.0)
                n = R.FPDFPageObj_GetDashCount(h)
                if n > 0:
                    arr = (ctypes.c_float * n)()
                    R.FPDFPageObj_GetDashArray(h, arr, n)
                    ph = ctypes.c_float()
                    R.FPDFPageObj_GetDashPhase(h, ph)
                    dd["dashes"] = "[ " + "".join(_fmt_g(factor * v) + " " for v in arr) + "] " + _fmt_g(factor * ph.value)
                else:
                    dd["dashes"] = "[] 0"
            else:
                dd["color"] = None
                dd["width"] = None
                dd["dashes"] = None
            out.append(dd)
        return out

    def image_rects(self) -> list[Rect]:
        out = []
        for t, h, m in self._objects():
            if t != R.FPDF_PAGEOBJ_IMAGE:
                continue
            a, b, c, d, e, f = m  # an image fills the unit square of its matrix
            pts = [(e, f), (a + e, b + f), (c + e, d + f), (a + c + e, b + d + f)]
            dp = [self._to_display(*p) for p in pts]
            out.append(Rect(min(p[0] for p in dp), min(p[1] for p in dp), max(p[0] for p in dp), max(p[1] for p in dp)))
        return out

    # -- text --------------------------------------------------------------------------------------
    def _tp(self):
        if self._textpage is None:
            self._textpage = self._content().get_textpage()
        return self._textpage

    def text_lines(self) -> list[dict]:
        """Text grouped into lines: dict(text, bbox, size, color, dir) in displayed units.

        Characters are taken in content order. A new line starts when the text object changes and the
        next run does not continue the previous one on the same baseline (same direction and size,
        baseline within 20 % of the size, gap under one character height)."""
        tp = self._tp()
        raw = tp.raw
        n = R.FPDFText_CountChars(raw)
        runs: list[dict] = []
        l_, r_, b_, t_ = (ctypes.c_double() for _ in range(4))
        ox, oy = ctypes.c_double(), ctypes.c_double()
        box = R.FS_RECTF()
        cr, cg, cb, ca = (ctypes.c_uint() for _ in range(4))
        cur = None
        x0p, y0p, x1p, y1p = self._box
        for i in range(n):
            if R.FPDFText_IsGenerated(raw, i) == 1:
                continue
            u = R.FPDFText_GetUnicode(raw, i)
            ch = chr(u) if u else ""
            if ch in ("\r", "\n", "\x02", "￾", "") :
                continue
            obj = R.FPDFText_GetTextObject(raw, i)
            key = ctypes.cast(obj, ctypes.c_void_p).value if obj else None
            if cur is None or cur["obj"] != key:
                size = float(R.FPDFText_GetFontSize(raw, i))
                ang = float(R.FPDFText_GetCharAngle(raw, i))
                if ang < 0:
                    ang = 0.0
                color = "#000000"
                if R.FPDFText_GetFillColor(raw, i, cr, cg, cb, ca):
                    color = "#%02x%02x%02x" % (cr.value, cg.value, cb.value)
                cur = dict(obj=key, chars=[], boxes=[], origins=[], size=size, ang=ang, color=color)
                runs.append(cur)
            if R.FPDFText_GetLooseCharBox(raw, i, box):
                cb_ = (box.left, box.bottom, box.right, box.top)
            elif R.FPDFText_GetCharBox(raw, i, l_, r_, b_, t_):
                cb_ = (l_.value, b_.value, r_.value, t_.value)
            else:
                continue
            if cb_[2] < x0p or cb_[0] > x1p or cb_[3] < y0p or cb_[1] > y1p:
                continue  # off the sheet: not part of the drawing
            cur["chars"].append(ch)
            cur["boxes"].append(cb_)
            R.FPDFText_GetCharOrigin(raw, i, ox, oy)
            cur["origins"].append((ox.value, oy.value))
        lines: list[dict] = []
        for run in runs:
            if not run["boxes"] or not "".join(run["chars"]).strip():
                continue
            ca_, sa = math.cos(run["ang"]), math.sin(run["ang"])
            o0, o1 = run["origins"][0], run["origins"][-1]
            last = lines[-1] if lines else None
            if last is not None and last["_ang"] == run["ang"] and abs(last["size"] - run["size"]) < 0.01:
                # project the start of this run onto the previous run's baseline
                lx, ly = last["_end"]
                dx, dy = o0[0] - lx, o0[1] - ly
                along = dx * ca_ + dy * sa
                across = -dx * sa + dy * ca_
                s = max(run["size"], 1e-6)
                if abs(across) < 0.2 * s and -0.2 * s <= along - last["_adv"] < 1.0 * s:
                    gap = along - last["_adv"]
                    last["_text"] += (" " if gap > 0.15 * s and not last["_text"].endswith(" ") else "") + "".join(run["chars"])
                    last["_boxes"] += run["boxes"]
                    last["_end"] = o1
                    last["_adv"] = _advance(run, ca_, sa)
                    continue
            lines.append(dict(_text="".join(run["chars"]), _boxes=list(run["boxes"]), _end=o1, _adv=_advance(run, ca_, sa),
                              _ang=run["ang"], size=run["size"], color=run["color"]))
        out = []
        for ln in lines:
            txt = ln["_text"].strip()
            if not txt:
                continue
            l = min(bx[0] for bx in ln["_boxes"])
            b = min(bx[1] for bx in ln["_boxes"])
            r = max(bx[2] for bx in ln["_boxes"])
            t = max(bx[3] for bx in ln["_boxes"])
            rc = self._rect_display(l, b, r, t)
            ang = ln["_ang"]
            out.append(dict(text=txt, bbox=[rc.x0, rc.y0, rc.x1, rc.y1], size=ln["size"], color=ln["color"],
                            dir=[round(math.cos(ang), 6), round(math.sin(ang), 6)]))
        return out

    def word_count(self) -> int:
        return sum(len(t["text"].split()) for t in self.text_lines())

    def get_text(self) -> str:
        """Plain text of the page, one line per text line."""
        return "\n".join(t["text"] for t in self.text_lines())

    # -- annotations ---------------------------------------------------------------------------------
    def annotations(self) -> list[dict]:
        if self._annots is not None:
            return [dict(a) for a in self._annots]
        raw = self._p.raw
        out = []
        for i in range(R.FPDFPage_GetAnnotCount(raw)):
            a = R.FPDFPage_GetAnnot(raw, i)
            if not a:
                continue
            try:
                st = R.FPDFAnnot_GetSubtype(a)
                if st in _SKIP_ANNOTS:
                    continue
                rc = R.FS_RECTF()
                if not R.FPDFAnnot_GetRect(a, rc):
                    continue
                n = R.FPDFAnnot_GetStringValue(a, b"Contents", None, 0)
                content = ""
                if n > 2:
                    buf = ctypes.create_string_buffer(n)
                    R.FPDFAnnot_GetStringValue(a, b"Contents", ctypes.cast(buf, ctypes.POINTER(R.FPDF_WCHAR)), n)
                    content = buf.raw[: n - 2].decode("utf-16-le", errors="replace")
                r = self._rect_display(min(rc.left, rc.right), min(rc.bottom, rc.top), max(rc.left, rc.right), max(rc.bottom, rc.top))
                out.append(dict(type=ANNOT_NAMES.get(st, "Unknown"), content=content, rect=[r.x0, r.y0, r.x1, r.y1]))
            finally:
                R.FPDFPage_CloseAnnot(a)
        self._annots = out
        return [dict(a) for a in out]

    # -- rendering -----------------------------------------------------------------------------------
    def render(self, zoom: float) -> np.ndarray:
        """BGR uint8 image of the displayed page at *zoom* pixels per point (annotations drawn)."""
        # same pixel size as the previous renderer: ceil(size × zoom − 0.001)
        W = max(1, math.ceil(self.width * zoom - 0.001))
        H = max(1, math.ceil(self.height * zoom - 0.001))
        img = self._render_scan(zoom, W, H)
        if img is not None:
            return img
        bm = self._content().render(scale=zoom, draw_annots=True, may_draw_forms=True, fill_color=(255, 255, 255, 255))
        arr = bm.to_numpy()
        if arr.ndim == 2:
            img = np.repeat(arr[:, :, None], 3, axis=2)
        else:
            img = arr[:, :, :3]
        img = img[:H, :W]
        if img.shape[0] < H or img.shape[1] < W:
            pad = np.full((H, W, 3), 255, np.uint8)
            pad[: img.shape[0], : img.shape[1]] = img
            img = pad
        return np.ascontiguousarray(img)

    def _render_scan(self, zoom: float, W: int, H: int) -> Optional[np.ndarray]:
        """A scanned sheet (one upright image and nothing else that shows) is drawn straight from the image's
        own pixels, resampled with OpenCV. At the scan's own resolution this gives the scan pixel for pixel,
        which is what the image readers measure on; PDFium's renderer would resample it slightly."""
        img_h = None
        m_img = None
        for t, h, m in self._objects():
            if t == R.FPDF_PAGEOBJ_IMAGE and img_h is None:
                img_h, m_img = h, m
            elif t == R.FPDF_PAGEOBJ_TEXT and R.FPDFTextObj_GetTextRenderMode(h) == R.FPDF_TEXTRENDERMODE_INVISIBLE:
                continue  # an OCR text layer does not show
            else:
                return None
        if img_h is None:
            return None
        a, b, c, d, e, f = m_img
        if abs(b) > 1e-6 or abs(c) > 1e-6 or abs(a) < 1e-6 or abs(d) < 1e-6:
            return None
        bmp = R.FPDFImageObj_GetBitmap(img_h)
        if not bmp:
            return None
        try:
            fmt = R.FPDFBitmap_GetFormat(bmp)
            bw, bh = R.FPDFBitmap_GetWidth(bmp), R.FPDFBitmap_GetHeight(bmp)
            stride = R.FPDFBitmap_GetStride(bmp)
            chans = {R.FPDFBitmap_Gray: 1, R.FPDFBitmap_BGR: 3, R.FPDFBitmap_BGRx: 4}.get(fmt)
            if chans is None or bw <= 0 or bh <= 0:
                return None  # alpha or unusual formats: let PDFium draw the page
            buf = R.FPDFBitmap_GetBuffer(bmp)
            raw = np.ctypeslib.as_array(ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)), shape=(bh * stride,))
            px = raw.reshape(bh, stride)[:, : bw * chans].reshape(bh, bw, chans).copy()
        finally:
            R.FPDFBitmap_Destroy(bmp)
        if chans == 1:
            px = np.repeat(px, 3, axis=2)
        else:
            px = px[:, :, :3]
        # the image's pixels as they appear on the unrotated sheet (top-left origin, y down) ...
        if a < 0:
            px = px[:, ::-1]
        if d < 0:
            px = px[::-1]
        # ... then turned with the sheet (/Rotate turns it clockwise) and placed in displayed coordinates
        if self.rotation:
            px = np.rot90(px, k=-(self.rotation // 90))
        r = self._rect_display(e, f, e + a, f + d)
        cx0, cy0 = math.floor(r.x0 * zoom + 1e-6), math.floor(r.y0 * zoom + 1e-6)
        cx1, cy1 = math.ceil(r.x1 * zoom - 1e-3), math.ceil(r.y1 * zoom - 1e-3)
        tw, th = max(1, cx1 - cx0), max(1, cy1 - cy0)
        ih, iw = px.shape[:2]
        if (tw, th) != (iw, ih):
            interp = cv2.INTER_AREA if tw <= iw and th <= ih else cv2.INTER_LINEAR
            px = cv2.resize(np.ascontiguousarray(px), (tw, th), interpolation=interp)
        canvas = np.full((H, W, 3), 255, np.uint8)
        sx0, sy0 = max(0, -cx0), max(0, -cy0)
        dx0, dy0 = max(0, cx0), max(0, cy0)
        cw, ch = min(tw - sx0, W - dx0), min(th - sy0, H - dy0)
        if cw > 0 and ch > 0:
            canvas[dy0:dy0 + ch, dx0:dx0 + cw] = px[sy0:sy0 + ch, sx0:sx0 + cw]
        return np.ascontiguousarray(canvas)

    def close(self):
        if self._textpage is not None:
            self._textpage.close()
            self._textpage = None


def _advance(run, ca_, sa) -> float:
    """Distance along the baseline from the run's last glyph origin to the end of its last glyph box."""
    o = run["origins"][-1]
    bx = run["boxes"][-1]
    ends = [(bx[0] - o[0]) * ca_ + (bx[1] - o[1]) * sa, (bx[2] - o[0]) * ca_ + (bx[3] - o[1]) * sa,
            (bx[0] - o[0]) * ca_ + (bx[3] - o[1]) * sa, (bx[2] - o[0]) * ca_ + (bx[1] - o[1]) * sa]
    return max(ends)


def _rotate_item(it, rot):
    op = it[0]
    if op in ("l", "c"):
        return (op,) + tuple(rot(p) for p in it[1:])
    if op == "re":
        x0, y0, x1, y1 = it[1]
        a, b = rot((x0, y0)), rot((x1, y1))
        return ("re", (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])))
    return ("qu", tuple(rot(p) for p in it[1]))


def _item_points(it):
    op = it[0]
    if op == "l":
        return [it[1], it[2]]
    if op == "c":
        return list(it[1:5])
    if op == "re":
        x0, y0, x1, y1 = it[1]
        return [(x0, y0), (x1, y1)]
    if op == "qu":
        return list(it[1])
    return []


def _trace(segs, fill_only: bool):
    """Turn PDFium path segments (type, point, close) into line-art items."""
    MOVE, LINE, BEZ = R.FPDF_SEGMENT_MOVETO, R.FPDF_SEGMENT_LINETO, R.FPDF_SEGMENT_BEZIERTO
    items: list = []
    bpts: list = []  # points that count towards the path's bounding box
    closed_flag = False
    first = last = None
    linecount = 0
    havemove = False
    i = 0
    n = len(segs)

    def closepath():
        nonlocal linecount, last, havemove, closed_flag
        if linecount == 3 and _checkrect(items):
            linecount = 0
            last = first
            havemove = False
            return
        linecount = 0
        if havemove:
            if last != first:
                items.append(("l", last, first))
                last = first
        else:
            closed_flag = True
        havemove = False

    while i < n:
        t, p, close = segs[i]
        if t == MOVE:
            if not bpts:
                bpts.append(p)
            first = last = p
            havemove = True
            linecount = 0
            i += 1
            continue
        if last is None:
            first = last = p
            havemove = True
            bpts.append(p)
        if t == LINE:
            if close and p == first and havemove:
                # PDFium spells "h" as a line back to the start with the close flag
                closepath()
                i += 1
                continue
            items.append(("l", last, p))
            bpts.append(p)
            last = p
            linecount += 1
            if linecount == 4 and not fill_only:
                if _checkquad(items):
                    linecount = 0
            if close:
                closepath()
            i += 1
        elif t == BEZ:
            if i + 2 >= n:
                break
            c1, c2, end = segs[i][1], segs[i + 1][1], segs[i + 2][1]
            items.append(("c", last, c1, c2, end))
            bpts.extend((c1, c2, end))
            last = end
            linecount = 0
            close = segs[i + 2][2]
            i += 3
            if close:
                closepath()
        else:
            i += 1
    return items, closed_flag, bpts


def _checkquad(items) -> bool:
    f = [items[-4 + k][1] for k in range(4)]
    lp = items[-1][2]
    if lp != f[0]:
        return False
    # ul = p0, ll = p1, lr = p2, ur = p3
    items[-4:] = [("qu", (f[0], f[3], f[1], f[2]))]
    return True


def _checkrect(items) -> bool:
    if len(items) < 3 or any(it[0] != "l" for it in items[-3:]):
        return False
    ll, lr = items[-3][1], items[-3][2]
    ur, ul = items[-1][1], items[-1][2]
    if ll[1] != lr[1] or ll[0] != ul[0] or ur[1] != ul[1] or ur[0] != lr[0]:
        return False
    if ul[1] < lr[1]:
        r = (ul[0], ul[1], lr[0], lr[1])
    else:
        r = (ll[0], ll[1], ur[0], ur[1])
    r = (min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3]))
    items[-3:] = [("re", r)]
    return True


class Document:
    def __init__(self, source: Union[str, bytes]):
        try:
            self._pdf = pdfium.PdfDocument(source)
        except pdfium.PdfiumError as ex:
            raise PdfError(f"Uploaded file is not a readable PDF ({ex})") from None
        self._pages: dict[int, Page] = {}

    @property
    def page_count(self) -> int:
        return len(self._pdf)

    def __len__(self):
        return len(self._pdf)

    def __getitem__(self, i: int) -> Page:
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError("page index out of range")
        if i not in self._pages:
            self._pages[i] = Page(self, i)
        return self._pages[i]

    def __iter__(self) -> Iterator[Page]:
        for i in range(len(self)):
            yield self[i]

    @property
    def metadata(self) -> dict:
        try:
            md = self._pdf.get_metadata_dict(skip_empty=False)
        except Exception:  # noqa: BLE001
            md = {}
        return {k.lower(): (v or "") for k, v in md.items()}

    def close(self):
        for p in self._pages.values():
            p.close()
        self._pages.clear()
        self._pdf.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def open_document(source: Union[str, bytes]) -> Document:
    if isinstance(source, (bytes, bytearray)):
        source = bytes(source)
    doc = Document(source)
    if doc.page_count == 0:
        doc.close()
        raise PdfError("PDF has no pages")
    return doc
