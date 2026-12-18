"""Behavioural test for the plan audit feature (`fetch_plan_audit_data`)."""

import asyncio
from datetime import date, timedelta
import json
import re

from running_coach.features.plan_audit.fetch_plan_audit_data_tool import (
    fetch_plan_audit_data,
)


def test_plan_audit_surfaces_goal_context_long_run_facts_and_web_payload(runner):
    # Add a Rest Day placeholder note (must be skipped) alongside real notes.
    runner.notes.append({"id": "n_rest", "date": "2026-11-16", "title": "Rest Day", "description": ""})
    ctx = runner.ctx()
    out = asyncio.run(fetch_plan_audit_data(ctx, weeks_forward=4, weeks_back=1))

    assert "**Audit Context:**" in out
    assert "transition week, outside 10K block" in out
    # Long run & weekly volume: measured facts only (12-week history, peak, streak, recent active mean,
    # week-over-week vs prior, longest runs); no synthetic volume path, block target, floor, cap, or flag.
    assert "12 wk to 10K" in out and "LR 14 km (" in out
    assert "- Last 12 complete weeks (oldest first): weekly km `" in out
    assert "peak " in out and "-wk streak >= 50 km" in out and "recent 4-wk active mean " in out
    assert "- Longest runs (last 6 complete weeks, oldest first): `" in out and "12-wk max " in out
    for computed in (
        "north-star floor",
        "Long-run rule",
        "cap 1",
        "target 24",
        "below target",
        "Volume reference",
        "block target",
        "vs path",
        "path ",
    ):
        assert computed not in out, computed
    assert "Work trip to Berlin" in out
    assert "Rest Day" not in out
    # Single-sport-per-day sessions omit 10-digit [workout_id]s (stage_workout_changes resolves by date + sport).
    session_lines = [ln for ln in out.splitlines() if ln.startswith("  Sessions: ")]
    assert session_lines and not any(re.search(r"\[w_\w+\]", ln) for ln in session_lines)

    # Planned weeks report measured facts only (km + vs prior), never a coded ramp verdict or target path.
    assert "44.5 km (" in out and "vs prior" in out
    header_lines = [ln for ln in out.splitlines() if ln.startswith("* **")]
    assert header_lines and not any("⚠" in ln or "10%" in ln or "%/week" in ln or "path" in ln for ln in header_lines)

    report = json.loads(json.dumps(ctx.state.get("audit_report_data")))
    assert report["version"] == 1
    assert len(report["weeks"]) >= 4
    assert "volume_reference" not in report
    long_runs = [w["long_run"] for w in report["weeks"] if w.get("long_run")]
    assert long_runs and all("⚠" not in lr and "target" not in lr for lr in long_runs)
    assert all("vs_prior_pct" in w and "volume" not in w for w in report["weeks"])

    # Late in the block: nothing planned is reported as a fact without a synthetic target path.
    late = asyncio.run(fetch_plan_audit_data(runner.ctx(), start_date="2027-01-25", end_date="2027-02-07"))
    assert "(2 wk to 10K): 0.0 km (no runs planned)" in late
    assert "(1 wk to 10K): 0.0 km (no runs planned)" in late


def test_plan_audit_caches_12_week_volume_history_in_firestore_for_the_current_iso_week(runner):
    # 1. Cold cache: pulls 12-week history from TrainingPeaks and stores weekly totals + fetched_at in Firestore.
    asyncio.run(fetch_plan_audit_data(runner.ctx(), start_date="2026-11-16", end_date="2026-12-13"))
    cached = runner.volume_history_cache.get("alex_runner")
    assert cached and cached.get("fetched_at") and len(cached.get("weeks") or []) == 12
    first_ts = cached["fetched_at"]
    workout_ranges_cold = [
        (kw["start_date"][:10], kw["end_date"][:10])
        for name, kw in runner.tp_calls
        if name == "tp_get_workouts"
    ]
    assert len(workout_ranges_cold) == 2  # audited window + 12-week baseline fetch

    # 2. Same ISO week (Tue -> Sun): Firestore cache hit -> zero 12-week history tp_get_workouts call.
    runner.tp_calls.clear()
    runner.now = runner.now + timedelta(days=5)
    warm_out = asyncio.run(fetch_plan_audit_data(runner.ctx(), start_date="2026-11-16", end_date="2026-12-13"))
    assert "- Last 12 complete weeks (oldest first): weekly km `" in warm_out
    workout_ranges_warm = [
        (kw["start_date"][:10], kw["end_date"][:10])
        for name, kw in runner.tp_calls
        if name == "tp_get_workouts"
    ]
    assert workout_ranges_warm == [("2026-11-09", "2026-12-13")]
    assert runner.volume_history_cache["alex_runner"]["fetched_at"] == first_ts

    # 3. Next ISO week (only 6 days old): the 12 complete weeks moved on -> repulls and updates the timestamp.
    runner.tp_calls.clear()
    runner.now = runner.now + timedelta(days=1)
    stale_out = asyncio.run(fetch_plan_audit_data(runner.ctx(), start_date="2026-12-07", end_date="2026-12-27"))
    assert "- Last 12 complete weeks (oldest first): weekly km `" in stale_out
    workout_ranges_stale = [
        (kw["start_date"][:10], kw["end_date"][:10])
        for name, kw in runner.tp_calls
        if name == "tp_get_workouts"
    ]
    assert len(workout_ranges_stale) == 2
    assert runner.volume_history_cache["alex_runner"]["fetched_at"] > first_ts


def _span_days(kw: dict) -> int:
    return (date.fromisoformat(kw["end_date"][:10]) - date.fromisoformat(kw["start_date"][:10])).days


def test_plan_audit_over_90_days_is_chunked_and_populated(runner):
    # Regression: "audit from today until 7 Feb 2027" (> 90 days) came back as an empty schedule because
    # TrainingPeaks rejects list ranges > 90 days and the error was coerced to [].
    # Also verify same-day same-sport planned sessions include [workout_id] + @HH:MM for disambiguation.
    runner.workouts.extend([
        {
            "id": "w_far_am", "date": "2027-02-03", "start_time": "2027-02-03T07:30:00", "title": "Far Tempo Run",
            "sport": "Run", "type": "planned", "distance_planned_km": 11.0, "duration_planned": 0.9,
            "tss_planned": 70.0,
        },
        {
            "id": "w_far_pm", "date": "2027-02-03", "start_time": "2027-02-03T18:00:00", "title": "Shakeout Double",
            "sport": "Run", "type": "planned", "distance_planned_km": 5.0, "duration_planned": 0.45,
            "tss_planned": 28.0,
        },
    ])
    runner.notes.append({"id": "n_far", "date": "2027-02-01", "title": "Taper starts", "description": ""})
    ctx = runner.ctx()
    out = asyncio.run(fetch_plan_audit_data(ctx, start_date="2026-10-27", end_date="2027-02-07"))

    list_calls = [kw for name, kw in runner.tp_calls if name in ("tp_get_workouts", "tp_list_notes")]
    assert list_calls and all(_span_days(kw) <= 90 for kw in list_calls)
    assert "Run@07:30 'Far Tempo Run' 11km [w_far_am]; Run@18:00 'Shakeout Double' 5km [w_far_pm]" in out
    assert "Taper starts" in out
    assert "Threshold 2 x 15'" in out           # planned sessions near the start of the window too
    assert "unavailable" not in out.lower()
    report = ctx.state.get("audit_report_data")
    assert report and len(report["weeks"]) == 15


def test_plan_audit_reports_tp_failure_instead_of_empty_schedule(runner):
    runner.failing_tools.add("tp_get_workouts")
    ctx = runner.ctx()
    out = asyncio.run(fetch_plan_audit_data(ctx, weeks_forward=4, weeks_back=1))

    assert out.startswith("Error:")
    assert "TrainingPeaks" in out and "empty" in out
    assert "no runs planned" not in out
    assert "audit_report_data" not in ctx.state


def test_plan_audit_midweek_sunday_start_uses_full_iso_week_for_week2_vs_prior(runner):
    """Regression for trace c53bb132b620e6f9 (`start_date='2027-02-07'`, Sunday 5K race day): Week 2 (`Feb 08`)
    must compare against the full `29.4 km` ISO week (`Feb 01-07`), not just Sunday's clipped `5.0 km` (`+1092%`)."""
    runner.workouts.extend([
        {"id": "w_tue", "date": "2027-02-03", "sport": "Run", "title": "Sharpening", "type": "planned",
         "distance_planned_km": 8.0, "duration_planned": 0.75, "tss_planned": 60.0},
        {"id": "w_thu", "date": "2027-02-05", "sport": "Run", "title": "Easy + Shakeout", "type": "planned",
         "distance_planned_km": 16.4, "duration_planned": 1.5, "tss_planned": 95.0},
        {"id": "w_race", "date": "2027-02-07", "sport": "Run", "title": "5k Race", "type": "planned",
         "distance_planned_km": 5.0, "duration_planned": 0.35, "tss_planned": 46.0},
        {"id": "w_next", "date": "2027-02-10", "sport": "Run", "title": "10K Block W1", "type": "planned",
         "distance_planned_km": 59.6, "duration_planned": 5.0, "tss_planned": 440.0},
    ])
    ctx = runner.ctx()
    out = asyncio.run(fetch_plan_audit_data(ctx, start_date="2027-02-07", end_date="2027-02-14"))
    assert "+1092%" not in out and "vs prior 5.0 km" not in out
    assert "**2027-02-08 – Feb 14**" in out and "+103% vs prior 29.4 km" in out


def test_plan_audit_surfaces_workout_prescriptions_for_single_pass_evaluation(runner):
    """Regression: Plan Audit must surface session `(prescription)` details (paces, recoveries, embedded strides,
    and S&C load) so the coach sees structured steps and strides in Pass 1 instead of guessing from titles."""
    runner.workouts.extend([
        {
            "id": "w_iv_built",
            "date": "2027-01-12",
            "sport": "Run",
            "title": "Intervals 6x800m",
            "type": "planned",
            "distance_planned_km": 10.9,
            "duration_planned": 1.0,
            "tss_planned": 88.0,
            "description": "15' WU · 4× (20\" @ 4:08–4:31/km / 40\" jog) · 6× (800 m @ 3:56–3:59/km / 2' jog) · 10' CD\n\nPlan code: I 6x800 @3:56-3:59 r2' +strides",
        },
        {
            "id": "w_tempo_unbuilt",
            "date": "2027-01-15",
            "sport": "Run",
            "title": "Tempo 15 mins @4:25/km",
            "type": "planned",
            "distance_planned_km": 9.4,
            "duration_planned": 0.8,
            "tss_planned": 68.0,
            "description": "",
        },
        {
            "id": "w_sc_mod",
            "date": "2027-01-15",
            "sport": "Strength",
            "title": "Moderate S&C",
            "type": "planned",
            "duration_planned": 0.5,
            "tss_planned": 25.0,
            "description": "Main: Goblet squat 3x12 · Single-leg RDL 3x10/leg · Plank 3x40\" (2-3 RIR)",
        },
        {
            "id": "w_sc_dup",
            "date": "2027-01-12",
            "sport": "Strength",
            "title": "Heavy Machine & Unilateral S&C",
            "type": "planned",
            "duration_planned": 0.75,
            "tss_planned": 25.0,
            "description": "Gym Heavy Machine & Unilateral S&C Protocol",
        },
    ])
    ctx = runner.ctx()
    out = asyncio.run(fetch_plan_audit_data(ctx, start_date="2027-01-11", end_date="2027-01-17"))
    assert "'Intervals 6x800m' 10.9km (WU+4str · 6× (800 m @ 3:56–3:59/km / 2' jog))" in out
    assert "'Tempo 15 mins @4:25/km' 9.4km (" not in out and "'Tempo 15 mins @4:25/km' 9.4km" in out
    assert "Str 'Moderate S&C' 30' (Goblet squat 3x12 · Single-leg RDL 3x10/leg · Plank 3x40\" (2-3 RIR))" in out
    assert "Gym Heavy Machine & Unilateral S&C Protocol" not in out

    # Web payload sessions carry the full cleaned description (Plan code stripped) for hover breakdowns.
    web_sessions = {s["title"]: s for s in ctx.state["audit_report_data"]["weeks"][0]["sessions"]}
    assert web_sessions["Intervals 6x800m"]["description"] == (
        '15\' WU · 4× (20" @ 4:08–4:31/km / 40" jog) · 6× (800 m @ 3:56–3:59/km / 2\' jog) · 10\' CD'
    )
    assert web_sessions["Tempo 15 mins @4:25/km"]["description"] is None
    assert web_sessions["Moderate S&C"]["description"] == (
        'Main: Goblet squat 3x12 · Single-leg RDL 3x10/leg · Plank 3x40" (2-3 RIR)'
    )
    assert web_sessions["Heavy Machine & Unilateral S&C"]["description"] == (
        "Gym Heavy Machine & Unilateral S&C Protocol"
    )


def test_plan_audit_dedups_repeated_prescriptions_across_weeks_without_mutating_ui(runner):
    sc_desc = 'Main: Goblet squat 3x12 · Push-up 3x10 · Single-leg RDL 3x10/leg · Plank 3x40"'
    runner.workouts.extend([
        {
            "id": "w_sc_wk1", "date": "2027-01-12", "sport": "Strength", "title": "Strength: full body",
            "type": "planned", "duration_planned": 0.5, "tss_planned": 21.0, "description": sc_desc,
        },
        {
            "id": "w_sc_wk2", "date": "2027-01-19", "sport": "Strength", "title": "Strength: full body",
            "type": "planned", "duration_planned": 0.5, "tss_planned": 21.0, "description": sc_desc,
        },
    ])
    ctx = runner.ctx()
    out = asyncio.run(fetch_plan_audit_data(ctx, start_date="2027-01-11", end_date="2027-01-24"))
    body = sc_desc.removeprefix("Main: ")
    assert out.count(body) == 1
    assert "Str 'Strength: full body' 30' (same)" in out
    wk2_sc = next(
        s for s in ctx.state["audit_report_data"]["weeks"][1]["sessions"]
        if s["title"] == "Strength: full body"
    )
    assert wk2_sc["description"] == sc_desc




def test_plan_audit_does_not_flag_an_already_run_goal_race_and_drops_missed_sessions(runner):
    # The Autumn 5K goal race (2026-10-20) was run: its completed workout pairs the A-priority Event.
    runner.events.append({"id": "ev-past", "name": "Autumn 5K", "eventDate": "2026-10-20", "eventType": "RunningRoad",
                          "atpPriority": "A", "distance": 5000.0, "distanceUnits": "Meters"})
    base = asyncio.run(fetch_plan_audit_data(runner.ctx(), start_date="2026-10-19", end_date="2026-11-15"))
    assert not [l for l in base.splitlines() if "missing planned race" in l.lower() or "no paired" in l.lower()]

    # A past session that was never executed is missed: it no longer counts toward the week's km.
    w = next(w for w in runner.workouts if w["date"] == "2026-10-23" and w["sport"] == "Run")
    w["type"] = "planned"
    for k in ("distance_actual_km", "duration_actual", "tss_actual"):
        w.pop(k, None)
    from running_coach.integrations.trainingpeaks import tp_calls
    tp_calls.clear_session_tp_cache()
    out = asyncio.run(fetch_plan_audit_data(runner.ctx(), start_date="2026-10-19", end_date="2026-11-15"))

    def week_tss(text: str) -> int:
        line = next(l for l in text.splitlines() if l.startswith("**2026-10-19") or "2026-10-19" in l[:20])
        return int(re.search(r"TSS (\d+)", line).group(1))

    assert week_tss(base) - week_tss(out) == 42
