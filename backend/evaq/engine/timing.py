"""Movement-time model for individual route segments.

Fundamental relation:  travel time [s] = route distance [m] / walking speed [m/s]

Each traversed arc is evaluated independently and the components are kept
separate so results stay traceable:

* walking (horizontal) time  – level walkways, corridors, platforms, ramps
* vertical movement time     – stairs (along the pitch, up/down speeds) and ladders
* route delays               – doors / gates, access restrictions (fixed allowances)

Pre-movement allowances (reaction, alarm recognition, decision, PPE) and other
configured delays are added once per route by :func:`pre_movement_delays` and
only when the user has enabled them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from ..models import Settings, SpeedProfile

MOBILITY_LIMITED = {"mobility_impaired", "assisted"}


@dataclass
class ArcCost:
    distance_m: float
    walk_time_s: float
    vertical_time_s: float
    delay_s: float
    speed_mps: float
    delay_reasons: list[str]

    @property
    def time_s(self) -> float:
        return self.walk_time_s + self.vertical_time_s + self.delay_s


def resolve_profile(category: str, settings: Settings) -> SpeedProfile:
    profiles = settings.speed_profiles
    pid = settings.conditions.profile_override or category
    if pid not in profiles:
        pid = "normal" if "normal" in profiles else next(iter(profiles))
    return profiles[pid]


def _visibility(settings: Settings) -> float:
    c = settings.conditions
    return c.visibility_factor if c.reduced_visibility else 1.0


def arc_cost(d: dict, profile: SpeedProfile, settings: Settings) -> Optional[ArcCost]:
    """Cost of traversing one directed arc. ``None`` = impassable for this profile."""
    kind = d["kind"]
    factor = d.get("speed_factor", 1.0) * _visibility(settings)
    rise = d.get("rise_m", 0.0)
    plan = d["plan_len_m"]
    override = d.get("length_override_m")
    delays: list[str] = []
    delay = 0.0
    if d.get("delay_s"):
        delay += d["delay_s"]
        delays.append(f"segment delay {d['delay_s']:g} s")
    if d.get("head_delay_s"):
        delay += d["head_delay_s"]
        delays.append(d.get("head_delay_reason") or f"node delay {d['head_delay_s']:g} s")

    if kind == "stair":
        v = profile.stair_up if rise > 0 else profile.stair_down
        if not v:
            return None
        travel = override if override else math.hypot(plan, rise)
        v *= factor
        return ArcCost(travel, 0.0, travel / v, delay, v, delays)
    if kind == "ladder":
        if not profile.ladder:
            return None
        travel = override if override else max(abs(rise), plan)
        v = profile.ladder * factor
        return ArcCost(travel, 0.0, travel / v, delay, v, delays)
    if kind == "ramp":
        base = profile.ramp or profile.horizontal
        travel = override if override else math.hypot(plan, rise)
        v = base * factor
        return ArcCost(travel, travel / v, 0.0, delay, v, delays)
    travel = override if override else plan
    v = profile.horizontal * factor
    return ArcCost(travel, travel / v, 0.0, delay, v, delays)


def response_times(settings: Settings, category: str = "normal") -> dict:
    """Phase 4 response time line for one person category (seconds from the start of the release).

    Returns detection, alarm and pre-movement times, the pre-movement basis and the
    pre-movement distribution used by uncertainty runs. Only meaningful when
    ``settings.response.enabled``.
    """
    r = settings.response
    pm = next((p for p in r.pre_movement if p.category == category), None)
    pre = pm.pre_movement_s if pm else r.default_pre_movement_s
    dist = pm.distribution if pm else r.default_distribution
    return dict(detection_s=r.detection_s, alarm_s=r.alarm_s, pre_movement_s=pre,
                pre_movement_basis=(pm.basis if pm else "default for categories not listed"),
                distribution=dist, category=category,
                departure_s=r.detection_s + r.alarm_s + pre)


def pre_movement_delays(settings: Settings, category: Optional[str] = None) -> list[tuple[str, float]]:
    """Per-route allowances that are added once (only if configured).

    With the Phase 4 response time line enabled, detection, alarm and the
    category's pre-movement time replace the older reaction / alarm recognition /
    decision / PPE allowances, so the same delay is never counted twice.
    """
    d = settings.delays
    items: list[tuple[str, float]] = []
    if settings.response.enabled:
        rt = response_times(settings, category or "normal")
        for label, val in (
            ("Detection", rt["detection_s"]),
            ("Alarm", rt["alarm_s"]),
            (f"Pre-movement ({rt['category']})", rt["pre_movement_s"]),
        ):
            if val:
                items.append((label, val))
    elif d.include_pre_movement:
        for label, val in (
            ("Reaction time", d.reaction_s),
            ("Alarm recognition", d.alarm_recognition_s),
            ("Decision-making", d.decision_s),
            ("Emergency PPE", d.ppe_s),
        ):
            if val:
                items.append((label, val))
    if d.local_congestion_s:
        items.append(("Local congestion allowance", d.local_congestion_s))
    if d.other_s:
        items.append((d.other_label or "Other delay", d.other_s))
    return items
