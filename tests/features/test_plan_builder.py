"""Behavioural tests for the plan builder: session codes, plan diff, staging, per-week apply and the guard."""

import asyncio
import json
from datetime import date

import pytest

from running_coach.features.plan_builder import apply_training_plan_tool as apply_module
from running_coach.features.plan_builder.apply_training_plan_tool import apply_training_plan
from running_coach.features.plan_builder.fetch_plan_context_tool import fetch_plan_context
from running_coach.features.plan_builder.helpers.plan_diff import diff_week
from running_coach.features.plan_builder.helpers.plan_expand import expand_week, normalize_plan
from running_coach.features.plan_builder.stage_training_plan_tool import stage_training_plan
from running_coach.features.workout_creator.stage_workout_changes_tool import stage_workout_changes
from running_coach.shared.session_codes.pace_zones import resolve_zones
from running_coach.shared.session_codes.session_codes import CodeError, build_session
from running_coach.shared.session_codes.strength_templates import phase_key
from running_coach.shared.training_times import default_session_times
from running_coach.tests.fakes import PLAN_PROFILE, SETTINGS, TODAY, envelope

ZONES = resolve_zones(envelope(SETTINGS), PLAN_PROFILE, TODAY)
WRITES = ("tp_create_workout", "tp_update_workout", "tp_delete_workout", "tp_create_note", "tp_delete_note")


def _targets(native: dict) -> list[tuple[int, int]]:
    return [(s["targets"][0]["minValue"], s["targets"][0]["maxValue"])
            for b in native["structure"] for s in b["steps"]]


def _block_names(native: dict) -> list[str]:
    return [b["steps"][0]["name"] for b in native["structure"]]


# ------------------------------------------------------------------------------
# Session codes -> exact sessions
# ------------------------------------------------------------------------------

def test_every_code_type_builds_the_expected_session():
    easy = build_session("E 10", ZONES)
    assert (easy["sport"], easy["title"], easy["distance_km"]) == ("Run", "Easy Run 10 km", 10.0)
    assert _targets(easy["structured_workout"]) == [(75, 82)]
    assert easy["summary"] == "10 km @ 5:48–6:20/km" and "Plan code: E 10" in easy["description"]

    strides = build_session("E 50' +strides", ZONES)
    assert _block_names(strides["structured_workout"]) == ["Easy", "Stride"]

    long_mp = build_session("L 28 +8@M", ZONES)
    steps = [s for b in long_mp["structured_workout"]["structure"] for s in b["steps"]]
    assert [s["length"]["value"] for s in steps] == [20000, 8000] and long_mp["distance_km"] == 28.0
    assert _targets(long_mp["structured_workout"])[1] == tuple(ZONES["goal"]["M"]["pct"])  # Sub-3:15 unbuffered cutoff
    assert ZONES["goal"]["M"]["source"] == "unbuffered Sub-3:15 Marathon"

    # Model-controlled Long Run blocks (no forced cooldown unless written) & marathon long blocks (> 10 km).
    lr_blocks = build_session("L 26 +4x4k@HM r1k", ZONES)
    assert lr_blocks["distance_km"] == 26.0 and lr_blocks["title"] == "Long Run 26 km (4x4km @HM)"
    assert "strides_added" not in lr_blocks
    assert len(lr_blocks["structured_workout"]["structure"]) == 2
    assert lr_blocks["structured_workout"]["structure"][0]["steps"][0]["length"]["value"] == 6000
    assert lr_blocks["structured_workout"]["structure"][1]["length"] == {"value": 4, "unit": "repetition"}

    lr_with_cd = build_session("L 36 +4x7k@M r1k +2@E", ZONES)
    assert lr_with_cd["distance_km"] == 36.0 and lr_with_cd["title"] == "Long Run 36 km (4x7km @M + 2km @E)"
    assert [b["steps"][0]["name"] for b in lr_with_cd["structured_workout"]["structure"]] == ["Long run", "@M", "@E"]
    assert lr_with_cd["structured_workout"]["structure"][0]["steps"][0]["length"]["value"] == 2000
    assert lr_with_cd["structured_workout"]["structure"][2]["steps"][0]["length"]["value"] == 2000

    lr_12k_reps = build_session("L 30 +2x12k@M r1k +2@E", ZONES)
    assert lr_12k_reps["distance_km"] == 30.0
    assert build_session("L 26 +6@M +4@HM", ZONES)["distance_km"] == 26.0
    assert build_session("L 25 +3x3k@HM r2'", ZONES)["distance_km"] == 25.0

    threshold = build_session("T 2x15' r2'", ZONES)
    native = threshold["structured_workout"]
    # Warm-up, strides (shared.strides), main set, cool-down; totals from the builder.
    assert _block_names(native) == ["Warm up", "Stride", "Threshold", "Cool down"]
    assert native["structure"][2]["length"]["value"] == 2 and (97, 101) in _targets(native)
    assert threshold["title"] == "Threshold 2x15'" and threshold["duration_minutes"] == 63
    assert threshold["tss_planned"] and threshold["distance_km"]

    assert build_session("T 20'", ZONES)["title"] == "Tempo 20'"
    assert (106, 111) in _targets(build_session("I 6x1k r2'", ZONES)["structured_workout"])
    speed = build_session("Rp 10x200 r200", ZONES)["structured_workout"]
    assert _block_names(speed) == ["Warm up", "Stride", "Speed", "Cool down"]  # strides even on short reps
    assert speed["structure"][2]["steps"][1]["length"] == {"value": 200, "unit": "meter"}
    hm = build_session("P 4x2k@HM r2'", ZONES)
    assert hm["title"] == "HM Pace 4x2km" and tuple(ZONES["goal"]["HM"]["pct"]) in _targets(hm["structured_workout"])
    assert ZONES["goal"]["HM"]["source"] == "typical for the distance"  # no half-marathon goal: default ratio
    assert build_session("M 3x5k r1k", ZONES)["distance_km"] > 15
    hills = build_session('H 8x60" r90"', ZONES)
    assert hills["title"] == "Hill Reps 8x1'" and (100, 110) in _targets(hills["structured_workout"])

    race = build_session("RACE", ZONES, day=date(2027, 2, 14))
    assert (race["title"], race["distance_km"]) == ("Race: Winter 10K", 10.0)

    tuneup = build_session("RACE 16k @HM Harbor 10-Miler", ZONES, day=date(2027, 9, 19))
    assert (tuneup["title"], tuneup["distance_km"]) == ("Race: Harbor 10-Miler", 16.0)
    assert _block_names(tuneup["structured_workout"]) == ["Race"]
    assert _targets(tuneup["structured_workout"]) == [tuple(ZONES["goal"]["HM"]["pct"])]
    assert "strides_added" not in tuneup

    controlled = build_session("EVENT 10mi @M Riverfront 10 Miles", ZONES, day=date(2027, 9, 26))
    assert (controlled["title"], controlled["distance_km"]) == ("Event: Riverfront 10 Miles (@M)", 16.09)
    assert _block_names(controlled["structured_workout"]) == ["Event"]
    assert _targets(controlled["structured_workout"]) == [tuple(ZONES["goal"]["M"]["pct"])]
    assert "Controlled event effort" in controlled["description"]

    # Sub-marathon RACE at @M or @E automatically becomes a controlled Event so the race predictor never treats it as an all-out race.
    auto_event = build_session("RACE 16k @M Riverfront 10mi", ZONES, day=date(2027, 9, 26))
    assert (auto_event["title"], auto_event["distance_km"]) == ("Event: Riverfront 10mi (@M)", 16.0)

    unnamed_tuneup = build_session("RACE 16k", ZONES, day=date(2027, 9, 19))
    assert (unnamed_tuneup["title"], unnamed_tuneup["distance_km"]) == ("Race 16 km", 16.0)
    assert _targets(unnamed_tuneup["structured_workout"]) == [tuple(ZONES["goal"]["HM"]["pct"])]

    double = build_session("E 6 pm", ZONES)
    assert double["time"] == "18:00"


def test_bike_strength_and_cross_training_codes():
    ride = build_session("B 4x8' @SS r4'", ZONES)
    native = ride["structured_workout"]
    assert ride["sport"] == "Bike" and native["primaryIntensityMetric"] == "percentOfFtp"
    assert native["primaryLengthMetric"] == "duration" and (88, 94) in _targets(native)
    assert ride["duration_minutes"] == 73 and ride["distance_km"] is None
    steady = build_session("B 60' Z2", ZONES)
    assert steady["title"] == "Endurance Ride 60'" and _targets(steady["structured_workout"]) == [(56, 75)]

    build = build_session("S 45' heavy-lower", ZONES, phase="build 2")
    taper = build_session("S 45' heavy-lower", ZONES, phase="taper")
    base = build_session("S 45' heavy-lower", ZONES, phase="base")
    assert build["sport"] == "Strength" and build["structured_workout"] is None
    assert (build["duration_minutes"], build["tss_planned"]) == (45, 36)
    assert "Back squat 4x5" in build["description"] and "Activation" in taper["description"]
    assert len({build["description"], taper["description"], base["description"]}) == 3
    assert build_session("S 25' mobility", ZONES)["tss_planned"] < build_session("S 25' plyo", ZONES)["tss_planned"]

    swim = build_session("X 40' swim", ZONES)
    assert (swim["sport"], swim["duration_minutes"], swim["structured_workout"]) == ("Swim", 40, None)


@pytest.mark.parametrize("code", ["Q 3", "E", "P 4x1k", "S 40' legs day", "B 10k", "L 20 +25@M", "E 10 @Z9",
                                  "B 3x10' Z2", "X 30' karate", "I 0x400", "L 18 +4x4k@HM r1k", "E 12 +4@HM",
                                  "L 20 +4@E", "RACE 2x5k @10K", "RACE 16k +4@HM", "RACE 16k @HM +strides",
                                  "RACE 60' @HM", "EVENT 16k", "EVENT"])
def test_bad_codes_are_rejected_with_a_reason(code):
    with pytest.raises(CodeError) as err:
        build_session(code, ZONES)
    assert str(err.value)


# ------------------------------------------------------------------------------
# Clock paces: a runner-stated pace wins over zone / goal bands (fake threshold 3.509 m/s ≈ 4:45/km)
# ------------------------------------------------------------------------------

def _work_targets(native: dict) -> list[tuple[int, int]]:
    """Targets of the main work (repetition work steps, else active non-stride steps)."""
    out = []
    for block in native["structure"]:
        for s in block["steps"]:
            if s["intensityClass"] == "active" and s["name"] != "Stride":
                out.append((s["targets"][0]["minValue"], s["targets"][0]["maxValue"]))
    return out


def test_clock_pace_sets_the_work_band_centred_on_the_stated_pace():
    zone_only = build_session("I 4x1.2k r2'", ZONES)
    assert set(_work_targets(zone_only["structured_workout"])) == {(106, 111)}  # I zone: ~4:17-4:29

    intervals = build_session("I 4x1.2k @4:10 r2'", ZONES)
    assert set(_work_targets(intervals["structured_workout"])) == {(113, 115)}  # 4:10 = 114%
    assert "4:08–4:12/km" in intervals["summary"] and "@" not in intervals["title"]
    assert intervals["title"] == "Intervals 4x1.2km"
    # Warm-up / cool-down / jog keep their zone defaults.
    assert build_session("I 4x1.2k @4:10/km r2'", ZONES)["structured_workout"] == intervals["structured_workout"]


def test_clock_pace_on_p_needs_no_goal_and_ignores_the_profile_goal():
    race_pace = build_session("P 3x1.6k @4:08 r2'", ZONES)
    assert set(_work_targets(race_pace["structured_workout"])) == {(114, 116)}  # 4:08 = 114.9%
    assert race_pace["title"] == "Race Pace 3x1.6km"
    goal = build_session("P 3x1.6k@5K r2'", ZONES)
    assert set(_work_targets(goal["structured_workout"])) == {tuple(ZONES["goal"]["5K"]["pct"])}


def test_clock_pace_range_on_steady_runs_uses_nearest_rounding():
    long_run = build_session("L 16 @5:31-5:52", ZONES)
    assert _work_targets(long_run["structured_workout"]) == [(81, 86)]
    assert long_run["title"] == "Long Run 16 km" and long_run["distance_km"] == 16.0
    assert build_session("L 16 @5:31–5:52", ZONES)["structured_workout"] == long_run["structured_workout"]
    easy = build_session("E 8 @5:40", ZONES)
    assert _work_targets(easy["structured_workout"]) == [(83, 85)]
    # With segments the clock pace sets the easy remainder; segments take either named or clock paces.
    fast_finish = build_session("L 22 @5:31-5:52 +6@M", ZONES)
    assert _targets(fast_finish["structured_workout"]) == [(81, 86), tuple(ZONES["goal"]["M"]["pct"])]
    clock_finish = build_session("L 18 +6@4:35", ZONES)
    assert _targets(clock_finish["structured_workout"])[-1] == (103, 105)
    assert clock_finish["title"] == "Long Run 18 km (last 6 km @4:35)"
    assert build_session("L 18 +6 @4:35", ZONES)["structured_workout"] == clock_finish["structured_workout"]
    assert build_session("E 8 +strides @5:40", ZONES)["title"] == "Easy Run 8 km + strides"

    # Buffered goal-pace sessions (faster than nominal cutoff) convert to exact whole-% TP targets on M and P codes.
    mp_buffered = build_session("M 3x5k @4:38-4:41 r1k", ZONES)
    assert mp_buffered["title"] == "Marathon Pace 3x5km" and set(_work_targets(mp_buffered["structured_workout"])) == {(101, 103)}
    p_buffered = build_session('P 5x1k @4:08-4:10 r90"', ZONES)
    assert p_buffered["title"] == "Race Pace 5x1km" and set(_work_targets(p_buffered["structured_workout"])) == {(114, 115)}

    # RACE and EVENT accept explicit clock paces (e.g. Trace 77a64e2a03d71299: Bridge 15K @4:35).
    race_clock = build_session("RACE 15k @4:35 Bridge 15k", ZONES)
    assert _work_targets(race_clock["structured_workout"]) == [(103, 105)]
    assert race_clock["title"] == "Race: Bridge 15k" and race_clock["distance_km"] == 15.0
    event_clock = build_session("EVENT 15k @4:35 Bridge 15k", ZONES)
    assert _work_targets(event_clock["structured_workout"]) == [(103, 105)]
    assert event_clock["title"] == "Event: Bridge 15k (@4:35)"


@pytest.mark.parametrize("code", ["L 16 @M", "RACE 5k @4:99", "B 60' @4:10", "E 8 @4:99", "E 10 @Z9"])
def test_clock_pace_misuse_is_rejected_with_a_reason(code):
    with pytest.raises(CodeError) as err:
        build_session(code, ZONES)
    assert str(err.value)


@pytest.mark.parametrize(
    ("code", "baseline"),
    [
        ("E 10k @H1-H2", "E 10k"),
        ("E 8.5k @Z1-Z2", "E 8.5k"),
        ("E 10k @Z1–Z2", "E 10k"),
        ("E 10k @HR1-HR2", "E 10k"),
        ("E 10k @EASY", "E 10k"),
        ("R 6k @Z1", "R 6k"),
        ("L 18k @Z2", "L 18k"),
        ("E 6k +strides @Z2", "E 6k +strides"),
        ("E 10km @<135bpm", "E 10km"),
        ("E 10km @HR<135", "E 10km"),
        ("E 10km @HR<=140bpm", "E 10km"),
        ("E 10km @≤135bpm", "E 10km"),
        ("R 6km @<130bpm", "R 6km"),
        ("L 18km @HR<140", "L 18km"),
        ("E 6k +strides @<135bpm", "E 6k +strides"),
    ],
)
def test_easy_zone_aliases_map_to_default_steady_band(code, baseline):
    assert _work_targets(build_session(code, ZONES)["structured_workout"]) == _work_targets(
        build_session(baseline, ZONES)["structured_workout"]
    )


@pytest.mark.parametrize(
    "code",
    [
        'E 6k @5:48-6:20 +strides 6x20"@R w40"',
        'E 6k @5:48-6:20 +strides 6x20" @Rp w40"',
        'E 6k @5:48-6:20 +strides 6x20" @3:50-4:05 w40"',
    ],
)
def test_stride_addon_accepts_trailing_intensity_tag_and_keeps_reps(code):
    built = build_session(code, ZONES)
    assert "6×" in built["description"] and '20"' in built["description"] and '40" walk' in built["description"]


@pytest.mark.parametrize(
    ("code", "expected_sport"),
    [
        ("L 21km (4km E + 5km @4:35-4:38 + 10km @4:26-4:28 + 2km E)", "Run"),
        ("E 10 (5:45-6:15/km)", "Run"),
        ('E 8 (with 4x20" strides)', "Run"),
        ("B 60' (20' Z2 + 3x8' @SS r4')", "Bike"),
    ],
)
def test_paced_parentheticals_raise_code_error_without_breaking_code_sport(code, expected_sport):
    from running_coach.shared.session_codes.session_codes import code_sport

    assert code_sport(code) == expected_sport
    with pytest.raises(CodeError) as err:
        build_session(code, ZONES)
    assert "`structure`" in str(err.value)


def test_harmless_nested_and_non_run_parentheticals_still_build():
    assert build_session("EASY 10 (HR <135) @E", ZONES)["title"] == "Easy Run 10 km"
    assert build_session('I 2x(4x400 @4:10 w60") r3\'', ZONES)["sport"] == "Run"
    assert build_session("S 45' (3x8 squats)", ZONES)["sport"] == "Strength"
    assert build_session("RACE 15k (goal 1:08:00) City 15K", ZONES, day=date(2027, 5, 23))["sport"] == "Run"


@pytest.mark.parametrize(
    ("code", "expected_sport", "expected_title", "expected_desc_substr"),
    [
        ("TEMPO 2x15' rec 2'", "Run", "Threshold 2x15'", "2' jog"),
        ("EASY 10 (HR <135) @E", "Run", "Easy Run 10 km", "Conversational"),
        ("R 6 @R", "Run", "Recovery Run 6 km", "Very easy"),
        ("L 18 @L", "Run", "Long Run 18 km", "Start easy"),
        ('INTERVALS 5x1k 4:10/km r 90"', "Run", "Intervals 5x1km", "4:08–4:12/km"),
        ("S 30' moderate", "Strength", "Strength: full body", "Trap-bar deadlift 3x4"),
        ("S 25' light activation", "Strength", "Strength: full body", "Activation:"),
        ("S 45' heavy lower body", "Strength", "Strength: heavy lower body", "Goblet squat"),
        ("S 30' core & hips", "Strength", "Strength: core & hips", "Dead bug"),
        ("S 30'", "Strength", "Strength: full body", "Goblet squat"),
        ("B 60 Z2", "Bike", "Endurance Ride 60'", "60' @"),
        ("RIDE 45' Z1", "Bike", "Recovery Ride 45'", "45'"),
        ("SWIM 40", "Swim", "Swim 40'", "Easy swim"),
        ("WALK 30'", "Walk", "Walk 30'", "Easy walk"),
        ('I 6x400 @4:10-4:15 w90"', "Run", "Intervals 6x400m", "1:30 walk"),
        ("I 6x600 @4:10-4:15 r2' walk", "Run", "Intervals 6x600m", "walk the recoveries"),
        ('T 3x2k walk 90"', "Run", "Threshold 3x2km", "1:30 walk"),
    ],
)
def test_natural_code_and_strength_variations_normalize_without_retries(
    code, expected_sport, expected_title, expected_desc_substr
):
    built = build_session(code, ZONES)
    assert built["sport"] == expected_sport
    assert built["title"] == expected_title
    assert expected_desc_substr in built["description"]


@pytest.mark.parametrize(
    ("rec_expr", "expected_unit", "expected_val", "expected_step_name", "expected_summary_substr"),
    [
        ("w30s", "second", 30, "Walk", '30" walk'),
        ("30 sec walk", "second", 30, "Walk", '30" walk'),
        ("60 secs walk", "second", 60, "Walk", "1' walk"),
        ("90 seconds walk", "second", 90, "Walk", "1:30 walk"),
        ("90 walk", "second", 90, "Walk", "1:30 walk"),
        ("2 min walk", "second", 120, "Walk", "2' walk"),
        ("walk 2 mins", "second", 120, "Walk", "2' walk"),
        ("1.5 min walk", "second", 90, "Walk", "1:30 walk"),
        ("w1:30", "second", 90, "Walk", "1:30 walk"),
        ("200m walk", "meter", 200, "Walk", "200 m walk"),
        ("200 meters float", "meter", 200, "Float", "200 m float"),
        ("f400m", "meter", 400, "Float", "400 m float"),
        ("60 sec standing", "second", 60, "Standing", "1' stand"),
        ("standing 45s", "second", 45, "Standing", '45" stand'),
        ("2 minutes rest", "second", 120, "Jog", "2' jog"),
    ],
)
def test_compositional_length_by_recovery_mode_and_word_order_matrix(
    rec_expr, expected_unit, expected_val, expected_step_name, expected_summary_substr
):
    built = build_session(f"I 6x400 @4:10-4:15 {rec_expr}", ZONES)
    rep_steps = built["structured_workout"]["structure"][2]["steps"]
    rest = rep_steps[1]
    assert rest["name"] == expected_step_name and rest["intensityClass"] == "rest"
    assert rest["length"] == {"value": expected_val, "unit": expected_unit}
    assert expected_summary_substr in built["summary"]
    assert built["distance_km"] is not None and built["tss_planned"] is not None


def test_compound_walk_plus_jog_recovery_chain_builds_multi_step_repetition():
    built = build_session("I 6x400 @4:10-4:15 75 sec walk + 15 sec jog", ZONES)
    rep_steps = built["structured_workout"]["structure"][2]["steps"]
    assert [(s["name"], s["length"]["value"]) for s in rep_steps] == [
        ("VO2max", 400),
        ("Walk", 75),
        ("Jog", 15),
    ]
    assert '1:15 walk / 15" jog' in built["summary"]
    assert "walk + jog the recoveries" in built["description"]


def test_unified_run_clauses_across_steady_long_quality_ladders_nested_sets_and_strides():
    # 1. Steady runs + strides (canonical, unprefixed, parameterized, forced_strides) and bare pace range.
    for code in ("E 7 +strides", "E 7k strides", "E 7k + 6 strides", "E 7k + 6x20s strides"):
        built_s = build_session(code, ZONES)
        assert built_s["title"] == "Easy Run 7 km + strides" and built_s["strides_added"] == "added"
        assert _block_names(built_s["structured_workout"]) == ["Easy", "Stride"]
    six_strides = build_session("E 8 + 6x20s strides", ZONES)["structured_workout"]["structure"][1]
    assert six_strides["length"] == {"value": 6, "unit": "repetition"}
    assert six_strides["steps"][0]["length"] == {"value": 20, "unit": "second"}
    assert six_strides["steps"][1]["length"] == {"value": 60, "unit": "second"}
    forced = build_session("E 7", ZONES, forced_strides=6)
    assert forced["title"] == "Easy Run 7 km + strides"
    assert forced["structured_workout"]["structure"][1]["length"] == {"value": 6, "unit": "repetition"}
    dist_strides = build_session('E 8 + 6x100m strides r45"', ZONES)["structured_workout"]["structure"][1]
    assert dist_strides["steps"][0]["length"] == {"value": 100, "unit": "meter"}
    assert dist_strides["steps"][1]["length"] == {"value": 45, "unit": "second"}
    bare_range_easy = build_session("E 8 5:31-5:52", ZONES)
    assert _work_targets(bare_range_easy["structured_workout"]) == [(81, 86)]

    # 2. Steady run-walk intervals (previously dropped 4x and w2' silently!).
    run_walk = build_session("E 4x8' w2'", ZONES)
    assert run_walk["title"] == "Easy Run 4x8'"
    rw_block = run_walk["structured_workout"]["structure"][0]
    assert rw_block["length"] == {"value": 4, "unit": "repetition"}
    assert [(s["name"], s["length"]["value"]) for s in rw_block["steps"]] == [("Easy", 480), ("Walk", 120)]

    # 3. Long run order-free +segments (`r2'` before `@HM`) and +strides.
    lr_order_free = build_session("L 24 + 4x2k r2' @HM", ZONES)
    assert lr_order_free["title"] == "Long Run 24 km (4x2km @HM)" and len(lr_order_free["structured_workout"]["structure"]) == 2
    lr_strides = build_session("L 18 +strides", ZONES)
    assert lr_strides["title"] == "Long Run 18 km + strides" and _block_names(lr_strides["structured_workout"]) == ["Long run", "Stride"]

    # 4. Multi-block quality combos (previously dropped `+ 4x200@Rp` silently!).
    tempo_plus_speed = build_session("T 20' + 4x200@Rp r200", ZONES)
    assert tempo_plus_speed["title"] == "Tempo 20' + 4x200m @Rp"
    assert _block_names(tempo_plus_speed["structured_workout"]) == [
        "Warm up", "Stride", "Threshold", "Jog", "Speed", "Cool down",
    ]
    iv_plus_speed = build_session("I 4x1k@I r2' + 4x200@Rp r200", ZONES)
    assert iv_plus_speed["title"] == "Intervals 4x1km + 4x200m @Rp"
    assert _block_names(iv_plus_speed["structured_workout"]) == ["Warm up", "Stride", "VO2max", "Speed", "Cool down"]

    # 5. Cutdown ladders & nested track sets directly in compact codes.
    ladder = build_session("I 1.2k + 1k + 800m + 400m @5K r2'", ZONES)
    assert ladder["title"] == "Intervals 1.2km-1km-800m-400m"
    active_m = [
        s["length"]["value"]
        for b in ladder["structured_workout"]["structure"]
        for s in b["steps"]
        if s["intensityClass"] == "active" and s["name"] != "Stride"
    ]
    assert active_m == [1200, 1000, 800, 400]

    nested = build_session('I 2x(4x400 @4:10 w60") r3\'', ZONES)
    assert nested["title"] == "Intervals 2x(4x400m)"
    assert '1\' walk' in nested["summary"] and "3' jog" in nested["summary"]

    # 6. Bare clock-pace range + bare explicit-unit recovery, Fartlek, Hills+strides, custom WU/CD.
    bare_iv = build_session('I 5x1k 4:08-4:12 90"', ZONES)
    assert set(_work_targets(bare_iv["structured_workout"])) == {(113, 115)}
    assert bare_iv["structured_workout"]["structure"][2]["steps"][1]["length"] == {"value": 90, "unit": "second"}

    fartlek = build_session("F 8x1' r1'", ZONES)
    assert fartlek["title"] == "Fartlek 8x1'" and _block_names(fartlek["structured_workout"])[2] == "Fartlek"
    hills_strides = build_session('H 8x60" r90" +strides', ZONES)
    assert _block_names(hills_strides["structured_workout"]) == ["Warm up", "Stride", "Hill", "Cool down"]
    custom_wucd = build_session("T 3x2k r2' wu20' cd15'", ZONES)["structured_workout"]["structure"]
    assert custom_wucd[0]["steps"][0]["length"] == {"value": 1200, "unit": "second"}
    assert custom_wucd[-1]["steps"][0]["length"] == {"value": 900, "unit": "second"}


@pytest.mark.parametrize(
    "bad_code",
    [
        'E 7k 6xst20"',
        'E 7k +6xst20"',
        "E 7k s6x20s",
        "I 5x1k 4:10",
        "T 3x2k bogus",
        "B 60' Z2 bogus",
    ],
)
def test_structured_run_and_bike_never_silently_drop_unrecognized_or_ambiguous_tokens(bad_code):
    with pytest.raises(CodeError) as err:
        build_session(bad_code, ZONES)
    assert str(err.value)


def test_clock_pace_without_threshold_is_rejected():
    no_thr = {**ZONES, "thr": {**ZONES["thr"], "run": {}}}
    with pytest.raises(CodeError, match="threshold"):
        build_session("I 4x1.2k @4:10 r2'", no_thr)


def test_pace_band_and_main_target_text():
    from running_coach.shared.workout_builder import main_target_text, pace_band

    assert pace_band("4:10", 3.509) == [113, 115]
    assert pace_band("5:31-5:52", 3.509) == [81, 86]
    thr = ZONES["thr"]["run"]
    assert main_target_text(build_session("I 4x1.2k @4:10 r2'", ZONES)["structured_workout"], thr) == "4:08–4:12/km"
    assert main_target_text(build_session("L 16 @5:31-5:52", ZONES)["structured_workout"], thr) == "5:31–5:52/km"
    assert main_target_text(None, thr) == ""


def test_run_structure_with_pace_and_hr_metric_is_read_as_threshold_pace():
    """Trace regression: the old tool doc listed only HR/FTP metrics, so the coach sent pace + HR and was rejected."""
    from running_coach.shared.workout_builder import PACE, parse_coach_structure

    thr = ZONES["thr"]["run"]
    structure = {"primaryIntensityMetric": "percentOfThresholdHr",
                 "steps": [{"name": "Long run", "intensityClass": "active", "distance_m": 16000, "pace": "5:45-5:55"}]}
    native, error = parse_coach_structure(structure, "Run", thr)
    assert error is None and native["primaryIntensityMetric"] == PACE
    # Explicit % values with an HR metric stay HR (only pure-pace structures are coerced).
    hr = {"primaryIntensityMetric": "percentOfThresholdHr",
          "steps": [{"intensityClass": "active", "duration_seconds": 3600, "intensity_min": 70, "intensity_max": 80}]}
    assert parse_coach_structure(hr, "Run", thr)[0]["primaryIntensityMetric"] == "percentOfThresholdHr"
    # Bikes never take pace.
    assert parse_coach_structure({**structure, "primaryIntensityMetric": "percentOfFtp"}, "Bike", thr)[1]


def test_resolve_zones_uses_target_block_goal_when_multiple_sub_goals_share_distance(runner):
    multi_hm_profile = {
        **PLAN_PROFILE,
        "sub_goals": [
            {"goal": "Sub-21 5K", "race_name": "Winter 5K", "start_date": "2026-11-30", "race_date": "2027-02-07", "planned": True},
            {"goal": "Sub-1:35 Half Marathon", "race_name": "Summer HM", "start_date": "2027-03-29", "race_date": "2027-06-12", "planned": True},
            {"goal": "Sub-1:34 Half Marathon", "race_name": "Autumn HM", "start_date": "2027-08-02", "race_date": "2027-10-31", "planned": False},
        ],
    }
    summer_zones = resolve_zones(envelope(SETTINGS), multi_hm_profile, TODAY, target_date=date(2027, 6, 12))
    autumn_zones = resolve_zones(envelope(SETTINGS), multi_hm_profile, TODAY, target_date=date(2027, 10, 31))
    assert summer_zones["goal"]["HM"]["source"] == "unbuffered Sub-1:35 Half Marathon"
    assert autumn_zones["goal"]["HM"]["source"] == "unbuffered Sub-1:34 Half Marathon"

    ctx = runner.ctx(profile=multi_hm_profile)
    plan_ctx_text = asyncio.run(fetch_plan_context(ctx))
    assert "unbuffered Sub-1:34 Half Marathon" in plan_ctx_text
    assert "race in W13" in plan_ctx_text
    assert "(stepping-stone sub-goal -> North Star Sub-3:15 Marathon on 2028-04-16)" in plan_ctx_text

    ns_ctx_text = asyncio.run(fetch_plan_context(runner.ctx(profile={**PLAN_PROFILE, "sub_goals": []})))
    assert "(North Star destination A-race)" in ns_ctx_text

    single_ctx_text = asyncio.run(fetch_plan_context(
        runner.ctx(profile={"firstname": "Alex", "goal_type": "single", "training_goal": "Sub-21 5K", "timeline": "2027-02-07"})
    ))
    assert "(main goal A-race)" in single_ctx_text


def test_multi_session_days_rest_and_errors_expand_per_week():
    spec, errors = normalize_plan({"start_date": "2026-11-04", "weeks": [{"week": 1, "phase": "build", "days": {
        "monday": ["E 10"],                              # before the start date: skipped
        "Wed": ["B 45' Z2", "S 40' heavy-lower"],
        "Thu": "E 10 am, E 6 pm",
        "Fri": "REST",
        "Sat": ["REST", "E 5"],                          # REST shares a day: error
        "Sun": ["L 22", "Zz 3"],                         # bad code: error
    }}]})
    assert errors == [{"week": 1, "day": "Sat", "code": "REST, E 5", "why": "REST cannot share a day with sessions"}]
    week = expand_week(spec["weeks"][0], date(2026, 11, 2), ZONES, date(2026, 11, 4))
    assert [(s["day"], s["sport"]) for s in week["sessions"]] == [
        ("Wed", "Bike"), ("Wed", "Strength"), ("Thu", "Run"), ("Thu", "Run"), ("Sun", "Run")]
    assert week["sessions"][3]["write_date"] == "2026-11-05T18:00:00"
    assert week["rest"] == ["2026-11-06"] and week["skipped"] == 1 and week["days"][0] == "2026-11-04"
    (bad,) = week["errors"]
    assert (bad["day"], bad["code"]) == ("Sun", "Zz 3") and "unknown session type" in bad["why"]


def test_strength_sessions_list_their_exercises_and_mid_places_an_afternoon_session():
    build = build_session("S 45' heavy-lower mid", ZONES, phase="build")
    assert build["exercises"] == ["Back squat 4x5", "Deadlift 3x5", "Bulgarian split squat 3x6/leg",
                                  "Single-leg calf raise 3x10"]
    assert build["load"].startswith("RPE 8") and build["time"] == "13:00"
    assert build_session("S 20' core-hips", ZONES, phase="taper")["exercises"][0].startswith("Activation")


@pytest.mark.parametrize("profile, times", [
    ({"run_time_of_day": "morning", "strength_time_of_day": "evening"}, {"Run": "07:00", "Strength": "18:00"}),
    ({"run_time_of_day": "Evening", "strength_time_of_day": "morning"}, {"Run": "18:00", "Strength": "07:00"}),
    ({"run_time_of_day": "afternoon", "strength_time_of_day": "afternoon"}, {"Run": "13:00", "Strength": "14:30"}),
    ({"run_time_of_day": "morning"}, {}),                                    # both needed
    ({}, {}),
])
def test_default_session_times_follow_the_runners_training_times(profile, times):
    assert default_session_times(profile) == times


def test_double_days_are_timed_in_the_runners_order_and_explicit_tags_win():
    spec, errors = normalize_plan({"start_date": "2026-11-02", "weeks": [{"week": 1, "phase": "build", "days": {
        "Tue": ["I 6x1k r2'", "S 40' heavy-lower"],    # double day: run morning, strength evening
        "Wed": "S 30' core-hips",                       # strength only: untimed
        "Thu": ["T 2x15' r2'", "S 30' core-hips am"],   # explicit am wins for strength
        "Sat": ["B 45' Z2", "S 30' mobility"],           # no run: untimed
    }}]})
    assert not errors
    times = default_session_times({"run_time_of_day": "morning", "strength_time_of_day": "evening"})
    week = expand_week(spec["weeks"][0], date(2026, 11, 2), ZONES, date(2026, 11, 2), times)
    write = {(s["day"], s["sport"]): s["write_date"] for s in week["sessions"]}
    assert write[("Tue", "Run")] == "2026-11-03T07:00:00" and write[("Tue", "Strength")] == "2026-11-03T18:00:00"
    assert write[("Wed", "Strength")] == "2026-11-04"
    assert write[("Thu", "Run")] == "2026-11-05T07:00:00" and write[("Thu", "Strength")] == "2026-11-05T07:00:00"
    assert write[("Sat", "Bike")] == "2026-11-07" and write[("Sat", "Strength")] == "2026-11-07"
    # Without training times nothing is timed (today's behaviour).
    untimed = expand_week(spec["weeks"][0], date(2026, 11, 2), ZONES, date(2026, 11, 2))
    assert untimed["sessions"][0]["write_date"] == "2026-11-03"


# ------------------------------------------------------------------------------
# Plan diff: per day and per sport
# ------------------------------------------------------------------------------

def _w(wid, day, sport, title, km=None, hours=None, time="00:00:00", **extra):
    return {"id": wid, "date": day, "start_time": f"{day}T{time}", "sport": sport, "title": title,
            "type": "planned", "distance_planned_km": km, "duration_planned": hours, **extra}


def _diff(days: dict, workouts: list[dict], mode: str = "new") -> dict:
    spec, errors = normalize_plan({"start_date": "2026-11-02", "weeks": [{"week": 1, "phase": "build", "days": days}]})
    assert not errors
    week = expand_week(spec["weeks"][0], date(2026, 11, 2), ZONES, date(2026, 11, 2))
    return {(c["date"][5:], c["sport"], c["action"], c["title"], c["workout_id"]) for c in diff_week(week, workouts, mode)}


def test_diff_keeps_updates_creates_and_deletes_per_day_and_sport():
    easy = build_session("E 10", ZONES)
    workouts = [
        _w("same", "2026-11-02", "Run", "Easy Run 10 km", easy["distance_km"], easy["duration_minutes"] / 60),
        _w("old-tue", "2026-11-03", "Run", "Threshold 2 x 15'", 12.5, 1.05),
        _w("str-tue", "2026-11-03", "Strength", "Core"),
        _w("bike-wed", "2026-11-04", "Bike", "Z2 Spin", None, 1.0),
        _w("done-thu", "2026-11-05", "Run", "Easy", 8, 0.8, type="completed", distance_actual_km=8),
        _w("swim-thu", "2026-11-05", "Swim", "Swim"),
        _w("run-fri", "2026-11-06", "running", "Easy Run", 8, 0.7),
        _w("str-fri", "2026-11-06", "Strength", "Gym"),
        _w("swim-fri", "2026-11-06", "Swim", "Pool"),
        _w("swim-sat", "2026-11-07", "Swim", "Pool"),
    ]
    days = {"Mon": "E 10", "Tue": "I 6x1k r2'", "Wed": "E 8", "Thu": "REST", "Fri": "REST", "Sat": "X 40' swim"}
    new = _diff(days, workouts, "new")
    assert ("11-02", "Run", "keep", "Easy Run 10 km", "same") in new
    assert ("11-03", "Run", "update", "Intervals 6x1km", "old-tue") in new
    assert ("11-04", "Run", "create", "Easy Run 8 km", None) in new
    assert ("11-07", "Swim", "update", "Swim 40'", "swim-sat") in new           # an X code manages that sport that day
    deleted = {c[4] for c in new if c[2] == "delete"}
    # New mode: only REST removes, and only Run / Strength / Bike; completed workouts, Swim and the
    # Tuesday strength / Wednesday bike (not in the spec for that day) stay.
    assert deleted == {"run-fri", "str-fri"}

    overhaul = _diff(days, workouts, "overhaul")
    deleted = {c[4] for c in overhaul if c[2] == "delete"}
    assert deleted == {"run-fri", "str-fri", "str-tue", "bike-wed"}             # never completed or Swim workouts
    assert "done-thu" not in deleted and "swim-thu" not in deleted and "swim-fri" not in deleted


def test_two_sessions_of_one_sport_match_by_time_of_day_then_title():
    workouts = [_w("am", "2026-11-03", "Run", "Morning run", 10, 1.0, time="07:00:00"),
                _w("pm", "2026-11-03", "Run", "Shakeout", 5, 0.5, time="18:30:00")]
    by_time = _diff({"Tue": ["E 6 pm", "E 12 am"]}, workouts)
    assert {(c[3], c[4]) for c in by_time} == {("Easy Run 6 km", "pm"), ("Easy Run 12 km", "am")}

    recovery = build_session("R 6", ZONES)
    untimed = [_w("x", "2026-11-03", "Run", "Something", 9, 1.0),
               _w("rec", "2026-11-03", "Run", "Recovery Run 6 km", recovery["distance_km"],
                  recovery["duration_minutes"] / 60)]
    by_title = _diff({"Tue": ["E 10", "R 6"]}, untimed)
    assert {(c[2], c[3], c[4]) for c in by_title} == {("update", "Easy Run 10 km", "x"),
                                                     ("keep", "Recovery Run 6 km", "rec")}


# ------------------------------------------------------------------------------
# stage_training_plan
# ------------------------------------------------------------------------------

def _week(n: int, phase: str) -> dict:
    return {"week": n, "phase": phase, "focus": f"{phase} focus", "days": {
        "Mon": ["B 45' Z2", "S 40' heavy-lower"], "Tue": "I 6x1k r2'", "Wed": "E 10",
        "Thu": ["T 2x15' r2'", "S 30' core-hips"], "Fri": "REST", "Sat": "E 8 +strides", "Sun": "L 24 +6@M"}}


def _plan(weeks: int, mode: str = "new") -> dict:
    phases = ["base"] * (weeks // 3) + ["build"] * (weeks // 3)
    phases += ["peak"] * (weeks - len(phases) - min(2, weeks)) + ["taper"] * min(2, weeks)
    return {"start_date": "2026-11-02", "mode": mode, "weeks": [_week(i + 1, phases[i]) for i in range(weeks)]}


def _stage(ctx, plan, message="", base_staged_id="") -> dict:
    return json.loads(asyncio.run(stage_training_plan(ctx, plan, message=message, base_staged_id=base_staged_id)))


def _writes(runner) -> list[tuple[str, dict]]:
    return [(n, kw) for n, kw in runner.tp_calls if n in WRITES]


def test_a_24_week_plan_is_staged_compactly_with_one_line_per_week(runner):
    ctx = runner.ctx()
    message = "Base first, then MP work; heavy strength after the hard runs, bike as recovery."
    result = _stage(ctx, _plan(24), message)
    staged = ctx.state["staged_training_plan"]

    assert _writes(runner) == []
    assert len(json.dumps(staged)) < 100_000                                   # spec + zones, no native builders
    assert "structured_workout" not in json.dumps(staged)
    assert "weeks" not in result and result["total_weeks"] == 24
    totals = staged["totals"]
    assert (totals["weeks"], totals["sessions"]) == (24, 24 * 8)            # 8 sessions a week
    assert ctx.actions.skip_summarization is True
    assert totals["events"] == 1
    assert staged["events"][0]["name"] == "Winter 10K" and staged["events"][0]["priority"] == "A"
    assert ctx.reply_text() == (
        f"{message}\n\n- **24-week plan staged:** {totals['sessions']} sessions · 1 race event ({totals['create']} new · "
        f"{totals['update']} updated · {totals['delete']} removed). Review the weeks below and press "
        "**Apply to TrainingPeaks**.")
    w1 = staged["weeks"][0]
    assert (w1["start"], w1["phase"], w1["strength_sessions"], w1["bike_minutes"]) == ("2026-11-02", "base", 2, 45)
    assert [r["date"] for r in w1["rows"]] == sorted(r["date"] for r in w1["rows"])
    actions = {(r["date"], r["sport"], r["action"]) for r in w1["rows"]}
    # The fake calendar: Tue threshold -> update, Fri easy run on a REST day -> delete, Mon run kept (new mode).
    assert ("2026-11-03", "Run", "update") in actions and ("2026-11-06", "Run", "delete") in actions
    assert not any(r["date"] == "2026-11-02" and r["sport"] == "Run" for r in w1["rows"])
    assert staged["version"] == 1 and staged["title"] == "Sub-43 10K · 24 weeks"
    # The runner's training times (run morning, strength evening) time the Thu run + strength double; the card
    # lists the strength exercises.
    assert staged["spec"]["times"] == {"Run": "07:00", "Strength": "18:00"}
    thu = {r["sport"]: r for r in w1["rows"] if r["date"] == "2026-11-05"}
    assert (thu["Run"]["time"], thu["Strength"]["time"]) == ("07:00", "18:00")
    assert thu["Strength"]["exercises"][0] == "Dead bug 3x10/side" and thu["Strength"]["load"]


def test_compact_week_string_dsl_parses_identically_and_flags_bad_codes(runner):
    ctx = runner.ctx()
    res = _stage(ctx, {
        "start_date": "2026-11-02",
        "mode": "new",
        "weeks": [
            "W1 | base | Aerobic base; 2x strength | Mon: B 45' Z2; S 40' heavy-lower | Tue: I 6x1k r2' | Thu: T 2x15' r2'; S 30' core-hips | Fri: REST | Sun: L 24 +6@M",
            "W2 | build | 3:1 cutback: adaptation | Tu: T 3x10' r2' | Weds: E 8 | Th: E 10 +strides | Sun: L 26",
            "W3 | taper | Race week: Winter 10K | Tue: P 2x1k@10K r2' | Wed: E 6 | Thu: E 5 +strides | Sat: R 4 | Sun: RACE",
        ],
    })
    assert res["total_weeks"] == 3
    w1, w2, w3 = ctx.state["staged_training_plan"]["weeks"]
    assert (w1["phase"], w1["focus"], w1["strength_sessions"], w1["bike_minutes"]) == (
        "base", "Aerobic base; 2x strength", 2, 45
    )
    assert (w2["phase"], w2["focus"], w2["sessions"]) == ("build", "3:1 cutback: adaptation", 4)
    assert (w3["phase"], w3["focus"], w3["sessions"]) == ("taper", "Race week: Winter 10K", 5)

    bad_ctx = runner.ctx()
    bad = _stage(bad_ctx, {"start_date": "2026-11-02", "weeks": ["W1 | base | Focus | Funday: E 8"]})
    assert bad["staged"] == 0 and bad["errors"][0]["day"] == "Funday"

    bad_no_focus = _stage(runner.ctx(), {"start_date": "2026-11-02", "weeks": ["W1 | base | Funday: E 8"]})
    assert bad_no_focus["staged"] == 0 and bad_no_focus["errors"][0]["day"] == "Funday"


def test_base_staged_id_replaces_only_the_given_weeks(runner):
    ctx = runner.ctx()
    first = _stage(ctx, _plan(6))
    before = ctx.state["staged_training_plan"]
    easier = "W5 | recovery | Down week | Tue: E 8 | Thu: E 8 | Sun: L 16"
    second = _stage(ctx, {"weeks": [easier]}, "Week 5 becomes a down week.", base_staged_id=first["staged_id"])
    after = ctx.state["staged_training_plan"]
    assert second["staged_id"] != first["staged_id"] and after["staged_id"] == second["staged_id"]
    assert [w["rows"] for w in after["weeks"] if w["week"] != 5] == [w["rows"] for w in before["weeks"] if w["week"] != 5]
    week5 = next(w for w in after["weeks"] if w["week"] == 5)
    assert week5["phase"] == "recovery" and week5["sessions"] == 3
    stale = _stage(ctx, {"weeks": [easier]}, base_staged_id=first["staged_id"])
    assert stale["staged"] == 0 and "not the current staged plan" in stale["message"]
    via_alias = _stage(ctx, {"weeks": ["W4 | recovery | Cutback | Tue: E 7 | Sun: L 14"]}, base_staged_id="current")
    assert via_alias["total_weeks"] == 6 and ctx.state["staged_training_plan"]["weeks"][3]["phase"] == "recovery"


def test_bad_codes_stage_nothing_and_the_second_failure_stops_the_retries(runner):
    ctx = runner.ctx()
    bad = {"start_date": "2026-11-02", "weeks": [{"week": 1, "days": {"Tue": "I 6x1k r2'", "Wed": "Q 9"}}]}
    first = _stage(ctx, bad)
    assert first["staged"] == 0 and first["errors"][0]["code"] == "Q 9" and "give_up" not in first
    assert "staged_training_plan" not in ctx.state and ctx.actions.skip_summarization is None
    second = _stage(ctx, bad)
    assert second["give_up"] is True and ctx.actions.skip_summarization is True
    assert ctx.reply_text().startswith("⚠️ **Nothing was staged:**")


def test_fetch_plan_context_is_compact_and_feeds_the_plan_window(runner):
    ctx = runner.ctx()
    ctx.session.id = "session-1"  # TrainingPeaks reads are cached per session (tp_calls)
    text = asyncio.run(fetch_plan_context(ctx, "2026-11-02", "2027-04-18", "overhaul"))
    assert "PLAN CONTEXT (overhaul): 2026-11-02 → 2027-04-18 · 24 weeks" in text
    assert "T 4:42–4:54/km" in text and "@M 4:34–4:39/km (unbuffered Sub-3:15 Marathon)" in text
    assert "Bike (FTP 260 W)" in text and "strength" in text and "Long runs, last 6 weeks" in text
    assert "Running km/week, last 12 weeks (oldest first):" in text and "peak " in text and "streak >= 50 km" in text
    assert "Volume reference" not in text and "block target" not in text
    assert "Training times:" not in text and "Cross-training / strength" not in text
    assert "W1 2026-11-02: Mon Run 'Easy Aerobic Run' 10 km · " in text      # overhaul lists sessions (no ids)
    assert "[w1" not in text and "[workout_id]" not in text
    assert "W5–W24 (2026-11-30 → 2027-04-12): nothing planned" in text        # consecutive empty full weeks collapsed
    assert len(text) < 8000                                                   # ~1-2k tokens for 24 weeks
    assert "alex_runner" in runner.volume_history_cache
    cached = ctx.state["plan_context_cache"]
    assert (cached["start_date"], cached["end_date"], cached["mode"]) == ("2026-11-02", "2027-04-18", "overhaul")
    assert isinstance(cached["zones"], dict)
    # Staging in the same turn reuses the cached zones and the session TP cache (zero extra TP MCP calls),
    # and keeps plan_context_cache active for iterative Turn 3+ revisions until workouts are applied!
    runner.tp_calls.clear()
    result = _stage(ctx, {"weeks": [_week(1, "base")]})
    assert runner.tp_calls == []
    assert result["total_weeks"] == 1 and ctx.state["staged_training_plan"]["mode"] == "overhaul"
    assert ctx.state["staged_training_plan"]["end_date"] == "2026-11-08"
    assert ctx.state["plan_context_cache"]["start_date"] == "2026-11-02"
    by_title = {r["title"]: r["category"] for r in ctx.state["staged_training_plan"]["weeks"][0]["rows"]}
    assert by_title["Intervals 6x1km"] == "quality" and by_title["Easy Run 10 km"] == "easy"
    assert by_title["Endurance Ride 45'"] == "bike" and by_title["Long Run 24 km (last 6 km @M)"] == "quality"
    # Applying the week writes to TrainingPeaks and clears plan_context_cache.
    _apply(ctx, result["staged_id"], 1)
    assert ctx.state["plan_context_cache"] is None
    # Subsequent fetch_plan_context reuses the 28-day Firestore volume_history cache (only 1 tp_get_workouts for the window).
    runner.tp_calls.clear()
    new_text = asyncio.run(fetch_plan_context(runner.ctx(), "2026-11-02", "2026-11-29"))
    assert "[w" not in new_text.split("CALENDAR IN WINDOW")[1]               # no ids in new mode
    assert [kw["start_date"][:10] for n, kw in runner.tp_calls if n == "tp_get_workouts"] == ["2026-11-02"]


def test_sunday_aug_1_new_plan_snaps_to_monday_aug_2_and_midweek_partial_weeks_clip_cleanly(runner):
    # 2027-08-01 is Sunday, 2027-10-31 is Sunday: new plan snaps start to Monday 2027-08-02 (13 full weeks, never 26 Jul).
    ctx = runner.ctx()
    text = asyncio.run(fetch_plan_context(ctx, "2027-08-01", "2027-10-31", "new"))
    assert "PLAN CONTEXT (new): 2027-08-02 → 2027-10-31 · 13 weeks (W1 = week of 2027-08-02)" in text
    assert "W1–W13 (2027-08-02 → 2027-10-25): nothing planned" in text
    assert "2027-07-26" not in text
    staged_res = _stage(ctx, {"start_date": "2027-08-01", "mode": "new", "weeks": [
        {"week": 1, "phase": "base", "days": {"Tue": "E 8", "Thu": "T 2x15' r2'", "Sun": "L 18"}},
    ]})
    assert staged_res["total_weeks"] == 1
    w1 = ctx.state["staged_training_plan"]["weeks"][0]
    assert w1["start"] == "2027-08-02"
    assert [r["date"] for r in w1["rows"]] == ["2027-08-03", "2027-08-05", "2027-08-08"]

    # Mid-week start (Wed 2026-11-04) + mid-week end (Fri 2026-11-13): partial W1 labelled, Sat/Sun of W2 clipped.
    mid_ctx = runner.ctx()
    mid_text = asyncio.run(fetch_plan_context(mid_ctx, "2026-11-04", "2026-11-13", "new"))
    assert "W1 partial: Wed 2026-11-04 → Sun 2026-11-08" in mid_text
    assert "W1 2026-11-04 (partial, Wed–Sun):" in mid_text
    _stage(mid_ctx, {"weeks": [
        {"week": 1, "phase": "base", "days": {"Mon": "E 8", "Wed": "E 8", "Sun": "L 16"}},
        {"week": 2, "phase": "base", "days": {"Tue": "E 8", "Fri": "RACE", "Sun": "E 6"}},
    ]})
    staged_mid = mid_ctx.state["staged_training_plan"]
    assert staged_mid["start_date"] == "2026-11-04" and staged_mid["end_date"] == "2026-11-13"
    assert [r["date"] for r in staged_mid["weeks"][0]["rows"] if r["action"] != "delete"] == ["2026-11-04", "2026-11-08"]
    assert [r["date"] for r in staged_mid["weeks"][1]["rows"] if r["action"] != "delete"] == ["2026-11-10", "2026-11-13"]
    assert "W2 partial: Mon 2026-11-09 → Fri 2026-11-13; days after 2026-11-13 are skipped" in mid_text


def test_custom_bridge_block_context_preceding_volume_staging_and_guards(runner):
    multi_hm_profile = {
        **PLAN_PROFILE,
        "sub_goals": [
            {"goal": "Sub-21 5K", "race_name": "Winter 5K", "start_date": "2026-11-30", "race_date": "2027-02-07", "planned": True},
            {"goal": "Sub-1:35 Half Marathon", "race_name": "Summer HM", "start_date": "2027-03-29", "race_date": "2027-06-12", "planned": True},
            {"goal": "Sub-1:34 Half Marathon", "race_name": "Autumn HM", "start_date": "2027-08-02", "race_date": "2027-10-31", "planned": False},
        ],
    }
    # Planned workouts in the 4 weeks preceding 2027-06-14 (2027-05-17..2027-06-13).
    runner.workouts.extend([
        {"id": "p-may1", "date": "2027-05-20", "sport": "Run", "type": "planned", "title": "Easy", "distance_planned_km": 12.0},
        {"id": "p-may2", "date": "2027-05-23", "sport": "Run", "type": "planned", "title": "Long", "distance_planned_km": 20.0},
        {"id": "p-jun1", "date": "2027-06-12", "sport": "Run", "type": "planned", "title": "Race: Summer HM", "distance_planned_km": 21.1},
    ])
    ctx = runner.ctx(profile=multi_hm_profile)
    ctx.session.id = "session-1"  # TrainingPeaks reads are cached per session (tp_calls)
    # Sun 2027-06-13 snaps to Mon 2027-06-14; Tue 2027-07-20 makes W6 partial (Mon-Tue).
    text = asyncio.run(fetch_plan_context(ctx, "2027-06-13", "2027-07-20", "new"))
    assert "PLAN CONTEXT (new): 2027-06-14 → 2027-07-20 · 6 weeks" in text
    assert "W6 partial: Mon 2027-07-19 → Tue 2027-07-20; days after 2027-07-20 are skipped" in text
    assert "Target block: Custom block (no goal race in window; no race taper)." in text
    assert "race in W20" not in text
    assert "Preceding goal race: Sub-1:35 Half Marathon (Summer HM) on 2027-06-12 (2d before start" in text
    assert "Next goal block: Sub-1:34 Half Marathon (Autumn HM) — starts 2027-08-02, race 2027-10-31" in text
    assert "EVENTS IN WINDOW: none (no goal race in window; leave plan['events'] empty" in text
    assert (
        "PRECEDING PLANNED WEEKS (before W1): "
        "2027-05-17: 32 km (LR 20) · 2027-05-24: none · 2027-05-31: none · 2027-06-07: 21 km (LR 21)"
    ) in text
    # Single chunked tp_get_workouts call covers 2027-05-17..2027-07-20 (65 days <= 89-day limit).
    wk_ranges = [(kw["start_date"][:10], kw["end_date"][:10]) for n, kw in runner.tp_calls if n == "tp_get_workouts"]
    assert ("2027-05-17", "2027-07-20") in wk_ranges

    # Same-turn staging of a 6-week partial-final-week plan reuses cached workouts, events, and zones (0 TP calls).
    runner.tp_calls.clear()
    six_weeks = [
        "W1 | post-race recovery | Easy bounce-back | Wed: R 5 | Thu: S 30' core-hips | Sat: E 8",
        "W2 | base | Rebuild | Tue: E 8 | Sun: L 14",
        "W3 | base | Aerobic | Tue: E 10 | Sun: L 16",
        "W4 | build | Light quality | Tue: T 2x10' r2' | Sun: L 18",
        "W5 | build | Steady | Tue: E 10 | Sun: L 18",
        "W6 | bridge | Pre-holiday | Mon: E 8 | Tue: E 6 | Thu: E 10",
    ]
    staged_res = _stage(ctx, {"weeks": six_weeks}, "Post-HM recovery into a short aerobic bridge.")
    assert runner.tp_calls == []
    assert staged_res["total_weeks"] == 6 and staged_res["events"] == 0
    staged = ctx.state["staged_training_plan"]
    assert staged["title"] == "Training block · 6 weeks"
    assert (staged["start_date"], staged["end_date"]) == ("2027-06-14", "2027-07-20")
    # Thu 2027-07-22 is clipped because end_date is Tue 2027-07-20.
    assert [r["date"] for r in staged["weeks"][5]["rows"]] == ["2027-07-19", "2027-07-20"]

    # Explicit title is kept; W1 "post-race recovery" resolves to recovery strength (not taper activation).
    assert phase_key("post-race recovery") == "recovery"
    assert phase_key("post-race") == "recovery"
    assert phase_key("race week") == "taper"
    assert phase_key("taper") == "taper"
    assert phase_key("bridge") == "base"

    # Revision shortening end_date drops W6 and preserves/updates title.
    shortened = _stage(
        ctx,
        {"title": "Post-HM Bridge · 5 weeks", "end_date": "2027-07-18", "weeks": []},
        "Trimmed to finish Sunday before holiday.",
        base_staged_id=staged_res["staged_id"],
    )
    assert shortened["total_weeks"] == 5
    assert ctx.state["staged_training_plan"]["title"] == "Post-HM Bridge · 5 weeks"
    assert ctx.state["staged_training_plan"]["end_date"] == "2027-07-18"

    # Emitting an extra week past end_date is rejected instead of spilling into the holiday.
    overshoot_ctx = runner.ctx(profile=multi_hm_profile)
    overshoot = _stage(overshoot_ctx, {
        "start_date": "2027-06-14",
        "end_date": "2027-07-20",
        "weeks": [*six_weeks, "W7 | base | Spillover | Tue: E 8"],
    })
    assert overshoot["staged"] == 0
    assert any(e["week"] == 7 and "after end_date 2027-07-20" in e["why"] for e in overshoot["errors"])

    # Switching start_date mid-chat does not leak the cached context's end_date.
    spec, errs = normalize_plan(
        {"start_date": "2027-06-14", "weeks": ["W1 | base | Easy | Tue: E 8"]},
        defaults={"start_date": "2027-08-02", "end_date": "2027-10-31", "mode": "new"},
    )
    assert errs == [] and "end_date" not in spec
    # Explicit invalid / inverted end_date reports a clear error.
    _, inv_errs = normalize_plan({"start_date": "2027-06-14", "end_date": "2027-06-10", "weeks": []})
    assert any("on or after start_date" in e["why"] for e in inv_errs)
    _, bad_errs = normalize_plan({"start_date": "2027-06-14", "end_date": "2027-02-30", "weeks": []})
    assert any("valid YYYY-MM-DD" in e["why"] for e in bad_errs)

    # fetch_plan_context rejects inverted or malformed explicit dates without touching plan_context_cache.
    err_ctx = runner.ctx(profile=multi_hm_profile)
    assert asyncio.run(fetch_plan_context(err_ctx, "2027-07-20", "2027-06-14")).startswith("Error:")
    assert asyncio.run(fetch_plan_context(err_ctx, "2027-02-30", "2027-03-10")).startswith("Error:")
    assert "plan_context_cache" not in err_ctx.state

    # Custom window sitting inside an upcoming goal block notes the enclosing block without fabricating a race.
    inside_text = asyncio.run(fetch_plan_context(runner.ctx(profile=multi_hm_profile), "2027-08-09", "2027-09-05"))
    assert "Target block: Custom window (no goal race in window; no race taper) — inside Sub-1:34 Half Marathon (Autumn HM) block" in inside_text


# ------------------------------------------------------------------------------
# apply_training_plan: one week per call
# ------------------------------------------------------------------------------

def _apply(ctx, staged_id, week) -> dict:
    ctx.actions.skip_summarization, ctx.ui_widgets = None, []
    return json.loads(asyncio.run(apply_training_plan(ctx, staged_id, week)))


def test_apply_writes_one_week_backs_off_on_429_and_is_idempotent(runner, monkeypatch):
    delays: list[float] = []

    async def no_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(apply_module, "_sleep", no_sleep)
    ctx = runner.ctx()
    staged_id = _stage(ctx, _plan(3, mode="overhaul"))["staged_id"]
    runner.tp_calls.clear()
    runner.write_429s = 2
    week2_ids = {w["id"] for w in runner.workouts if "2026-11-09" <= w["date"] <= "2026-11-15"}

    week2 = _apply(ctx, staged_id, 2)
    writes = _writes(runner)
    # Only week 2 is written: creates / updates dated in that week, deletes of that week's workouts.
    assert writes and all("2026-11-09" <= kw["date"][:10] <= "2026-11-15" for n, kw in writes if "date" in kw)
    assert {kw["workout_id"] for n, kw in writes if n == "tp_delete_workout"} <= week2_ids
    assert not any(n in ("tp_create_note", "tp_delete_note") for n, _ in writes)  # notes never touched
    assert len(delays) == 2 and delays[0] == 2                                    # two 429s, both retried
    assert week2["success"] is True and week2["failed"] == 0
    applied = ctx.state["applied_training_plan"]
    assert applied["weeks_done"] == [2] and applied["done"] is False and applied["failed_weeks"] == []
    assert applied["created"] + applied["updated"] + applied["deleted"] == len(writes) - 2
    assert ctx.reply_text() is None and ctx.actions.skip_summarization is True     # intermediate week: no bubble

    calls = len(runner.tp_calls)
    again = _apply(ctx, staged_id, 2)
    assert again["skipped"] == "already applied" and len(runner.tp_calls) == calls  # no-op
    assert ctx.reply_text() is None and ctx.actions.skip_summarization is True

    _apply(ctx, staged_id, 1)
    assert ctx.reply_text() is None
    _apply(ctx, staged_id, 3)
    applied = ctx.state["applied_training_plan"]
    assert applied["weeks_done"] == [1, 2, 3] and applied["done"] is True
    sessions = sum(w["sessions"] for w in ctx.state["staged_training_plan"]["weeks"])
    assert ctx.reply_text() == (
        f"✅ **TrainingPeaks updated:** 3 weeks · {sessions} sessions ({applied['created']} created, "
        f"{applied['updated']} updated, {applied['deleted']} removed).")

    assert _apply(ctx, "00000000-0000-0000-0000-000000000000", 1) == {"success": False, "reason": "replaced"}


def test_a_rate_limited_write_backs_off_2_4_8_seconds_then_gives_up(runner):
    from running_coach.shared.workout_upsert import write_with_backoff

    delays: list[float] = []

    async def no_sleep(seconds):
        delays.append(seconds)

    change = {"kind": "workout", "action": "create", "date": "2026-11-10", "sport": "Run", "title": "Easy Run 8 km",
              "workout_id": None, "distance_km": 8.0}
    runner.write_429s = 3
    ok = asyncio.run(write_with_backoff(runner.ctx(), change, asyncio.Semaphore(3), sleep=no_sleep))
    assert ok["ok"] is True and delays == [2, 4, 8]
    delays.clear()
    runner.write_429s = 4
    failed = asyncio.run(write_with_backoff(runner.ctx(), change, asyncio.Semaphore(3), sleep=no_sleep))
    assert failed["ok"] is False and "429" in failed["error"] and delays == [2, 4, 8]


def test_a_week_that_keeps_failing_goes_to_failed_weeks_for_resume(runner, monkeypatch):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(apply_module, "_sleep", no_sleep)
    ctx = runner.ctx()
    staged_id = _stage(ctx, _plan(2))["staged_id"]
    runner.failing_tools = {"tp_create_workout"}
    result = _apply(ctx, staged_id, 1)
    applied = ctx.state["applied_training_plan"]
    assert result["success"] is False and applied["failed_weeks"] == [1] and applied["weeks_done"] == []
    assert "Week 1 was not fully saved" in ctx.reply_text()
    runner.failing_tools = set()
    _apply(ctx, staged_id, 1)                                                     # Resume
    assert ctx.state["applied_training_plan"]["weeks_done"] == [1]
    assert ctx.state["applied_training_plan"]["failed_weeks"] == []


# ------------------------------------------------------------------------------
# Unified cap-free staging: 1 to 100+ workouts stage directly without throttling
# ------------------------------------------------------------------------------

def test_stage_workout_changes_scales_from_small_edits_to_100_workouts_without_redirect_or_throttling(runner):
    from datetime import date, timedelta
    # 11 dict changes stage directly (no arbitrary MAX_WORKOUT_CHANGES cliff or plan-builder redirect).
    eleven = [{"date_str": f"2026-11-{(2 + i):02d}", "title": f"Run {i}", "create": True,
               "structure": {"steps": [{"name": "Easy", "distance_m": 5000, "pace": "6:00-6:20"}]}}
              for i in range(11)]
    ctx = runner.ctx()
    result = json.loads(asyncio.run(stage_workout_changes(ctx, eleven, message="Staged all 11 runs.")))
    assert result.get("use_plan_builder") is not True and result["staged"] == 11
    assert len(ctx.state["staged_workout_changes"]["changes"]) == 11

    # 100 workouts across 20 weeks via compact week lines: 0 tp_get_workout calls, chunked tp_get_workouts,
    # and bounded <= 13-line LLM preview echo while UI state holds all 100 resolved workouts.
    runner.tp_calls.clear()
    twenty_weeks = [
        f"{(date(2026, 11, 30) + timedelta(weeks=w)).isoformat()} | "
        "Tue: I 5x1k r2' | Wed/Thu: E 8 -strides | Sat: B 45' Z2 | Sun: L 18"
        for w in range(20)
    ]
    ctx100 = runner.ctx()
    res100 = json.loads(asyncio.run(stage_workout_changes(ctx100, twenty_weeks, message="Staged 20-week block.")))
    assert res100["staged"] == 100
    assert len(ctx100.state["staged_workout_changes"]["changes"]) == 100
    assert len(res100["changes"]) == 13 and "+88 more staged" in res100["changes"][-1]
    assert "tp_get_workout" not in [n for n, _ in runner.tp_calls]
    assert len([n for n, _ in runner.tp_calls if n == "tp_get_workouts"]) == 2  # two <=89d chunks for 140 days


def test_tuneup_races_and_controlled_events_stage_at_exact_distance_and_protect_race_predictor(runner):
    from running_coach.shared.sports import is_quality_title, is_race_title

    ctx = runner.ctx()
    res = _stage(ctx, {
        "start_date": "2027-09-13",
        "mode": "new",
        "weeks": [
            "W1 | build | Harbor 10-Miler race week | Tue: T 3x8' r2' | Sun: RACE 16k @HM Harbor 10-Miler",
            "W2 | recovery | Post-race & Riverfront 10mi | Wed: E 10 | Sun: EVENT 10mi @M Riverfront 10 Miles",
            "W3 | base | Social parkrun | Sun: EVENT 5k @E City Park Parkrun",
        ],
    })
    assert res["total_weeks"] == 3
    weeks = ctx.state["staged_training_plan"]["weeks"]
    w1_sun = weeks[0]["rows"][-1]
    w2_sun = weeks[1]["rows"][-1]
    w3_sun = weeks[2]["rows"][-1]

    assert (w1_sun["title"], w1_sun["distance_km"], w1_sun["category"]) == ("Race: Harbor 10-Miler", 16.0, "quality")
    assert is_race_title(w1_sun["title"]) is True and is_quality_title(w1_sun["title"]) is True

    assert (w2_sun["title"], w2_sun["distance_km"], w2_sun["category"]) == (
        "Event: Riverfront 10 Miles (@M)", 16.09, "quality"
    )
    assert is_race_title(w2_sun["title"]) is False and is_quality_title(w2_sun["title"]) is True

    assert (w3_sun["title"], w3_sun["distance_km"], w3_sun["category"]) == (
        "Event: City Park Parkrun (@E)", 5.0, "easy"
    )
    assert is_race_title(w3_sun["title"]) is False and is_quality_title(w3_sun["title"]) is False

    wc_ctx = runner.ctx()
    wc_res = json.loads(asyncio.run(stage_workout_changes(
        wc_ctx,
        [{"date_str": "2027-09-19", "code": "RACE 16k @HM Harbor 10-Miler", "create": True}],
        message="Added Harbor 10-Miler 16k tune-up race.",
    )))
    assert wc_res["staged"] == 1
    staged_item = wc_ctx.state["staged_workout_changes"]["changes"][0]
    assert (staged_item["title"], staged_item["distance_km"]) == ("Race: Harbor 10-Miler", 16.0)


def test_stage_plan_deletion_and_apply_respect_safety_guards_and_unmark_goal(runner, monkeypatch):
    import copy
    from datetime import datetime
    from running_coach.features.plan_builder.stage_plan_deletion_tool import stage_plan_deletion

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(apply_module, "_sleep", no_sleep)
    runner.now = datetime(2027, 1, 28, 12, 0, 0)  # Thu of W1 (2027-01-25..2027-01-31)
    profile = copy.deepcopy(PLAN_PROFILE)
    profile["sub_goals"][1]["planned"] = True  # Sub-43 10K racing Sun 2027-02-14 (W3)
    runner.profiles["alex_runner"] = copy.deepcopy(profile)
    runner.workouts = [
        {"id": "w-past", "date": "2027-01-26", "sport": "Run", "title": "Past Easy", "distance_planned_km": 8.0},
        {"id": "w-done", "date": "2027-01-28", "sport": "Run", "title": "Done Today", "distance_planned_km": 8.0,
         "distance_actual_km": 8.2, "duration_actual": 0.75, "completed": True},
        {"id": "w-fri", "date": "2027-01-29", "sport": "Run", "title": "Threshold 3x2k", "distance_planned_km": 10.0},
        {"id": "w-str", "date": "2027-01-29", "sport": "Strength", "title": "Heavy Lower", "duration_planned": 0.67},
        {"id": "w-swim", "date": "2027-01-30", "sport": "Swim", "title": "Easy Swim", "duration_planned": 0.5},
        {"id": "w-w2-bike", "date": "2027-02-02", "sport": "Bike", "title": "Z2 Spin", "duration_planned": 0.75},
        # W3 (2027-02-08..2027-02-14, race week) intentionally has 0 planned workouts!
    ]
    runner.notes = [{"id": "n-1", "date": "2027-01-30", "title": "Travel day"}]
    runner.events = [
        {"id": "ev-10k", "name": "Winter 10K", "eventDate": "2027-02-14", "eventType": "RunningRoad", "atpPriority": "A"},
    ]

    # Past-only window is rejected cleanly without staging.
    past_ctx = runner.ctx(profile=copy.deepcopy(profile))
    past_res = json.loads(asyncio.run(stage_plan_deletion(past_ctx, "2027-01-01", "2027-01-20")))
    assert past_res == {"staged": 0, "reason": "past_window"}
    assert "staged_training_plan" not in past_ctx.state
    assert past_ctx.actions.skip_summarization is True

    # Default delete_events=False: clamps start to today, skips W3 (empty), keeps event, skips past/done/swim/notes.
    ctx = runner.ctx(profile=copy.deepcopy(profile))
    res = json.loads(asyncio.run(stage_plan_deletion(ctx, "2027-01-25", "2027-02-14", delete_events=False)))
    assert res["mode"] == "delete" and res["total_weeks"] == 2
    assert res["delete_workouts"] == 3 and res["delete_events"] == 0 and res["kept_events"] == 1
    assert ctx.actions.skip_summarization is True
    assert "Deletion preview ready" in (ctx.reply_text() or "")
    staged = ctx.state["staged_training_plan"]
    assert staged["start_date"] == "2027-01-28" and staged["end_date"] == "2027-02-14"
    assert [w["week"] for w in staged["weeks"]] == [1, 2]
    assert staged["unmarks_goals"] == ["Sub-43 10K"]
    assert staged["events"][0]["action"] == "keep"
    assert staged["spec"]["delete_workout_ids"] == ["w-fri", "w-str", "w-w2-bike"]

    # LLM cannot stage mode="delete" or revise a staged deletion via base_staged_id.
    bad_mode = _stage(ctx, {"start_date": "2027-01-28", "mode": "delete", "weeks": ["W1 | base | x | Fri: REST"]})
    assert bad_mode["staged"] == 0 and any("mode must be" in e["why"] for e in bad_mode["errors"])
    bad_base = _stage(ctx, {"weeks": ["W1 | base | x | Fri: E 8"]}, base_staged_id=staged["staged_id"])
    assert bad_base["staged"] == 0

    # Between preview and confirm: w-str gets completed, and w-new is added (not in allowlist!).
    for w in runner.workouts:
        if w["id"] == "w-str":
            w.update({"duration_actual": 0.67, "completed": True})
    runner.workouts.append({"id": "w-new", "date": "2027-01-31", "sport": "Run", "title": "Added Later", "distance_planned_km": 6.0})

    # Fail W1 first, then Resume W1 (idempotent) and W2.
    runner.failing_tools = {"tp_delete_workout"}
    fail_w1 = _apply(ctx, staged["staged_id"], 1)
    assert fail_w1["success"] is False and ctx.state["applied_training_plan"]["failed_weeks"] == [1]
    assert runner.profiles["alex_runner"]["sub_goals"][1]["planned"] is True

    runner.failing_tools = set()
    ok_w1 = _apply(ctx, staged["staged_id"], 1)
    assert ok_w1["success"] is True and ok_w1["written"] == 1  # only w-fri; w-str done, w-new not allowlisted
    assert _apply(ctx, staged["staged_id"], 1)["skipped"] == "already applied"
    ok_w2 = _apply(ctx, staged["staged_id"], 2)
    assert ok_w2["success"] is True and ctx.state["applied_training_plan"]["done"] is True
    assert {w["id"] for w in runner.workouts} == {"w-past", "w-done", "w-str", "w-swim", "w-new"}
    assert [n["id"] for n in runner.notes] == ["n-1"]
    assert [e["id"] for e in runner.events] == ["ev-10k"]
    # Goal is unmarked even though W3 (race week) had 0 workouts and was omitted from staged weeks.
    assert runner.profiles["alex_runner"]["sub_goals"][1]["planned"] is False
    assert ctx.state["user_profile"]["sub_goals"][1]["planned"] is False
    assert "Plan deleted from TrainingPeaks" in (ctx.reply_text() or "")
    assert "Marked **Sub-43 10K** as unplanned" in (ctx.reply_text() or "")

    # delete_events=True deletes only allowlisted running events (even when race week has 0 workouts).
    runner.workouts = []
    ev_ctx = runner.ctx(profile=copy.deepcopy(runner.profiles["alex_runner"]))
    ev_res = json.loads(asyncio.run(stage_plan_deletion(ev_ctx, "2027-01-28", "2027-02-14", delete_events=True)))
    assert ev_res["delete_workouts"] == 0 and ev_res["delete_events"] == 1
    ev_staged = ev_ctx.state["staged_training_plan"]
    assert [w["week"] for w in ev_staged["weeks"]] == [3]
    runner.events.append({"id": "ev-added", "name": "Late 5K", "eventDate": "2027-02-13", "eventType": "RunningRoad", "atpPriority": "C"})
    ev_apply = _apply(ev_ctx, ev_staged["staged_id"], 3)
    assert ev_apply["success"] is True
    assert ev_ctx.state["applied_training_plan"]["deleted_events"] == 1
    assert ev_ctx.state["applied_training_plan"]["deleted"] == 0
    assert [e["id"] for e in runner.events] == ["ev-added"]
    assert "1 race event removed" in (ev_ctx.reply_text() or "")

    # Empty window (with delete_events=False) produces a coded reply and no staged card.
    empty_ctx = runner.ctx(profile=copy.deepcopy(profile))
    empty_res = json.loads(asyncio.run(stage_plan_deletion(empty_ctx, "2027-01-28", "2027-02-14", delete_events=False)))
    assert empty_res == {"staged": 0, "reason": "empty"}
    assert "staged_training_plan" not in empty_ctx.state
    assert "uncheck **Planned** in your Profile" in (empty_ctx.reply_text() or "")


def test_overhaul_plan_context_notes_already_completed_workout_on_start_day(runner):
    from datetime import datetime

    runner.now = datetime(2027, 1, 28, 12, 0, 0)
    runner.workouts = [
        {"id": "w-done", "date": "2027-01-28", "sport": "Run", "title": "Morning Easy",
         "distance_actual_km": 9.5, "duration_actual": 0.9, "completed": True},
        {"id": "w-fri", "date": "2027-01-29", "sport": "Run", "title": "Threshold 3x2k", "distance_planned_km": 10.0},
    ]
    text = asyncio.run(fetch_plan_context(runner.ctx(), "2027-01-28", "2027-02-07", "overhaul"))
    assert "already done: Thu Run 9.5 km" in text




# ------------------------------------------------------------------------------
# Review regressions (B4, B8, Resume counters)
# ------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "W1 | Wed/Thu: E 6 | Sun: L 14",
    "W1 | base | Wed,Thu: E 6 | Sun: L 14",
    "W1 | Wednesday/Thursday: E 6 | Sunday: L 14",
])
def test_week_strings_accept_multi_day_groups_like_the_workout_creator(line):
    """B4: 'Wed/Thu:' used to become the phase and two runs were silently dropped."""
    from running_coach.features.workout_creator.helpers.compact_changes import expand_change_entries

    spec, errors = normalize_plan({"start_date": "2026-11-30", "weeks": [line]})
    assert errors == []
    assert spec["weeks"][0]["days"] == {"Wed": ["E 6"], "Thu": ["E 6"], "Sun": ["L 14"]}
    assert spec["weeks"][0]["phase"] in ("", "base")
    # The workout creator reads the same day groups (one shared parser) to the same dates.
    dated = expand_change_entries([line.replace("W1 |", "W1 2026-11-30 |", 1)])
    assert [(e["date_str"], e["code"]) for e in dated] == [
        ("2026-12-02", "E 6"), ("2026-12-03", "E 6"), ("2026-12-06", "L 14")]


def test_week_day_ranges_and_dict_day_groups_expand():
    spec, errors = normalize_plan({"start_date": "2026-11-30", "weeks": [
        "W1 | Mon-Wed: E 6 | Sun: REST",
        {"week": 2, "days": {"Tue/Thu": "E 8", "Sat": "L 16"}},
    ]})
    assert errors == []
    assert spec["weeks"][0]["days"] == {"Mon": ["E 6"], "Tue": ["E 6"], "Wed": ["E 6"], "Sun": ["REST"]}
    assert spec["weeks"][1]["days"] == {"Tue": ["E 8"], "Thu": ["E 8"], "Sat": ["L 16"]}
    _, bad = normalize_plan({"start_date": "2026-11-30", "weeks": [{"week": 1, "days": {"Wed/Funday": "E 6"}}]})
    assert bad and bad[0]["why"].startswith("day must be")


def test_overhaul_apply_deletes_only_the_previewed_workouts(runner, monkeypatch):
    """B8: a session added to TrainingPeaks after the preview is never deleted by the overhaul re-diff."""
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(apply_module, "_sleep", no_sleep)
    ctx = runner.ctx()
    staged_id = _stage(ctx, _plan(2, mode="overhaul"))["staged_id"]
    previewed = set(ctx.state["staged_training_plan"]["spec"]["delete_workout_ids"])
    assert previewed  # the overhaul preview removes e.g. the Fri run on a REST day and the Thu bike
    runner.workouts.append({"id": "w-added-later", "date": "2026-11-10", "start_time": "2026-11-10T18:00:00",
                            "title": "Gym session", "sport": "Strength", "type": "planned"})
    runner.tp_calls.clear()
    result = _apply(ctx, staged_id, 2)
    deleted = {kw["workout_id"] for n, kw in _writes(runner) if n == "tp_delete_workout"}
    assert deleted and deleted <= previewed and "w-added-later" not in deleted
    assert any(w["id"] == "w-added-later" for w in runner.workouts)
    # The model-facing reply is minimal: the card follows `applied_training_plan` in state.
    assert set(result) == {"success", "week", "written", "failed"} and result["written"] > 0


def test_resumed_week_counts_its_failures_once(runner, monkeypatch):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(apply_module, "_sleep", no_sleep)
    ctx = runner.ctx()
    staged_id = _stage(ctx, _plan(2))["staged_id"]
    runner.failing_tools = {"tp_create_workout"}
    first = _apply(ctx, staged_id, 1)
    assert first["success"] is False and first["failed"] > 0 and first["errors"]
    failed_once = ctx.state["applied_training_plan"]["failed"]
    _apply(ctx, staged_id, 1)                                                     # Resume, still failing
    assert ctx.state["applied_training_plan"]["failed"] == failed_once
    runner.failing_tools = set()
    _apply(ctx, staged_id, 1)                                                     # Resume succeeds
    assert ctx.state["applied_training_plan"]["failed"] == 0


def test_plan_staging_refuses_when_race_events_cannot_be_read(runner):
    from running_coach.shared.workout_upsert import CALENDAR_UNAVAILABLE_TEXT

    runner.failing_tools = {"tp_get_events"}
    ctx = runner.ctx()
    result = _stage(ctx, _plan(24))  # the block's goal race needs its TrainingPeaks event diffed
    assert result["staged"] == 0 and "staged_training_plan" not in ctx.state
    assert ctx.reply_text() == CALENDAR_UNAVAILABLE_TEXT
