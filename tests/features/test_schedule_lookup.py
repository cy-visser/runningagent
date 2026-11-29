"""Behavioural tests for `get_schedule` (lightweight calendar peek), synthesis guard, and typed pre-dispatch."""

import asyncio
from datetime import date, datetime
from typing import AsyncGenerator

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from running_coach.agent import app
from running_coach.coach.coaching.coaching_agent import coaching_agent
from running_coach.coach.coaching.quick_actions import infer_typed_quick_action
from running_coach.features.plan_audit.helpers.web_report import AUDIT_REPORT_STATE_KEY
from running_coach.features.schedule_lookup.get_schedule_tool import MAX_SCHEDULE_DAYS, get_schedule
from running_coach.features.schedule_lookup.get_workout_tool import get_workout, get_workout_tool
from running_coach.shared.session_state import AUTH_EMAIL_STATE_KEY
from running_coach.tests.fakes import EMAIL


def test_get_schedule_defaults_to_current_iso_week_includes_dup_ids_and_opens_no_report_card(runner):
    # TODAY in fakes is Tue 2026-10-27 -> current ISO week is 2026-10-26..2026-11-01.
    # Add two planned runs on Sunday 2026-11-01 so duplicate-sport [workout_id] emission is exercised.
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
    # Only workouts + notes fetched (no tp_get_fitness, no prior-week fetch):
    assert sorted(name for name, _ in runner.tp_calls) == ["tp_get_workouts", "tp_list_notes"]
    for _, kw in runner.tp_calls:
        assert kw["start_date"] == "2026-10-26" and kw["end_date"] == "2026-11-01"


def test_get_schedule_clamps_long_windows_and_surfaces_tp_outage_cleanly(runner):
    ctx = runner.ctx()
    clamped = asyncio.run(get_schedule(ctx, start_date="2026-11-02", end_date="2027-03-01"))
    assert f"Capped to {MAX_SCHEDULE_DAYS} days ending 2026-12-13" in clamped

    runner.failing_tools.add("tp_get_workouts")
    err = asyncio.run(get_schedule(ctx, start_date="2026-11-02", end_date="2026-11-08"))
    assert err.startswith("Error: Could not load TrainingPeaks workouts")
    assert "do NOT tell the runner the calendar is empty" in err


def test_typed_schedule_peek_pre_dispatches_in_one_call_and_conversational_peek_guards_step2(runner, monkeypatch):
    today = date(2026, 11, 18)  # Wednesday -> Monday is 2026-11-16
    assert infer_typed_quick_action("Pull up this week", today) == {"skill": "schedule-lookup", "args": {}}
    assert infer_typed_quick_action("What's on my schedule next week?", today) == {
        "skill": "schedule-lookup",
        "args": {"start_date": "2026-11-23", "end_date": "2026-11-29"},
    }
    assert infer_typed_quick_action("Pull up the week of Dec 21", today) == {
        "skill": "schedule-lookup",
        "args": {"start_date": "2026-12-21", "end_date": "2026-12-27"},
    }
    assert infer_typed_quick_action("Show my schedule from Dec 14th to Dec 27th", today) == {
        "skill": "schedule-lookup",
        "args": {"start_date": "2026-12-14", "end_date": "2026-12-27"},
    }
    assert infer_typed_quick_action("Show my schedule between Dec 14th and Dec 27th", today) == {
        "skill": "schedule-lookup",
        "args": {"start_date": "2026-12-14", "end_date": "2026-12-27"},
    }
    # Conversational / multi-clause / mutation prompts stay on normal LLM routing:
    for non_match in (
        "Pull up this week and move Friday's tempo to Saturday",
        "I will be on a cruise between Dec 20th and Dec 26th. Can you pull up the week and lets see how we can organize the runs",
    ):
        assert infer_typed_quick_action(non_match, today) is None

    class ScheduleTestLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request)
            idx = len(self.requests)
            if idx == 2:
                # Conversational cruise prompt Call 1 -> routes to get_schedule (no load_skill)
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="gs-1",
                        name="get_schedule",
                        args={"start_date": "2026-10-26", "end_date": "2026-11-08"},
                    )),
                ]))
                return
            if idx == 3:
                # Conversational cruise prompt Call 2 -> synthesis guard drops stray tool call while keeping prefix!
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(text="Swap Sat Dec 19 easy and Sun Dec 20 long run."),
                    types.Part(function_call=types.FunctionCall(
                        id="stray", name="get_weather", args={"dates": ["2026-10-26"]},
                    )),
                ]))
                return
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Here is your week.")]))

    runner.now = datetime(2026, 10, 27, 9, 0, 0)
    llm = ScheduleTestLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")

        async def turn(text: str):
            evs = []
            async for ev in r.run_async(
                user_id="web_runner",
                session_id=session.id,
                state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
                new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            ):
                evs.append(ev)
            return evs

        e1 = await turn("Pull up this week")
        e2 = await turn(
            "I will be on a cruise between Oct 26th and Nov 7th. Can you pull up the week and lets see how we can organize the runs"
        )
        e3 = await turn("Pull up next week")
        return e1, e2, e3

    e1, e2, e3 = asyncio.run(scenario())
    # Turn 1 (fresh standalone peek): 1 LLM call, no load_skill, no audit report card, AND keeps full
    # (system_instruction + tools) prefix intact to warm the implicit prefix cache for Turn 2+!
    calls_1 = [p.function_call.name for e in e1 if e.content for p in e.content.parts or [] if p.function_call]
    assert calls_1 == ["get_schedule"]
    assert llm.requests[0].config.tools
    assert llm.requests[0].config.system_instruction == llm.requests[1].config.system_instruction
    assert llm.requests[0].config.tools == llm.requests[1].config.tools

    # Turn 2 (conversational 2-call peek): Call 2 keeps byte-identical system_instruction & tools as Call 1, drops stray get_weather!
    calls_2 = [p.function_call.name for e in e2 if e.content for p in e.content.parts or [] if p.function_call]
    assert calls_2 == ["get_schedule"]
    assert llm.requests[1].config.system_instruction == llm.requests[2].config.system_instruction
    assert llm.requests[1].config.tools == llm.requests[2].config.tools

    # Turn 3 (warm standalone peek): 1 LLM call AND keeps warm session prefix cache intact, while Turn 1's older get_schedule is stubbed!
    assert len(llm.requests) == 4
    assert llm.requests[3].config.system_instruction == llm.requests[2].config.system_instruction
    assert llm.requests[3].config.tools == llm.requests[2].config.tools
    earlier_sched_resps = [
        p.function_response.response
        for c in llm.requests[3].contents[:-1]
        for p in c.parts or []
        if p.function_response and p.function_response.name == "get_schedule"
    ]
    assert any("superseded: the latest Schedule output is further below" in str(r) for r in earlier_sched_resps)


def test_get_schedule_inlines_descriptions_and_blocks_redundant_second_turn_agenda_check(runner, monkeypatch):
    # 1. Coded Run + Strength descriptions from tp_get_workouts are inlined on <=14d checks with ZERO extra MCP calls.
    runner.workouts.extend([
        {
            "id": "w_iv_tue",
            "date": "2026-12-01",
            "start_time": "2026-12-01T07:00:00",
            "title": "Intervals 6x400m",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 8.1,
            "duration_planned": 0.75,
            "tss_planned": 68.0,
            "description": (
                '15\' WU · 4× (20" @ 3:45–3:55/km / 40" rec) · 6× (400 m @ 4:15–4:20/km / 2\' rec) · 10\' CD\n'
                "Hard but even reps; jog the recoveries.\n"
                "Plan code: I 6x400m @4:18 r2'"
            ),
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
            "description": (
                "Warm-up 8': easy cardio, then leg swings.\n"
                "Main: Back squat 4x5 · Deadlift 3x5 · Bulgarian split squat 3x6/leg\n"
                "Load: RPE 8 · rest 2-3'\n"
                "Plan code: S 45' heavy-lower"
            ),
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
    week_out = asyncio.run(get_schedule(ctx, start_date="2026-11-30", end_date="2026-12-06"))
    assert "6× (400 m @ 4:15–4:20/km / 2' rec)" in week_out
    assert "Back squat 4x5 · Deadlift 3x5" in week_out
    assert "Plan code:" not in week_out
    assert sorted(name for name, _ in runner.tp_calls) == ["tp_get_workouts", "tp_list_notes"]

    # 2. Single-workout inspection via dedicated `get_workout` fetches full builder steps + [workout_id] in one call.
    runner.tp_calls.clear()
    detail_out = asyncio.run(get_workout(ctx, date_str="2026-12-04"))
    assert detail_out.startswith("### Workout (2026-12-04, Friday)")
    assert "[w_ext_fri]" in detail_out
    assert "Steps:" in detail_out and "Warm up (warmUp):" in detail_out and "/km" in detail_out
    assert "tp_get_workout" in {name for name, _ in runner.tp_calls}

    # 3. End-to-end 2-turn conversation: Turn 1 checks week 2026-11-30..2026-12-06; if Turn 2 tries to re-check
    #    2026-12-01..2026-12-01, guard_report_tools skips TP completely (0 new TP calls) and keeps Turn 1's week intact!
    class TwoTurnTuesdayLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request)
            idx = len(self.requests)
            if idx == 1:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="gs-week", name="get_schedule", args={"start_date": "2026-11-30", "end_date": "2026-12-06"},
                    )),
                ]))
                return
            if idx == 2:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(text="Use 90s walking rest on Tuesday's 6x400m."),
                ]))
                return
            if idx == 3:
                # Turn 2 Call 1: model mistakenly tries to re-query Tuesday 2026-12-01 again.
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="gs-dup", name="get_schedule", args={"start_date": "2026-12-01", "end_date": "2026-12-01"},
                    )),
                ]))
                return
            yield LlmResponse(content=types.Content(role="model", parts=[
                types.Part(text="Tuesday currently has 2' jog recovery; let's change it to 90s walk."),
            ]))

    runner.now = datetime(2026, 11, 28, 9, 0, 0)
    llm = TwoTurnTuesdayLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def two_turns():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")

        async def turn(text: str):
            evs = []
            async for ev in r.run_async(
                user_id="web_runner",
                session_id=session.id,
                state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
                new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            ):
                evs.append(ev)
            return evs

        runner.tp_calls.clear()
        await turn("Next Tuesday I have my first interval in months. How should I do this one?")
        turn1_tp = list(runner.tp_calls)
        runner.tp_calls.clear()
        e_turn2 = await turn("Can you check the workout of next Tuesday whether it meets the recommendation")
        turn2_tp = list(runner.tp_calls)
        return turn1_tp, turn2_tp, e_turn2

    turn1_tp, turn2_tp, e_turn2 = asyncio.run(two_turns())
    assert sorted(name for name, _ in turn1_tp) == ["tp_get_workouts", "tp_list_notes"]
    assert turn2_tp == []  # TrainingPeaks agenda was NOT checked a second time!
    # Turn 1's full-week schedule stayed verbatim (NOT replaced by '[superseded: ...]') on Turn 2 Call 2:
    sched_resps_on_call4 = [
        str(p.function_response.response)
        for c in llm.requests[3].contents
        for p in c.parts or []
        if p.function_response and p.function_response.name == "get_schedule"
    ]
    assert any("### Schedule (2026-11-30 – 2026-12-06)" in r and "6× (400 m @ 4:15–4:20/km" in r for r in sched_resps_on_call4)
    assert not any("superseded:" in r for r in sched_resps_on_call4)
    assert not [e for e in e_turn2 if e.error_code or e.error_message]


def test_active_plan_audit_deduplicates_multiweek_schedule_check_while_allowing_short_prescription_window(runner):
    from types import SimpleNamespace
    from google.adk.events.event import Event
    from running_coach.coach.coaching.report_tool_guard import guard_report_tools
    from running_coach.features.schedule_lookup.get_schedule_tool import get_schedule_tool

    audit_text = (
        "### Training Plan Audit\n\n"
        "* **2026-11-30 – Dec 06**: 48.0 km · TSS 280\n"
        "  Sessions: Tue: 'Intervals 6x400m' (8km) [w_1]\n"
        "* **2026-12-28 – Jan 03**: 52.0 km · TSS 310\n"
        "  Sessions: Sun: 'Long Run 20km' [w_2]"
    )
    events = [
        Event(
            author="user",
            invocation_id="i1",
            content=types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id="aud-1", name="fetch_plan_audit_data", response={"result": audit_text}
                        )
                    )
                ],
            ),
        )
    ]
    ctx = SimpleNamespace(
        state={},
        invocation_id="i2",
        user_content=types.Content(role="user", parts=[types.Part(text="How does December look overall?")]),
        session=SimpleNamespace(events=events),
    )

    # 1. Multi-week overview (> 14 days, include_details=False) inside the active Plan Audit is skipped (0 TP calls).
    skipped = guard_report_tools(
        get_schedule_tool, {"start_date": "2026-12-01", "end_date": "2026-12-28"}, ctx
    )
    assert skipped is not None
    assert "### Training Plan Audit (2026-11-30 – 2027-01-03)" in skipped["result"]

    # 2. Short <= 14-day window is allowed so inline workout prescriptions can be fetched.
    allowed_short = guard_report_tools(
        get_schedule_tool, {"start_date": "2026-12-01", "end_date": "2026-12-07"}, ctx
    )
    assert allowed_short is None


def test_session_tp_read_cache_prevents_duplicate_day_and_settings_fetches_across_turns_and_invalidates_on_apply(runner):
    import json
    from running_coach.features.workout_creator.apply_staged_changes_tool import apply_staged_changes
    from running_coach.features.workout_creator.stage_workout_changes_tool import stage_workout_changes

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
            "id": "w_dec8",
            "date": "2026-12-08",
            "title": "Intervals 6x600m",
            "sport": "Run",
            "type": "planned",
            "distance_planned_km": 9.8,
            "duration_planned": 0.90,
            "tss_planned": 78.0,
            # Staged earlier by stage_workout_changes (no "Plan code:" footer, but line 1 has @ .../km targets!)
            "description": "15' WU · 6× (600 m @ 4:12–4:14/km / 2' rec) · 10' CD\nHard but even reps.",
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

    # Turn 1: get_schedule for Week 1 (2026-11-30..2026-12-06) -> caches 2026-11-30..2026-12-06.
    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-11-30", end_date="2026-12-06"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-11-30", "end_date": "2026-12-06"}
    ]

    # Turn 2: get_schedule for overlapping 2026-12-04..2026-12-10 -> fetches ONLY uncovered 2026-12-07..2026-12-10!
    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-12-04", end_date="2026-12-10"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-12-07", "end_date": "2026-12-10"}
    ]
    assert "tp_get_workout" not in {n for n, _ in runner.tp_calls}

    # Turn 2b: get_schedule on 2026-12-07..2026-12-13 + get_workout on 2026-12-11 -> fetches ONLY uncovered 2026-12-11..2026-12-13,
    #          and calls tp_get_workout + tp_get_athlete_settings ONCE for w_dec11_ext!
    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-12-07", end_date="2026-12-13"))
    asyncio.run(get_workout(ctx, date_str="2026-12-11"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-12-11", "end_date": "2026-12-13"}
    ]
    assert [kw["workout_id"] for n, kw in runner.tp_calls if n == "tp_get_workout"] == ["w_dec11_ext"]

    # Turn 3: stage_workout_changes for 2026-12-01 and 2026-12-08 -> 100% covered by 2026-11-30..2026-12-13 + cached settings!
    runner.tp_calls.clear()
    staged_res = json.loads(
        asyncio.run(
            stage_workout_changes(
                ctx,
                ['2026-12-01: I 6x400 @4:10-4:15 w90"', "2026-12-08: I 6x600 @4:10-4:15 w2'"],
                message="Widened pace band with walk recovery.",
            )
        )
    )
    assert staged_res["staged"] == 2
    assert runner.tp_calls == []  # ZERO duplicate tp_get_workouts or tp_get_athlete_settings calls!

    # Turn 4: apply_staged_changes writes to TP and invalidates the session cache so a subsequent read hits TP fresh.
    asyncio.run(apply_staged_changes(ctx))
    runner.tp_calls.clear()
    asyncio.run(get_schedule(ctx, start_date="2026-12-01", end_date="2026-12-07"))
    assert [kw for n, kw in runner.tp_calls if n == "tp_get_workouts"] == [
        {"start_date": "2026-12-01", "end_date": "2026-12-07"}
    ]


def test_non_english_schedule_and_stage_turn_plus_symbolic_refresh_work_in_any_language(runner, monkeypatch):
    """Verifies that Dutch / Japanese / non-English schedule+edit turns never get `stage_workout_changes` blocked
    on Step 2 (no English intent regexes needed), while stray lookup calls are still dropped and `refresh=True`
    reloads TrainingPeaks regardless of prompt language."""

    class MultilingualScheduleEditLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request)
            idx = len(self.requests)
            if idx == 1:
                # Turn 1 (Dutch check + move) Step 1: get_schedule
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="nl-gs", name="get_schedule", args={"start_date": "2026-11-02", "end_date": "2026-11-08"}
                    )),
                ]))
                return
            if idx == 2:
                # Turn 1 Step 2: stages the move in 1 call (+ stray get_weather dropped simultaneously!)
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="nl-stage",
                        name="stage_workout_changes",
                        args={
                            "changes": ["2026-11-06 -> 2026-11-07: run"],
                            "message": "Vrijdagse duurloop verplaatst naar zaterdag.",
                        },
                    )),
                    types.Part(function_call=types.FunctionCall(
                        id="nl-stray", name="get_weather", args={"dates": ["2026-11-06"]}
                    )),
                ]))
                return
            if idx == 3:
                # Turn 2 (Japanese explicit refresh): passes `refresh=True` without any English words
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
            evs = []
            async for ev in r.run_async(
                user_id="web_runner",
                session_id=session.id,
                state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
                new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            ):
                evs.append(ev)
            return evs

        e_nl = await turn("Bekijk mijn schema voor volgende week en verplaats mijn vrijdagloop naar zaterdag")
        runner.tp_calls.clear()
        e_ja = await turn("カレンダーを最新の状態に更新して")
        s = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return e_nl, e_ja, s

    e_nl, e_ja, s = asyncio.run(scenario())
    nl_calls = [p.function_call.name for e in e_nl if e.content for p in e.content.parts or [] if p.function_call]
    # `stage_workout_changes` ran cleanly on Step 2 (ending turn via skip_summarization), while stray `get_weather` was dropped!
    assert nl_calls == ["get_schedule", "stage_workout_changes"]
    assert s.state["staged_workout_changes"]["changes"][0]["date"] == "2026-11-07"
    # Japanese `refresh=True` bypassed both `_covering_schedule` AND the session TP cache without English keywords!
    assert "tp_get_workouts" in {n for n, _ in runner.tp_calls}
    assert not [e for e in e_ja if e.error_code or e.error_message]


def test_get_workout_pulls_all_details_once_deduplicates_repeat_and_stages_followup_in_one_call(runner, monkeypatch):
    """Regression for trace 96b8000e3e7e9ebe: `get_workout` loads every step pace, explicit Jog/Walk/Float/Standing
    rest mode, description, `[workout_id]`, and same-day sessions in Turn 1 so Turn 2 stages directly in 1 LLM call."""
    from running_coach.shared.session_codes.pace_zones import resolve_zones
    from running_coach.shared.session_codes.session_codes import build_session
    from running_coach.shared.weekly_buckets import compact_prescription
    from running_coach.tests.fakes import PLAN_PROFILE, SETTINGS, TODAY, envelope

    # Prose prescription compaction trims filler second sentences while keeping builder lines verbatim.
    assert compact_prescription(
        "6 km Easy Recovery Run in Zone 2 (<146 bpm, pace 5:30-5:45/km). Keeps intensity strictly low to protect Sunday long run."
    ) == "6 km Easy Recovery Run in Zone 2 (<146 bpm, pace 5:30-5:45/km)."

    built_iv = build_session('I 6x400 @4:12-4:14 r90"', resolve_zones(envelope(SETTINGS), PLAN_PROFILE, TODAY))
    runner.workouts.extend([
        {
            "id": "w_tue_iv",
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
            "id": "w_tue_sc",
            "date": "2026-12-01",
            "start_time": "2026-12-01T18:00:00",
            "title": "Heavy Machine & Unilateral S&C",
            "sport": "Strength",
            "type": "planned",
            "duration_planned": 0.75,
            "tss_planned": 25.0,
            "description": "Main: Back squat 4x5 · Deadlift 3x5 · Bulgarian split squat 3x6/leg",
        },
    ])

    class WorkoutThenStageLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request)
            idx = len(self.requests)
            if idx == 1:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="gw-1", name="get_workout", args={"date_str": "2026-12-01"}
                    )),
                ]))
                return
            if idx == 2:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(text="Walking the 90s recoveries is smart for your first speed session since August."),
                ]))
                return
            if idx == 3:
                # Turn 2: ALL details (including `1:30 Jog (rest)`) are already in `### Workout (2026-12-01, Tuesday)` ->
                # stages directly in 1 single LLM call!
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="st-1",
                        name="stage_workout_changes",
                        args={
                            "changes": ['2026-12-01: I 6x400 @4:10-4:15 w90"'],
                            "message": "Widened to 4:10–4:15/km and switched the 90s recovery from jog to walk.",
                        },
                    )),
                ]))
                return
            # Turn 3: If the model mistakenly re-calls get_workout("2026-12-01") before apply, guard_report_tools skips it!
            if idx == 4:
                yield LlmResponse(content=types.Content(role="model", parts=[
                    types.Part(function_call=types.FunctionCall(
                        id="gw-dup", name="get_workout", args={"date_str": "2026-12-01"}
                    )),
                ]))
                return
            yield LlmResponse(content=types.Content(role="model", parts=[
                types.Part(text="Ready whenever you click Update TrainingPeaks."),
            ]))

    llm = WorkoutThenStageLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")

        async def turn(text: str):
            evs = []
            async for ev in r.run_async(
                user_id="web_runner",
                session_id=session.id,
                state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
                new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            ):
                evs.append(ev)
            return evs

        await turn("This Tuesday I will do my first interval since early August. How should I approach it?")
        runner.tp_calls.clear()
        t2_events = await turn("Can you check if the pacing is correct for the workout? Including walk/rest between reps")
        runner.tp_calls.clear()
        t3_events = await turn("Double check Tuesday again")
        s = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return t2_events, t3_events, s

    t2_events, t3_events, s = asyncio.run(scenario())

    # Inspect what Turn 2 Call 1 (`llm.requests[2]`) received from `get_workout`:
    gw_texts = [
        p.function_response.response["result"]
        for c in llm.requests[2].contents
        for p in c.parts or []
        if p.function_response and p.function_response.name == "get_workout"
    ]
    assert len(gw_texts) == 1
    gw_out = gw_texts[0]
    assert "### Workout (2026-12-01, Tuesday)" in gw_out
    assert "[w_tue_iv]" in gw_out
    assert "Warm up (warmUp): 15' @" in gw_out
    assert "1:30 Jog (rest) @" in gw_out
    assert "Also on 2026-12-01: Strength 'Heavy Machine & Unilateral S&C' [w_tue_sc]" in gw_out
    assert "Plan code:" not in gw_out
    assert AUDIT_REPORT_STATE_KEY not in s.state

    # Turn 2 completed in 1 single LLM call (`stage_workout_changes` only, 0 TP fetches since Turn 1 warmed session cache!):
    t2_calls = [p.function_call.name for e in t2_events if e.content for p in e.content.parts or [] if p.function_call]
    assert t2_calls == ["stage_workout_changes"]
    assert s.state["staged_workout_changes"]["changes"][0]["workout_id"] == "w_tue_iv"
    assert "1:30 walk" in s.state["staged_workout_changes"]["changes"][0]["structure_summary"]

    # Turn 3 duplicate `get_workout` was skipped by `guard_report_tools` with 0 TP calls:
    assert runner.tp_calls == []
    t3_resps = [
        p.function_response.response["result"]
        for e in t3_events
        if e.content
        for p in e.content.parts or []
        if p.function_response and p.function_response.name == "get_workout"
    ]
    assert len(t3_resps) == 1 and t3_resps[0].startswith("get_workout was not run:")


def test_typed_single_workout_lookup_pre_dispatches_in_one_llm_call_and_warms_prefix_cache(runner, monkeypatch):
    """Single-workout planned/lookup prompts pre-dispatch `get_workout` in 1 LLM call (0 routing call, 0 load_skill)
    and keep the full static prefix warm for Turn 2 staging/follow-ups."""
    class OneCallWorkoutLookupLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request)
            yield LlmResponse(content=types.Content(role="model", parts=[
                types.Part(text="Tomorrow is Threshold 2x15' with 2' jog rest.")
            ]))

    runner.now = datetime(2026, 11, 2, 9, 0, 0)  # Monday -> Tuesday is 2026-11-03 ('Threshold 2 x 15'')
    llm = OneCallWorkoutLookupLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        evs = []
        async for ev in r.run_async(
            user_id="web_runner",
            session_id=session.id,
            state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
            new_message=types.Content(role="user", parts=[types.Part(text="Check Tuesday's workout. Are the paces right?")]),
        ):
            evs.append(ev)
        return evs

    events = asyncio.run(scenario())
    calls = [(p.function_call.name, dict(p.function_call.args or {}))
             for e in events if e.content for p in e.content.parts or [] if p.function_call]
    assert calls == [("get_workout", {"date_str": "2026-11-03"})]
    assert len(llm.requests) == 1  # 1 single LLM call (no Call 1 routing!)
    assert llm.requests[0].config.tools  # full prefix kept intact for follow-up cache hits
    gw_out = llm.requests[0].contents[-1].parts[0].function_response.response["result"]
    assert "### Workout (2026-11-03, Tuesday)" in gw_out and "Threshold 2 x 15'" in gw_out


