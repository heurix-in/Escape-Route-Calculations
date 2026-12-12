# EVAQ – Intelligent Escape Route & Evacuation Time Analysis System

EVAQ is a web-based engineering application for process-safety, HSE and fire-safety engineers. It reads plant layout
PDFs, builds a verified walkable escape-route network, and calculates escape route distances, individual travel
times, alternative routes, population clearance times, heatmaps and the impact of layout revisions. Every result is
traceable to the drawing revision, calibration, route geometry, segment calculations and engine version.

> All movement speeds, delays, criteria and heatmap bands are **editable engineering inputs**, not regulatory criteria.
> Results produced from unverified (proposed) geometry are always flagged **PROVISIONAL**.

## Quick start

```bash
./run.sh                      # builds the UI once, then serves http://127.0.0.1:8000
```

Then click **Load demo plant** on the dashboard. The demo creates a project with two calibrated revisions of a plot
plan (Rev A approved, Rev B with a new compressor skid, a closed road, a removed ladder and a relocated assembly point)
so every module can be explored immediately.

Development mode (hot reload):

```bash
cd backend && pip install -r requirements-dev.txt && uvicorn evaq.main:app --reload --port 8000
cd frontend && npm install && npm run dev        # http://localhost:5173 (proxies /api to :8000)
```

Docker: `docker build -t evaq . && docker run -p 8000:8000 -v evaq-data:/data evaq` (image includes Tesseract OCR).

Tests: `cd backend && python -m pytest` (27 tests: engine, congestion model, vision, ingestion, full API workflow).

## Windows desktop program (.exe)

EVAQ can run as an ordinary Windows program, with no Python, Node or Docker on the PC. The GitHub Actions
workflow **Windows .exe** (`.github/workflows/windows-exe.yml`) builds it on a Windows machine at GitHub and
uploads one artifact, `EVAQ-windows-<version>`, holding:

| File | What it is |
|---|---|
| `EVAQ-Setup-<version>.exe` | Installer: per-user (no administrator rights), Start menu shortcut, optional desktop icon, uninstaller in *Apps & features*. Publisher "Heurix". |
| `EVAQ-<version>-windows-x64.zip` | Same program as a folder: unzip anywhere, double-click `EVAQ.exe`. |
| `EVAQ-<version>-portable.exe` | Single file. Starts more slowly, because it unpacks itself to a temporary folder on every start. |
| `third-party-inventory.csv` | Licences of everything inside the build (for review before selling). |

**Getting the download:** on GitHub open the repository → **Actions** → **Windows .exe** → the latest green run →
**Artifacts** → `EVAQ-windows-<version>` (you must be signed in to GitHub). Pushing a tag such as `v1.0.0` also
attaches the files to that tag's GitHub Release. While the repository is public, releases and artifacts can be
downloaded by anyone, so tag only when that is what you want.

**Running it:** double-click `EVAQ.exe` (or the Start menu entry). EVAQ opens in its own window, titled
"EVAQ - Escape Route & Evacuation Time Analysis", with no browser and no console. Everything happens in that window:
uploads, the 3D view and its video recording, and the Word/PDF/Excel/CSV downloads, which ask where to save
(a *Save As* box, starting in your Downloads folder). Links to outside websites open in your normal browser.
Closing the window stops EVAQ. Starting it again while it runs brings the open window to the front. The window
remembers its size. EVAQ listens on this computer only (`127.0.0.1`, normally port 8000).

* The window uses the **Microsoft Edge WebView2 Runtime**, which Windows 10 and 11 normally already have. The installer
  installs it from Microsoft when it is missing (needs internet). If it is still missing, EVAQ says so and opens in the
  browser instead, as before.
* Projects are kept in `%LOCALAPPDATA%\EVAQ\data` (log: `%LOCALAPPDATA%\EVAQ\evaq.log`; window size in
  `%LOCALAPPDATA%\EVAQ\window.json`); uninstalling keeps them.
* Options: `EVAQ.exe --browser` (old behaviour: open in the default browser; or set `EVAQ_BROWSER=1`), `--port 8123`,
  `--data-dir D:\EVAQ-data`, `--no-browser` (server only, nothing opens; stop it from Task Manager), `--new-instance`,
  `--version`. The usual `EVAQ_*` environment variables (e.g. `EVAQ_AUTH=1`) still apply.
* **OCR** of scanned drawings needs [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) installed separately;
  EVAQ finds it on `PATH` or in `C:\Program Files\Tesseract-OCR`. Without it, scanned plans still load but their text is not read.
* **Server-side MP4/WebM export** of agent runs needs `ffmpeg.exe` on `PATH`; it is not bundled. Without it, use
  **Record WebM** in the 3D view.
* **SmartScreen:** the files are not code-signed, so on first run Windows may say "Windows protected your PC".
  Click **More info → Run anyway**. Signing needs a code-signing certificate (not set up).

Build it yourself on Windows (Python 3.12, Node 22):

```powershell
cd frontend; npm ci; npm run build; cd ..
pip install -r backend/requirements-dev.txt -r packaging/windows/requirements-desktop.txt "pyinstaller>=6.10"
pyinstaller --noconfirm --clean packaging/windows/evaq.spec       # -> dist\EVAQ\EVAQ.exe
python packaging/windows/smoke_test.py dist/EVAQ/EVAQ.exe          # starts it, runs the demo, builds reports, stops it
python packaging/windows/smoke_test.py dist/EVAQ/EVAQ.exe --window # opens the window, checks downloads/3D/links, closes it
iscc /DAppVersion=1.0.1 packaging\windows\evaq.iss                # installer (needs Inno Setup 6)
```

From source the same launcher is `cd backend && python -m evaq.desktop` (window on Windows with `pywebview` installed; elsewhere use `--browser`).

## Typical workflow

1. **Projects** – create a project (facility, client, engineer, project number).
2. **Drawing Manager** – upload a PDF (vector or scanned, with or without green escape arrows), pick the sheet of a
   multi-page set, and **calibrate**: confirm the detected scale statement / dimension annotations, enter `1:N`
   (optionally stated for another sheet size, e.g. `1:200 @ A1`), or pick two points of a known distance.
   Calculations are blocked until calibration is confirmed.
3. **Layout Interpreter** – detect green escape arrows (vector or HSV/raster pipeline), or generate a proposed walkable
   network for unmarked drawings; scan text for muster points, stairs, exits and area names. Preview first; applied
   geometry is added as *proposed* with confidence scores and review flags.
4. **Escape Route Editor** – accept / reject / move / reconnect / redraw segments, set segment type (walkway, stair,
   ladder, ramp, door passage…), width, rise, one-way direction, closures; mark obstacle, restricted and walkable zones;
   manage levels and elevations. Undo/redo, keyboard shortcuts (V, H, N, R, Z, L, D, M, Del, Ctrl+Z/Y/S).
5. **Personnel Locations / Safe Destinations** – place locations and muster points on the drawing or import locations
   from Excel/CSV; set personnel numbers, categories (speed profiles), assigned destinations, capacity, availability.
6. **Route Calculations** – run all locations; filter/sort/search the results table, click to highlight a route and see
   its segment-by-segment calculation, alternatives, destination comparison and single-route dependency. Close
   segments or destinations to simulate blockages.
7. **Evacuation Simulation** – population clearance with congestion (doors, stairs, merging streams, queues).
8. **Revision Comparison** – align two revisions, highlight new / removed / modified geometry, recalculate and explain
   every change in escape time; approve the revised layout.
9. **Heatmap Analysis** – escape time along the verified network, click anywhere on the network for a point query.
10. **Engineering Reports** – PDF report (21 sections + audit appendix), Excel workbook, CSV.

## Architecture

```
backend/evaq/
  models.py              domain model (pydantic): network, zones, locations, destinations, calibration, settings
  calibration.py         two-point, scale ratio (with sheet-size correction), scale-text and dimension detection
  pdf/ingest.py          PDF extraction (vectors, text, colours, annotations, rotation), rendering, OCR, scan preprocessing
  pdf/reader.py          PDF reader on pypdfium2 (PDFium, Apache-2.0 / BSD-3-Clause)
  pdf/writer.py          vector sheet writer on ReportLab (BSD) for the demo, DXF import and test plans
  vision/green_routes.py green escape-arrow detection: vector pipeline and HSV + skeleton + arrowhead raster pipeline
  vision/walkable.py     free-space extraction, medial-axis skeleton, visibility-graph shortcuts for unmarked drawings
  vision/graphbuild.py   skeleton tracing, gap bridging by geometric continuity, network assembly & simplification
  engine/network.py      directed weighted graph (NetworkX), verification rules, access legs, level rules
  engine/timing.py       segment movement-time model (walk / vertical / delays)
  engine/routing.py      Dijkstra routing, alternatives, max-flow single-route dependency, heatmap, point queries
  engine/congestion.py   mesoscopic hydraulic flow simulation (speed–density, specific flow, FIFO queues)
  revision/compare.py    ORB+RANSAC registration, visual diff, network diff, before/after with reasons
  reports/               ReportLab PDF report, openpyxl workbook, CSV; overlay rendering
  storage.py             file-based project store (JSON + PDFs) with audit log
  main.py                FastAPI REST API (+ serves the built frontend)
frontend/src/            React 18 + TypeScript + Tailwind; PDF.js drawing background with Konva overlay layers,
                         Zustand state (undo/redo), Recharts analytics
```

### Coordinate system and calibration

All geometry is stored in *page units* (PDF points of the displayed, rotation-applied page, origin top-left) – the same
space PDF.js renders at scale 1. Real-world distances come only from a **confirmed** calibration (metres per page
unit). A scale statement is converted using the PDF's real page size; if the statement refers to another sheet size
(`1:100 @ A1` printed on A3) the ratio is corrected.

### Calculation engine

* Graph: nodes = junctions, doors, stair/ladder landings, access points, starting locations, destinations; edges =
  verified segments with physical length, type, width, rise, direction and closures. Only **confirmed** segments are
  used unless *proposed* geometry is explicitly allowed (results then flagged provisional). Segments joining two levels
  must be stairs, ladders or ramps – floors are never connected implicitly.
* Starting locations / destinations connect via a straight access leg on the same level (≤ snap tolerance) that may
  not cross obstacle or restricted zones; a location inside an obstacle is reported as an invalid start.
* Per segment: `time = distance / speed`; stairs use the distance along the pitch `√(plan² + rise²)` with ascent /
  descent speeds; ladders use vertical speed. Components reported separately: **A** horizontal walking time,
  **B** vertical movement time, **C** additional delays (door opening per door, access restrictions, optional
  pre-movement allowances – only when enabled), **total** = A + B + C.
* Objective: minimum time or minimum distance (configurable). Destination: nearest valid or user-assigned.
  Mobility-impaired / assisted categories avoid ladders and inaccessible destinations.
* Alternatives: penalty method (routes that avoid the primary route where possible) with overlap ratio; per-destination
  comparison. **Single-route dependency** = unit-capacity max-flow ≤ 1 to the set of available destinations, with the
  critical segment(s) from the minimum cut.
* Heatmap: multi-source Dijkstra from destinations on the reversed graph, interpolated along segments – values exist
  only on the network.

### Congestion model

Each person follows the free-flow route of their location. Effective width `We = width − 2 × boundary layer`;
speed `S = k(1 − 0.266 D)` for densities above 0.54 p/m²; flow capacity `Fs,max × We` at every segment entry and door;
FIFO queues; streams merge on shared segments; staggered start supported. Outputs: free-flow vs congested time per
location, total clearance time, evacuation curve, bottleneck ranking, destination capacity checks.

### Revision comparison

Sheets are registered (identity when coincident, otherwise ORB features + RANSAC homography). Ink differences are
classified new (blue) / removed (red) / modified (orange) / unchanged (grey) – colours configurable. Networks are
compared by ID (revisions cloned from a previous one keep IDs) and by geometry. For each location the engine reports
previous / revised distance and time, delta, % change and reasons (removed or blocked segment, removed staircase or
ladder, new obstacle or restricted zone intersecting the previous route, destination change or relocation, loss of
connectivity, new route segments, single-route dependency introduced, route extension).

## REST API (selection)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/demo` | create the demo project |
| GET/POST | `/api/projects` | list / create projects |
| PUT | `/api/projects/{pid}/settings` | speed profiles, delays, criteria, bands, congestion parameters |
| POST | `/api/projects/{pid}/drawings` | upload PDF (`revision_label`, `clone_from`, `align`) |
| POST | `…/drawings/{did}/calibration` | `two_point`, `scale_ratio`, `candidate`, `confirm_suggested`, `reset` |
| POST | `…/drawings/{did}/interpret/green-routes` | arrow detection (`apply` adds as proposed) |
| POST | `…/drawings/{did}/interpret/walkable` | proposed walkable network for unmarked drawings |
| POST | `…/drawings/{did}/interpret/features` | text / symbol candidates |
| GET/PUT | `…/drawings/{did}/model` | editable network model (optimistic version check) |
| POST | `…/drawings/{did}/locations/import` | Excel / CSV import |
| POST | `…/drawings/{did}/calculate` | routes (closures, unavailable destinations, scenario settings) |
| POST | `…/drawings/{did}/heatmap`, `…/route-from-point`, `…/simulate` | heatmap, point query, congestion |
| POST | `/api/projects/{pid}/compare`, `…/drawings/{did}/approve` | revision comparison, approval + recalculation |
| GET | `/api/projects/{pid}/reports/{pdf,xlsx,csv}` | exports |

Interactive API docs: `http://127.0.0.1:8000/docs`.

## Limitations and next steps

* Automatic interpretation is heuristic (colour, geometry, text). It proposes geometry with confidence scores; engineers
  must verify before final results. OCR for scanned sheets requires Tesseract on the server (included in the Docker
  image).
* Multi-user sign-in, roles, audit log and a database store are available but off by default; see
  `docs/phase5/multi-user.md`. A job queue for long-running vision tasks is not included.
* Two crowd models run on the same network: the mesoscopic hydraulic model and an agent-based network model (individual
  speeds, categories, lanes, spatial queues, counter-flow, rerouting, Monte Carlo); see `docs/phase5/agent-simulation.md`.
  The agent model moves people along drawn walkways only, not freely across open areas.
* A 3D plant view plays back an agent-based run with a hazard scenario's zones as they spread, and exports MP4 or WebM
  (on the server with ffmpeg, or recorded in the browser); see `docs/phase5/3d-view.md`. Display heights are illustrative.
