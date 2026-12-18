import asyncio
from dataclasses import dataclass, field
from datetime import date, timedelta
import logging
from typing import Any, Optional, Union

from google.adk.tools import FunctionTool, ToolContext

from ...integrations import firestore
from ...integrations.trainingpeaks import tp_calls
from ...shared.analysis_summary import summarize_analysis
from ...shared.athlete_settings import extract_hr_zones, extract_thresholds, sport_thresholds
from ...shared.dates import get_today_date, iso_date, parse_date
from ...shared.goal_distance import DISTANCE_PROFILES, parse_target_time_minutes
from ...shared.goal_plan import active_race_goal, goal_race_dates
from ...shared.goal_projection.predictor import required_history_start
from ...shared.goal_projection.projection_cache import (
    projection_includes_workout,
    recompute_and_cache_race_projection,
)
from ...shared.goal_projection.projection_evidence import (
    has_quality_kms,
    quality_distance_km,
)
from ...shared.health_metrics import (
    extract_health_metrics,
    extract_health_metrics_dated,
    format_recovery_metrics,
)
from ...shared.parallel_fetch import gather_labeled, result_or_none
from ...shared.running_dynamics import (
    compute_late_run_drift,
    extract_session_dynamics,
    format_dynamics_line,
    format_late_drift_line,
    has_running_dynamics,
)
from ...shared.runner_identity import profile_user_id
from ...shared.runner_weather import fetch_weather_text, weather_at
from ...shared.session_state import STANDALONE_WORKOUT_ALLOWED_TOOLS, invocation_tool_calls
from ...shared.skill_protocol import with_workout_protocol
from ...shared.sports import RUN_SPORTS, select_primary_workout
from ...shared.tp_payloads import coerce_mcp_payload, parse_mcp_response
from ...shared.ui_channel import reply
from ...shared.training_log.record_writer import record_workout
from ...shared.training_log.telemetry_file import load_analysis_file
from ...shared.workout_status import is_workout_completed
from ...shared.workout_structure import (
    align_laps,
    flatten_structure,
    has_structure,
    session_decoupling,
)
from .helpers.planned_vs_executed import format_structured_execution
from .helpers.session_notes_and_feedback import format_athlete_feedback, planned_notes
from .helpers.session_selection import (
    format_no_query_match,
    format_no_workout,
    format_other_sessions,
    format_pmc_line,
    format_prior_training,
    format_recent_notes,
    is_hard_prior_day,
    match_completed_workout,
)
from .helpers.sub_goal_race_result import goal_plan_context
from .helpers.web_report import WORKOUT_REPORT_STATE_KEY, workout_report_data
from .helpers.workout_summary_text import format_workout_analysis

logger = logging.getLogger(__name__)

RECOVERY_LOOKBACK_DAYS = 7
PRIOR_CONTEXT_DAYS = 2
NO_WORKOUT_LOOKBACK_DAYS = 7
QUERY_LOOKBACK_DAYS = 14
QUERY_ANCHOR_RADIUS_DAYS = 6


async def _maybe_refresh_race_projection(
    tool_context: ToolContext,
    profile: dict,
    *,
    workout_id: str,
    workout_date: Any,
    sport: str,
    title: str,
    meta: dict,
    data: dict,
    recorded: Optional[dict],
    settings_raw: Any,
    thresholds: dict,
    today_date: Any,
    standalone: bool,
) -> None:
    """Refreshes (or, on multi-tool lookups, invalidates) the cached race projection for new quality runs."""
    if str(sport or "").strip().lower() not in RUN_SPORTS:
        return
    try:
        active_goal, goal_label, goal_status = active_race_goal(profile, today_date)
        if goal_status != "ok" or not goal_label:
            return
        if workout_date < required_history_start(profile, today_date):
            return
        user_id = profile_user_id(profile)
        if not user_id:
            return

        metrics = meta.get("metrics") or {}
        summary = summarize_analysis(
            data,
            {
                "id": workout_id,
                "date": iso_date(workout_date),
                "title": title,
                "distance_actual_km": metrics.get("distance_actual_km"),
                "duration_actual": metrics.get("duration_actual"),
            },
        )

        goal_speed = None
        goal_mins = parse_target_time_minutes(active_goal.get("training_goal"))
        if goal_mins and goal_mins > 0:
            goal_speed = DISTANCE_PROFILES[goal_label]["km"] * 1000.0 / (goal_mins * 60.0)

        laps = (summary or {}).get("laps") or (recorded or {}).get("laps")
        dist_km = (summary or {}).get("distance_km") or (recorded or {}).get("distance_km")
        work_ivs = (recorded or {}).get("work_intervals")
        is_race = workout_date in goal_race_dates(profile)

        if not has_quality_kms(
            laps,
            title=title,
            distance_km=dist_km,
            lthr=thresholds.get("lthr"),
            threshold_speed=thresholds.get("threshold_speed"),
            goal_speed=goal_speed,
            work_intervals=work_ivs,
            is_race=is_race,
        ):
            return

        cached = await firestore.get_race_projection(user_id)
        if projection_includes_workout(cached, active_goal, workout_id):
            return
        if not standalone:
            if isinstance(cached, dict) and str(cached.get("as_of_date") or "") >= iso_date(today_date):
                await firestore.delete_race_projection(user_id)
            return

        q_km = quality_distance_km(
            laps,
            title=title,
            distance_km=dist_km,
            lthr=thresholds.get("lthr"),
            threshold_speed=thresholds.get("threshold_speed"),
            goal_speed=goal_speed,
            work_intervals=work_ivs,
            is_race=is_race,
        )
        await recompute_and_cache_race_projection(
            tool_context,
            profile,
            today_date,
            trigger="workout_analysis",
            settings_raw=settings_raw,
            trigger_workout={
                "workout_id": str(workout_id),
                "date": iso_date(workout_date),
                "title": title,
                "quality_km": round(q_km, 1),
            },
        )
    except Exception as exc:
        logger.warning("Race-projection cache update skipped after workout %s: %s", workout_id, exc)


def _is_indoor_workout(
    sport: Optional[str], title: Optional[str], data: dict, start_pos: Optional[dict]
) -> bool:
    """True when the session has no GPS start position and is clearly indoor (trainer/treadmill or 0m gain/loss ride)."""
    if start_pos:
        return False
    label = f"{sport or ''} {title or ''}".lower()
    if any(k in label for k in ("indoor", "trainer", "zwift", "treadmill", "rouvy")):
        return True
    totals = data.get("totals") if isinstance(data.get("totals"), dict) else {}
    gain = totals.get("El. Gain", totals.get("ElevationGain"))
    loss = totals.get("El. Loss", totals.get("ElevationLoss"))
    gain_v = gain.get("value") if isinstance(gain, dict) else gain
    loss_v = loss.get("value") if isinstance(loss, dict) else loss
    is_bike = "bike" in label or "cycl" in label or "ride" in label or "spin" in label
    return is_bike and gain_v in (0, 0.0, "0") and loss_v in (0, 0.0, "0")


def _resolve_date(raw: str, today: date) -> tuple[Optional[date], Optional[str]]:
    """(date, None) for 'YYYY-MM-DD' / month-name dates / 'today' / 'yesterday', (None, None) when not given,
    (None, error) when unreadable: never silently analyze today instead."""
    text = raw.strip()
    if not text:
        return None, None
    relative = {"today": today, "yesterday": today - timedelta(days=1)}.get(text.lower())
    day = relative or parse_date(text)
    if day is None:
        return None, f"Error: date_str '{text}' is not a date: use YYYY-MM-DD or 'today'."
    return day, None


@dataclass
class _Pick:
    """The workout to analyze and what resolving it already fetched."""

    workout_id: str
    target_date: date
    sport: Any = "Workout"
    title: str = ""
    start: Any = None
    other_sessions: list[dict] = field(default_factory=list)
    fetched_workouts: Optional[list[dict]] = None
    fetched_range: Optional[tuple[date, date]] = None

    @classmethod
    def of(cls, workout: dict, target_date: date, others: list[dict], fetched: list[dict],
           fetched_range: tuple[date, date]) -> "_Pick":
        sport = workout.get("sport") or "Workout"
        return cls(str(workout.get("id") or ""), target_date, sport, workout.get("title") or sport,
                   workout.get("start_time") or workout.get("date"), others, fetched, fetched_range)


def _day(w: dict) -> Optional[date]:
    return parse_date(w.get("date") or w.get("start_time"))


async def _pick_by_query(
    tool_context: ToolContext, query: str, sport_hint: Optional[str], anchor: Optional[date], today: date
) -> Union[_Pick, str]:
    """The completed workout matching `query` ('6x600m') around `anchor` or in the last QUERY_LOOKBACK_DAYS."""
    if anchor is not None:
        q_start = min(today, anchor - timedelta(days=QUERY_ANCHOR_RADIUS_DAYS))
        q_end = min(today, anchor + timedelta(days=QUERY_ANCHOR_RADIUS_DAYS))
    else:
        q_start, q_end = today - timedelta(days=QUERY_LOOKBACK_DAYS), today
    start_iso, end_iso = iso_date(q_start), iso_date(q_end)
    try:
        window_workouts = await tp_calls.fetch_workouts(tool_context, start_iso, end_iso)
    except Exception as e:  # any TrainingPeaks/MCP failure: the coach is told, nothing else to do
        logger.error("Failed to search workouts for %r (%s..%s): %s", query, start_iso, end_iso, e)
        return f"Error: Failed to search workouts matching '{query}': {e}"
    completed = [w for w in window_workouts if is_workout_completed(w)]
    target = match_completed_workout(completed, query, sport=sport_hint, anchor_date=anchor)
    if target is None:
        return format_no_query_match(query, start_iso, end_iso, completed, sport=sport_hint)
    target_date = _day(target) or anchor or today
    others = [w for w in completed if w is not target and _day(w) == target_date]
    return _Pick.of(target, target_date, others, window_workouts, (q_start, q_end))


async def _pick_by_date(
    tool_context: ToolContext, target_date: date, sport_hint: Optional[str], standalone: bool
) -> Union[_Pick, str]:
    """The day's key completed session (the read includes the prior-training days), or the coded no-workout text."""
    target_iso = iso_date(target_date)
    fetch_start = target_date - timedelta(days=PRIOR_CONTEXT_DAYS)
    try:
        day_raw = await tp_calls.fetch_workouts(tool_context, iso_date(fetch_start), target_iso)
    except Exception as e:  # any TrainingPeaks/MCP failure
        logger.error("Failed to look up workout for %s: %s", target_iso, e)
        return f"Error: Failed to find workout for {target_iso}: {e}"
    workouts_list = [w for w in day_raw if _day(w) == target_date]
    completed = [w for w in workouts_list if is_workout_completed(w)]
    if completed:
        target, others, _ = select_primary_workout(completed, sport_hint)
        return _Pick.of(target, target_date, others, day_raw, (fetch_start, target_date))

    prior_seen = [w for w in day_raw if (d := _day(w)) is not None and d < target_date]
    prior = prior_seen
    if not any(is_workout_completed(w) for w in prior_seen):
        older_start = target_date - timedelta(days=NO_WORKOUT_LOOKBACK_DAYS)
        older_end = fetch_start - timedelta(days=1)
        older: list[dict] = []
        if older_start <= older_end:
            try:
                older = await tp_calls.fetch_workouts(tool_context, iso_date(older_start), iso_date(older_end))
            except Exception as e:  # the no-workout text then lists fewer earlier sessions
                logger.warning("Fallback lookback failed for %s: %s", target_iso, e)
        prior = [*older, *prior_seen]
    no_workout = format_no_workout(target_iso, workouts_list, prior)
    if standalone:
        reply(tool_context, no_workout)  # coded reply: the coach cannot retry other dates
    return no_workout


async def _fetch_context(
    tool_context: ToolContext, profile: dict, pick: _Pick, workout_date: date,
    start: Any, start_pos: Optional[dict], start_is_utc: bool, indoor: bool,
) -> tuple[dict[str, Any], Optional[list[dict]]]:
    """(labelled extras, prior-day workouts). Thresholds, recovery and PMC are always fetched: the training-log
    record needs them regardless of what the reply displays. Failed fetches are None."""
    prior_start = workout_date - timedelta(days=PRIOR_CONTEXT_DAYS)
    prior_end = workout_date - timedelta(days=1)
    extras: dict[str, Any] = {
        "athlete settings": tp_calls.fetch_athlete_settings(tool_context),
        "recovery metrics": tp_calls.fetch_metrics(
            tool_context, iso_date(workout_date - timedelta(days=RECOVERY_LOOKBACK_DAYS)), iso_date(workout_date)),
        "fitness PMC": tp_calls.fetch_fitness(tool_context, iso_date(workout_date), iso_date(workout_date)),
        "calendar notes": tp_calls.fetch_notes(tool_context, iso_date(prior_start), iso_date(workout_date)),
    }
    has_prior = (
        pick.fetched_range is not None and pick.fetched_range[0] <= prior_start and prior_end <= pick.fetched_range[1]
    )
    if not has_prior:
        extras["prior workouts"] = tp_calls.fetch_workouts(tool_context, iso_date(prior_start), iso_date(prior_end))
    if not indoor:
        extras["weather"] = fetch_weather_text(profile, [str(start)], position=start_pos, utc=start_is_utc)
        # Structured conditions for the web banner and the training-log record.
        extras["start conditions"] = asyncio.to_thread(
            weather_at, profile, str(start), position=start_pos, utc=start_is_utc,
        )
    extra = await gather_labeled(extras)
    return extra, (pick.fetched_workouts if has_prior else extra.get("prior workouts"))


def _recovery_section(extra: dict, daily_pmc: Optional[list], workout_date: date) -> str:
    rec_formatted = (
        format_recovery_metrics(extract_health_metrics(extra["recovery metrics"])) if extra.get("recovery metrics") else ""
    )
    pmc_line = format_pmc_line(daily_pmc, workout_date)
    if rec_formatted:
        rec_body = f"{rec_formatted}\n{pmc_line}" if pmc_line else rec_formatted
        return f"**Recovery context ({RECOVERY_LOOKBACK_DAYS} days to {iso_date(workout_date)}):**\n{rec_body}"
    return f"**Load (PMC):** {pmc_line.removeprefix('- Load (PMC): ')}" if pmc_line else ""


async def analyze_workout(
    tool_context: ToolContext,
    workout_id: Optional[str] = None,
    date_str: Optional[str] = None,
    sport: Optional[str] = None,
    query: Optional[str] = None,
) -> str:
    """Completed workout telemetry (`workout_id`, `date_str` YYYY-MM-DD/'today', or `query` e.g. '6x600m' in last 14d; `sport` 'run'|'bike')."""
    profile = tool_context.state.get("user_profile") or {}
    today_date = get_today_date()
    standalone = not (set(invocation_tool_calls(tool_context)) - STANDALONE_WORKOUT_ALLOWED_TOOLS)
    parsed_date, date_error = _resolve_date(date_str or "", today_date)
    if date_error:
        return date_error
    clean_query = (query or "").strip()

    # 1. Resolve the workout (by id, by query, or the day's key session).
    if workout_id:
        pick: Union[_Pick, str] = _Pick(str(workout_id), parsed_date or today_date)
    elif clean_query:
        pick = await _pick_by_query(tool_context, clean_query, sport, parsed_date, today_date)
    else:
        pick = await _pick_by_date(tool_context, parsed_date or today_date, sport, standalone)
    if isinstance(pick, str):
        return pick
    if not pick.workout_id:
        return "Error: No workout ID could be determined."
    workout_id = pick.workout_id
    target_iso = iso_date(pick.target_date)

    try:
        # 2. Fetch: workout details and telemetry, then the context around it.
        meta_raw, analysis_raw = await asyncio.gather(
            tp_calls.fetch_workout_detail(tool_context, workout_id),
            tp_calls.run_tp_tool(tool_context, "tp_analyze_workout", workout_id=workout_id),
            return_exceptions=True,
        )
        if isinstance(analysis_raw, Exception):
            return f"Error analyzing workout {workout_id}: {analysis_raw}"
        data = parse_mcp_response(analysis_raw)
        if not isinstance(data, dict) or not data:
            return f"No analysis data returned for workout {workout_id}."
        meta_payload = result_or_none(meta_raw, "workout details")
        meta = coerce_mcp_payload(meta_payload) if meta_payload else {}
        if meta.get("isError"):
            meta = {}

        # The workout's own date drives the recovery window and the weather lookup.
        local_start = pick.start  # the workout list's local start time (UTC startTimestamp replaces it below)
        start_is_utc = bool(data.get("startTimestamp"))
        start = data.get("startTimestamp") or pick.start or meta.get("date") or target_iso
        workout_date = parse_date(meta.get("date") or start) or pick.target_date
        sport = meta.get("sport") or pick.sport
        title = meta.get("title") or pick.title or sport
        structured = meta.get("structured_workout")
        is_structured = has_structure(structured)
        series, start_pos = await asyncio.to_thread(load_analysis_file, data.get("data_file"))
        indoor = _is_indoor_workout(sport, title, data, start_pos)
        extra, prior_raw = await _fetch_context(
            tool_context, profile, pick, workout_date, start, start_pos, start_is_utc, indoor
        )
        daily_pmc = coerce_mcp_payload(extra["fitness PMC"]).get("daily_data") if extra.get("fitness PMC") else None
        dated_metrics = extract_health_metrics_dated(extra["recovery metrics"]) if extra.get("recovery metrics") else None

        # 3. Render: planned vs executed (laps aligned to the structured steps), then the context sections.
        laps = data.get("lapData") if isinstance(data.get("lapData"), list) else []
        alignment, structure_section = None, ""
        if is_structured:
            thresholds = sport_thresholds(extra.get("athlete settings"), sport)
            alignment = align_laps(flatten_structure(structured), laps)
            structure_section = format_structured_execution(structured, laps, thresholds, series, sport, alignment)
        is_run = str(sport or "").strip().lower() in RUN_SPORTS
        run_dyn = extract_session_dynamics(series, laps, data.get("dataChannels")) if is_run else None
        late_drift = compute_late_run_drift(series, laps, alignment) if is_run else None
        has_rd = has_running_dynamics(run_dyn)
        sections = [format_workout_analysis(
            data, title=title or None, sport=sport or None,
            include_laps=alignment is None,
            decoupling_override=session_decoupling(series, laps, sport, alignment, structured),
            suppress_raw_dynamics=has_rd,
        )]
        if pick.other_sessions:
            sections.insert(0, format_other_sessions(pick.other_sessions, target_iso))
        if has_rd:
            rd_lines = [format_dynamics_line(run_dyn), format_late_drift_line(late_drift)]
            sections.append("**Running Dynamics (running-only):**\n" + "\n".join(ln for ln in rd_lines if ln))
        notes = planned_notes(meta, structured=alignment is not None)
        feedback = format_athlete_feedback(meta)
        prior_start = workout_date - timedelta(days=PRIOR_CONTEXT_DAYS)
        sections += [
            structure_section,
            f"**Planned session notes:** {notes}" if notes else "",
            f"**Athlete feedback:** {feedback}" if feedback else "",
            format_prior_training(prior_raw, workout_date, days=PRIOR_CONTEXT_DAYS),
            format_recent_notes(extra.get("calendar notes"), prior_start, workout_date),
            _recovery_section(extra, daily_pmc, workout_date),
        ]
        if extra.get("weather"):
            wx_lines = [ln.split(" | [Day:", 1)[0] for ln in str(extra["weather"]).splitlines()]
            sections.append("**Environmental & Weather Context:**\n" + "\n".join(wx_lines))
        sections.append(await goal_plan_context(tool_context, profile, workout_date, workout_id, sport, meta, data))

        # 4. Side effects: web banner (standalone turns only), training-log record, race projection.
        latest_profile = tool_context.state.get("user_profile") or profile
        if standalone:
            try:  # web banner only on standalone workout-analysis turns (matches SKILL.md gate)
                tool_context.state[WORKOUT_REPORT_STATE_KEY] = workout_report_data(
                    data, meta,
                    profile=latest_profile, sport=sport, title=title, workout_date=workout_date,
                    local_start=local_start, series=series, alignment=alignment,
                    hr_zones=extract_hr_zones(extra.get("athlete settings"), sport),
                    weather=extra.get("start conditions"),
                    dated_metrics=dated_metrics,
                    start_position=start_pos, structured=is_structured, other_sessions=pick.other_sessions,
                    running_dynamics=run_dyn, late_drift=late_drift,
                    hard_prior_day=is_hard_prior_day(prior_raw, workout_date, daily_pmc),
                )
            except Exception as e:  # best-effort UI payload over many optional fields: never fail the analysis
                logger.warning("Workout banner payload failed for %s: %s", workout_id, e)
        extracted_thresholds = extract_thresholds(extra.get("athlete settings"))
        recorded = await record_workout(
            latest_profile, meta, data, series,
            thresholds=extracted_thresholds,
            daily_pmc=daily_pmc,
            dated_metrics=dated_metrics,
            start=str(start),
            start_position=start_pos,
            start_is_utc=start_is_utc,
            weather=extra.get("start conditions"),
        )
        # Inline on purpose: the refresh reads TrainingPeaks through this live ToolContext (it cannot outlive
        # the call), and the cached projection must be current when the next tool / turn reads it.
        await _maybe_refresh_race_projection(
            tool_context,
            latest_profile,
            workout_id=workout_id,
            workout_date=workout_date,
            sport=sport,
            title=title,
            meta=meta,
            data=data,
            recorded=recorded,
            settings_raw=extra.get("athlete settings"),
            thresholds=extracted_thresholds,
            today_date=today_date,
            standalone=standalone,
        )
        return with_workout_protocol("\n\n".join(s for s in sections if s), sport, standalone=standalone)
    except Exception as e:  # last resort over TP/MCP/parsing of one workout: the coach gets an error, not a crash
        logger.error("analyze_workout failed for %s: %s", workout_id, e)
        return f"Error: Failed to analyze workout {workout_id}: {e}"


analyze_workout_tool = FunctionTool(analyze_workout)
