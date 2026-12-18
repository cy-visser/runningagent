"""Internal zero-LLM tool for computing and caching Calendar-Year Annual Reviews in Firestore."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import json
import logging
from typing import Any, Awaitable, Callable, Optional

from google.adk.tools import FunctionTool, ToolContext

from ...integrations import firestore
from ...integrations.trainingpeaks import tp_calls
from ...shared.athlete_settings import extract_hr_zones, extract_thresholds
from ...shared.dates import get_now_utc, get_today_date, iso_date, parse_date
from ...shared.parallel_fetch import gather_labeled
from ...shared.runner_identity import profile_user_id
from ...shared.tp_payloads import coerce_mcp_payload
from ...shared.training_log.sync import sync_training_log
from ...shared.ui_channel import reply
from .helpers.aggregation import aggregate_year, calendar_year_window
from .helpers.fitness_progress import (
    PEAK_DISTANCES,
    compute_fitness_shift,
    format_peak_performances,
)
from .helpers.year_data import (
    compact_race_detail,
    window_daily_pmc,
    window_events,
    window_health,
    window_workouts,
)
from .helpers.payload import (
    YEAR_REVIEW_VERSION,
    build_year_index_entry,
    build_year_review_payload,
)
from .helpers.races import detect_main_races, enrich_races_with_details

logger = logging.getLogger(__name__)

PEAKS_CONCURRENCY = 3
RACE_DETAIL_CONCURRENCY = 3
YEAR_REVIEW_COLD_SYNC_DAYS = 28


async def _safe_fetch_events(
    fetch_events_fn: Callable[[date, date], Awaitable[list[dict[str, Any]]]],
    start: date,
    end: date,
) -> Optional[list[dict[str, Any]]]:
    try:
        return await fetch_events_fn(start, end)
    except Exception as exc:
        logger.warning("Best-effort tp_get_events failed during annual review: %s", exc)
        return None


async def _safe_fetch_peaks(
    fetch_peak_fn: Callable[[str, str, str], Awaitable[Any]],
    start_iso: str,
    end_iso: str,
) -> dict[str, dict[str, Any]]:
    sem = asyncio.Semaphore(PEAKS_CONCURRENCY)

    async def _one(pr_type: str) -> tuple[str, dict[str, Any]]:
        async with sem:
            try:
                raw = await fetch_peak_fn(pr_type, start_iso, end_iso)
                return pr_type, coerce_mcp_payload(raw) if raw else {}
            except Exception as exc:
                logger.debug("Ignoring tp_get_peaks(%s, %s..%s) failure: %s", pr_type, start_iso, end_iso, exc)
                return pr_type, {}

    results = await asyncio.gather(*(_one(pr_type) for pr_type, _, _, _ in PEAK_DISTANCES))
    return dict(results)


async def _fetch_race_details(
    fetch_workout_fn: Callable[[str], Awaitable[Any]],
    workout_ids: list[str],
) -> dict[str, dict[str, Any]]:
    if not workout_ids:
        return {}
    sem = asyncio.Semaphore(RACE_DETAIL_CONCURRENCY)

    async def _one(wid: str) -> tuple[str, dict[str, Any]]:
        async with sem:
            try:
                raw = await fetch_workout_fn(wid)
                parsed = coerce_mcp_payload(raw) if raw else {}
                return wid, {} if parsed.get("isError") else parsed
            except Exception as exc:
                logger.debug("Ignoring tp_get_workout(%s) race enrichment failure: %s", wid, exc)
                return wid, {}

    results = await asyncio.gather(*(_one(wid) for wid in workout_ids))
    return {wid: data for wid, data in results if data}


async def compile_and_cache_annual_review(
    *,
    user_id: str,
    profile: dict[str, Any],
    year: int,
    today: date,
    force_full: bool,
    fetch_workouts_fn: Callable[[date, date], Awaitable[list[dict[str, Any]]]],
    fetch_events_fn: Callable[[date, date], Awaitable[list[dict[str, Any]]]],
    fetch_health_fn: Callable[[date, date], Awaitable[dict[str, Any]]],
    fetch_fitness_fn: Callable[[str, str], Awaitable[Any]],
    fetch_settings_fn: Callable[[], Awaitable[Any]],
    fetch_peak_fn: Callable[[str, str, str], Awaitable[Any]],
    fetch_workout_fn: Callable[[str], Awaitable[Any]],
    sync_records_fn: Optional[
        Callable[
            [
                list[dict[str, Any]],
                list[dict[str, Any]],
                dict[str, Any],
                list[dict[str, Any]],
                dict[str, Any],
                date,
                date,
            ],
            Awaitable[list[dict[str, Any]]],
        ]
    ] = None,
) -> dict[str, Any]:
    """Computes and persists `year_review_{year}` and `year_review_index` (only computed payloads are cached).

    A finished year never changes, so its cached payload is reused (zero TP calls) unless `force_full`; the
    current year is recomputed from a full Jan 1..today fetch. Nothing is saved when the workouts or fitness
    fetch failed (`status: fetch_failed`): a failed read must never replace a good cached year.
    Shared by the zero-LLM ADK quick action tool and the standalone historical backfill script.
    """
    start, end, is_complete = calendar_year_window(year, today)
    start_iso, end_iso = iso_date(start), iso_date(end)

    if is_complete and not force_full:
        existing = await firestore.get_cached_year_review(user_id, year)
        if (
            isinstance(existing, dict)
            and existing.get("version") == YEAR_REVIEW_VERSION
            and existing.get("is_complete") is True
        ):
            await firestore.upsert_year_review_index(user_id, build_year_index_entry(existing))
            total_w = int((existing.get("kpis") or {}).get("total_workouts") or 0)
            return {
                "status": "ready" if total_w > 0 else "empty",
                "year": year,
                "mode": "cached",
                "is_complete": True,
                "workouts": total_w,
                "races": len(existing.get("races") or []),
            }

    raw = await gather_labeled({
        "workouts": fetch_workouts_fn(start, end),
        "fitness": fetch_fitness_fn(start_iso, end_iso),
        "events": _safe_fetch_events(fetch_events_fn, start, end),
        "health": fetch_health_fn(start, end),
        "athlete_settings": fetch_settings_fn(),
        "records": firestore.list_training_records(user_id, start_iso, end_iso),
        "peaks": _safe_fetch_peaks(fetch_peak_fn, start_iso, end_iso),
    })
    if raw.get("workouts") is None or raw.get("fitness") is None:
        failed = [k for k in ("workouts", "fitness") if raw.get(k) is None]
        return {"status": "fetch_failed", "year": year, "mode": "full", "is_complete": is_complete, "failed": failed}

    workouts = window_workouts(raw["workouts"], start, end)
    events = window_events(raw.get("events") or [], start, end)
    dated_metrics = window_health(raw.get("health") or {}, start, end)
    daily_pmc = window_daily_pmc(coerce_mcp_payload(raw["fitness"]).get("daily_data") or [], start, end)
    fresh_peaks = raw.get("peaks") or {}

    raw_records = raw.get("records")
    records = raw_records or []
    thresholds = extract_thresholds(raw.get("athlete_settings"))
    if sync_records_fn is not None and raw_records is not None:
        rec_dates = [d for r in records if isinstance(r, dict) and (d := parse_date(r.get("date"))) is not None]
        if rec_dates:
            # Catch up from the earliest logged record in this year (incl. sealing late Dec in Jan),
            # without backfilling pre-log historical months.
            sync_since: Optional[date] = max(start, min(rec_dates))
        elif not is_complete:
            sync_since = max(start, today - timedelta(days=YEAR_REVIEW_COLD_SYNC_DAYS))
        else:
            sync_since = None
        if sync_since is not None:
            records = await sync_records_fn(
                workouts, records, thresholds, daily_pmc, dated_metrics, sync_since, end
            )
    zones = extract_hr_zones(raw.get("athlete_settings"))
    lthr = thresholds.get("lthr")
    lt1_hr = zones[1]["max"] if len(zones) >= 2 else None

    peaks = format_peak_performances(fresh_peaks, profile, start, end)
    races, unlogged_race_ids = detect_main_races(
        profile=profile,
        workouts=workouts,
        records=records,
        events=events,
        daily_pmc=daily_pmc,
        start=start,
        today=end,
        lthr=lthr,
    )

    race_details = {
        wid: compact_race_detail(detail)
        for wid, detail in (await _fetch_race_details(fetch_workout_fn, unlogged_race_ids)).items()
    }
    if race_details:
        enrich_races_with_details(races, race_details, lthr=lthr)

    aggregated = aggregate_year(
        year=year,
        workouts=workouts,
        records=records,
        daily_pmc=daily_pmc,
        races=races,
        start=start,
        end=end,
        is_complete=is_complete,
    )
    fitness_shift = compute_fitness_shift(
        records=records,
        weekly=aggregated["weekly"],
        dated_metrics=dated_metrics,
        start=start,
        today=end,
        lthr=lthr,
        lt1_hr=lt1_hr,
    )
    runner_name = (
        f"{profile.get('firstname') or ''} {profile.get('lastname') or ''}".strip()
        or str(profile.get("email") or "Runner")
    )
    payload = build_year_review_payload(
        now=get_now_utc(),
        year=year,
        start=start,
        end=end,
        is_complete=is_complete,
        runner_name=runner_name,
        aggregated=aggregated,
        races=races,
        fitness_shift=fitness_shift,
        peaks=peaks,
    )
    await asyncio.gather(
        firestore.save_year_review(user_id, year, payload),
        firestore.upsert_year_review_index(user_id, build_year_index_entry(payload)),
    )
    status = "ready" if payload["kpis"]["total_workouts"] > 0 else "empty"
    return {
        "status": status,
        "year": year,
        "mode": "full",
        "is_complete": is_complete,
        "workouts": payload["kpis"]["total_workouts"],
        "races": len(payload["races"]),
    }


async def refresh_year_review(
    tool_context: ToolContext,
    year: Optional[int] = None,
    force_full: bool = False,
) -> str:
    """Computes a calendar-year Annual Review (Jan 1 – Dec 31) and persists it to Firestore."""
    tool_context.actions.skip_summarization = True
    profile = tool_context.state.get("user_profile") or {}
    user_id = profile_user_id(profile)
    if not user_id:
        return json.dumps({"status": "no_profile"})

    today = get_today_date()
    target_year = int(year) if year is not None else today.year
    if target_year < 2000 or target_year > today.year:
        return json.dumps({"status": "invalid_year", "year": target_year})

    async def _sync_records(
        ws: list[dict[str, Any]],
        recs: list[dict[str, Any]],
        thr: dict[str, Any],
        pmc: list[dict[str, Any]],
        health: dict[str, Any],
        since: date,
        until: date,
    ) -> list[dict[str, Any]]:
        return (
            await sync_training_log(
                tool_context,
                profile,
                ws,
                recs,
                thresholds=thr,
                daily_pmc=pmc,
                dated_metrics=health,
                since=since,
                until=until,
            )
        ).records

    result = await compile_and_cache_annual_review(
        user_id=user_id,
        profile=profile,
        year=target_year,
        today=today,
        force_full=bool(force_full),
        fetch_workouts_fn=lambda s, e: tp_calls.fetch_workouts(tool_context, s, e),
        fetch_events_fn=lambda s, e: tp_calls.fetch_events(tool_context, s, e),
        fetch_health_fn=lambda s, e: tp_calls.fetch_metrics_range(tool_context, s, e),
        fetch_fitness_fn=lambda s, e: tp_calls.fetch_fitness(tool_context, s, e),
        fetch_settings_fn=lambda: tp_calls.fetch_athlete_settings(tool_context),
        fetch_peak_fn=lambda pr_type, s, e: tp_calls.run_tp_tool(
            tool_context, "tp_get_peaks", sport="Run", pr_type=pr_type, start_date=s, end_date=e
        ),
        fetch_workout_fn=lambda wid: tp_calls.fetch_workout_detail(tool_context, wid),
        sync_records_fn=_sync_records,
    )
    if result["status"] == "fetch_failed":
        reply(tool_context, f"I couldn't refresh your {target_year} annual review: TrainingPeaks didn't return "
                            "your data. Your saved review is unchanged; please try again in a few minutes.")
    return json.dumps(result)


refresh_year_review_tool = FunctionTool(refresh_year_review)
