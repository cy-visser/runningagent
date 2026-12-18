"""Shared incremental TrainingPeaks -> Firestore `training_log` sync."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
import logging
from typing import Any, Optional

from google.adk.tools import ToolContext

from ...integrations.trainingpeaks import tp_calls
from ..dates import parse_date
from ..parallel_fetch import gather_labeled
from ..runner_identity import profile_user_id
from ..sports import NON_TRAINING_SPORTS, RUN_SPORTS
from ..tp_payloads import coerce_mcp_payload
from ..workout_status import is_workout_completed
from . import telemetry_file
from .record_writer import record_workout

logger = logging.getLogger(__name__)

ANALYSIS_CONCURRENCY = 2  # TP's analysis API rate-limits (429) bursts (3 POSTs per call)
SYNC_MAX_PER_CALL = 20    # newest first; older gaps drain on subsequent calls

_NON_TRAINING_LOWER = frozenset(s.lower() for s in NON_TRAINING_SPORTS)


def _record_sort_key(record: dict[str, Any]) -> tuple[str, str]:
    return (str(record.get("date") or ""), str(record.get("workout_id") or ""))


@dataclass(frozen=True)
class SyncResult:
    """Outcome of syncing missing completed TrainingPeaks workouts into `training_log`."""

    records: list[dict[str, Any]]
    added: list[dict[str, Any]]
    failed: list[dict[str, Any]]
    deferred: list[dict[str, Any]]

    @property
    def failed_ids(self) -> frozenset[str]:
        return frozenset(str(w["id"]) for w in self.failed if w.get("id") is not None)


async def gapfill_one(
    tool_context: ToolContext,
    sem: asyncio.Semaphore,
    profile: dict,
    workout: dict,
    **context: Any,
) -> Optional[dict]:
    """Fetches one unrecorded workout from TP and records it via `record_workout`."""
    async with sem:
        wid = str(workout.get("id"))
        is_run = str(workout.get("sport") or "").strip().lower() in RUN_SPORTS
        fetches = {"meta": tp_calls.fetch_workout_detail(tool_context, wid)}
        if is_run:
            fetches["analysis"] = tp_calls.run_tp_tool(tool_context, "tp_analyze_workout", workout_id=wid)
        raw = await gather_labeled(fetches)
        meta = coerce_mcp_payload(raw["meta"]) if raw.get("meta") else {}
        analysis = coerce_mcp_payload(raw["analysis"]) if raw.get("analysis") else None
        meta_bad = not isinstance(meta, dict) or not meta or bool(meta.get("isError"))
        analysis_bad = is_run and (not isinstance(analysis, dict) or not analysis or bool(analysis.get("isError")))
        if meta_bad or analysis_bad:
            if isinstance(analysis, dict):
                telemetry_file.delete_analysis_file(analysis.get("data_file"))
            return None
        series, start_pos = (
            await asyncio.to_thread(telemetry_file.load_analysis_file, analysis.get("data_file"))
            if isinstance(analysis, dict) and analysis
            else (None, None)
        )
        start_is_utc = bool((analysis or {}).get("startTimestamp"))
        start = (analysis or {}).get("startTimestamp") or workout.get("start_time")
        return await record_workout(
            profile,
            meta,
            analysis,
            series,
            start=start,
            start_position=start_pos,
            start_is_utc=start_is_utc,
            **context,
        )


async def sync_training_log(
    tool_context: ToolContext,
    profile: dict,
    workouts: Optional[list[dict[str, Any]]],
    records: Optional[list[dict[str, Any]]],
    *,
    thresholds: dict[str, Any],
    daily_pmc: Optional[list[dict[str, Any]]],
    dated_metrics: Optional[dict[str, Any]],
    since: Optional[date] = None,
    until: Optional[date] = None,
    max_per_call: int = SYNC_MAX_PER_CALL,
) -> SyncResult:
    """Records completed TP workouts in `[since, until]` missing from `records` (newest first).

    Uses set-diff against `records` rather than `max(date)` so analyzing a newer workout after a gap
    never hides earlier unlogged days. Returns immediately with zero TP calls when `records is None`
    (a failed Firestore read is never treated as an empty log), when the runner has no ID, or when
    every completed workout is already recorded.
    """
    if records is None:
        return SyncResult(records=[], added=[], failed=[], deferred=[])
    base = list(records)
    if not profile_user_id(profile) or not workouts:
        return SyncResult(records=sorted(base, key=_record_sort_key), added=[], failed=[], deferred=[])

    known = {
        str(r.get("workout_id"))
        for r in base
        if isinstance(r, dict) and r.get("workout_id") is not None
    }
    seen: set[str] = set()
    missing: list[dict[str, Any]] = []
    for w in workouts:
        if not isinstance(w, dict) or w.get("id") is None:
            continue
        wid = str(w["id"]).strip()
        if not wid or wid in known or wid in seen:
            continue
        if not is_workout_completed(w):
            continue
        if str(w.get("sport") or "").strip().lower() in _NON_TRAINING_LOWER:
            continue
        if since is not None or until is not None:
            day = parse_date(w.get("date") or w.get("start_time"))
            if day is None:
                continue
            if (since is not None and day < since) or (until is not None and day > until):
                continue
        seen.add(wid)
        missing.append(w)

    if not missing:
        return SyncResult(records=sorted(base, key=_record_sort_key), added=[], failed=[], deferred=[])

    missing.sort(
        key=lambda w: (str(w.get("date") or w.get("start_time") or "")[:10], str(w.get("id") or "")),
        reverse=True,
    )
    cap = max(0, int(max_per_call))
    batch, deferred = missing[:cap], missing[cap:]
    sem = asyncio.Semaphore(ANALYSIS_CONCURRENCY)
    filled = await asyncio.gather(*(
        gapfill_one(
            tool_context,
            sem,
            profile,
            w,
            thresholds=thresholds,
            daily_pmc=daily_pmc,
            dated_metrics=dated_metrics,
        )
        for w in batch
    ))
    added = [r for r in filled if r]
    failed = [w for w, r in zip(batch, filled) if not r]
    merged = sorted(base + added, key=_record_sort_key)
    logger.info(
        "Training-log sync: %d added, %d failed, %d deferred",
        len(added), len(failed), len(deferred),
    )
    return SyncResult(records=merged, added=added, failed=failed, deferred=deferred)


def completed_run_dates(
    records: Optional[list[dict[str, Any]]],
    workouts: Optional[list[dict[str, Any]]],
    *,
    until: Optional[date] = None,
) -> list[date]:
    """Sorted unique run dates across `training_log` records and completed TP workouts (<= `until`).

    Keeps layoff detection accurate even when recent TP runs are deferred or rate-limited during sync.
    """
    days: set[date] = set()
    for r in records or ():
        if not isinstance(r, dict) or str(r.get("sport") or "").strip().lower() not in RUN_SPORTS:
            continue
        d = parse_date(r.get("date"))
        if d is not None and (until is None or d <= until):
            days.add(d)
    for w in workouts or ():
        if not isinstance(w, dict) or str(w.get("sport") or "").strip().lower() not in RUN_SPORTS:
            continue
        if not is_workout_completed(w):
            continue
        d = parse_date(w.get("date") or w.get("start_time"))
        if d is not None and (until is None or d <= until):
            days.add(d)
    return sorted(days)
