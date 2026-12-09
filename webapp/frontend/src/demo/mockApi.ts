import type {
  ChatMessage,
  ChatStreamHandlers,
  ConnectTpResponse,
  MeResponse,
  ProfileResponse,
  ProfileUpdatePayload,
  RacePredictorResponse,
  SessionResponse,
  YearReviewResponse,
} from "../shared/types";
import {
  DEMO_AUDIT_DATA,
  DEMO_AUDIT_MARKDOWN,
  DEMO_BLOCK_OPENER,
  DEMO_CHECKIN_DATA,
  DEMO_CHECKIN_MARKDOWN,
  DEMO_ME_ONBOARDING,
  DEMO_ME_READY,
  DEMO_PLAN,
  DEMO_PLAN_MARKDOWN,
  DEMO_PROFILE_RESPONSE,
  DEMO_RACE_PREDICTOR_RESPONSE,
  DEMO_TREND_DATA,
  DEMO_TREND_MARKDOWN,
  DEMO_WORKOUT_DATA,
  DEMO_WORKOUT_MARKDOWN,
  DEMO_YEAR_REVIEW_RESPONSE,
} from "./fixtures";

function currentDemoPreset(): string {
  if (typeof window === "undefined") return "ready";
  const params = new URLSearchParams(window.location.search);
  return params.get("view") || "ready";
}

let demoMeState: MeResponse | null = null;
let demoProfileState: ProfileResponse = structuredClone(DEMO_PROFILE_RESPONSE);
let demoPredictorState: RacePredictorResponse = structuredClone(DEMO_RACE_PREDICTOR_RESPONSE);
let demoYearReviewState: YearReviewResponse = structuredClone(DEMO_YEAR_REVIEW_RESPONSE);

function ensureDemoState(): MeResponse {
  if (!demoMeState) {
    const preset = currentDemoPreset();
    demoMeState = structuredClone(
      preset === "onboarding" ? DEMO_ME_ONBOARDING : DEMO_ME_READY,
    );
  }
  return demoMeState;
}

export async function demoFetchMe(): Promise<MeResponse> {
  return structuredClone(ensureDemoState());
}

export async function demoFetchProfile(): Promise<ProfileResponse> {
  return structuredClone(demoProfileState);
}

export async function demoUpdateProfile(
  payload: ProfileUpdatePayload,
): Promise<ProfileResponse> {
  const updated = structuredClone(demoProfileState);
  updated.profile.age = payload.age ?? null;
  updated.profile.height = payload.height ?? null;
  updated.profile.weight = payload.weight ?? null;
  updated.profile.location = payload.location ?? null;
  updated.profile.goal_type = payload.goal_type;
  updated.profile.personal_records = payload.personal_records ?? null;
  updated.profile.injuries = payload.injuries ?? null;
  updated.profile.run_time_of_day = payload.run_time_of_day ?? null;
  updated.profile.strength_time_of_day = payload.strength_time_of_day ?? null;
  updated.profile.shoe_rotation = payload.shoe_rotation ?? null;

  if (payload.goal_type === "none") {
    updated.profile.training_goal = null;
    updated.profile.timeline = null;
    updated.profile.planned = false;
    updated.profile.north_star = null;
    updated.profile.sub_goals = [];
    if (updated.summary) {
      updated.summary.goal_type = "none";
      updated.summary.active_goal = null;
      updated.summary.active_goal_kind = null;
      updated.summary.active_goal_planned = false;
      updated.summary.has_active_race_goal = false;
      updated.summary.active_race_name = null;
      updated.summary.active_date = null;
      updated.summary.weeks_remaining = null;
      updated.summary.north_star = null;
      updated.summary.all_goals_planned = false;
    }
    demoPredictorState = {
      status: "no_goal",
      reason: "no_goal",
      tp_connected: true,
      cached: false,
      active_goal: null,
      data: null,
    };
  } else if (payload.goal_type === "single") {
    updated.profile.training_goal = payload.training_goal ?? null;
    updated.profile.timeline = payload.timeline ?? null;
    updated.profile.planned = payload.planned ?? false;
    updated.profile.north_star = null;
    updated.profile.sub_goals = [];
    if (updated.summary) {
      updated.summary.goal_type = "single";
      updated.summary.active_goal = payload.training_goal ?? null;
      updated.summary.active_goal_kind = "single";
      updated.summary.active_goal_planned = Boolean(payload.planned);
      updated.summary.has_active_race_goal = Boolean(payload.training_goal);
      updated.summary.active_date = payload.timeline ?? null;
      updated.summary.north_star = null;
    }
    demoPredictorState = structuredClone(DEMO_RACE_PREDICTOR_RESPONSE);
    demoPredictorState.active_goal = {
      kind: "single",
      training_goal: payload.training_goal ?? null,
      race_date: payload.timeline ?? null,
      planned: Boolean(payload.planned),
      goal_label: "Half Marathon",
    };
    if (demoPredictorState.data) {
      demoPredictorState.data.active_goal = demoPredictorState.active_goal;
      demoPredictorState.data.north_star = null;
    }
  } else {
    updated.profile.north_star = payload.north_star ?? null;
    updated.profile.sub_goals = payload.sub_goals.map((sg) => ({
      ...sg,
      result: null,
    }));
    if (updated.summary && payload.north_star) {
      updated.summary.goal_type = "plan";
      updated.summary.north_star = {
        goal: payload.north_star.goal,
        race_name: payload.north_star.race_name,
        race_date: payload.north_star.race_date,
      };
      if (payload.sub_goals.length > 0) {
        updated.summary.active_goal = payload.sub_goals[0].goal;
        updated.summary.active_goal_kind = "sub_goal";
        updated.summary.active_goal_planned = Boolean(payload.sub_goals[0].planned);
        updated.summary.has_active_race_goal = true;
        updated.summary.active_race_name = payload.sub_goals[0].race_name ?? null;
        updated.summary.active_date = payload.sub_goals[0].race_date;
      }
    }
    demoPredictorState = structuredClone(DEMO_RACE_PREDICTOR_RESPONSE);
  }
  demoProfileState = updated;
  if (demoMeState) {
    demoMeState.summary = updated.summary ?? demoMeState.summary;
    demoMeState.profile_state = "ready";
  }
  return structuredClone(updated);
}

export async function demoFetchRacePredictor(): Promise<RacePredictorResponse> {
  return structuredClone(demoPredictorState);
}

export async function demoRefreshRacePredictor(): Promise<RacePredictorResponse> {
  await new Promise((r) => setTimeout(r, 250));
  const next = structuredClone(demoPredictorState);
  next.cached = false;
  if (next.data) {
    next.data.updated_at = new Date().toISOString();
    next.data.trigger = "manual_refresh";
  }
  demoPredictorState = next;
  return structuredClone(next);
}

export async function demoFetchYearReview(year?: number): Promise<YearReviewResponse> {
  const target = year ?? 2026;
  const base = structuredClone(demoYearReviewState);
  if (target === 2026 || !base.data) {
    return base;
  }
  const summary = base.available_years?.find((y) => y.year === target);
  const km = summary?.total_run_km ?? 1800;
  const scale = km / 2486;
  base.year = target;
  base.cached = true;
  base.data.year = target;
  base.data.is_complete = true;
  base.data.as_of_date = `${target}-12-31`;
  base.data.last_computed_date = `${target}-12-31`;
  base.data.window = { start: `${target}-01-01`, end: `${target}-12-31`, year_end: `${target}-12-31`, weeks: 52 };
  base.data.kpis = {
    ...base.data.kpis,
    total_run_km: km,
    avg_weekly_run_km: Math.round((km / 52) * 10) / 10,
    total_runs: Math.round(base.data.kpis.total_runs * scale),
    total_workouts: summary?.total_workouts ?? Math.round(base.data.kpis.total_workouts * scale),
    total_hours: Math.round(base.data.kpis.total_hours * scale * 10) / 10,
    active_weeks: 48,
    total_weeks: 52,
    active_weeks_pct: 92,
  };
  base.data.monthly = base.data.monthly.map((m, idx) => ({
    ...m,
    month: `${target}-${String(idx + 1).padStart(2, "0")}`,
    km: m.future ? Math.round(165 * scale) : Math.round(m.km * scale),
    ctl: m.ctl != null ? Math.round(m.ctl * 0.9) : 52,
    partial: false,
    future: false,
    races: [],
  }));
  base.data.races = [
    {
      date: `${target}-10-19`,
      workout_id: `w_demo_${target}`,
      name: `Amsterdam Autumn Marathon ${target}`,
      badge: "A Race",
      priority: "A",
      short_label: "Marathon",
      distance_label: "Marathon",
      distance_km: 42.2,
      duration_s: 11280,
      pace_s: 267.3,
      avg_hr: 162,
      pct_lthr: 94,
      pa_hr: 3.1,
      ctl: 58.0,
      is_pr: target === 2025,
      goal_text: null,
      goal_gap_s: null,
      note: null,
    },
  ];
  return base;
}

export async function demoRefreshYearReview(
  year?: number,
  mode: "incremental" | "full" = "incremental",
): Promise<YearReviewResponse> {
  await new Promise((r) => setTimeout(r, 250));
  const next = await demoFetchYearReview(year);
  next.cached = false;
  if (next.data) {
    next.data.updated_at = new Date().toISOString();
    next.data.sync_mode = mode;
  }
  if ((year ?? 2026) === 2026) {
    demoYearReviewState = structuredClone(next);
  }
  return next;
}

export async function demoConnectTrainingPeaks(
  cookie: string,
): Promise<ConnectTpResponse> {
  await new Promise((r) => setTimeout(r, 350));
  if (cookie.trim().length < 8) {
    throw new Error("Cookie looks too short.");
  }
  const me = ensureDemoState();
  me.runner_id = me.runner_id || "alex_vermeer";
  me.profile_state = me.profile_state === "ready" ? "ready" : "needs_onboarding";
  me.tp = {
    connected: true,
    tp_athlete_id: "4819204",
    tp_name: me.display_name,
    updated_at: new Date().toISOString(),
  };
  return {
    runner_id: me.runner_id,
    profile_state: me.profile_state,
    tp: {
      connected: true,
      tp_athlete_id: "4819204",
      tp_name: me.display_name,
    },
  };
}

export async function demoFetchSession(): Promise<SessionResponse> {
  const preset = currentDemoPreset();
  const messages: ChatMessage[] = [];
  if (preset === "checkin") {
    messages.push(
      {
        id: "u-1",
        role: "user",
        text: "Checking in",
        kind: "chat",
      },
      {
        id: "a-1",
        role: "assistant",
        text: DEMO_CHECKIN_MARKDOWN,
        kind: "checkin",
        report: { kind: "checkin", data: DEMO_CHECKIN_DATA },
      },
    );
  } else if (preset === "trend") {
    messages.push(
      {
        id: "u-2",
        role: "user",
        text: "Trend analysis for the past 6 months",
        kind: "chat",
      },
      {
        id: "a-2",
        role: "assistant",
        text: DEMO_TREND_MARKDOWN,
        kind: "trend",
        report: { kind: "trend", data: DEMO_TREND_DATA },
      },
    );
  } else if (preset === "audit") {
    messages.push(
      {
        id: "u-3",
        role: "user",
        text: "Audit my schedule for this week",
        kind: "chat",
      },
      {
        id: "a-3",
        role: "assistant",
        text: DEMO_AUDIT_MARKDOWN,
        kind: "audit",
        report: { kind: "audit", data: DEMO_AUDIT_DATA },
      },
    );
  } else if (preset === "workout") {
    messages.push(
      {
        id: "u-4",
        role: "user",
        text: "Analyze today's run",
        kind: "chat",
      },
      {
        id: "a-4",
        role: "assistant",
        text: DEMO_WORKOUT_MARKDOWN,
        kind: "workout",
        report: { kind: "workout", data: DEMO_WORKOUT_DATA },
      },
    );
  } else if (preset === "plan") {
    messages.push(
      {
        id: "u-5",
        role: "user",
        text: "Build my training plan for Sub-1:26 Half Marathon from 2026-11-23 to 2027-03-14",
        kind: "chat",
      },
      {
        id: "a-5",
        role: "assistant",
        text: DEMO_PLAN_MARKDOWN,
        kind: "chat",
        plan: DEMO_PLAN,
      },
    );
  }
  return {
    session_id: "demo-session-1",
    messages,
  };
}

export async function demoCreateNewSession(): Promise<SessionResponse> {
  return {
    session_id: `demo-session-${Date.now()}`,
    messages: [],
  };
}

let demoPlanWeeksDone: number[] = [];

export async function demoStreamChat(
  params: { message: string; sessionId?: string | null; action?: unknown },
  handlers: ChatStreamHandlers,
): Promise<void> {
  const sid = params.sessionId || "demo-session-1";
  handlers.onSession?.(sid);
  const action = (params.action ?? null) as { skill?: string; week?: number } | null;

  // Plan apply: one silent turn per week (progress only; the last week confirms).
  if (action?.skill === "plan-builder:apply" && typeof action.week === "number") {
    await new Promise((r) => setTimeout(r, 250));
    if (!demoPlanWeeksDone.includes(action.week)) demoPlanWeeksDone = [...demoPlanWeeksDone, action.week];
    const total = DEMO_PLAN.weeks.length;
    const done = demoPlanWeeksDone.length === total;
    const t = DEMO_PLAN.totals;
    handlers.onPlanApplied?.({
      staged_id: DEMO_PLAN.staged_id,
      total_weeks: total,
      weeks_done: [...demoPlanWeeksDone].sort((a, b) => a - b),
      created: done ? t.create : 0,
      updated: done ? t.update : 0,
      deleted: done ? t.delete : 0,
      failed: 0,
      failed_weeks: [],
      done,
    });
    if (done) {
      handlers.onMessage?.({
        kind: "chat",
        text: `✅ **TrainingPeaks updated:** ${total} weeks · ${t.sessions} sessions (${t.create} created, ${t.update} updated, ${t.delete} removed).`,
      });
    }
    handlers.onDone?.(sid);
    return;
  }

  handlers.onStatus?.("thinking");
  await new Promise((r) => setTimeout(r, 180));

  const lower = params.message.toLowerCase();
  if (lower.includes("build a new training plan")) {
    handlers.onMessage?.({ kind: "chat", text: DEMO_BLOCK_OPENER });
  } else if (/build it|looks good|go ahead|let's do it|agreed/.test(lower)) {
    demoPlanWeeksDone = [];
    for (const [name, label] of [
      ["fetch_plan_context", "Reading your training history"],
      ["stage_training_plan", "Building your plan"],
    ]) {
      handlers.onTool?.({ name, label, state: "start" });
      await new Promise((r) => setTimeout(r, 260));
      handlers.onTool?.({ name, label, state: "done" });
    }
    handlers.onPlanStaged?.(DEMO_PLAN);
    handlers.onMessage?.({ kind: "chat", text: DEMO_PLAN_MARKDOWN });
  } else if (lower.includes("check") && lower.includes("in")) {
    handlers.onTool?.({
      name: "fetch_checkin_data",
      label: "Pulling 14 days of TrainingPeaks data",
      state: "start",
    });
    await new Promise((r) => setTimeout(r, 260));
    handlers.onTool?.({
      name: "fetch_checkin_data",
      label: "Pulling 14 days of TrainingPeaks data",
      state: "done",
    });
    handlers.onReport?.({ kind: "checkin", data: DEMO_CHECKIN_DATA });
    handlers.onMessage?.({ text: DEMO_CHECKIN_MARKDOWN, kind: "checkin" });
  } else if (lower.includes("trend") || lower.includes("6 month")) {
    handlers.onTool?.({
      name: "fetch_trend_data",
      label: "Analysing 6-month training log & load capacity",
      state: "start",
    });
    await new Promise((r) => setTimeout(r, 260));
    handlers.onTool?.({
      name: "fetch_trend_data",
      label: "Analysing 6-month training log & load capacity",
      state: "done",
    });
    handlers.onReport?.({ kind: "trend", data: DEMO_TREND_DATA });
    handlers.onMessage?.({ text: DEMO_TREND_MARKDOWN, kind: "trend" });
  } else if (lower.includes("audit")) {
    handlers.onTool?.({
      name: "fetch_plan_audit_data",
      label: "Auditing weekly schedule & calendar notes",
      state: "start",
    });
    await new Promise((r) => setTimeout(r, 220));
    handlers.onTool?.({
      name: "fetch_plan_audit_data",
      label: "Auditing weekly schedule & calendar notes",
      state: "done",
    });
    handlers.onReport?.({ kind: "audit", data: DEMO_AUDIT_DATA });
    handlers.onMessage?.({
      kind: "audit",
      text: DEMO_AUDIT_MARKDOWN,
    });
    handlers.onUsage?.({
      input_tokens: 10620,
      cached_tokens: 3910,
      output_tokens: 445,
      calls: 2,
      steps: [
        { input_tokens: 4410, cached_tokens: 0, output_tokens: 76 },
        { input_tokens: 6210, cached_tokens: 3910, output_tokens: 369 },
      ],
    });
  } else if (lower.includes("schedule") || lower.includes("calendar") || lower.includes("this week")) {
    handlers.onTool?.({
      name: "get_schedule",
      label: "Checking your TrainingPeaks calendar",
      state: "start",
    });
    await new Promise((r) => setTimeout(r, 200));
    handlers.onTool?.({
      name: "get_schedule",
      label: "Checking your TrainingPeaks calendar",
      state: "done",
    });
    handlers.onSchedule?.({
      version: 1,
      window: { start: "2026-11-02", end: "2026-11-08" },
      weeks: [DEMO_AUDIT_DATA.weeks[1]],
    });
    handlers.onMessage?.({
      kind: "chat",
      text: "Here's your schedule for **Nov 2 – Nov 8** (**71.5 km**, TSS **458**). Keep Saturday's 6×20s strides strictly on flat tarmac ahead of Sunday's **22 km** progressive long run.",
    });
  } else if (lower.includes("analy") || lower.includes("workout") || lower.includes("run today")) {
    handlers.onTool?.({
      name: "analyze_workout",
      label: "Analysing workout telemetry & recovery",
      state: "start",
    });
    await new Promise((r) => setTimeout(r, 240));
    handlers.onTool?.({
      name: "analyze_workout",
      label: "Analysing workout telemetry & recovery",
      state: "done",
    });
    handlers.onReport?.({ kind: "workout", data: DEMO_WORKOUT_DATA });
    handlers.onMessage?.({ kind: "workout", text: DEMO_WORKOUT_MARKDOWN });
    handlers.onUsage?.({
      input_tokens: 5840,
      cached_tokens: 3910,
      output_tokens: 512,
      calls: 1,
      steps: [{ input_tokens: 5840, cached_tokens: 3910, output_tokens: 512 }],
    });
  } else {
    handlers.onMessage?.({
      kind: "chat",
      text: `Got it! Based on your **Sub-1:26 Half Marathon** block (61.4 CTL, TSB -4.8), keep today's aerobic effort relaxed at **4:55–5:10/km** below 141 bpm so you're fresh for Thursday's threshold cruise.`,
    });
    handlers.onUsage?.({
      input_tokens: 3980,
      cached_tokens: 0,
      output_tokens: 318,
      calls: 1,
      steps: [{ input_tokens: 3980, cached_tokens: 0, output_tokens: 318 }],
    });
  }

  handlers.onDone?.(sid);
}
