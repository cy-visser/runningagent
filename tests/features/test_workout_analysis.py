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
    assert report["title"] == "Autumn 5K Race" and report["sport_family"] == "run"
    assert report["date"] == "2026-10-20" and report["start_time"] == "09:00"
    assert report["location"] == "Portland, OR"  # GPS start lies next to the profile's home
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
    assert "|Step|Target|Pace (/km)|HR|Form (Cad/SL/GCT/VR)|Δ (s/km)|" in out
    assert "|″|" in out
    wu_row = next(ln for ln in out.splitlines() if ln.startswith("|Warm up|"))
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


def test_format_structured_execution_collapses_warmup_strides_only_with_main_work():
    from running_coach.coach.report_memory import _compact_report_text
    from running_coach.features.workout_analysis.helpers.planned_vs_executed import format_structured_execution
    from running_coach.shared.workout_structure import Alignment, ExecutedStep, flatten_structure

    thr = {"threshold_speed": 1000.0 / 285.0, "lthr": 172}  # 4:45/km
    stride_block = {
        "type": "repetitionBlock",
        "length": {"value": 2, "unit": "repetition"},
        "steps": [
            {"name": "Stride", "intensityClass": "active", "length": {"value": 20, "unit": "second"},
             "targets": [{"minValue": 105, "maxValue": 115}]},
            {"name": "Jog", "intensityClass": "rest", "length": {"value": 40, "unit": "second"},
             "targets": [{"minValue": 75, "maxValue": 80}]},
        ],
    }
    wu = {"type": "step", "length": {"value": 1, "unit": "repetition"},
          "steps": [{"name": "Warm up", "intensityClass": "warmUp", "length": {"value": 600, "unit": "second"}}]}
    cd = {"type": "step", "length": {"value": 1, "unit": "repetition"},
          "steps": [{"name": "Cool down", "intensityClass": "coolDown", "length": {"value": 600, "unit": "second"}}]}
    main_block = {
        "type": "repetitionBlock",
        "length": {"value": 2, "unit": "repetition"},
        "steps": [
            {"name": "VO2max", "intensityClass": "active", "length": {"value": 800, "unit": "meter"},
             "targets": [{"minValue": 111, "maxValue": 113}]},
            {"name": "Walk", "intensityClass": "rest", "length": {"value": 120, "unit": "second"}},
        ],
    }

    def _ex(step, dur_s, dist_km, pace_s, hr=150):
        return ExecutedStep(
            step=step, laps=[], start=0.0, end=float(dur_s), dur_s=dur_s, dist_km=dist_km,
            pace_s=pace_s, hr_avg=hr, hr_max=hr + 8, power=None, cadence=180,
        )

    # 1. Interval workout: warm-up stride/jog rows collapse, main work + walk rows stay, summary keeps target & actual range.
    iv_struct = {"primaryIntensityMetric": "percentOfThresholdPace", "structure": [wu, stride_block, main_block, cd]}
    iv_steps = flatten_structure(iv_struct)
    iv_execs = [
        _ex(iv_steps[0], 600, 1.67, 360, 128),
        _ex(iv_steps[1], 20, 0.08, 250, 142),
        _ex(iv_steps[2], 40, 0.11, 365, 140),
        _ex(iv_steps[3], 20, 0.08, 265, 145),
        _ex(iv_steps[4], 40, 0.11, 370, 141),
        _ex(iv_steps[5], 204, 0.8, 255, 162),
        _ex(iv_steps[6], 120, 0.18, 660, 142),
        _ex(iv_steps[7], 202, 0.8, 253, 166),
        _ex(iv_steps[8], 120, 0.18, 660, 145),
        _ex(iv_steps[9], 600, 1.67, 360, 148),
    ]
    out = format_structured_execution(iv_struct, [], thr, None, "Run", Alignment(steps=iv_execs, extra_laps=[]))
    assert "|Stride 1/2|" not in out and "|Jog 1/2|" not in out
    assert "|VO2max 1/2|" in out and "|VO2max 2/2|" in out and "|Walk 1/2|" in out and "|Walk 2/2|" in out
    assert "Stride: target 4:08–4:31/km, actual 4:10–4:25/km, spread 15s" in out
    # Tight-pipe rows still start with `|` so report_memory strips them on compaction.
    compacted = _compact_report_text("analyze_workout", out)
    assert "|VO2max 1/2|" not in compacted and "|Step|" not in compacted

    # 2. Truncated step inside the stride block prevents collapsing that stride block.
    short_execs = list(iv_execs)
    short_execs[2] = _ex(iv_steps[2], 5, 0.01, 365, 140)
    out_short = format_structured_execution(iv_struct, [], thr, None, "Run", Alignment(steps=short_execs, extra_laps=[]))
    assert "|Stride 1/2|" in out_short and "|Jog 1/2|" in out_short

    # 3. Easy run + strides (no main quality block) keeps stride rows visible.
    easy_step = {"type": "step", "length": {"value": 1, "unit": "repetition"},
                 "steps": [{"name": "Easy", "intensityClass": "active", "length": {"value": 8000, "unit": "meter"},
                            "targets": [{"minValue": 75, "maxValue": 80}]}]}
    easy_struct = {"primaryIntensityMetric": "percentOfThresholdPace", "structure": [easy_step, stride_block]}
    easy_steps = flatten_structure(easy_struct)
    easy_execs = [
        _ex(easy_steps[0], 2880, 8.0, 360, 132),
        _ex(easy_steps[1], 20, 0.08, 250, 142),
        _ex(easy_steps[2], 40, 0.11, 365, 140),
        _ex(easy_steps[3], 20, 0.08, 260, 144),
        _ex(easy_steps[4], 40, 0.11, 365, 141),
    ]
    out_easy = format_structured_execution(easy_struct, [], thr, None, "Run", Alignment(steps=easy_execs, extra_laps=[]))
    assert "|Stride 1/2|" in out_easy and "|Jog 1/2|" in out_easy

    # 4. Pure WU + strides + CD session (no other active block) keeps stride rows visible.
    pure_struct = {"primaryIntensityMetric": "percentOfThresholdPace", "structure": [wu, stride_block, cd]}
    pure_steps = flatten_structure(pure_struct)
    pure_execs = [
        _ex(pure_steps[0], 600, 1.67, 360, 128),
        _ex(pure_steps[1], 20, 0.08, 250, 142),
        _ex(pure_steps[2], 40, 0.11, 365, 140),
        _ex(pure_steps[3], 20, 0.08, 260, 144),
        _ex(pure_steps[4], 40, 0.11, 365, 141),
        _ex(pure_steps[5], 600, 1.67, 360, 140),
    ]
    out_pure = format_structured_execution(pure_struct, [], thr, None, "Run", Alignment(steps=pure_execs, extra_laps=[]))
    assert "|Stride 1/2|" in out_pure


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


def test_analyze_workout_query_matching_and_non_terminal_miss(runner):
    from datetime import date

    from running_coach.features.workout_analysis.helpers.session_selection import match_completed_workout
    from running_coach.tests.fakes import CANOVA

    canova_km = sum(lap["TotalDistance"] for lap in CANOVA["laps"])
    runner.workouts.extend([
        {
            "id": "w_6x600",
            "date": "2026-10-21",
            "start_time": "2026-10-21T07:40:00",
            "title": "Intervals 6x600m",
            "sport": "Run",
            "type": "completed",
            "distance_actual_km": canova_km,
            "duration_actual": 0.84,
            "tss_actual": 72.0,
        },
        {
            "id": "w_sc_21",
            "date": "2026-10-21",
            "start_time": "2026-10-21T17:00:00",
            "title": "Evening S&C",
            "sport": "Strength",
            "type": "completed",
            "duration_actual": 0.6,
            "tss_actual": 22.0,
        },
        {
            "id": "w_desc_mention",
            "date": "2026-10-24",
            "start_time": "2026-10-24T08:00:00",
            "title": "Easy Recovery",
            "sport": "Run",
            "type": "completed",
            "description": "Shakeout recovering from 6x600m",
            "distance_actual_km": canova_km,
            "duration_actual": 0.5,
            "tss_actual": 30.0,
        },
        {
            "id": "w_desc_only",
            "date": "2026-10-22",
            "start_time": "2026-10-22T07:30:00",
            "title": "VO2max Track",
            "sport": "Run",
            "type": "completed",
            "description": "15' WU · 5× (800 m @ 4:06–4:10/km / 1:30 walk) · 10' CD",
            "distance_actual_km": canova_km,
            "duration_actual": 0.9,
            "tss_actual": 78.0,
        },
        {
            "id": "w_1600",
            "date": "2026-10-25",
            "start_time": "2026-10-25T08:00:00",
            "title": "Repeats 3x1600m",
            "sport": "Run",
            "type": "completed",
            "distance_actual_km": canova_km,
            "duration_actual": 0.9,
            "tss_actual": 80.0,
        },
        {
            "id": "w_str_row",
            "date": "2026-10-26",
            "start_time": "2026-10-26T18:00:00",
            "title": "Gym 4x400m row",
            "sport": "Strength",
            "type": "completed",
            "duration_actual": 0.5,
            "tss_actual": 20.0,
        },
        {
            "id": "w_old_6x600",
            "date": "2026-10-01",
            "start_time": "2026-10-01T07:30:00",
            "title": "Intervals 6x600m",
            "sport": "Run",
            "type": "completed",
            "distance_actual_km": canova_km,
            "duration_actual": 0.8,
            "tss_actual": 70.0,
        },
        {
            "id": "w_dup_early",
            "date": "2026-10-14",
            "start_time": "2026-10-14T07:30:00",
            "title": "Tempo Check",
            "sport": "Run",
            "type": "completed",
            "distance_actual_km": canova_km,
            "duration_actual": 0.7,
            "tss_actual": 60.0,
        },
        {
            "id": "w_dup_late",
            "date": "2026-10-23",
            "start_time": "2026-10-23T07:30:00",
            "title": "Tempo Check",
            "sport": "Run",
            "type": "completed",
            "distance_actual_km": canova_km,
            "duration_actual": 0.7,
            "tss_actual": 60.0,
        },
    ])

    completed = [w for w in runner.workouts if w.get("type") == "completed"]
    # Title beats newer description mention; interval normalization & digit boundaries hold.
    assert match_completed_workout(completed, "6x600m", sport="run")["id"] == "w_6x600"
    assert match_completed_workout(completed, "6x600m intervals", sport="run")["id"] == "w_6x600"
    assert match_completed_workout(completed, "600m", sport="run")["id"] == "w_6x600"  # not w_1600
    assert match_completed_workout(completed, "5x800m", sport="run")["id"] == "w_desc_only"
    assert match_completed_workout(completed, "4x400m", sport="run") is None  # strict sport filter
    assert match_completed_workout(completed, "Tempo Check", sport="run")["id"] == "w_dup_late"
    assert (
        match_completed_workout(completed, "Tempo Check", sport="run", anchor_date=date(2026, 10, 12))["id"]
        == "w_dup_early"
    )

    # End-to-end standalone query uses a 14-day window (2026-10-13..2026-10-27) and emits the banner.
    runner.tp_calls.clear()
    ctx = runner.ctx()
    out = asyncio.run(analyze_workout(ctx, query="6 x 600", sport="run"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"][0] == {
        "start_date": "2026-10-13",
        "end_date": "2026-10-27",
    }
    assert "Intervals 6x600m" in out
    assert "Other completed sessions on 2026-10-21" in out and "Evening S&C" in out
    assert ctx.state["workout_report_data"]["workout_id"] == "w_6x600"

    # Anchored query searches +/- 6 days around date_str to reach older workouts.
    runner.tp_calls.clear()
    old_ctx = runner.ctx()
    asyncio.run(analyze_workout(old_ctx, query="6x600m", date_str="2026-10-02", sport="run"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"][0] == {
        "start_date": "2026-09-26",
        "end_date": "2026-10-08",
    }
    assert old_ctx.state["workout_report_data"]["workout_id"] == "w_old_6x600"

    # Miss returns compact candidate list without ending the turn.
    miss_ctx = runner.ctx()
    miss_out = asyncio.run(analyze_workout(miss_ctx, query="4x400m", sport="run"))
    assert miss_out.startswith("No completed workout matching '4x400m' in 2026-10-13..2026-10-27.")
    assert "2026-10-21 Run 'Intervals 6x600m' [w_6x600]" in miss_out
    assert "Call analyze_workout(workout_id=...)" in miss_out
    assert miss_ctx.actions.skip_summarization is not True
    assert miss_ctx.reply_text() is None


def test_analyze_workout_lazy_lookback_uses_single_day_and_cache(runner):
    from google.adk.events.event import Event
    from google.genai import types

    from running_coach.features.schedule_lookup.get_schedule_tool import get_schedule

    # 1. Uncached day with a completed workout fetches 2 prior days + target day in ONE call (not 8 days).
    runner.tp_calls.clear()
    bike_out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-22", sport="bike"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-20", "end_date": "2026-10-22"}
    ]
    assert "**Prior training (2 days):**\n- 2026-10-20 (Tue): " in bike_out
    assert "'Threshold 2 x 15''" in bike_out and "'Autumn 5K Race'" in bike_out and "total TSS 167" in bike_out
    assert "\n- 2026-10-21 (Wed): No completed sessions." in bike_out

    # 2. Already-cached week -> 0 tp_get_workouts calls when analyzing a day inside it.
    cached_ctx = runner.ctx()
    cached_ctx.session.id = "sess-lazy-lookback"
    asyncio.run(get_schedule(cached_ctx, start_date="2026-10-19", end_date="2026-10-25"))
    runner.tp_calls.clear()
    asyncio.run(analyze_workout(cached_ctx, date_str="2026-10-22", sport="bike"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == []

    # 3. Empty day after a completed prior day reuses the single 3-day fetch; standalone sets skip_summarization.
    runner.tp_calls.clear()
    empty_ctx = runner.ctx()
    empty_out = asyncio.run(analyze_workout(empty_ctx, date_str="2026-10-25"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-23", "end_date": "2026-10-25"},
    ]
    assert "2026-10-24" in empty_out
    assert empty_ctx.actions.skip_summarization is True

    # 4. Empty day in a multi-tool turn does NOT abort the turn with skip_summarization.
    multi_ctx = runner.ctx()
    multi_ctx.agent_name = "coaching_agent"
    multi_ctx.session.events = [
        Event(
            invocation_id=multi_ctx.invocation_id,
            author="coaching_agent",
            content=types.Content(
                role="model",
                parts=[
                    types.Part(function_call=types.FunctionCall(id="c1", name="get_schedule", args={})),
                    types.Part(function_call=types.FunctionCall(id="c2", name="analyze_workout", args={})),
                ],
            ),
        )
    ]
    multi_out = asyncio.run(analyze_workout(multi_ctx, date_str="2026-10-25"))
    assert multi_out == empty_out
    assert multi_ctx.actions.skip_summarization is not True
    assert multi_ctx.reply_text() is None

    # 5. Empty d and d-1 still finds d-2 in 1 call; empty d-2 too falls back to d-7..d-3 without re-fetching d-2..d-1.
    runner.workouts = [w for w in runner.workouts if w["date"] != "2026-10-24"]
    runner.tp_calls.clear()
    one_empty_out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-25"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-23", "end_date": "2026-10-25"},
    ]
    assert "2026-10-23" in one_empty_out

    runner.workouts = [w for w in runner.workouts if w["date"] != "2026-10-23"]
    runner.tp_calls.clear()
    two_empty_out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-25"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-23", "end_date": "2026-10-25"},
        {"start_date": "2026-10-18", "end_date": "2026-10-22"},
    ]
    assert "2026-10-22" in two_empty_out


def test_analyze_workout_multi_tool_turn_suppresses_banner_and_invalidates_stale_projection(runner, monkeypatch):
    from typing import AsyncGenerator

    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_request import LlmRequest
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    from running_coach.agent import app
    from running_coach.coach.coaching.coaching_agent import coaching_agent
    from running_coach.coach.model_config import SKILL_PROTOCOL_START
    from running_coach.shared.goal_plan import active_race_goal, goal_key
    from running_coach.shared.goal_projection.projection_cache import RACE_PROJECTION_SCHEMA_VERSION
    from running_coach.shared.session_state import (
        AUTH_EMAIL_STATE_KEY,
        SCHEDULE_DATA_STATE_KEY,
        WORKOUT_REPORT_STATE_KEY,
    )
    from running_coach.tests.fakes import EMAIL, PLAN_PROFILE, TODAY

    active_goal, _, _ = active_race_goal(PLAN_PROFILE, TODAY)
    runner.race_projection_cache["alex_runner"] = {
        "version": RACE_PROJECTION_SCHEMA_VERSION,
        "goal_key": goal_key(active_goal),
        "as_of_date": "2026-10-27",
        "projection": {"status": "ready", "sessions_audit": [{"workout_id": "other"}]},
    }

    class ParallelLookupLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request.model_copy(deep=True))
            if len(self.requests) == 1:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="c-sched", name="get_schedule", args={"start_date": "2026-10-28"}
                    )),
                    types.Part(function_call=types.FunctionCall(
                        id="c-aw", name="analyze_workout", args={"query": "5K Race", "sport": "run"}
                    )),
                ]))
                return
            yield LlmResponse(content=types.Content(role="model", parts=[
                types.Part(text="Run tomorrow controlled.")
            ]))

    llm = ParallelLookupLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def run_turn():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        async for _ in r.run_async(
            user_id="web_runner",
            session_id=session.id,
            state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
            new_message=types.Content(
                role="user",
                parts=[types.Part(text="How should I run tomorrow? Last week's 5K Race was hard.")],
            ),
        ):
            pass
        return await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)

    runner.tp_calls.clear()
    session = asyncio.run(run_turn())
    assert WORKOUT_REPORT_STATE_KEY not in session.state
    assert SCHEDULE_DATA_STATE_KEY not in session.state
    assert len(llm.requests) == 2
    assert not any(SKILL_PROTOCOL_START in (p.text or "") for c in llm.requests[1].contents for p in c.parts or [])
    assert "w_race_5k" in runner.training_records
    # No multi-month race-projection recompute; only the 1-day schedule, 14-day query, and 1-day PMC fetch.
    workout_ranges = sorted(
        (kw["start_date"], kw["end_date"]) for n, kw in runner.tp_calls if n == "tp_get_workouts"
    )
    assert workout_ranges == [("2026-10-13", "2026-10-27"), ("2026-10-28", "2026-10-28")]
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_fitness"] == [
        {"start_date": "2026-10-20", "end_date": "2026-10-20"}
    ]
    # Stale same-day projection missing w_race_5k is invalidated for lazy refresh.
    assert "alex_runner" not in runner.race_projection_cache

    # A prior-day cached projection is left untouched (neither recomputed nor deleted) on a multi-tool turn.
    prior_doc = {
        "version": RACE_PROJECTION_SCHEMA_VERSION,
        "goal_key": goal_key(active_goal),
        "as_of_date": "2026-10-26",
        "projection": {"status": "ready", "sessions_audit": [{"workout_id": "other"}]},
    }
    runner.race_projection_cache["alex_runner"] = dict(prior_doc)
    llm.requests = []
    asyncio.run(run_turn())
    assert runner.race_projection_cache["alex_runner"] == prior_doc


def test_analyze_workout_standalone_race_projection_skips_when_already_included_or_old(runner):
    from running_coach.tests.fakes import CANOVA

    # 1. Empty cache -> standalone quality/race workout computes & caches the projection.
    ctx1 = runner.ctx()
    asyncio.run(analyze_workout(ctx1, date_str="2026-10-20"))
    assert ctx1.state["workout_report_data"]["workout_id"] == "w_race_5k"
    cached = runner.race_projection_cache.get("alex_runner")
    assert cached is not None
    assert cached["trigger_workout"]["workout_id"] == "w_race_5k"
    assert any(s["workout_id"] == "w_race_5k" for s in cached["projection"]["sessions_audit"])

    # 2. Re-analyzing a workout already in sessions_audit skips the projection refresh & keeps trigger_workout.
    sentinel = {"workout_id": "w_newer", "date": "2026-10-27", "title": "Newer Threshold", "quality_km": 4.0}
    runner.race_projection_cache["alex_runner"]["trigger_workout"] = sentinel
    runner.tp_calls.clear()
    ctx2 = runner.ctx()
    asyncio.run(analyze_workout(ctx2, date_str="2026-10-20"))
    assert ctx2.state["workout_report_data"]["workout_id"] == "w_race_5k"
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-18", "end_date": "2026-10-20"}
    ]
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_fitness"] == [
        {"start_date": "2026-10-20", "end_date": "2026-10-20"}
    ]
    assert runner.race_projection_cache["alex_runner"]["trigger_workout"] == sentinel

    # 3. Workout older than required_history_start skips recompute even when cache is empty.
    runner.race_projection_cache.clear()
    runner.workouts.append({
        "id": "w_old_race",
        "date": "2026-05-01",
        "start_time": "2026-05-01T09:00:00",
        "title": "Spring 5K Race",
        "sport": "Run",
        "type": "completed",
        "distance_actual_km": sum(lap["TotalDistance"] for lap in CANOVA["laps"]),
        "duration_actual": 0.35,
        "tss_actual": 80.0,
    })
    runner.tp_calls.clear()
    asyncio.run(analyze_workout(runner.ctx(), workout_id="w_old_race"))
    assert "alex_runner" not in runner.race_projection_cache
    # Only the 2-day prior-training context fetch runs; no multi-month projection recompute.
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-04-29", "end_date": "2026-04-30"}
    ]


def test_prior_day_training_pmc_latest_sleep_headers_and_skill_guidance(runner):
    from datetime import date

    from running_coach.coach.coaching.model_callbacks import get_skill_instructions
    from running_coach.features.workout_analysis.helpers.session_selection import (
        format_pmc_line,
        format_prior_training,
    )
    from running_coach.features.workout_analysis.helpers.workout_summary_text import format_workout_analysis
    from running_coach.shared.health_metrics import format_recovery_metrics

    # Double prior day (out of order) + uncompleted planned + DayOff/Other + wrong date.
    sample = [
        {
            "id": "w_sc",
            "date": "2026-12-15",
            "start_time": "2026-12-15T17:21:54",
            "title": "Heavy Machine & Unilateral S&C",
            "type": "completed",
            "sport": "Strength",
            "duration_actual": 0.507169,
            "distance_actual_km": None,
            "tss_actual": 17.95,
            "tss_planned": 30.0,
            "description": "SECRET_LONG_GYM_PROTOCOL " * 40,
        },
        {
            "id": "w_int",
            "date": "2026-12-15",
            "start_time": "2026-12-15T08:06:49",
            "title": "Intervals 5x800m",
            "type": "completed",
            "sport": "Run",
            "duration_actual": 0.915347,
            "distance_actual_km": 9.774,
            "tss_actual": 71.55,
            "tss_planned": 78.0,
            "description": "15' WU · 5x800m",
        },
        {
            "id": "w_skipped",
            "date": "2026-12-15",
            "title": "Skipped Shakeout",
            "type": "planned",
            "sport": "Run",
            "tss_planned": 25.0,
        },
        {"id": "w_off", "date": "2026-12-15", "title": "Rest", "type": "completed", "sport": "DayOff"},
        {"id": "w_other", "date": "2026-12-15", "title": "Note", "type": "completed", "sport": "Other"},
        {"id": "w_today", "date": "2026-12-16", "title": "Easy Run 8 km", "type": "completed", "sport": "Run"},
    ]
    assert format_prior_training(sample, date(2026, 12, 16)) == (
        "**Prior-day training (2026-12-15, Tue):** "
        "'Intervals 5x800m' (Run, 08:06, 9.8 km, 55 min, TSS 72); "
        "'Heavy Machine & Unilateral S&C' (Strength, 17:21, 30 min, TSS 18) — total TSS 90"
    )
    # 00:00 placeholder time and missing tss_actual (no fallback to tss_planned).
    manual = [{
        "id": "w_m", "date": "2026-12-15", "start_time": "2026-12-15T00:00:00",
        "title": "Core", "type": "completed", "sport": "Strength",
        "duration_actual": 0.5, "tss_actual": None, "tss_planned": 25.0,
    }]
    assert format_prior_training(manual, date(2026, 12, 16)) == (
        "**Prior-day training (2026-12-15, Tue):** 'Core' (Strength, 30 min)"
    )
    assert format_prior_training([], date(2026, 12, 16)) == (
        "**Prior-day training (2026-12-15, Tue):** No completed sessions."
    )
    assert format_prior_training(None, date(2026, 12, 16)) == ""

    # PMC line & latest-night sleep formatting.
    assert format_pmc_line(
        [{"date": "2026-12-16", "ctl": 45.3, "atl": 51.4, "tsb": -6.0}], date(2026, 12, 16)
    ) == "- Load (PMC): CTL 45.3 | ATL 51.4 | TSB -6.0 (ATL:CTL 1.13)"
    assert format_pmc_line(
        [{"date": "2026-12-16", "ctl": 0.0, "atl": 10.0, "tsb": 4.2}], date(2026, 12, 16)
    ) == "- Load (PMC): CTL 0.0 | ATL 10.0 | TSB +4.2"
    assert format_pmc_line([{"date": "2026-12-15", "ctl": 45.1}], date(2026, 12, 16)) == ""

    rec = format_recovery_metrics({"sleep": [8.5, 8.5, 6.25], "hrv": [40, 31], "rhr": [53, 53]})
    assert "- Sleep: Avg 7.75 hrs/night (Latest: 6.2 hrs)" in rec
    rec_empty = format_recovery_metrics({"sleep": [], "hrv": [], "rhr": []})
    assert "- Sleep: Avg N/A hrs/night\n" in rec_empty

    # Header always carries trailing `({sport})` for immutable run/bike rubric pinning.
    assert format_workout_analysis({"workoutId": "1"}, title="Easy Run 8 km", sport="Run").startswith(
        "### Workout Analysis [1] Easy Run 8 km (Run)"
    )
    assert format_workout_analysis({"workoutId": "2"}, title="Run after Bike", sport="Run").startswith(
        "### Workout Analysis [2] Run after Bike (Run)"
    )
    assert format_workout_analysis({"workoutId": "3"}, title="Morning Bike", sport="Bike").startswith(
        "### Workout Analysis [3] Morning Bike (Bike)"
    )

    # End-to-end: 2-day prior training + PMC line included.
    expected_prior = (
        "**Prior training (2 days):**\n"
        "- 2026-10-18 (Sun): No completed sessions.\n"
        "- 2026-10-19 (Mon): 'Easy Aerobic Run' (Run, 07:30, 10.0 km, 54 min, TSS 52)"
    )
    out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-20"))
    assert expected_prior in out
    assert "- Load (PMC): CTL " in out and "TSB -4.0" in out

    # Missing recovery metrics still surfaces standalone PMC line.
    runner.failing_tools.add("tp_get_metrics")
    try:
        pmc_only = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-22", sport="bike"))
    finally:
        runner.failing_tools.discard("tp_get_metrics")
    assert "**Load (PMC):** CTL " in pmc_only

    # Failed tp_get_workouts on workout_id path omits prior-day line (no false rest-day claim).
    bike_w = next(w for w in runner.workouts if w["date"] == "2026-10-22" and w["sport"] == "Bike")
    runner.failing_tools.add("tp_get_workouts")
    try:
        failed_prior = asyncio.run(analyze_workout(runner.ctx(), workout_id=bike_w["id"]))
    finally:
        runner.failing_tools.discard("tp_get_workouts")
    assert "### Workout Analysis" in failed_prior
    assert (
        "Prior training" not in failed_prior
        and "Prior-day training" not in failed_prior
        and "No completed sessions" not in failed_prior
    )

    # Left-edge query match (workout_date == q_start == 2026-10-13) fetches q_start - 2 .. q_start - 1.
    runner.workouts.append({
        "id": "w_edge_bike",
        "date": "2026-10-13",
        "start_time": "2026-10-13T07:00:00",
        "title": "Edge Spin",
        "sport": "Bike",
        "type": "completed",
        "distance_actual_km": 20.0,
        "duration_actual": 0.75,
        "tss_actual": 35.0,
    })
    runner.tp_calls.clear()
    edge_out = asyncio.run(analyze_workout(runner.ctx(), query="Edge Spin", sport="bike"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-13", "end_date": "2026-10-27"},
        {"start_date": "2026-10-11", "end_date": "2026-10-12"},
    ]
    assert (
        "**Prior training (2 days):**\n"
        "- 2026-10-11 (Sun): No completed sessions.\n"
        "- 2026-10-12 (Mon): 'Easy Aerobic Run'"
    ) in edge_out

    # q_start + 1 (2026-10-14) in a cached session fetches only the missing day (2026-10-12) and shows both days.
    from running_coach.integrations.trainingpeaks.tp_calls import clear_session_tp_cache

    runner.workouts.append({
        "id": "w_edge_plus1",
        "date": "2026-10-14",
        "start_time": "2026-10-14T07:00:00",
        "title": "Edge Plus One",
        "sport": "Bike",
        "type": "completed",
        "distance_actual_km": 20.0,
        "duration_actual": 0.75,
        "tss_actual": 35.0,
    })
    clear_session_tp_cache()
    try:
        edge1_ctx = runner.ctx()
        edge1_ctx.session.id = "sess-edge-plus1"
        runner.tp_calls.clear()
        edge1_out = asyncio.run(analyze_workout(edge1_ctx, query="Edge Plus One", sport="bike"))
    finally:
        clear_session_tp_cache()
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-10-13", "end_date": "2026-10-27"},
        {"start_date": "2026-10-12", "end_date": "2026-10-12"},
    ]
    assert "- 2026-10-12 (Mon): 'Easy Aerobic Run'" in edge1_out
    assert "- 2026-10-13 (Tue): 'Edge Spin'" in edge1_out

    # Both run and bike SKILL.md instruct interpreting HRV dips against prior training and notes.
    for skill_name in ("workout-analysis", "bike-workout-analysis"):
        text = get_skill_instructions(skill_name) or ""
        assert "prior training" in text and "single-day HRV dip" in text and "calendar notes" in text


def test_is_hard_prior_day_and_context_aware_hrv_chip(runner):
    from datetime import date

    from running_coach.features.workout_analysis.helpers.session_selection import is_hard_prior_day
    from running_coach.features.workout_analysis.helpers.web_report import _readiness

    day = date(2026, 12, 16)
    prev = "2026-12-15"

    def _w(sport="Run", title="Running", hours=0.8, tss=45.0, wtype="completed", d=prev):
        return {
            "id": "x", "date": d, "sport": sport, "title": title,
            "duration_actual": hours, "tss_actual": tss, "type": wtype,
        }

    assert is_hard_prior_day(None, day) is False
    assert is_hard_prior_day([], day) is False
    assert is_hard_prior_day([_w(title="Easy Aerobic Run", hours=0.9, tss=52.0)], day, [{"date": "2026-12-16", "ctl": 50.0}]) is False
    assert is_hard_prior_day([_w(title="Easy 8k + 4x20s strides", hours=0.8, tss=45.0)], day) is False
    # Quality & races
    assert is_hard_prior_day([_w(title="Intervals 5x800m", hours=0.9, tss=72.0)], day) is True
    assert is_hard_prior_day([_w(title="Autumn 5K Race", hours=0.35, tss=50.0)], day) is True
    # Long run / ride (by title or duration)
    assert is_hard_prior_day([_w(title="Long Run", hours=1.2)], day) is True
    assert is_hard_prior_day([_w(title="Morning Run", hours=1.5)], day) is True
    assert is_hard_prior_day([_w(title="Morning Run", hours=1.4)], day) is False
    assert is_hard_prior_day([_w(sport="Bike", title="Sunday Long Ride", hours=1.5)], day) is True
    assert is_hard_prior_day([_w(sport="Bike", title="Cycling", hours=2.0)], day) is True
    assert is_hard_prior_day([_w(sport="Bike", title="Cycling", hours=1.9)], day) is False
    # Strength (non-light >= 20 min or unknown duration; skips light/mobility and short sessions)
    assert is_hard_prior_day([_w(sport="Strength", title="Heavy S&C", hours=0.5, tss=18.0)], day) is True
    assert is_hard_prior_day([_w(sport="Strength", title="Strength", hours=None, tss=None)], day) is True
    assert is_hard_prior_day([_w(sport="Strength", title="Strength", hours=0.25, tss=10.0)], day) is False
    assert is_hard_prior_day([_w(sport="Strength", title="Light mobility 3x10", hours=0.5, tss=10.0)], day) is False
    assert is_hard_prior_day([_w(sport="Strength", title="Yoga & stretch", hours=0.75, tss=15.0)], day) is False
    # Combined TSS >= 1.5 * CTL on workout_date
    double = [_w(title="Running", hours=1.0, tss=50.0), _w(sport="Bike", title="Cycling", hours=1.0, tss=39.5)]
    assert is_hard_prior_day(double, day, [{"date": "2026-12-16", "ctl": 45.3}]) is True
    assert is_hard_prior_day(double, day, [{"date": "2026-12-16", "ctl": 65.0}]) is False
    assert is_hard_prior_day(double, day, [{"date": "2026-12-16", "ctl": 0.0}]) is False
    assert is_hard_prior_day(double, day, [{"date": "2026-12-15", "ctl": 45.3}]) is False
    # Ignores planned, non-training sports, and other dates
    assert is_hard_prior_day([
        _w(title="Intervals 5x800m", hours=None, tss=None, wtype="planned"),
        _w(sport="DayOff", title="Intervals"),
        _w(sport="Other", title="Long Run", tss=200.0),
        _w(title="Intervals 5x800m", d="2026-12-16"),
        _w(title="Intervals 5x800m", d="2026-12-14"),
    ], day, [{"date": "2026-12-16", "ctl": 40.0}]) is False

    # _readiness guards
    base_dated = {
        "hrv": [
            (date(2026, 12, 12), 38.0),
            (date(2026, 12, 13), 40.0),
            (date(2026, 12, 14), 38.0),
            (date(2026, 12, 15), 40.0),
            (date(2026, 12, 16), 31.0),
        ],
        "rhr": [(date(2026, 12, 14), 52.0), (date(2026, 12, 15), 52.0), (date(2026, 12, 16), 53.0)],
        "sleep": [(date(2026, 12, 14), 7.5), (date(2026, 12, 15), 7.5), (date(2026, 12, 16), 7.0)],
    }

    def _by_key(dated, *, hard):
        return {item["key"]: item for item in (_readiness(dated, day, hard_prior_day=hard) or [])}

    muted = _by_key(base_dated, hard=True)["hrv"]
    assert (muted["direction"], muted["tone"]) == ("down", "slate")
    assert muted["note"] == "Expected dip after prior-day load (vs 39 ms avg)"

    # Guard 1a: easy/rest prior day stays amber with no note.
    unexplained = _by_key(base_dated, hard=False)["hrv"]
    assert (unexplained["direction"], unexplained["tone"]) == ("down", "amber") and "note" not in unexplained

    # Guard 1b: stale HRV reading (not on workout_date) stays amber.
    stale_hrv = {**base_dated, "hrv": [(date(2026, 12, 13), 40.0), (date(2026, 12, 14), 40.0), (date(2026, 12, 15), 31.0)]}
    stale = _by_key(stale_hrv, hard=True)["hrv"]
    assert stale["tone"] == "amber" and "note" not in stale

    # Guard 2: multi-day HRV suppression stays amber.
    multi_hrv = {**base_dated, "hrv": [
        (date(2026, 12, 13), 40.0), (date(2026, 12, 14), 40.0),
        (date(2026, 12, 15), 33.0), (date(2026, 12, 16), 31.0),
    ]}
    multi = _by_key(multi_hrv, hard=True)["hrv"]
    assert multi["tone"] == "amber" and "note" not in multi

    # Guard 3: elevated RHR (+2.0 bpm == RHR_FLAT_BPM) keeps HRV amber alongside amber RHR.
    high_rhr = {**base_dated, "rhr": [(date(2026, 12, 14), 52.0), (date(2026, 12, 15), 52.0), (date(2026, 12, 16), 54.0)]}
    rhr_res = _by_key(high_rhr, hard=True)
    assert rhr_res["rhr"]["tone"] == "amber" and rhr_res["hrv"]["tone"] == "amber" and "note" not in rhr_res["hrv"]

    # Guard 4: sharp sleep drop (-0.75 h == SLEEP_DROP_H) keeps HRV amber.
    low_sleep = {**base_dated, "sleep": [(date(2026, 12, 14), 7.5), (date(2026, 12, 15), 7.5), (date(2026, 12, 16), 6.75)]}
    sleep_res = _by_key(low_sleep, hard=True)["hrv"]
    assert sleep_res["tone"] == "amber" and "note" not in sleep_res

    # Upward HRV remains emerald without a note even after a hard day.
    up_hrv = {**base_dated, "hrv": [(date(2026, 12, 15), 40.0), (date(2026, 12, 16), 46.0)]}
    up = _by_key(up_hrv, hard=True)["hrv"]
    assert (up["direction"], up["tone"]) == ("up", "emerald") and "note" not in up

    # End-to-end analyze_workout wiring: 2026-10-21 (Wed) is initially a rest day before 2026-10-22 Z2 Spin.
    for entry in runner.metrics:
        if entry["timeStamp"].startswith("2026-10-22"):
            for detail in entry["details"]:
                if detail["type"] == 60:
                    detail["value"] = 45.0
    rest_ctx = runner.ctx()
    asyncio.run(analyze_workout(rest_ctx, date_str="2026-10-22", sport="bike"))
    rest_hrv = {r["key"]: r for r in rest_ctx.state["workout_report_data"]["readiness"]}["hrv"]
    assert (rest_hrv["direction"], rest_hrv["tone"]) == ("down", "amber") and "note" not in rest_hrv

    runner.workouts.append(_w(title="Intervals 5x800m", hours=0.9, tss=72.0, d="2026-10-21"))
    hard_ctx = runner.ctx()
    asyncio.run(analyze_workout(hard_ctx, date_str="2026-10-22", sport="bike"))
    hard_hrv = {r["key"]: r for r in hard_ctx.state["workout_report_data"]["readiness"]}["hrv"]
    assert (hard_hrv["direction"], hard_hrv["tone"]) == ("down", "slate")
    assert hard_hrv["note"].startswith("Expected dip after prior-day load (vs ")


def test_analyze_workout_includes_recent_calendar_notes(runner):
    from datetime import date

    from running_coach.features.workout_analysis.helpers.session_selection import format_recent_notes
    from running_coach.integrations.trainingpeaks.tp_calls import clear_session_tp_cache

    assert format_recent_notes(None, date(2026, 10, 25), date(2026, 10, 26)) == ""
    assert format_recent_notes([], date(2026, 10, 25), date(2026, 10, 26)) == ""
    assert format_recent_notes([
        {"date": "2026-10-25", "title": "Master Goal: Sub-3:15", "description": "Roadmap"},
        {"date": "2026-10-25", "title": "Rest day", "description": "off"},
        {"date": "2026-10-24", "title": "Out of range", "description": "Ignore"},
    ], date(2026, 10, 25), date(2026, 10, 26)) == ""

    long_desc = "word " * 80
    rendered = format_recent_notes([
        {"date": "2026-10-26", "title": "Late flight", "description": long_desc},
        {"date": "2026-10-25", "title": "Slight calf tightness", "description": "Foam rolled"},
        {"date": "2026-10-27", "title": "Tomorrow note", "description": "Ignore"},
    ], date(2026, 10, 25), date(2026, 10, 26))
    lines = rendered.splitlines()
    assert lines[0] == "**Calendar notes:**"
    assert lines[1] == "- 2026-10-25 (Sun): Slight calf tightness | Foam rolled"
    assert lines[2].startswith("- 2026-10-26 (Mon): Late flight | ") and lines[2].endswith("…")
    assert len(lines) == 3

    # Empty window: fetched in parallel, omitted completely (0 extra tokens).
    runner.tp_calls.clear()
    empty_out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-22", sport="bike"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_list_notes"] == [
        {"start_date": "2026-10-20", "end_date": "2026-10-22"}
    ]
    assert "**Calendar notes:**" not in empty_out

    # Non-empty window (d-2 on 2026-10-24 + n1 on 2026-10-25) sits between prior training and recovery, and reuses session cache.
    runner.notes.append({"id": "n0", "date": "2026-10-24", "title": "Long travel day", "description": "6h train"})
    clear_session_tp_cache()
    try:
        ctx = runner.ctx()
        ctx.session.id = "sess-workout-notes"
        runner.tp_calls.clear()
        out = asyncio.run(analyze_workout(ctx, date_str="2026-10-26"))
        note_block = (
            "**Calendar notes:**\n"
            "- 2026-10-24 (Sat): Long travel day | 6h train\n"
            "- 2026-10-25 (Sun): Slight calf tightness | Foam rolled"
        )
        assert note_block in out
        assert out.index("**Prior training") < out.index("**Calendar notes:**") < out.index("**Recovery context")
        assert [kw for n, kw in runner.tp_calls if n == "tp_list_notes"] == [
            {"start_date": "2026-10-24", "end_date": "2026-10-26"}
        ]

        runner.tp_calls.clear()
        out_cached = asyncio.run(analyze_workout(ctx, date_str="2026-10-26"))
        assert note_block in out_cached
        assert [kw for n, kw in runner.tp_calls if n == "tp_list_notes"] == []
    finally:
        clear_session_tp_cache()

    # Failure in tp_list_notes degrades cleanly without failing the analysis.
    runner.failing_tools.add("tp_list_notes")
    try:
        failed_out = asyncio.run(analyze_workout(runner.ctx(), date_str="2026-10-26"))
    finally:
        runner.failing_tools.discard("tp_list_notes")
    assert "### Workout Analysis" in failed_out and "**Calendar notes:**" not in failed_out






# ------------------------------------------------------------------------------
# Review regressions (B9, laps cap)
# ------------------------------------------------------------------------------

def test_long_lap_lists_are_capped_with_a_summary_of_the_rest():
    from running_coach.features.workout_analysis.helpers.workout_summary_text import (
        MAX_LAP_ROWS,
        format_workout_analysis,
    )

    laps = [{"TotalDistance": 1000.0, "TotalTimerTime": 300.0, "AveragePace": 300.0, "AverageHeartRate": 150 + i % 3}
            for i in range(30)]
    out = format_workout_analysis({"workoutId": "9", "lapData": laps}, title="Long Run", sport="Run")
    rows = [ln for ln in out.splitlines() if ln.startswith("| ") and not ln.startswith("| Lap")]
    assert len(rows) == MAX_LAP_ROWS == 12
    assert "+18 more laps: 18.0 km in 1h 30m (avg 5:00/km, avg HR 151)" in out
    short = format_workout_analysis({"workoutId": "9", "lapData": laps[:5]}, title="Easy", sport="Run")
    assert "more laps" not in short


def test_unreadable_date_is_an_error_not_today(runner):
    out = asyncio.run(analyze_workout(runner.ctx(), date_str="last tuesday-ish"))
    assert out.startswith("Error:") and "last tuesday-ish" in out
    assert not [n for n, _ in runner.tp_calls if n == "tp_analyze_workout"]
