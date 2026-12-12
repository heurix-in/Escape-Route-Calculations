"""Phase 5 – 3D plant view, playback positions, hazard overlay and headless video export."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from evaq.engine import video  # noqa: E402
from evaq.engine.agents import simulate_agents  # noqa: E402
from evaq.engine.scene3d import active_hazards, build_scene, positions_at  # noqa: E402
from evaq.models import (Calibration, CoordinateMapping, Destination, DrawingModel, Edge, HazardFootprint,  # noqa: E402
                         HazardScenario, ImpairmentLimit, Level, Location, Node, Settings, Zone)

MPU = 0.1   # 10 page units = 1 m
CAL = Calibration(status="confirmed", metres_per_unit=MPU, method="two_point", confidence="high")
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def two_level_plant(rise_override=None):
    """Platform L1 at 4.5 m: start at P, 10 m of platform to S, a stair S→T bending at (300, 100) down to
    grade, then a walkway T→M to the muster point. Page units, y down; an obstacle beside the walkway."""
    return DrawingModel(
        levels=[Level(id="L0", name="Grade", elevation_m=0.0), Level(id="L1", name="Platform", elevation_m=4.5)],
        nodes=[Node(id="P", x=100, y=100, level="L1", status="confirmed"),
               Node(id="S", x=200, y=100, level="L1", status="confirmed", type="stair_landing"),
               Node(id="T", x=300, y=200, level="L0", status="confirmed", type="stair_landing"),
               Node(id="M", x=900, y=200, level="L0", status="confirmed")],
        edges=[Edge(id="PS", a="P", b="S", kind="platform", width_m=1.5, status="confirmed"),
               Edge(id="ST", a="S", b="T", kind="stair", points=[[300, 100]], width_m=1.2, status="confirmed",
                    rise_m=rise_override),
               Edge(id="TM", a="T", b="M", width_m=2.0, status="confirmed")],
        zones=[Zone(id="OB", kind="obstacle", points=[[400, 250], [500, 250], [500, 300], [400, 300]],
                    status="confirmed")],
        locations=[Location(id="L", name="Platform", x=100, y=100, level="L1", personnel=8)],
        destinations=[Destination(id="MP", name="Muster", x=900, y=200)])


# ---------------------------------------------------------------------------
# scene geometry
# ---------------------------------------------------------------------------
def test_scene_in_metres_north_up_with_level_elevations():
    sc = build_scene(two_level_plant(), MPU)
    fr = sc["frame"]
    assert fr["x0"] == 100 and fr["y0"] == 300 and fr["metres_per_unit"] == MPU
    tm = next(e for e in sc["edges"] if e["id"] == "TM")
    (e1, n1, z1), (e2, n2, z2) = tm["points"]
    assert (e1, n1, z1) == (20.0, 10.0, 0.0)              # (300-100)*0.1, (300-200)*0.1
    assert math.hypot(e2 - e1, n2 - n1) == pytest.approx(60.0)   # 600 page units = 60 m
    assert tm["width_m"] == 2.0
    st = next(e for e in sc["edges"] if e["id"] == "ST")
    zs = [p[2] for p in st["points"]]
    assert zs == pytest.approx([4.5, 2.25, 0.0])         # equal legs: halfway down at the bend
    assert st["points"][0][1] > st["points"][-1][1]       # page y down = north lower on the page
    ob = sc["zones"][0]
    assert ob["kind"] == "obstacle" and ob["height_m"] == 3.0 and ob["z"] == 0.0 and ob["closed"]
    loc = sc["locations"][0]
    assert loc["position"] == [0.0, 20.0, 4.5]
    assert sc["destinations"][0]["position"] == [80.0, 10.0, 0.0]
    assert sc["bounds"]["min"][2] == 0.0 and sc["bounds"]["max"][2] >= 4.5
    assert "display only" in sc["display_heights"]["note"]


def test_scene_uses_entered_rise():
    st = next(e for e in build_scene(two_level_plant(rise_override=-3.0), MPU)["edges"] if e["id"] == "ST")
    assert [p[2] for p in st["points"]] == pytest.approx([4.5, 3.0, 1.5])


def test_scene_reports_missing_nodes():
    m = two_level_plant()
    m.edges.append(Edge(id="BAD", a="T", b="X"))
    sc = build_scene(m, MPU)
    assert any("BAD" in w for w in sc["warnings"]) and all(e["id"] != "BAD" for e in sc["edges"])


# ---------------------------------------------------------------------------
# elevations recorded with the people
# ---------------------------------------------------------------------------
def test_agent_frames_carry_elevation_down_the_stair():
    st = Settings()
    st.agents.frame_dt_s = 0.5
    r = simulate_agents(two_level_plant(), CAL, st, deterministic=True)
    assert r["complete"]
    track: dict = {}
    for f in r["frames"]:
        for p in f["agents"]:
            assert len(p) == 7
            track.setdefault(p[0], []).append(p[6])
    for zs in track.values():
        assert zs[0] == pytest.approx(4.5, abs=0.3)
        assert all(b <= a + 1e-6 for a, b in zip(zs, zs[1:]))          # only goes down
        assert min(zs) == pytest.approx(0.0, abs=1e-6)
        assert any(0.5 < z < 4.0 for z in zs)                          # seen on the stair


def test_elevation_does_not_change_results():
    """The elevation is for playback only: the evacuation result is the same with and without frames."""
    a = simulate_agents(two_level_plant(), CAL, Settings(), deterministic=True)
    b = simulate_agents(two_level_plant(), CAL, Settings(), deterministic=True, record_frames=False)
    assert a["clearance_time_s"] == b["clearance_time_s"]


def test_positions_interpolate_between_frames():
    rec = {"frames": [
        {"t": 0.0, "agents": [[1, 0.0, 0.0, "L1", 0, 0.0, 4.0], [2, 10.0, 0.0, "L0", 1, None, 0.0]], "evacuated": 0},
        {"t": 2.0, "agents": [[1, 20.0, 0.0, "L0", 0, 1.0, 0.0], [2, 30.0, 0.0, "L0", 0, None, 0.0]], "evacuated": 0}]}
    frame = {"x0": 0.0, "y0": 0.0, "metres_per_unit": 0.5}
    p = {q[0]: q for q in positions_at(rec, 1.0, frame)}
    assert p[1][1:4] == pytest.approx([5.0, 0.0, 2.0])      # halfway along and halfway down
    assert p[2][1] == pytest.approx(10.0) and p[2][4] is True
    assert positions_at(rec, 5.0, frame)[0][1] == pytest.approx(10.0)   # after the end: last frame
    old = {"frames": [{"t": 0.0, "agents": [[1, 0.0, 0.0, "L1", 0, None]], "evacuated": 0}]}
    assert positions_at(old, 0.0, frame, {"L1": 4.5})[0][3] == 4.5   # older runs: level elevation


# ---------------------------------------------------------------------------
# hazard overlay
# ---------------------------------------------------------------------------
def sq(cx, cy, h):
    return [[cx - h, cy - h], [cx + h, cy - h], [cx + h, cy + h], [cx - h, cy + h]]


def jet_fire(level=None):
    fps = [HazardFootprint(id="early", hazard_type="thermal_radiation", value=12.5, unit="kW/m2", time_s=30,
                           points=sq(600, 200, 40), level=level),
           HazardFootprint(id="late", hazard_type="thermal_radiation", value=12.5, unit="kW/m2", time_s=80,
                           points=sq(600, 200, 90), level=level)]
    return HazardScenario(id="jf", name="Jet fire", footprints=fps, mapping=CoordinateMapping(units="page"),
                          limits=[ImpairmentLimit(hazard_type="thermal_radiation", value=12.5, unit="kW/m2")])


def test_hazard_zones_appear_from_their_own_time():
    sc = build_scene(two_level_plant(), MPU, jet_fire("L0"))
    hz = sc["hazards"]
    assert hz["times_s"] == [30.0, 80.0] and len(hz["regions"]) == 2
    assert active_hazards(hz, 10) == []
    assert len(active_hazards(hz, 50)) == 1 and len(active_hazards(hz, 90)) == 2
    r0 = hz["regions"][0]
    assert r0["z"] == 0.0 and r0["top"] == pytest.approx(2.5) and r0["color"] == "#F97316"
    es = [p[0] for p in r0["outline"]]
    assert min(es) == pytest.approx(46.0) and max(es) == pytest.approx(54.0)   # (560..640 - 100) * 0.1


def test_hazard_without_level_spans_all_levels():
    r0 = build_scene(two_level_plant(), MPU, jet_fire(None))["hazards"]["regions"][0]
    assert r0["level"] is None and r0["z"] == 0.0 and r0["top"] == pytest.approx(4.5 + 2.5)


# ---------------------------------------------------------------------------
# headless video
# ---------------------------------------------------------------------------
def test_video_timing():
    speed, n = video.plan_timing(400.0, None, 20)
    assert speed == 10 and n == 20 * 40 + 20
    speed, n = video.plan_timing(30.0, None, 20)
    assert speed == 1 and n == 620
    speed, n = video.plan_timing(5000.0, 1.0, 30)
    assert n == video.MAX_FRAMES and speed > 1.0


def _probe(data: bytes, suffix: str) -> dict:
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(data)
        f.flush()
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height:format=duration",
                              "-of", "json", f.name], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
@pytest.mark.parametrize("fmt,codec", [("mp4", "h264"), ("webm", "vp9")])
def test_render_video_headless(fmt, codec):
    st = Settings()
    rec = simulate_agents(two_level_plant(), CAL, st, deterministic=True)
    scene = build_scene(two_level_plant(), MPU, jet_fire("L0"))
    data = video.render_video(scene, rec, fmt, speed=2.0, fps=10, width=640, height=360)
    info = _probe(data, "." + fmt)
    s = info["streams"][0]
    assert s["codec_name"] == codec and s["width"] == 640 and s["height"] == 360
    _, n = video.plan_timing(rec["frames"][-1]["t"], 2.0, 10)
    assert float(info["format"]["duration"]) == pytest.approx(n / 10, abs=0.15)


def test_render_video_without_ffmpeg(monkeypatch):
    monkeypatch.setattr(video, "ffmpeg_path", lambda: None)
    rec = simulate_agents(two_level_plant(), CAL, Settings(), deterministic=True)
    with pytest.raises(video.VideoUnavailable, match="ffmpeg"):
        video.render_video(build_scene(two_level_plant(), MPU), rec)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import importlib
    import os

    os.environ["EVAQ_DATA_DIR"] = str(tmp_path_factory.mktemp("data"))
    import evaq.main as main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    return TestClient(main.app)


@pytest.fixture(scope="module")
def demo_run(client):
    d = client.post("/api/demo").json()
    pid, did = d["project"]["id"], d["drawings"]["A"]
    rec = client.post(f"/api/projects/{pid}/drawings/{did}/agent-simulate", json={}).json()
    return pid, did, rec


def test_api_scene_of_drawing_and_of_run(client, demo_run):
    pid, did, rec = demo_run
    cur = client.get(f"/api/projects/{pid}/drawings/{did}/scene3d")
    assert cur.status_code == 200, cur.text
    run = client.get(f"/api/projects/{pid}/runs/{rec['id']}/scene3d").json()
    assert run["run_id"] == rec["id"] and len(run["edges"]) == len(cur.json()["edges"])
    assert run["frame"] == cur.json()["frame"] and isinstance(run["video_export_available"], bool)
    hyd = client.post(f"/api/projects/{pid}/drawings/{did}/calculate", json={"label": "x"}).json()
    assert client.get(f"/api/projects/{pid}/runs/{hyd['id']}/scene3d").status_code == 400


def test_api_scene_with_scenario(client, demo_run):
    pid, did, rec = demo_run
    import evaq.main as main

    sid = client.post(f"/api/projects/{pid}/drawings/{did}/scenarios", json={"name": "Jet fire"}).json()["id"]
    sc = jet_fire("L0").model_copy(update={"id": sid})   # footprints normally come from an imported file
    main.store.save_scenario(pid, did, sc)
    hz = client.get(f"/api/projects/{pid}/runs/{rec['id']}/scene3d", params={"scenario_id": sid}).json()["hazards"]
    assert hz["scenario_id"] == sid and len(hz["regions"]) == 2


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_api_video_export(client, demo_run):
    pid, _did, rec = demo_run
    r = client.get(f"/api/projects/{pid}/runs/{rec['id']}/video",
                   params={"format": "webm", "speed": 10, "fps": 10, "width": 480, "height": 270})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "video/webm" and "attachment" in r.headers["content-disposition"]
    assert _probe(r.content, ".webm")["streams"][0]["codec_name"] == "vp9"
    assert client.get(f"/api/projects/{pid}/runs/{rec['id']}/video", params={"format": "gif"}).status_code == 400
    audit = client.get(f"/api/projects/{pid}/audit").json()
    assert any(a.get("action") == "agent_simulation.video" for a in audit)


def test_api_video_without_ffmpeg(client, demo_run, monkeypatch):
    pid, _did, rec = demo_run
    monkeypatch.setattr(video, "ffmpeg_path", lambda: None)
    r = client.get(f"/api/projects/{pid}/runs/{rec['id']}/video")
    assert r.status_code == 501 and "ffmpeg" in r.json()["detail"]
