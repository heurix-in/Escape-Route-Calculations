export type Status = "confirmed" | "proposed" | "rejected";
export type NodeType = "junction" | "door" | "exit" | "stair_landing" | "ladder_landing" | "access" | "gate";
export type EdgeKind =
  | "walkway" | "corridor" | "platform" | "road" | "exit_route" | "door_passage" | "ramp" | "stair" | "ladder";
// wall: open line through the points (blocks access legs except at door nodes); building: closed outline with door gaps
export type ZoneKind = "walkable_confirmed" | "walkable_proposed" | "restricted" | "obstacle" | "wall" | "building" | "unclassified";
export type DestCategory = "primary_muster" | "secondary_muster" | "temporary_refuge" | "safe_area" | "assembly_area";

export interface Level { id: string; name: string; elevation_m: number }
export interface Node {
  id: string; x: number; y: number; level: string; type: NodeType; status: Status; source: string;
  confidence: number; width_m?: number | null; delay_s: number; label: string; needs_review: boolean;
}
export interface Edge {
  id: string; a: string; b: string; kind: EdgeKind; directed: boolean; status: Status; source: string;
  confidence: number; points: number[][]; width_m?: number | null; length_override_m?: number | null;
  rise_m?: number | null; speed_factor: number; delay_s: number; closed: boolean; label: string; needs_review: boolean;
}
export interface Zone {
  id: string; kind: ZoneKind; points: number[][]; level: string; label: string; source: string; confidence: number;
  status?: Status; needs_review?: boolean;
}
/** Fields on points suggested from the drawing (Phase 2). Missing on hand-placed points = confirmed. */
export interface Suggested { status?: Status; source?: string; confidence?: number; reason?: string }
export interface Location {
  id: string; name: string; x: number; y: number; level: string; personnel: number; category: string;
  assigned_destination?: string | null; start_delay_s: number; notes: string;
  status?: Status; source?: string; confidence?: number; reason?: string;
  area_id?: string | null; criteria_id?: string | null;
}
export interface Destination {
  id: string; name: string; x: number; y: number; level: string; category: DestCategory; capacity?: number | null;
  available: boolean; accessible: boolean; notes: string;
  status?: Status; source?: string; confidence?: number; reason?: string;
}
export type AreaCategory = "process" | "utility" | "tank_farm" | "building" | "platform" | "pipe_rack" | "jetty" | "other";
export interface Area {
  id: string; name: string; points: number[][]; level: string; category: AreaCategory; occupied: boolean;
  personnel: number; person_category: string; criteria_id?: string | null; assigned_destination?: string | null;
  sample_corners: boolean; sample_grid: boolean; notes: string; status?: Status;
}
export interface DrawingModel {
  levels: Level[]; nodes: Node[]; edges: Edge[]; zones: Zone[]; locations: Location[]; destinations: Destination[];
  areas?: Area[];
}
export interface Calibration {
  status: "uncalibrated" | "suggested" | "confirmed"; metres_per_unit?: number | null; method?: string | null;
  scale_ratio?: number | null; units: string; confidence: string; p1?: number[] | null; p2?: number[] | null;
  known_distance_m?: number | null; measured_units?: number | null; note: string; confirmed_at?: string | null;
}
export interface PageInfo {
  index: number; width: number; height: number; rotation: number; vector_count: number; text_count: number;
  image_count: number; green_vector_count: number; is_raster: boolean;
}
export interface Drawing {
  id: string; project_id: string; filename: string; revision_label: string; parent_id?: string | null;
  status: "draft" | "approved" | "superseded"; uploaded_at: string; page_index: number; pages: PageInfo[];
  meta: { title: string; drawing_number: string; revision_text: string; scale_text: string; paper_size: string; producer: string };
  calibration: Calibration; calibration_candidates: any[]; model_version: number; approved_at?: string | null; notes: string;
  verified_model_version?: number | null; verified_at?: string | null; verified_note?: string; drawing_read?: any;
  source_format?: "pdf" | "dxf"; cad_import?: any;
}
export interface SpeedProfile {
  id: string; name: string; horizontal: number; stair_up: number | null; stair_down: number | null;
  ladder: number | null; ramp: number | null;
}
export interface HeatBand { max_s: number | null; color: string; label: string }
export interface Settings {
  speed_profiles: Record<string, SpeedProfile>;
  conditions: { profile_override: string | null; reduced_visibility: boolean; visibility_factor: number };
  delays: {
    reaction_s: number; alarm_recognition_s: number; decision_s: number; ppe_s: number; door_opening_s: number;
    local_congestion_s: number; other_s: number; other_label: string; include_pre_movement: boolean;
  };
  criteria: { max_travel_time_s: number | null; max_distance_m: number | null; basis: string };
  objective: "time" | "distance"; destination_mode: "nearest" | "assigned"; include_proposed: boolean;
  respect_direction: boolean; snap_tolerance_m: number; alternatives_k: number; heat_bands: HeatBand[];
  heat_step_m: number; diff_colors: { added: string; removed: string; modified: string; unchanged: string };
  congestion: Record<string, number | boolean>;
  vertical: VerticalSettings;
  escape: EscapeSettings;
  response?: ResponseSettings;
  uncertainty?: UncertaintySettings;
  aset_rset?: { basis?: "arrival" | "strict"; min_margin_s: number; sample_step_m: number };
  rerouting?: { enabled: boolean; threshold_s: number; max_switches: number };
  agents?: AgentSettings;
}
// ---- Phase 5: agent-based simulation ------------------------------------
export interface AgentCategory {
  id: string; name: string; profile: string; speed_factor: Distribution; body_factor: number;
  extra_start_s: number; reroutes: boolean;
}
export interface ResponderTeam {
  id: string; name: string; count: number; category: string; from_destination: string; to_location: string; start_s: number;
}
export interface AgentSettings {
  dt_s: number; max_time_s: number; categories: Record<string, AgentCategory>; mix: Record<string, number>;
  location_mix: Record<string, Record<string, number>>; lane_width_m: number; personal_space_m: number;
  look_ahead_m: number; counterflow_weight: number; rerouting: boolean; reroute_threshold_s: number;
  max_reroutes: number; responders: ResponderTeam[]; sample_pre_movement: boolean; iterations: number;
  seed: number; frame_dt_s: number;
}
// ---- Phase 4 -------------------------------------------------------------
export interface Distribution {
  kind: "fixed" | "normal" | "lognormal" | "uniform" | "triangular";
  mean?: number | null; sd?: number | null; min?: number | null; max?: number | null; mode?: number | null;
}
export interface PreMovement { category: string; pre_movement_s: number; distribution: Distribution; basis: string }
export interface ResponseSettings {
  enabled: boolean; detection_s: number; alarm_s: number; pre_movement: PreMovement[];
  default_pre_movement_s: number; default_distribution: Distribution;
}
export interface UncertaintySettings {
  iterations: number; clearance_iterations: number; seed: number; speed_factor: Distribution;
  sample_pre_movement: boolean; people_variation_pct: number; percentiles: number[];
  sensitivity_speed_pct: number; sensitivity_pre_movement_pct: number; sensitivity_response_pct: number;
  sensitivity_people_pct: number;
}
export type HazardType = "thermal_radiation" | "toxic" | "flammable" | "overpressure" | "smoke_visibility";
export interface ImpairmentLimit {
  hazard_type: HazardType; value?: number | null; unit: string; basis?: string;
  toxic_mode?: "concentration" | "toxic_load"; toxic_load?: number | null; toxic_exponent_n?: number | null;
  exposure_time_s?: number | null;
}
export interface CoordinateMapping {
  units: "page" | "m"; origin_page: number[]; ref_file: number[]; rotation_deg: number; y_up: boolean; scale: number;
}
export interface HazardScenario {
  id: string; name: string; description: string; release_time_s: number; weather: string;
  wind_from_deg: number | null; wind_label: string; drawing_north_deg: number; time_dependent: boolean;
  destination_rule: "any_time" | "on_arrival"; footprints: any[]; limits: ImpairmentLimit[];
  mapping: CoordinateMapping; import_log: any[]; source_files: string[];
}
export interface CriteriaSet {
  id: string; name: string; basis: string; max_travel_time_s: number | null; max_distance_m: number | null;
  max_dead_end_m: number | null; max_common_path_m: number | null; min_independent_routes: number | null;
  min_route_width_m: number | null; min_door_width_m: number | null; allow_ladder: boolean; allow_upward_travel: boolean;
}
export interface VerticalSettings {
  ladder_use: "allowed" | "last_resort" | "not_allowed"; ladder_penalty_factor: number;
  ladder_direction: "both" | "down_only"; ladder_transfer_s: number; rise_tolerance_m: number;
}
export interface EscapeSettings {
  enabled: boolean; area_sample_step_m: number; area_grid_step_m: number; independence_merge_m: number;
  criteria_sets: CriteriaSet[]; area_category_criteria: Record<string, string>; default_criteria_id: string | null;
}
export interface ProjectInfo {
  name: string; facility: string; client: string; location: string; project_number: string; engineer: string; description: string;
}
export interface Project {
  id: string; info: ProjectInfo; created_at: string; updated_at: string; settings: Settings; active_drawing_id?: string | null;
  drawings?: Drawing[];
}
export interface Segment {
  seq: number; edge_id: string; kind: string; label: string; from_node: string; to_node: string; distance_m: number;
  plan_length_m: number; rise_m: number; speed_mps: number; walk_time_s: number; vertical_time_s: number;
  delay_s: number; delay_reasons: string[]; provisional: boolean; time_s: number;
}
export interface Alternative {
  rank: number; destination_id: string; destination_name: string; distance_m: number; travel_time_s: number;
  total_time_s: number; overlap_with_primary: number; edge_ids: string[]; path_coords: number[][]; provisional: boolean;
}
export interface RouteResult {
  location_id: string; name: string; personnel: number; category: string; level: string; profile: string;
  start_xy: number[]; status: string; flags: string[]; warnings: string[];
  destination_id?: string; destination_name?: string; destination_xy?: number[]; distance_m?: number;
  walk_time_s?: number; vertical_time_s?: number; route_delay_s?: number; pre_movement_s?: number;
  additional_delay_s?: number; travel_time_s?: number; total_time_s?: number; segments?: Segment[];
  path_coords?: number[][]; edge_ids?: string[]; access_leg_m?: number; alternatives: Alternative[];
  per_destination: { destination_id: string; name: string; category: string; reachable: boolean; distance_m?: number; travel_time_s?: number; total_time_s?: number }[];
  independent_routes: number; single_route_dependent: boolean; critical_edges: string[];
  pre_movement: { label: string; seconds: number }[];
  area_id?: string | null; escape?: EscapeMetrics; assessment?: Assessment;
}
export type Verdict = "pass" | "fail" | "review" | "not_assessed";
export interface CriteriaCheck {
  check: string; label: string; value: any; limit: any; unit: string; margin: number | null;
  result: "pass" | "fail" | "not_checked"; driver: string; detail: string;
}
export interface Assessment {
  verdict: Verdict; criteria_id: string | null; criteria_name: string | null; criteria_basis: string | null;
  criteria_source: string; checks: CriteriaCheck[]; reasons: string[]; parts?: { part: string; verdict: Verdict }[];
}
export interface SpofItem { kind: "node" | "segment"; id: string; type: string; label: string; used_by?: string[]; personnel?: number }
export interface EscapeMetrics {
  common_path_m: number | null; common_path_end?: string; common_path_ends_by?: string; node_independent_routes: number;
  single_points_of_failure: SpofItem[]; dead_end_m: number | null; dead_end_id?: string | null;
  vertical: { levels?: string[]; ascent_m?: number; descent_m?: number; stairs?: string[]; ladders?: string[]; vertical_time_s?: number };
  widths?: any;
}
export interface DeadEnd {
  id: string; junction: string; tip: string; length_m: number; segments: string[]; level: string;
  tip_xy: number[] | null; junction_xy: number[] | null; ends_at_door: boolean;
  occupied_by: { id: string; name: string; distance_to_junction_m: number }[];
}
export interface AreaResult {
  area_id: string; name: string; level: string; category: string; personnel: number; person_category: string;
  points_sampled: number; points_without_route: number; interior_points_beyond_snap: number; points_in_obstacles: number;
  points_without_clear_access?: number; no_clear_access_points?: number[][];
  problem?: string | null; worst_point: { xy: number[]; source: string; estimated_time_s: number; access_leg_m: number } | null;
  worst: RouteResult | null; locations: string[]; assessment: Assessment; personnel_counted_at?: string;
}
export interface EscapeAnalysis {
  definitions: Record<string, string>; criteria_sets: CriteriaSet[]; verdicts: Record<Verdict, number>;
  area_verdicts: Record<Verdict, number>; areas: AreaResult[]; dead_ends: DeadEnd[]; single_points_of_failure: SpofItem[];
}
export interface RunSummary {
  total_locations: number; total_personnel: number; total_destinations: number; available_destinations: number;
  valid_routes: number; no_route: number; average_time_s: number | null; max_time_s: number | null;
  max_distance_m: number | null; exceeding_criteria: number; single_route_dependent: number; provisional: number;
  personnel_without_route: number;
  verdict_pass?: number; verdict_fail?: number; verdict_review?: number; verdict_not_assessed?: number;
  areas?: number; area_fail?: number; dead_ends?: number; occupied_dead_ends?: number; single_points_of_failure?: number;
}
export interface CalcRun {
  id: string; kind: "calculation"; label: string; created_at: string; engine: { name: string; version: string };
  drawing: any; model_hash: string; calibration: Calibration; settings: Settings;
  overrides: { closed_edges: string[]; closed_nodes: string[]; unavailable_destinations: string[] };
  network: { nodes: number; segments_used: number; segments_excluded: Record<string, string>; proposed_segments_used: string[] };
  warnings: string[]; assumptions: string[]; summary: RunSummary; results: RouteResult[];
  drawing_check?: DrawingCheckGate;
  escape_analysis?: EscapeAnalysis | null;
  destinations?: { destination_id: string; name: string; assigned: number; capacity: number | null; over_capacity: boolean; assigned_from_areas?: number }[];
}
export interface HeatSegment { edge_id: string; level: string; points: number[][]; values: (number | null)[]; directed: boolean; provisional: boolean }
export interface Heatmap { category: string; bands: HeatBand[]; segments: HeatSegment[]; max_s: number | null; unreachable_samples: number; warnings: string[]; provisional?: boolean; destinations_excluded_inaccessible?: string[] }
export interface RunListItem { id: string; kind: string; created_at: string; drawing: any; summary: any; label: string; overrides: any }

// ---------------------------------------------------------------------------
// Drawing check (Phase 2)
// ---------------------------------------------------------------------------
export interface DrawingCheckGate {
  required: boolean; verified: boolean; model_version: number; verified_model_version?: number | null;
  verified_at?: string | null; verified_note?: string; status: "not_required" | "checked" | "not_checked";
}
export type IssueSeverity = "blocker" | "review" | "info";
export interface CheckIssue {
  id: string; kind: string; severity: IssueSeverity; message: string; element_ids: string[]; at?: number[] | null;
}
export interface StatusCounts {
  confirmed: number; proposed: number; rejected: number; proposed_by_confidence: { high: number; medium: number; low: number };
}
export interface Verification {
  drawing_check: DrawingCheckGate; can_verify: boolean; needs_acknowledgement: boolean; issues: CheckIssue[];
  issue_counts: Record<IssueSeverity, number>;
  components: { index: number; segments: number; length_m: number | null; has_destination: boolean; edge_ids: string[] }[];
  summary: Record<"edges" | "nodes" | "zones" | "locations" | "destinations", StatusCounts>;
  suggestions: { id: string; type: "location" | "destination"; name: string; x: number; y: number; confidence: number; band: string; reason: string }[];
  scale: { status: string; sources: any[]; issues: string[] } | null; reading: any; bands: Record<string, string>; version: number;
}
export interface BulkRequest {
  action: "accept" | "reject" | "reset"; kinds?: ("edges" | "zones" | "locations" | "destinations")[];
  min_confidence?: number | null; max_confidence?: number | null; rect?: number[] | null; ids?: string[] | null;
  only_proposed?: boolean; version?: number;
}
