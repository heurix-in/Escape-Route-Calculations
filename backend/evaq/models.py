"""Domain model for EVAQ.

Coordinate convention
---------------------
All drawing geometry (nodes, edge polylines, zones, locations, destinations) is
stored in *page units*: PDF points (1/72 inch) of the displayed page, with the
page rotation already applied, origin at the top-left corner and y pointing
down. This is the same space PDF.js uses for a viewport at scale 1 and the same
space PyMuPDF renders into (pixel / zoom).

Real-world distances are only ever obtained through a *confirmed* calibration
(``Calibration.metres_per_unit``). The calculation engine refuses to produce
engineering distances or times from an uncalibrated drawing.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Network / geometry
# ---------------------------------------------------------------------------

VerificationStatus = Literal["confirmed", "proposed", "rejected"]

NodeType = Literal[
    "junction",
    "door",
    "exit",
    "stair_landing",
    "ladder_landing",
    "access",
    "gate",
]

EdgeKind = Literal[
    "walkway",
    "corridor",
    "platform",
    "road",
    "exit_route",
    "door_passage",
    "ramp",
    "stair",
    "ladder",
]

VERTICAL_KINDS = {"stair", "ladder", "ramp"}

ZoneKind = Literal[
    "walkable_confirmed",
    "walkable_proposed",
    "restricted",
    "obstacle",
    "unclassified",
    "wall",
    "building",
]
# wall: an open polyline (2+ points) that cannot be crossed except at a door, gate or exit node on it.
# building: a closed outline whose edges are walls (same door rule); its inside is walkable.


class Level(BaseModel):
    id: str
    name: str
    elevation_m: float = 0.0


class Node(BaseModel):
    id: str
    x: float
    y: float
    level: str = "L0"
    type: NodeType = "junction"
    status: VerificationStatus = "proposed"
    source: str = "manual"
    confidence: float = 1.0
    width_m: Optional[float] = Field(None, description="Clear width for doors / gates")
    delay_s: float = Field(0.0, description="Extra fixed delay when passing this node")
    label: str = ""
    needs_review: bool = False


class Edge(BaseModel):
    id: str
    a: str
    b: str
    kind: EdgeKind = "walkway"
    directed: bool = Field(False, description="True: travel permitted only a→b (escape arrow direction)")
    status: VerificationStatus = "proposed"
    source: str = "manual"
    confidence: float = 1.0
    points: list[list[float]] = Field(default_factory=list, description="Intermediate vertices (page units)")
    width_m: Optional[float] = None
    length_override_m: Optional[float] = Field(
        None, description="Measured travel length (e.g. along stair pitch). Overrides drawing geometry."
    )
    rise_m: Optional[float] = Field(
        None, description="Vertical rise travelling a→b. Defaults to level elevation difference."
    )
    speed_factor: float = 1.0
    delay_s: float = Field(0.0, description="Access restriction / fixed delay on this segment")
    closed: bool = Field(False, description="Simulated closure (blocked)")
    label: str = ""
    needs_review: bool = False
    allow_zone_crossing: bool = Field(
        False,
        description="Engineer confirmation that this segment may pass through an obstacle/restricted zone "
        "(e.g. a walkway over a pipe rack). Without it, a segment crossing such a zone is excluded.",
    )


class Zone(BaseModel):
    id: str
    kind: ZoneKind
    points: list[list[float]]
    level: str = "L0"
    label: str = ""
    source: str = "manual"
    confidence: float = 1.0
    status: VerificationStatus = Field(
        "confirmed",
        description="Zones read from the drawing start as 'proposed': a proposed obstacle only blocks segments in "
        "provisional calculations (unverified geometry allowed) until the engineer confirms it; 'rejected' is ignored.",
    )
    needs_review: bool = False


class Location(BaseModel):
    id: str
    name: str
    x: float
    y: float
    level: str = "L0"
    personnel: int = 1
    category: str = "normal"
    assigned_destination: Optional[str] = None
    start_delay_s: float = 0.0
    notes: str = ""
    attach_edge: Optional[str] = Field(
        None,
        description="Engineer-confirmed route segment this location connects to. When set, only this segment is "
        "used for the access leg and the automatic connection check is skipped.",
    )
    status: VerificationStatus = Field(
        "confirmed",
        description="Points suggested from the drawing start as 'proposed' and are not used in any calculation "
        "until the engineer confirms them.",
    )
    source: str = "manual"
    confidence: float = 1.0
    reason: str = Field("", description="Why the point was suggested (drawing label, symbol, door marker...)")
    area_id: Optional[str] = Field(None, description="Area this location belongs to (default: the area that contains it)")
    criteria_id: Optional[str] = Field(None, description="Acceptance criteria set for this location (overrides its area's)")


AreaCategory = Literal["process", "utility", "tank_farm", "building", "platform", "pipe_rack", "jetty", "other"]


class Area(BaseModel):
    """An occupied area (process unit, building, platform...).

    Phase 3: the engine samples several credible start points inside the
    outline (route network inside the area, the outline's corners and a grid of
    interior points within the snap tolerance of the network, never inside an
    obstacle) and reports the worst one (farthest credible occupied point).
    """

    id: str
    name: str
    points: list[list[float]] = Field(default_factory=list, description="Outline (page units)")
    level: str = "L0"
    category: AreaCategory = "process"
    occupied: bool = True
    personnel: int = Field(0, description="Persons normally in the area who are not entered as separate locations")
    person_category: str = "normal"
    criteria_id: Optional[str] = None
    assigned_destination: Optional[str] = None
    sample_corners: bool = True
    sample_grid: bool = True
    notes: str = ""
    status: VerificationStatus = "confirmed"


DestinationCategory = Literal[
    "primary_muster",
    "secondary_muster",
    "temporary_refuge",
    "safe_area",
    "assembly_area",
]


class Destination(BaseModel):
    id: str
    name: str
    x: float
    y: float
    level: str = "L0"
    category: DestinationCategory = "primary_muster"
    capacity: Optional[int] = None
    available: bool = True
    accessible: bool = Field(True, description="Accessible for mobility-impaired personnel")
    notes: str = ""
    attach_edge: Optional[str] = Field(
        None, description="Engineer-confirmed route segment this destination connects to (skips automatic choice)."
    )
    status: VerificationStatus = Field(
        "confirmed",
        description="Points suggested from the drawing start as 'proposed' and are not used in any calculation "
        "until the engineer confirms them.",
    )
    source: str = "manual"
    confidence: float = 1.0
    reason: str = Field("", description="Why the point was suggested (drawing label, symbol, door marker...)")


class DrawingModel(BaseModel):
    levels: list[Level] = Field(default_factory=lambda: [Level(id="L0", name="Grade", elevation_m=0.0)])
    nodes: list[Node] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    zones: list[Zone] = Field(default_factory=list)
    locations: list[Location] = Field(default_factory=list)
    destinations: list[Destination] = Field(default_factory=list)
    areas: list[Area] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------

CalibrationStatus = Literal["uncalibrated", "suggested", "confirmed"]


class Calibration(BaseModel):
    status: CalibrationStatus = "uncalibrated"
    metres_per_unit: Optional[float] = None
    method: Optional[Literal["two_point", "scale_ratio", "pdf_annotation", "dimension"]] = None
    scale_ratio: Optional[float] = Field(None, description="N in 1:N at the PDF's actual page size")
    units: Literal["m"] = "m"
    confidence: Literal["high", "medium", "low", "none"] = "none"
    p1: Optional[list[float]] = None
    p2: Optional[list[float]] = None
    known_distance_m: Optional[float] = None
    measured_units: Optional[float] = None
    note: str = ""
    confirmed_at: Optional[str] = None


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class SpeedProfile(BaseModel):
    id: str
    name: str
    horizontal: float = Field(..., description="m/s on level walkways")
    stair_up: Optional[float] = Field(..., description="m/s along stair pitch, ascending")
    stair_down: Optional[float] = Field(..., description="m/s along stair pitch, descending")
    ladder: Optional[float] = Field(None, description="m/s vertical; None = cannot use ladders")
    ramp: Optional[float] = None


def default_speed_profiles() -> dict[str, SpeedProfile]:
    # Editable engineering defaults – NOT regulatory criteria. Verify against
    # the project basis of design before use.
    return {
        p.id: p
        for p in [
            SpeedProfile(id="normal", name="Normal walking", horizontal=1.2, stair_up=0.5, stair_down=0.7, ladder=0.3, ramp=1.0),
            SpeedProfile(id="cautious", name="Cautious walking", horizontal=0.8, stair_up=0.4, stair_down=0.5, ladder=0.25, ramp=0.7),
            SpeedProfile(id="congested", name="Congested movement", horizontal=0.6, stair_up=0.3, stair_down=0.4, ladder=0.2, ramp=0.5),
            SpeedProfile(id="reduced_visibility", name="Reduced visibility", horizontal=0.5, stair_up=0.3, stair_down=0.35, ladder=0.2, ramp=0.45),
            SpeedProfile(id="assisted", name="Assisted movement", horizontal=0.6, stair_up=0.25, stair_down=0.3, ladder=None, ramp=0.5),
            SpeedProfile(id="mobility_impaired", name="Mobility-impaired", horizontal=0.5, stair_up=0.15, stair_down=0.2, ladder=None, ramp=0.4),
        ]
    }


class Delays(BaseModel):
    """Optional time allowances. All default to zero / disabled."""

    reaction_s: float = 0.0
    alarm_recognition_s: float = 0.0
    decision_s: float = 0.0
    ppe_s: float = 0.0
    door_opening_s: float = Field(0.0, description="Applied at every door / gate node passed")
    local_congestion_s: float = 0.0
    other_s: float = 0.0
    other_label: str = "Other defined delay"
    include_pre_movement: bool = Field(False, description="Include reaction/alarm/decision/PPE allowances")


class Criteria(BaseModel):
    max_travel_time_s: Optional[float] = None
    max_distance_m: Optional[float] = None
    basis: str = "User-defined project criterion"


class CriteriaSet(BaseModel):
    """Acceptance criteria for an area or location.

    Every value is a user input for the project's basis of design. EVAQ ships
    no regulatory values; a blank value means the check is not made.
    """

    id: str
    name: str
    basis: str = "User input – not a regulatory value. Confirm against the project basis of design."
    max_travel_time_s: Optional[float] = None
    max_distance_m: Optional[float] = None
    max_dead_end_m: Optional[float] = None
    max_common_path_m: Optional[float] = None
    min_independent_routes: Optional[int] = Field(None, description="Routes that share no junction or segment")
    min_route_width_m: Optional[float] = None
    min_door_width_m: Optional[float] = None
    allow_ladder: bool = Field(True, description="False: a primary route that uses a ladder fails")
    allow_upward_travel: bool = Field(True, description="False: a primary route that climbs fails")


class VerticalSettings(BaseModel):
    """Rules for stairs, ladders and multi-level routes (engineering inputs, not regulation)."""

    ladder_use: Literal["allowed", "last_resort", "not_allowed"] = "allowed"
    ladder_penalty_factor: float = Field(3.0, description="last_resort: ladder time is multiplied by this when "
                                                          "choosing a route (reported times are not changed)")
    ladder_direction: Literal["both", "down_only"] = "both"
    ladder_transfer_s: float = Field(0.0, description="Fixed time to get on and off a ladder, added per ladder")
    rise_tolerance_m: float = Field(0.3, description="Allowed difference between a stair/ladder rise and the level "
                                                     "elevations before a warning is given")


class EscapeAnalysisSettings(BaseModel):
    """Phase 3 escape route analysis options."""

    enabled: bool = True
    area_sample_step_m: float = Field(5.0, description="Spacing of sampled start points along routes inside an area")
    area_grid_step_m: float = Field(10.0, description="Spacing of the grid of interior points of an area")
    independence_merge_m: float = Field(
        5.0, description="Routes that only meet within this distance of a destination still count as independent")
    criteria_sets: list[CriteriaSet] = Field(default_factory=list)
    area_category_criteria: dict[str, str] = Field(default_factory=dict,
                                                   description="Area category -> criteria set id")
    default_criteria_id: Optional[str] = None


class AccessSettings(BaseModel):
    """Open item 1: access legs walk around walls and obstacles (engineering inputs, not regulation)."""

    door_gap_snap_m: float = Field(1.0, description="A door, gate or exit node within this distance of a wall or "
                                                    "building outline opens the wall there")
    wall_thickness_m: float = Field(0.1, description="Thickness given to drawn walls for the access-leg check")


class HeatBand(BaseModel):
    max_s: Optional[float]
    color: str
    label: str


def default_heat_bands() -> list[HeatBand]:
    return [
        HeatBand(max_s=60, color="#21A366", label="0–60 s"),
        HeatBand(max_s=120, color="#EAB308", label="60–120 s"),
        HeatBand(max_s=180, color="#F59E0B", label="120–180 s"),
        HeatBand(max_s=None, color="#DC3545", label="> 180 s"),
    ]


class DiffColors(BaseModel):
    added: str = "#2563EB"
    removed: str = "#DC3545"
    modified: str = "#F59E0B"
    unchanged: str = "#9CA3AF"


class CongestionSettings(BaseModel):
    dt_s: float = 0.5
    max_time_s: float = 3600.0
    use_density_speed: bool = True
    # SFPE-style hydraulic model constants (editable)
    k_corridor: float = 1.40
    k_stair: float = 1.08
    max_specific_flow_corridor: float = 1.3  # persons / s / m effective width
    max_specific_flow_stair: float = 1.1
    max_specific_flow_door: float = 1.3
    boundary_layer_corridor_m: float = 0.2  # per side
    boundary_layer_stair_m: float = 0.15
    boundary_layer_door_m: float = 0.15
    default_width_walkway_m: float = 1.2
    default_width_stair_m: float = 1.0
    default_width_door_m: float = 0.9
    default_width_ladder_m: float = 0.6
    ladder_flow_pps: float = 0.2  # persons / s per ladder
    stagger_interval_s: float = 0.0  # 0 = simultaneous start
    include_pre_movement: bool = False
    # Queue space (open items): people waiting to enter the next segment stand on the segment they
    # came from. A link holds at most floor(length x effective width x jam density) persons (at least 1);
    # when it is full, people upstream cannot enter it and wait at the end of their own link (spill-back).
    model_queue_space: bool = True
    jam_density_ppm2: float = 3.8  # persons / m2 at standstill (speed-density line reaches 0 at 1/0.266 = 3.76)


class Conditions(BaseModel):
    profile_override: Optional[str] = Field(None, description="Force one speed profile for everyone, e.g. 'congested'")
    reduced_visibility: bool = False
    visibility_factor: float = 0.7


class Settings(BaseModel):
    speed_profiles: dict[str, SpeedProfile] = Field(default_factory=default_speed_profiles)
    conditions: Conditions = Field(default_factory=Conditions)
    delays: Delays = Field(default_factory=Delays)
    criteria: Criteria = Field(default_factory=Criteria)
    objective: Literal["time", "distance"] = "time"
    destination_mode: Literal["nearest", "assigned"] = "nearest"
    include_proposed: bool = Field(False, description="Allow unverified (proposed) geometry – results flagged provisional")
    respect_direction: bool = True
    snap_tolerance_m: float = 10.0
    connection_check: bool = Field(
        True,
        description="Compare the route from the nearest network connection with routes from other segments inside "
        "the snap tolerance; flag the result when the chosen connection is much shorter (possible drawing gap).",
    )
    connection_shortcut_tolerance_m: float = 10.0
    connection_shortcut_ratio: float = 0.25
    zone_crossing_tolerance_m: float = Field(
        0.05, description="Length of a segment allowed inside an obstacle/restricted zone before it is excluded."
    )
    alternatives_k: int = 3
    heat_bands: list[HeatBand] = Field(default_factory=default_heat_bands, min_length=1)
    heat_step_m: float = 2.0
    diff_colors: DiffColors = Field(default_factory=DiffColors)
    congestion: CongestionSettings = Field(default_factory=CongestionSettings)
    vertical: VerticalSettings = Field(default_factory=VerticalSettings)
    escape: EscapeAnalysisSettings = Field(default_factory=EscapeAnalysisSettings)
    access: AccessSettings = Field(default_factory=AccessSettings)


# ---------------------------------------------------------------------------
# Projects / drawings
# ---------------------------------------------------------------------------


class ProjectInfo(BaseModel):
    name: str
    facility: str = ""
    client: str = ""
    location: str = ""
    project_number: str = ""
    engineer: str = ""
    description: str = ""


class Project(BaseModel):
    id: str
    info: ProjectInfo
    created_at: str
    updated_at: str
    settings: Settings = Field(default_factory=Settings)
    active_drawing_id: Optional[str] = None


class PageInfo(BaseModel):
    index: int
    width: float
    height: float
    rotation: int = 0
    vector_count: int = 0
    text_count: int = 0
    image_count: int = 0
    green_vector_count: int = 0
    is_raster: bool = False


class DrawingMeta(BaseModel):
    title: str = ""
    drawing_number: str = ""
    revision_text: str = ""
    scale_text: str = ""
    paper_size: str = ""
    producer: str = ""


class Drawing(BaseModel):
    id: str
    project_id: str
    filename: str
    revision_label: str = "A"
    parent_id: Optional[str] = None
    status: Literal["draft", "approved", "superseded"] = "draft"
    uploaded_at: str
    page_index: int = 0
    pages: list[PageInfo] = Field(default_factory=list)
    meta: DrawingMeta = Field(default_factory=DrawingMeta)
    calibration: Calibration = Field(default_factory=Calibration)
    calibration_candidates: list[dict] = Field(default_factory=list)
    model_version: int = 0
    verified_model_version: Optional[int] = Field(
        None, description="Model version an engineer marked as checked on the drawing check screen; "
                          "any later change clears it and results are PROVISIONAL again")
    verified_at: Optional[str] = None
    verified_note: str = ""
    drawing_read: Optional[dict] = Field(
        None, description="Summary and scale cross-check of the last automatic plot plan reading (Phase 2)")
    approved_at: Optional[str] = None
    notes: str = ""
