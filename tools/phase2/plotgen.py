"""Synthetic plot-plan generator for EVAQ Phase 2 tests (no real company drawings).

Draws a gas-plant-like plot plan (ReportLab, via EVAQ's sheet writer) and writes three variants plus a
ground-truth JSON:

* ``<name>-vector.pdf``   clean CAD-style export with green escape routes + arrows
* ``<name>-unmarked.pdf`` same plant, no escape routes drawn
* ``<name>-scanned.pdf``  the vector sheet printed and scanned (raster, skew, noise, JPEG)

Ground truth (metres and page units): road centre-lines, escape-route network,
start points, muster points and the shortest route length from every start point
to the nearest muster point along the true network.

Usage: python plotgen.py OUT_DIR [--plant b|c]
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import cv2
import networkx as nx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from evaq.pdf.reader import open_document  # noqa: E402
from evaq.pdf.writer import SheetWriter  # noqa: E402

MM_PER_PT = 25.4 / 72
GREEN = (0.10, 0.55, 0.20)
GREY = (0.55, 0.55, 0.55)
BLACK = (0, 0, 0)
LIGHT = (0.88, 0.88, 0.88)


class Point(tuple):
    """A sheet point with .x / .y, as the drawing code below expects."""

    def __new__(cls, x, y):
        return super().__new__(cls, (float(x), float(y)))

    x = property(lambda self: self[0])
    y = property(lambda self: self[1])


class Rect(tuple):
    def __new__(cls, *v):
        if len(v) == 2:
            (x0, y0), (x1, y1) = v
        else:
            x0, y0, x1, y1 = v
        return super().__new__(cls, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))

    x0 = property(lambda self: self[0])
    y0 = property(lambda self: self[1])
    x1 = property(lambda self: self[2])
    y1 = property(lambda self: self[3])
    width = property(lambda self: self[2] - self[0])
    height = property(lambda self: self[3] - self[1])


class Shape:
    """Collects line / rectangle / circle pieces and paints them in one style on ``finish``."""

    def __init__(self, page):
        self.page = page
        self.items: list = []

    def draw_line(self, a, b):
        a, b = tuple(a), tuple(b)
        if self.items and self.items[-1][0] == "poly" and self.items[-1][1][-1] == a:
            self.items[-1][1].append(b)
        else:
            self.items.append(("poly", [a, b]))

    def draw_polyline(self, pts):
        self.items.append(("poly", [tuple(q) for q in pts]))

    def draw_rect(self, r):
        self.items.append(("rect", tuple(r)))

    def draw_circle(self, c, r):
        self.items.append(("circle", tuple(c), float(r)))

    def finish(self, color=BLACK, fill=None, width=1.0, dashes=None, closePath=False):
        polys = [it[1] for it in self.items if it[0] == "poly"]
        if polys:
            self.page.path(polys, color=color, fill=fill, width=width, dashes=dashes, close=closePath)
        for it in self.items:
            if it[0] == "rect":
                self.page.rect(*it[1], color=color, fill=fill, width=width, dashes=dashes)
            elif it[0] == "circle":
                self.page.circle(it[1], it[2], color=color, fill=fill, width=width, dashes=dashes)
        self.items = []

    def commit(self):
        pass


class Sheet:
    """A one-page drawing: ``save(path)``, ``tobytes()`` and ``sheet[0]`` (the page, opened for reading)."""

    def __init__(self, width: float, height: float):
        self.writer = SheetWriter()
        self.page = self.writer.new_page(width, height)
        self.rect = Rect(0, 0, width, height)
        self._doc = None

    def tobytes(self) -> bytes:
        return self.writer.tobytes()

    def save(self, path) -> None:
        Path(path).write_bytes(self.tobytes())

    def __getitem__(self, i):
        if self._doc is None:
            self._doc = open_document(self.tobytes())
        return self._doc[i]


class Plant:
    """Plant layout in metres; drawing scale 1:``ratio`` on A1 landscape."""

    def __init__(self, ratio: float = 750, x0: float = 40, y0: float = 60):
        self.ratio = ratio
        self.mpu = MM_PER_PT * ratio / 1000.0  # metres per page unit
        self.x0, self.y0 = x0, y0

    def P(self, x, y):
        return Point(self.x0 + x / self.mpu, self.y0 + y / self.mpu)

    def R(self, x0, y0, x1, y1):
        a, b = self.P(x0, y0), self.P(x1, y1)
        return Rect(a, b)

    def u(self, m):
        return m / self.mpu


def plant_b() -> dict:
    """Layout B: two process units, tank bund, CCR, substation, workshop, 4 roads, 2 muster points."""
    road_w = 8.0
    roads = [  # centre-lines (metres)
        dict(id="RA", pts=[(0, 180), (540, 180)]),
        dict(id="RB", pts=[(270, 0), (270, 380)]),
        dict(id="RC", pts=[(470, 180), (470, 380)]),
        dict(id="RE", pts=[(40, 320), (270, 320)]),
    ]
    units = [
        dict(id="U100", label="UNIT-100 GAS COMPRESSION", rect=(20, 20, 240, 160), start=(130, 90), exit=(130, 176)),
        dict(id="U200", label="UNIT-200 DEHYDRATION", rect=(300, 20, 520, 160), start=(410, 90), exit=(410, 176)),
        dict(id="U300", label="UNIT-300 STABILISATION", rect=(300, 200, 450, 300), start=(375, 250), exit=(375, 184)),
    ]
    bund = dict(id="TK", label="TANK FARM T-501/502 (BUND)", rect=(20, 200, 240, 300), start=(130, 250), exit=(130, 316))
    buildings = [
        dict(id="CCR", label="CCR / CONTROL BUILDING", rect=(490, 200, 535, 240), door=(490, 220), road_pt=(474, 220)),
        dict(id="SUB", label="SUBSTATION SS-1", rect=(60, 335, 120, 372), door=(90, 335), road_pt=(90, 324)),
        dict(id="WS", label="WORKSHOP", rect=(150, 335, 220, 372), door=(185, 335), road_pt=(185, 324)),
    ]
    musters = [
        dict(id="MP1", label="MP-1 MUSTER POINT", pos=(530, 165), road_pt=(530, 176)),
        dict(id="MP2", label="ASSEMBLY POINT MP-2", pos=(282, 370), road_pt=(274, 370)),
    ]
    restricted = dict(label="NO ACCESS - TRANSFORMER YARD", rect=(400, 320, 455, 370))
    equipment = []
    rng = np.random.default_rng(7)
    for u in units:
        x0, y0, x1, y1 = u["rect"]
        cx = (x0 + x1) / 2
        # equipment on both sides of a 10 m central walkway
        for side in (-1, 1):
            for k in range(3):
                ex = cx + side * (25 + 30 * (k % 2) + rng.uniform(-3, 3))
                ey = y0 + 25 + k * ((y1 - y0 - 40) / 2.5)
                if k % 2 == 0:
                    equipment.append(dict(kind="vessel", c=(ex, ey), r=float(rng.uniform(4, 7)), tag=f"V-{u['id'][1:]}{k}{side + 1}"))
                else:
                    equipment.append(dict(kind="skid", rect=(ex - 8, ey - 5, ex + 8, ey + 5), tag=f"K-{u['id'][1:]}{k}{side + 1}"))
    tanks = [dict(kind="tank", c=(75, 250), r=28.0, tag="T-501"), dict(kind="tank", c=(185, 250), r=28.0, tag="T-502")]
    dims = [  # dimension annotations (metres) with offsets
        dict(a=(20, 10), b=(240, 10), text="220.0 m"),
        dict(a=(300, 10), b=(520, 10), text="220.0 m"),
        dict(a=(300, 310), b=(450, 310), text="150.0 m"),
        dict(a=(10, 200), b=(10, 300), text="100.0 m", vertical=True),
    ]
    # true escape network (metres): roads + access legs; travel any direction for distances
    legs = []
    for u in units + [bund]:
        legs.append([u["start"], u["exit"]])
    for b in buildings:
        legs.append([b["door"], b["road_pt"]])
    for m in musters:
        legs.append([m["pos"], m["road_pt"]])
    return dict(name="plant-b", ratio=750, road_w=road_w, roads=roads, units=units, bund=bund, buildings=buildings,
                musters=musters, restricted=restricted, equipment=equipment + tanks, dims=dims, legs=legs,
                site=(0, 0, 540, 380))


def _truth_graph(L: dict) -> nx.Graph:
    """Road centre-lines noded at crossings, plus access legs snapped onto the nearest road."""
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    lines = [LineString(r["pts"]) for r in L["roads"]]
    leg_lines = []
    for a, b in L["legs"]:
        leg_lines.append(LineString([a, b]))
    # extend each leg end that lies on/near a road onto the road centre-line
    ext = []
    for ls in leg_lines:
        a, b = ls.coords[0], ls.coords[-1]
        best = min(lines, key=lambda g: g.distance(Point(b)))
        q = best.interpolate(best.project(Point(b)))
        ext.append(LineString([a, b, (q.x, q.y)]) if math.dist(b, (q.x, q.y)) > 1e-6 else ls)
    noded = unary_union(lines + ext)
    G = nx.Graph()
    for g in getattr(noded, "geoms", [noded]):
        c = list(g.coords)
        for i in range(len(c) - 1):
            p, q = (round(c[i][0], 3), round(c[i][1], 3)), (round(c[i + 1][0], 3), round(c[i + 1][1], 3))
            G.add_edge(p, q, w=math.dist(p, q))
    return G


def truth(L: dict) -> dict:
    G = _truth_graph(L)

    def node(p):
        return min(G.nodes, key=lambda q: math.dist(q, p))

    starts = []
    for u in L["units"] + [L["bund"]]:
        starts.append(dict(id=u["id"], name=u["label"], x_m=u["start"][0], y_m=u["start"][1], kind="area"))
    for b in L["buildings"]:
        starts.append(dict(id=b["id"], name=b["label"], x_m=b["door"][0], y_m=b["door"][1], kind="building",
                           centre_m=((b["rect"][0] + b["rect"][2]) / 2, (b["rect"][1] + b["rect"][3]) / 2)))
    out_starts = []
    for s in starts:
        best = None
        for m in L["musters"]:
            try:
                d = nx.shortest_path_length(G, node((s["x_m"], s["y_m"])), node(m["pos"]), weight="w")
            except nx.NetworkXNoPath:
                continue
            if best is None or d < best[0]:
                best = (d, m["id"])
        out_starts.append(dict(s, true_distance_m=round(best[0], 2), true_muster=best[1]))
    pl = Plant(L["ratio"])
    to_u = lambda p: [round(pl.x0 + p[0] / pl.mpu, 2), round(pl.y0 + p[1] / pl.mpu, 2)]
    for s in out_starts:
        s["page"] = to_u((s["x_m"], s["y_m"]))
    return dict(
        plant=L["name"], scale_ratio=L["ratio"], metres_per_unit=pl.mpu, page_origin=[pl.x0, pl.y0],
        starts=out_starts,
        musters=[dict(id=m["id"], name=m["label"], page=to_u(m["pos"]), x_m=m["pos"][0], y_m=m["pos"][1]) for m in L["musters"]],
        network_length_m=round(sum(d["w"] for *_, d in G.edges(data=True)), 2),
        network_page=[[to_u(a), to_u(b)] for a, b in G.edges()],
        roads_page=[dict(id=r["id"], pts=[to_u(p) for p in r["pts"]]) for r in L["roads"]],
        road_width_m=L["road_w"],
        obstacles_page=[dict(kind=e["kind"], tag=e["tag"], c=to_u(e["c"]) if "c" in e else None,
                             r=(e["r"] / pl.mpu) if "r" in e else None,
                             rect=to_u(e["rect"][:2]) + to_u(e["rect"][2:]) if "rect" in e else None)
                        for e in L["equipment"]]
        + [dict(kind="building", tag=b["id"], rect=to_u(b["rect"][:2]) + to_u(b["rect"][2:])) for b in L["buildings"]],
        restricted_page=to_u(L["restricted"]["rect"][:2]) + to_u(L["restricted"]["rect"][2:]),
    )


def _arrow(shape, pl, tail, tip, size_m=5.0):
    """Filled green triangle arrowhead pointing tail->tip, tip at ``tip``."""
    dx, dy = tip[0] - tail[0], tip[1] - tail[1]
    n = math.hypot(dx, dy) or 1
    ux, uy = dx / n, dy / n
    px, py = -uy, ux
    b = (tip[0] - ux * size_m, tip[1] - uy * size_m)
    p1 = (b[0] + px * size_m * 0.45, b[1] + py * size_m * 0.45)
    p2 = (b[0] - px * size_m * 0.45, b[1] - py * size_m * 0.45)
    shape.draw_polyline([pl.P(*tip), pl.P(*p1), pl.P(*p2), pl.P(*tip)])
    shape.finish(color=GREEN, fill=GREEN, width=0.5, closePath=True)


def draw(L: dict, routes: bool) -> Sheet:
    pl = Plant(L["ratio"])
    doc = Sheet(2383.94, 1683.78)
    page = doc.page
    sh = Shape(page)
    W, H = doc.rect.width, doc.rect.height
    # sheet frame and title block
    sh.draw_rect(Rect(20, 20, W - 20, H - 20)); sh.finish(color=BLACK, width=2)
    tb = Rect(W - 290, 40, W - 30, H - 40)
    sh.draw_rect(tb); sh.finish(color=BLACK, width=1.5)
    # light coordinate grid every 50 m
    sx0, sy0, sx1, sy1 = L["site"]
    for gx in range(0, int(sx1) + 1, 50):
        sh.draw_line(pl.P(gx, sy0 - 15), pl.P(gx, sy1 + 10))
    for gy in range(0, int(sy1) + 1, 50):
        sh.draw_line(pl.P(sx0 - 15, gy), pl.P(sx1 + 10, gy))
    sh.finish(color=LIGHT, width=0.3)
    # plot boundary (chain-dashed)
    sh.draw_rect(pl.R(sx0 - 5, sy0 - 5, sx1 + 5, sy1 + 5)); sh.finish(color=BLACK, width=2, dashes="[20 6 4 6] 0")
    # roads: double edge lines, broken at crossings
    rw = L["road_w"] / 2
    from shapely.geometry import LineString
    from shapely.ops import unary_union

    road_polys = unary_union([LineString(r["pts"]).buffer(rw, cap_style=2) for r in L["roads"]])
    for poly in getattr(road_polys, "geoms", [road_polys]):
        for ring in [poly.exterior] + list(poly.interiors):
            c = list(ring.coords)
            for i in range(len(c) - 1):
                sh.draw_line(pl.P(*c[i]), pl.P(*c[i + 1]))
    sh.finish(color=GREY, width=1.0)
    # units: battery limits (dash-dot), labels
    for u in L["units"]:
        sh.draw_rect(pl.R(*u["rect"])); sh.finish(color=(0.2, 0.2, 0.2), width=1.0, dashes="[12 4 2 4] 0")
    # bund: solid double wall
    b = L["bund"]["rect"]
    sh.draw_rect(pl.R(*b)); sh.finish(color=BLACK, width=1.6)
    sh.draw_rect(pl.R(b[0] + 1.5, b[1] + 1.5, b[2] - 1.5, b[3] - 1.5)); sh.finish(color=BLACK, width=0.6)
    # equipment
    for e in L["equipment"]:
        if "c" in e:
            sh.draw_circle(pl.P(*e["c"]), pl.u(e["r"])); sh.finish(color=BLACK, width=0.8)
        else:
            sh.draw_rect(pl.R(*e["rect"])); sh.finish(color=BLACK, width=0.8)
    # buildings: filled with outline + door marker
    for bl in L["buildings"]:
        sh.draw_rect(pl.R(*bl["rect"])); sh.finish(color=BLACK, fill=(0.85, 0.85, 0.85), width=1.4)
        dx, dy = bl["door"]
        sh.draw_rect(Rect(pl.P(dx, dy).x - 6, pl.P(dx, dy).y - 3, pl.P(dx, dy).x + 6, pl.P(dx, dy).y + 3))
        sh.finish(color=BLACK, fill=(1, 1, 1), width=0.8)
    # restricted area: outline + 45° hatching
    rr = L["restricted"]["rect"]
    sh.draw_rect(pl.R(*rr)); sh.finish(color=BLACK, width=1.2)
    x0, y0, x1, y1 = rr
    k = -(y1 - y0)
    while k < (x1 - x0):
        a = (x0 + max(k, 0), y0 + max(-k, 0))
        bpt = (x0 + min(k + (y1 - y0), x1 - x0), y0 + min((x1 - x0) - k, y1 - y0))
        sh.draw_line(pl.P(*a), pl.P(*bpt))
        k += 4
    sh.finish(color=BLACK, width=0.4)
    # dimension annotations
    for dm in L["dims"]:
        a, b2 = dm["a"], dm["b"]
        sh.draw_line(pl.P(*a), pl.P(*b2))
        if dm.get("vertical"):
            for p in (a, b2):
                sh.draw_line(pl.P(p[0] - 2, p[1]), pl.P(p[0] + 2, p[1]))
        else:
            for p in (a, b2):
                sh.draw_line(pl.P(p[0], p[1] - 2), pl.P(p[0], p[1] + 2))
    sh.finish(color=BLACK, width=0.5)
    # muster point symbols (green square with cross) – kept on every variant
    for m in L["musters"]:
        c = pl.P(*m["pos"])
        sh.draw_rect(Rect(c.x - 12, c.y - 12, c.x + 12, c.y + 12)); sh.finish(color=GREEN, width=2)
        sh.draw_line(Point(c.x - 12, c.y - 12), Point(c.x + 12, c.y + 12))
        sh.draw_line(Point(c.x - 12, c.y + 12), Point(c.x + 12, c.y - 12))
        sh.finish(color=GREEN, width=1.2)
    # escape routes (green dashed + arrows), directed towards the nearest muster point
    if routes:
        G = _truth_graph(L)
        T = truth(L)
        mus = [tuple(m["pos"]) for m in L["musters"]]

        def node(p):
            return min(G.nodes, key=lambda q: math.dist(q, p))

        dist = {}
        for m in mus:
            for n_, d in nx.single_source_dijkstra_path_length(G, node(m), weight="w").items():
                dist[n_] = min(dist.get(n_, math.inf), d)
        for a, bpt in G.edges():
            if math.dist(a, bpt) < 0.5:
                continue
            tail, tip = (a, bpt) if dist[a] > dist[bpt] else (bpt, a)
            sh.draw_line(pl.P(*tail), pl.P(*tip))
        sh.finish(color=GREEN, width=3, dashes="[14 6] 0")
        for a, bpt in G.edges():
            L_ = math.dist(a, bpt)
            if L_ < 12:
                continue
            tail, tip = (a, bpt) if dist[a] > dist[bpt] else (bpt, a)
            for f in np.arange(0.5 if L_ < 60 else 0.3, 0.99, 0.35 if L_ >= 60 else 1):
                q = (tail[0] + (tip[0] - tail[0]) * f, tail[1] + (tip[1] - tail[1]) * f)
                _arrow(sh, pl, tail, q)
        del T
    # legend
    lx, ly = tb.x0 + 20, tb.y0 + 40
    if routes:
        sh.draw_line(Point(lx, ly + 40), Point(lx + 60, ly + 40)); sh.finish(color=GREEN, width=3, dashes="[14 6] 0")
    sh.draw_rect(Rect(lx + 15, ly + 70, lx + 39, ly + 94)); sh.finish(color=GREEN, width=2)
    # scale bar 0-50-100 m
    sbx, sby = tb.x0 + 20, tb.y1 - 60
    sh.draw_line(Point(sbx, sby), Point(sbx + pl.u(100), sby)); sh.finish(color=BLACK, width=2)
    sh.commit()
    # texts
    def txt(p, s, size=9, color=BLACK):
        page.text(p, s, size=size, color=color)

    for u in L["units"]:
        txt(pl.P(u["rect"][0] + 3, u["rect"][1] + 8), u["label"], 10)
    txt(pl.P(L["bund"]["rect"][0] + 3, L["bund"]["rect"][1] + 8), L["bund"]["label"], 10)
    for bl in L["buildings"]:
        txt(pl.P(bl["rect"][0] + 2, (bl["rect"][1] + bl["rect"][3]) / 2), bl["label"], 8)
    txt(pl.P(rr[0], rr[3] + 7), L["restricted"]["label"], 8)
    for m in L["musters"]:
        c = pl.P(*m["pos"])
        txt(Point(c.x + 16, c.y + 4), m["label"], 9)
    for e in L["equipment"]:
        if "c" in e:
            c = pl.P(e["c"][0] + e["r"] + 1, e["c"][1])
        else:
            c = pl.P(e["rect"][2] + 1, e["rect"][1] + 3)
        txt(c, e["tag"], 6)
    for dm in L["dims"]:
        a, b2 = dm["a"], dm["b"]
        if dm.get("vertical"):
            page.text(pl.P(a[0] - 3, (a[1] + b2[1]) / 2 + 12), dm["text"], size=8, rotate=90)
        else:
            txt(Point((pl.P(*a).x + pl.P(*b2).x) / 2 - 18, pl.P(*a).y - 4), dm["text"], 8)
    for gx in range(0, int(sx1) + 1, 100):
        txt(pl.P(gx + 1, sy0 - 9), f"E {1000 + gx}", 6, GREY)
    txt(Point(lx, ly), "LEGEND", 12)
    if routes:
        txt(Point(lx + 70, ly + 44), "ESCAPE ROUTE", 8)
    txt(Point(lx + 50, ly + 86), "MUSTER POINT", 8)
    txt(Point(tb.x0 + 20, tb.y1 - 200), "SYNTHETIC GAS PLANT B (TEST)", 11)
    txt(Point(tb.x0 + 20, tb.y1 - 175), "PLOT PLAN - ESCAPE ROUTES" if routes else "OVERALL PLOT PLAN", 9)
    txt(Point(tb.x0 + 20, tb.y1 - 150), "DWG No. TST-PP-0002  REV 0", 8)
    txt(Point(tb.x0 + 20, tb.y1 - 125), f"SCALE 1:{L['ratio']:g} @ A1", 8)
    txt(Point(sbx, sby + 14), "0", 7)
    txt(Point(sbx + pl.u(50) - 4, sby + 14), "50", 7)
    txt(Point(sbx + pl.u(100) - 8, sby + 14), "100 m", 7)
    return doc


def scan(doc, dpi=150, skew_deg=0.8, seed=3) -> Sheet:
    """Print-and-scan imitation: render, skew, blur, noise, JPEG, re-embed at the same page size."""
    page = doc[0]
    img = page.render(dpi / 72)  # BGR
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), skew_deg, 1.0)
    img = cv2.warpAffine(img, M, (w, h), borderValue=(255, 255, 255))
    img = cv2.GaussianBlur(img, (3, 3), 0.7)
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 9, img.shape)
    img = np.clip(img.astype(float) * 0.97 + noise + 4, 0, 255).astype(np.uint8)
    ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 55])
    out = Sheet(page.width, page.height)
    out.page.image(0, 0, page.width, page.height, jpg.tobytes())
    return out


def main(out_dir: str, plant: str = "b") -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    L = plant_b()
    name = L["name"]
    v = draw(L, routes=True)
    v.save(out / f"{name}-vector.pdf")
    draw(L, routes=False).save(out / f"{name}-unmarked.pdf")
    scan(v).save(out / f"{name}-scanned.pdf")
    (out / f"{name}-truth.json").write_text(json.dumps(truth(L), indent=1))
    print("written", out)


if __name__ == "__main__":
    main(sys.argv[1], *(sys.argv[2:3]))
