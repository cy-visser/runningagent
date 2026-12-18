export type ProfileState = "none" | "needs_onboarding" | "ready";

/** Preferred part of the day to run / do strength training (profile run_time_of_day, strength_time_of_day). */
export type TimeOfDay = "morning" | "afternoon" | "evening";

export type MessageKind =
  | "checkin"
  | "trend"
  | "workout"
  | "audit"
  | "nutrition"
  | "chat";

export interface TrainingPeaksStatus {
  connected: boolean;
  tp_athlete_id?: string | null;
  tp_name?: string | null;
  updated_at?: string | null;
}

export interface NorthStarSummary {
  goal?: string | null;
  race_name?: string | null;
  race_date?: string | null;
}

export interface NextUnplannedGoalSummary {
  goal?: string | null;
  race_name?: string | null;
  kind?: "single" | "sub_goal" | "north_star" | null;
  window_start: string;
  window_end: string;
}

export interface PlannedGoalSummary {
  goal?: string | null;
  race_name?: string | null;
  kind?: "single" | "sub_goal" | "north_star" | null;
  block_start?: string | null;
  window_start: string;
  window_end: string;
  is_active: boolean;
}

export type Weekday = "Mon" | "Tue" | "Wed" | "Thu" | "Fri" | "Sat" | "Sun";
export type QualitySpacing = 1 | 2 | 3 | null;
export type PlanDefaultsSource = "training_log" | "volume_history" | "none";

export interface PlanHistoryDefaults {
  source: PlanDefaultsSource;
  window_start: string;
  window_end: string;
  active_weeks: number;
  run_days: Weekday[];
  long_run_day: Weekday | null;
  long_run_day_weeks: number;
  quality_days: Weekday[];
  quality_weeks: number;
  quality_spacing_days: QualitySpacing;
  quality_spacing_samples: number;
  strength_per_week: number;
  strength_avg: number | null;
  bike_per_week: number;
  bike_avg: number | null;
  peak_week_km: number | null;
  strength_time_of_day: "morning" | "afternoon" | "evening" | null;
}

export interface GoalTargetDefault {
  goal: string | null;
  race_name: string | null;
  race_date: string;
  distance_label: string | null;
  target_time: string | null;
  pr_time: string | null;
  suggested_pr: boolean | null;
}

export interface PlanBuilderDefaultsResponse {
  history: PlanHistoryDefaults;
  goal_targets: GoalTargetDefault[];
}

export type GoalMode = "single" | "plan" | "none";

export interface ProfileSummary {
  firstname: string;
  lastname: string;
  full_name: string;
  location?: string | null;
  goal_type: GoalMode;
  active_goal?: string | null;
  active_goal_kind?: "single" | "sub_goal" | "north_star" | null;
  active_goal_planned?: boolean;
  has_active_race_goal?: boolean;
  active_race_name?: string | null;
  active_start_date?: string | null;
  active_date?: string | null;
  weeks_remaining?: number | null;
  north_star?: NorthStarSummary | null;
  /** First upcoming unplanned goal with its computed Build Plan window, or null when none. */
  next_unplanned_goal?: NextUnplannedGoalSummary | null;
  /** Upcoming planned goal blocks (race order) available for Update / Delete in Build Plan. */
  planned_goals?: PlannedGoalSummary[];
  /** At least one upcoming goal and every upcoming goal is planned (Build Plan defaults to a custom block). */
  all_goals_planned?: boolean;
}

export interface MeResponse {
  email: string;
  runner_id: string | null;
  display_name: string;
  initials: string;
  profile_state: ProfileState;
  tp: TrainingPeaksStatus;
  summary: ProfileSummary | null;
}

export interface SubGoal {
  goal: string;
  race_name?: string | null;
  start_date: string;
  race_date: string;
  result?: string | null;
  /** Its training plan is already in TrainingPeaks. */
  planned?: boolean | null;
}

export interface NorthStarGoal {
  goal: string;
  race_name?: string | null;
  start_date?: string | null;
  race_date: string;
  planned?: boolean | null;
}

export type PersonalRecordKey =
  | "5k"
  | "10k"
  | "10_mile"
  | "half_marathon"
  | "marathon";

export interface PersonalRecord {
  time: string;
  time_s?: number | null;
  date?: string | null;
}

export type PersonalRecords = Partial<
  Record<PersonalRecordKey, PersonalRecord | null>
>;

export type ShoeSlotKey = "easy" | "tempo" | "interval" | "long_run" | "race";

export type ShoeRotation = Partial<Record<ShoeSlotKey, string | null>>;

export interface RunnerProfile {
  firstname?: string | null;
  lastname?: string | null;
  email?: string | null;
  age?: string | null;
  height?: string | null;
  weight?: string | null;
  location?: string | null;
  goal_type?: GoalMode | null;
  training_goal?: string | null;
  timeline?: string | null;
  goal_set_date?: string | null;
  /** Single goal: its training plan is already in TrainingPeaks. */
  planned?: boolean | null;
  north_star?: NorthStarGoal | null;
  sub_goals?: SubGoal[] | null;
  personal_records?: PersonalRecords | null;
  injuries?: string | null;
  run_time_of_day?: TimeOfDay | null;
  strength_time_of_day?: TimeOfDay | null;
  shoe_rotation?: ShoeRotation | null;
}

export interface ProfileResponse {
  runner_id: string;
  profile_state: ProfileState;
  tp: TrainingPeaksStatus;
  profile: RunnerProfile;
  summary?: ProfileSummary | null;
}

export interface ProfileUpdatePayload {
  age?: string | null;
  height?: string | null;
  weight?: string | null;
  location?: string | null;
  goal_type: GoalMode;
  training_goal?: string | null;
  timeline?: string | null;
  planned?: boolean;
  north_star?: NorthStarGoal | null;
  sub_goals: Array<{
    goal: string;
    race_name?: string | null;
    start_date: string;
    race_date: string;
    planned?: boolean;
  }>;
  personal_records?: PersonalRecords | null;
  injuries?: string | null;
  run_time_of_day?: TimeOfDay | null;
  strength_time_of_day?: TimeOfDay | null;
  shoe_rotation?: ShoeRotation | null;
}

export interface CheckinPmcPoint {
  date: string;
  ctl: number;
  atl: number;
  tsb: number;
}

export interface CheckinWeekItem {
  week: string | null;
  date_range?: string | null;
  km: number;
  tss: number;
  easy: number;
  quality: number;
  growth_pct?: number | null;
  partial: boolean;
  in_progress?: boolean;
  aerobic_ef?: number | null;
  ef_confounded?: boolean;
  ef_confound_reason?: string | null;
}

export interface CheckinDriver {
  driver: string;
  evidence: string;
  implied: string;
}

export interface CheckinProjection {
  goal_label?: string | null;
  status: "ready" | "insufficient_data";
  estimate_s?: number | null;
  goal_s?: number | null;
  gap_s?: number | null;
  met_count?: number;
  total_categories?: number;
  anchor_summary?: string | null;
  readiness?: string | null;
  drivers?: CheckinDriver[];
}

export interface CheckinRecoveryPoint {
  date: string;
  hrv?: number | null;
  rhr?: number | null;
  sleep_h?: number | null;
}

export interface CheckinReportData {
  version: number;
  window: { start: string | null; end: string | null };
  ctl: {
    current: number;
    target: number;
    range: [number, number];
    pct: number;
    weeks_remaining?: number | null;
    required_ramp?: number | null;
    phase?: string | null;
    pre_taper_ctl?: number | null;
    atl: number;
    tsb: number;
  };
  layoff?: { days: number; resumed: string } | null;
  pmc: CheckinPmcPoint[];
  projection?: CheckinProjection | null;
  weeks: CheckinWeekItem[];
  recovery?: {
    sleep_avg_h?: number | null;
    hrv_latest?: number | null;
    rhr_latest?: number | null;
    series: CheckinRecoveryPoint[];
  } | null;
  lt?: CheckinLtPaces | null;
  dynamics?: CheckinRunningDynamics | null;
}

export interface LateRunDrift {
  scope: string;
  speed_delta_pct?: number | null;
  gct_delta_ms?: number | null;
  cadence_delta?: number | null;
  stride_delta_pct?: number | null;
  vr_delta_pp?: number | null;
  fatigue_flag: boolean;
}

export interface LateFadeFlaggedRun {
  date?: string | null;
  title: string;
  scope: string;
  gct_delta_ms?: number | null;
  vr_delta_pp?: number | null;
  cadence_delta?: number | null;
  stride_delta_pct?: number | null;
  speed_delta_pct?: number | null;
}

export interface LateFadeSummary {
  checked: number;
  faded: number;
  median_gct_delta_ms?: number | null;
  median_vr_delta_pp?: number | null;
  flagged_runs: LateFadeFlaggedRun[];
}

/** Pace-matched 4-week running form vs prior 4 weeks + recent 14d late-run fatigue. */
export interface CheckinRunningDynamics {
  ref_pace_s?: number | null;
  gct_ms?: number | null;
  gct_prev_ms?: number | null;
  vert_ratio_pct?: number | null;
  vert_ratio_prev_pct?: number | null;
  vert_osc_cm?: number | null;
  cadence_spm?: number | null;
  stride_m?: number | null;
  late_fade?: LateFadeSummary | null;
}

/** Strictly interpolated pace (s/km) at LT1 (top of zone 2) / LT2 (LTHR): current 4-week fit vs previous 4 weeks. */
export interface CheckinLtPaces {
  lt1_pace_s?: number | null;
  lt2_pace_s?: number | null;
  lt1_prev_s?: number | null;
  lt2_prev_s?: number | null;
  lt1_hr?: number | null;
  lthr?: number | null;
  layoff_days?: number | null;
}

export interface TrendWeekPoint {
  week: string | null;
  complete: boolean;
  km: number;
  tss: number;
  runs: number;
  quality: number;
  long_km: number;
  ctl?: number | null;
  tsb?: number | null;
  hrv?: number | null;
  hrv_delta_pct?: number | null;
  rhr?: number | null;
  rhr_delta?: number | null;
  sleep_h?: number | null;
  is_layoff?: boolean;
  aerobic_ef?: number | null;
  ef_confounded?: boolean;
  ef_confound_reason?: string | null;
  lt1_pace_s?: number | null;
  lt2_pace_s?: number | null;
  key_decoupling?: number | null;
  /** Rolling 4-week pace-normalized running dynamics @ fixed easy reference pace. */
  rd_gct_ms?: number | null;
  rd_vert_ratio_pct?: number | null;
  rd_vert_osc_cm?: number | null;
  rd_cadence?: number | null;
  rd_stride_m?: number | null;
  rd_fade_runs?: number;
  rd_fade_checked?: number;
}

export interface TrendProgressBasis {
  mode: "window" | "post_layoff" | string;
  since?: string | null;
  layoff_days?: number | null;
}

export interface TrendProgressItem {
  label?: string | null;
  first?: string | null;
  latest?: string | null;
  best?: string | null;
  change?: string | null;
  arrow?: string | null;
  higher_is_better?: boolean;
}

export interface TrendLevelItem {
  level: number;
  weeks: number;
  streak: number;
  tolerated_share: number;
  hrv_delta_pct?: number | null;
  rhr_delta?: number | null;
  rpe?: number | null;
  proven: boolean;
}

export interface TrendTargetItem {
  target: number;
  status?: string | null;
  /** km/week above the current level (0 when already there). */
  gap_km: number;
}

export interface TrendProjection {
  status: "ready" | "insufficient_data";
  estimate_s?: number | null;
  goal_s?: number | null;
  gap_s?: number | null;
  met_count?: number;
  total_categories?: number;
  anchor_summary?: string | null;
}

export interface TrendGoal {
  training_goal?: string | null;
  label?: string | null;
  kind?: "single" | "sub_goal" | "north_star" | string | null;
  race_date?: string | null;
  weeks_to_race?: number | null;
  before_start?: boolean;
  goal_s?: number | null;
  projection?: TrendProjection | null;
  ctl: {
    current?: number | null;
    target_peak: number;
    range: [number, number];
    required_ramp?: number | null;
    phase?: string | null;
    plan: { week: string; ctl: number }[];
  };
}

export interface TrendNorthStar {
  training_goal: string;
  label?: string | null;
  race_name?: string | null;
  race_date?: string | null;
  weeks_to_race?: number | null;
  target_s?: number | null;
  ctl_range: [number, number];
}

export interface TrendPaceRow {
  name: string;
  pace: string;
}

export interface TrendDynamicsBand {
  band: string;
  minutes: number;
  pace_s: number;
  cadence?: number | null;
  stride_m?: number | null;
  gct_ms?: number | null;
  vert_osc_cm?: number | null;
  vert_ratio_pct?: number | null;
}

export interface TrendSpeedModulation {
  from_band: string;
  to_band: string;
  speed_gain_pct: number;
  cadence_from: number;
  cadence_to: number;
  cadence_share_pct: number;
  stride_from_m: number;
  stride_to_m: number;
  stride_share_pct: number;
}

export interface TrendDynamicsSummary {
  ref_pace_s?: number | null;
  bands?: TrendDynamicsBand[];
  speed_modulation?: TrendSpeedModulation | null;
  late_fade?: LateFadeSummary | null;
}

export interface TrendReportData {
  version: number;
  window: { start: string | null; end: string | null };
  weeks: TrendWeekPoint[];
  progress: TrendProgressItem[];
  progress_basis?: TrendProgressBasis | null;
  levels: TrendLevelItem[];
  outlook: {
    proven_km?: number | null;
    max_km: number;
    current_km: number;
    targets: TrendTargetItem[];
  };
  key_run_label?: string | null;
  goal?: TrendGoal | null;
  north_star?: TrendNorthStar | null;
  paces?: TrendPaceRow[];
  paces_note?: string | null;
  dynamics?: TrendDynamicsSummary | null;
}

export type AuditSessionCategory =
  | "easy"
  | "quality"
  | "bike"
  | "strength"
  | "other";

export interface AuditSession {
  date: string | null;
  time?: string | null;
  sport: string;
  title: string;
  category: AuditSessionCategory;
  km: number;
  minutes: number;
  tss: number;
  completed: boolean;
  description?: string | null;
}

export interface AuditWeek {
  week: string | null;
  date_range?: string | null;
  km: number;
  tss: number;
  easy: number;
  quality: number;
  bike: number;
  strength: number;
  long_run?: string | null;
  /** Running km change vs the previous week (fact; no coded limit). */
  vs_prior_pct?: number | null;
  notes: string[];
  sessions: AuditSession[];
}

export interface AuditReportData {
  version: number;
  window: { start: string | null; end: string | null };
  weeks: AuditWeek[];
}

/** One headline metric of the workout banner (pre-formatted by the backend). */
export interface WorkoutTile {
  key: string;
  label: string;
  value: string;
  unit?: string;
  sub?: string | null;
}

export interface WorkoutHrZone {
  label: string;
  name: string;
  pct: number;
  seconds: number;
}

export interface WorkoutReadiness {
  key: "hrv" | "rhr" | "sleep" | string;
  label: string;
  value: number;
  unit: string;
  date?: string | null;
  direction?: "up" | "down" | "flat" | null;
  tone?: "emerald" | "amber" | "rose" | "slate";
  note?: string | null;
}

export interface WorkoutRunningDynamics {
  cadence_spm?: number | null;
  stride_m?: number | null;
  gct_ms?: number | null;
  vert_osc_cm?: number | null;
  vert_ratio_pct?: number | null;
  gct_balance_pct?: number | null;
  late_drift?: LateRunDrift | null;
}

/** Session-overview banner payload (mirrors `features/workout_analysis/helpers/web_report.py`). */
export interface WorkoutReportData {
  version: number;
  workout_id: string;
  title: string;
  sport: string;
  sport_family: "run" | "bike";
  date: string | null;
  start_time?: string | null;
  location?: string | null;
  structured?: boolean;
  tiles: WorkoutTile[];
  running_dynamics?: WorkoutRunningDynamics | null;
  elevation?: {
    gain_m?: number | null;
    loss_m?: number | null;
    /** [[km, metres], ...] */
    profile?: Array<[number, number]> | null;
  } | null;
  hr_zones?: WorkoutHrZone[] | null;
  weather?: {
    temp_c?: number | null;
    feels_like_c?: number | null;
    humidity?: number | null;
    wind_kmh?: number | null;
  } | null;
  readiness?: WorkoutReadiness[] | null;
  other_sessions?: Array<{ id: string; title: string; sport: string }>;
}

export type ReportEnvelope =
  | { kind: "checkin"; data: CheckinReportData }
  | { kind: "trend"; data: TrendReportData }
  | { kind: "audit"; data: AuditReportData }
  | { kind: "workout"; data: WorkoutReportData };

export interface ToolChip {
  name: string;
  label: string;
  state: "start" | "done";
}

/**
 * Structured dashboard feature action (mirrors `webapp/backend/app/quick_actions.py`).
 * The agent runs the skill + data tool directly; only typed chat goes through LLM routing.
 */
export type QuickAction =
  | { skill: "check-in-report" }
  | { skill: "trend-analysis"; weeks?: number }
  | { skill: "plan-audit"; start_date?: string; end_date?: string }
  | { skill: "workout-analysis"; date_str?: string; sport?: "run" | "bike" }
  | { skill: "workout-creator"; staged_id: string }
  | { skill: "plan-builder:intake"; start_date?: string; end_date?: string; mode?: "new" | "overhaul" }
  | { skill: "plan-builder:delete"; start_date: string; end_date: string; delete_events?: boolean }
  | { skill: "plan-builder:apply"; staged_id: string; week: number };

/** One proposed workout / note / race-event change staged by the coach (mirrors `helpers/staged_changes.py`). */
export interface StagedChange {
  kind: "workout" | "note" | "event";
  action: "create" | "update" | "delete";
  date: string;
  title: string;
  name?: string;
  sport?: string;
  replaces_title?: string | null;
  workout_id?: string | null;
  event_id?: string | null;
  event_type?: string | null;
  race_type_duration?: string | null;
  priority?: "A" | "B" | "C" | string | null;
  goal_time?: string | null;
  goal_place?: number | null;
  goal_pr?: boolean | null;
  distance_km?: number | null;
  duration_minutes?: number | null;
  tss_planned?: number | null;
  description?: string;
  /** Compact workout-builder summary, e.g. "15' WU · 5× (12' @ 4:25–4:35/km / 2' rec) · 10' CD". */
  structure_summary?: string | null;
  /** First line of the description (the coach's, or the kept workout's) when there is no builder. */
  description_summary?: string | null;
  /** Planned values of the workout an update replaces or a delete removes (the "Current workout" column). */
  replaces?: StagedWorkoutSnapshot | null;
}

/** Planned values of an existing TrainingPeaks workout. */
export interface StagedWorkoutSnapshot {
  title?: string | null;
  date?: string | null;
  sport?: string | null;
  distance_km?: number | null;
  duration_minutes?: number | null;
  tss_planned?: number | null;
  /** Builder summary of the current workout, when TrainingPeaks has one. */
  structure_summary?: string | null;
  /** First line of the current workout's description. */
  description_summary?: string | null;
}

/** Staged set shown with the "Update TrainingPeaks" button. */
export interface StagedChanges {
  staged_id: string;
  changes: StagedChange[];
}

/** Outcome of applying a staged set (marks its card as applied). */
export interface AppliedChanges {
  staged_id: string;
  applied: number;
  failed: number;
}

export type PlanRowAction = "create" | "update" | "delete" | "keep";

/** One dated session of a staged training plan (mirrors `features/plan_builder/helpers/web_payload.py`). */
export interface PlanSessionRow {
  date: string;
  day: string;
  sport: string;
  category?: AuditSessionCategory | null;
  action: PlanRowAction;
  title: string;
  code?: string | null;
  distance_km?: number | null;
  duration_minutes?: number | null;
  tss_planned?: number | null;
  summary?: string | null;
  /** Strength sessions: the main-set exercises ("Back squat 4x5", ...) and the load / rest line. */
  exercises?: string[] | null;
  load?: string | null;
  /** "HH:MM" when the session is timed (am / mid / pm code or the runner's training times on a double day). */
  time?: string | null;
}

export interface PlanWeekCounts {
  create: number;
  update: number;
  delete: number;
  keep: number;
}

export interface PlanWeek {
  week: number;
  start: string;
  phase: string;
  focus?: string | null;
  run_km?: number | null;
  bike_minutes?: number | null;
  strength_sessions?: number | null;
  tss?: number | null;
  counts?: PlanWeekCounts | null;
  rows: PlanSessionRow[];
}

/** Staged TrainingPeaks Calendar Event attached to a training plan. */
export interface PlanEventRow {
  date: string;
  name: string;
  action: PlanRowAction;
  event_id?: string | null;
  event_type?: string | null;
  race_type_duration?: string | null;
  distance_km?: number | null;
  priority?: "A" | "B" | "C" | string | null;
  goal_time?: string | null;
  goal_place?: number | null;
  goal_pr?: boolean | null;
  summary?: string | null;
}

/** Staged training plan shown with the "Apply to TrainingPeaks" button (state `staged_training_plan`). */
export interface StagedTrainingPlan {
  version: number;
  staged_id: string;
  title: string;
  mode?: "new" | "overhaul" | "delete" | string;
  start_date: string;
  end_date: string;
  totals: PlanWeekCounts & { weeks: number; sessions: number; events?: number };
  weeks: PlanWeek[];
  events?: PlanEventRow[];
  /** Goal labels marked `planned=false` once a `mode="delete"` plan finishes deleting. */
  unmarks_goals?: string[];
}

/** Progress of the week-by-week apply (state `applied_training_plan`, updated after every week). */
export interface AppliedTrainingPlan {
  staged_id: string;
  total_weeks: number;
  weeks_done: number[];
  created: number;
  updated: number;
  deleted: number;
  deleted_events?: number;
  failed: number;
  failed_weeks: number[];
  done: boolean;
}

export interface TokenUsageStep {
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  model?: string;
}

export interface TokenUsage {
  input_tokens: number;
  cached_tokens: number;
  output_tokens: number;
  calls: number;
  steps?: TokenUsageStep[];
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  kind: MessageKind;
  timestamp?: number | string | null;
  streaming?: boolean;
  thinking?: boolean;
  tools?: ToolChip[];
  report?: ReportEnvelope | null;
  schedule?: AuditReportData | null;
  staged?: StagedChanges | null;
  plan?: StagedTrainingPlan | null;
  usage?: TokenUsage | null;
  error?: string | null;
}

export interface SessionResponse {
  session_id: string | null;
  messages: ChatMessage[];
}

export interface ConnectTpResponse {
  runner_id: string;
  profile_state: ProfileState;
  tp: {
    connected: boolean;
    tp_athlete_id: string;
    tp_name?: string | null;
  };
}

export interface ChatStreamHandlers {
  onSession?: (sessionId: string) => void;
  onStatus?: (phase: string) => void;
  onTool?: (chip: ToolChip) => void;
  onDelta?: (text: string) => void;
  onReport?: (report: ReportEnvelope) => void;
  onSchedule?: (schedule: AuditReportData) => void;
  onStaged?: (staged: StagedChanges) => void;
  onApplied?: (applied: AppliedChanges) => void;
  onPlanStaged?: (plan: StagedTrainingPlan) => void;
  onPlanApplied?: (applied: AppliedTrainingPlan) => void;
  onMessage?: (payload: { text: string; kind: MessageKind }) => void;
  onUsage?: (usage: TokenUsage) => void;
  onError?: (message: string) => void;
  onDone?: (sessionId: string) => void;
}

export interface RacePredictorActiveGoal {
  kind?: "single" | "sub_goal" | "north_star" | null;
  training_goal?: string | null;
  race_name?: string | null;
  race_date?: string | null;
  start_date?: string | null;
  goal_label?: string | null;
  planned?: boolean;
  before_start?: boolean;
  weeks_remaining?: number | null;
  sub_goal_step?: number | null;
  sub_goal_total?: number | null;
}

export interface RacePredictorNorthStar {
  training_goal?: string | null;
  goal_label?: string | null;
  race_name?: string | null;
  race_date?: string | null;
  target_s?: number | null;
}

export interface RacePredictorCategory {
  key: "volume" | "consistency" | "long_run" | "threshold" | "specific" | string;
  label: string;
  color: string;
  current: number;
  target: number;
  unit: string;
  display: string;
  detail: string;
  pct: number;
  met: boolean;
}

export interface RacePredictorEffortSummary {
  current_ef?: number | null;
  baseline_ef?: number | null;
  delta_pct?: number | null;
  direction: "up" | "flat" | "down";
  held_reason?: string | null;
  label: string;
}

export interface RacePredictorTimelinePoint {
  week_index: number;
  week_label: string;
  week_start: string;
  week_end: string;
  estimate_s?: number | null;
  pace_s_per_km?: number | null;
  km: number;
  runs: number;
  ef?: number | null;
  ef_delta_pct?: number | null;
  met_count?: number | null;
  is_taper: boolean;
  is_current: boolean;
  is_future: boolean;
  held: boolean;
  status: string;
}

export interface RacePredictorSessionAudit {
  workout_id: string;
  date: string;
  title: string;
  kind: string;
  distance_km: number;
  ef?: number | null;
  tier?: string | null;
  used: boolean;
  categories: string[];
  detail: string;
}

export interface RacePredictorProjection {
  status: "ready" | "insufficient_data";
  goal_label?: string | null;
  estimate_s?: number | null;
  pace_s_per_km?: number | null;
  goal_s?: number | null;
  gap_s?: number | null;
  unlocked_by?: "categories" | "direct_race" | "taper_hold" | null;
  anchor_summary?: string | null;
  targets_source?: string | null;
  window_weeks: number;
  effective_start?: string | null;
  layoff_days?: number | null;
  met_count: number;
  total_categories: number;
  categories: RacePredictorCategory[];
  effort_summary?: RacePredictorEffortSummary | null;
  timeline: RacePredictorTimelinePoint[];
  taper_weeks: number;
  readiness?: string | null;
  sessions_used_count: number;
  sessions_audit: RacePredictorSessionAudit[];
  drivers: CheckinDriver[];
}

export interface RacePredictorTriggerWorkout {
  workout_id: string;
  date: string;
  title: string;
  quality_km: number;
}

export interface RaceProjectionCacheDoc {
  version: number;
  updated_at: string;
  as_of_date: string;
  trigger: string;
  trigger_workout?: RacePredictorTriggerWorkout | null;
  goal_key: string;
  status: "ready" | "insufficient_data";
  active_goal: RacePredictorActiveGoal;
  north_star?: RacePredictorNorthStar | null;
  window_weeks: number;
  key_sessions_count: number;
  projection?: RacePredictorProjection | null;
}

export type RacePredictorStatus =
  | "ready"
  | "no_goal"
  | "insufficient_data"
  | "tp_not_connected";

export interface RacePredictorResponse {
  status: RacePredictorStatus;
  reason?: string | null;
  tp_connected: boolean;
  cached: boolean;
  active_goal?: RacePredictorActiveGoal | null;
  data?: RaceProjectionCacheDoc | null;
}

export interface YearReviewRacePin {
  date: string;
  name: string;
  short_label: string;
  duration_s?: number | null;
  is_pr: boolean;
  badge: string;
}

export interface YearReviewRace {
  date: string;
  workout_id?: string | null;
  name: string;
  badge: string;
  priority?: string | null;
  short_label: string;
  distance_label?: string | null;
  distance_km?: number | null;
  duration_s?: number | null;
  pace_s?: number | null;
  avg_hr?: number | null;
  pct_lthr?: number | null;
  pa_hr?: number | null;
  ctl?: number | null;
  is_pr: boolean;
  goal_text?: string | null;
  goal_gap_s?: number | null;
  note?: string | null;
}

export interface YearReviewKpis {
  total_run_km: number;
  avg_weekly_run_km: number;
  total_runs: number;
  total_workouts: number;
  total_hours: number;
  run_hours: number;
  bike_hours: number;
  strength_hours: number;
  ctl_start?: number | null;
  ctl_end?: number | null;
  ctl_delta?: number | null;
  ctl_delta_pct?: number | null;
  ctl_peak?: number | null;
  ctl_peak_date?: string | null;
  total_tss: number;
  active_weeks: number;
  total_weeks: number;
  active_weeks_pct: number;
  longest_streak_weeks: number;
  peak_week_km?: number | null;
  peak_week_date?: string | null;
}

export interface YearReviewMonthPoint {
  month: string;
  label: string;
  km: number;
  runs: number;
  hours: number;
  tss: number;
  ctl?: number | null;
  ctl_peak_date?: string | null;
  partial: boolean;
  future?: boolean;
  races: YearReviewRacePin[];
}

export interface YearReviewWeekPoint {
  week: string;
  km: number;
  runs: number;
  sessions: number;
  tss: number;
  long_km: number;
  ctl?: number | null;
  ctl_peak_date?: string | null;
  partial: boolean;
  races: YearReviewRacePin[];
}

export interface YearReviewFitnessShiftItem {
  key: string;
  label: string;
  start: string;
  latest: string;
  delta: string;
  arrow: string;
  verdict: "improving" | "stable" | "declining";
}

export interface YearReviewPeak {
  pr_type: string;
  distance: string;
  time_s: number;
  time: string;
  pace_s: number;
  pace: string;
  date?: string | null;
  workout_id?: string | null;
  workout_title?: string | null;
  all_time_pr: boolean;
  profile_pr_time?: string | null;
  profile_pr_date?: string | null;
}

export interface YearReviewMilestones {
  longest_run?: { km: number; date: string; title: string } | null;
  peak_week?: { km: number; date: string } | null;
  peak_month?: { km: number; label: string; month: string } | null;
}

export interface YearReviewSportMixItem {
  key: "running" | "cycling" | "strength" | "other" | string;
  label: string;
  hours: number;
  sessions: number;
  pct: number;
}

export interface YearReviewMix {
  sports: YearReviewSportMixItem[];
  run_breakdown: {
    easy_pct: number;
    quality_pct: number;
    long_race_pct: number;
    easy_runs: number;
    quality_runs: number;
    long_race_runs: number;
  };
}

export interface YearReviewHeatmapDay {
  date: string;
  km: number;
  /** -1 = out-of-year padding, -2 = future day remaining in current year, 0..4 = volume bucket */
  level: number;
  is_race: boolean;
  race_name?: string | null;
}

export interface YearReviewHeatmap {
  weeks: Array<{ week: string; days: YearReviewHeatmapDay[] }>;
  run_days: number;
  longest_streak_weeks: number;
}

export interface YearReviewSummaryItem {
  year: number;
  total_run_km?: number | null;
  total_workouts?: number | null;
  races_count?: number | null;
  is_complete: boolean;
  as_of_date?: string | null;
}

export interface YearReviewData {
  version: number;
  year: number;
  is_complete: boolean;
  updated_at: string;
  as_of_date: string;
  last_computed_date?: string | null;
  sync_mode?: "full" | "incremental" | "cached" | string;
  runner_name: string;
  window: { start: string | null; end: string | null; year_end?: string | null; weeks: number };
  coverage: {
    total_workouts: number;
    total_runs: number;
    analyzed_runs: number;
    training_log_start?: string | null;
    training_log_end?: string | null;
  };
  kpis: YearReviewKpis;
  monthly: YearReviewMonthPoint[];
  weekly: YearReviewWeekPoint[];
  races: YearReviewRace[];
  fitness_shift: YearReviewFitnessShiftItem[];
  peaks: YearReviewPeak[];
  milestones: YearReviewMilestones;
  mix: YearReviewMix;
  heatmap: YearReviewHeatmap;
}

export type YearReviewStatus = "ready" | "empty" | "no_profile" | "tp_not_connected";
export type YearReviewRefreshMode = "incremental" | "full";

export interface YearReviewResponse {
  status: YearReviewStatus;
  year?: number;
  available_years?: YearReviewSummaryItem[];
  tp_connected: boolean;
  cached: boolean;
  data?: YearReviewData | null;
}
