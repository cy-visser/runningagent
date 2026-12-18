"""Tests for shared incremental TrainingPeaks -> Firestore `training_log` sync."""

from __future__ import annotations

import asyncio
from datetime import date
import json

from running_coach.integrations import open_meteo
from running_coach.integrations.trainingpeaks import tp_calls
from running_coach.shared.athlete_settings import extract_thresholds
from running_coach.shared.health_metrics import extract_health_metrics_dated
from running_coach.shared.training_log import telemetry_file
from running_coach.shared.training_log.sync import (
    SYNC_MAX_PER_CALL,
    completed_run_dates,
    gapfill_one,
    sync_training_log,
)
from running_coach.tests.fakes import PLAN_PROFILE, SETTINGS


def _context(runner) -> dict:
    return {
        "thresholds": extract_thresholds(SETTINGS),
        "daily_pmc": runner.daily_pmc,
        "dated_metrics": extract_health_metrics_dated({"metrics": runner.metrics}),
    }


def _stub_record(workout: dict, *, laps: list | None = None) -> dict:
    rec = {
        "workout_id": str(workout["id"]),
        "date": workout["date"],
        "sport": workout["sport"],
        "title": workout["title"],
    }
    if laps is not None:
        rec["laps"] = laps
    return rec


def _complete_long_runs(runner) -> None:
    """Gives >14 km fake runs matching lap distance (default CANOVA fixture is 12.93 km)."""
    for w in runner.workouts:
        km = w.get("distance_actual_km") or 0.0
        if w.get("sport") == "Run" and km > 14.0:
            dur_s = round((w.get("duration_actual") or 1.5) * 3600)
            runner.analysis_overrides[str(w["id"])] = {
                "lapData": [{"TotalTimerTime": dur_s, "TotalDistance": km, "AverageHeartRate": 142, "AveragePace": 5.4}],
                "totals": {"Avg heart rate": {"value": 142}, "NGP": {"value": 5.4}, "Duration": {"value": dur_s}},
                "startTimestamp": f"{w['date']}T07:30:00",
                "data_file": runner.data_file_path,
            }


def test_sync_fills_gap_across_sports_and_skips_non_training_and_future(runner):
    _complete_long_runs(runner)
    runner.workouts.extend([
        {
            "id": "w_str_gap",
            "date": "2026-10-22",
            "start_time": "2026-10-22T18:00:00",
            "title": "Lower S&C",
            "sport": "Strength",
            "type": "completed",
            "duration_actual": 0.5,
            "tss_actual": 25.0,
        },
        {
            "id": "w_dayoff",
            "date": "2026-10-21",
            "title": "Rest",
            "sport": "dayoff",
            "type": "completed",
            "duration_actual": 0.1,
        },
        {
            "id": "w_other",
            "date": "2026-10-21",
            "title": "Travel",
            "sport": "Other",
            "type": "completed",
            "duration_actual": 1.0,
        },
        {
            "id": "w_future_done",
            "date": "2026-10-29",
            "title": "Future",
            "sport": "Run",
            "type": "completed",
            "distance_actual_km": 5.0,
            "duration_actual": 0.4,
        },
    ])
    seeded = [
        _stub_record(w) for w in runner.workouts
        if w["type"] == "completed" and w["date"] <= "2026-10-18"
    ]
    for r in seeded:
        runner.training_records[r["workout_id"]] = r

    res = asyncio.run(sync_training_log(
        runner.ctx(),
        PLAN_PROFILE,
        runner.workouts,
        seeded,
        since=date(2026, 10, 1),
        until=date(2026, 10, 27),
        **_context(runner),
    ))

    added_ids = {r["workout_id"] for r in res.added}
    expected_ids = {
        str(w["id"]) for w in runner.workouts
        if w["type"] == "completed"
        and "2026-10-19" <= w["date"] <= "2026-10-27"
        and w["sport"].lower() not in ("dayoff", "other")
    }
    assert added_ids == expected_ids
    assert "w_str_gap" in added_ids
    assert {"w_dayoff", "w_other", "w_future_done"}.isdisjoint(added_ids)
    assert res.failed == [] and res.deferred == []
    # Non-run sports only call tp_get_workout, never tp_analyze_workout.
    analyzed_ids = {kw["workout_id"] for n, kw in runner.tp_calls if n == "tp_analyze_workout"}
    assert "w_str_gap" not in analyzed_ids
    assert all(
        (res.records[i].get("date") or "", res.records[i].get("workout_id") or "")
        <= (res.records[i + 1].get("date") or "", res.records[i + 1].get("workout_id") or "")
        for i in range(len(res.records) - 1)
    )


def test_sync_does_not_skip_gap_when_newer_workout_already_logged(runner):
    _complete_long_runs(runner)
    # Simulates returning after a week away and hitting analyze_workout on the newest day first.
    newest = [w for w in runner.workouts if w["date"] == "2026-10-27" and w["type"] == "completed"]
    assert newest
    seeded = [
        _stub_record(w) for w in runner.workouts
        if w["type"] == "completed" and (w["date"] <= "2026-10-17" or w["date"] == "2026-10-27")
    ]
    res = asyncio.run(sync_training_log(
        runner.ctx(),
        PLAN_PROFILE,
        runner.workouts,
        seeded,
        since=date(2026, 10, 1),
        until=date(2026, 10, 27),
        **_context(runner),
    ))
    added_ids = {r["workout_id"] for r in res.added}
    gap_ids = {
        str(w["id"]) for w in runner.workouts
        if w["type"] == "completed" and "2026-10-18" <= w["date"] <= "2026-10-26"
    }
    assert gap_ids and gap_ids <= added_ids
    fetched_ids = {kw["workout_id"] for n, kw in runner.tp_calls if n == "tp_get_workout"}
    assert all(str(w["id"]) not in fetched_ids for w in newest)


def test_sync_skips_when_records_none_already_synced_or_no_user_id(runner):
    ctx = runner.ctx()
    # Failed Firestore read (records=None) must never be treated as an empty log.
    res_none = asyncio.run(sync_training_log(ctx, PLAN_PROFILE, runner.workouts, None, **_context(runner)))
    assert res_none.records == [] and res_none.added == [] and runner.tp_calls == []

    # Missing runner identity -> 0 TP calls.
    res_no_uid = asyncio.run(sync_training_log(ctx, {}, runner.workouts, [], **_context(runner)))
    assert res_no_uid.added == [] and runner.tp_calls == []

    # Already synced (including a manual/lap-less run record) -> 0 TP calls.
    all_done = [_stub_record(w) for w in runner.workouts if w["type"] == "completed"]
    res_fresh = asyncio.run(sync_training_log(ctx, PLAN_PROFILE, runner.workouts, all_done, **_context(runner)))
    assert res_fresh.added == [] and res_fresh.failed == [] and res_fresh.deferred == []
    assert runner.tp_calls == []


def test_sync_caps_newest_first_and_reports_failed_without_weather_call(runner, monkeypatch):
    _complete_long_runs(runner)
    assert SYNC_MAX_PER_CALL == 20
    completed = sorted(
        (w for w in runner.workouts if w["type"] == "completed"),
        key=lambda w: (w["date"], w["id"]),
        reverse=True,
    )
    assert len(completed) > SYNC_MAX_PER_CALL
    fail_run = next(w for w in completed[:SYNC_MAX_PER_CALL] if w["sport"] == "Run")
    runner.rate_limited_workout_ids.add(fail_run["id"])

    weather_calls = []
    real_wx = open_meteo.get_conditions_at

    def tracked_wx(lat, lon, ts, utc=False):
        weather_calls.append(ts)
        return real_wx(lat, lon, ts, utc=utc)

    monkeypatch.setattr(open_meteo, "get_conditions_at", tracked_wx)

    res = asyncio.run(sync_training_log(
        runner.ctx(), PLAN_PROFILE, runner.workouts, [], until=date(2026, 10, 27), **_context(runner)
    ))
    assert len(res.added) + len(res.failed) == SYNC_MAX_PER_CALL
    assert res.failed_ids == {fail_run["id"]}
    assert len(res.deferred) == len(completed) - SYNC_MAX_PER_CALL
    attempted_ids = {r["workout_id"] for r in res.added} | set(res.failed_ids)
    assert attempted_ids == {w["id"] for w in completed[:SYNC_MAX_PER_CALL]}
    added_runs = sum(1 for r in res.added if r["sport"] == "Run")
    assert len(weather_calls) == added_runs


def test_gapfill_one_deletes_analysis_file_when_meta_errors(runner, monkeypatch, tmp_path):
    monkeypatch.setattr(telemetry_file, "ANALYSIS_DATA_DIR", tmp_path)
    real = tp_calls.run_tp_tool
    leaked = tmp_path / "w_race_5k.json"

    async def meta_fails(ctx, name, /, **kw):
        if name == "tp_get_workout":
            return {"content": [{"type": "text", "text": json.dumps({"isError": True, "message": "503"})}]}
        res = await real(ctx, name, **kw)
        if name == "tp_analyze_workout":
            leaked.write_text('{"data": []}', encoding="utf-8")
            data = json.loads(res["content"][0]["text"])
            data["data_file"] = str(leaked)
            return {"content": [{"type": "text", "text": json.dumps(data)}]}
        return res

    monkeypatch.setattr(tp_calls, "run_tp_tool", meta_fails)
    workout = next(w for w in runner.workouts if w["id"] == "w_race_5k")
    rec = asyncio.run(gapfill_one(runner.ctx(), asyncio.Semaphore(2), PLAN_PROFILE, workout, **_context(runner)))
    assert rec is None
    assert not leaked.exists()


def test_completed_run_dates_unions_records_and_completed_tp_runs():
    records = [
        {"date": "2026-10-10", "sport": "Run"},
        {"date": "2026-10-11", "sport": "Bike"},
    ]
    workouts = [
        {"date": "2026-10-20", "sport": "Run", "type": "completed", "distance_actual_km": 10.0},
        {"date": "2026-10-21", "sport": "Run", "type": "planned", "distance_planned_km": 10.0},
        {"date": "2026-10-22", "sport": "Strength", "type": "completed", "duration_actual": 0.5},
        {"date": "2026-10-29", "sport": "Run", "type": "completed", "distance_actual_km": 5.0},
    ]
    assert completed_run_dates(records, workouts, until=date(2026, 10, 27)) == [
        date(2026, 10, 10),
        date(2026, 10, 20),
    ]
