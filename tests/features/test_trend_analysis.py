"""Behavioural test for the trend analysis feature (`fetch_trend_data`)."""

import asyncio
import json
import re

from datetime import date

from running_coach.features.trend_analysis.fetch_trend_data_tool import fetch_trend_data
from running_coach.features.trend_analysis.helpers.load_capacity import (
    capacity_outlook,
    goal_volume_targets,
    week_tolerated,
)
from running_coach.features.trend_analysis.helpers.pacing import (
    easy_pace_range,
    recent_runs,
    threshold_estimate,
    training_paces,
)
from running_coach.features.trend_analysis.helpers.progress import progress_summary
from running_coach.features.trend_analysis.helpers.weekly_rows import weekly_rows
from running_coach.shared.hr_pace_fit import lt_paces, steady_lap_points
from running_coach.shared.skill_protocol import strip_protocol


def test_trend_analysis_gap_fills_flags_rate_limited_runs_and_builds_web_payload(runner):
    ctx = runner.ctx()
    out = asyncio.run(fetch_trend_data(ctx, weeks=6))
    assert '<skill_protocol name="trend-analysis"' in out  # rubric returned with the data
    out = strip_protocol(out)

    assert "## Trend data: 2026-09-14 to 2026-10-27 (6 weeks)" in out
    assert "added by gap-fill now" in out
    assert "### Weekly rows" in out
    assert "### Load capacity" in out
    # Long runs: history facts only; the coach reasons the distance (no computed target or floor).
    assert "Long-run history (longest run of each of the last " in out
    assert "no computed long-run target" in out and "Long-run target" not in out
    assert "### Pacing" in out
    assert "### Training patterns" not in out and "Load ratio" not in out and "R²" not in out
    assert "Felt strong and controlled" in out
    assert "### Goal context" in out
    assert "- Current block (upcoming block, not started yet): Sub-43 10K, race 2027-02-14" in out
    assert "- North star: Sub-3:15 Marathon, race 2028-04-16" in out
    # The goal-plan table is in the coach instruction; the trend output references it once.
    assert "see GOAL PLAN in your instructions" in out and "| Sub goal | Block | Status |" not in out

    # Facts only in the coach text: no coded verdicts (the web payload keeps its badges).
    for verdict in ("room to go faster", "too hard", "on target", "| Proven", "proven ", "within reach",
                    "untested", "INSUFFICIENT", "-> confirmed", "-> unconfirmed", "🟢", "🟡", "🔴"):
        assert verdict not in out, verdict
    assert "weeks at or above (longest streak " in out
    assert "| Band | Sessions (reps) | Target range | Pace hit | Median pace | Median HR |" in out
    assert "- LTHR check: TP LTHR 172 bpm; " in out

    # 26 weeks: the coach gets the last 8 weekly rows; the web payload keeps every week.
    ctx26 = runner.ctx()
    out26 = strip_protocol(asyncio.run(fetch_trend_data(ctx26, weeks=26)))
    for verdict in ("room to go faster", "proven ", "INSUFFICIENT", "🟢", "🟡", "🔴"):
        assert verdict not in out26, verdict
    assert "| Marker | First | Latest | Best | Change | Higher is better |" in out26
    assert "_LT1/LT2 are strictly interpolated within observed calm/cool HR ranges (no extrapolation)" in out26
    rows_section = out26.split("### Weekly rows", 1)[1].split("###", 1)[0]
    assert "(last 8 of 27 weeks" in rows_section
    assert sum(1 for line in rows_section.splitlines() if line.startswith("| 20")) == 8
    assert len(ctx26.report("trend_report_data")["weeks"]) == 27
    comments = out26.split("### Athlete comments", 1)[1]
    assert "2026-09-01" not in comments and "2026-10-27" in comments   # older non-niggle comments dropped
    assert comments.count("Felt strong and controlled") == 1 and "(x" in comments  # repeated text once

    # Tables are rendered by the web UI from the payload, never spliced into the coach's text.
    assert ctx.state.get("trend_tables") is None
    report = json.loads(json.dumps(ctx.report("trend_report_data")))
    assert report["version"] == 1
    assert len(report["weeks"]) >= 6
    assert report["key_run_label"] == "tempo/threshold"
    progress26 = ctx26.report("trend_report_data")["progress"]
    assert progress26 and all("verdict" not in p and "arrow" in p and "higher_is_better" in p for p in progress26)
    assert ctx26.report("trend_report_data")["progress_basis"]["mode"] in ("window", "post_layoff")
    assert all("proven" in lv and "tolerated_share" in lv for lv in report["levels"])
    assert all("status" in t for t in report["outlook"]["targets"]) and "proven_km" in report["outlook"]

    goal = report["goal"]
    assert goal["training_goal"] == "Sub-43 10K" and goal["label"] == "10K"
    assert goal["race_date"] == "2027-02-14" and goal["goal_s"] == 43 * 60
    assert goal["ctl"]["target_peak"] and len(goal["ctl"]["range"]) == 2
    assert "long_run" not in goal                       # no computed long-run band in the payload
    assert "volume" not in goal                         # no synthetic weekly-volume target path in the payload
    assert "Weekly volume reference" not in out and "block target" not in out
    # Outlook: km gap to each target, never a build-week count derived from a fixed ramp.
    assert all("gap_km" in t and "build_weeks" not in t for t in report["outlook"]["targets"])
    assert "build weeks from current" not in out

    ns = report["north_star"]
    assert ns["training_goal"] == "Sub-3:15 Marathon" and ns["target_s"] == 195 * 60
    assert "equivalent_s" not in ns and "milestones" not in ns

    assert all(
        "implied_goal_s" not in w
        and "implied_ns_s" not in w
        and "lt2_extrapolated" not in w
        and "aerobic_ef" in w
        and "is_layoff" in w
        for w in report["weeks"]
    )
    assert report["paces_note"] is not None
    if report["paces"]:
        assert {"name", "pace"} <= set(report["paces"][0])

    # Rate-limiting an otherwise valid 12.5 km run prevents it from being recorded and flags its week.
    runner.training_records.clear()
    runner.rate_limited_workout_ids.add("w137")
    flagged = asyncio.run(fetch_trend_data(runner.ctx(), weeks=6))
    assert "w137" not in runner.training_records
    assert "unrecorded)" in flagged


def test_trend_analysis_running_dynamics_backfill_does_not_mark_weeks_incomplete(runner):
    # Initial fill populates all records, then simulate stale pre-dynamics records missing dynamics_version.
    base_ctx = runner.ctx()
    asyncio.run(fetch_trend_data(base_ctx, weeks=6))
    base_complete = {w["week"]: w["complete"] for w in base_ctx.report("trend_report_data")["weeks"]}
    run_ids = [
        wid for wid, r in runner.training_records.items()
        if str(r.get("sport") or "").lower() == "run"
    ]
    assert run_ids
    for wid in run_ids:
        runner.training_records[wid].pop("dynamics_version", None)
    # Rate-limiting one stale run during dynamics backfill must NOT make any previously complete week incomplete!
    runner.rate_limited_workout_ids.add(run_ids[0])

    ctx = runner.ctx()
    asyncio.run(fetch_trend_data(ctx, weeks=6))
    after_complete = {w["week"]: w["complete"] for w in ctx.report("trend_report_data")["weeks"]}
    assert after_complete == base_complete
    # Other stale runs were upgraded to dynamics_version == 1.
    upgraded = [
        wid for wid in run_ids[1:]
        if runner.training_records[wid].get("dynamics_version") == 1
    ]
    assert len(upgraded) >= 1

    # Now populate laps with realistic RD across the 6-week window and verify trends + facts-only text.
    runner.rate_limited_workout_ids.clear()
    for wid in run_ids:
        rec = runner.training_records[wid]
        rec["dynamics_version"] = 1
        for lap in rec.get("laps") or []:
            lap["cadence"] = 172.0
            lap["gct_ms"] = 254.0
            lap["stride_m"] = 1.11
            lap["vert_osc_cm"] = 9.5
            lap["vert_ratio_pct"] = 8.56
        rec["late_drift"] = {
            "scope": "session",
            "speed_delta_pct": -0.5,
            "gct_delta_ms": 3.0,
            "cadence_delta": -1.0,
            "stride_delta_pct": -0.5,
            "vr_delta_pp": 0.1,
            "fatigue_flag": False,
        }

    ctx2 = runner.ctx()
    out2 = strip_protocol(asyncio.run(fetch_trend_data(ctx2, weeks=6)))
    assert "### Running dynamics & form" in out2
    assert "Running mechanics by pace band" in out2
    for verdict in ("🟢", "🟡", "🔴", "proven ", "on target"):
        assert verdict not in out2, verdict
    dyn = ctx2.report("trend_report_data")["dynamics"]
    assert dyn is not None and dyn["ref_pace_s"] is not None
    assert dyn["bands"] and dyn["late_fade"]["checked"] >= 1
    assert any(w["rd_gct_ms"] is not None for w in ctx2.report("trend_report_data")["weeks"])


def _lap(dur_s: float, speed_ms: float, hr: float, cadence: float = 172.0) -> dict:
    return {
        "duration_s": dur_s,
        "distance_m": dur_s * speed_ms,
        "speed_ms": speed_ms,
        "hr": hr,
        "cadence": cadence,
    }


def _run_rec(day: str, laps: list[dict], **extra) -> dict:
    dist_km = round(sum(l["distance_m"] for l in laps) / 1000.0, 2)
    rec = {
        "workout_id": f"w-{day}-{extra.get('title', 'run')}",
        "date": day,
        "sport": "Run",
        "kind": "easy",
        "title": "Easy run",
        "distance_km": dist_km,
        "duration_s": sum(l["duration_s"] for l in laps),
        "tss": 50.0,
        "laps": laps,
        "thresholds": {"lthr": 172.0, "threshold_speed": 3.5},
    }
    rec.update(extra)
    return rec


def test_steady_lap_points_filters_walks_races_intervals_and_weather_while_coalescing():
    lthr, thr = 172.0, 3.5
    # Two adjacent 1-km steady auto-laps (~333 s each) coalesce to 666 s >= 360 s.
    clean = _run_rec("2026-11-20", [_lap(333, 3.0, 142), _lap(333, 3.02, 144)])
    slow_walk = _run_rec("2026-11-21", [_lap(520, 1.9, 138, cadence=160)])
    low_cad_walk = _run_rec("2026-11-22", [_lap(520, 2.7, 138, cadence=118)])
    race = _run_rec("2026-11-23", [_lap(600, 3.3, 162)], title="City Marathon", kind="race")
    hot = _run_rec("2026-11-24", [_lap(600, 3.0, 145)], weather={"feels_like_c": 22.0})
    windy = _run_rec("2026-11-25", [_lap(600, 3.0, 145)], weather={"wind_kmh": 22.0})
    interval = _run_rec(
        "2026-11-26",
        [
            _lap(600, 2.9, 136),
            _lap(150, 3.9, 160),
            _lap(120, 2.0, 130),
            _lap(150, 3.9, 164),
            _lap(540, 2.7, 154),  # drifted cool-down must be excluded
        ],
    )
    bike = _run_rec("2026-11-27", [_lap(900, 8.0, 140)], sport="Bike")

    pts = steady_lap_points([clean, slow_walk, low_cad_walk, race, hot, windy, interval, bike], lthr, thr)
    assert len(pts) == 1
    assert pts[0][3] == date(2026, 11, 20)
    assert round(pts[0][2]) == 666


def test_lt_paces_strictly_interpolates_blanks_idle_weeks_and_clips_layoff():
    lthr, lt1, thr = 172.0, 148.0, 3.5
    pre_layoff = [
        _run_rec("2026-10-25", [_lap(600, 2.8, 136)]),
        _run_rec("2026-10-26", [_lap(600, 3.0, 144)]),
        _run_rec("2026-10-27", [_lap(600, 3.15, 152)]),
        _run_rec("2026-10-28", [_lap(600, 3.35, 162)]),
        _run_rec("2026-10-29", [_lap(600, 3.55, 174)]),
    ]
    # All points bracket both lt1 (148) and lthr (172).
    active = lt_paces(pre_layoff, date(2026, 11, 1), lthr, lt1, threshold_speed=thr)
    assert active["lt1_pace_s"] is not None and active["lt2_pace_s"] is not None

    # Peak HR capped at 161 bpm -> LT1 interpolates, LT2 must NOT extrapolate.
    no_lt2 = lt_paces(pre_layoff[:-1] + [_run_rec("2026-10-29", [_lap(600, 3.32, 160)])], date(2026, 11, 1), lthr, lt1, threshold_speed=thr)
    assert no_lt2["lt1_pace_s"] is not None and no_lt2["lt2_pace_s"] is None

    # No run in the trailing 7 days (2026-11-02..2026-11-08) -> both None.
    idle = lt_paces(pre_layoff, date(2026, 11, 8), lthr, lt1, threshold_speed=thr)
    assert idle == {"lt1_pace_s": None, "lt2_pace_s": None}

    # Single comeback run after a >= 10-day layoff clips pre-layoff points (< 5 pts left).
    comeback = pre_layoff + [_run_rec("2026-11-16", [_lap(600, 2.9, 146)])]
    clipped = lt_paces(comeback, date(2026, 11, 18), lthr, lt1, threshold_speed=thr)
    assert clipped == {"lt1_pace_s": None, "lt2_pace_s": None}


def test_pacing_clips_layoff_filters_bikes_computes_z2_iqr_and_keeps_tp_separate():
    lthr, tp_speed = 172.0, 3.5
    zones = [{"min": 100, "max": 129}, {"min": 130, "max": 148}]
    records = [
        _run_rec("2026-10-25", [_lap(600, 3.5, 165)]),               # pre-layoff threshold
        _run_rec("2026-11-18", [_lap(600, 2.8, 138)]),               # 357 s/km
        _run_rec("2026-11-20", [_lap(600, 3.0, 142)]),               # 333 s/km
        _run_rec("2026-11-22", [_lap(600, 3.2, 146)]),               # 312.5 s/km
        _run_rec("2026-11-24", [_lap(900, 3.25, 153)]),              # 89% LTHR (MP, not threshold)
        _run_rec("2026-11-25", [_lap(1200, 8.0, 140)], sport="Bike"),
    ]
    selected, eff_start, layoff_days = recent_runs(records, date(2026, 12, 1), weeks=6)
    assert eff_start == date(2026, 11, 18) and layoff_days == 23
    assert all(r["sport"] == "Run" for r in selected) and len(selected) == 4

    easy = easy_pace_range(selected, zones, lthr, threshold_speed=tp_speed)
    assert easy is not None and easy["laps"] == 3
    assert round(easy["fast_s"]) == 312 and round(easy["slow_s"]) == 357

    thr = threshold_estimate(selected, lthr, tp_speed)
    assert thr is not None and thr["observed_speed"] is None and thr["tp_speed"] == tp_speed
    rows = training_paces(thr["observed_speed"], easy)
    assert len(rows) == 1 and rows[0][0].startswith("Easy (Z2")


def test_weekly_rows_ignores_strides_marks_layoff_and_flags_windy_ef():
    stride_run = _run_rec(
        "2026-11-24",
        [_lap(1800, 3.0, 142)],
        kind="quality",  # legacy stale tag; only 20 s strides should not count as quality
        work_intervals=[
            {"duration_s": 20.0, "pct_lthr": 0.90, "target": {"metric": "percentOfThresholdPace", "lo": 105, "hi": 115}}
        ],
    )
    records = [
        _run_rec("2026-10-30", [_lap(1800, 3.0, 142)]),
        _run_rec("2026-11-18", [_lap(1800, 3.0, 142)]),
        stride_run,
        _run_rec("2026-12-01", [_lap(1800, 2.9, 145)], weather={"wind_kmh": 24.0}),
    ]
    rows = {r["week"].isoformat(): r for r in weekly_rows(records, [], {}, date(2026, 10, 26), date(2026, 12, 6), lthr=172.0, lt1_hr=148.0, threshold_speed=3.5)}
    assert rows["2026-11-02"]["is_layoff"] is True
    assert rows["2026-11-09"]["is_layoff"] is True
    assert rows["2026-11-23"]["quality"] == 0
    assert rows["2026-11-30"]["ef_confounded"] is True
    assert "wind ≥ 20 km/h" in (rows["2026-11-30"]["ef_confound_reason"] or "")
    assert rows["2026-11-30"]["easy_ef"] is None


def test_progress_summary_scopes_post_layoff_keeps_full_best_and_uses_neutral_arrows():
    rows = [
        {"week": date(2026, 10, 19), "complete": True, "km": 70.0, "key_decoupling": 2.1},
        {"week": date(2026, 10, 26), "complete": True, "km": 60.0, "key_decoupling": 3.5},
        {"week": date(2026, 11, 2), "complete": True, "km": 0.0, "is_layoff": True},
        {"week": date(2026, 11, 16), "complete": True, "km": 15.0},
        {"week": date(2026, 11, 23), "complete": True, "km": 25.0},
    ]
    items, basis = progress_summary(rows, "5K", layoff_info=(date(2026, 11, 17), 15))
    assert basis == {"mode": "post_layoff", "since": "2026-11-17", "layoff_days": 15}
    by_key = {p["key"]: p for p in items}
    assert "key_decoupling" not in by_key
    assert by_key["km"]["first"] == "15" and by_key["km"]["latest"] == "25"
    assert by_key["km"]["best"] == "70 (wk 2026-10-19)"
    assert by_key["km"]["arrow"] == "↑" and "verdict" not in by_key["km"]


def test_load_capacity_goal_targets_statuses_and_confounded_ef():
    profile = {
        "goal_type": "plan",
        "north_star": {"goal": "Sub-3:20 Marathon", "race_date": "2027-04-18"},
        "sub_goals": [{"goal": "Sub-21 5K", "start_date": "2026-11-16", "race_date": "2027-01-17"}],
    }
    targets = goal_volume_targets(profile, date(2026, 12, 10), proven_km=30)
    assert targets == [49, 84]

    rows = [
        {"complete": True, "km": 50.0, "tss": 200.0},
        {"complete": True, "km": 50.0, "tss": 200.0},
        {"complete": False, "km": 10.0, "tss": 40.0},  # incomplete week skipped
        {"complete": True, "km": 50.0, "tss": 200.0},
        {"complete": True, "km": 50.0, "tss": 200.0},
        {"complete": True, "km": 70.0, "tss": 250.0},
    ]
    outlook = capacity_outlook(rows, [{"level": 50, "proven": True}], targets=[50, 65, 85])
    assert [t["status"] for t in outlook["targets"]] == ["proven", "run, not sustained", "untested"]

    assert week_tolerated({"easy_ef": 1.30}, {"easy_ef": 1.20, "ef_confounded": True}) is True
    assert week_tolerated({"easy_ef": 1.30}, {"easy_ef": 1.20, "ef_confounded": False}) is False



def test_trend_gapfill_is_capped_per_call_newest_first_and_does_not_write_projection_cache(runner):
    from running_coach.shared.training_log.sync import SYNC_MAX_PER_CALL

    assert SYNC_MAX_PER_CALL == 20
    out = asyncio.run(fetch_trend_data(runner.ctx(), weeks=12))
    detail_ids = [kw["workout_id"] for n, kw in runner.tp_calls if n == "tp_get_workout"]
    assert len(set(detail_ids)) == SYNC_MAX_PER_CALL
    newest = max(runner.training_records.values(), key=lambda r: r["date"])["date"]
    assert newest == "2026-10-27" or newest >= "2026-10-25"
    assert "still waiting (gap-fill is capped at 20 per call" in out
    # The trend's short-window estimate never overwrites the shared race-projection cache.
    assert runner.race_projection_cache == {}

    # The next call fills the remaining (older) workouts.
    runner.tp_calls.clear()
    before = len(runner.training_records)
    asyncio.run(fetch_trend_data(runner.ctx(), weeks=12))
    assert len(runner.training_records) > before


def test_trend_shares_per_call_budget_between_gapfill_and_dynamics_backfill(runner):
    from running_coach.shared.training_log.sync import SYNC_MAX_PER_CALL

    asyncio.run(fetch_trend_data(runner.ctx(), weeks=12))
    for rec in runner.training_records.values():
        rec.pop("dynamics_version", None)
    runner.tp_calls.clear()
    asyncio.run(fetch_trend_data(runner.ctx(), weeks=12))
    detail_ids = [kw["workout_id"] for n, kw in runner.tp_calls if n == "tp_get_workout"]
    assert len(set(detail_ids)) <= SYNC_MAX_PER_CALL


def test_trend_load_capacity_uses_tp_volume_when_workouts_are_unrecorded(runner):
    # Every analysis is rate-limited: no run reaches the training log, but TP still lists the volume.
    runner.rate_limited_workout_ids.update(w["id"] for w in runner.workouts)
    out = asyncio.run(fetch_trend_data(runner.ctx(), weeks=6))
    cap = out.split("### Load capacity", 1)[1]
    assert "highest week 0 km" not in cap
    assert int(re.search(r"Load capacity: highest week (\d+) km", cap).group(1)) >= 50
