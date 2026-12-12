"""Write the sample hazard import templates (synthetic data, no vendor files).

All templates describe the same synthetic jet fire, in site coordinates (metres, y up):
thermal radiation contours 5 / 12.5 / 37.5 kW/m2 as squares centred on E 1045, N 2000 with
half-sides 10 / 5 / 2 m, reached 75 s after the release. The grid template holds the same
field on a 1 m grid. A second set of outlines shows a toxic cloud and an overpressure ring.

Usage:  python tools/phase4/make_hazard_templates.py <output folder>
"""
import csv
import json
import sys
from pathlib import Path

CX, CY, T = 1045.0, 2000.0, 75
LEVELS = ((5.0, 10.0), (12.5, 5.0), (37.5, 2.0))


def square(cx, cy, h):
    return [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]


def grid_value(x, y):
    d = max(abs(x - CX), abs(y - CY))
    for v, h in reversed(LEVELS):
        if d <= h:
            return v
    return 1.0


def main(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    # 1. CSV contour points
    with open(out / "hazard_contours.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["hazard_type", "value", "unit", "time_s", "level", "contour_id", "part", "x", "y"])
        for v, h in LEVELS:
            for x, y in square(CX, CY, h):
                w.writerow(["thermal_radiation", v, "kW/m2", T, "", f"JF-{v:g}", "outer", x, y])
    # 2. CSV grid (cell centres, 1 m)
    with open(out / "hazard_grid.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["hazard_type", "unit", "time_s", "level", "x", "y", "value"])
        for j in range(-12, 13):
            for i in range(-12, 13):
                x, y = CX + i, CY + j
                w.writerow(["thermal_radiation", "kW/m2", T, "", x, y, grid_value(x, y)])
    # 3. Excel contour points (same columns as the CSV)
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Contours"
    ws.append(["hazard_type", "value", "unit", "time_s", "level", "contour_id", "part", "x", "y"])
    for v, h in LEVELS:
        for x, y in square(CX, CY, h):
            ws.append(["thermal_radiation", v, "kW/m2", T, None, f"JF-{v:g}", "outer", x, y])
    wb.save(out / "hazard_contours.xlsx")
    # 4. GeoJSON polygons
    feats = []
    for v, h in LEVELS:
        ring = [list(p) for p in square(CX, CY, h)]
        ring.append(ring[0])
        feats.append(dict(type="Feature", properties=dict(hazard_type="thermal_radiation", value=v, unit="kW/m2",
                                                          time_s=T), geometry=dict(type="Polygon", coordinates=[ring])))
    (out / "hazard_contours.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=feats), indent=1))
    # 5. ASCII DXF: layer names <type>_<value>_T<seconds>
    lines = ["0", "SECTION", "2", "ENTITIES"]
    for v, h in LEVELS:
        pts = square(CX, CY, h)
        lines += ["0", "LWPOLYLINE", "8", f"THERMAL_{v:g}_T{T}", "90", str(len(pts)), "70", "1"]
        for x, y in pts:
            lines += ["10", f"{x:g}", "20", f"{y:g}"]
    lines += ["0", "ENDSEC", "0", "EOF"]
    (out / "hazard_contours.dxf").write_text("\n".join(lines) + "\n")
    # 6. Other hazard types (toxic dose and overpressure), contour points
    with open(out / "hazard_other_types.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["hazard_type", "value", "unit", "time_s", "level", "contour_id", "part", "x", "y"])
        for t, h in ((60, 8.0), (180, 20.0)):
            for x, y in square(CX + 30, CY - 10, h):
                w.writerow(["toxic", 300, "ppm", t, "", f"H2S-300-{t}", "outer", x, y])
        for x, y in square(CX - 20, CY + 20, 15):
            w.writerow(["overpressure", 0.1, "bar", 0, "", "OP-0.1", "outer", x, y])


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/phase4/hazard-import-templates"))
