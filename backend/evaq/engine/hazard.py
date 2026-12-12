"""Hazard scenarios: where and when imported consequence results impair escape routes.

Time line
---------
All times are seconds from the start of the event (t = 0). A scenario's
footprints apply at ``release_time_s + footprint.time_s``. People's clocks use
the same origin: they leave at detection + alarm + pre-movement (+ any location
start delay) and the route is walked from there.

Which area is impaired
----------------------
Each hazard type is assessed only when the user has entered an impairment
limit for it (there are no built-in values). For contour data the contour that
is chosen is the conservative one: for "higher is worse" types (radiation,
toxic concentration, LFL fraction, overpressure) the contour with the largest
value that is still at or below the limit (it encloses the whole area at or
above the limit); for visibility (lower is worse) the contour with the
smallest value at or above the limit. If no contour lies on the safe side of
the limit the outermost contour is used and a warning says the result may not
be conservative. Grid data is compared cell by cell. A toxic limit may be a
toxic load C^n·t (ppm^n·min), converted to a concentration with the user's
exposure time: C = (TL / t)^(1/n).

Once a point is impaired it stays impaired (conservative: clouds that drift
away are not treated as clearing). A scenario that is not time-dependent
applies every footprint from its release time (worst-case envelope).

Route blocking
--------------
For a directed route arc walked in ``move`` seconds and left after ``delay``
seconds (doors), the latest time a person may start along it is::

    latest = min( min over points p on the arc of  T(p) − f(p) · move ,  T(end) − move − delay )

where T(p) is the time point p is first impaired and f(p) is the fraction of
the arc walked to reach p. T is constant between zone boundaries, so the
minimum is found exactly at the arc's ends, vertices and the points where it
crosses a zone boundary – which makes the result independent of how a walkway
is split into drawing segments. Points exactly on a zone boundary count as
impaired. A person may start along the arc only before ``latest``.

Because zones only grow, waiting never helps, so the earliest-arrival search
(time-dependent Dijkstra, FIFO) finds the fastest viable route exactly.
"""
from __future__ import annotations

import heapq
import math
from typing import Iterable, Optional

import networkx as nx
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from ..models import (HAZARD_UNITS, LOWER_IS_WORSE, CoordinateMapping, DrawingModel, HazardScenario,
                      ImpairmentLimit, Location, Settings)
from .network import Network, Overrides
from .timing import MOBILITY_LIMITED, arc_cost, pre_movement_delays, resolve_profile

INF = float("inf")
HAZARD_LABELS = {
    "thermal_radiation": "Thermal radiation",
    "toxic": "Toxic",
    "flammable": "Flammable (LFL fraction)",
    "overpressure": "Overpressure",
    "smoke_visibility": "Smoke / visibility",
}


# ---------------------------------------------------------------------------
# Coordinates
# ---------------------------------------------------------------------------
def to_page(mapping: CoordinateMapping, mpu: float, pts) -> list[tuple[float, float]]:
    """Map file coordinates onto drawing page units."""
    if mapping.units == "page":
        return [(float(x), float(y)) for x, y in pts]
    th = math.radians(mapping.rotation_deg)
    c, s = math.cos(th), math.sin(th)
    rx, ry = mapping.ref_file
    ox, oy = mapping.origin_page
    out = []
    for x, y in pts:
        dx = (float(x) - rx) * mapping.scale
        dy = (float(y) - ry) * mapping.scale
        if mapping.y_up:
            dy = -dy
        # anticlockwise as seen on the drawing (page y axis points down)
        px = dx * c + dy * s
        py = -dx * s + dy * c
        out.append((ox + px / mpu, oy + py / mpu))
    return out


def solve_two_point(file_pts, page_pts, mpu: float, y_up: bool = True) -> CoordinateMapping:
    """Mapping from two reference points known in both the file and on the drawing."""
    (f1, f2), (p1, p2) = file_pts, page_pts
    fdx, fdy = f2[0] - f1[0], f2[1] - f1[1]
    if y_up:
        fdy = -fdy
    pdx, pdy = (p2[0] - p1[0]) * mpu, (p2[1] - p1[1]) * mpu
    lf, lp = math.hypot(fdx, fdy), math.hypot(pdx, pdy)
    if lf < 1e-12 or lp < 1e-12:
        raise ValueError("The two reference points must be different")
    # angle of each vector as seen on the drawing (anticlockwise, y down => use -y)
    af = math.atan2(-fdy, fdx)
    ap = math.atan2(-pdy, pdx)
    rot = math.degrees(ap - af)
    rot = (rot + 180.0) % 360.0 - 180.0
    return CoordinateMapping(units="m", origin_page=[float(p1[0]), float(p1[1])],
                             ref_file=[float(f1[0]), float(f1[1])], rotation_deg=round(rot, 9),
                             y_up=y_up, scale=lp / lf)


# ---------------------------------------------------------------------------
# Limits and footprint selection
# ---------------------------------------------------------------------------
def to_base(hazard_type: str, value: float, unit: str) -> float:
    units = HAZARD_UNITS[hazard_type]
    if unit not in units:
        raise ValueError(f"Unit '{unit}' is not accepted for {hazard_type}; use one of {', '.join(units)}")
    return value * units[unit]


def effective_limit(lim: ImpairmentLimit) -> tuple[Optional[float], str]:
    """Limit in the base unit of its hazard type, and a note on how it was obtained. None = not assessed."""
    base_unit = next(iter(HAZARD_UNITS[lim.hazard_type]))
    if lim.hazard_type == "toxic" and lim.toxic_mode == "toxic_load":
        if not (lim.toxic_load and lim.toxic_exponent_n and lim.exposure_time_s):
            return None, "toxic load limit needs the load, the exponent n and the exposure time"
        t_min = lim.exposure_time_s / 60.0
        c = (lim.toxic_load / t_min) ** (1.0 / lim.toxic_exponent_n)
        return c, (f"toxic load {lim.toxic_load:g} ppm^n·min, n = {lim.toxic_exponent_n:g}, exposure "
                   f"{lim.exposure_time_s:g} s → equivalent concentration {c:.4g} ppm")
    if lim.value is None:
        return None, "no limit entered"
    v = to_base(lim.hazard_type, lim.value, lim.unit)
    return v, f"{lim.value:g} {lim.unit}" + ("" if lim.unit == base_unit else f" = {v:.4g} {base_unit}")


def _ring_ok(pts) -> bool:
    return pts is not None and len(pts) >= 3


def _poly(fp, mapping, mpu):
    shell = to_page(mapping, mpu, fp.points)
    holes = [to_page(mapping, mpu, h) for h in fp.holes if _ring_ok(h)]
    g = Polygon(shell, holes)
    if not g.is_valid:
        g = g.buffer(0)
    return g


def _grid_region(fp, limit: float, lower_worse: bool, mapping, mpu):
    g = fp.grid or {}
    nx_, ny_ = int(g["nx"]), int(g["ny"])
    dx, dy = float(g["dx"]), float(g["dy"])
    x0, y0 = float(g["x0"]), float(g["y0"])
    vals = g["values"]
    cells = []
    for j in range(ny_):
        for i in range(nx_):
            v = vals[j * nx_ + i]
            if v is None:
                continue
            vb = to_base(fp.hazard_type, float(v), fp.unit)
            hit = vb <= limit if lower_worse else vb >= limit
            if hit:
                cx, cy = x0 + i * dx, y0 + j * dy
                corners = [(cx - dx / 2, cy - dy / 2), (cx + dx / 2, cy - dy / 2), (cx + dx / 2, cy + dy / 2),
                           (cx - dx / 2, cy + dy / 2)]
                cells.append(Polygon(to_page(mapping, mpu, corners)))
    return unary_union(cells) if cells else None


def select_regions(sc: HazardScenario, mpu: float) -> tuple[list[dict], list[str], list[dict]]:
    """Pick the impairing area of every footprint group.

    Returns (regions, warnings, basis) where each region is
    {time_s (absolute), level, hazard_type, geom (page units), value, unit, note}.
    """
    limits = {l.hazard_type: l for l in sc.limits}
    warnings: list[str] = []
    basis: list[dict] = []
    regions: list[dict] = []
    types = sorted({f.hazard_type for f in sc.footprints})
    for ht in types:
        fps = [f for f in sc.footprints if f.hazard_type == ht]
        lim = limits.get(ht)
        L, note = effective_limit(lim) if lim else (None, "no limit entered")
        if L is None:
            warnings.append(f"{HAZARD_LABELS[ht]}: {len(fps)} imported footprint(s) not assessed – {note}")
            basis.append(dict(hazard_type=ht, assessed=False, note=note))
            continue
        lower = ht in LOWER_IS_WORSE
        base_unit = next(iter(HAZARD_UNITS[ht]))
        basis.append(dict(hazard_type=ht, assessed=True, limit_base=L, base_unit=base_unit, note=note,
                          basis=lim.basis))
        groups: dict = {}
        for f in fps:
            groups.setdefault((f.time_s, f.level), []).append(f)
        for (t, lev), grp in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
            t_abs = sc.release_time_s + (t if sc.time_dependent else 0.0)
            when = f"t = {t:g} s" + (f", level {lev}" if lev else "")
            geoms = []
            # grids: cell by cell
            for f in grp:
                if f.shape == "grid" and f.grid:
                    g = _grid_region(f, L, lower, sc.mapping, mpu)
                    if g is not None and not g.is_empty:
                        geoms.append(g)
            contours = [f for f in grp if f.shape == "contour" and _ring_ok(f.points)]
            chosen_val = None
            if contours:
                vals = sorted({to_base(ht, f.value, f.unit) for f in contours})
                safe = [v for v in vals if (v >= L if lower else v <= L)]
                if safe:
                    chosen_val = min(safe) if lower else max(safe)
                else:
                    chosen_val = max(vals) if lower else min(vals)
                    warnings.append(
                        f"{HAZARD_LABELS[ht]} ({when}): no contour at or {'above' if lower else 'below'} the limit "
                        f"{L:.4g} {base_unit}; the outermost contour ({chosen_val:.4g} {base_unit}) is used, which may "
                        "understate the impaired area – import a contour at the limit")
                for f in contours:
                    if abs(to_base(ht, f.value, f.unit) - chosen_val) <= 1e-9 * max(1.0, abs(chosen_val)):
                        geoms.append(_poly(f, sc.mapping, mpu))
            if not geoms:
                continue
            g = unary_union(geoms)
            if g.is_empty:
                continue
            regions.append(dict(time_s=t_abs, level=lev, hazard_type=ht, geom=g,
                                value=chosen_val, unit=base_unit,
                                note=(f"contour {chosen_val:.4g} {base_unit}" if chosen_val is not None
                                      else "grid cells at or beyond the limit")))
    if not sc.footprints:
        warnings.append("Scenario has no imported hazard data")
    return regions, warnings, basis


# ---------------------------------------------------------------------------
# Hazard field
# ---------------------------------------------------------------------------
class HazardField:
    """Time at which each point of the drawing is first impaired, per level."""

    def __init__(self, scenario: HazardScenario, mpu: float, levels: Optional[Iterable[str]] = None):
        self.scenario = scenario
        self.mpu = mpu
        self.regions, self.warnings, self.basis = select_regions(scenario, mpu)
        self.times = sorted({r["time_s"] for r in self.regions})
        self.step_units = max(1e-9, 1.0 / mpu)  # 1 m along an arc, in page units (extra sampling only)
        keys = {r["level"] for r in self.regions}
        self.cum: dict = {}
        for k in keys:
            acc = None
            lst = []
            for t in self.times:
                add = [r["geom"] for r in self.regions if r["level"] == k and r["time_s"] <= t]
                g = unary_union(add) if add else None
                if g is not None and not g.is_empty:
                    shapely.prepare(g)
                    lst.append((t, g))
            self.cum[k] = lst
        if levels is not None:
            known = set(levels)
            for k in keys:
                if k is not None and k not in known:
                    self.warnings.append(f"Hazard data for level '{k}' does not match any drawing level and is "
                                         "not applied")
        self.net: Optional[Network] = None
        self.settings: Optional[Settings] = None
        self._latest: dict = {}
        self._first: dict = {}
        self._prof: dict = {}
        self._dest_T: dict = {}

    # -- point queries ---------------------------------------------------------
    def _lists(self, levels: Iterable[Optional[str]]):
        out = list(self.cum.get(None, []))
        for lv in set(levels):
            if lv is not None:
                out += self.cum.get(lv, [])
        return out

    def impaired_time(self, x: float, y: float, levels: Iterable[Optional[str]] = (None,)) -> float:
        best = INF
        for t, g in self._lists(levels):
            if t >= best:
                continue
            if shapely.intersects_xy(g, x, y):
                best = t
        return best

    def _times_at(self, xs, ys, levels) -> np.ndarray:
        T = np.full(len(xs), INF)
        for t, g in self._lists(levels):
            hit = shapely.intersects_xy(g, xs, ys)
            T = np.where(hit & (t < T), t, T)
        return T

    @property
    def empty(self) -> bool:
        return not self.regions

    # -- arcs ------------------------------------------------------------------
    def attach(self, net: Network, model: DrawingModel, settings: Optional[Settings] = None) -> "HazardField":
        self.net = net
        self.model = model
        self.settings = settings
        self._latest.clear()
        self._first.clear()
        self._prof.clear()
        self._dest_T.clear()
        for d in model.destinations:
            n = f"destination:{d.id}"
            pos = net.pos.get(n, (d.x, d.y))
            self._dest_T[d.id] = self.impaired_time(pos[0], pos[1], [getattr(d, "level", None),
                                                                     net.level_of.get(n)])
        return self

    def _arc_levels(self, u, v) -> list:
        lu, lv = self.net.level_of.get(u), self.net.level_of.get(v)
        return [lu, lv] if lu != lv else [lu]

    def arc_profile(self, u, v, d: dict) -> tuple[np.ndarray, np.ndarray]:
        """Fractions along the arc and impairment times at the critical points (cached per arc)."""
        key = (u, v)
        hit = self._prof.get(key)
        if hit is None:
            hit = self._prof[key] = self._arc_profile(u, v, d)
        return hit

    def _arc_profile(self, u, v, d: dict) -> tuple[np.ndarray, np.ndarray]:
        geom = d.get("geom") or [self.net.pos[u], self.net.pos[v]]
        pts = [tuple(p) for p in geom]
        levels = self._arc_levels(u, v)
        lists = self._lists(levels)
        if len(pts) < 2:
            pts = [pts[0], pts[0]] if pts else [self.net.pos[u], self.net.pos[v]]
        line = LineString(pts)
        L = line.length
        if L <= 1e-12 or not lists:
            fr = np.array([0.0, 1.0])
            x = np.array([pts[0][0], pts[-1][0]])
            y = np.array([pts[0][1], pts[-1][1]])
            return fr, self._times_at(x, y, levels)
        fr = [line.project(Point(p)) / L for p in pts]
        n = int(L / self.step_units)
        if n > 1:
            fr += list(np.linspace(0.0, 1.0, min(n, 2000) + 1))
        for _, g in lists:
            if not line.intersects(g):
                continue
            inter = line.intersection(g.boundary)
            for c in shapely.get_coordinates(inter):
                fr.append(line.project(Point(c[0], c[1])) / L)
        eps = 1e-7
        fr = np.unique(np.clip(np.concatenate([np.array(fr), np.array(fr) - eps, np.array(fr) + eps]), 0.0, 1.0))
        P = shapely.line_interpolate_point(line, fr, normalized=True)
        xy = shapely.get_coordinates(P)
        return fr, self._times_at(xy[:, 0], xy[:, 1], levels)

    def latest_entry_for(self, u, v, d: dict, move_s: float, delay_s: float) -> float:
        fr, T = self.arc_profile(u, v, d)
        if not np.isfinite(T).any():
            return INF
        lat = float(np.min(T - fr * move_s))
        return min(lat, float(T[-1]) - move_s - delay_s)

    def first_impaired(self, u, v, d: dict) -> float:
        key = (u, v)
        if key not in self._first:
            _, T = self.arc_profile(u, v, d)
            self._first[key] = float(np.min(T)) if len(T) else INF
        return self._first[key]

    def latest_entry(self, u, v, profile=None, settings: Optional[Settings] = None) -> float:
        """Latest entry for the arc with a profile's free-flow walking time (cached; default 'normal')."""
        key = (u, v, profile.id if profile is not None else None)
        if key not in self._latest:
            d = self.net.G.edges[u, v]
            if self.empty:
                self._latest[key] = INF
            else:
                st = settings or getattr(self, "settings", None)
                prof = profile or (resolve_profile("normal", st) if st else None)
                c = arc_cost(d, prof, st) if (prof is not None and st is not None) else None
                move = (c.walk_time_s + c.vertical_time_s) if c else 0.0
                delay = c.delay_s if c else 0.0
                self._latest[key] = self.latest_entry_for(u, v, d, move, delay)
        return self._latest[key]

    def destination_time(self, did: str) -> float:
        return self._dest_T.get(did, INF)

    def destination_usable(self, did: str) -> bool:
        if self.scenario.destination_rule == "on_arrival":
            return True
        return math.isinf(self.destination_time(did))

    # -- wind ------------------------------------------------------------------
    def source_point(self) -> Optional[tuple[float, float]]:
        if not self.regions:
            return None
        t0 = self.times[0]
        g = unary_union([r["geom"] for r in self.regions if r["time_s"] == t0])
        c = g.centroid
        return (c.x, c.y)

    def wind_relation(self, x: float, y: float) -> Optional[str]:
        sc = self.scenario
        src = self.source_point()
        if sc.wind_from_deg is None or src is None:
            return None
        dx, dy = x - src[0], y - src[1]
        if math.hypot(dx, dy) < 1e-9:
            return "at the source"
        bearing = (math.degrees(math.atan2(dx, -dy)) - sc.drawing_north_deg) % 360.0
        downwind = (sc.wind_from_deg + 180.0) % 360.0
        diff = abs((bearing - downwind + 180.0) % 360.0 - 180.0)
        if diff < 67.5:
            return "downwind"
        if diff > 112.5:
            return "upwind"
        return "crosswind"

    def summary(self) -> dict:
        return dict(
            times_s=self.times,
            regions=[dict(time_s=r["time_s"], level=r["level"], hazard_type=r["hazard_type"], note=r["note"],
                          area_m2=round(r["geom"].area * self.mpu ** 2, 1),
                          outline=[[round(x, 2), round(y, 2)] for x, y in _outline(r["geom"])])
                     for r in self.regions],
            basis=self.basis,
            warnings=self.warnings,
        )


def _outline(g) -> list:
    if g.geom_type == "Polygon":
        return list(g.exterior.coords)
    if hasattr(g, "geoms"):
        big = max(g.geoms, key=lambda x: x.area, default=None)
        return list(big.exterior.coords) if big is not None and big.geom_type == "Polygon" else []
    return []


# ---------------------------------------------------------------------------
# Time-dependent routing
# ---------------------------------------------------------------------------
def td_dijkstra(net: Network, field: HazardField, src: str, t0: float, targets: set, profile, settings: Settings,
                no_ladder: bool, allow_ladder: bool = True, speed_factor: float = 1.0):
    """Earliest-arrival search avoiding impaired arcs. Returns (arrival, path) or (None, None)."""
    G = net.G
    best = {src: t0}
    back = {}
    done = set()
    hq = [(t0, src)]
    while hq:
        t, u = heapq.heappop(hq)
        if u in done:
            continue
        done.add(u)
        if u in targets:
            path = [u]
            while path[-1] != src:
                path.append(back[path[-1]])
            return t, path[::-1]
        for v in G.successors(u):
            d = G.edges[u, v]
            if d.get("kind") == "ladder" and (no_ladder or not allow_ladder):
                continue
            c = arc_cost(d, profile, settings)
            if c is None:
                continue
            move = (c.walk_time_s + c.vertical_time_s) / speed_factor
            if not field.empty:
                lat = field.latest_entry_for(u, v, d, move, c.delay_s) if speed_factor != 1.0 else \
                    field.latest_entry(u, v, profile, settings)
                if t >= lat:
                    continue
            tv = t + move + c.delay_s
            if tv < best.get(v, INF) - 1e-12:
                best[v] = tv
                back[v] = u
                heapq.heappush(hq, (tv, v))
    return None, None


def path_timeline(net: Network, field: HazardField, path: list, t0: float, profile, settings: Settings,
                  speed_factor: float = 1.0) -> dict:
    """Walk a node path from t0: entry time and latest entry of every arc, first block, slack and first impairment."""
    t = t0
    arcs = []
    first_block = None
    slack = INF
    first_imp = INF
    for u, v in zip(path, path[1:]):
        d = net.G.edges[u, v]
        c = arc_cost(d, profile, settings)
        move = (c.walk_time_s + c.vertical_time_s) / speed_factor
        if field.empty:
            lat, fi = INF, INF
        else:
            lat = field.latest_entry_for(u, v, d, move, c.delay_s) if speed_factor != 1.0 else \
                field.latest_entry(u, v, profile, settings)
            fi = field.first_impaired(u, v, d)
        if first_block is None and t >= lat:
            first_block = dict(edge_id=d["edge_id"], entry_s=round(t, 1), latest_entry_s=round(lat, 1),
                               label=d.get("label", ""))
        slack = min(slack, lat - t)
        first_imp = min(first_imp, fi)
        arcs.append(dict(edge_id=d["edge_id"], entry_s=t, latest_entry_s=lat))
        t += move + c.delay_s
    return dict(arrival_s=t, arcs=arcs, first_block=first_block, slack_s=slack, first_impaired_s=first_imp)


def _fmt(x: float) -> Optional[float]:
    return None if (x is None or math.isinf(x)) else round(x, 1)


def scenario_route(net: Network, field: HazardField, loc: Location, model: DrawingModel, settings: Settings,
                   ov: Overrides, normal: dict) -> dict:
    """Route of one location under the scenario.

    People keep their normal route when the hazard does not reach it before they pass; otherwise the fastest
    viable route is searched (earliest arrival avoiding impaired segments). Returns a route-result dict with
    node_path (as routing.route_location does) plus scenario fields.
    """
    from .routing import describe_path, destination_allowed

    nodes_by_id = {n.id: n for n in model.nodes}
    dsts = {d.id: d for d in model.destinations}
    profile = resolve_profile(loc.category, settings)
    no_ladder = loc.category in MOBILITY_LIMITED or profile.id in MOBILITY_LIMITED
    pre = pre_movement_delays(settings, loc.category)
    pre_total = sum(v for _, v in pre)
    t_dep = loc.start_delay_s + pre_total
    src = f"location:{loc.id}"
    T_loc = field.impaired_time(loc.x, loc.y, [loc.level, net.level_of.get(src)])
    res = dict(location_id=loc.id, name=loc.name, personnel=loc.personnel, category=loc.category, level=loc.level,
               profile=profile.id, departure_s=round(t_dep, 2), pre_movement_s=round(pre_total, 2),
               start_offset_s=loc.start_delay_s,
               location_impaired_s=_fmt(T_loc), flags=[], warnings=[])
    res["start_delay_s"] = loc.start_delay_s
    normal_path = normal.get("node_path")
    if T_loc <= t_dep:
        res.update(status="no_viable_route", scenario_status="No viable route",
                   reason=f"Location impaired at {T_loc:.0f} s, before people leave at {t_dep:.0f} s")
        return res
    if normal_path is None and normal.get("status") in ("not_connected", "invalid_start"):
        res.update(status=normal["status"], scenario_status="No route in normal conditions",
                   reason="; ".join(normal.get("warnings", [])) or normal["status"])
        return res

    # usable targets
    available = []
    unusable = []
    for d in model.destinations:
        if not d.available or d.id in ov.unavailable_destinations:
            continue
        if not destination_allowed(d, profile.id, loc.category):
            continue
        a = net.attachments.get(d.id)
        if not (a and a.graph_node):
            continue
        if not field.destination_usable(d.id):
            unusable.append(d.id)
            continue
        available.append(d.id)
    targets = available
    if settings.destination_mode == "assigned" and loc.assigned_destination:
        if loc.assigned_destination in available:
            targets = [loc.assigned_destination]
        else:
            res["flags"].append("assigned_destination_unavailable")
            res["warnings"].append(f"Assigned destination '{loc.assigned_destination}' not usable in this "
                                   "scenario – nearest usable destination used")
    tset = {f"destination:{t}" for t in targets}

    # keep the normal route when it still works
    path = None
    kept = False
    if normal_path is not None:
        ndest = normal_path[-1].split(":", 1)[1] if normal_path[-1].startswith("destination:") else None
        tl = path_timeline(net, field, normal_path, t_dep, profile, settings)
        res["normal_route_block"] = tl["first_block"]
        if tl["first_block"] is None and ndest in targets:
            path = normal_path
            kept = True
        elif tl["first_block"] is None and ndest not in targets:
            res["normal_route_block"] = dict(edge_id=None, reason=f"destination '{ndest}' not usable in this "
                                                                    "scenario")
    if path is None and tset:
        arr, path = td_dijkstra(net, field, src, t_dep, tset, profile, settings, no_ladder, allow_ladder=False)
        if path is None and not no_ladder and settings.vertical.ladder_use != "never":
            arr, path = td_dijkstra(net, field, src, t_dep, tset, profile, settings, no_ladder, allow_ladder=True)
    if path is None:
        res.update(status="no_viable_route", scenario_status="No viable route",
                   reason=("No usable destination in this scenario" if not tset else
                           "Every route to a usable destination is impaired before people can pass"))
        if unusable:
            res["warnings"].append("Destinations not usable in this scenario: " + ", ".join(unusable))
        return res
    info = describe_path(net, net.G, path, profile, settings, nodes_by_id)
    best = path[-1].split(":", 1)[1]
    tl = path_timeline(net, field, path, t_dep, profile, settings)
    travel = info["walk_time_s"] + info["vertical_time_s"]
    res.update(
        status="ok", destination_id=best, destination_name=dsts[best].name,
        distance_m=info["distance_m"], walk_time_s=info["walk_time_s"], vertical_time_s=info["vertical_time_s"],
        route_delay_s=info["route_delay_s"], travel_time_s=round(travel, 2),
        total_time_s=round(travel + info["route_delay_s"] + pre_total, 2),
        segments=info["segments"], path_coords=info["path_coords"], edge_ids=info["edge_ids"],
        node_path=path, arrival_s=round(tl["arrival_s"], 2),
        route_first_impaired_s=_fmt(tl["first_impaired_s"]),
        route_slack_s=_fmt(tl["slack_s"]),
    )
    same = kept or (normal.get("edge_ids") == info["edge_ids"] and normal.get("destination_id") == best)
    res["scenario_status"] = "Unaffected" if same else "Rerouted"
    if info["provisional"]:
        res["flags"].append("provisional")
    if any(s["kind"] == "ladder" for s in info["segments"]):
        res["flags"].append("ladder_used")
    return res
