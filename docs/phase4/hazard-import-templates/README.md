# Hazard import templates (synthetic data)

All files describe the same made-up jet fire so they can be compared: thermal radiation contours
5 / 12.5 / 37.5 kW/m2 as squares centred on E 1045, N 2000 (metres, y up), half-sides 10 / 5 / 2 m,
reached 75 s after the release. They are not results from any consequence tool.

| File | Format | Notes |
|---|---|---|
| hazard_contours.csv | CSV contour points | `hazard_type, value, unit, time_s, level, contour_id, part, x, y` – one row per outline vertex; rows with the same `contour_id` form one outline; `part = hole` adds a hole to the previous outline |
| hazard_contours.xlsx | Excel, same columns | first sheet, or the sheet named in the import options |
| hazard_grid.csv | CSV grid | `hazard_type, unit, time_s, level, x, y, value` – one row per cell centre on a regular grid; empty value = no data |
| hazard_contours.geojson | GeoJSON | Polygon / MultiPolygon features, properties `hazard_type, value, unit, time_s, level` |
| hazard_contours.dxf | ASCII DXF | closed LWPOLYLINE / POLYLINE; layer name `<TYPE>_<value>[_T<seconds>]` (e.g. `THERMAL_12.5_T75`, `TOX_300_T60`, `OP_0.1`) or a layer map given at import |
| hazard_other_types.csv | CSV contour points | toxic outlines at 60 s and 180 s and an overpressure outline |

Hazard types: `thermal_radiation` (kW/m2, W/m2), `toxic` (ppm, mg/m3), `flammable` (LFL_fraction, %LFL),
`overpressure` (bar, mbar, kPa, psi), `smoke_visibility` (m, lower is worse). Short names such as
`thermal`, `tox`, `op`, `lfl`, `smoke` are accepted.

Placing the data on the drawing: in the scenario's coordinate mapping choose "metres (site)", enter a
reference point in the file's coordinates and where that point is on the drawing, the rotation
(degrees anticlockwise as seen on the drawing) and whether the file's y axis points up. With
E 1000 / N 2000 placed at drawing point (0, 0) on a 1 m-per-unit drawing, these templates land on the
hand-worked test corridor used in `backend/tests/phase4_cases.py`. The two-point endpoint
(`.../scenarios/{id}/mapping/two-point`) works the mapping out from two points known in both.

Regenerate with `python tools/phase4/make_hazard_templates.py docs/phase4/hazard-import-templates`.
