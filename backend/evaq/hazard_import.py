"""Importers for consequence results (hazard footprints).

Generic, documented formats that consequence tools can export; no vendor file
format is read directly.

CSV / Excel – contour points (one row per outline vertex)
    hazard_type, value, unit, time_s, level, contour_id, part, x, y
    Rows with the same contour_id (in file order) form one outline;
    part = "hole" marks a hole in the previous outer outline. Only x, y and
    value are required; the other columns fall back to the import defaults.

CSV / Excel – grid (one row per grid point, no contour_id column)
    hazard_type, unit, time_s, level, x, y, value
    Points of one hazard type / time / level must lie on a regular grid;
    each point is the centre of a cell. Empty values mean "no data".

GeoJSON – FeatureCollection of Polygon / MultiPolygon features with
    properties hazard_type, value, unit, time_s, level.

DXF (ASCII) – closed LWPOLYLINE / POLYLINE entities. The layer says what an
    outline is: either through the import's layer map, or a layer name such
    as THERMAL_12.5, TOX_300_T60 (value 300, at 60 s), OP_0.1 (type, value,
    optional T<seconds>), using the import's unit for the type.

Coordinates stay in the file's system; the scenario's coordinate mapping
places them on the drawing.
"""
from __future__ import annotations

import csv
import io
import json
import re
import uuid
from typing import Optional

from pydantic import BaseModel, Field
from shapely.geometry import Polygon

from .models import HAZARD_UNITS, HazardFootprint

TYPE_ALIASES = {
    "thermal_radiation": "thermal_radiation", "thermal": "thermal_radiation", "radiation": "thermal_radiation",
    "rad": "thermal_radiation", "fire": "thermal_radiation", "heat": "thermal_radiation",
    "toxic": "toxic", "tox": "toxic", "gas": "toxic",
    "flammable": "flammable", "flam": "flammable", "lfl": "flammable", "flash": "flammable",
    "overpressure": "overpressure", "op": "overpressure", "blast": "overpressure", "explosion": "overpressure",
    "smoke_visibility": "smoke_visibility", "smoke": "smoke_visibility", "vis": "smoke_visibility",
    "visibility": "smoke_visibility",
}
UNIT_ALIASES = {"kw/m²": "kW/m2", "kw/m^2": "kW/m2", "kwm2": "kW/m2", "kw/m2": "kW/m2", "w/m2": "W/m2",
                "ppm": "ppm", "lfl": "LFL_fraction", "lfl_fraction": "LFL_fraction", "fraction": "LFL_fraction",
                "%lfl": "%LFL", "bar": "bar", "barg": "bar", "mbar": "mbar", "kpa": "kPa", "psi": "psi", "psig": "psi",
                "m": "m"}


class LayerRule(BaseModel):
    hazard_type: str
    value: float
    unit: Optional[str] = None
    time_s: Optional[float] = None
    level: Optional[str] = None


class ImportOptions(BaseModel):
    hazard_type: Optional[str] = Field(None, description="Default when the file has no hazard_type")
    unit: Optional[str] = Field(None, description="Default unit when the file has none")
    time_s: float = 0.0
    level: Optional[str] = None
    layout: str = Field("auto", description="CSV/Excel: auto, contour or grid")
    sheet: Optional[str] = None
    layer_map: dict[str, LayerRule] = Field(default_factory=dict)
    label: str = ""


class ImportError_(ValueError):
    pass


def norm_type(v, default=None) -> str:
    t = (str(v).strip().lower().replace(" ", "_").replace("-", "_") if v not in (None, "") else None) or default
    if t is None:
        raise ImportError_("Hazard type missing – give a hazard_type column or choose a default")
    t = TYPE_ALIASES.get(t.lower() if isinstance(t, str) else t, t)
    if t not in HAZARD_UNITS:
        raise ImportError_(f"Unknown hazard type '{v}' (use one of {', '.join(HAZARD_UNITS)})")
    return t


def norm_unit(hazard_type: str, v, default=None) -> str:
    u = str(v).strip() if v not in (None, "") else (default or next(iter(HAZARD_UNITS[hazard_type])))
    u = UNIT_ALIASES.get(u.lower(), u)
    if u not in HAZARD_UNITS[hazard_type]:
        raise ImportError_(f"Unit '{v}' not accepted for {hazard_type} (use one of "
                           f"{', '.join(HAZARD_UNITS[hazard_type])})")
    return u


def _f(v, what: str, row: int) -> float:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        raise ImportError_(f"Row {row}: {what} '{v}' is not a number")


def _opt_f(v) -> Optional[float]:
    if v is None or str(v).strip() == "":
        return None
    return float(str(v).strip())


def _new_id() -> str:
    return "hz" + uuid.uuid4().hex[:10]


def _check_ring(pts, where: str, log: list) -> Optional[list]:
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    if len(pts) < 3:
        log.append(dict(level="warning", message=f"{where}: fewer than 3 points – skipped"))
        return None
    g = Polygon(pts)
    if not g.is_valid:
        log.append(dict(level="warning", message=f"{where}: outline crosses itself – repaired (area "
                                                 f"{g.buffer(0).area:.4g} file units²)"))
    if g.area <= 0:
        log.append(dict(level="warning", message=f"{where}: zero area – skipped"))
        return None
    return [[float(x), float(y)] for x, y in pts]


# ---------------------------------------------------------------------------
# Tables (CSV / Excel)
# ---------------------------------------------------------------------------
def _rows_csv(data: bytes) -> list[dict]:
    text = data.decode("utf-8-sig", errors="replace")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rd = csv.DictReader(io.StringIO(text), dialect=dialect)
    return [{(k or "").strip().lower(): v for k, v in r.items()} for r in rd]


def _rows_xlsx(data: bytes, sheet: Optional[str]) -> list[dict]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    head = [str(h or "").strip().lower() for h in next(it)]
    rows = []
    for r in it:
        if r is None or all(v is None for v in r):
            continue
        rows.append({h: v for h, v in zip(head, r)})
    return rows


def import_table(rows: list[dict], opts: ImportOptions, source: str) -> tuple[list[HazardFootprint], list[dict]]:
    log: list[dict] = []
    if not rows:
        raise ImportError_("The file has no data rows")
    cols = set(rows[0])
    for need in ("x", "y"):
        if need not in cols:
            raise ImportError_(f"Column '{need}' missing (found: {', '.join(sorted(cols))})")
    layout = opts.layout
    if layout == "auto":
        layout = "contour" if "contour_id" in cols else "grid"
    if "value" not in cols:
        raise ImportError_("Column 'value' missing")
    out: list[HazardFootprint] = []
    if layout == "contour":
        groups: list[tuple] = []
        cur_key, cur = None, None
        for i, r in enumerate(rows, 2):
            ht = norm_type(r.get("hazard_type"), opts.hazard_type)
            unit = norm_unit(ht, r.get("unit"), opts.unit)
            val = _f(r.get("value"), "value", i)
            t = _opt_f(r.get("time_s"))
            lev = (str(r.get("level")).strip() or None) if r.get("level") not in (None, "") else opts.level
            cid = str(r.get("contour_id", "")).strip() or f"{ht}|{val}|{t}|{lev}"
            part = str(r.get("part") or "outer").strip().lower()
            key = (cid, part)
            if key != cur_key:
                cur = dict(ht=ht, unit=unit, val=val, t=opts.time_s if t is None else t, lev=lev, cid=cid, part=part,
                           pts=[], row=i)
                groups.append(cur)
                cur_key = key
            cur["pts"].append([_f(r["x"], "x", i), _f(r["y"], "y", i)])
        last_outer: Optional[HazardFootprint] = None
        for g in groups:
            ring = _check_ring(g["pts"], f"{source} contour '{g['cid']}' (row {g['row']})", log)
            if ring is None:
                continue
            if g["part"] == "hole":
                if last_outer is None:
                    log.append(dict(level="warning", message=f"hole '{g['cid']}' has no outer outline – skipped"))
                    continue
                last_outer.holes.append(ring)
                continue
            fp = HazardFootprint(id=_new_id(), hazard_type=g["ht"], value=g["val"], unit=g["unit"], time_s=g["t"],
                                 level=g["lev"], points=ring, source=source, label=opts.label or g["cid"])
            out.append(fp)
            last_outer = fp
    elif layout == "grid":
        groups2: dict = {}
        for i, r in enumerate(rows, 2):
            ht = norm_type(r.get("hazard_type"), opts.hazard_type)
            unit = norm_unit(ht, r.get("unit"), opts.unit)
            t = _opt_f(r.get("time_s"))
            lev = (str(r.get("level")).strip() or None) if r.get("level") not in (None, "") else opts.level
            v = _opt_f(r.get("value"))
            groups2.setdefault((ht, unit, opts.time_s if t is None else t, lev), []).append(
                (_f(r["x"], "x", i), _f(r["y"], "y", i), v))
        for (ht, unit, t, lev), pts in groups2.items():
            out.append(_grid_fp(ht, unit, t, lev, pts, source, opts, log))
    else:
        raise ImportError_(f"Unknown layout '{layout}'")
    return out, log


def _spacing(vals: list[float]) -> float:
    d = [b - a for a, b in zip(vals, vals[1:]) if b - a > 1e-9]
    return min(d) if d else 1.0


def _grid_fp(ht, unit, t, lev, pts, source, opts, log) -> HazardFootprint:
    xs = sorted({p[0] for p in pts})
    ys = sorted({p[1] for p in pts})
    dx, dy = _spacing(xs), _spacing(ys)
    for arr, dd, name in ((xs, dx, "x"), (ys, dy, "y")):
        for v in arr:
            k = (v - arr[0]) / dd
            if abs(k - round(k)) > 1e-6:
                raise ImportError_(f"Grid {ht} at {t:g} s: {name} = {v:g} is not on a regular {dd:g} spacing")
    nx_ = int(round((xs[-1] - xs[0]) / dx)) + 1
    ny_ = int(round((ys[-1] - ys[0]) / dy)) + 1
    if nx_ * ny_ > 1_000_000:
        raise ImportError_("Grid too large (over 1 000 000 cells)")
    vals: list = [None] * (nx_ * ny_)
    for x, y, v in pts:
        i = int(round((x - xs[0]) / dx))
        j = int(round((y - ys[0]) / dy))
        vals[j * nx_ + i] = v
    missing = sum(1 for v in vals if v is None)
    log.append(dict(level="info", message=f"Grid {ht} at {t:g} s{' level ' + lev if lev else ''}: {nx_} × {ny_} cells "
                                          f"of {dx:g} × {dy:g}" + (f", {missing} without data" if missing else "")))
    return HazardFootprint(id=_new_id(), hazard_type=ht, value=0.0, unit=unit, time_s=t, level=lev, shape="grid",
                           grid=dict(x0=xs[0], y0=ys[0], dx=dx, dy=dy, nx=nx_, ny=ny_, values=vals),
                           source=source, label=opts.label or f"grid {ht} {t:g} s")


# ---------------------------------------------------------------------------
# GeoJSON
# ---------------------------------------------------------------------------
def import_geojson(data: bytes, opts: ImportOptions, source: str) -> tuple[list[HazardFootprint], list[dict]]:
    log: list[dict] = []
    try:
        gj = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ImportError_(f"Not valid JSON: {e}")
    feats = gj.get("features") if gj.get("type") == "FeatureCollection" else [gj]
    out = []
    for k, f in enumerate(feats or [], 1):
        props = f.get("properties") or {}
        geom = f.get("geometry") or {}
        try:
            ht = norm_type(props.get("hazard_type"), opts.hazard_type)
            unit = norm_unit(ht, props.get("unit"), opts.unit)
            if props.get("value") is None:
                raise ImportError_("no 'value' property")
            val = float(props["value"])
        except (ImportError_, ValueError) as e:
            log.append(dict(level="warning", message=f"{source} feature {k}: {e} – skipped"))
            continue
        t = props.get("time_s")
        t = opts.time_s if t is None else float(t)
        lev = props.get("level") or opts.level
        polys = []
        if geom.get("type") == "Polygon":
            polys = [geom["coordinates"]]
        elif geom.get("type") == "MultiPolygon":
            polys = geom["coordinates"]
        elif geom.get("type") == "LineString" and len(geom["coordinates"]) > 3 \
                and geom["coordinates"][0] == geom["coordinates"][-1]:
            polys = [[geom["coordinates"]]]
        else:
            log.append(dict(level="warning", message=f"{source} feature {k}: geometry {geom.get('type')} not an "
                                                     "area – skipped"))
            continue
        for j, rings in enumerate(polys):
            where = f"{source} feature {k}" + (f" part {j + 1}" if len(polys) > 1 else "")
            shell = _check_ring([list(map(float, p[:2])) for p in rings[0]], where, log)
            if shell is None:
                continue
            holes = [h for h in (_check_ring([list(map(float, p[:2])) for p in r], where + " hole", log)
                                 for r in rings[1:]) if h]
            out.append(HazardFootprint(id=_new_id(), hazard_type=ht, value=val, unit=unit, time_s=t, level=lev,
                                       points=shell, holes=holes, source=source,
                                       label=str(props.get("label") or props.get("name") or opts.label or "")))
    return out, log


# ---------------------------------------------------------------------------
# DXF (ASCII)
# ---------------------------------------------------------------------------
_LAYER_RE = re.compile(r"^(?P<type>[A-Za-z]+)[ _\-]+(?P<value>\d+(?:\.\d+)?)(?:.*?[ _\-]T(?P<time>\d+(?:\.\d+)?))?",
                       re.IGNORECASE)


def _dxf_pairs(text: str):
    lines = text.splitlines()
    for i in range(0, len(lines) - 1, 2):
        yield lines[i].strip(), lines[i + 1].strip()


def _dxf_entities(text: str) -> list[dict]:
    ents = []
    in_entities = False
    cur = None
    poly = None
    prev = None
    for code, val in _dxf_pairs(text):
        if code == "2" and prev == ("0", "SECTION"):
            in_entities = val in ("ENTITIES", "BLOCKS")
        prev = (code, val)
        if not in_entities:
            continue
        if code == "0":
            if cur is not None and cur["type"] == "LWPOLYLINE":
                ents.append(cur)
            if val == "LWPOLYLINE":
                cur = dict(type="LWPOLYLINE", layer="0", pts=[], closed=False)
            elif val == "POLYLINE":
                poly = dict(type="POLYLINE", layer="0", pts=[], closed=False)
                cur = poly
            elif val == "VERTEX" and poly is not None:
                cur = dict(type="VERTEX", x=None, y=None)
                poly["pts"].append(cur)
            elif val == "SEQEND" and poly is not None:
                poly["pts"] = [[v["x"], v["y"]] for v in poly["pts"] if v["x"] is not None]
                ents.append(poly)
                poly = None
                cur = None
            else:
                cur = None if poly is None else cur
            continue
        if cur is None:
            continue
        if cur["type"] == "LWPOLYLINE":
            if code == "8":
                cur["layer"] = val
            elif code == "70":
                cur["closed"] = bool(int(val) & 1)
            elif code == "10":
                cur["pts"].append([float(val), None])
            elif code == "20" and cur["pts"]:
                cur["pts"][-1][1] = float(val)
        elif cur["type"] == "POLYLINE":
            if code == "8":
                cur["layer"] = val
            elif code == "70":
                cur["closed"] = bool(int(val) & 1)
        elif cur["type"] == "VERTEX":
            if code == "10":
                cur["x"] = float(val)
            elif code == "20":
                cur["y"] = float(val)
    if cur is not None and cur.get("type") == "LWPOLYLINE":
        ents.append(cur)
    return ents


def import_dxf(data: bytes, opts: ImportOptions, source: str) -> tuple[list[HazardFootprint], list[dict]]:
    log: list[dict] = []
    text = data.decode("utf-8", errors="replace")
    if "SECTION" not in text[:2000] and "ENTITIES" not in text:
        raise ImportError_("Not an ASCII DXF file (binary DXF and DWG are not read – export ASCII DXF)")
    ents = _dxf_entities(text)
    out = []
    skipped: dict = {}
    for k, e in enumerate(ents, 1):
        layer = e["layer"]
        rule = opts.layer_map.get(layer)
        try:
            if rule is not None:
                ht = norm_type(rule.hazard_type)
                unit = norm_unit(ht, rule.unit, opts.unit)
                val, t, lev = rule.value, (opts.time_s if rule.time_s is None else rule.time_s), rule.level or opts.level
            else:
                m = _LAYER_RE.match(layer)
                if not m or m.group("type").lower() not in TYPE_ALIASES:
                    skipped[layer] = skipped.get(layer, 0) + 1
                    continue
                ht = norm_type(m.group("type"))
                unit = norm_unit(ht, None, opts.unit if opts.hazard_type in (None, ht) else None)
                val = float(m.group("value"))
                t = float(m.group("time")) if m.group("time") else opts.time_s
                lev = opts.level
        except ImportError_ as ex:
            log.append(dict(level="warning", message=f"Layer '{layer}': {ex} – skipped"))
            continue
        pts = [p for p in e["pts"] if p[1] is not None]
        if not e["closed"] and not (len(pts) > 2 and pts[0] == pts[-1]):
            log.append(dict(level="warning", message=f"{source} polyline {k} on layer '{layer}' is not closed – "
                                                     "treated as closed"))
        ring = _check_ring(pts, f"{source} polyline {k} (layer '{layer}')", log)
        if ring is None:
            continue
        out.append(HazardFootprint(id=_new_id(), hazard_type=ht, value=val, unit=unit, time_s=t, level=lev,
                                   points=ring, source=source, label=opts.label or layer))
    for layer, n in skipped.items():
        log.append(dict(level="info", message=f"Layer '{layer}': {n} outline(s) ignored – no layer rule and the name "
                                              "does not read as <type>_<value>"))
    return out, log


# ---------------------------------------------------------------------------
def import_file(filename: str, data: bytes, opts: ImportOptions) -> tuple[list[HazardFootprint], list[dict]]:
    name = filename.lower()
    if name.endswith((".csv", ".txt", ".tsv")):
        fps, log = import_table(_rows_csv(data), opts, filename)
    elif name.endswith((".xlsx", ".xlsm")):
        fps, log = import_table(_rows_xlsx(data, opts.sheet), opts, filename)
    elif name.endswith((".geojson", ".json")):
        fps, log = import_geojson(data, opts, filename)
    elif name.endswith(".dxf"):
        fps, log = import_dxf(data, opts, filename)
    else:
        raise ImportError_("Unsupported file type – use CSV, Excel (.xlsx), GeoJSON or ASCII DXF")
    if not fps:
        log.append(dict(level="warning", message=f"{filename}: no hazard footprints found"))
    else:
        types = sorted({f.hazard_type for f in fps})
        times = sorted({f.time_s for f in fps})
        log.insert(0, dict(level="info", message=f"{filename}: {len(fps)} footprint(s); types {', '.join(types)}; "
                                                 f"times {', '.join(f'{t:g}' for t in times)} s"))
    return fps, log
