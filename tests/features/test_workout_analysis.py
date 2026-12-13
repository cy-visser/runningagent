"""Behavioural test for workout analysis (`analyze_workout`, including its coded "no workout" reply)."""

import asyncio
import json


from running_coach.features.workout_analysis.analyze_workout_tool import analyze_workout


def test_workout_analysis_web_banner_payload_for_run_and_bike(runner):
    # By date: the day's key session (the 5K race) with its local start time and the other session.
    ctx = runner.ctx()
    out = asyncio.run(analyze_workout(ctx, date_str="2026-10-20"))
    report = json.loads(json.dumps(ctx.state["workout_report_data"]))
    assert report["version"] == 1 and report["workout_id"] == "w_race_5k"
    assert report["title"] == "Amsterdam 5K Race" and report["sport_family"] == "run"
    assert report["date"] == "2026-10-20" and report["start_time"] == "09:00"
    assert report["location"] == "Amsterdam"  # GPS start lies next to the profile's home
    assert [s["title"] for s in report["other_sessions"]] == ["Threshold 2 x 15'"]

    tiles = {t["key"]: t for t in report["tiles"]}
    assert [t["key"] for t in report["tiles"]][:4] == ["distance", "duration", "pace", "hr"]
    assert len(report["tiles"]) <= 6
    assert tiles["duration"]["value"] == "20:45"
    assert (tiles["pace"]["label"], tiles["pace"]["value"], tiles["pace"]["unit"]) == ("NGP", "4:57", "/km")
    assert (tiles["hr"]["value"], tiles["hr"]["sub"]) == ("146", "max 162")
    assert tiles["decoupling"] == {
        "key": "decoupling",
        "label": "Pa:Hr",
        "value": "5.9",
        "unit": "%",
        "sub": "work block",
    }
    assert "Pa:Hr (work block," in out and "5.9%" in out
    assert "6.7%" not in out and "9.38%" not in out  # neither cross-strides window nor TP whole-session
    assert runner.training_records["w_race_5k"]["session_decoupling"] == 5.9

    zones = report["hr_zones"]
    assert [z["label"] for z in zones] == ["Z1", "Z2", "Z3", "Z4", "Z5"]
    assert abs(sum(z["pct"] for z in zones) - 100.0) < 0.5
    assert report["weather"] == {"temp_c": 12.0, "feels_like_c": 11.0, "humidity": 70.0, "wind_kmh": 11.0}
    readiness = {r["key"]: r for r in report["readiness"]}
    assert set(readiness) == {"hrv", "rhr"}  # no sleep metric in the fake data
    assert readiness["hrv"]["unit"] == "ms" and readiness["hrv"]["direction"] in ("up", "down", "flat")
    assert readiness["rhr"]["date"] == "2026-10-20"

    # The coach's text is unchanged: the banner data lives only in session state.
    assert "workout_report_data" not in out and "hr_zones" not in out

    # Bike: power / IF tiles instead of pace; the run HR-zone group is not applied to a ride.
    bike_ctx = runner.ctx()
    asyncio.run(analyze_workout(bike_ctx, date_str="2026-10-22", sport="bike"))
    bike = bike_ctx.state["workout_report_data"]
    assert bike["sport_family"] == "bike" and bike["title"] == "Z2 Spin"
    bike_tiles = {t["key"]: t for t in bike["tiles"]}
    assert "pace" not in bike_tiles
    assert bike_tiles["distance"]["value"] == "30.0"
    assert (bike_tiles["tss"]["label"], bike_tiles["tss"]["value"]) == ("TSS", "45")
    assert bike_tiles["if"]["value"] == "0.85"
    assert bike["hr_zones"] is None


def test_no_completed_workout_is_a_coded_reply_that_ends_the_turn(runner):
    ctx = runner.ctx()
    out = asyncio.run(analyze_workout(ctx, date_str="2026-10-25"))
    assert ctx.reply_text() == out and ctx.actions.skip_summarization is True  # no LLM retry on other dates


def test_structured_deduplication_non_race_goal_omission_and_indoor_weather_skip(runner):
    # 1. Sub-goal race day (2026-10-20) keeps the race result line (no Riegel north-star equivalent), compact Repeated blocks,
    #    and human-readable block names (never internal B1/B2/B3 builder indices).
    race_out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-20"))
    assert "**Sub-goal race (Sub-21 5K):**" in race_out
    assert "**Repeated blocks:**" in race_out and "in target" in race_out
    for internal_id in ("| B1 ", "| B2 ", "| B3 ", "- B1 ", "- B2 ", "- B3 "):
        assert internal_id not in race_out

    # 2. Indoor trainer ride (no GPS file, 0m gain/loss) skips outdoor Open-Meteo weather and omits non-race Goal plan.
    bike_w = next(w for w in runner.workouts if w["date"] == "2026-10-22" and w["sport"] == "Bike")
    runner.analysis_overrides[bike_w["id"]] = {
        "lapData": [],
        "totals": {
            "Distance": {"value": 17.6, "unit": "km"},
            "Duration": {"value": 1800, "unit": "s"},
            "TSS": {"value": 16, "unit": ""},
            "NP": {"value": 126, "unit": "W"},
            "El. Gain": {"value": 0, "unit": "m"},
            "El. Loss": {"value": 0, "unit": "m"},
        },
        "startTimestamp": "2026-10-22T07:00:00",
        "data_file": None,
    }
    bike_ctx = runner.ctx()
    bike_out = asyncio.run(analyze_workout(bike_ctx, date_str="2026-10-22", sport="bike"))
    assert "Environmental & Weather Context" not in bike_out
    assert "**Goal plan:**" not in bike_out
    assert bike_ctx.state["workout_report_data"]["weather"] is None

    # 3. Structured workout planned_notes strips redundant auto-generated Warm-up/Main Set/Cool-down blocks, keeping cues/gear.
    from running_coach.features.workout_analysis.helpers.session_notes_and_feedback import planned_notes

    builder_desc = (
        "Warm-up:\n- 2.5 km easy aerobic jogging\n\n"
        "Main Set (Taper Threshold):\n- 3x 2.0 km @ 4:55/km\n- Cues: Crisp turnover, cadence 174-176 spm.\n\n"
        "Cool-down:\n- 2.0 km easy jog\n\n"
        "Gear: Saucony Endorphin Speed 5."
    )
    compact_notes = planned_notes({"description": builder_desc}, structured=True)
    assert "Crisp turnover" in compact_notes and "Saucony Endorphin Speed 5" in compact_notes
    assert "2.5 km easy aerobic jogging" not in compact_notes and "2.0 km easy jog" not in compact_notes
    # Single-line plan-builder summary prefix is stripped while preserving trailing coach cues.
    one_line_with_cue = (
        '15\' WU · 3× (20" @ 4:08–4:31/km / 40" jog) · 6× (600 m @ 3:56–3:59/km / 1:30 walk) · 10\' CD '
        "Hard but even reps; walk the recoveries."
    )
    assert planned_notes({"description": one_line_with_cue}, structured=True) == "Hard but even reps; walk the recoveries."
    assert planned_notes(
        {"description": '15\' WU · 2× (2 km @ 4:34–4:37/km / 2\' jog) · 10\' CD\n\nPlan code: T 2x2k'},
        structured=True,
    ) == ""


def test_workout_analysis_running_dynamics_clean_extraction_and_banner(runner, tmp_path):
    # Enrich the structured race workout on 2026-10-20 with realistic TP running dynamics (mm VertOsc + zero-contaminated dataChannels).
    from running_coach.tests.fakes import CANOVA

    rd_laps = []
    for idx, lap in enumerate(CANOVA["laps"]):
        item = dict(lap)
        item["AverageStanceTime"] = 248.0 + idx * 4.0
        item["AverageStepLength"] = 1140.0 - idx * 10.0
        item["AverageVerticalOscillation"] = 94.0 + idx * 1.5  # mm in lapData
        item["AverageVerticalRatio"] = 8  # TP integer rounding
        rd_laps.append(item)
    rd_series = []
    for pt in CANOVA["series"]:
        item = dict(pt)
        item["StanceTime"] = 250.0
        item["StepLength"] = 1130.0
        item["VerticalOscillation"] = 9.5  # cm in series
        item["VerticalRatio"] = 8
        rd_series.append(item)
    rd_file = tmp_path / "rd_telemetry.json"
    rd_file.write_text(json.dumps({"data": rd_series}), encoding="utf-8")

    analysis = {
        "lapData": rd_laps,
        "totals": {
            "Avg heart rate": {"value": 146, "unit": "bpm"},
            "Max heart rate": {"value": 162, "unit": "bpm"},
            "NGP": {"value": 4.95, "unit": "min/km"},
            "Pa:Hr": {"value": CANOVA["tp_pa_hr"], "unit": "%"},
            "Duration": {"value": 1245, "unit": "s"},
        },
        "startTimestamp": "2026-10-20T09:00:00",
        "data_file": str(rd_file),
        "dataChannels": [
            {"identifier": "StanceTime", "average": 210.0, "min": 0.0, "max": 280.0},
            {"identifier": "StepLength", "average": 990.0, "min": 0.0, "max": 1200.0},
            {"identifier": "VerticalOscillation", "average": 8.4, "min": 0.0, "max": 10.5},
            {"identifier": "Cadence", "average": 170.0, "min": 0.0, "max": 184.0},
            {"identifier": "HeartRate", "average": 146.0, "min": 110.0, "max": 162.0},
        ],
    }
    runner.analysis_overrides["w_race_5k"] = analysis

    ctx = runner.ctx()
    out = asyncio.run(analyze_workout(ctx, date_str="2026-10-20"))
    assert "**Running Dynamics (running-only):**" in out
    assert "GCT 250 ms" in out
    assert "Vert Ratio 8.4%" in out  # derived 9.5 / 1.13 = 8.41%
    # Raw zero-contaminated TP dynamics channels are suppressed from the Channels line.
    channels_line = next((ln for ln in out.splitlines() if ln.startswith("Channels:")), "")
    assert "StanceTime" not in channels_line and "StepLength" not in channels_line
    # Structured execution table uses compact Form column (units in header, ditto ″ on repeated targets, cadence-only on non-work rows).
    assert "| Step | Target | Pace (/km) | HR | Form (Cad/SL/GCT/VR) | Δ (s/km) |" in out
    assert "| ″ |" in out
    wu_row = next(ln for ln in out.splitlines() if ln.startswith("| Warm up |"))
    assert "/" not in wu_row.split("|")[5]  # Warm up shows cadence only, not 4-metric SL/GCT/VR

    report = ctx.state["workout_report_data"]
    rd = report["running_dynamics"]
    assert rd is not None
    assert rd["gct_ms"] == 250.0
    assert rd["stride_m"] == 1.13
    assert rd["vert_osc_cm"] == 9.5
    assert rd["vert_ratio_pct"] == 8.41

    # Persisted training_log record includes dynamics_version + dynamics.
    saved = runner.training_records.get("w_race_5k")
    assert saved is not None and saved["dynamics_version"] == 1
    assert saved["dynamics"]["gct_ms"] == 250.0


def _append_segment(
    series: list[dict],
    laps: list[dict],
    t_cursor: float,
    d_cursor_km: float,
    dur_s: int,
    speed_h1_kph: float,
    hr_h1: float,
    speed_h2_kph: float | None = None,
    hr_h2: float | None = None,
) -> tuple[float, float]:
    """Appends one device lap + 5s telemetry samples with optional first/second-half speed & HR."""
    s2 = speed_h1_kph if speed_h2_kph is None else speed_h2_kph
    h2 = hr_h1 if hr_h2 is None else hr_h2
    mid = t_cursor + dur_s / 2.0
    start_km = d_cursor_km
    hrs: list[float] = []
    for dt in range(0, dur_s, 5):
        t = t_cursor + dt
        spd = speed_h1_kph if t < mid else s2
        hr = hr_h1 if t < mid else h2
        d_cursor_km += spd * (5.0 / 3600.0)
        hrs.append(hr)
        series.append({"time": t, "Speed": spd, "HeartRate": hr, "Distance": round(d_cursor_km, 4)})
    lap_km = max(d_cursor_km - start_km, 0.01)
    laps.append({
        "Name": f"Lap {len(laps) + 1}",
        "startOffsetSeconds": t_cursor,
        "stopOffsetSeconds": t_cursor + dur_s,
        "TotalTimerTime": dur_s,
        "TotalElapsedTime": dur_s,
        "TotalDistance": round(lap_km, 4),
        "AveragePace": round(dur_s / lap_km, 1),
        "AverageHeartRate": round(sum(hrs) / len(hrs), 1),
        "MaximumHeartRate": round(max(hrs), 1),
        "AverageCadence": 176,
    })
    return t_cursor + dur_s, d_cursor_km


def test_workout_analysis_work_block_decoupling_variants(runner, tmp_path):
    """Covers: (1) single work block vs inflated overall window, (2) duration-weighted multi-block
    decoupling excluding rest/strides blocks, (3) unaligned / short-sprint suppression, (4) steady run."""
    from running_coach.shared.workout_structure import align_laps, flatten_structure, pa_hr_window, windowed_decoupling

    # 1. Single work block (2.5% Pa:Hr) surrounded by strides + trailing recovery jog where raw pa_hr_window > 10%.
    s1_series: list[dict] = []
    s1_laps: list[dict] = []
    t, km = 0.0, 0.0
    t, km = _append_segment(s1_series, s1_laps, t, km, 900, 10.0, 122.0)  # Warm up 15'
    for _ in range(4):                                                     # 4x (20" stride / 40" jog)
        t, km = _append_segment(s1_series, s1_laps, t, km, 20, 15.0, 128.0)
        t, km = _append_segment(s1_series, s1_laps, t, km, 40, 10.0, 126.0)
    # Main work block 25' (1500s): 13.5 kph @ 160 bpm -> 13.5 kph @ 164.1 bpm => 2.5% decoupling
    t, km = _append_segment(s1_series, s1_laps, t, km, 1500, 13.5, 160.0, 13.5, 164.1)
    # Trailing recovery jog 6' (360s, rest) at slow speed + elevated HR inflates naive cross-session Half 2
    t, km = _append_segment(s1_series, s1_laps, t, km, 360, 9.0, 152.0)
    t, km = _append_segment(s1_series, s1_laps, t, km, 600, 9.5, 136.0)   # Cool down 10'

    s1_structure = {
        "primaryIntensityMetric": "percentOfThresholdPace",
        "structure": [
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Warm up", "intensityClass": "warmUp", "length": {"value": 900, "unit": "second"},
                        "targets": [{"minValue": 72, "maxValue": 80}]}]},
            {"type": "repetition", "length": {"value": 4, "unit": "repetition"},
             "steps": [
                 {"name": "Stride", "intensityClass": "active", "length": {"value": 20, "unit": "second"},
                  "targets": [{"minValue": 105, "maxValue": 115}]},
                 {"name": "Jog", "intensityClass": "rest", "length": {"value": 40, "unit": "second"},
                  "targets": [{"minValue": 72, "maxValue": 80}]},
             ]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Threshold", "intensityClass": "active", "length": {"value": 1500, "unit": "second"},
                        "targets": [{"minValue": 95, "maxValue": 100}]}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Float recovery", "intensityClass": "rest", "length": {"value": 360, "unit": "second"},
                        "targets": [{"minValue": 70, "maxValue": 78}]}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Cool down", "intensityClass": "coolDown", "length": {"value": 600, "unit": "second"},
                        "targets": [{"minValue": 72, "maxValue": 80}]}]},
        ],
    }
    al1 = align_laps(flatten_structure(s1_structure), s1_laps)
    assert al1 is not None
    raw_win = pa_hr_window(t, al1)
    assert raw_win is not None and windowed_decoupling(s1_series, s1_laps, *raw_win, "Run")[0] > 9.0

    f1 = tmp_path / "s1.json"
    f1.write_text(json.dumps({"data": s1_series}), encoding="utf-8")
    for w in runner.workouts:
        if w["id"] == "w_race_5k":
            w["structured_workout"] = s1_structure
            w["distance_actual_km"] = round(km, 2)
            w["duration_actual"] = round(t / 3600.0, 4)
    runner.analysis_overrides["w_race_5k"] = {
        "workoutId": "w_race_5k",
        "lapData": s1_laps,
        "totals": {"Distance": {"value": round(km, 2), "unit": "km"}, "Duration": {"value": t, "unit": "s"},
                   "Pa:Hr": {"value": 11.2, "unit": "%"}, "Avg heart rate": {"value": 146, "unit": "bpm"}},
        "startTimestamp": "2026-10-20T09:00:00",
        "data_file": str(f1),
    }
    ctx1 = runner.ctx()
    out1 = asyncio.run(analyze_workout(ctx1, workout_id="w_race_5k"))
    tiles1 = {tile["key"]: tile for tile in ctx1.state["workout_report_data"]["tiles"]}
    assert tiles1["decoupling"] == {"key": "decoupling", "label": "Pa:Hr", "value": "2.5", "unit": "%", "sub": "work block"}
    assert "Pa:Hr (work block," in out1 and "2.5%" in out1 and "11.2%" not in out1
    assert runner.training_records["w_race_5k"]["session_decoupling"] == 2.5

    # 2. Two work blocks >= 8' (20' @ 2.0% and 10' @ 5.0% -> duration-weighted 3.0%), plus >8' strides & rest excluded.
    s2_series: list[dict] = []
    s2_laps: list[dict] = []
    t, km = 0.0, 0.0
    t, km = _append_segment(s2_series, s2_laps, t, km, 600, 10.0, 120.0)   # Warm up 10'
    for _ in range(8):                                                      # 8x (20" / 60") = 10.7' strides -> excluded
        t, km = _append_segment(s2_series, s2_laps, t, km, 20, 15.5, 132.0)
        t, km = _append_segment(s2_series, s2_laps, t, km, 60, 9.5, 125.0)
    # Work block A: 1200s (20'), 12.0 kph @ 150 -> 153.06 bpm => 2.0%
    t, km = _append_segment(s2_series, s2_laps, t, km, 1200, 12.0, 150.0, 12.0, 153.061)
    # Set recovery block: 600s (10' rest) -> excluded
    t, km = _append_segment(s2_series, s2_laps, t, km, 600, 9.0, 135.0)
    # Work block B: 600s (10'), 13.5 kph @ 160 -> 168.42 bpm => 5.0%
    t, km = _append_segment(s2_series, s2_laps, t, km, 600, 13.5, 160.0, 13.5, 168.421)
    t, km = _append_segment(s2_series, s2_laps, t, km, 600, 9.5, 132.0)    # Cool down 10'

    s2_structure = {
        "primaryIntensityMetric": "percentOfThresholdPace",
        "structure": [
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Warm up", "intensityClass": "warmUp", "length": {"value": 600, "unit": "second"},
                        "targets": [{"minValue": 72, "maxValue": 80}]}]},
            {"type": "repetition", "length": {"value": 8, "unit": "repetition"},
             "steps": [
                 {"name": "Fast burst", "intensityClass": "active", "length": {"value": 20, "unit": "second"},
                  "targets": [{"minValue": 105, "maxValue": 115}]},
                 {"name": "Easy float", "intensityClass": "rest", "length": {"value": 60, "unit": "second"},
                  "targets": [{"minValue": 72, "maxValue": 80}]},
             ]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Marathon pace", "intensityClass": "active", "length": {"value": 1200, "unit": "second"},
                        "targets": [{"minValue": 88, "maxValue": 92}]}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Set recovery", "intensityClass": "rest", "length": {"value": 600, "unit": "second"},
                        "targets": [{"minValue": 70, "maxValue": 78}]}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Threshold", "intensityClass": "active", "length": {"value": 600, "unit": "second"},
                        "targets": [{"minValue": 97, "maxValue": 101}]}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Cool down", "intensityClass": "coolDown", "length": {"value": 600, "unit": "second"},
                        "targets": [{"minValue": 72, "maxValue": 80}]}]},
        ],
    }
    f2 = tmp_path / "s2.json"
    f2.write_text(json.dumps({"data": s2_series}), encoding="utf-8")
    for w in runner.workouts:
        if w["id"] == "w_race_5k":
            w["structured_workout"] = s2_structure
            w["distance_actual_km"] = round(km, 2)
            w["duration_actual"] = round(t / 3600.0, 4)
    runner.analysis_overrides["w_race_5k"] = {
        "workoutId": "w_race_5k",
        "lapData": s2_laps,
        "totals": {"Distance": {"value": round(km, 2), "unit": "km"}, "Duration": {"value": t, "unit": "s"},
                   "Pa:Hr": {"value": 12.4, "unit": "%"}, "Avg heart rate": {"value": 148, "unit": "bpm"}},
        "startTimestamp": "2026-10-20T09:00:00",
        "data_file": str(f2),
    }
    ctx2 = runner.ctx()
    out2 = asyncio.run(analyze_workout(ctx2, workout_id="w_race_5k"))
    tiles2 = {tile["key"]: tile for tile in ctx2.state["workout_report_data"]["tiles"]}
    assert tiles2["decoupling"] == {
        "key": "decoupling",
        "label": "Pa:Hr",
        "value": "3.0",
        "unit": "%",
        "sub": "2 work blocks",
    }
    assert "Pa:Hr (2 work blocks, 30 min weighted): 3.0%" in out2
    assert "Marathon pace" in out2 and "2.0%" in out2
    assert "Threshold" in out2 and "5.0% [highest target intensity]" in out2
    assert "Set recovery: Pa:Hr" not in out2 and "Fast burst" not in out2.split("**Decoupling per work block**")[1]
    assert runner.training_records["w_race_5k"]["session_decoupling"] == 3.0

    # 3. Unaligned structured interval workout (1 manual lap) suppresses whole-session decoupling in tile & Totals.
    runner.analysis_overrides["w_race_5k"] = {
        "workoutId": "w_race_5k",
        "lapData": [s2_laps[0]],
        "totals": {"Distance": {"value": round(km, 2), "unit": "km"}, "Duration": {"value": t, "unit": "s"},
                   "Pa:Hr": {"value": 11.2, "unit": "%"}, "Avg heart rate": {"value": 148, "unit": "bpm"}},
        "startTimestamp": "2026-10-20T09:00:00",
        "data_file": str(f2),
    }
    ctx3 = runner.ctx()
    out3 = asyncio.run(analyze_workout(ctx3, workout_id="w_race_5k"))
    tiles3 = {tile["key"]: tile for tile in ctx3.state["workout_report_data"]["tiles"]}
    assert "decoupling" not in tiles3
    assert "11.2%" not in out3

    # 3b. Aligned short-sprint structured workout (< 8' work block) also omits decoupling.
    s3b_series: list[dict] = []
    s3b_laps: list[dict] = []
    t3, km3 = 0.0, 0.0
    t3, km3 = _append_segment(s3b_series, s3b_laps, t3, km3, 900, 10.0, 122.0)
    t3, km3 = _append_segment(s3b_series, s3b_laps, t3, km3, 360, 14.5, 162.0)  # 6' (< 8' min block)
    t3, km3 = _append_segment(s3b_series, s3b_laps, t3, km3, 900, 9.5, 130.0)
    f3b = tmp_path / "s3b.json"
    f3b.write_text(json.dumps({"data": s3b_series}), encoding="utf-8")
    for w in runner.workouts:
        if w["id"] == "w_race_5k":
            w["structured_workout"] = {
                "primaryIntensityMetric": "percentOfThresholdPace",
                "structure": [
                    {"type": "step", "length": {"value": 1, "unit": "repetition"},
                     "steps": [{"name": "Warm up", "intensityClass": "warmUp", "length": {"value": 900, "unit": "second"}}]},
                    {"type": "step", "length": {"value": 1, "unit": "repetition"},
                     "steps": [{"name": "Short hill block", "intensityClass": "active", "length": {"value": 360, "unit": "second"},
                                "targets": [{"minValue": 102, "maxValue": 108}]}]},
                    {"type": "step", "length": {"value": 1, "unit": "repetition"},
                     "steps": [{"name": "Cool down", "intensityClass": "coolDown", "length": {"value": 900, "unit": "second"}}]},
                ],
            }
            w["distance_actual_km"] = round(km3, 2)
            w["duration_actual"] = round(t3 / 3600.0, 4)
    runner.analysis_overrides["w_race_5k"] = {
        "workoutId": "w_race_5k",
        "lapData": s3b_laps,
        "totals": {"Distance": {"value": round(km3, 2), "unit": "km"}, "Duration": {"value": t3, "unit": "s"},
                   "Pa:Hr": {"value": 9.8, "unit": "%"}, "Avg heart rate": {"value": 136, "unit": "bpm"}},
        "startTimestamp": "2026-10-20T09:00:00",
        "data_file": str(f3b),
    }
    ctx3b = runner.ctx()
    out3b = asyncio.run(analyze_workout(ctx3b, workout_id="w_race_5k"))
    assert "decoupling" not in {tile["key"] for tile in ctx3b.state["workout_report_data"]["tiles"]}
    assert "9.8%" not in out3b

    # 4. Unstructured steady run >= 20' keeps plain session Pa:Hr with sub=None.
    s4_series: list[dict] = []
    s4_laps: list[dict] = []
    t4, km4 = _append_segment(s4_series, s4_laps, 0.0, 0.0, 2400, 11.5, 140.0, 11.5, 144.33)  # ~3.0% after 5' skip
    f4 = tmp_path / "s4.json"
    f4.write_text(json.dumps({"data": s4_series}), encoding="utf-8")
    for w in runner.workouts:
        if w["id"] == "w_race_5k":
            w["structured_workout"] = None
            w["distance_actual_km"] = round(km4, 2)
            w["duration_actual"] = round(t4 / 3600.0, 4)
    runner.analysis_overrides["w_race_5k"] = {
        "workoutId": "w_race_5k",
        "lapData": s4_laps,
        "totals": {"Distance": {"value": round(km4, 2), "unit": "km"}, "Duration": {"value": t4, "unit": "s"},
                   "Pa:Hr": {"value": 8.9, "unit": "%"}, "Avg heart rate": {"value": 142, "unit": "bpm"}},
        "startTimestamp": "2026-10-20T09:00:00",
        "data_file": str(f4),
    }
    ctx4 = runner.ctx()
    out4 = asyncio.run(analyze_workout(ctx4, workout_id="w_race_5k"))
    tiles4 = {tile["key"]: tile for tile in ctx4.state["workout_report_data"]["tiles"]}
    assert tiles4["decoupling"]["sub"] is None
    assert "work block" not in out4 and f"{tiles4['decoupling']['value']}%" in out4


def test_align_laps_accepts_shortened_trailing_cooldown():
    from running_coach.features.workout_analysis.helpers.planned_vs_executed import format_structured_execution
    from running_coach.shared.workout_structure import align_laps, flatten_structure, is_short_step

    structure = {
        "primaryIntensityMetric": "percentOfThresholdPace",
        "structure": [
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Warm up", "intensityClass": "warmUp", "length": {"value": 900, "unit": "second"}}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "VO2max", "intensityClass": "active", "length": {"value": 600, "unit": "meter"}}]},
            {"type": "step", "length": {"value": 1, "unit": "repetition"},
             "steps": [{"name": "Cool down", "intensityClass": "coolDown", "length": {"value": 600, "unit": "second"}}]},
        ],
    }
    steps = flatten_structure(structure)
    base = [
        {"Name": "Lap 1", "TotalTimerTime": 900, "TotalDistance": 2500, "AveragePace": 360, "AverageHeartRate": 128},
        {"Name": "Lap 2", "TotalTimerTime": 150, "TotalDistance": 600, "AveragePace": 250, "AverageHeartRate": 162},
    ]

    # Single-lap shortened cool-down (8:00 of 10:00) aligns and annotates actual time done.
    short_laps = [*base, {"Name": "Lap 3", "TotalTimerTime": 480, "TotalDistance": 1440, "AveragePace": 333, "AverageHeartRate": 150}]
    al = align_laps(steps, short_laps)
    assert al is not None and len(al.steps) == 3
    assert not is_short_step(al.steps[0]) and not is_short_step(al.steps[1]) and is_short_step(al.steps[2])
    rendered = format_structured_execution(structure, short_laps, {}, None, "Run", al)
    assert "10:00 (8:00 done)" in rendered

    # Multi-lap shortened cool-down (5:30 + 2:30 of 10:00) also aligns.
    split_cd = [
        *base,
        {"Name": "Lap 3", "TotalTimerTime": 330, "TotalDistance": 1000, "AveragePace": 330},
        {"Name": "Lap 4", "TotalTimerTime": 150, "TotalDistance": 440, "AveragePace": 340},
    ]
    assert align_laps(steps, split_cd) is not None

    # Missing cool-down (0 trailing laps) and overshot cool-down (13:00 of 10:00) still fail alignment.
    assert align_laps(steps, base) is None
    overshot = [*base, {"Name": "Lap 3", "TotalTimerTime": 780, "TotalDistance": 2300, "AveragePace": 339}]
    assert align_laps(steps, overshot) is None


def test_format_workout_analysis_compact_unaligned_laps_table():
    from running_coach.features.workout_analysis.helpers.workout_summary_text import format_workout_analysis

    data = {
        "workoutId": "w_unaligned",
        "lapData": [
            {
                "Name": "Lap 1",
                "TotalTimerTime": 900,
                "TotalDistance": 2490,
                "AveragePace": 362,
                "NormalizedGradedPace": 380,
                "AverageHeartRate": 125,
                "MaximumHeartRate": 136,
                "AverageCadence": 174,
                "PacePulseDecoupling": 3.4,
                "AverageGroundContactTime": 271,
                "AverageStrideLength": 0.95,
                "AverageVerticalOscillation": 8.7,
            },
            {
                "Name": "Lap 2",
                "TotalTimerTime": 90,
                "TotalDistance": 140,
                "AveragePace": 624,
                "AverageHeartRate": 147,
                "MaximumHeartRate": 169,
                "AverageCadence": 112,
                "PacePulseDecoupling": -41.35,
            },
        ],
    }
    out = format_workout_analysis(data, title="Intervals", sport="Run", include_laps=True)
    assert "| Lap | Dist | Dur | Pace (/km) | HR (bpm) | Form (Cad · SL · GCT · VR) | Pa:Hr |" in out
    assert "3.4%" in out
    assert "-41.35%" not in out
    assert "Elev" not in out and "Pwr" not in out and "Grade" not in out and "VAM" not in out
    assert "| 1 | 2.49km | 15.0m | 6:02 (NGP 6:20) | 125/136 | 174·0.95m·271ms·9.2% | 3.4% |" in out
    assert "| 2 | 0.14km | 1.5m | 10:24 | 147/169 | 112 | - |" in out




