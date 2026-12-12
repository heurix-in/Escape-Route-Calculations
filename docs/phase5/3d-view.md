# 3D plant view and playback (Phase 5)

The **3D Plant View** page (`/view3d`) draws the plant in 3D and plays back an agent-based simulation run in it.
It uses the results already stored with the run; nothing is recalculated.

## What it shows

* **Plant**: every segment as a strip of its entered width (1 m where no width is entered), at its level's elevation.
  Stairs, ramps and ladders slope from one level to the other along their drawn line (an entered rise is used when
  given). Obstacles, buildings and walls are drawn as solids; restricted areas as flat red areas. Muster points are
  green discs (grey when unavailable), personnel locations blue cones.
* **People**: the positions the agent-based run recorded (one frame every 0.5 s by default), interpolated between
  frames, coloured by person category. People waiting in a queue turn red.
* **Hazard zones** (optional): pick a hazard scenario. The areas where the scenario reaches the impairment limits
  entered for it appear from their own time, so a time-dependent scenario spreads during playback. A zone given
  for one level sits on that level; a zone with no level spans all levels.
* **Counters**: evacuated, on the move, waiting, agent and hydraulic clearance, hazard zones shown, and people on
  the move by category.
* **Controls**: play, pause, time slider and speed (1x to 50x); drag to turn, scroll to zoom, right-drag to pan.

The view is drawn from the run's own model snapshot, so it matches the run even after the model has changed.
Without a run, the page shows the current model without people.

## Video export

| Way | Where it runs | Formats | Needs |
|---|---|---|---|
| **MP4 (server)** / **WebM (server)** | On the server, headless (no browser or graphics card) | H.264 MP4, VP9 WebM | the `ffmpeg` program on the server (in the Docker image) |
| **Record video (browser)** | In the user's browser, records the 3D view as shown, from the start to the end of the playback | WebM (MP4 where the browser can record it) | a browser that supports MediaRecorder |

The server video uses a fixed bird's-eye view from the south-east and keeps the video near 40 s by default
(playback speed chosen in the page is used when given; at most 3000 pictures). It shows the time, counters and the
hydraulic clearance in a title bar, and the note that heights are illustrative. Each export is written to the
project's audit log. Without ffmpeg the server answers that it is not installed and the browser recording is still
available.

API: `GET /api/projects/{pid}/drawings/{did}/scene3d`, `GET /api/projects/{pid}/runs/{rid}/scene3d`,
`GET /api/projects/{pid}/runs/{rid}/video?format=mp4|webm&speed=&scenario_id=&fps=&width=&height=`
(all take `scenario_id` for the hazard overlay).

## Coordinates

Plant frame in metres: east = drawing x to the right, north = drawing y upwards on the page, up = elevation.
A drawing point (x, y) maps to e = (x − x0) · m/unit and n = (y0 − y) · m/unit, where x0 is the left-most and y0
the lowest point of the drawn model. The agent run now records each person's elevation with their position, so
people are shown part-way up a stair.

## Limits

* Heights of obstacles (3 m), buildings (4 m), walls (3 m) and hazard zones (2.5 m) are for display only. The
  calculation does not use them.
* The hazard overlay is shown over the agent-based run; the agent model does not route around hazard zones.
  Hazard Scenarios does that for the hydraulic model.
* The hydraulic model has no individual people, so it appears only as its clearance time in the counters.
* No 3D models of equipment; buildings are outlines lifted to a fixed height.
* The 3D page was built and type-checked here; its look in a browser was not seen here (no browser in the build
  environment). The server video was rendered and checked frame by frame.

## Tests

`backend/tests/test_phase5_view3d.py` (16 tests): metres and north-up conversion, level elevations, stairs sloping
along their drawn line and with an entered rise, missing nodes reported, elevations recorded in the agent frames
(only downwards on a stair, seen part-way, results unchanged), interpolation between frames, hazard zones from their
own time and across levels, video timing, MP4 and WebM rendered and checked with ffprobe (codec, size, duration),
the API (scene of the drawing and of a run, scenario overlay, video download and audit line, bad format, no
ffmpeg → 501, hydraulic run refused).

Nothing here is a validation or compliance claim.
