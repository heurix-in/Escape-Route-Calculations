# EVAQ Phase 1 – Technical change log

Base: commit `45ea4b6`. Branch: `evaq-phase1-calculation-integrity-sbk4iv` on GitHub (new branch; the
original branch `ccr-22425289-k8q625` is unchanged).
Engine version `1.0.0` → `1.1.0` (items 1–10) → `1.1.1` (muster point connection check). The architecture is unchanged: same FastAPI
backend modules, same JSON file storage, same React pages. No new screens or
visual features; the frontend only shows the new status values.

## Data model (`backend/evaq/models.py`)

- `Edge.allow_zone_crossing` (default false): the engineer confirms that a
  segment really may cross an obstacle / restricted zone (e.g. a bridge).
- `Location.attach_edge`, `Destination.attach_edge` (optional): the engineer
  confirms which segment a point connects to; the snap check is then skipped.
- `Settings`: `connection_check` (on), `connection_shortcut_tolerance_m` (10 m),
  `connection_shortcut_ratio` (0.25), `zone_crossing_tolerance_m` (0.05 m).
- All new fields have defaults, so existing project files load unchanged.

## Route network (`backend/evaq/engine/network.py`) – items 1, 2

- **Zone check**: every eligible segment is intersected with each obstacle and
  restricted zone on its level (zone shrunk by 0.01 m so touching does not
  count). More than `zone_crossing_tolerance_m` inside → segment excluded with
  the reason and a network warning, unless `allow_zone_crossing` is set.
- **Gap diagnostics**: segment ends with only one connection that stop within
  the snap tolerance of another segment they do not join are reported as
  "Possible drawing gap…" (up to 20 warnings), plus the number of separate
  network parts. Ends within 0.5 m of a start point or muster point are not
  reported (those are normal dead ends).
- **Attachment alternatives**: when a start point or a destination snaps to a
  segment, the other segments within the snap tolerance are kept as alternative
  connections (separate access legs) so routing can compare them. For a
  destination each alternative ends in its own dead-end node
  (`destination_alt:<id>#k`) that is never a routing target. A destination
  drawn on a segment (access leg ≤ 0.05 m, `ON_SEGMENT_M`) is taken as joined
  there and gets no alternatives. `attach_edge` forces one segment.

## Routing (`backend/evaq/engine/routing.py`) – items 1, 6, 7, 10

- **Connection check**: after routing, the route via the chosen (nearest)
  connection is compared with the best route via each alternative. If the
  chosen route is shorter by more than max(10 m, 25 %), the result gets the
  `connection_check_required` and `provisional` flags and a warning naming
  both distances. The opposite case (nearest connection longer) is recorded
  only, since it errs on the safe side. Results carry `connection_check`.
- **Muster point connection check** (1.1.1): the same comparison for the
  destination of the chosen route. For each other segment within the snap
  tolerance of the muster point, the route from the same start point to the
  muster point connected via that segment is computed; if the chosen route is
  shorter by more than max(10 m, 25 %), the result gets
  `connection_check_required` and `provisional` and a warning naming the muster
  point and both distances. Recorded in `connection_check.destination`
  (status `confirmed`, `on_segment`, `single_candidate`, `checked` or
  `review_required`). Because the result is flagged provisional, the
  simulation, heatmap and reports show PROVISIONAL as for start points.
- Summary adds `connection_check_required`; the run carries network
  `diagnostics`.
- **Accessibility**: one helper `destination_allowed()` is used by both routing
  and the heatmap, so a destination that is not accessible for a category or
  profile override is excluded in both.
- **Heatmap** returns `provisional`, `provisional_segments`, the destinations
  used and excluded, `model_hash` and warnings (PROVISIONAL first).
- **Destination loads**: the calculation returns persons assigned to each
  muster point against its capacity, with warnings when over capacity.
- Assumption lines for the new checks are added to every run.

## Simulation (`backend/evaq/engine/congestion.py`) – items 3, 4, 5, 6, 10

The movement loop was rewritten; the hydraulic inputs (speeds, speed–density
relation, specific flows, boundary layers, door widths) are unchanged.

- Each person has an exact clock. Within a step, persons are processed in time
  order; time left over at the end of a segment is carried into the next one,
  so walking time no longer rounds up at every segment end (item 3).
- Segments that continue each other through plain pass-through points (same
  kind and width) are treated as one link, so drawing a walkway in more pieces
  no longer adds queues or density effects (item 3).
- Flow capacity is applied once, where a person enters a link or passes a door:
  entry time = max(ready time, previous entry + 1 / capacity). This makes door
  discharge exact and independent of the time step (item 4).
- Density for the speed–density relation is taken per link at the start of
  each step, excluding the person themself.
- **Head count**: population includes persons with no route (stranded) and
  persons not finished within the time limit. If anyone is not evacuated, the
  status is "INCOMPLETE EVACUATION – X of Y evacuated" and the total clearance
  time is withheld; `evacuated_clearance_time_s` gives the time for those who
  did evacuate (item 5).
- **PROVISIONAL**: a simulation that uses any provisional route is marked
  `provisional`, its status starts "PROVISIONAL ·", and a warning lists the
  locations (item 6).
- **Timeline** is built from exact arrival times and ends at the last arrival
  with the full count (item 10).
- Bottlenecks are reported per link and door with persons and capacity;
  destinations report persons, capacity, remaining capacity, utilisation,
  when capacity was reached and the last arrival (item 10).
- An unused helper (`_prev_door`) left from the old loop was removed.

## Storage and API (`backend/evaq/storage.py`, `backend/evaq/main.py`) – item 8

- Runs are write-once: `save_run` refuses an existing id. Each run stores a
  `content_hash` (SHA-256 of its canonical JSON) and `verify_run()` checks it.
- Calculation and simulation runs store `model_snapshot` (the model they were
  computed from), `model_hash`, calibration and settings. Simulation summaries
  include population, evacuated, stranded, complete, provisional, status and
  both clearance times.
- **Reports** (PDF, XLSX, CSV) are built from the run's own snapshot:
  - a run id alone selects the run's own drawing;
  - 409 when the run belongs to another drawing or revision, when a
    simulation belongs to another drawing or another model version, when a
    comparison does not involve the drawing, or when a stored record fails its
    hash check;
  - without a run id, a stale latest run (model changed since) is re-run first;
  - an automatically picked simulation that does not match the model is left
    out with a note;
  - file names include revision and run id:
    `EVAQ_<project>_Rev<rev>_<run id>.pdf/.xlsx`, `EVAQ_results_Rev<rev>_<run id>.csv`.

## Reports (`backend/evaq/reports/pdf_report.py`, `tables.py`) – items 5, 6, 8, 10

- PDF: page footer shows revision, run id and PROVISIONAL when applicable;
  cover rows for connections needing confirmation and simulation status;
  PROVISIONAL and INCOMPLETE banners; muster capacity table; audit appendix
  with run hash, model used and simulation id / hash.
- XLSX: Summary starts with a Status row; revision and run hash; simulation
  status rows; Congestion sheet gains Evacuated / Stranded / Status; new
  "Muster Capacity" sheet; simulation warnings in Assumptions.
- CSV: first line names drawing revision, run id and model hash, and
  PROVISIONAL with the count when applicable.

## Frontend (minimal wiring, no new visuals)

- `pages/Simulation.tsx`: existing badge row shows Provisional / Incomplete;
  population hint shows evacuated and without route; clearance shows
  "Incomplete" with the last evacuated time.
- `pages/HeatmapPage.tsx`: Provisional badge.
- `components/ui.tsx`: status badge for "Check connection".
- `lib/types.ts`: new optional heatmap fields.
- `npx tsc --noEmit` and `npm run build` pass.

## Tests

- New `backend/tests/test_phase1_regression.py`: 43 test cases with expected
  values and derivations in the docstrings (see VERIFICATION-MATRIX.md),
  including 4 for the muster point connection check (1.1.1).
- Original 27 tests unchanged and passing; 70 in total.
- `docs/phase1/phase1_cases.py` reproduces the before/after numbers against any
  backend folder.
