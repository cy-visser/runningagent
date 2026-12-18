"""Behavioural tests for unified `get_schedule` (1-6w calendar view + single-day workout builder details) and TP cache."""

import asyncio
import json
from typing import AsyncGenerator

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from running_coach.agent import app
from running_coach.coach.coaching.coaching_agent import coaching_agent
from running_coach.features.plan_audit.helpers.web_report import AUDIT_REPORT_STATE_KEY
from running_coach.features.schedule_lookup.get_schedule_tool import MAX_SCHEDULE_DAYS, get_schedule
from running_coach.features.workout_creator.apply_staged_changes_tool import apply_staged_changes
from running_coach.features.workout_creator.stage_workout_changes_tool import stage_workout_changes
from running_coach.shared.session_codes.pace_zones import resolve_zones
from running_coach.shared.session_codes.session_codes import build_session
from running_coach.shared.session_state import AUTH_EMAIL_STATE_KEY, SCHEDULE_DATA_STATE_KEY
from running_coach.shared.weekly_buckets import compact_prescription
from running_coach.tests.fakes import EMAIL, PLAN_PROFILE, SETTINGS, TODAY, envelope


def test_get_schedule_defaults_to_current_iso_week_includes_dup_ids_and_opens_no_report_card(runner):
    runner.workouts.extend([
        {
            "id": "w_am",
            "date": "2026-11-01",
            "start_time": "2026-11-01T08:00:00",
            "title": "Morning Shakeout",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 6.0,
            "duration_planned": 0.55,
            "tss_planned": 36.0,
        },
        {
            "id": "w_pm",
            "date": "2026-11-01",
            "start_time": "2026-11-01T17:00:00",
            "title": "Evening Easy",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 5.0,
            "duration_planned": 0.45,
            "tss_planned": 30.0,
        },
    ])
    ctx = runner.ctx()
    runner.tp_calls.clear()

    out = asyncio.run(get_schedule(ctx))
    assert out.startswith("### Schedule (2026-10-26 – 2026-11-01)")
    assert "[w_am]" in out and "[w_pm]" in out
    assert "Work trip to Berlin | Hotel gym available" in out
    assert AUDIT_REPORT_STATE_KEY not in ctx.state
    sched = ctx.state.get(SCHEDULE_DATA_STATE_KEY)
    assert sched and sched["window"] == {"start": "2026-10-26", "end": "2026-11-01"}
    sun_runs = [s for s in sched["weeks"][0]["sessions"] if s["date"] == "2026-11-01"]
    assert [(s["title"], s["time"]) for s in sun_runs] == [
        ("Morning Shakeout", "08:00"),
        ("Evening Easy", "17:00"),
    ]
    assert sorted(name for name, _ in runner.tp_calls) == ["tp_get_workouts", "tp_list_notes"]


def test_get_schedule_clamps_long_windows_and_surfaces_tp_outage_cleanly(runner):
    ctx = runner.ctx()
    clamped = asyncio.run(get_schedule(ctx, start_date="2026-11-02", end_date="2027-03-01"))
    assert f"Capped to {MAX_SCHEDULE_DAYS} days ending 2026-12-13" in clamped

    runner.failing_tools.add("tp_get_workouts")
    err = asyncio.run(get_schedule(ctx, start_date="2026-11-02", end_date="2026-11-08"))
    assert err.startswith("Error: Could not load TrainingPeaks workouts")
    assert "do NOT tell the runner the calendar is empty" in err


def test_get_schedule_handles_both_weekly_view_and_single_day_builder_steps(runner):
    assert compact_prescription(
        "6 km Easy Recovery Run in Zone 2 (<146 bpm, pace 5:30-5:45/km). Keeps intensity strictly low."
    ) == "<146 bpm, 5:30-5:45/km"

    built_iv = build_session('I 6x400 @4:12-4:14 r90"', resolve_zones(envelope(SETTINGS), PLAN_PROFILE, TODAY))
    runner.workouts.extend([
        {
            "id": "w_iv_tue",
            "date": "2026-12-01",
            "start_time": "2026-12-01T07:00:00",
            "title": "Intervals 6x400m",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": built_iv["distance_km"],
            "duration_planned": built_iv["duration_minutes"] / 60.0,
            "tss_planned": built_iv["tss_planned"],
            "description": built_iv["description"],
            "structured_workout": built_iv["structured_workout"],
        },
        {
            "id": "w_sc_tue",
            "date": "2026-12-01",
            "start_time": "2026-12-01T18:00:00",
            "title": "Heavy Machine & Unilateral S&C",
            "sport": "Strength",
            "type": "planned",
            "duration_planned": 0.75,
            "tss_planned": 25.0,
            "description": "Main: Back squat 4x5 · Deadlift 3x5\nPlan code: S 45' heavy-lower",
        },
        {
            "id": "w_ext_fri",
            "date": "2026-12-04",
            "start_time": "2026-12-04T07:00:00",
            "title": "External Coach Tempo",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 10.0,
            "duration_planned": 0.85,
            "tss_planned": 72.0,
            "description": "",
        },
    ])
    ctx = runner.ctx()
    runner.tp_calls.clear()

    # 1. Multi-day window -> compact weekly schedule + UI schedule_data (Plan code stripped; zero extra TP calls).
    week_out = asyncio.run(get_schedule(ctx, start_date="2026-11-30", end_date="2026-12-06"))
    assert "6× (400 m @" in week_out
    assert "Back squat 4x5 · Deadlift 3x5" in week_out
    assert "Plan code:" not in week_out
    assert "[w_ext_fri]" not in week_out
    assert sorted(name for name, _ in runner.tp_calls) == ["tp_get_workouts", "tp_list_notes"]
    sched_sessions = {
        (s["date"], s["sport"]): s for s in ctx.state[SCHEDULE_DATA_STATE_KEY]["weeks"][0]["sessions"]
    }
    iv_desc = sched_sessions[("2026-12-01", "Run")]["description"]
    assert iv_desc and "6× (400 m @" in iv_desc and "Plan code:" not in iv_desc
    assert sched_sessions[("2026-12-01", "Run")]["time"] == "07:00"
    sc_desc = sched_sessions[("2026-12-01", "Strength")]["description"]
    assert sc_desc == "Main: Back squat 4x5 · Deadlift 3x5"

    # 2. Single-day lookup (`start_date` alone) -> full builder steps, rest modes, [workout_id], and same-day S&C (no weekly schedule card).
    single_ctx = runner.ctx()
    tue_out = asyncio.run(get_schedule(single_ctx, start_date="2026-12-01"))
    assert SCHEDULE_DATA_STATE_KEY not in single_ctx.state
    assert tue_out.startswith("### Workout (2026-12-01, Tuesday)")
    assert "[w_iv_tue]" in tue_out
    assert "Warm up (warmUp): 15' @" in tue_out
    assert "1:30 Jog (rest) @" in tue_out
    assert "Also on 2026-12-01: Strength 'Heavy Machine & Unilateral S&C' [w_sc_tue]" in tue_out
    assert "Plan code:" not in tue_out


def test_session_tp_read_cache_deduplicates_across_schedule_day_and_staging_and_invalidates_on_apply(runner):
    runner.workouts.extend([
        {
            "id": "w_dec1",
            "date": "2026-12-01",
            "title": "Intervals 6x400m",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 8.1,
            "duration_planned": 0.75,
            "tss_planned": 68.0,
            "description": '15\' WU · 6× (400 m @ 4:12–4:14/km / 90" rec) · 10\' CD',
        },
        {
            "id": "w_dec11_ext",
            "date": "2026-12-11",
            "title": "External Tempo",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 10.0,
            "duration_planned": 0.85,
            "tss_planned": 72.0,
            "description": "",
        },
    ])
    ctx = runner.ctx()
    ctx.session.id = "sess-6f2a"

    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-11-30", end_date="2026-12-06"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-11-30", "end_date": "2026-12-06"}
    ]

    # Overlapping window + single-day lookup fetches only uncovered 2026-12-07..2026-12-13 + w_dec11_ext detail.
    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-12-04", end_date="2026-12-13"))
    asyncio.run(get_schedule(ctx, start_date="2026-12-11"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-12-07", "end_date": "2026-12-13"}
    ]
    assert [kw["workout_id"] for n, kw in runner.tp_calls if n == "tp_get_workout"] == ["w_dec11_ext"]

    # Staging on cached day + settings -> 0 extra TP reads!
    runner.tp_calls.clear()
    staged_res = json.loads(
        asyncio.run(stage_workout_changes(ctx, ['2026-12-01: I 6x400 @4:10-4:15 w90"'], message="Walk rest."))
    )
    assert staged_res["staged"] == 1 and runner.tp_calls == []

    # Applying invalidates cache so refresh/subsequent read hits TP fresh.
    asyncio.run(apply_staged_changes(ctx))
    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-12-01", end_date="2026-12-07"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-12-01", "end_date": "2026-12-07"}
    ]


def test_multilingual_schedule_stage_and_explicit_refresh_keep_append_only_prefix(runner, monkeypatch):
    class MultilingualScheduleEditLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request.model_copy(deep=True))
            idx = len(self.requests)
            if idx == 1:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="nl-gs", name="get_schedule", args={"start_date": "2026-11-02", "end_date": "2026-11-08"}
                    )),
                ]))
                return
            if idx == 2:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="nl-stage",
                        name="stage_workout_changes",
                        args={
                            "changes": ["2026-11-06 -> 2026-11-07: run"],
                            "message": "Vrijdagse duurloop verplaatst naar zaterdag.",
                        },
                    )),
                ]))
                return
            if idx == 3:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="ja-ref",
                        name="get_schedule",
                        args={"start_date": "2026-11-02", "end_date": "2026-11-08", "refresh": True},
                    )),
                ]))
                return
            yield LlmResponse(content=types.Content(role="model", parts=[
                types.Part(text="最新のスケジュールを再読み込みしました。")
            ]))

    llm = MultilingualScheduleEditLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")

        async def turn(text: str):
            return [
                ev
                async for ev in r.run_async(
                    user_id="web_runner",
                    session_id=session.id,
                    state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
                    new_message=types.Content(role="user", parts=[types.Part(text=text)]),
                )
            ]

        e_nl = await turn("Bekijk mijn schema voor volgende week en verplaats mijn vrijdagloop naar zaterdag")
        runner.tp_calls.clear()
        e_ja = await turn("カレンダーを最新の状態に更新して")
        s = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return e_nl, e_ja, s

    e_nl, e_ja, s = asyncio.run(scenario())
    nl_calls = [p.function_call.name for e in e_nl if e.content for p in e.content.parts or [] if p.function_call]
    assert nl_calls == ["get_schedule", "stage_workout_changes"]
    assert s.state["staged_workout_changes"]["changes"][0]["date"] == "2026-11-07"
    assert s.state[SCHEDULE_DATA_STATE_KEY]["window"] == {"start": "2026-11-02", "end": "2026-11-08"}
    assert "tp_get_workouts" in {n for n, _ in runner.tp_calls}
    assert not [e for e in e_ja if e.error_code or e.error_message]
    # Append-only prefix invariant across all 4 LLM calls:
    assert llm.requests[0].config.system_instruction == llm.requests[3].config.system_instruction
    assert llm.requests[0].config.tools == llm.requests[3].config.tools
    assert llm.requests[1].contents[:1] == llm.requests[0].contents


def test_get_schedule_clamps_partial_week_header_and_keeps_completed_in_full_week(runner):
    runner.workouts.extend([
        {
            "id": "w_tue_done",
            "date": "2026-12-08",
            "sport": "Run",
            "title": "Intervals 6x600m",
            "distance_actual_km": 9.0,
            "duration_actual": 0.84,
            "tss_actual": 72,
            "completed": True,
        },
        {
            "id": "w_wed_done",
            "date": "2026-12-09",
            "sport": "Run",
            "title": "Easy Run 6 km",
            "distance_actual_km": 6.3,
            "duration_actual": 0.67,
            "tss_actual": 38,
            "completed": True,
        },
        {
            "id": "w_thu_plan",
            "date": "2026-12-10",
            "sport": "Run",
            "title": "Easy Run 6 km",
            "distance_planned_km": 6.0,
            "duration_planned": 0.6,
            "tss_planned": 40,
            "completed": False,
        },
    ])

    partial_ctx = runner.ctx()
    partial_out = asyncio.run(get_schedule(partial_ctx, start_date="2026-12-10", end_date="2026-12-13"))
    assert "**2026-12-10 – Dec 13**" in partial_out
    assert "2026-12-07" not in partial_out
    partial_sched = partial_ctx.state[SCHEDULE_DATA_STATE_KEY]
    assert partial_sched["window"] == {"start": "2026-12-10", "end": "2026-12-13"}
    assert [s["date"] for s in partial_sched["weeks"][0]["sessions"]] == ["2026-12-10"]

    full_ctx = runner.ctx()
    full_out = asyncio.run(get_schedule(full_ctx, start_date="2026-12-07", end_date="2026-12-13"))
    assert "**2026-12-07 – Dec 13**" in full_out
    full_sched = full_ctx.state[SCHEDULE_DATA_STATE_KEY]
    assert full_sched["window"] == {"start": "2026-12-07", "end": "2026-12-13"}
    assert [(s["date"], s["completed"]) for s in full_sched["weeks"][0]["sessions"]] == [
        ("2026-12-08", True),
        ("2026-12-09", True),
        ("2026-12-10", False),
    ]


def test_get_schedule_suppresses_past_only_card_when_paired_with_other_tools(runner):
    from google.adk.events.event import Event

    def ctx_with_calls(*names: str):
        ctx = runner.ctx()
        ctx.agent_name = "coaching_agent"
        ctx.session.events = [
            Event(
                invocation_id=ctx.invocation_id,
                author="coaching_agent",
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(function_call=types.FunctionCall(id=f"c{i}", name=name, args={}))
                        for i, name in enumerate(names)
                    ],
                ),
            )
        ]
        return ctx

    # Standalone past-only week -> card emitted.
    solo = ctx_with_calls("get_schedule")
    asyncio.run(get_schedule(solo, start_date="2026-10-19", end_date="2026-10-25"))
    assert SCHEDULE_DATA_STATE_KEY in solo.state

    # Past-only week paired only with get_weather -> card still emitted.
    with_wx = ctx_with_calls("get_schedule", "get_weather")
    asyncio.run(get_schedule(with_wx, start_date="2026-10-19", end_date="2026-10-25"))
    assert SCHEDULE_DATA_STATE_KEY in with_wx.state

    # Past-only week paired with another get_schedule (e.g. tomorrow) or analyze_workout -> suppressed.
    for pair in (("get_schedule", "get_schedule"), ("get_schedule", "analyze_workout")):
        paired = ctx_with_calls(*pair)
        out = asyncio.run(get_schedule(paired, start_date="2026-10-19", end_date="2026-10-25"))
        assert out.startswith("### Schedule (2026-10-19 – 2026-10-25)")
        assert SCHEDULE_DATA_STATE_KEY not in paired.state

    # Current/future week paired with analyze_workout -> card still emitted.
    upcoming = ctx_with_calls("get_schedule", "analyze_workout")
    asyncio.run(get_schedule(upcoming, start_date="2026-10-26", end_date="2026-11-01"))
    assert SCHEDULE_DATA_STATE_KEY in upcoming.state


def test_get_schedule_strips_generic_easy_prose_and_dedups_repeated_prescriptions(runner):
    assert compact_prescription("11 km easy aerobic run in Zone 2.") is None
    assert compact_prescription("10km Zone 2 Easy Aerobic Run") is None
    assert compact_prescription(
        "Easy aerobic recovery run between Tuesday's VO2max intervals and Friday's threshold session."
    ) is None
    assert compact_prescription("Easy Z1/Z2 recovery run (5:30-6:00/km).") == "5:30-6:00/km"
    assert compact_prescription(
        "Easy aerobic run. Keep heart rate strictly below 135 bpm. Conversational pace."
    ) == "HR <135 bpm"
    assert compact_prescription("Easy aerobic run keeping 130-140 bpm.") == "Easy aerobic run keeping 130-140 bpm."
    assert "5x20s" in (compact_prescription("11km easy aerobic run in Zone 2 finishing with 5x20s strides.") or "")

    sc_desc = "Lower-body and core heavy strength training: 3x12 hip thrust, 3x12 calf press, 3x12 adductors."
    runner.workouts.extend([
        {
            "id": "w_sc_1", "date": "2027-04-07", "sport": "Strength", "title": "General S&C Work",
            "type": "planned", "duration_planned": 0.75, "tss_planned": 25.0, "description": sc_desc,
        },
        {
            "id": "w_e_hr_in_title", "date": "2027-04-08", "sport": "Run", "title": "10km Easy Run (HR <135)",
            "type": "planned", "distance_planned_km": 10.0, "tss_planned": 60.0,
            "description": "Easy aerobic run. Keep heart rate strictly below 135 bpm. Conversational pace.",
        },
        {
            "id": "w_e_hr_missing", "date": "2027-04-09", "sport": "Run", "title": "Easy Run 10 km + 6x20s Strides",
            "type": "planned", "distance_planned_km": 11.4, "tss_planned": 68.0,
            "description": "Easy aerobic run, keep HR <135 bpm.",
        },
        {
            "id": "w_e_str_dup", "date": "2027-04-10", "sport": "Run", "title": "11km Easy Run + Strides",
            "type": "planned", "distance_planned_km": 11.0, "tss_planned": 65.0,
            "description": "11 km easy run with strides.",
        },
        {
            "id": "w_e_str_keep", "date": "2027-04-11", "sport": "Run", "title": "11km Easy Run",
            "type": "planned", "distance_planned_km": 11.0, "tss_planned": 65.0,
            "description": "11 km easy run with strides.",
        },
        {
            "id": "w_sc_2", "date": "2027-04-14", "sport": "Strength", "title": "General S&C Work",
            "type": "planned", "duration_planned": 0.75, "tss_planned": 25.0, "description": sc_desc,
        },
        {
            "id": "w_sc_3", "date": "2027-04-15", "sport": "Strength", "title": "General S&C Work",
            "type": "planned", "duration_planned": 0.75, "tss_planned": 25.0, "description": sc_desc,
        },
    ])
    ctx = runner.ctx()
    out = asyncio.run(get_schedule(ctx, start_date="2027-04-05", end_date="2027-04-18"))
    assert out.count(sc_desc) == 1
    assert "Wed/Thu: Str 'General S&C Work' 45' (same)" in out
    assert "'10km Easy Run (HR <135)' (" not in out
    assert "'Easy Run 10 km + 6x20s Strides' 11.4km (HR <135 bpm)" in out
    assert "'11km Easy Run + Strides' (" not in out
    assert "'11km Easy Run' (11 km easy run with strides.)" in out

    # UI payload descriptions stay full-fidelity for repeated and stripped sessions.
    wk2_sessions = ctx.state[SCHEDULE_DATA_STATE_KEY]["weeks"][1]["sessions"]
    assert all(s["description"] == sc_desc for s in wk2_sessions if s["title"] == "General S&C Work")



def test_schedule_and_workout_analysis_pick_the_same_primary_session():
    """One shared ranking (sport tier, TSS, duration, then the earlier start) for both features."""
    from running_coach.shared.sports import select_primary_workout

    am = {"id": "am", "sport": "Run", "type": "completed", "tss_actual": 50, "duration_actual": 1.0,
          "start_time": "2026-10-20T07:00:00"}
    pm = {**am, "id": "pm", "start_time": "2026-10-20T18:00:00"}
    bike = {"id": "b", "sport": "Bike", "type": "completed", "tss_actual": 90, "duration_actual": 2.0}
    primary, others, matched = select_primary_workout([pm, bike, am])
    assert primary["id"] == "am" and {w["id"] for w in others} == {"pm", "b"} and matched
    assert select_primary_workout([pm, bike, am], "bike")[0]["id"] == "b"
    assert select_primary_workout([pm, am], "strength")[2] is False
