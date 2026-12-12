"""Vector PDF sheet writer on top of ReportLab (BSD licence).

Used where EVAQ *makes* a drawing: the demo plant, DXF import and the synthetic test plans. Coordinates
are sheet points with the origin at the top-left and y pointing down (the same convention the reader
and the rest of EVAQ use); the writer flips them for PDF.

Each call writes one painted PDF path, so a reader sees the same paths, rectangles and colours that
were drawn: ``rect`` uses the PDF ``re`` operator, ``polyline(..., close=True)`` ends with ``h``.
"""
from __future__ import annotations

import io
import re
from typing import Iterable, Optional, Sequence

from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

Pt = tuple[float, float]
RGB = Optional[Sequence[float]]

_DASH_RE = re.compile(r"\[\s*([^\]]*)\]\s*([-\d.eE]+)?")


def parse_dashes(dashes) -> Optional[tuple[list[float], float]]:
    """'[8 4] 0' (or a list) → ([8, 4], 0); None / '[] 0' → None."""
    if dashes is None:
        return None
    if isinstance(dashes, (list, tuple)):
        arr = [float(v) for v in dashes]
        return (arr, 0.0) if arr else None
    m = _DASH_RE.match(str(dashes).strip())
    if not m:
        return None
    arr = [float(v) for v in m.group(1).replace(",", " ").split()]
    if not arr:
        return None
    return arr, float(m.group(2) or 0)


class SheetPage:
    def __init__(self, writer: "SheetWriter", width: float, height: float):
        self.writer = writer
        self.width = float(width)
        self.height = float(height)
        self._ops: list = []

    # -- helpers -----------------------------------------------------------------------------------
    def _y(self, y: float) -> float:
        return self.height - y

    def _style(self, c, color: RGB, fill: RGB, width: float, dashes):
        if color is not None:
            c.setStrokeColorRGB(*[float(v) for v in color[:3]])
        if fill is not None:
            c.setFillColorRGB(*[float(v) for v in fill[:3]])
        c.setLineWidth(float(width))
        d = parse_dashes(dashes)
        if d:
            c.setDash(d[0], d[1])
        else:
            c.setDash([], 0)

    # -- drawing -----------------------------------------------------------------------------------
    def path(self, subpaths: Iterable[Sequence[Pt]], color: RGB = (0, 0, 0), fill: RGB = None, width: float = 1.0,
             dashes=None, close: bool = False):
        """One painted path made of several sub-paths (each a point list)."""
        subs = [list(s) for s in subpaths if len(s) >= 2]
        if not subs:
            return
        self._ops.append(("path", subs, color, fill, width, dashes, close))

    def line(self, a: Pt, b: Pt, color: RGB = (0, 0, 0), width: float = 1.0, dashes=None):
        self.path([[a, b]], color=color, width=width, dashes=dashes)

    def polyline(self, pts: Sequence[Pt], color: RGB = (0, 0, 0), fill: RGB = None, width: float = 1.0, dashes=None,
                 close: bool = False):
        self.path([pts], color=color, fill=fill, width=width, dashes=dashes, close=close)

    def rect(self, x0: float, y0: float, x1: float, y1: float, color: RGB = (0, 0, 0), fill: RGB = None,
             width: float = 1.0, dashes=None):
        self._ops.append(("rect", (x0, y0, x1, y1), color, fill, width, dashes))

    def circle(self, centre: Pt, r: float, color: RGB = (0, 0, 0), fill: RGB = None, width: float = 1.0, dashes=None):
        self._ops.append(("circle", centre, r, color, fill, width, dashes))

    def text(self, point: Pt, text: str, size: float = 11, color: RGB = (0, 0, 0), rotate: float = 0.0,
             font: str = "Helvetica"):
        """Text with its baseline starting at *point*; *rotate* turns it counter-clockwise (degrees)."""
        self._ops.append(("text", point, text, size, color, rotate, font))

    def image(self, x0: float, y0: float, x1: float, y1: float, image):
        """Place a raster image (PIL image, PNG/JPEG bytes or an RGB/BGR numpy array) in a rectangle."""
        self._ops.append(("image", (x0, y0, x1, y1), image))

    # -- output ------------------------------------------------------------------------------------
    def _emit(self, c):
        for op in self._ops:
            kind = op[0]
            if kind == "path":
                _, subs, color, fill, width, dashes, close = op
                self._style(c, color, fill, width, dashes)
                p = c.beginPath()
                for s in subs:
                    p.moveTo(s[0][0], self._y(s[0][1]))
                    for q in s[1:]:
                        p.lineTo(q[0], self._y(q[1]))
                    if close:
                        p.close()
                c.drawPath(p, stroke=1 if color is not None else 0, fill=1 if fill is not None else 0)
            elif kind == "rect":
                _, (x0, y0, x1, y1), color, fill, width, dashes = op
                self._style(c, color, fill, width, dashes)
                c.rect(min(x0, x1), self._y(max(y0, y1)), abs(x1 - x0), abs(y1 - y0),
                       stroke=1 if color is not None else 0, fill=1 if fill is not None else 0)
            elif kind == "circle":
                _, (cx, cy), r, color, fill, width, dashes = op
                self._style(c, color, fill, width, dashes)
                c.circle(cx, self._y(cy), r, stroke=1 if color is not None else 0, fill=1 if fill is not None else 0)
            elif kind == "text":
                _, (x, y), text, size, color, rotate, font = op
                c.saveState()
                c.setFillColorRGB(*[float(v) for v in (color or (0, 0, 0))[:3]])
                c.setFont(font, float(size))
                c.translate(x, self._y(y))
                if rotate:
                    c.rotate(float(rotate))
                c.drawString(0, 0, text)
                c.restoreState()
            elif kind == "image":
                _, (x0, y0, x1, y1), image = op
                c.drawImage(_image_reader(image), min(x0, x1), self._y(max(y0, y1)), abs(x1 - x0), abs(y1 - y0))


def _image_reader(image) -> ImageReader:
    from PIL import Image

    if isinstance(image, (bytes, bytearray)):
        return ImageReader(io.BytesIO(bytes(image)))
    if isinstance(image, Image.Image):
        return ImageReader(image)
    import numpy as np  # numpy array, assumed RGB unless it says otherwise

    arr = np.asarray(image)
    return ImageReader(Image.fromarray(arr))


class SheetWriter:
    """A multi-page vector PDF made from :class:`SheetPage` drawing calls."""

    def __init__(self):
        self.pages: list[SheetPage] = []
        self.meta: dict = {}

    def new_page(self, width: float, height: float) -> SheetPage:
        p = SheetPage(self, width, height)
        self.pages.append(p)
        return p

    def set_metadata(self, title: str = "", producer: str = "", author: str = "", subject: str = "", creator: str = ""):
        self.meta = dict(title=title, producer=producer, author=author, subject=subject, creator=creator)

    def tobytes(self) -> bytes:
        buf = io.BytesIO()
        first = self.pages[0] if self.pages else SheetPage(self, 595, 842)
        c = rl_canvas.Canvas(buf, pagesize=(first.width, first.height), pageCompression=1, invariant=1)
        if self.meta.get("title"):
            c.setTitle(self.meta["title"])
        if self.meta.get("author"):
            c.setAuthor(self.meta["author"])
        if self.meta.get("subject"):
            c.setSubject(self.meta["subject"])
        if self.meta.get("creator"):
            c.setCreator(self.meta["creator"])
        if self.meta.get("producer"):
            c.setProducer(self.meta["producer"])
        for i, p in enumerate(self.pages or [first]):
            if i:
                c.setPageSize((p.width, p.height))
            p._emit(c)
            c.showPage()
        c.save()
        return buf.getvalue()

    def save(self, path: str):
        with open(path, "wb") as f:
            f.write(self.tobytes())
