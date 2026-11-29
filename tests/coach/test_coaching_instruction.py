"""Behavioural test for coaching instruction, thinking policy, and feature-turn-only routing omission."""

from datetime import datetime
from types import SimpleNamespace

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from running_coach.coach.coaching.instruction import build_coach_instruction, build_profile_context
from running_coach.coach.coaching.model_callbacks import apply_thinking_policy
from running_coach.coach.coaching.quick_actions import PLAN_INTAKE_STATE_KEY, SYNTHESIS_GUARD_STATE_KEY
from running_coach.tests.fakes import FakeContext, PLAN_PROFILE, SINGLE_PROFILE


STAGED = {"staged_workout_changes": {"staged_id": "s-1", "changes": [{"kind": "workout", "title": "Tempo"}]}}


def _thinking(part: types.Part, state: dict | None = None, invocation_id: str = "inv-1") -> types.ThinkingLevel:
    req = LlmRequest(contents=[types.Content(role="user", parts=[part])], config=types.GenerateContentConfig())
    apply_thinking_policy(FakeContext(state=state, invocation_id=invocation_id), req)
    return req.config.thinking_config.thinking_level


def _thinking_after(tool_name: str) -> types.ThinkingLevel:
    return _thinking(types.Part(function_response=types.FunctionResponse(name=tool_name, response={"result": "ok"})))


def _thinking_for(text: str, state: dict | None = None, invocation_id: str = "inv-1") -> types.ThinkingLevel:
    return _thinking(types.Part(text=text), state, invocation_id=invocation_id)


def test_coaching_instruction_notices_thinking_policy_and_feature_turn_routing(runner):
    # Goal-plan runner on 2026-10-27 has an unrecorded 2026-10-20 sub-goal race -> SUB-GOAL RACE DONE.
    plan_instr = build_coach_instruction(SimpleNamespace(state={"user_profile": dict(PLAN_PROFILE)}))
    plan_ctx = build_profile_context(dict(PLAN_PROFILE))
    assert "GOAL PLAN (" in plan_ctx
    assert "Today: 2026-10-27 (Tuesday)" in plan_ctx
    # Today's date lives inside <runner_profile> (after </available_skills>), never in the static instruction head.
    assert "Today's date is" not in plan_instr and "Today:" not in plan_instr
    # Every profile gets the GOAL REASONING frame; a plan reasons toward the sub goal AND the north star.
    assert "GOAL REASONING" in plan_ctx and "- North star: Sub-3:15 Marathon" in plan_ctx
    assert "BOTH current goal" in plan_ctx and "never alter or invent tool numbers" in plan_ctx
    # The north-star CTL range is judged with the time left, never as today's level; no double-flagging.
    assert "judge it with the time left" in plan_ctx and "never today's CTL against it" in plan_ctx
    assert "never flag both sides as risks" in plan_ctx
    # The staging call carries the coaching message (reasoning and context) and ends the turn.
    assert "put your coaching message in its `message` argument" in plan_instr
    assert "That one call shows your message and ends the turn" in plan_instr
    # Report tools are never re-called in the same turn and load_skill / <available_skills> are gone.
    assert "never re-call in the same turn" in plan_instr
    assert "load_skill" not in plan_instr and "<available_skills>" not in plan_instr
    assert "GOAL PLAN LENS" not in plan_ctx and "long-run target the tools report" not in plan_ctx
    assert "SUB-GOAL RACE DONE: sub goal Sub-21 5K was raced on 2026-10-20" in plan_ctx
    assert "Do not offer onboarding." in plan_ctx
    # The profile lives only in the injected block, never in the instruction provider.
    assert "RUNNER PROFILE" not in plan_instr and "GOAL PLAN" not in plan_instr

    # Single-goal runner after race date -> GOAL RACE DONE; goal reasoning without a north-star clause.
    runner.now = datetime(2026, 12, 10, 9, 0, 0)
    single_ctx = build_profile_context(dict(SINGLE_PROFILE))
    assert "GOAL REASONING" in single_ctx and "- Goal: judge every assessment" in single_ctx
    assert "- North star:" not in single_ctx
    assert "GOAL RACE DONE: the runner's goal race (2026-12-06) is in the past" in single_ctx

    # No goal set -> general-development variant, no 'None' leaking into the profile.
    no_goal = {k: v for k, v in SINGLE_PROFILE.items() if k not in ("training_goal", "timeline")}
    no_goal_ctx = build_profile_context(no_goal)
    assert "- No goal is set" in no_goal_ctx and "Goal: not set" in no_goal_ctx and "None" not in no_goal_ctx

    # Thinking: uniform MEDIUM across all warm coaching turns (keeps prefix cache intact); LOW only on plan intake.
    for text, state in (
        ("update them", STAGED),
        ("Yes, but make Saturday 18 km", STAGED),
        ("Why move the long run?", STAGED),
        ("update them", None),
        (" ".join(["word"] * 13), STAGED),
        ("Lets move the 5k of Nov 25th to Nov 26th", None),
    ):
        assert _thinking_for(text, state) == types.ThinkingLevel.MEDIUM
    assert _thinking_for("Build plan", {PLAN_INTAKE_STATE_KEY: "inv-1"}, "inv-1") == types.ThinkingLevel.LOW
    assert _thinking_for("Build plan", {PLAN_INTAKE_STATE_KEY: "inv-1"}, "inv-2") == types.ThinkingLevel.MEDIUM
    for tool in ("stage_workout_changes", "apply_staged_changes", "request_new_goal", "fetch_checkin_data"):
        assert _thinking_after(tool) == types.ThinkingLevel.MEDIUM
    # A clean staging is never followed by an explanation call: no prompt change, tools stay on.
    after_stage = LlmRequest(contents=[
        types.Content(role="user", parts=[types.Part(text="Plan my week")]),
        types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name="stage_workout_changes"))]),
        types.Content(role="user", parts=[types.Part(function_response=types.FunctionResponse(
            name="stage_workout_changes", response={"result": '{"staged": 2}'}))]),
    ], config=types.GenerateContentConfig())
    apply_thinking_policy(FakeContext(), after_stage)
    assert after_stage.config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert after_stage.config.tool_config is None and after_stage.config.system_instruction is None
    # Rule 2: staged changes are confirmed with the button, so the coach stages its safer version.
    assert "the Update TrainingPeaks button is the runner's confirmation" in plan_instr
    # Moves / renames go straight to stage_workout_changes in a single call.
    assert "move / swap / rename without new content): ONE `stage_workout_changes` call" in plan_instr
    # Single workout check, schedule view, plan audit, and ambiguity clarification routing clarity.
    assert "call `get_workout(date_str)` ONCE" in plan_instr
    assert "Schedule view (<= 6 wk" in plan_instr and "<= 140w focused on conflicts/options" in plan_instr
    assert "Clarify when ambiguous" in plan_instr
    assert (
        "`fetch_plan_audit_data` (only when asked to audit a plan, block, or multi-week/month schedule)"
        in plan_instr
    )
    # Trend analysis is UI-button-only: never exposed in static routing rules.
    assert "trend-analysis" not in plan_instr and "fetch_trend_data" not in plan_instr
    # No "write nothing" rule: it silenced the post-staging coaching message.
    assert "write nothing" not in plan_instr.lower()

    # All coaching and report synthesis turns keep SKILL ROUTING for prefix caching; only plan intake swaps it.
    assert "SKILL ROUTING" in plan_instr
    assert "⚠️ (caution/watch) or 🔴 (high risk/conflict)" in plan_instr
    # Report tools render a report: never a data lookup for a follow-up or another skill.
    assert "REPORT TOOLS (fetch_checkin_data, fetch_plan_audit_data)" in plan_instr
    assert "Never use one as a data lookup" in plan_instr
    synthesis_ctx = SimpleNamespace(
        state={"user_profile": dict(PLAN_PROFILE), SYNTHESIS_GUARD_STATE_KEY: "inv-1"}, invocation_id="inv-1"
    )
    assert build_coach_instruction(synthesis_ctx) == plan_instr
    intake_ctx = SimpleNamespace(
        state={"user_profile": dict(PLAN_PROFILE), PLAN_INTAKE_STATE_KEY: "inv-1"}, invocation_id="inv-1"
    )
    assert "PLAN INTAKE" in build_coach_instruction(intake_ctx)
    assert "SKILL ROUTING" not in build_coach_instruction(intake_ctx)
    later_chat = SimpleNamespace(
        state={"user_profile": dict(PLAN_PROFILE), PLAN_INTAKE_STATE_KEY: "inv-1"}, invocation_id="inv-2"
    )
    assert "SKILL ROUTING" in build_coach_instruction(later_chat)


def test_profile_summary_shows_training_times_not_the_legacy_strength_text():
    from running_coach.coach.coaching.instruction import format_profile_summary

    summary = format_profile_summary({**PLAN_PROFILE, "cross_training_strength": "2x cycling"})
    assert "Training times: run morning · strength evening" in summary
    assert "Cross-Training" not in summary and "2x cycling" not in summary
    unset = {k: v for k, v in PLAN_PROFILE.items() if not k.endswith("_time_of_day")}
    assert "Training times" not in format_profile_summary(unset)


def test_full_runner_profile_block_stays_within_50_percent_byte_budget():
    from datetime import date

    full_profile = {
        "firstname": "Cyrille",
        "lastname": "Visser",
        "age": 49,
        "location": "Amsterdam, Netherlands",
        "height": "1.92m",
        "weight": "84kg",
        "injuries": "No injuries.",
        "run_time_of_day": "morning",
        "strength_time_of_day": "evening",
        "personal_records": {
            "5k": {"time": "21:24", "date": "2023-04-16"},
            "10k": {"time": "44:06", "date": "2023-04-16"},
            "10_mile": {"time": "1:13:20", "date": "2023-10-15"},
            "half_marathon": {"time": "1:36:57", "date": "2023-10-15"},
            "marathon": {"time": "3:57:17", "date": "2025-10-19"},
        },
        "shoe_rotation": {
            "easy": "Nike Vomero Plus",
            "tempo": "Saucony Speed 5",
            "interval": "Saucony Speed 5",
            "long_run": "Asics Megablast",
            "race": "Adidas Adios Pro 4",
        },
        "goal_type": "plan",
        "north_star": {
            "goal": "Sub-3:20 Marathon",
            "race_name": "London Marathon",
            "start_date": "2027-11-01",
            "race_date": "2028-04-23",
            "planned": False,
        },
        "sub_goals": [
            {
                "goal": "Sub-21 5K",
                "race_name": "5k Twiskemolenloop",
                "start_date": "2026-11-30",
                "race_date": "2027-02-07",
                "taper_weeks": 1.0,
                "planned": True,
            },
            {"goal": "Sub-43 10K", "start_date": "2027-02-08", "race_date": "2027-03-21", "planned": True},
            {"goal": "Sub-1:35 Half Marathon", "start_date": "2027-03-29", "race_date": "2027-06-12", "planned": True},
            {
                "goal": "Sub-1:34 Half Marathon",
                "race_name": "Amsterdam Half Marathon",
                "start_date": "2027-08-01",
                "race_date": "2027-10-31",
                "planned": False,
            },
        ],
    }
    block = build_profile_context(full_profile, date(2026, 11, 16))
    assert "Today: 2026-11-16 (Monday)" in block
    assert "No injuries" not in block
    assert "KEY EVENTS" not in block
    assert "Tempo/Interval Saucony Speed 5" in block
    assert "2027-08-02..2027-10-31 | NEXT UNPLANNED GOAL" in block
    assert len(block.encode("utf-8")) <= 1604  # >= 50% smaller than the prior 3,208-byte block


def test_inject_profile_context_strips_redundant_adk_agent_identity_boilerplate():
    from google.adk.models.llm_request import LlmRequest
    from google.genai import types

    from running_coach.coach.coaching.profile_context import inject_profile_context

    req = LlmRequest(
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are an expert running coach.\n\n"
                "Today's date is 2026-11-18 (Wednesday).\n\n"
                'You are an agent. Your internal name is "coaching_agent". '
                'The description about you is "Running coach and exercise physiologist.".\n\n'
                "Available skills:\n\n<available_skills>\n- plan-audit: Audits.\n</available_skills>"
            )
        )
    )
    inject_profile_context(req, "<runner_profile>\nRUNNER PROFILE: Test\n</runner_profile>")
    sys_text = req.config.system_instruction
    assert 'internal name is "coaching_agent"' not in sys_text
    assert "<runner_profile>" in sys_text and "</available_skills>\n\n<runner_profile>" in sys_text


def test_call1_prompt_and_tool_schemas_stay_within_2k_to_3k_token_budget(monkeypatch):
    import asyncio
    import json
    from typing import AsyncGenerator

    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_request import LlmRequest
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    from running_coach.coach.coaching.coaching_agent import coaching_agent

    class BudgetSpyLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request.model_copy(deep=True))
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="OK")]))

    spy = BudgetSpyLlm(model="gemini-4-argon")
    spy.requests = []
    monkeypatch.setattr(coaching_agent, "model", spy)

    async def capture_for(profile: dict) -> LlmRequest:
        r = InMemoryRunner(agent=coaching_agent, app_name="running_coach")
        s = await r.session_service.create_session(
            app_name="running_coach", user_id="u_budget", state={"user_profile": dict(profile)}
        )
        async for _ in r.run_async(
            user_id="u_budget",
            session_id=s.id,
            new_message=types.Content(role="user", parts=[types.Part(text="Should I wear carbon shoes?")]),
        ):
            pass
        return spy.requests[-1]

    plan_req = asyncio.run(capture_for(PLAN_PROFILE))
    single_req = asyncio.run(capture_for(SINGLE_PROFILE))

    decls = [d.model_dump(exclude_none=True) for t in plan_req.config.tools for d in t.function_declarations]
    by_name = {d["name"]: d for d in decls}
    assert len(decls) == 11
    assert "load_skill" not in by_name and "fetch_plan_context" in by_name
    assert all("response_json_schema" not in d for d in decls)

    stage_chars = len(json.dumps(by_name["stage_workout_changes"], ensure_ascii=False))
    total_tool_chars = sum(len(json.dumps(d, ensure_ascii=False)) for d in decls)
    assert stage_chars <= 1200  # compressed from 2,015 chars (~593 tok -> ~315 tok) while staying always declared
    assert total_tool_chars <= 4300  # compressed from 6,346 JSON chars (~1,870 tok -> ~1,150 tok)

    plan_si_chars = len(plan_req.config.system_instruction)
    single_si_chars = len(single_req.config.system_instruction)
    assert "<available_skills>" not in plan_req.config.system_instruction
    assert plan_si_chars <= 4500  # compressed from 6,772 chars (~1,810 tok -> ~1,180 tok)
    # Combined (system_instruction + tools) sits at ~2.2k-2.5k tokens while preserving Vertex's 2,048-token cache block.
    assert 6800 <= (single_si_chars + total_tool_chars) <= 8100
    assert 7500 <= (plan_si_chars + total_tool_chars) <= 8800
