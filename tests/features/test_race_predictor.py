"""Unit and behavioural tests for the evidence-based, effort-tracked Race Predictor (v3)."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
import json

from running_coach.features.check_in_report.refresh_race_projection_tool import refresh_race_projection
from running_coach.shared.goal_projection.predictor import (
    effective_window_start,
    predict_race,
    resolve_category_targets,
)
from running_coach.shared.goal_projection.projection_cache import (
    RACE_PROJECTION_SCHEMA_VERSION,
    build_race_projection_cache_doc,
)

def _settings(lthr: float = 172.0, thr_pace_s: float = 260.0) -> dict:
    return {
        "heartRateZones": [{"workoutTypeId": 3, "threshold": lthr}],
        "speedZones": [{"workoutTypeId": 3, "threshold": 1000.0 / thr_pace_s}],
    }


SETTINGS = _settings(172.0, 260.0)


def _profile(
    goal: str = "Sub-21 5K",
    *,
    start_date: str = "2026-11-30",
    race_date: str = "2027-02-07",
    kind: str = "sub_goal",
) -> dict:
    if kind == "single":
        return {
            "firstname": "Alex",
            "lastname": "Runner",
            "training_goal": goal,
            "goal_set_date": start_date,
            "timeline": race_date,
        }
    return {
        "firstname": "Alex",
        "lastname": "Runner",
        "goal_type": "plan",
        "north_star": {
            "goal": "Sub-3:20 Marathon",
            "race_name": "Spring City Marathon",
            "race_date": "2028-04-16",
        },
        "sub_goals": [
            {
                "goal": goal,
                "race_name": "Target Race",
                "start_date": start_date,
                "race_date": race_date,
                "planned": True,
            }
        ],
    }


def _run(
    wid: str,
    day: date,
    title: str,
    km: float,
    pace_s: float = 340.0,
    hr: float = 138.0,
    *,
    laps: list[dict] | None = None,
    weather: dict | None = None,
    context: dict | None = None,
    ef: float | None = None,
    kind: str = "easy",
    tss: float = 50.0,
) -> tuple[dict, dict]:
    dur_s = round(km * pace_s)
    w = {
        "id": wid,
        "date": day.isoformat(),
        "sport": "Run",
        "title": title,
        "distance_actual_km": km,
        "duration_actual": dur_s / 3600.0,
        "tss_actual": tss,
    }
    s = {
        "workout_id": wid,
        "date": day.isoformat(),
        "title": title,
        "distance_km": km,
        "duration_s": dur_s,
        "ef": ef if ef is not None else round((60000.0 / pace_s) / hr, 4),
        "avg_hr": hr,
        "kind": kind,
        "laps": laps
        if laps is not None
        else [{"duration_s": dur_s, "distance_km": km, "pace_s": pace_s, "ngp_s": pace_s, "hr": hr}],
        "weather": weather or {},
        "context": context or {},
    }
    return w, s


def _threshold_laps(reps: int, rep_km: float, pace_s: float = 260.0, hr: float = 166.0) -> list[dict]:
    laps = [{"duration_s": 600.0, "distance_km": 1.7, "pace_s": 353.0, "ngp_s": 353.0, "hr": 130.0}]
    for i in range(reps):
        laps.append({
            "duration_s": round(rep_km * pace_s, 1),
            "distance_km": rep_km,
            "pace_s": pace_s,
            "ngp_s": pace_s,
            "hr": hr,
        })
        if i + 1 < reps:
            laps.append({"duration_s": 120.0, "distance_km": 0.25, "pace_s": 480.0, "ngp_s": 480.0, "hr": 148.0})
    # Drifted cool-down should be trimmed cleanly.
    laps.append({"duration_s": 600.0, "distance_km": 1.65, "pace_s": 364.0, "ngp_s": 364.0, "hr": 162.0})
    return laps


def _interval_laps(reps: int, rep_km: float, rep_pace_s: float = 240.0, ngp_s: float | None = None, hr: float = 162.0) -> list[dict]:
    laps = [{"duration_s": 600.0, "distance_km": 1.7, "pace_s": 353.0, "ngp_s": 353.0, "hr": 128.0}]
    # Include 20s strides that must never be counted as 5K interval reps.
    for _ in range(3):
        laps.append({"duration_s": 20.0, "distance_km": 0.08, "pace_s": 245.0, "ngp_s": 245.0, "hr": 142.0})
        laps.append({"duration_s": 40.0, "distance_km": 0.11, "pace_s": 360.0, "ngp_s": 360.0, "hr": 144.0})
    for i in range(reps):
        laps.append({
            "duration_s": round(rep_km * rep_pace_s, 1),
            "distance_km": rep_km,
            "pace_s": rep_pace_s,
            "ngp_s": ngp_s if ngp_s is not None else rep_pace_s,
            "hr": hr,
        })
        if i + 1 < reps:
            laps.append({"duration_s": 90.0, "distance_km": 0.15, "pace_s": 600.0, "ngp_s": 600.0, "hr": 148.0})
    laps.append({"duration_s": 600.0, "distance_km": 1.65, "pace_s": 364.0, "ngp_s": 364.0, "hr": 135.0})
    return laps


def _build_qualifying_5k_block(start_monday: date, n_weeks: int = 6, *, aero_hr: float = 140.0, thr_pace: float = 260.0) -> tuple[list[dict], list[dict]]:
    workouts, summaries = [], []
    seq = 0
    for wk in range(n_weeks):
        mon = start_monday + timedelta(weeks=wk)
        items = [
            _run(f"w{seq}", mon, "Easy Run", 11.0, pace_s=340.0, hr=aero_hr),
            _run(
                f"w{seq + 1}",
                mon + timedelta(days=1),
                "Intervals 6x400m",
                12.0,
                laps=_interval_laps(6, 0.4, 240.0, hr=162.0),
                kind="quality",
            ),
            _run(
                f"w{seq + 2}",
                mon + timedelta(days=3),
                "Threshold 2x3km",
                12.0,
                laps=_threshold_laps(2, 3.0, thr_pace, hr=166.0),
                kind="quality",
            ),
            _run(f"w{seq + 3}", mon + timedelta(days=5), "Long Run", 16.0, pace_s=340.0, hr=aero_hr, kind="long"),
        ]
        seq += 4
        for w, s in items:
            workouts.append(w)
            summaries.append(s)
    return workouts, summaries


def test_goal_derived_targets_scale_with_goal_time():
    t_5k_fast = resolve_category_targets("Sub-21 5K", "5K")
    t_5k_slow = resolve_category_targets("Sub-30 5K", "5K")
    assert t_5k_fast["weekly_km"] > t_5k_slow["weekly_km"]
    assert t_5k_fast["long_run_km"] > t_5k_slow["long_run_km"]
    assert t_5k_fast["weekly_km"] == 49
    assert t_5k_fast["long_run_km"] == 15
    assert t_5k_fast["consistency_runs_per_week"] == 4
    assert "Sub-21 5K" in t_5k_fast["source"]

    t_m_fast = resolve_category_targets("Sub-3:20 Marathon", "Marathon")
    t_m_mid = resolve_category_targets("Sub-4:00 Marathon", "Marathon")
    assert t_m_fast["weekly_km"] > t_m_mid["weekly_km"]
    assert (t_m_fast["long_run_km"], t_m_fast["consistency_runs_per_week"]) == (31, 5)
    assert (t_m_mid["long_run_km"], t_m_mid["consistency_runs_per_week"]) == (30, 4)
    assert "Gordon 2017" in t_m_fast["source"]


def test_six_by_400m_counts_for_5k_work_and_multi_rep_blocks_sum():
    start = date(2026, 11, 30)
    today = start + timedelta(weeks=6) - timedelta(days=1)
    ws, ss = _build_qualifying_5k_block(start, n_weeks=6, thr_pace=260.0)
    res = predict_race("5K", _profile("Sub-21 5K", start_date=start.isoformat()), ws, ss, None, SETTINGS, None, today)
    assert res["status"] == "ready"
    assert res["unlocked_by"] == "categories"
    # Anchor: vLT2 = 1000/260 m/s -> 5K speed = 1.05 * vLT2 -> 5000 / speed = 1238 s.
    assert 1235 <= res["estimate_s"] <= 1241
    cats = {c["key"]: c for c in res["categories"]}
    assert all(c["met"] for c in cats.values())
    assert cats["specific"]["current"] >= 2

    # 20s strides alone do NOT qualify 5K work.
    stride_laps = [{"duration_s": 20.0, "distance_km": 0.08, "pace_s": 240.0, "ngp_s": 240.0, "hr": 165.0}] * 6
    ws2, ss2 = [], []
    for w, s in zip(ws, ss):
        if "Intervals" in w["title"]:
            s = {**s, "laps": stride_laps}
        elif "Threshold" in w["title"]:
            s = {**s, "laps": [{"duration_s": 2000.0, "distance_km": 5.8, "pace_s": 345.0, "ngp_s": 345.0, "hr": 135.0}]}
        ws2.append(w)
        ss2.append(s)
    res2 = predict_race("5K", _profile("Sub-21 5K", start_date=start.isoformat()), ws2, ss2, None, SETTINGS, None, today)
    assert res2["status"] == "insufficient_data"
    assert res2["estimate_s"] is None
    assert {c["key"]: c["met"] for c in res2["categories"]}["specific"] is False


def test_hm_and_marathon_multi_rep_blocks_and_auto_lap_coalescing():
    m_settings = _settings(172.0, 285.0)
    start = date(2026, 9, 7)
    today = start + timedelta(weeks=8) - timedelta(days=1)
    ws, ss = [], []
    seq = 0
    for wk in range(8):
        mon = start + timedelta(weeks=wk)
        # 64 km/wk across 4 runs clears Sub-4:00 Marathon (60 km/wk, 4 runs/wk, 30 km LR).
        # Use 1 km auto-laps inside a continuous 4 km threshold tempo to verify coalescing.
        auto_thr = [{"duration_s": 285.0, "distance_km": 1.0, "pace_s": 285.0, "ngp_s": 285.0, "hr": 165.0}] * 4
        if wk in (5, 6):
            # 2x7 km @ MP 320 s/km (88% LTHR) inside a 30 km long run.
            lr_laps = [
                {"duration_s": 3500.0, "distance_km": 10.0, "pace_s": 350.0, "ngp_s": 350.0, "hr": 132.0},
                {"duration_s": 2240.0, "distance_km": 7.0, "pace_s": 320.0, "ngp_s": 320.0, "hr": 151.0},
                {"duration_s": 700.0, "distance_km": 2.0, "pace_s": 350.0, "ngp_s": 350.0, "hr": 146.0},
                {"duration_s": 2240.0, "distance_km": 7.0, "pace_s": 320.0, "ngp_s": 320.0, "hr": 154.0},
                {"duration_s": 1400.0, "distance_km": 4.0, "pace_s": 350.0, "ngp_s": 350.0, "hr": 152.0},
            ]
            lr_km = 30.0
        else:
            lr_laps = None
            lr_km = 26.0
        for item in (
            _run(f"m{seq}", mon, "Easy", 12.0, pace_s=355.0, hr=135.0),
            _run(f"m{seq + 1}", mon + timedelta(days=2), "Tempo", 12.0, laps=auto_thr if wk >= 2 else None, pace_s=355.0, hr=135.0, kind="quality"),
            _run(f"m{seq + 2}", mon + timedelta(days=4), "Easy", 12.0, pace_s=355.0, hr=135.0),
            _run(f"m{seq + 3}", mon + timedelta(days=6), "Long Run 2x7k", lr_km, laps=lr_laps, pace_s=355.0, hr=135.0, kind="long"),
        ):
            ws.append(item[0])
            ss.append(item[1])
        seq += 4

    prof_400 = _profile("Sub-4:00 Marathon", start_date=start.isoformat(), race_date="2026-11-22", kind="single")
    res_400 = predict_race("Marathon", prof_400, ws, ss, None, m_settings, None, today)
    assert res_400["status"] == "ready"
    # Direct anchor on 2x7 km MP blocks @ 320 s/km -> 42.195 * 320 = 13502 s.
    assert abs(res_400["estimate_s"] - round(42.195 * 320.0)) <= 5

    # Same training log stays locked against Sub-3:20 Marathon.
    prof_320 = _profile("Sub-3:20 Marathon", start_date=start.isoformat(), race_date="2026-11-22", kind="single")
    res_320 = predict_race("Marathon", prof_320, ws, ss, None, m_settings, None, today)
    assert res_320["status"] == "insufficient_data"
    assert res_320["estimate_s"] is None


def test_each_category_independently_locks_and_only_same_distance_race_shortcuts():
    start = date(2026, 11, 30)
    today = start + timedelta(weeks=6) - timedelta(days=1)
    ws, ss = _build_qualifying_5k_block(start, n_weeks=6)
    prof = _profile("Sub-21 5K", start_date=start.isoformat())

    # 1. Remove long-run height (split 16 km -> 12 km + extra easy 4 km same day? Use 12 km on Sat, 15 km? Keep <= 12 km).
    ws_lr = [{**w, "distance_actual_km": 12.0} if w["title"] == "Long Run" else {**w, "distance_actual_km": w["distance_actual_km"] + 1.5} for w in ws]
    ss_lr = [{**s, "distance_km": 12.0} if s["title"] == "Long Run" else {**s, "distance_km": s["distance_km"] + 1.5} for s in ss]
    r_lr = predict_race("5K", prof, ws_lr, ss_lr, None, SETTINGS, None, today)
    assert r_lr["status"] == "insufficient_data"
    assert [c["key"] for c in r_lr["categories"] if not c["met"]] == ["long_run"]

    # 2. Cross-distance 10K race does NOT unlock 5K (zero Riegel extrapolation).
    w_10k, s_10k = _run("r10", today - timedelta(days=3), "Spring 10K Race", 10.0, pace_s=260.0, hr=172.0, kind="race")
    r_cross = predict_race("5K", prof, [w_10k], [s_10k], None, SETTINGS, None, today)
    assert r_cross["status"] == "insufficient_data"
    assert r_cross["estimate_s"] is None

    # 3. Direct same-distance 5K race unlocks immediately with exact elapsed time.
    w_5k, s_5k = _run("r5", today - timedelta(days=3), "Parkrun 5K Race", 5.0, pace_s=255.0, hr=175.0, kind="race")
    r_direct = predict_race("5K", prof, [w_5k], [s_5k], None, SETTINGS, None, today)
    assert r_direct["status"] == "ready"
    assert r_direct["unlocked_by"] == "direct_race"
    assert r_direct["estimate_s"] == 1275


def test_layoff_clips_window_at_ten_run_free_days_only():
    today = date(2026, 12, 10)
    eff_15, gap_15 = effective_window_start(
        [date(2026, 11, 1), date(2026, 11, 17), date(2026, 11, 25), date(2026, 12, 3), date(2026, 12, 8)],
        today,
        42,
    )
    assert eff_15 == date(2026, 11, 17) and gap_15 == 15

    eff_5, gap_5 = effective_window_start(
        [date(2026, 11, 10), date(2026, 11, 16), date(2026, 11, 24), date(2026, 12, 2), date(2026, 12, 8)],
        today,
        42,
    )
    assert eff_5 == today - timedelta(days=41) and gap_5 is None


def test_symmetric_weekly_ef_progression_and_confounder_holds():
    start = date(2026, 10, 5)
    ws, ss = _build_qualifying_5k_block(start, n_weeks=6, aero_hr=142.0, thr_pace=260.0)

    def add_week(wk_idx: int, hr: float, *, weather: dict | None = None) -> None:
        mon = start + timedelta(weeks=wk_idx)
        for d_off, title, km in ((0, "Easy Run", 12.0), (1, "Easy Run", 12.0), (5, "Long Run", 16.0)):
            w, s = _run(f"extra_{wk_idx}_{d_off}", mon + timedelta(days=d_off), title, km, pace_s=340.0, hr=hr, weather=weather)
            ws.append(w)
            ss.append(s)
        # Alternate keeping a threshold & 6x400m run inside the rolling 6-week window (matched HR keeps EF delta driven by aerobic runs).
        if wk_idx % 2 == 0:
            w, s = _run(f"extra_{wk_idx}_q", mon + timedelta(days=3), "Threshold 2x3km", 12.0, laps=_threshold_laps(2, 3.0, 260.0, hr=166.0), kind="quality", weather=weather)
        else:
            w, s = _run(f"extra_{wk_idx}_q", mon + timedelta(days=3), "Intervals 6x400m", 12.0, laps=_interval_laps(6, 0.4, 240.0, hr=162.0), kind="quality", weather=weather)
        ws.append(w)
        ss.append(s)

    # W7: cleaner aerobic HR (139 vs 142 -> ~+2.2% EF): one improving week is not enough -> held.
    add_week(6, 139.0)
    # W8: 2nd consecutive unconfounded improving week -> steps faster (mean delta, <= 3%).
    add_week(7, 139.0)
    # W9: windy week with a big "gain" (133 bpm, 24 km/h) -> confounded: held, streak reset.
    add_week(8, 133.0, weather={"wind_kmh": 24.0})
    # W10-W12: flat fitness with noise (+-0.7% EF, alternating direction) -> no net drift.
    add_week(9, 138.0)
    add_week(10, 140.0)
    add_week(11, 138.0)
    # W13-W14: two consecutive unconfounded declines (144 bpm, ~-3.5%) -> steps slower (clamped <= 3%).
    add_week(12, 144.0)
    add_week(13, 144.0)
    # W15: warm confounded dip (148 bpm, feels_like 24 C) -> held flat.
    add_week(14, 148.0, weather={"feels_like_c": 24.0})

    today = start + timedelta(weeks=15) - timedelta(days=1)
    prof = _profile("Sub-21 5K", start_date=start.isoformat(), race_date="2027-02-07")
    res = predict_race("5K", prof, ws, ss, None, SETTINGS, None, today)
    by_wk = {p["week_label"]: p for p in res["timeline"]}
    est = {k: v["estimate_s"] for k, v in by_wk.items()}

    assert est["W6"] is not None
    assert est["W7"] == est["W6"] and by_wk["W7"]["held"] is True
    assert est["W8"] < est["W7"] and "2-wk less effort" in by_wk["W8"]["status"]
    assert est["W9"] == est["W8"] and by_wk["W9"]["held"] is True and "windy" in by_wk["W9"]["status"]
    assert est["W10"] == est["W11"] == est["W12"] == est["W8"]
    assert est["W13"] == est["W12"] and by_wk["W13"]["held"] is True
    assert est["W14"] > est["W13"] and "2-wk higher effort" in by_wk["W14"]["status"]
    assert est["W14"] <= round(est["W13"] / 0.97) + 1
    assert est["W15"] == est["W14"] and by_wk["W15"]["held"] is True


def test_taper_lock_guard_keeps_unlocked_prediction_through_low_volume_taper():
    start = date(2026, 11, 30)
    race = date(2027, 1, 24)  # 8-week single-goal 5K -> W8 is taper week.
    ws, ss = _build_qualifying_5k_block(start, n_weeks=6, aero_hr=142.0)
    # W7 stays high volume so W7 is unlocked; W8 (taper) cuts volume sharply AND drops HR (fresher).
    w7_mon = start + timedelta(weeks=6)
    for i in range(4):
        w, s = _run(f"w7_{i}", w7_mon + timedelta(days=i), "Easy Run", 14.0, pace_s=340.0, hr=142.0)
        ws.append(w)
        ss.append(s)
    # W8 race week: only 2 short shakeouts (8 km total) so rolling 6-wk volume drops below 49 km/wk.
    w8_mon = start + timedelta(weeks=7)
    for i in range(2):
        w, s = _run(f"w8_{i}", w8_mon + timedelta(days=i * 2), "Shakeout", 4.0, pace_s=340.0, hr=139.0)
        ws.append(w)
        ss.append(s)

    prof = _profile("Sub-21 5K", start_date=start.isoformat(), race_date=race.isoformat(), kind="single")
    res = predict_race("5K", prof, ws, ss, None, SETTINGS, None, race - timedelta(days=1))
    by_wk = {p["week_label"]: p for p in res["timeline"]}
    assert by_wk["W8"]["is_taper"] is True
    assert res["status"] == "ready"
    # Taper freshness confounds EF both ways: the unlocked estimate is held, never stepped.
    assert by_wk["W8"]["estimate_s"] == by_wk["W7"]["estimate_s"] and by_wk["W8"]["held"] is True


def test_short_interval_uses_raw_pace_ignoring_corrupt_ngp_and_cache_v3_omits_riegel():
    start = date(2026, 11, 30)
    today = start + timedelta(days=10)
    w, s = _run(
        "iv1",
        start + timedelta(days=8),
        "Intervals 6x600m",
        9.0,
        laps=_interval_laps(6, 0.6, rep_pace_s=253.0, ngp_s=315.0, hr=160.0),
        kind="quality",
    )
    prof = _profile("Sub-21 5K", start_date=start.isoformat(), race_date="2027-02-07")
    pred = predict_race("5K", prof, [w], [s], None, SETTINGS, None, today)
    # Expected EF from raw 253 s/km @ 160 bpm is (60000/253)/160 = 1.482, NOT ~1.190 from spiked NGP 315.
    assert pred["sessions_audit"][0]["ef"] == 1.482
    assert pred["status"] == "insufficient_data"
    assert pred["timeline"][0]["week_start"] == "2026-11-30"
    assert pred["timeline"][-1]["week_end"] == "2027-02-07"
    assert pred["timeline"][-1]["is_taper"] is True

    doc = build_race_projection_cache_doc(
        prof,
        {"goal_label": "5K", "status": pred["status"], "projection": pred},
        today,
        trigger="manual_refresh",
    )
    assert doc is not None
    assert doc["version"] == RACE_PROJECTION_SCHEMA_VERSION == 3
    assert doc["status"] == "insufficient_data"
    assert doc["projection"]["met_count"] == pred["met_count"]
    assert "equivalent_s" not in doc["north_star"]
    assert "gap_s" not in doc["north_star"]


def test_refresh_race_projection_tool_writes_v3_doc(runner):
    ctx = runner.ctx()
    raw = asyncio.run(refresh_race_projection(ctx))
    parsed = json.loads(raw)
    assert parsed["status"] in ("ready", "insufficient_data")
    cached = runner.race_projection_cache.get("alex_runner")
    assert cached is not None
    assert cached["version"] == 3
    assert "equivalent_s" not in (cached.get("north_star") or {})


def test_refresh_race_projection_syncs_unlogged_runs_and_skips_double_analyze_on_429(runner):
    # Keep a 10-day gap of completed workouts (easy + quality + race + bike) so all fit in one sync call.
    runner.workouts = [w for w in runner.workouts if w["date"] >= "2026-10-18"]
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
    easy = next(w for w in runner.workouts if w["type"] == "completed" and w["title"] == "Easy Run")
    quality = next(w for w in runner.workouts if w["type"] == "completed" and "Threshold" in w["title"])

    asyncio.run(refresh_race_projection(runner.ctx()))
    for w in (easy, quality):
        rec = runner.training_records.get(w["id"])
        assert rec is not None, f"{w['id']} was not persisted to training_log"
        assert rec.get("weather") is not None
        assert rec.get("ef") is not None

    # Second refresh hits training_log cleanly with zero per-workout TP fetches.
    runner.tp_calls.clear()
    asyncio.run(refresh_race_projection(runner.ctx()))
    assert not [n for n, _ in runner.tp_calls if n in ("tp_analyze_workout", "tp_get_workout")]

    # A key run that 429s during sync is not immediately re-analyzed in the same call.
    runner.training_records.clear()
    runner.rate_limited_workout_ids.add("w_race_5k")
    runner.tp_calls.clear()
    asyncio.run(refresh_race_projection(runner.ctx()))
    race_analyses = [
        kw for n, kw in runner.tp_calls
        if n == "tp_analyze_workout" and kw.get("workout_id") == "w_race_5k"
    ]
    assert len(race_analyses) == 1
