"""Firestore cache serialization and live refresh for the evidence-based Race Predictor."""

from __future__ import annotations

from datetime import date, timedelta
import logging
from typing import Any, Optional

from google.adk.tools import ToolContext

from ...integrations import firestore
from ...integrations.trainingpeaks import tp_calls
from ..athlete_settings import extract_thresholds
from ..dates import get_now_utc, iso_date, parse_date
from ..goal_distance import resolve_goal_distance
from ..goal_plan import (
    KIND_NORTH_STAR,
    KIND_SUB_GOAL,
    active_race_goal,
    blocks,
    goal_key,
    north_star,
    race_day,
)
from ..health_metrics import HEALTH_BASELINE_DAYS, extract_health_metrics_dated
from ..parallel_fetch import gather_labeled
from ..race_equivalents import goal_target_s
from ..runner_identity import profile_user_id
from ..tp_payloads import coerce_mcp_payload
from ..training_log.sync import sync_training_log
from .goal_trajectory import summarize_fitness
from .predictor import build_goal_prediction, required_history_start, window_weeks_for

logger = logging.getLogger(__name__)

RACE_PROJECTION_SCHEMA_VERSION = 3
PMC_LOOKBACK_DAYS = 90


def _round_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return round(float(val))
    except (TypeError, ValueError):
        return None


def _sub_goal_position(profile: dict, active_block: dict) -> tuple[Optional[int], Optional[int]]:
    """1-based `(step, total_sub_goals)` when `active_block` is a sub-goal, else `(None, None)`."""
    if active_block.get("kind") != KIND_SUB_GOAL:
        return None, None
    sub_blocks = [b for b in blocks(profile) if b["kind"] == KIND_SUB_GOAL]
    for pos, b in enumerate(sub_blocks, start=1):
        if b["index"] == active_block.get("index"):
            return pos, len(sub_blocks)
    return None, len(sub_blocks) or None


def _serialize_drivers(raw_drivers: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for d in raw_drivers or []:
        if isinstance(d, dict):
            out.append({
                "driver": str(d.get("driver") or ""),
                "evidence": str(d.get("evidence") or ""),
                "implied": str(d.get("implied") or ""),
            })
        elif isinstance(d, (list, tuple)) and len(d) == 3:
            out.append({"driver": str(d[0]), "evidence": str(d[1]), "implied": str(d[2])})
    return out


def build_race_projection_cache_doc(
    profile: dict,
    race_projection: Optional[dict],
    today: date,
    *,
    trigger: str,
    trigger_workout: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Builds the Firestore-ready document for `users/{user_id}/cache/race_projection`, or None if no active goal."""
    goal, goal_label, status = active_race_goal(profile, today)
    if status != "ok" or not goal_label:
        return None

    r_day = race_day(goal)
    weeks_remaining = round(max(0.0, (r_day - today).days / 7.0), 1) if r_day else None
    step, total_subs = _sub_goal_position(profile, goal)

    proj_wrap = race_projection or {}
    proj = proj_wrap.get("projection")
    win_weeks = window_weeks_for(goal_label)

    projection_payload: Optional[dict[str, Any]] = None
    if isinstance(proj, dict):
        win_weeks = int(proj.get("window_weeks") or win_weeks)
        est_s = _round_int(proj.get("estimate_s"))
        pace = proj.get("pace_s_per_km")
        projection_payload = {
            "status": "ready" if est_s is not None else "insufficient_data",
            "goal_label": goal_label,
            "estimate_s": est_s,
            "pace_s_per_km": round(float(pace), 1) if pace is not None else None,
            "goal_s": _round_int(proj.get("goal_s")),
            "gap_s": _round_int(proj.get("gap_s")),
            "unlocked_by": proj.get("unlocked_by"),
            "anchor_summary": proj.get("anchor_summary"),
            "targets_source": proj.get("targets_source"),
            "window_weeks": win_weeks,
            "effective_start": proj.get("effective_start"),
            "layoff_days": _round_int(proj.get("layoff_days")),
            "met_count": int(proj.get("met_count") or 0),
            "total_categories": int(proj.get("total_categories") or 5),
            "categories": list(proj.get("categories") or []),
            "effort_summary": proj.get("effort_summary"),
            "timeline": list(proj.get("timeline") or []),
            "taper_weeks": float(proj.get("taper_weeks") or 0.0),
            "readiness": proj.get("readiness"),
            "sessions_used_count": int(proj.get("sessions_used_count") or 0),
            "sessions_audit": list(proj.get("sessions_audit") or []),
            "drivers": _serialize_drivers(proj.get("drivers")),
        }

    ns_payload: Optional[dict[str, Any]] = None
    ns = north_star(profile)
    if ns and goal.get("kind") != KIND_NORTH_STAR:
        ns_goal = ns.get("training_goal")
        ns_date = parse_date(ns.get("timeline"))
        ns_payload = {
            "training_goal": ns_goal,
            "goal_label": resolve_goal_distance(ns_goal),
            "race_name": ns.get("race_name"),
            "race_date": ns_date.isoformat() if ns_date else ns.get("timeline"),
            "target_s": _round_int(goal_target_s(ns_goal)),
        }

    return {
        "version": RACE_PROJECTION_SCHEMA_VERSION,
        "updated_at": get_now_utc().isoformat(),
        "as_of_date": iso_date(today),
        "trigger": trigger,
        "trigger_workout": trigger_workout,
        "goal_key": goal_key(goal),
        "status": (projection_payload or {}).get("status", "insufficient_data"),
        "active_goal": {
            "kind": goal.get("kind"),
            "training_goal": goal.get("training_goal"),
            "race_name": goal.get("race_name"),
            "race_date": r_day.isoformat() if r_day else goal.get("timeline"),
            "start_date": parse_date(goal.get("goal_set_date")).isoformat()
            if parse_date(goal.get("goal_set_date"))
            else goal.get("goal_set_date"),
            "goal_label": goal_label,
            "planned": bool(goal.get("planned")),
            "before_start": bool(goal.get("before_start")),
            "weeks_remaining": weeks_remaining,
            "sub_goal_step": step,
            "sub_goal_total": total_subs,
        },
        "north_star": ns_payload,
        "window_weeks": win_weeks,
        "key_sessions_count": int(proj_wrap.get("key_sessions_count") or 0),
        "projection": projection_payload,
    }


def projection_includes_workout(cached: Any, active_goal: dict, workout_id: str) -> bool:
    """True when `cached` is a current-version projection for `active_goal` that already includes `workout_id`."""
    if not isinstance(cached, dict):
        return False
    if cached.get("version") != RACE_PROJECTION_SCHEMA_VERSION:
        return False
    if cached.get("goal_key") != goal_key(active_goal):
        return False
    proj = cached.get("projection")
    if not isinstance(proj, dict):
        return False
    want = str(workout_id)
    return any(
        isinstance(s, dict) and str(s.get("workout_id") or "") == want
        for s in (proj.get("sessions_audit") or [])
    )


async def save_projection_to_cache(
    profile: dict,
    race_projection: Optional[dict],
    today: date,
    *,
    trigger: str,
    trigger_workout: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Best-effort write of the active goal's race prediction to Firestore (`users/{user_id}/cache/race_projection`)."""
    user_id = profile_user_id(profile)
    if not user_id:
        return None
    doc = build_race_projection_cache_doc(
        profile, race_projection, today, trigger=trigger, trigger_workout=trigger_workout
    )
    if not doc:
        return None
    try:
        await firestore.save_race_projection(user_id, doc)
    except Exception as exc:
        logger.warning("Ignoring Firestore race-projection cache write error for %s: %s", user_id, exc)
    return doc


async def recompute_and_cache_race_projection(
    tool_context: ToolContext,
    profile: dict,
    today: date,
    *,
    trigger: str,
    settings_raw: Any = None,
    trigger_workout: Optional[dict[str, Any]] = None,
    refresh_analysis_cache: bool = False,
) -> Optional[dict[str, Any]]:
    """Fetches block + rolling-window workouts, PMC, metrics and training log, predicts, and caches."""
    _, goal_label, status = active_race_goal(profile, today)
    user_id = profile_user_id(profile)
    if status != "ok" or not goal_label or not user_id:
        return None

    history_start = required_history_start(profile, today)
    window_start = iso_date(history_start)
    pmc_start = iso_date(min(history_start, today - timedelta(days=PMC_LOOKBACK_DAYS)))
    metrics_start = iso_date(min(history_start, today - timedelta(days=HEALTH_BASELINE_DAYS)))
    today_str = iso_date(today)

    fetches: dict[str, Any] = {
        "workouts": tp_calls.fetch_workouts(tool_context, window_start, today_str),
        "fitness PMC": tp_calls.fetch_fitness(tool_context, pmc_start, today_str),
        "recovery metrics": tp_calls.fetch_metrics(tool_context, metrics_start, today_str),
        "training records": firestore.list_training_records(user_id, window_start, today_str),
    }
    if settings_raw is None:
        fetches["athlete settings"] = tp_calls.fetch_athlete_settings(tool_context)

    raw = await gather_labeled(fetches)
    if raw.get("workouts") is None:
        logger.warning("Skipping race-projection cache refresh: TrainingPeaks workouts unavailable")
        return None

    resolved_settings = settings_raw if settings_raw is not None else raw.get("athlete settings")
    dated_metrics = (
        extract_health_metrics_dated(raw["recovery metrics"]) if raw.get("recovery metrics") else None
    )
    daily_pmc = coerce_mcp_payload(raw["fitness PMC"]).get("daily_data") or [] if raw.get("fitness PMC") else []
    raw_records = raw.get("training records")
    if raw_records is not None:
        sync = await sync_training_log(
            tool_context,
            profile,
            raw["workouts"],
            raw_records,
            thresholds=extract_thresholds(resolved_settings),
            daily_pmc=daily_pmc,
            dated_metrics=dated_metrics,
            since=history_start,
            until=today,
        )
        training_records: Optional[list[dict]] = sync.records
        skip_ids = sync.failed_ids
    else:
        training_records = None
        skip_ids = frozenset()
    fitness_data = summarize_fitness(raw.get("fitness PMC"), profile, today)
    race_projection = await build_goal_prediction(
        tool_context,
        goal_label,
        profile,
        raw["workouts"],
        fitness_data,
        resolved_settings,
        dated_metrics,
        today,
        refresh_cache=refresh_analysis_cache,
        training_records=training_records,
        skip_workout_ids=skip_ids,
    )
    return await save_projection_to_cache(
        profile,
        race_projection,
        today,
        trigger=trigger,
        trigger_workout=trigger_workout,
    )
