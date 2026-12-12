# Agent-based simulation (Phase 5, item 4)

EVAQ now has a second crowd model beside the hydraulic (SFPE-style) model. Both run on the same
escape route network, the same routes, walking-speed profiles, widths and door/segment capacities,
so a result can be checked against the other.

Screen: **Agent-Based Simulation**. API: `POST /api/projects/{pid}/drawings/{did}/agent-simulate`
(body: the usual calculation fields plus `monte_carlo`, `iterations`, `seed`, `compare_with_hydraulic`).
Runs are saved as immutable records of kind `agent_simulation` with the model snapshot, settings,
the hydraulic comparison and playback frames.

## What the agent model does

| Feature | How it works |
|---|---|
| Individual speeds | Each person's speed factor is drawn from their category's distribution and multiplies the walking, stair and ladder speeds of the category's speed profile. |
| Person categories | Worker, heavy PPE / breathing apparatus, visitor / contractor, mobility-impaired, responder. Each has a speed spread, a size (counts in density, storage and door headway), an extra start delay and whether they may change route. All are editable example values. Locations marked mobility-limited always use the mobility-impaired category. |
| Positions | Every person has a position along the walkway they are on. Speed is their own free speed, reduced by the density **over the next 2 m ahead of them** (same line as the hydraulic model, S = k(1 − 0.266 D)), continuing onto the next segment. |
| Lanes and overtaking | A walkway narrower than two lanes (0.7 m each, of the effective width) allows no overtaking; followers keep 0.6 m behind. Wider walkways allow passing. Ladders are always one lane. |
| Spatial queues | Entry to a walkway is limited by its flow capacity and the door or gate at the end of the previous one, and by the space left on it (length × effective width × jam density). People who cannot go on wait at the end of the walkway they are on, so a queue takes space and backs up through junctions. |
| Merging | Streams meeting at a junction are served first come, first served by the capacity of the walkway they enter. A walkway drawn as several segments is treated as one (capacity is not applied again at plain pass-through nodes). |
| Counter-flow | Responder teams walk from a muster point or gate to a location, against the escape direction where needed. An oncoming person counts 1.5 times in the density. |
| Rerouting | At each junction (and every 5 s while waiting) a person compares the rest of their route, including the queues they can see ahead, with the best alternative. They switch when it saves more than 10 s (at most 2 switches). Visitors and mobility-impaired people keep their route by default. |
| Monte Carlo | `iterations` repeats with new samples of speed and (when the response time line is on) pre-movement. Reports P50 / P90 / P95 of clearance and per location, and keeps the full run nearest the median for playback. Fixed seed: repeatable. |
| Playback | Positions are recorded every second (coarser for very large populations) on the drawn geometry, with level, and whether the person is queuing. The screen plays them on the plan; the 3D view uses the same frames. |
| Integrity | Same rules as the hydraulic model: people with no route are reported as stranded and no total clearance is given; routes on unverified geometry or an unchecked drawing make the result PROVISIONAL. Responders are not counted as evacuated. |

It is a network model: people move along the drawn walkways, not freely across open areas.

## Benchmarks against the hydraulic model

Deterministic runs (every person at their category's mean speed, no sampled pre-movement).

| Case | Hydraulic s | Agent s | Difference | Run time | Note |
|---|---|---|---|---|---|
| 1 person, 60 m walkway (1 / 12 segments) | 50.0 | 50.0 | 0.0 % | 0.02 s |  |
| 10 people, 60 m x 3.0 m | 52.7 | 54.2 | 2.8 % | 0.01 s | local density at the entry |
| 60 people, 60 m x 1.5 m (one lane) | 93.4 | 97.6 | 4.5 % | 0.08 s |  |
| 60 people, 60 m x 3.0 m | 67.5 | 74.8 | 10.8 % | 0.05 s | hydraulic averages density over whole walkway |
| 100 people through 1.2 m door | 135.4 | 134.6 | -0.6 % | 0.13 s |  |
| 1000 people through 1.2 m door | 904.6 | 903.8 | -0.1 % | 6.38 s |  |
| Demo plant Rev A (28 people) | 136.1 | 136.4 | 0.2 % | 0.04 s |  |
| Demo plant Rev B (28 people) | 147.9 | 148.2 | 0.2 % | 0.04 s |  |
| 200 people, door or 100 m detour, no rerouting | 340.3 | 339.5 | -0.2 % | 0.46 s |  |
| 200 people, door or 100 m detour, rerouting on | 340.3 | 159.1 | -53.2 % | 0.34 s | hydraulic rerouting off (its default) |
| 60 people, 1.6 m walkway, 12 responders moving in | 89.6 | 119.1 | 32.9 % | 0.1 s | hydraulic has no counter-flow |

Demo Rev A, 50 runs (speed spread per category): P50 156.6 s, P90 203.5 s, P95 204.9 s, min 129.9, max 206.4

Demo Rev B, 50 runs (speed spread per category): P50 170.3 s, P90 221.6 s, P95 223.0 s, min 141.1, max 224.5

Reading the table:

- **Single person, door flow, the demo plant:** the two models agree (0.0 %, −0.6 %, 0.2 %).
- **Dense stream on a long walkway (60 people, 3.0 m):** the agent model is 11 % slower. The
  hydraulic model averages density over the whole walkway (0.38 p/m², free speed). In the agent
  model a stream entering at full flow is about 1.1 p/m² locally, which on the same speed-density
  line is about 1.0 m/s. This is a real difference between the models, not a step-size effect
  (stable within 1 % over time steps 0.1–0.5 s and 1–20 segments). It is the main thing for an
  engineer to look at when the two disagree.
- **Rerouting:** with a queue at a narrow door the agent model sends 128 of 200 people round a
  100 m detour and halves the clearance. The hydraulic model's own rerouting rule does not switch
  in this case (339.5 s with it on).
- **Counter-flow:** 12 responders walking in on a 1.6 m walkway add 30 s for the 60 evacuees. The
  hydraulic model has no counter-flow.
- **Speed spread (Monte Carlo):** with the example category spreads the demo plant's P90 is about
  50 % above the deterministic value, because clearance is set by the slowest person from the
  farthest location. The spreads are example inputs and drive this number directly.

## Tests

`backend/tests/test_phase5_agents.py` (31 tests): single person equals free flow for 1/4/12
segments and 3 time steps; group, door and single-lane crowd against the hydraulic model; time-step
and segment-count independence; the documented long-walkway difference; both demo revisions;
overtaking on a wide walkway and none on a single lane; speed spread; categories; visitor delay;
counter-flow with responders; rerouting on and off; visitors keep their route; stranded and
provisional reporting; Monte Carlo repeatability and ordering; pre-movement sampling; playback
frames on the drawn geometry; the API record with hydraulic comparison.

The cases follow the style of NIST TN 1822 verification tests (simple geometry, known answer).
They are not that document's tests, and passing them is not a claim of compliance or validation.

## Limits

- Network model only: no free movement across open areas, no wall or obstacle avoidance beyond
  the drawn walkways.
- Category values (speed spreads, sizes, delays), lane width, following distance, look-ahead and
  the counter-flow weight are example inputs. They need an engineering basis before use.
- Rerouting sees only queues on the network, not hazards; hazard scenarios still use the Phase 4
  hazard engine with the hydraulic model.
- Runtime grows with population: about 6 s for 1000 people through one door on this machine.
