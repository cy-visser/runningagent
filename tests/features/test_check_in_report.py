"""Behavioural test for the check-in report feature (`fetch_checkin_data`)."""

import asyncio
import json
import re

from running_coach.features.check_in_report.fetch_checkin_data_tool import fetch_checkin_data
from running_coach.features.trend_analysis.fetch_trend_data_tool import fetch_trend_data


def test_check_in_report_populates_sections_tables_and_web_payload(runner):
    # Populate the training log via trend gap-fill so LT1/LT2 paces and start positions exist.
    asyncio.run(fetch_trend_data(runner.ctx(), weeks=6))

    ctx = runner.ctx()
    out = asyncio.run(fetch_checkin_data(ctx))

    assert "### Weekly Check-In Training & Physiological Report" in out
    assert "**1. Fitness PMC Trends, Goal Race Projection & Trajectory" in out
    assert "**3. Weekly Totals (completed, pre-computed; do not recompute):**" in out
    assert "### North Star Progress" in out
    assert "Slight calf tightness" in out
    # The goal-plan table is in the coach instruction; the check-in references it instead of repeating it.
    assert "see GOAL PLAN in your instructions" in out
    assert "| Sub goal | Block | Status |" not in out
    assert "north-star equivalent" not in out
    assert "█" not in out

    # Metrics are rendered by the web app from the payload; nothing is spliced into the coach's text.
    assert ctx.state.get("checkin_tables") is None

    report = json.loads(json.dumps(ctx.report("checkin_report_data")))
    assert "checkin_report_data" not in ctx.state  # UI-only payload: a render_ui_widget, never session state
    assert report["version"] == 1
    assert report["ctl"]["current"] > 0
    assert report["projection"]["goal_label"] == "10K"
    assert report["projection"]["status"] in ("ready", "insufficient_data")
    drivers = report["projection"]["drivers"]
    assert [d["driver"] for d in drivers][-5:] == ["Weekly km", "Consistency", "Long run", "Threshold", "10K work"]
    assert all({"driver", "evidence", "implied"} == set(d) for d in drivers)
    assert len(report["weeks"]) >= 2

    # The coach's text is facts only: no coded verdicts, tiers or badges (the coach draws the conclusions).
    for verdict in ("🟢", "🟡", "🔴", "⚪", "✅", "⚠️", "safe (", "aggressive", "high risk", "Confidence:",
                    "Readiness", "-> weak", "-> moderate", "-> strong", "race-day target",
                    "hold fitness, shed fatigue"):
        assert verdict not in out, verdict
    if report["ctl"].get("phase") == "build":
        assert "required CTL build" in out
    assert "**Prediction evidence:**" in out
    assert "Weekly km" in out and "Threshold" in out
    assert report["projection"]["total_categories"] == 5
    assert "ramp_tier" not in report["ctl"]
    if report["lt"] is not None:
        assert "lt1_extrapolated" not in report["lt"] and "lt2_extrapolated" not in report["lt"]
    assert "extrapolated" not in out.lower()


def test_check_in_report_includes_pace_matched_running_dynamics_facts_only(runner):
    # Populate training records via trend gap-fill, then attach running dynamics to the recent run laps.
    asyncio.run(fetch_trend_data(runner.ctx(), weeks=8))
    for idx, rec in enumerate(sorted(runner.training_records.values(), key=lambda r: r.get("date") or "")):
        if str(rec.get("sport") or "").lower() != "run" or not rec.get("laps"):
            continue
        improving = idx >= len(runner.training_records) // 2
        for lap in rec["laps"]:
            lap["cadence"] = 172.0 if improving else 170.0
            lap["gct_ms"] = 250.0 if improving else 260.0
            lap["stride_m"] = 1.12
            lap["vert_osc_cm"] = 9.3 if improving else 9.9
            lap["vert_ratio_pct"] = round(lap["vert_osc_cm"] / lap["stride_m"], 2)
        rec["dynamics_version"] = 1
        rec["late_drift"] = {
            "scope": "session",
            "speed_delta_pct": -1.0,
            "gct_delta_ms": 15.0 if idx == len(runner.training_records) - 1 else 2.0,
            "cadence_delta": -4.0 if idx == len(runner.training_records) - 1 else 0.0,
            "stride_delta_pct": -2.0,
            "vr_delta_pp": 0.8 if idx == len(runner.training_records) - 1 else 0.1,
            "fatigue_flag": idx == len(runner.training_records) - 1,
        }

    ctx = runner.ctx()
    out = asyncio.run(fetch_checkin_data(ctx))
    assert "**Running Dynamics (pace-matched 4-wk vs prior 4-wk & 14d late-run drift):**" in out
    assert "Late-run mechanical drift (last 14d):" in out
    for verdict in ("🟢", "🟡", "🔴", "⚪", "✅", "⚠️"):
        assert verdict not in out, verdict

    dyn = ctx.report("checkin_report_data")["dynamics"]
    assert dyn is not None
    assert dyn["gct_ms"] is not None
    assert dyn["late_fade"]["checked"] >= 1


def test_sub_goal_taper_window_scales_by_goal_role_and_formats_sub_week_days():
    from running_coach.features.check_in_report.helpers.metrics_tables import format_fitness_pmc
    from running_coach.shared.goal_projection.goal_trajectory import evaluate_goal_trajectory, resolve_taper_weeks

    assert resolve_taper_weeks("Sub-21 5K", kind="single") == 1.0
    assert resolve_taper_weeks("Sub-21 5K", kind="sub_goal") == 0.5
    assert resolve_taper_weeks("Sub-1:35 Half Marathon", kind="single") == 2.0
    assert resolve_taper_weeks("Sub-1:35 Half Marathon", kind="sub_goal") == 1.0
    assert resolve_taper_weeks("Sub-3:15 Marathon", kind="north_star") == 3.0
    assert resolve_taper_weeks("Sub-3:15 Marathon", kind="sub_goal") == 1.5

    # At 5 days out (0.7 weeks), a 5K sub-goal (0.5w taper) is still in build, whereas a 5K main goal is in taper.
    sub_5k = evaluate_goal_trajectory(
        {"training_goal": "Sub-21 5K", "timeline": "2026-11-01", "kind": "sub_goal"},
        current_ctl=48.0,
        today_date="2026-10-27",
    )
    main_5k = evaluate_goal_trajectory(
        {"training_goal": "Sub-21 5K", "timeline": "2026-11-01", "kind": "single"},
        current_ctl=48.0,
        today_date="2026-10-27",
    )
    assert sub_5k["phase"] == "build" and sub_5k["taper_weeks"] == 0.5
    assert main_5k["phase"] == "taper" and main_5k["taper_weeks"] == 1.0

    # At 2 days out (0.3 weeks), the 5K sub-goal enters its brief taper and formats as "4d taper".
    sub_5k_taper = evaluate_goal_trajectory(
        {"training_goal": "Sub-21 5K", "timeline": "2026-10-29", "kind": "sub_goal"},
        current_ctl=48.0,
        today_date="2026-10-27",
    )
    assert sub_5k_taper["phase"] == "taper"
    pmc_line = format_fitness_pmc(
        {"ctl_end": 48.0, "atl_end": 50.0, "tsb_end": -2.0, "trajectory_info": sub_5k_taper}
    )
    assert "4d taper" in pmc_line


def _lap(dur_s: float, speed_ms: float, hr: float) -> dict:
    return {"duration_s": dur_s, "distance_m": dur_s * speed_ms, "speed_ms": speed_ms, "hr": hr, "cadence": 170.0}


def _run(day: str, speed_ms: float, hr: float, dur_s: float = 600.0) -> dict:
    return {
        "workout_id": f"w-{day}",
        "date": day,
        "sport": "Run",
        "kind": "easy",
        "title": "Steady run",
        "laps": [_lap(dur_s, speed_ms, hr)],
    }


def test_checkin_lt_paces_uses_threshold_speed_and_suppresses_prev_across_layoff():
    from datetime import date
    from running_coach.features.check_in_report.helpers.lt_paces import checkin_lt_paces
    from running_coach.features.check_in_report.helpers.metrics_tables import format_lt_rows
    from running_coach.features.check_in_report.helpers.web_report import _build_lt_payload

    pre = [
        _run("2026-10-20", 2.8, 136),
        _run("2026-10-22", 3.0, 144),
        _run("2026-10-24", 3.15, 152),
        _run("2026-10-26", 3.3, 158),
        _run("2026-10-28", 3.4, 162),
    ]
    post = [
        _run("2026-11-18", 2.75, 136),
        _run("2026-11-20", 2.95, 144),
        _run("2026-11-22", 3.1, 152),
        _run("2026-11-24", 3.25, 158),
        _run("2026-11-26", 3.35, 162),
    ]
    lt = checkin_lt_paces(
        pre + post,
        date(2026, 11, 28),
        172.0,
        148.0,
        threshold_speed=3.5,
        layoff_info=(date(2026, 11, 18), 20),
    )
    assert lt is not None
    assert lt["now"]["lt1_pace_s"] is not None and lt["now"]["lt2_pace_s"] is None
    assert lt["prev"] == {"lt1_pace_s": None, "lt2_pace_s": None}
    assert lt["layoff_days"] == 20

    payload = _build_lt_payload(lt)
    assert "lt1_extrapolated" not in payload and "lt2_extrapolated" not in payload
    assert payload["layoff_days"] == 20

    table = format_lt_rows(lt)
    assert "post-20d layoff (prior 4 wk excluded)" in table
    assert "observed" in table and "extrapolated" not in table.lower()

    # Without per-record thresholds, forwarding threshold_speed drops slow walking splits (< 0.68 * 3.5 = 2.38 m/s).
    walks = [_run(f"2026-11-2{i}", 1.8 + 0.08 * i, 134 + 6 * i) for i in range(5)]
    assert checkin_lt_paces(walks, date(2026, 11, 26), 172.0, 148.0, threshold_speed=3.5) is None


def test_checkin_recovery_latest_sorts_by_date_weekly_ef_and_skill_clean():
    from datetime import date
    from pathlib import Path
    from running_coach.features.check_in_report.helpers.web_report import _build_recovery_payload
    from running_coach.features.check_in_report.helpers.weekly_totals import format_weekly_totals

    dated = {
        "hrv": [(date(2026, 12, 8), 72.0), (date(2026, 12, 5), 61.0)],
        "rhr": [(date(2026, 12, 8), 44.0), (date(2026, 12, 5), 49.0)],
        "sleep": [(date(2026, 12, 8), 8.0), (date(2026, 12, 5), 7.0)],
    }
    rec = _build_recovery_payload(dated, date(2026, 12, 1), date(2026, 12, 10))
    assert rec["hrv_latest"] == 72.0 and rec["rhr_latest"] == 44.0 and rec["sleep_avg_h"] == 7.5

    txt = format_weekly_totals([
        {
            "date_range": "Nov 30 - Dec 06, 2026",
            "total_distance_km": 36.5,
            "total_tss": 246.7,
            "easy_count": 4,
            "quality_count": 1,
            "aerobic_ef": 1.212,
            "ef_confounded": False,
        },
        {
            "date_range": "Dec 07 - Dec 13, 2026",
            "total_distance_km": 15.3,
            "total_tss": 103.2,
            "easy_count": 1,
            "quality_count": 1,
            "in_progress": True,
            "aerobic_ef": 1.204,
            "ef_confounded": True,
            "ef_confound_reason": "wind ≥ 20 km/h",
        },
    ])
    assert "| EF: 1.21" in txt
    assert "| EF: 1.20* (wind ≥ 20 km/h)" in txt

    skill = (Path(__file__).resolve().parents[2] / "features" / "check_in_report" / "SKILL.md").read_text()
    assert "extrapolated" not in skill.lower()
    assert "equivalents trend" not in skill.lower()
    assert "Today -> Race day" not in skill


def test_tp_calls_caches_fitness_and_metrics_subranges(monkeypatch):
    from types import SimpleNamespace
    from running_coach.integrations.trainingpeaks import tp_calls
    from running_coach.shared.parallel_fetch import gather_labeled

    tp_calls.clear_session_tp_cache()
    calls: list[tuple[str, str, str]] = []

    async def fake_run(ctx, name, /, **kw):
        calls.append((name, kw["start_date"], kw["end_date"]))
        if name == "tp_get_fitness":
            if kw["start_date"] == "2025-01-01":
                return {"isError": True, "message": "boom"}
            return {"daily_data": [{"date": "2026-12-01", "ctl": 50.0}, {"date": "2026-12-08", "ctl": 52.0}]}
        return {"metrics": [
            {"timeStamp": "2026-12-08", "details": [{"type": 60, "value": 68.0}]},
            {"timeStamp": "2026-12-08", "details": [{"type": 6, "value": 7.8}]},
        ]}

    monkeypatch.setattr(tp_calls, "run_tp_tool", fake_run)
    ctx = SimpleNamespace(session=SimpleNamespace(id="s1", user_id="u@example.com"), state={})

    fit1 = asyncio.run(tp_calls.fetch_fitness(ctx, "2026-11-01", "2026-12-10"))
    fit2 = asyncio.run(tp_calls.fetch_fitness(ctx, "2026-12-05", "2026-12-10"))
    assert len(fit1["daily_data"]) == 2 and [r["date"] for r in fit2["daily_data"]] == ["2026-12-08"]

    m1 = asyncio.run(tp_calls.fetch_metrics(ctx, "2026-12-01", "2026-12-10"))
    m2 = asyncio.run(tp_calls.fetch_metrics(ctx, "2026-12-07", "2026-12-10"))
    assert len(m1["metrics"]) == 2 and len(m2["metrics"]) == 2
    assert calls == [
        ("tp_get_fitness", "2026-11-01", "2026-12-10"),
        ("tp_get_metrics", "2026-12-01", "2026-12-10"),
    ]

    degraded = asyncio.run(gather_labeled({"fit": tp_calls.fetch_fitness(ctx, "2025-01-01", "2025-01-05")}))
    assert degraded["fit"] is None
    tp_calls.clear_session_tp_cache()




def _mark_missed(runner, day: str, sport: str = "Run") -> dict:
    """Turns a completed session into a planned-only (missed) one."""
    from running_coach.integrations.trainingpeaks import tp_calls
    w = next(w for w in runner.workouts if w["date"] == day and w["sport"] == sport)
    w["type"] = "planned"
    for k in ("distance_actual_km", "duration_actual", "tss_actual"):
        w.pop(k, None)
    tp_calls.clear_session_tp_cache()
    return w


def test_check_in_counts_only_completed_workouts_and_lists_missed_sessions(runner):
    base = asyncio.run(fetch_checkin_data(runner.ctx()))
    missed_w = _mark_missed(runner, "2026-10-23")  # Fri 'Easy Run' 8 km, TSS 42
    ctx = runner.ctx()
    out = asyncio.run(fetch_checkin_data(ctx))

    def week_line(text: str) -> str:
        return next(l for l in text.splitlines() if "Oct 19 - Oct 25" in l)

    def week_km(text: str) -> float:
        return float(re.search(r"\*\* ([\d.]+) km", week_line(text)).group(1))

    assert week_km(base) - week_km(out) == 8.0
    assert "Missed: 1 planned session (8.0 km, TSS 42)" in week_line(out)
    assert "Missed" not in week_line(base)
    completed = out[out.find("Completed Workouts"):out.find("**5.")]
    assert f"[{missed_w['id']}]" not in completed

    report = json.loads(json.dumps(ctx.report("checkin_report_data")))
    week = next(w for w in report["weeks"] if w["week"] == "2026-10-19")
    assert week["missed"] == {"count": 1, "km": 8.0, "tss": 42.0}
    assert report["missed"] == [{"id": missed_w["id"], "date": "2026-10-23", "title": "Easy Run",
                                 "sport": "Run", "km": 8.0, "tss": 42.0}]


def test_check_in_survives_predictor_failure_and_missing_pmc(runner, monkeypatch):
    import running_coach.features.check_in_report.fetch_checkin_data_tool as mod

    async def boom(*a, **k):
        raise RuntimeError("predictor bug")

    real = mod.build_goal_prediction
    monkeypatch.setattr(mod, "build_goal_prediction", boom)
    ctx = runner.ctx()
    out = asyncio.run(fetch_checkin_data(ctx))
    assert "**3. Weekly Totals" in out and "**4. Completed Workouts" in out
    assert ctx.report("checkin_report_data")["projection"]["status"] == "insufficient_data"
    assert runner.race_projection_cache == {}
    monkeypatch.setattr(mod, "build_goal_prediction", real)

    from running_coach.integrations.trainingpeaks import tp_calls
    tp_calls.clear_session_tp_cache()
    runner.failing_tools.add("tp_get_fitness")
    out = asyncio.run(fetch_checkin_data(runner.ctx()))
    assert "**3. Weekly Totals" in out


def test_projection_analyses_run_with_bounded_concurrency(runner, monkeypatch):
    from running_coach.integrations.trainingpeaks import tp_calls
    from running_coach.shared.goal_projection import projection_evidence as pe

    active, peak = 0, 0
    real = tp_calls.run_tp_tool

    async def tracked(ctx, name, /, **kw):
        nonlocal active, peak
        if name != "tp_analyze_workout":
            return await real(ctx, name, **kw)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        try:
            return await real(ctx, name, **kw)
        finally:
            active -= 1

    monkeypatch.setattr(tp_calls, "run_tp_tool", tracked)
    runs = [w for w in runner.workouts if w["sport"] == "Run" and w["type"] == "completed"][:8]
    out = asyncio.run(pe.load_workout_summaries(runner.ctx(), runs))
    assert len(out) == 8 and peak == pe.ANALYSIS_CONCURRENCY


def test_projection_analyses_delete_their_tp_mcp_data_files(runner, monkeypatch, tmp_path):
    from running_coach.integrations.trainingpeaks import tp_calls
    from running_coach.shared.goal_projection import projection_evidence as pe
    from running_coach.shared.training_log import telemetry_file

    monkeypatch.setattr(telemetry_file, "ANALYSIS_DATA_DIR", tmp_path)
    real = tp_calls.run_tp_tool
    written = []

    async def with_file(ctx, name, /, **kw):
        res = await real(ctx, name, **kw)
        if name == "tp_analyze_workout":
            f = tmp_path / f"{kw['workout_id']}.json"
            f.write_text("{}")
            written.append(f)
            data = json.loads(res["content"][0]["text"])
            data["data_file"] = str(f)
            res = {"content": [{"type": "text", "text": json.dumps(data)}]}
        return res

    monkeypatch.setattr(tp_calls, "run_tp_tool", with_file)
    runs = [w for w in runner.workouts if w["sport"] == "Run" and w["type"] == "completed"][:3]
    out = asyncio.run(pe.load_workout_summaries(runner.ctx(), runs))
    assert len(out) == 3 and written and not any(f.exists() for f in written)


def test_check_in_syncs_unlogged_gap_uses_gps_weather_and_avoids_false_layoff(runner, monkeypatch):
    from running_coach.integrations import open_meteo
    from running_coach.tests.fakes import PLAN_PROFILE

    # Seed training_log up to 2026-10-17 (10 days before 2026-10-27 -> LAYOFF_RUN_FREE_DAYS threshold).
    for w in runner.workouts:
        km = w.get("distance_actual_km") or 0.0
        if w.get("sport") == "Run" and km > 14.0:  # default CANOVA fixture is 12.93 km (< 90% of 20 km)
            dur_s = round((w.get("duration_actual") or 1.8) * 3600)
            runner.analysis_overrides[w["id"]] = {
                "lapData": [{"TotalTimerTime": dur_s, "TotalDistance": km, "AverageHeartRate": 142, "AveragePace": 5.4}],
                "totals": {"Avg heart rate": {"value": 142}, "NGP": {"value": 5.4}, "Duration": {"value": dur_s}},
                "startTimestamp": f"{w['date']}T07:30:00",
                "data_file": runner.data_file_path,
            }
        if w["type"] == "completed" and w["date"] <= "2026-10-17":
            runner.training_records[w["id"]] = {
                "workout_id": w["id"], "date": w["date"], "sport": w["sport"], "title": w["title"],
            }
    gap_run_ids = {
        w["id"] for w in runner.workouts
        if w["type"] == "completed" and w["sport"] == "Run" and "2026-10-18" <= w["date"] <= "2026-10-27"
    }
    assert gap_run_ids

    seen_coords = []
    real_wx = open_meteo.get_weather_conditions

    def spy_wx(location="", dates=None, lat=None, lon=None, utc=False):
        seen_coords.append((lat, lon, list(dates or [])))
        return real_wx(location=location, dates=dates, lat=lat, lon=lon, utc=utc)

    monkeypatch.setattr(open_meteo, "get_weather_conditions", spy_wx)

    # Home city differs from telemetry GPS fix (45.5152, -122.6784 -> rounded 45.52, -122.68).
    travel_profile = {**PLAN_PROFILE, "location": "Amsterdam, NL", "latitude": 52.37, "longitude": 4.90}
    ctx = runner.ctx(profile=travel_profile)
    out = asyncio.run(fetch_checkin_data(ctx))
    assert gap_run_ids <= set(runner.training_records)
    report = ctx.report("checkin_report_data")
    assert report["layoff"] is None
    assert any(lat == 45.52 and lon == -122.68 for lat, lon, _ in seen_coords)
    oct19 = next(w for w in report["weeks"] if w["week"] == "2026-10-19")
    assert oct19["aerobic_ef"] is not None
    assert "Training-log sync note:" not in out

    # Even when every gap run 429s during sync, TP's completed runs prevent a false 10-day layoff.
    for wid in gap_run_ids:
        runner.training_records.pop(wid, None)
    runner.rate_limited_workout_ids.update(gap_run_ids)
    ctx2 = runner.ctx(profile=travel_profile)
    out2 = asyncio.run(fetch_checkin_data(ctx2))
    assert ctx2.report("checkin_report_data")["layoff"] is None
    assert "Training-log sync note:" in out2
    for emoji in ("🟢", "🟡", "🔴", "⚪", "✅", "⚠️"):
        assert emoji not in out2
