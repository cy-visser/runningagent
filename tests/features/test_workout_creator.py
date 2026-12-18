"""Behavioural test for the workout creator: stage changes, apply them by code, coded confirmations."""

import asyncio
import json

from google.adk.events.event import Event
from google.genai import types


from running_coach.features.workout_creator.apply_staged_changes_tool import (
    NOTHING_STAGED_TEXT,
    REPLACED_TEXT,
    apply_staged_changes,
)
from running_coach.features.workout_creator.stage_workout_changes_tool import (
    STAGED_CHANGES_STATE_KEY,
    stage_workout_changes,
)
from running_coach.integrations.trainingpeaks import tp_calls

WRITE_TOOLS = ("tp_create_workout", "tp_update_workout", "tp_create_note")

THRESHOLD_4X2KM = {"steps": [
    {"name": "Warm up", "intensityClass": "warmUp", "duration_seconds": 900, "pace": "5:50-6:20"},
    {"type": "repetition", "reps": 4, "steps": [
        {"name": "Threshold", "intensityClass": "active", "distance_m": 2000, "pace": "4:45-4:52"},
        {"name": "Jog", "intensityClass": "rest", "duration_seconds": 120, "pace": "6:15-7:00"}]},
    {"name": "Cool down", "intensityClass": "coolDown", "duration_seconds": 600, "pace": "5:50-6:20"},
]}
RECOVERY_6KM = {"steps": [{"name": "Recovery", "intensityClass": "active", "distance_m": 6000, "pace": "6:00-6:30"}]}

# Planned week of 2026-11-02 in the fake calendar: Mon easy run, Tue 'Threshold 2 x 15'', Thu bike,
# Fri easy run, Sat long run.
CHANGES = [
    {"date_str": "2026-11-03", "title": "Threshold 4x2km", "distance_km": 12, "duration_minutes": 65,
     "tss_planned": 78, "description": "15' WU, 4x2km @ LT2, 2' jog, 10' CD",
     "structure": THRESHOLD_4X2KM},                                                   # updates Tue threshold
    {"date_str": "2026-11-04", "title": "Recovery Run", "distance_km": 6,
     "structure": RECOVERY_6KM},                                                      # no run that day: create
    {"date_str": "2026-11-03", "sport": "Strength", "title": "Core & Hips", "create": True},
    {"kind": "note", "date_str": "2026-11-04", "title": "Travel: Milan"},
]


def _writes(runner) -> list[str]:
    return [name for name, _ in runner.tp_calls if name in WRITE_TOOLS]


def _stage(ctx, changes) -> dict:
    return json.loads(asyncio.run(stage_workout_changes(ctx, changes)))


def test_staging_resolves_create_update_and_ambiguity_with_one_lookup_and_no_writes(runner):
    runner.workouts.append({"id": "pm-run", "date": "2026-11-06", "sport": "Run", "title": "PM Shakeout",
                            "type": "planned"})
    ctx = runner.ctx()
    result = _stage(ctx, CHANGES + [{"date_str": "2026-11-06", "title": "Fartlek 8x1'"}])

    # The date-resolved threshold update also reads its current builder (to keep its strides).
    assert sorted(name for name, _ in runner.tp_calls) == ["tp_get_athlete_settings", "tp_get_workout", "tp_get_workouts"]
    assert _writes(runner) == []
    staged = ctx.state[STAGED_CHANGES_STATE_KEY]
    assert result["staged"] == 4 and set(result) <= {"staged", "changes", "totals_from_builder", "strides_added",
                                                     "ambiguous", "message"}
    by_title = {c["title"]: c for c in staged["changes"]}
    threshold = by_title["Threshold 4x2km"]
    assert threshold["action"] == "update" and threshold["replaces_title"] == "Threshold 2 x 15'"
    assert threshold["workout_id"] and threshold["description"]
    # Totals follow the builder (whole minutes / TSS), incl. the strides kept from the current builder;
    # the coach's 12 km / 65 min are reported back against its own builder (13.09 km / 72 min).
    assert threshold["distance_km"] == 13.78 and threshold["strides_added"] == "kept"
    assert all(type(threshold[f]) is int for f in ("duration_minutes", "tss_planned"))
    assert (threshold["duration_minutes"], threshold["tss_planned"]) == (76, 104)
    # Builder targets are whole % of threshold pace (no 88.9 %).
    targets = [t for block in threshold["structured_workout"]["structure"] for s in block["steps"]
               for t in s["targets"]]
    assert targets and all(type(t[k]) is int for t in targets for k in ("minValue", "maxValue"))
    # Whole-% targets read back within ±1 s/km of the coach's 4:45-4:52.
    assert threshold["structure_summary"] == (
        "15' WU · 4× (15\" @ 4:08–4:31/km / 45\" jog) · 4× (2 km @ 4:45–4:51/km / 2' jog) · 10' CD")
    assert {(n["field"], n["builder"]) for n in result["totals_from_builder"]} == {("distance_km", 13.09), ("duration_minutes", 72)}
    assert by_title["Recovery Run"]["action"] == "create" and by_title["Recovery Run"]["workout_id"] is None
    assert by_title["Recovery Run"]["structured_workout"]["structure"][0]["steps"][0]["length"] == {
        "value": 6000, "unit": "meter"}
    assert by_title["Core & Hips"]["action"] == "create" and by_title["Core & Hips"]["sport"] == "Strength"
    assert "structured_workout" not in by_title["Core & Hips"]
    assert by_title["Travel: Milan"]["kind"] == "note"
    # Two planned runs on Fri: not staged, the coach asks which one.
    (ambiguous,) = result["ambiguous"]
    assert ambiguous["reason"] == "needs_workout_id" and ambiguous["date_str"] == "2026-11-06"
    assert {c["title"] for c in ambiguous["candidates"]} == {"Easy Run", "PM Shakeout"}

    # A new staging replaces the previous set.
    _stage(ctx, [{"date_str": "2026-11-06", "title": "Fartlek 8x1'", "workout_id": "pm-run"}])
    assert ctx.state[STAGED_CHANGES_STATE_KEY]["staged_id"] != staged["staged_id"]
    assert [c["workout_id"] for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]] == ["pm-run"]


def test_apply_writes_every_staged_change_clears_staging_and_handles_stale_buttons(runner):
    ctx = runner.ctx()
    _stage(_fresh(ctx), CHANGES)
    staged_id = ctx.state[STAGED_CHANGES_STATE_KEY]["staged_id"]

    stale = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx), staged_id="00000000-0000-0000-0000-000000000000")))
    assert stale == {"success": False, "reason": "replaced"} and _writes(runner) == []
    assert ctx.reply_text() == REPLACED_TEXT and ctx.actions.skip_summarization is True

    applied = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx), staged_id=staged_id)))
    assert applied["success"] is True and applied["applied"] == 4 and len(applied["results"]) == 4
    assert ctx.reply_text().startswith("✅ **TrainingPeaks updated:**") and ctx.actions.skip_summarization is True
    assert "| Change | Date | Before | After |" in ctx.reply_text() and "Workout builder" not in ctx.reply_text()
    assert all(r["ok"] and r.get("id") for r in applied["results"])
    assert sorted(_writes(runner)) == ["tp_create_note", "tp_create_workout", "tp_create_workout", "tp_update_workout"]
    update_kw = next(kw for name, kw in runner.tp_calls if name == "tp_update_workout")
    assert update_kw["title"] == "Threshold 4x2km" and update_kw["duration_minutes"] == 76
    assert update_kw["distance_km"] == 13.78 and update_kw["tss_planned"] == 104
    assert "structure" not in update_kw and update_kw["structured_workout"]["primaryLengthMetric"] == "distance"
    bulky_keys = {"structured_workout", "replaces", "replaces_title", "description", "description_summary", "structure_summary", "main_pace"}
    assert all(not (bulky_keys & r.keys()) for r in applied["results"])
    assert any(r.get("kind") == "note" and r["title"] == "Travel: Milan" for r in applied["results"])
    assert ctx.state[STAGED_CHANGES_STATE_KEY] is None
    assert ctx.state["applied_workout_changes"] == {"staged_id": staged_id, "applied": 4, "failed": 0}

    assert json.loads(asyncio.run(apply_staged_changes(_fresh(ctx)))) == {"success": False, "reason": "nothing_staged"}
    assert ctx.reply_text() == NOTHING_STAGED_TEXT


# ------------------------------------------------------------------------------
# Coded replies (no LLM call after staging / applying)
# ------------------------------------------------------------------------------

def _fresh(ctx, coach_text: str = ""):
    """A new tool call: fresh actions, and the coach's text so far in this invocation."""
    ctx.actions.skip_summarization, ctx.ui_widgets = None, []
    ctx.session.events = [Event(invocation_id=ctx.invocation_id, author="coaching_agent",
                                content=types.Content(role="model", parts=[types.Part(text=coach_text)]))]
    return ctx


def _stage_with(ctx, changes, message: str) -> dict:
    return json.loads(asyncio.run(stage_workout_changes(ctx, changes, message=message)))


def test_staging_ends_the_turn_in_one_call_with_the_coaching_message(runner):
    ctx = runner.ctx()
    tue_id = next(w["id"] for w in runner.workouts if w["date"] == "2026-11-03" and w["sport"] == "Run")
    move = _stage(_fresh(ctx), [{"workout_id": tue_id, "date_str": "2026-11-04"}])  # plain move: no text needed
    assert "explain" not in move and ctx.actions.skip_summarization is True
    assert ctx.reply_text().startswith("📋 1 change staged.")

    new = [{"date_str": "2026-11-04", "title": "Recovery Run", "distance_km": 6, "structure": RECOVERY_6KM}]
    # The message argument is the coach's reply: shown above the coded line, and the turn ends (no 2nd call).
    why = "Swap in an easy 6 km: your TSB is -18."
    with_message = _stage_with(_fresh(ctx), new, why)
    assert "explain" not in with_message and ctx.actions.skip_summarization is True
    assert ctx.reply_text() == f"{why}\n\n📋 1 change staged. Review them below and press **Update TrainingPeaks** to apply."

    # No message: still one call, only the coded line (monitored via a trace attribute).
    without = _stage(_fresh(ctx), new)
    assert "explain" not in without and ctx.actions.skip_summarization is True
    assert ctx.reply_text().startswith("📋 1 change staged.")

    # Already written as text this turn: never shown twice.
    _stage_with(_fresh(ctx, why), new, why)
    assert ctx.reply_text().startswith("📋 1 change staged.") and why not in ctx.reply_text()

    ambiguous = _stage_with(_fresh(ctx), new + [{"date_str": "2026-11-09", "workout_id": "nope"}], why)
    assert ambiguous["not_found"] and ctx.actions.skip_summarization is None  # the coach fixes it first


def test_a_builder_far_from_the_stated_distance_goes_back_to_the_coach(runner):
    ctx = runner.ctx()
    long_run = {"date_str": "2026-11-04", "title": "Long Run 18 km", "distance_km": 18, "structure": RECOVERY_6KM}
    result = _stage(_fresh(ctx, "text"), [long_run])
    (need,) = result["needs_structure"]
    assert result["staged"] == 0 and "add up to 6 km but you stated 18 km" in need["why"]
    assert ctx.actions.skip_summarization is None  # the coach fixes the steps and stages again
    near = _stage(_fresh(ctx, "text"), [{**long_run, "title": "Recovery 6.5 km", "distance_km": 6.5}])
    assert near["staged"] == 1 and near["totals_from_builder"][0]["builder"] == 6.0  # 8%: note only


# ------------------------------------------------------------------------------
# Workout builder: exact numbers, never scaled
# ------------------------------------------------------------------------------

# A TrainingPeaks builder as stored (whole %): 15' WU, 5 x (10' @ 104-108 % / 2' jog), 10' CD.


# ------------------------------------------------------------------------------
# Deletes (staged for review, applied with the button)
# ------------------------------------------------------------------------------

def test_deletes_are_staged_resolved_and_applied(runner):
    ctx = runner.ctx()
    bike_id = next(w["id"] for w in runner.workouts if w["date"] == "2026-11-05" and w["sport"] == "Bike")
    result = _stage(_fresh(ctx, "Rest day Friday."), [
        {"date_str": "2026-11-06", "sport": "Run", "delete": True},           # by date + sport
        {"workout_id": bike_id, "delete": True},                               # by id
        {"kind": "note", "date_str": "2026-11-01", "title": "Berlin", "delete": True},
    ])
    assert result["staged"] == 3 and _writes(runner) == []
    by_title = {c["title"]: c for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]}
    assert {c["action"] for c in by_title.values()} == {"delete"} and set(by_title) == {"Easy Run", "Z2 Spin", "Work trip to Berlin"}
    assert by_title["Easy Run"]["replaces"]["distance_km"] == 8.0 and by_title["Work trip to Berlin"]["note_id"] == "n2"

    applied = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx))))
    assert applied["success"] is True
    assert sorted(n for n, _ in runner.tp_calls if n.startswith("tp_delete")) == [
        "tp_delete_note", "tp_delete_workout", "tp_delete_workout"]
    text = ctx.reply_text()
    assert text.startswith("✅ **TrainingPeaks updated:** 2 workouts (2 deleted) and 1 note.")
    assert "| Deleted | Fri 06 Nov | **Easy Run** · 8 km" in text and "🗑️ Note removed: Sun 01 Nov" in text


def test_completed_workouts_are_never_deleted_and_several_matches_ask(runner):
    ctx = runner.ctx()
    refused = _stage(_fresh(ctx, "text"), [{"date_str": "2026-10-26", "sport": "Run", "delete": True}])
    assert refused["staged"] == 0 and refused["refused"][0]["reason"] == "cannot_delete_completed"
    assert ctx.actions.skip_summarization is None  # the coach tells the runner it stays

    runner.workouts.append({"id": "pm-run", "date": "2026-11-06", "sport": "Run", "title": "PM Shakeout",
                            "type": "planned"})
    (ambiguous,) = _stage(_fresh(ctx, "text"), [{"date_str": "2026-11-06", "delete": True}])["ambiguous"]
    assert {c["title"] for c in ambiguous["candidates"]} == {"Easy Run", "PM Shakeout"}


def test_compact_session_codes_stage_multi_week_audit_changes_in_one_call(runner):
    ctx = runner.ctx()
    audit_deltas = [
        {"date_str": "2026-11-02", "code": "E 8"},                       # updates Mon easy run
        {"date_str": "2026-11-03", "code": "T 4x2k r2'"},                # updates Tue threshold (keeps custom strides)
        {"date_str": "2026-11-03", "code": "S 40' heavy-lower", "create": True},  # infers sport='Strength'
        {"date_str": "2026-11-04", "code": "X 40' swim"},                # infers sport='Swim'
        {"date_str": "2026-11-05", "code": "B 60' Z2"},                  # updates Thu bike
        {"date_str": "2026-11-06", "code": "REST"},                      # deletes Fri easy run
        {"date_str": "2026-11-07", "code": "L 22 +6@M"},                 # updates Sat long run
        {"date_str": "2026-11-10", "code": "I 5x1k r2'"},                # creates next-week Tue VO2max
    ]
    result = _stage_with(_fresh(ctx), audit_deltas, "Trimmed Friday to protect Sunday's marathon-pace long run.")

    assert result["staged"] == 8 and ctx.actions.skip_summarization is True
    staged = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    by_day_sport = {(c["date"][:10], c["sport"]): c for c in staged}

    tue_run = by_day_sport[("2026-11-03", "Run")]
    assert tue_run["action"] == "update" and tue_run["title"] == "Threshold 4x2km"
    assert tue_run["strides_added"] == "added"  # deterministic strides without per-workout tp_get_workout bursts
    assert "tp_get_workout" not in [n for n, _ in runner.tp_calls]
    assert "Plan code:" not in tue_run["description"]

    tue_str = by_day_sport[("2026-11-03", "Strength")]
    assert tue_str["action"] == "create" and tue_str["duration_minutes"] == 40 and tue_str["tss_planned"] > 0

    wed_swim = by_day_sport[("2026-11-04", "Swim")]
    assert wed_swim["action"] == "create" and wed_swim["duration_minutes"] == 40

    fri_del = by_day_sport[("2026-11-06", "Run")]
    assert fri_del["action"] == "delete" and fri_del["replaces"]["title"] == "Easy Run"

    sat_lr = by_day_sport[("2026-11-07", "Run")]
    assert sat_lr["distance_km"] == 22.0 and "@M" in sat_lr["title"]


def test_targetless_non_active_steps_default_cleanly_and_post_stride_totals_pass(runner):
    ctx = runner.ctx()
    # Warm-up, rest, and cool-down omit pace/intensity_min; stated 76 min includes kept/added strides.
    intervals = {
        "steps": [
            {"name": "Warm up", "intensityClass": "warmUp", "duration_seconds": 900},
            {
                "type": "repetition",
                "reps": 4,
                "steps": [
                    {"name": "Threshold", "intensityClass": "active", "distance_m": 2000, "pace": "4:45-4:52"},
                    {"name": "Jog", "intensityClass": "rest", "duration_seconds": 120},
                ],
            },
            {"name": "Cool down", "intensityClass": "coolDown", "duration_seconds": 600},
        ]
    }
    result = _stage(_fresh(ctx), [{"date_str": "2026-11-03", "duration_minutes": 77, "structure": intervals}])
    assert result["staged"] == 1 and "needs_structure" not in result


def test_needs_structure_retry_reuses_tp_cache_and_merges_delta_only_fix(runner):
    ctx = runner.ctx()
    ctx.session.id = "session-1"  # TrainingPeaks reads are cached per session (tp_calls)
    initial = [
        {"date_str": "2026-11-02", "code": "E 8"},
        {"date_str": "2026-11-03", "code": "T 3x2k r2'"},
        {"date_str": "2026-11-04", "title": "Broken Run", "distance_km": 10},  # missing code & structure
    ]
    first = _stage_with(_fresh(ctx), initial, "Adjusted volume after audit.")
    assert first["staged"] == 0 and first["ready"] == 2
    assert [n["date_str"] for n in first["needs_structure"]] == ["2026-11-04"]

    runner.tp_calls.clear()
    ctx.actions.skip_summarization, ctx.ui_widgets = None, []
    # Retry sends ONLY the 1 fixed item (no message repeated): zero TP MCP calls, merges all 3 items.
    second = _stage(ctx, [{"date_str": "2026-11-04", "code": "R 6"}])
    assert runner.tp_calls == []
    assert second["staged"] == 3 and ctx.actions.skip_summarization is True
    assert "Adjusted volume after audit." in (ctx.reply_text() or "")
    assert [c["date"][:10] for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]] == [
        "2026-11-02",
        "2026-11-03",
        "2026-11-04",
    ]


def test_from_date_str_moves_and_swaps_preserve_workouts_in_one_call_with_compact_llm_result(runner):
    # Add an evening Strength workout on Saturday 2026-11-07 alongside Saturday's Long Run.
    runner.workouts.append({
        "id": "w_sat_str", "date": "2026-11-07", "sport": "Strength",
        "title": "Heavy Machine & Unilateral S&C", "type": "planned",
        "duration_planned": 0.75, "tss_planned": 30.0,
        "description": "Gym Heavy Machine & Unilateral S&C Protocol",
    })
    ctx = runner.ctx()

    # 1. Strength-only move via from_date_str skips tp_get_athlete_settings and keeps exact workout_id/totals.
    str_move = _stage(_fresh(ctx), [
        {"from_date_str": "2026-11-07", "sport": "Strength", "date_str": "2026-11-06"},
    ])
    assert str_move["staged"] == 1 and ctx.actions.skip_summarization is True
    assert [name for name, _ in runner.tp_calls] == ["tp_get_workouts"]
    (moved_str,) = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert moved_str["action"] == "update" and moved_str["workout_id"] == "w_sat_str"
    assert moved_str["date"] == "2026-11-06" and moved_str["replaces"]["date"] == "2026-11-07"
    assert moved_str["description_summary"] == "Gym Heavy Machine & Unilateral S&C Protocol"
    assert all(isinstance(line, str) and "[w_sat_str]" in line and "2026-11-07->2026-11-06" in line
               for line in str_move["changes"])

    # 2. Cross-sport swap (Thu Bike <-> Fri Run) + same-sport swap (Mon Run <-> Tue Run) in ONE call, without ids!
    runner.tp_calls.clear()
    swap_res = _stage_with(_fresh(ctx), [
        {"from_date_str": "2026-11-05", "sport": "Bike", "date_str": "2026-11-06"},
        {"from_date_str": "2026-11-06", "sport": "Run", "date_str": "2026-11-05"},
        {"from_date_str": "2026-11-02", "sport": "Run", "date_str": "2026-11-03"},
        {"from_date_str": "2026-11-03", "sport": "Run", "date_str": "2026-11-02"},
    ], "Swapped sessions to open > 48 h recovery.")
    assert swap_res["staged"] == 4 and ctx.actions.skip_summarization is True
    staged = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert {(c["replaces"]["date"], c["date"], c["sport"], c["title"]) for c in staged} == {
        ("2026-11-05", "2026-11-06", "Bike", "Z2 Spin"),
        ("2026-11-06", "2026-11-05", "Run", "Easy Run"),
        ("2026-11-02", "2026-11-03", "Run", "Easy Aerobic Run"),
        ("2026-11-03", "2026-11-02", "Run", "Threshold 2 x 15'"),
    }
    # Compact LLM response is a flat list of short one-line strings (< 450 chars total), while state holds full dicts.
    assert all(isinstance(s, str) for s in swap_res["changes"])
    assert len(json.dumps(swap_res)) < 650

    # Applying writes 4 clean tp_update_workout moves (zero deletes, zero creates!).
    runner.tp_calls.clear()
    applied = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx))))
    assert applied["success"] is True and applied["applied"] == 4
    assert all("from_date" in r and r["from_date"] != r["date"] for r in applied["results"])
    assert [name for name, _ in runner.tp_calls] == ["tp_update_workout"] * 4
    assert ctx.reply_text().count("| Moved |") == 4

    # 3. Missing or ambiguous from_date_str reports clean errors without creating duplicates.
    not_found = _stage(_fresh(ctx), [{"from_date_str": "2026-11-04", "sport": "Run", "date_str": "2026-11-05"}])
    assert not_found["staged"] == 0 and not_found["not_found"][0]["date_str"] == "2026-11-04"

    runner.workouts.append({"id": "pm-run", "date": "2026-11-06", "sport": "Run", "title": "PM Shakeout",
                            "type": "planned"})
    ambig = _stage(_fresh(ctx), [{"from_date_str": "2026-11-06", "sport": "Run", "date_str": "2026-11-04"}])
    assert ambig["staged"] == 0 and ambig["ambiguous"][0]["reason"] == "needs_workout_id"


def test_stage_workout_changes_resolves_goal_pace_for_workout_date_and_long_run_blocks(runner):
    from running_coach.tests.fakes import PLAN_PROFILE

    profile = {
        **PLAN_PROFILE,
        "sub_goals": [
            {"goal": "Sub-1:40 Half Marathon", "race_date": "2027-06-12", "planned": True},
            {"goal": "Sub-1:30 Half Marathon", "race_date": "2027-10-31", "planned": True},
        ],
    }
    ctx = runner.ctx(profile=profile)
    res = _stage(ctx, [
        {"date_str": "2027-05-16", "code": "L 24 +3x3k@HM r1k"},
        {"date_str": "2027-10-03", "code": "L 26 +4x4k@HM r1k +2@E"},
    ])
    assert res["staged"] == 2
    may_lr, oct_lr = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert may_lr["distance_km"] == 24.0 and oct_lr["distance_km"] == 26.0
    may_hm_min = may_lr["structured_workout"]["structure"][1]["steps"][0]["targets"][0]["minValue"]
    oct_hm_min = oct_lr["structured_workout"]["structure"][1]["steps"][0]["targets"][0]["minValue"]
    assert oct_hm_min > may_hm_min  # Sub-1:30 October HM block gets faster @HM target than Sub-1:40 June block


# ------------------------------------------------------------------------------
# Trace regressions: one staging call, and the stored pace is the stated pace
# ------------------------------------------------------------------------------

def test_trace_structure_with_hr_metric_and_pace_stages_in_one_call(runner):
    """The coach followed the old tool doc (percentOfThresholdHr + pace) and got `staged: 0` -> a second LLM call."""
    ctx = runner.ctx()
    structure = {"primaryIntensityMetric": "percentOfThresholdHr",
                 "steps": [{"pace": "5:45-5:55", "distance_m": 16000, "name": "16km Aerobic Long Run",
                            "intensityClass": "active"}]}
    result = _stage(_fresh(ctx), [{"sport": "run", "title": "16km Aerobic Long Run", "date_str": "2026-11-07",
                                   "structure": structure}])
    assert result["staged"] == 1 and "needs_structure" not in result
    (change,) = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert change["structured_workout"]["primaryIntensityMetric"] == "percentOfThresholdPace"


def test_clock_pace_codes_stage_the_stated_paces_and_show_them_in_the_result(runner):
    ctx = runner.ctx()
    result = _stage(_fresh(ctx), [
        {"date_str": "2026-11-10", "code": "I 4x1.2k @4:10 r2'"},   # update the planned Tue run
        {"date_str": "2026-11-07", "code": "L 16 @5:31-5:52"},      # update the Sat long run
    ])
    assert result["staged"] == 2
    assert "tp_get_workout" not in [n for n, _ in runner.tp_calls]
    staged = {c["date"][:10]: c for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]}
    intervals, long_run = staged["2026-11-10"], staged["2026-11-07"]
    # Code-built titles: no pace in the title, the pace lives in the builder.
    assert intervals["title"] == "Intervals 4x1.2km" and long_run["title"] == "Long Run 16 km"
    assert intervals["main_pace"] == "4:08–4:12/km" and long_run["main_pace"] == "5:31–5:52/km"

    lines = {line.split()[1][:10]: line for line in result["changes"]}
    for day, pace in (("2026-11-10", "4:08–4:12/km"), ("2026-11-07", "5:31–5:52/km")):
        assert f"main {pace}" in lines[day]


def test_compact_string_changes_stage_runs_doubles_moves_deletes_and_notes(runner):
    ctx = runner.ctx()
    result = _stage(_fresh(ctx), [
        "2026-11-10: I 4x1.2k @4:10 r2'",
        "2026-11-02,2026-11-06: E 8 -strides",
        "2026-11-03: T 4x2k r2'; S 40' heavy-lower +create",
        "2026-11-05 -> 2026-11-06: bike",
        "2026-11-01: delete note Berlin",
        "2026-11-08: note Race Prep | Hydrate well",
    ])
    assert result["staged"] == 8
    changes = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    mon_run = next(c for c in changes if c["date"] == "2026-11-02" and c.get("sport") == "Run")
    fri_run = next(c for c in changes if c["date"] == "2026-11-06" and c.get("sport") == "Run")
    tue_str = next(c for c in changes if c["date"] == "2026-11-03" and c.get("sport") == "Strength")
    moved_bike = next(c for c in changes if c.get("sport") == "Bike" and c["action"] == "update")
    del_note = next(c for c in changes if c["kind"] == "note" and c["action"] == "delete")
    add_note = next(c for c in changes if c["kind"] == "note" and c["action"] == "create")
    assert mon_run.get("strides_added") is None and "15\"" not in mon_run["structure_summary"]
    assert fri_run.get("strides_added") is None and "15\"" not in fri_run["structure_summary"]
    assert tue_str["action"] == "create" and tue_str["duration_minutes"] == 40
    assert moved_bike["date"] == "2026-11-06" and moved_bike["replaces"]["date"] == "2026-11-05"
    assert del_note["note_id"] == "n2"
    assert add_note["title"] == "Race Prep" and add_note["description"] == "Hydrate well"


def test_apply_staged_changes_throttles_100_workouts_handles_429_and_retries_failed_subset(runner, monkeypatch):
    from datetime import date, timedelta
    from running_coach.features.workout_creator import apply_staged_changes_tool
    from running_coach.features.workout_creator.helpers.staged_changes import APPLIED_CHANGES_STATE_KEY
    from running_coach.shared.workout_upsert import WRITE_CONCURRENCY

    sleeps: list[float] = []
    in_flight = 0
    max_in_flight = 0
    orig_run_tp = runner.run_tp_tool

    async def tracked_run_tp(tool_context, name: str, **kw):
        nonlocal in_flight, max_in_flight
        is_write = name in ("tp_create_workout", "tp_update_workout", "tp_delete_workout", "tp_create_note")
        if is_write:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0)
            return await orig_run_tp(tool_context, name, **kw)
        finally:
            if is_write:
                in_flight -= 1

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        await asyncio.sleep(0)

    monkeypatch.setattr(tp_calls, "run_tp_tool", tracked_run_tp)
    monkeypatch.setattr(apply_staged_changes_tool, "_sleep", fake_sleep)

    # 1. Scale test: 25 compact week lines = 100 workouts applied with concurrency <= 3 and 429 cooldown retry.
    ctx = runner.ctx()
    base_mon = date(2027, 1, 4)
    week_lines = [
        f"W{w + 1} {(base_mon + timedelta(weeks=w)).isoformat()} | Tue: I 5x1k r2' | Wed/Thu: E 8 | Sun: L 18"
        for w in range(25)
    ]
    staged_res = _stage(_fresh(ctx), week_lines)
    assert staged_res["staged"] == 100
    assert len(staged_res["changes"]) == 13  # 12 preview lines + "... (+88 more staged)"

    runner.tp_calls.clear()
    runner.write_429s = 2
    applied_100 = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx))))
    assert applied_100["success"] is True and applied_100["remaining"] == 0 and applied_100["applied"] == 100
    assert len(applied_100["results"]) == 12 and applied_100["truncated"] == 88
    assert applied_100["counts"] == {"create": 100} and applied_100["window"].startswith("2027-01-")
    assert len(json.dumps(applied_100)) < 2500
    assert max_in_flight <= WRITE_CONCURRENCY
    assert sleeps and all(d == 2 for d in sleeps)
    assert ctx.state[STAGED_CHANGES_STATE_KEY] is None
    assert ctx.state[APPLIED_CHANGES_STATE_KEY]["applied"] == 100

    # 2. Partial-failure test: creates succeed, failed updates stay staged with structured_workout for 0-LLM retry.
    ctx2 = runner.ctx()
    _stage(_fresh(ctx2), [
        "2026-11-03: T 4x2k r2'",         # update planned Tue run
        "2026-11-04: E 6 +create",        # create Wed run
    ])
    runner.tp_calls.clear()
    runner.failing_tools = {"tp_update_workout"}
    partial = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx2))))
    assert partial["success"] is False and partial["partial"] is True and partial["applied"] == 1 and partial["remaining"] == 1
    assert any(not r["ok"] and r.get("error") for r in partial["results"])
    assert APPLIED_CHANGES_STATE_KEY not in ctx2.state
    remaining = ctx2.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert len(remaining) == 1 and remaining[0]["action"] == "update"
    assert remaining[0]["structured_workout"] is not None

    # Retry button click after transient error clears: only the 1 remaining update is sent (0 duplicate creates).
    runner.failing_tools.clear()
    runner.tp_calls.clear()
    retried = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx2))))
    assert retried["success"] is True and retried["remaining"] == 0 and len(retried["results"]) == 1
    assert [n for n, _ in runner.tp_calls] == ["tp_update_workout"]
    assert ctx2.state[STAGED_CHANGES_STATE_KEY] is None
    assert ctx2.state[APPLIED_CHANGES_STATE_KEY]["applied"] == 1


def test_trace_semicolon_delete_event_and_clock_pace_race_stage_in_one_call_without_tp_get_workout(runner):
    """Regressions from traces 079f66f4620024f5 & 77a64e2a03d71299: `; delete strength`, `; event C ...`,
    and `RACE 15k @4:35` stage in a single call with zero `tp_get_workout` calls and preserve note semicolons."""
    runner.workouts.append({"id": "str-fri", "date": "2026-11-06", "sport": "Strength", "title": "General S&C Work",
                            "type": "planned", "duration_minutes": 45})
    ctx = runner.ctx()
    runner.tp_calls.clear()
    res = _stage(_fresh(ctx), [
        "2026-11-06: T 2x2k @4:25 r2'; delete strength",
        "2027-04-04: RACE 15k @4:35 Bridge 15k; event C RunningRoad 15k Bridge 15k | goal=1:08:45 pr=false",
        "2026-11-08: note Travel | Flight at 10:00; hotel gym",
    ])
    assert res["staged"] == 5 and "needs_structure" not in res
    assert "tp_get_workout" not in [n for n, _ in runner.tp_calls]
    assert res["strides_added"] == ["2026-11-06"]

    staged = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    del_str = next(c for c in staged if c.get("sport") == "Strength" and c["action"] == "delete")
    race_w = next(c for c in staged if c["date"] == "2027-04-04" and c.get("kind") != "event")
    cal_ev = next(c for c in staged if c["date"] == "2027-04-04" and c.get("kind") == "event")
    travel_note = next(c for c in staged if c.get("kind") == "note")
    assert del_str["workout_id"] == "str-fri"
    assert race_w["title"] == "Race: Bridge 15k" and race_w["distance_km"] == 15.0
    assert cal_ev["priority"] == "C" and cal_ev["goal_time"] == "1:08:45" and cal_ev["goal_pr"] is False
    assert travel_note["description"] == "Flight at 10:00; hotel gym"


def test_stage_and_apply_return_compact_utf8_json(runner):
    ctx = runner.ctx()
    raw = asyncio.run(stage_workout_changes(_fresh(ctx), ["2026-11-06: E 8k"]))
    assert json.loads(raw)["staged"] == 1
    assert "\\u00b7" not in raw and "\\u2013" not in raw and "\\u2014" not in raw
    assert '": ' not in raw and '", "' not in raw
    assert asyncio.run(apply_staged_changes(runner.ctx())) == '{"success":false,"reason":"nothing_staged"}'


def test_forgiving_dsl_bullets_weekdays_synonyms_and_fallback_builder_stage_in_one_call(runner):
    runner.workouts.append(
        {"id": "str-tue", "date": "2026-11-03", "sport": "Strength", "title": "Heavy Lower", "type": "planned"}
    )
    ctx = runner.ctx()
    custom_structure = {
        "steps": [
            {"intensityClass": "warmUp", "duration_minutes": 15},
            {"intensityClass": "active", "distance_km": 10, "pace": "@4:35 min/km"},
            {
                "intensityClass": "coolDown",
                "length": {"value": 10, "unit": "minutes"},
                "targets": [{"minValue": 72, "maxValue": 80}],
            },
        ]
    }
    res = _stage(
        _fresh(ctx),
        [
            "- Tue 2026-11-03: TEMPO 3x2k 4:20/km r 2'; drop S&C",
            "`2026-11-04 (Wed) +create: S 30' moderate`",
            "move 2026-11-05 to 2026-11-06: bike",
            "2027-04-04: event C RunningRoad 15k Bridge 15k | goal=1:08:45, place=none, pr=false",
            {"date_str": "2026-11-07", "title": "Custom Steady 10k", "structure": custom_structure},
        ],
    )
    assert res["staged"] == 6 and "needs_structure" not in res and ctx.actions.skip_summarization is True
    staged = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    tue_run = next(c for c in staged if c["date"] == "2026-11-03" and c.get("sport") == "Run")
    tue_del = next(c for c in staged if c["date"] == "2026-11-03" and c.get("sport") == "Strength")
    wed_str = next(c for c in staged if c["date"] == "2026-11-04" and c.get("sport") == "Strength")
    moved_bike = next(c for c in staged if c.get("sport") == "Bike")
    ev = next(c for c in staged if c.get("kind") == "event")
    sat_custom = next(c for c in staged if c["date"] == "2026-11-07")

    assert tue_run["title"] == "Threshold 3x2km"
    assert tue_del["action"] == "delete" and tue_del["workout_id"] == "str-tue"
    assert wed_str["duration_minutes"] == 30 and "Trap-bar deadlift 3x4" in wed_str["description"]
    assert moved_bike["date"] == "2026-11-06" and moved_bike["replaces"]["date"] == "2026-11-05"
    assert ev["goal_time"] == "1:08:45" and ev.get("goal_place") is None and ev["goal_pr"] is False
    active_10k = next(
        s
        for b in sat_custom["structured_workout"]["structure"]
        for s in b["steps"]
        if s["length"] == {"value": 10000, "unit": "meter"}
    )
    active_target = active_10k["targets"][0]
    assert (active_target["minValue"], active_target["maxValue"]) == (103, 105)


def test_trace_6f2a_stale_id_walk_recovery_and_not_found_cache_reuse(runner):
    from running_coach.features.workout_creator.stage_workout_changes_tool import stage_workout_changes_tool

    # 1. Docstring never encourages retry-probing and documents walk recovery + dict/step keys inline.
    doc = stage_workout_changes_tool.description or ""
    assert "schema returned on retry" not in doc.lower()
    assert "w90" in doc and '"date_str"' in doc and '"structure"' in doc

    # 2. Invalid/dateless dict probe (`{"help": True}`) triggers ZERO TrainingPeaks MCP calls.
    ctx = runner.ctx()
    runner.tp_calls.clear()
    probe = _stage(_fresh(ctx), [{"help": True}])
    assert probe["staged"] == 0 and runner.tp_calls == []

    # 3. Stale/guessed workout_id on a single-Run day resolves cleanly to the real workout_id in 1 call,
    #    and `w90"` / `w2'` build explicit "Walk" rest steps.
    real_tue_id = next(w["id"] for w in runner.workouts if w["date"] == "2026-11-03" and w["sport"] == "Run")
    runner.tp_calls.clear()
    res = _stage_with(
        _fresh(ctx),
        [
            {
                "date_str": "2026-11-03",
                "workout_id": "3924745996",  # stale/guessed ID not in TP
                "title": "Intervals 6x400m (Walk Recovery)",
                "code": 'I 6x400 @4:10-4:15 w90"',
            },
            {
                "date_str": "2026-11-10",
                "title": "Intervals 6x600m (Walk Recovery)",
                "code": "I 6x600 @4:10-4:15 w2'",
            },
        ],
        "Widened target band to 4:10-4:15/km with walk recovery.",
    )
    assert res["staged"] == 2 and "not_found" not in res and ctx.actions.skip_summarization is True
    staged = {c["date"][:10]: c for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]}
    assert staged["2026-11-03"]["action"] == "update" and staged["2026-11-03"]["workout_id"] == real_tue_id
    assert "1:30 walk" in staged["2026-11-03"]["structure_summary"]
    assert "2' walk" in staged["2026-11-10"]["structure_summary"]
    rep_steps = staged["2026-11-03"]["structured_workout"]["structure"][2]["steps"]
    assert rep_steps[1]["name"] == "Walk" and rep_steps[1]["intensityClass"] == "rest"

    # 4. If a genuine `not_found` happens on an empty date, the session TP cache stays warm (`0` TP calls on retry).
    ctx_retry = runner.ctx()
    ctx_retry.session.id = "session-retry"
    ctx_retry.invocation_id = "inv-not-found"
    first = _stage(
        ctx_retry,
        [
            {"date_str": "2026-11-03", "code": "E 8"},
            {"date_str": "2026-11-09", "workout_id": "missing-id"},  # empty Sunday, no code -> strict not_found
        ],
    )
    assert first["not_found"]
    runner.tp_calls.clear()
    ctx_retry.actions.skip_summarization, ctx_retry.ui_widgets = None, []
    second = _stage(ctx_retry, [{"date_str": "2026-11-03", "code": "E 8"}])
    assert second["staged"] == 1 and runner.tp_calls == []


def test_universal_step_tree_unrolls_nested_sets_parses_string_lengths_and_handles_standing_and_zone_paces(runner):
    ctx = runner.ctx()
    # 2 sets of (4 x (400m @ 4:10-4:15 / 30 sec walk) + 3 min standing rest between sets), plus zone-named WU/CD.
    nested_sets_and_ladder = [
        {
            "date_str": "2026-11-03",
            "title": "2x(4x400m) Track Sets",
            "structure": {
                "steps": [
                    {"name": "Warm up", "intensityClass": "warmUp", "duration": "20 min", "pace": "E"},
                    {
                        "type": "repetition",
                        "reps": 2,
                        "steps": [
                            {
                                "type": "repetition",
                                "reps": 4,
                                "steps": [
                                    {"name": "400m rep", "intensityClass": "active", "distance": "400 meters", "pace": "4:10-4:15"},
                                    {"name": "Walk recovery", "intensityClass": "rest", "duration": "30 sec"},
                                ],
                            },
                            {"name": "Standing set rest", "intensityClass": "rest", "duration": "3 min"},
                        ],
                    },
                    {"name": "Cool down", "intensityClass": "coolDown", "duration": "10 mins", "pace": "@R"},
                ]
            },
        },
        {
            "date_str": "2026-11-10",
            "title": "Pyramid Ladder",
            "structure": {
                "steps": [
                    {"name": "Warm up", "intensityClass": "warmUp", "duration": "15'"},
                    {"name": "400m", "intensityClass": "active", "distance": "400m", "pace": "@I"},
                    {"name": "Float", "intensityClass": "rest", "distance": "200m"},
                    {"name": "800m", "intensityClass": "active", "distance": "800m", "pace": "@T"},
                    {"name": "Walk", "intensityClass": "rest", "duration": "1:30"},
                    {"name": "400m", "intensityClass": "active", "distance": "400m", "pace": "@I"},
                    {"name": "Cool down", "intensityClass": "coolDown", "duration": "10'"},
                ]
            },
        },
    ]
    res = _stage(_fresh(ctx), nested_sets_and_ladder)
    assert res["staged"] == 2 and "needs_structure" not in res and ctx.actions.skip_summarization is True
    staged = {c["date"][:10]: c for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]}

    track_sets = staged["2026-11-03"]
    # Standing rest contributes 0 m (not None) so distance_km and tss_planned compute cleanly, and nested sets unrolled!
    assert track_sets["distance_km"] is not None and track_sets["tss_planned"] is not None
    assert '30" walk' in track_sets["structure_summary"] and "3' stand" in track_sets["structure_summary"]
    from running_coach.shared.workout_builder import restore_geometry

    native = restore_geometry(track_sets["structured_workout"], track_sets.get("builder_thr"))  # as written to TP
    begins = [b["begin"] for b in native["structure"]]
    assert begins == sorted(begins) and len(set(begins)) >= 5  # distinct cumulative geometry per unrolled set

    ladder = staged["2026-11-10"]
    assert "200 m float" in ladder["structure_summary"] and "1:30 walk" in ladder["structure_summary"]


def test_localized_step_names_in_any_language_preserve_exact_walk_float_and_stand_bands(runner):
    ctx = runner.ctx()
    multilingual_structure = {
        "steps": [
            {"name": "Inlopen", "intensityClass": "warmUp", "duration": "15'", "pace": "WU"},
            {
                "type": "repetition",
                "reps": 4,
                "steps": [
                    {"name": "Intervalle", "intensityClass": "active", "distance": "600m", "pace": "4:10-4:15"},
                    {"name": "Wandelpauze", "intensityClass": "rest", "duration": "60s", "pace": "WALK"},
                    {"name": "ウォーク後の流し", "intensityClass": "rest", "distance": "100m", "pace": "FLOAT"},
                ],
            },
            {"name": "Repos passif", "intensityClass": "rest", "duration": "90s", "pace": "STAND"},
            {"name": "Uitlopen", "intensityClass": "coolDown", "duration": "10'", "pace": "R"},
        ]
    }
    res = _stage(
        _fresh(ctx),
        [
            {
                "date_str": "2026-11-03",
                "title": "Intervaltraining 4x600m",
                "structure": multilingual_structure,
            }
        ],
    )
    assert res["staged"] == 1 and "needs_structure" not in res
    (staged,) = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    summary = staged["structure_summary"]
    assert "1' walk" in summary and "100 m float" in summary and "1:30 stand" in summary
    assert staged["distance_km"] is not None and staged["tss_planned"] is not None


def test_trace_07b91b2e_stride_staging_unapplied_revert_drop_and_canonical_titles(runner):
    from running_coach.features.workout_creator.stage_workout_changes_tool import stage_workout_changes_tool

    # Docstring advertises canonical `E (+strides)` upfront without cryptic `st60"` and stays lean.
    doc = stage_workout_changes_tool.description or ""
    assert "E (+strides)" in doc and 'st60"' not in doc and len(doc) <= 615

    # Seed the exact January 2027 calendar from trace 07b91b2e.
    runner.workouts.extend([
        {"id": "thu-1231", "date": "2026-12-31", "sport": "Run", "title": "Easy Run 8 km", "type": "planned", "distance_planned_km": 8.0, "duration_planned": 0.85, "tss_planned": 52.0},
        {"id": "sat-0102", "date": "2027-01-02", "sport": "Run", "title": "7k Easy Run", "type": "planned", "distance_planned_km": 7.0, "duration_planned": 0.73, "tss_planned": 46.0},
        {"id": "thu-0107", "date": "2027-01-07", "sport": "Run", "title": "10km Easy Run (HR <135)", "type": "planned", "distance_planned_km": 10.0, "duration_planned": 1.05, "tss_planned": 65.0},
        {"id": "sat-0109", "date": "2027-01-09", "sport": "Run", "title": "7k Easy Run", "type": "planned", "distance_planned_km": 7.0, "duration_planned": 0.73, "tss_planned": 46.0},
        {"id": "thu-0114", "date": "2027-01-14", "sport": "Run", "title": "10km Easy Run (HR <135)", "type": "planned", "distance_planned_km": 10.0, "duration_planned": 1.05, "tss_planned": 65.0},
        {"id": "sat-0116", "date": "2027-01-16", "sport": "Run", "title": "8k Easy Run", "type": "planned", "distance_planned_km": 8.0, "duration_planned": 0.85, "tss_planned": 52.0},
        {"id": "thu-0121", "date": "2027-01-21", "sport": "Run", "title": "10km Easy Run (HR <135)", "type": "planned", "distance_planned_km": 10.0, "duration_planned": 1.05, "tss_planned": 65.0},
        {"id": "sat-0123", "date": "2027-01-23", "sport": "Run", "title": "8k Easy Run", "type": "planned", "distance_planned_km": 8.0, "duration_planned": 0.85, "tss_planned": 52.0},
        {"id": "thu-0128", "date": "2027-01-28", "sport": "Run", "title": "10km Easy Run (HR <135)", "type": "planned", "distance_planned_km": 10.0, "duration_planned": 1.05, "tss_planned": 65.0},
        {"id": "fri-0129-str", "date": "2027-01-29", "sport": "Strength", "title": "Strength: full body", "type": "planned", "duration_planned": 0.5, "tss_planned": 21.0},
    ])
    ctx = runner.ctx()

    # Turn A: Stage Saturday strides + delete Friday strength in 1 call (zero tp_get_workout fetches).
    runner.tp_calls.clear()
    first = _stage_with(
        _fresh(ctx),
        [
            "2027-01-02: E 7 +strides",
            "2027-01-09: E 7k + 6x20s strides",
            {"date_str": "2027-01-16", "code": "E 8", "strides": 6},
            "2027-01-23: E 8 +strides",
            "2027-01-29: delete strength",
        ],
        "Added strides to January Saturday easy runs and dropped Jan 29 strength.",
    )
    assert first["staged"] == 5 and ctx.actions.skip_summarization is True
    assert "tp_get_workout" not in [n for n, _ in runner.tp_calls]
    sat_staged = [c for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"] if c.get("sport") == "Run"]
    assert [c["title"] for c in sat_staged] == [
        "Easy Run 7 km + strides",
        "Easy Run 7 km + strides",
        "Easy Run 8 km + strides",
        "Easy Run 8 km + strides",
    ]
    assert all(c.get("strides_added") == "added" for c in sat_staged)

    # Turn B: Runner says "Thursday is better" -> even if coach passes mixed raw `structure` titles AND
    # explicit Saturday "E 7k"/"E 8k" reverts, Saturdays are stripped and Thursday titles are canonical!
    stride_structure_10k = {
        "steps": [
            {"name": "Easy Run (HR <135)", "intensityClass": "active", "distance_m": 10000, "pace": "5:48-6:20"},
            {
                "type": "repetition",
                "reps": 6,
                "steps": [
                    {"name": "Stride", "intensityClass": "active", "duration_seconds": 20, "pace": "3:45-4:00"},
                    {"name": "Recovery jog/walk", "intensityClass": "rest", "duration_seconds": 60, "pace": "6:00-7:00"},
                ],
            },
        ]
    }
    second = _stage_with(
        _fresh(ctx),
        [
            "2026-12-31: E 8 + 6x20s strides",
            {"date_str": "2027-01-07", "title": "10km Easy Run (HR <135) + 6x20s Strides", "structure": stride_structure_10k},
            {"date_str": "2027-01-14", "title": "Easy Run 10 km + 6x20s Strides", "structure": stride_structure_10k},
            "2027-01-21: E 10 +strides",
            "2027-01-28: E 10 +strides",
            "2027-01-02: E 7k",
            "2027-01-09: E 7k",
            "2027-01-16: E 8k",
            "2027-01-23: E 8k",
            "2027-01-29: delete strength",
        ],
        "Moved strides to Thursday easy runs on fresher legs.",
    )
    assert second["reverted_untouched"] == ["2027-01-02", "2027-01-09", "2027-01-16", "2027-01-23"]
    assert second["staged"] == 6
    revised = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert [c["date"][:10] for c in revised] == [
        "2026-12-31", "2027-01-07", "2027-01-14", "2027-01-21", "2027-01-28", "2027-01-29",
    ]
    thu_runs = [c for c in revised if c.get("sport") == "Run"]
    assert [c["title"] for c in thu_runs] == [
        "Easy Run 8 km + strides",
        "Easy Run 10 km + strides",
        "Easy Run 10 km + strides",
        "Easy Run 10 km + strides",
        "Easy Run 10 km + strides",
    ]


def test_trace_2581f1_and_cc55a4_first_try_staging_and_lean_errors(runner):
    from running_coach.features.workout_creator.stage_workout_changes_tool import _compact_needs_structure

    ctx = runner.ctx()
    # Trace 2581f1#02: @H1-H2 on easy runs and @R after stride length succeed on the first call,
    # preserving 6x20s + 40s walk instead of downgrading to default 4x20s jog.
    ok = _stage_with(
        _fresh(ctx),
        [
            "2026-12-30: E 10k @H1-H2",
            "2027-01-06: E 8.5k @H1-H2",
            '2027-01-07: E 6k @5:48-6:20 +strides 6x20"@R w40"',
        ],
        "Adjusted easy runs and added strides.",
    )
    assert ok["staged"] == 3 and "needs_structure" not in ok
    by_date = {c["date"][:10]: c for c in ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]}
    stride_summary = by_date["2027-01-07"]["structure_summary"]
    assert "6×" in stride_summary and '20"' in stride_summary and '40" walk' in stride_summary

    # Pure invalid-code error omits the verbose fallback JSON structure schema and redundant keys.
    code_err = _stage(_fresh(ctx, "text"), ["2026-12-30: E 10 @Z9"])
    assert code_err["staged"] == 0
    assert "Fallback `structure` schema" not in code_err["message"]
    (code_need,) = code_err["needs_structure"]
    assert code_need["why"].startswith("invalid code ")
    assert "reason" not in code_need and "current_structure" not in code_need

    # Trace cc55a4#07: non-JSON `structure` string includes the fallback JSON schema hint and omits null keys.
    struct_err = _stage(
        _fresh(ctx, "text"),
        [{"date_str": "2027-05-23", "title": "Spring 15K", "structure": "RACE 15k 4k@5:35-5:55, 5k@4:35-4:38"}],
    )
    assert struct_err["staged"] == 0
    assert "Fallback `structure` schema" in struct_err["message"]
    (struct_need,) = struct_err["needs_structure"]
    assert "reason" not in struct_need and "current_structure" not in struct_need

    # Paced/segmented parentheticals are rejected (never flattened to 1 easy step) and include the JSON schema hint.
    paren_err = _stage(
        _fresh(ctx, "text"),
        ["2027-05-23: L 21km (4km E + 5km @4:35-4:38 + 10km @4:26-4:28 + 2km E)"],
    )
    assert paren_err["staged"] == 0
    assert "Fallback `structure` schema" in paren_err["message"]
    (paren_need,) = paren_err["needs_structure"]
    assert paren_need["why"].startswith("invalid code ") and "`structure`" in paren_need["why"]

    # Easy HR-cap tags stage cleanly on the first try.
    hr_cap_ok = _stage_with(
        _fresh(ctx),
        ["2026-12-30: E 10km @<135bpm", "2027-01-06: E 10km @HR<135"],
        "Kept easy runs aerobic.",
    )
    assert hr_cap_ok["staged"] == 2 and "needs_structure" not in hr_cap_ok

    # Non-null current_structure is preserved so the coach can copy untouched blocks verbatim.
    kept = _compact_needs_structure([
        {"reason": "needs_structure", "why": "missing", "date_str": "2027-01-05", "current_structure": {"steps": []}},
    ])
    assert kept == [{"why": "missing", "date_str": "2027-01-05", "current_structure": {"steps": []}}]



# ------------------------------------------------------------------------------
# Review regressions (B1, B2, B3)
# ------------------------------------------------------------------------------

def test_staging_never_diffs_against_an_unreadable_calendar(runner):
    """B1: with tp_get_workouts failing, a date-matched update must not silently become a create."""
    from running_coach.shared.workout_upsert import CALENDAR_UNAVAILABLE_TEXT

    runner.failing_tools.add("tp_get_workouts")
    ctx = runner.ctx()
    result = _stage(_fresh(ctx), [CHANGES[0]])
    assert result["staged"] == 0 and result.get("reason") == "calendar_unavailable"
    assert STAGED_CHANGES_STATE_KEY not in ctx.state
    assert ctx.reply_text() == CALENDAR_UNAVAILABLE_TEXT and ctx.actions.skip_summarization is True

    # Same for a race event when tp_get_events fails (the event would otherwise be created twice).
    runner.failing_tools = {"tp_get_events"}
    ev_ctx = runner.ctx()
    ev = _stage(_fresh(ev_ctx), ["2026-11-21: event B RunningRoad 10k Turkey Trot | goal=42:30"])
    assert ev["staged"] == 0 and STAGED_CHANGES_STATE_KEY not in ev_ctx.state
    assert ev_ctx.reply_text() == CALENDAR_UNAVAILABLE_TEXT

    # Readable again: the same change resolves to the planned workout (update, not create).
    runner.failing_tools.clear()
    ok_ctx = runner.ctx()
    assert _stage(_fresh(ok_ctx), [CHANGES[0]])["staged"] == 1
    (change,) = ok_ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert change["action"] == "update" and change["workout_id"]


def test_staged_state_keeps_builders_without_derived_geometry_and_apply_restores_it(runner):
    """B3: the chart polyline and block begin/end are derived data; state keeps the steps only (was 4.7 KB)."""
    ctx = runner.ctx()
    _stage(_fresh(ctx), CHANGES)
    staged = ctx.state[STAGED_CHANGES_STATE_KEY]
    builders = [c["structured_workout"] for c in staged["changes"] if c.get("structured_workout")]
    assert len(builders) == 2 and all("polyline" not in b for b in builders)
    assert all("begin" not in block for b in builders for block in b["structure"])
    assert len(json.dumps(staged)) < 3700

    asyncio.run(apply_staged_changes(_fresh(ctx)))
    written = [kw["structured_workout"] for name, kw in runner.tp_calls
               if name in ("tp_create_workout", "tp_update_workout") and kw.get("structured_workout")]
    assert len(written) == 2
    for native in written:  # TrainingPeaks still gets the full builder (geometry recomputed at write time)
        assert native["polyline"] and all({"begin", "end"} <= block.keys() for block in native["structure"])
        assert native["structure"][-1]["end"] > 0


def test_resume_after_an_ambiguous_create_timeout_never_duplicates_the_workout(runner, monkeypatch):
    """B2: TrainingPeaks saved the create but the call errored; Resume re-reads the day and skips it."""
    orig_run_tp = runner.run_tp_tool
    timeouts = {"left": 1}

    async def saved_then_timed_out(tool_context, name: str, **kw):
        if name == "tp_create_workout" and timeouts["left"]:
            timeouts["left"] -= 1
            runner.workouts.append({"id": "w-saved", "date": kw["date"][:10], "start_time": kw["date"],
                                    "title": kw["title"], "sport": kw["sport"], "type": "planned"})
            raise TimeoutError("tp_create_workout timed out")
        return await orig_run_tp(tool_context, name, **kw)

    monkeypatch.setattr(tp_calls, "run_tp_tool", saved_then_timed_out)
    ctx = runner.ctx()
    _stage(_fresh(ctx), ["2026-11-04: E 6 +create", "2026-11-03: T 4x2k r2'"])
    first = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx))))
    assert first["partial"] is True and first["remaining"] == 1
    (left,) = ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]
    assert left["action"] == "create"

    runner.tp_calls.clear()
    resumed = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx))))
    names = [n for n, _ in runner.tp_calls]
    assert "tp_create_workout" not in names and names == ["tp_get_workouts"]  # one fresh (uncached) read
    assert resumed["success"] is True and resumed["remaining"] == 0
    assert sum(1 for w in runner.workouts if w["date"] == "2026-11-04" and w["sport"] == "Run") == 1
    assert ctx.state[STAGED_CHANGES_STATE_KEY] is None
    assert ctx.reply_text().startswith("✅ **TrainingPeaks updated:**")


def test_resume_refuses_when_the_calendar_cannot_be_reread_and_concurrent_applies_are_refused(runner):
    from running_coach.features.workout_creator import apply_staged_changes_tool
    from running_coach.shared.workout_upsert import CALENDAR_UNAVAILABLE_TEXT

    ctx = runner.ctx()
    _stage(_fresh(ctx), ["2026-11-04: E 6 +create"])
    runner.failing_tools = {"tp_create_workout"}
    asyncio.run(apply_staged_changes(_fresh(ctx)))
    assert len(ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]) == 1

    runner.failing_tools = {"tp_get_workouts"}
    runner.tp_calls.clear()
    refused = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx))))
    assert refused == {"success": False, "reason": "calendar_unavailable"}
    assert ctx.reply_text() == CALENDAR_UNAVAILABLE_TEXT and _writes(runner) == []
    assert len(ctx.state[STAGED_CHANGES_STATE_KEY]["changes"]) == 1  # still staged for the next Resume

    # A second apply of the same staged set while the first is still writing is refused (two tabs).
    staged_id = ctx.state[STAGED_CHANGES_STATE_KEY]["staged_id"]
    apply_staged_changes_tool._APPLYING.add(staged_id)
    try:
        busy = json.loads(asyncio.run(apply_staged_changes(_fresh(ctx), staged_id=staged_id)))
    finally:
        apply_staged_changes_tool._APPLYING.discard(staged_id)
    assert busy == {"success": False, "reason": "already_applying"}
    assert ctx.reply_text() == apply_staged_changes_tool.ALREADY_APPLYING_TEXT
