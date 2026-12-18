import asyncio
from datetime import date, timedelta
import logging
from typing import Collection, Optional

from google.adk.tools import FunctionTool, ToolContext

from ...integrations import firestore
from ...integrations.trainingpeaks import tp_calls
from ...shared.athlete_settings import extract_hr_zones, extract_thresholds
from ...shared.dates import get_today_date, iso_date, parse_date
from ...shared.goal_distance import resolve_goal_distance
from ...shared.goal_plan import current_goal, goal_race_dates
from ...shared.health_metrics import HEALTH_BASELINE_DAYS, extract_health_metrics_dated
from ...shared.hr_pace_fit import LT_FIT_WEEKS, is_run, week_aerobic_ef
from ...shared import ui_channel
from ...shared.parallel_fetch import gather_labeled
from ...shared.runner_identity import profile_user_id
from ...shared.skill_protocol import CHECK_IN_SKILL, with_protocol
from ...shared.running_dynamics import (
    FORM_FIT_WEEKS,
    form_at_speed,
    late_fade_summary,
    reference_easy_speed,
)
from ...shared.tp_payloads import coerce_mcp_payload
from ...shared.training_log.sync import SYNC_MAX_PER_CALL, completed_run_dates, sync_training_log
from ...shared.weekly_buckets import build_week_buckets, split_missed
from ...shared.workout_status import partition_workouts_by_date
from .helpers.checkin_summary_text import compile_checkin_summary
from ...shared.goal_projection.goal_trajectory import summarize_fitness
from ...shared.goal_projection.health_flag import health_readiness, recent_hard_effort
from ...shared.goal_projection.projection_cache import save_projection_to_cache
from .helpers.lt_paces import checkin_lt_paces
from .helpers.north_star_progress import north_star_progress
from ...shared.goal_projection.predictor import build_goal_prediction, effective_window_start, required_history_start
from .helpers.run_weather import fetch_checkin_weather_map
from .helpers.web_report import CHECKIN_REPORT_STATE_KEY, checkin_report_data
from .helpers.weekly_totals import annotate_missed, annotate_week_progression

PROJECTION_LOOKBACK_DAYS = 90
logger = logging.getLogger(__name__)


async def _goal_prediction(
    tool_context: ToolContext, goal_label: Optional[str], profile: dict, workouts: list[dict],
    fitness_data: Optional[dict], raw: dict, dated_metrics: Optional[dict], today: date, refresh: bool,
    training_records: Optional[list[dict]], skip_workout_ids: Collection[str] = (),
) -> dict:
    """The goal projection; a predictor failure degrades only the projection row, never the check-in."""
    try:
        return await build_goal_prediction(
            tool_context, goal_label, profile, workouts, fitness_data, raw.get("athlete settings"),
            dated_metrics, today, refresh_cache=refresh, training_records=training_records,
            skip_workout_ids=skip_workout_ids,
        )
    except Exception:
        logger.exception("Goal projection failed in fetch_checkin_data")
        return {"goal_label": goal_label, "status": "insufficient_data", "projection": None, "failed": True}


async def fetch_checkin_data(
    tool_context: ToolContext,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    refresh_analysis_cache: bool = False,
) -> str:
    """Check-in report data (default: 14d back + 7d ahead; YYYY-MM-DD `start_date`/`end_date`)."""
    profile = tool_context.state.get("user_profile")
    if not profile:
        return "Error: User profile not found in state."

    today_date = get_today_date()
    q_start = parse_date(start_date) or (today_date - timedelta(days=14))
    q_end = parse_date(end_date) or (today_date + timedelta(days=7))
    goal_label = resolve_goal_distance(current_goal(profile, today_date)["training_goal"])

    start_str, end_str = iso_date(q_start), iso_date(q_end)
    recovery_end_str = iso_date(min(q_end, today_date))
    workouts_start = min(q_start, required_history_start(profile, today_date))
    metrics_start = min(workouts_start, today_date - timedelta(days=HEALTH_BASELINE_DAYS))
    history_start = min(workouts_start, today_date - timedelta(days=PROJECTION_LOOKBACK_DAYS))

    # Phase 1: gather calendar, notes, metrics, PMC and athlete thresholds.
    fetches = {
        "workouts": tp_calls.fetch_workouts(tool_context, iso_date(workouts_start), end_str),
        "calendar notes": tp_calls.fetch_notes(tool_context, start_str, end_str),
        "recovery metrics": tp_calls.fetch_metrics(tool_context, iso_date(metrics_start), recovery_end_str),
        "fitness PMC": tp_calls.fetch_fitness(tool_context, iso_date(history_start), recovery_end_str),
        # Athlete settings: LTHR / HR zones for LT1/LT2, thresholds for the goal projection.
        "athlete settings": tp_calls.fetch_athlete_settings(tool_context),
    }
    user_id = profile_user_id(profile)
    if user_id:
        # Training log (12w laps + start_position) for goal projection, LT1/LT2 fits, form dynamics, and run weather.
        records_start = min(workouts_start, today_date - timedelta(weeks=2 * max(LT_FIT_WEEKS, FORM_FIT_WEEKS)))
        fetches["training records"] = firestore.list_training_records(
            user_id, iso_date(records_start), iso_date(today_date)
        )
    raw = await gather_labeled(fetches)

    if raw["workouts"] is None:
        # A failed fetch is not "no training": never report zero workouts in its place.
        return (f"Error: Could not load the TrainingPeaks workouts for {start_str} to {end_str}, so the "
                "check-in cannot be built. This is a data-loading failure: do NOT tell the runner they have "
                "no workouts. Say the data could not be loaded and suggest trying again shortly.")
    all_workouts = raw["workouts"]
    in_window = [
        w for w in all_workouts
        if (parse_date(w.get("date") or w.get("start_time")) or q_start) >= q_start
    ]
    workouts_past, workouts_future = partition_workouts_by_date(in_window, today_date)
    # A past session that was never executed is missed, not done: it never counts as completed volume.
    workouts_past, missed = split_missed(workouts_past, today_date)

    dated_metrics = extract_health_metrics_dated(raw["recovery metrics"]) if raw["recovery metrics"] else None
    metrics_data = (
        {
            k: [v for d, v in sorted(vals, key=lambda x: x[0]) if d >= q_start]
            for k, vals in dated_metrics.items()
        }
        if dated_metrics else None
    )
    fitness_data = summarize_fitness(raw["fitness PMC"], profile, today_date, window_start=q_start)
    window_end = min(q_end, today_date)
    # Weekly totals cover whole ISO weeks: a window starting mid-week would otherwise clip the first
    # week (undercounted km, wrongly flagged). Workouts are fetched from >= workouts_start, so the
    # Monday is only used when its workouts are actually loaded.
    week_start = q_start - timedelta(days=q_start.weekday())
    if week_start < workouts_start:
        week_start = q_start
    weekly_source, _ = partition_workouts_by_date(
        [w for w in all_workouts
         if (parse_date(w.get("date") or w.get("start_time")) or q_start) >= week_start],
        today_date,
    )
    weekly_source, weekly_missed = split_missed(weekly_source, today_date)
    weekly_totals = annotate_week_progression(
        list(build_week_buckets(weekly_source, week_start, window_end).values()), week_start, window_end
    )
    annotate_missed(weekly_totals, weekly_missed, week_start, window_end)
    fit = fitness_data or {}
    recent_effort = recent_hard_effort(all_workouts, today_date, fit.get("history"), goal_race_dates(profile))
    recovery_baseline = health_readiness(
        dated_metrics, today_date, None, fit.get("tsb_end"), fit.get("atl_end"), fit.get("ctl_end"),
        recent_effort,
    )["facts"] if dated_metrics else None

    # Sync unlogged completed workouts before projection, GPS-based run weather, and lap metrics.
    thresholds = extract_thresholds(raw["athlete settings"])
    daily_pmc = coerce_mcp_payload(raw["fitness PMC"]).get("daily_data") or [] if raw.get("fitness PMC") else []
    raw_records = raw.get("training records")
    sync = (
        await sync_training_log(
            tool_context, profile, all_workouts, raw_records,
            thresholds=thresholds, daily_pmc=daily_pmc, dated_metrics=dated_metrics,
            since=workouts_start, until=window_end,
        )
        if user_id and raw_records is not None
        else None
    )
    records = sync.records if sync is not None else (raw_records or [])
    skip_ids = sync.failed_ids if sync is not None else frozenset()

    # Phase 2: project the goal race (cache-first analyses) while fetching run-time weather.
    race_projection, weather_map = await asyncio.gather(
        _goal_prediction(tool_context, goal_label, profile, all_workouts, fitness_data, raw, dated_metrics,
                         today_date, refresh_analysis_cache, records if raw_records is not None else None, skip_ids),
        fetch_checkin_weather_map(profile, workouts_past, records),
    )
    if not race_projection.get("failed"):  # never replace a good cached projection with a failure
        await save_projection_to_cache(profile, race_projection, today_date, trigger="check_in")

    # LT1 (top of TP HR zone 2) / LT2 (LTHR) paces and weekly aerobic EF, shared with Trend Analysis.
    run_dates = completed_run_dates(records, all_workouts, until=today_date)
    layoff_info = effective_window_start(run_dates, today_date, 2 * LT_FIT_WEEKS * 7)
    layoff_days = layoff_info[1]
    lthr = thresholds.get("lthr")
    threshold_speed = thresholds.get("threshold_speed")
    zones = extract_hr_zones(raw["athlete settings"])
    lt = checkin_lt_paces(
        records,
        today_date,
        lthr,
        zones[1]["max"] if len(zones) >= 2 else None,
        threshold_speed=threshold_speed,
        layoff_info=layoff_info,
    )
    for w in weekly_totals:
        w_start_iso, w_end_iso = w["start_date"].isoformat(), w["end_date"].isoformat()
        w_runs = [r for r in records if is_run(r) and w_start_iso <= (r.get("date") or "") <= w_end_iso]
        ef, _, ef_confounded, ef_reason = week_aerobic_ef(w_runs, lthr, threshold_speed)
        w["aerobic_ef"] = ef
        w["ef_confounded"] = ef_confounded
        w["ef_confound_reason"] = ef_reason

    # Pace-matched running dynamics (4-wk vs prior 4-wk, never crossing a layoff) + 14d late-run drift.
    ref_speed = reference_easy_speed(records)
    now_form = form_at_speed(records, today_date, ref_speed)
    prev_form_end = today_date - timedelta(weeks=FORM_FIT_WEEKS)
    prev_form = (
        form_at_speed(records, prev_form_end, ref_speed)
        if now_form and not (layoff_days and prev_form_end < layoff_info[0]) else None
    )
    fade_14d = late_fade_summary(records, since_date=q_start)
    checkin_dynamics = (
        {"now": now_form, "prev": prev_form, "late_fade": fade_14d}
        if (now_form or fade_14d) else None
    )

    # The web report renders the metrics, projection drivers and charts from this payload; the
    # coach reasons over the same numbers in the summary below and writes only the judgement.
    ui_channel.report(tool_context, CHECKIN_REPORT_STATE_KEY, checkin_report_data(
        q_start, q_end, fitness_data, race_projection, weekly_totals, dated_metrics,
        lt_paces=lt, dynamics=checkin_dynamics, layoff_info=layoff_info, missed=missed,
    ))

    summary = compile_checkin_summary(
        lookback_days=(today_date - q_start).days,
        lookahead_days=(q_end - today_date).days,
        workouts_past=workouts_past,
        workouts_future=workouts_future,
        metrics_data=metrics_data,
        fitness_data=fitness_data,
        notes_list=raw["calendar notes"],
        weather_map=weather_map,
        race_projection=race_projection,
        weekly_totals=weekly_totals,
        recovery_baseline=recovery_baseline,
        lt_paces=lt,
        dynamics=checkin_dynamics,
        layoff_info=layoff_info,
    )
    ns_progress = north_star_progress(profile, race_projection, today_date)
    tail_parts = [summary]
    if sync is not None and (sync.failed or sync.deferred):
        note_bits = []
        if sync.failed:
            note_bits.append(f"{len(sync.failed)} could not be recorded now (retried on the next call)")
        if sync.deferred:
            note_bits.append(f"{len(sync.deferred)} older workouts still waiting (sync capped at {SYNC_MAX_PER_CALL} per call)")
        tail_parts.append(
            "Training-log sync note: " + "; ".join(note_bits)
            + ". Weekly km/TSS come from the complete TrainingPeaks list; lap-based metrics (EF, LT paces, dynamics) cover recorded runs only."
        )
    if ns_progress:
        tail_parts.append(ns_progress)
    return with_protocol("\n\n".join(tail_parts), CHECK_IN_SKILL)


fetch_checkin_data_tool = FunctionTool(fetch_checkin_data)
