import pytest

from evaq.engine.congestion import simulate
from evaq.models import Calibration, Destination, DrawingModel, Edge, Location, Node, Settings


def cal():
    return Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")


def corridor_model(n_people=100, door_width=1.2):
    return DrawingModel(
        nodes=[Node(id="A", x=0, y=0, status="confirmed"),
               Node(id="D", x=20, y=0, status="confirmed", type="door", width_m=door_width),
               Node(id="B", x=60, y=0, status="confirmed")],
        edges=[Edge(id="AD", a="A", b="D", status="confirmed", width_m=3.0),
               Edge(id="DB", a="D", b="B", status="confirmed", width_m=3.0)],
        locations=[Location(id="L", name="Workshop", x=0, y=0, personnel=n_people)],
        destinations=[Destination(id="M", name="Muster", x=60, y=0)],
    )


def test_single_person_matches_free_flow():
    s = Settings()
    r = simulate(corridor_model(1), cal(), s)
    assert r["clearance_time_s"] == pytest.approx(60 / 1.2, abs=1.0)


def test_door_bottleneck_governs_clearance():
    s = Settings()
    r = simulate(corridor_model(100, door_width=1.2), cal(), s)
    door_flow = s.congestion.max_specific_flow_door * (1.2 - 2 * s.congestion.boundary_layer_door_m)
    assert r["evacuated"] == 100
    # clearance ≥ queue discharge through the door
    assert r["clearance_time_s"] >= 100 / door_flow
    assert r["clearance_time_s"] > r["free_flow_max_s"]
    assert any(b["queue_formed"] for b in r["bottlenecks"])
    loc = r["locations"][0]
    assert loc["congested_max_s"] > loc["free_flow_total_s"]


def test_wider_door_reduces_clearance():
    s = Settings()
    narrow = simulate(corridor_model(100, 0.9), cal(), s)["clearance_time_s"]
    wide = simulate(corridor_model(100, 2.0), cal(), s)["clearance_time_s"]
    assert wide < narrow
