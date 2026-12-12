"""Open item 3: queue space and spill-back (hand-worked case).

Plan (1 page unit = 1 m), walking speed 1.2 m/s (normal profile), speed-density
switched off so the arithmetic is exact, max specific flow 1.0 p/s/m on
walkways, boundary layer 0.2 m per side, jam density set to 2.0 p/m2:

    S(0,0) --A 10 m, w 3.0--> J1(10,0) --B 2 m, w 1.4--> J2(12,0) --C1 8 m, w 0.9--> M1(20,0)
                                                          |
                                                          +--C3 10 m, w 3.0--> M2(12,10)

    A:  We 2.6 m, flow capacity 2.6 p/s
    B:  We 1.0 m, flow capacity 1.0 p/s, storage floor(2 x 1.0 x 2.0) = 4 persons
    C1: We 0.5 m, flow capacity 0.5 p/s (the bottleneck for stream 1)

Stream 1: 8 persons at S, start 0 s, assigned to M1.
Stream 2: 1 person at S, start 7 s, assigned to M2 (never uses C1).

Stream 1 by hand: entries to A every 1/2.6 s, end of A at 8.333 + k x 0.385 s;
B entries every 1.0 s from 8.333 s (8.333, 9.333 … 15.333); end of B 1.667 s
later; C1 entries every 2.0 s from 10.0 s (10, 12 … 24); last arrival
24.0 + 8/1.2 = 30.667 s. Stream 1 queues at the end of B.

Without queue space, stream 2 reaches the end of A at 7 + 8.333 = 15.333 s,
takes the next B slot after the 8th person of stream 1: 16.333 s, end of B
18.0 s, then C3: arrival 18.0 + 8.333 = 26.333 s.

With queue space: occupants of B (entry -> leave B into C1):
  k0 8.333->10, k1 9.333->12, k2 10.333->14, k3 11.333->16, k4 12.333->18,
  k5 13.333->20, k6 14.333->22. At 15.333 s B holds k3..k6 = 4 = full, so k7
  enters when k3 leaves at 16.0 s (B full again: k4..k7). Stream 2 behind it
  enters B when k4 leaves at 18.0 s, end of B 19.667 s, arrival
  19.667 + 8.333 = 28.0 s. Spill-back costs stream 2 1.667 s; stream 1 and the
  clearance time (30.7 s) do not change, because C1 is the bottleneck either way.
"""
from __future__ import annotations

import pytest

from evaq.engine.congestion import simulate
from evaq.models import Calibration, Destination, DrawingModel, Edge, Location, Node, Settings

CAL = Calibration(status="confirmed", metres_per_unit=1.0, method="two_point", confidence="high")


def N(i, x, y, **k):
    return Node(id=i, x=x, y=y, status="confirmed", **k)


def E(i, a, b, w):
    return Edge(id=i, a=a, b=b, status="confirmed", width_m=w)


def plan(split_a: int = 1):
    xs = [10.0 * k / split_a for k in range(split_a + 1)]
    nodes = [N("S", 0, 0)] + [N(f"A{k}", x, 0) for k, x in enumerate(xs[1:-1], 1)] + [
        N("J1", 10, 0), N("J2", 12, 0), N("M1n", 20, 0), N("M2n", 12, 10)]
    chain = ["S"] + [f"A{k}" for k in range(1, split_a)] + ["J1"]
    edges = [E(f"A_{k}", u, v, 3.0) for k, (u, v) in enumerate(zip(chain, chain[1:]))]
    edges += [E("B", "J1", "J2", 1.4), E("C1", "J2", "M1n", 0.9), E("C3", "J2", "M2n", 3.0)]
    return DrawingModel(
        nodes=nodes, edges=edges,
        locations=[Location(id="L1", name="Stream 1", x=0, y=0, personnel=8, assigned_destination="M1"),
                   Location(id="L2", name="Stream 2", x=0, y=0, personnel=1, assigned_destination="M2",
                            start_delay_s=7.0)],
        destinations=[Destination(id="M1", name="M1", x=20, y=0), Destination(id="M2", name="M2", x=12, y=10)])


def settings(queue_space: bool = True, dt: float = 0.5):
    s = Settings()
    s.destination_mode = "assigned"
    c = s.congestion
    c.use_density_speed = False
    c.max_specific_flow_corridor = 1.0
    c.boundary_layer_corridor_m = 0.2
    c.jam_density_ppm2 = 2.0
    c.model_queue_space = queue_space
    c.dt_s = dt
    return s


def loc(r, i):
    return next(x for x in r["locations"] if x["location_id"] == i)


def link(r, edge_id):
    return next(b for b in r["bottlenecks"] if edge_id in b["edge_ids"])


def test_without_queue_space_reproduces_earlier_model():
    r = simulate(plan(), CAL, settings(queue_space=False))
    assert loc(r, "L1")["congested_max_s"] == pytest.approx(30.7, abs=0.05)
    assert loc(r, "L2")["congested_max_s"] == pytest.approx(26.3, abs=0.05)


def test_spill_back_delays_the_stream_behind():
    r = simulate(plan(), CAL, settings())
    assert loc(r, "L1")["congested_max_s"] == pytest.approx(30.7, abs=0.05)  # unchanged
    assert loc(r, "L2")["congested_max_s"] == pytest.approx(28.0, abs=0.05)  # 26.3 -> 28.0
    assert r["clearance_time_s"] == pytest.approx(30.7, abs=0.05)
    b = link(r, "B")
    assert b["storage_persons"] == 4
    assert b["max_occupancy"] == 4
    assert b["full"] and b["space_blocked_persons"] == 2  # k7 and the stream-2 person
    # wait for space beyond the flow slot each person could otherwise have taken:
    # k7 15.333 -> 16.0 (0.667 s); stream 2's flow slot after k7 is 16.0 + 1.0 = 17.0 -> 18.0 (1.0 s)
    assert b["space_wait_person_s"] == pytest.approx(1.7, abs=0.05)
    assert b["blocks_junction"] == "J1"
    assert any("spill-back" in w for w in r["warnings"])


@pytest.mark.parametrize("dt", [0.05, 0.1, 0.25, 0.5, 1.0, 2.0])
def test_spill_back_independent_of_time_step(dt):
    r = simulate(plan(), CAL, settings(dt=dt))
    assert loc(r, "L2")["congested_max_s"] == pytest.approx(28.0, abs=0.05)
    assert loc(r, "L1")["congested_max_s"] == pytest.approx(30.7, abs=0.05)


@pytest.mark.parametrize("split", [1, 3, 7])
def test_spill_back_independent_of_segment_split(split):
    r = simulate(plan(split), CAL, settings())
    assert loc(r, "L2")["congested_max_s"] == pytest.approx(28.0, abs=0.05)


def test_large_storage_changes_nothing():
    # With the default jam density (3.8 p/m2) B holds floor(2 x 1.0 x 3.8) = 7 persons. In the earlier
    # model the most on B at once is 5 (k4..k7 and stream 2 at 16.333 s), so nothing waits for space and
    # the result equals the earlier model.
    s = settings()
    s.congestion.jam_density_ppm2 = 3.8
    r = simulate(plan(), CAL, s)
    assert loc(r, "L2")["congested_max_s"] == pytest.approx(26.3, abs=0.05)
    assert link(r, "B")["storage_persons"] == 7 and not link(r, "B")["full"]
