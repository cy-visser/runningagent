"""Behavioural tests for coaching instruction, profile block, uniform MEDIUM thinking, and prompt token budget."""

import asyncio
from datetime import date, datetime
import json
from types import SimpleNamespace
from typing import AsyncGenerator

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

from running_coach.coach.coaching.coaching_agent import coaching_agent
from running_coach.coach.coaching.instruction import (
    build_coach_instruction,
    build_profile_context,
    format_profile_summary,
)
from running_coach.coach.coaching.model_callbacks import apply_thinking_policy, get_skill_instructions
from running_coach.coach.coaching.profile_context import inject_profile_context
from running_coach.tests.fakes import FakeContext, PLAN_PROFILE, SINGLE_PROFILE

STAGED = {"staged_workout_changes": {"staged_id": "s-1", "changes": [{"kind": "workout", "title": "Tempo"}]}}


def _thinking_for(text: str, state: dict | None = None, invocation_id: str = "inv-1") -> types.ThinkingLevel:
    req = LlmRequest(
        contents=[types.Content(role="user", parts=[types.Part(text=text)])],
        config=types.GenerateContentConfig(),
    )
    apply_thinking_policy(FakeContext(state=state, invocation_id=invocation_id), req)
    return req.config.thinking_config.thinking_level


def test_coaching_instruction_notices_and_uniform_medium_thinking(runner):
    plan_instr = build_coach_instruction(SimpleNamespace(state={"user_profile": dict(PLAN_PROFILE)}))
    plan_ctx = build_profile_context(dict(PLAN_PROFILE))

    assert "GOAL PLAN (" in plan_ctx
    assert "Today: 2026-10-27 (Tuesday)" in plan_ctx
    assert "Today:" not in plan_instr
    assert "GOAL REASONING" in plan_ctx and "- North star: Sub-3:15 Marathon" in plan_ctx
    assert "BOTH current goal" in plan_ctx and "Never alter or invent tool numbers" in plan_ctx
    assert "judge CTL/LR/volume by time left" in plan_ctx and "never today's CTL" in plan_ctx
    assert "sub-goal taper=brief freshening" in plan_ctx and "Taper override" not in plan_ctx
    assert "never flag both sides" in plan_ctx
    assert "SUB-GOAL RACE DONE: sub goal Sub-21 5K was raced on 2026-10-20" in plan_ctx
    assert "Do not offer onboarding." in plan_ctx
    assert "RUNNER PROFILE" not in plan_instr and "GOAL PLAN" not in plan_instr

    # Single-goal runner after race date -> GOAL RACE DONE.
    runner.now = datetime(2026, 12, 10, 9, 0, 0)
    single_ctx = build_profile_context(dict(SINGLE_PROFILE))
    assert "GOAL REASONING" in single_ctx and "- Goal: judge every assessment" in single_ctx
    assert "- North star:" not in single_ctx
    assert "GOAL RACE DONE: the runner's goal race (2026-12-06) is in the past" in single_ctx

    # No goal set -> general aerobic progression, no 'None' leaking into profile.
    no_goal = {k: v for k, v in SINGLE_PROFILE.items() if k not in ("training_goal", "timeline")}
    no_goal_ctx = build_profile_context(no_goal)
    assert "- No goal is set" in no_goal_ctx and "Goal: not set" in no_goal_ctx and "None" not in no_goal_ctx

    # Uniform MEDIUM thinking across ALL turns (including Build Plan intake) so token-0 never flips.
    for text, state, inv in (
        ("update them", STAGED, "inv-1"),
        ("Yes, but make Saturday 18 km", STAGED, "inv-1"),
        ("what shoes should I wear?", None, "inv-1"),
        ("Build plan", {"plan_context_cache": {"mode": "new"}}, "inv-1"),
    ):
        assert _thinking_for(text, state, inv) == types.ThinkingLevel.MEDIUM

    # Static instruction across every context (plan-builder uses transient <skill_protocol>, never mutating SI).
    intake_ctx = SimpleNamespace(
        state={"user_profile": dict(PLAN_PROFILE), "plan_context_cache": {"mode": "new"}}, invocation_id="inv-1"
    )
    assert build_coach_instruction(intake_ctx) == plan_instr
    assert "SKILL ROUTING" in plan_instr
    assert "the Update TrainingPeaks button is the runner's confirmation" in plan_instr
    assert "ONE `stage_workout_changes` call" in plan_instr
    assert 'only when asked—for "should I?"/opinion questions, reply & offer to stage' in plan_instr
    assert "concise why + risks in `message`" in plan_instr
    assert "That one call shows your message and ends the turn" in plan_instr
    assert "never use one as a lookup or re-call in the same turn" in plan_instr
    assert "Keep non-report replies <= 160 words" in plan_instr
    assert "never re-call on a shown day" in plan_instr
    assert "use `query` when date is unknown" in plan_instr
    assert "Goal margin & multi-pace" in plan_instr
    assert "reason a buffer faster than cutoff for course/GPS distance & fade" in plan_instr
    assert "never all at goal pace" in plan_instr
    assert "judge sessions by role & projections with margin" in plan_instr
    assert "80/20" not in plan_instr and "80%" not in plan_instr
    assert "never write paces yourself" not in get_skill_instructions("plan-builder")
    assert "@M:SS" in get_skill_instructions("plan-builder")
    assert "trend-analysis" not in plan_instr and "fetch_trend_data" not in plan_instr
    assert "ONE `lookup_shoes` call/turn" in plan_instr
    assert "⚠️ (caution/watch) or 🔴 (high risk/conflict)" in plan_instr


def test_profile_summary_shows_training_times_and_stays_compact():
    summary = format_profile_summary({**PLAN_PROFILE, "cross_training_strength": "2x cycling"})
    assert "Training times: run morning · strength evening" in summary
    assert "Cross-Training" not in summary

    full_profile = {
        "firstname": "Alex",
        "lastname": "Runner",
        "age": 38,
        "location": "Portland, OR",
        "height": "1.80m",
        "weight": "78kg",
        "injuries": "No injuries.",
        "run_time_of_day": "morning",
        "strength_time_of_day": "evening",
        "personal_records": {
            "5k": {"time": "21:30", "date": "2023-04-09"},
            "10k": {"time": "44:30", "date": "2023-04-09"},
            "10_mile": {"time": "1:14:00", "date": "2023-10-08"},
            "half_marathon": {"time": "1:37:30", "date": "2023-10-08"},
            "marathon": {"time": "3:55:00", "date": "2025-10-12"},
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
            "race_name": "Spring City Marathon",
            "start_date": "2027-11-01",
            "race_date": "2028-04-16",
            "planned": False,
        },
        "sub_goals": [
            {
                "goal": "Sub-21 5K",
                "race_name": "Winter 5K",
                "start_date": "2026-11-30",
                "race_date": "2027-02-07",
                "planned": True,
            },
            {"goal": "Sub-43 10K", "start_date": "2027-02-08", "race_date": "2027-03-21", "planned": True},
            {"goal": "Sub-1:35 Half Marathon", "start_date": "2027-03-29", "race_date": "2027-06-12", "planned": True},
            {
                "goal": "Sub-1:34 Half Marathon",
                "race_name": "Autumn Half Marathon",
                "start_date": "2027-08-01",
                "race_date": "2027-10-31",
                "planned": False,
            },
        ],
    }
    block = build_profile_context(full_profile, date(2026, 11, 16))
    assert "Today: 2026-11-16 (Monday)" in block
    assert "No injuries" not in block
    assert "Tempo/Interval Saucony Speed 5" in block
    assert "2027-08-02..2027-10-31 | NEXT UNPLANNED GOAL" in block
    assert "Later planned blocks:" in block
    assert len(block.encode("utf-8")) <= 1250


def test_inject_profile_context_strips_redundant_adk_agent_identity_boilerplate():
    req = LlmRequest(
        config=types.GenerateContentConfig(
            system_instruction=(
                "You are an expert running coach.\n\n"
                'You are an agent. Your internal name is "coaching_agent". '
                'The description about you is "Running coach and exercise physiologist.".\n\n'
                "Available skills:\n\n<available_skills>\n- plan-audit: Audits.\n</available_skills>"
            )
        )
    )
    inject_profile_context(req, "<runner_profile>\nRUNNER PROFILE: Test\n</runner_profile>")
    sys_text = req.config.system_instruction
    assert 'internal name is "coaching_agent"' not in sys_text
    assert "</available_skills>\n\n<runner_profile>" in sys_text


def test_baseline_prompt_and_tool_schemas_stay_lean_and_static(monkeypatch):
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
    assert set(by_name) == {
        "analyze_workout",
        "fetch_checkin_data",
        "fetch_plan_audit_data",
        "get_schedule",
        "fetch_nutrition_context",
        "stage_workout_changes",
        "apply_staged_changes",
        "stage_training_plan",
        "request_new_goal",
        "get_weather",
        "lookup_shoes",
    }
    assert all("response_json_schema" not in d for d in decls)

    stage_chars = len(json.dumps(by_name["stage_workout_changes"], ensure_ascii=False))
    total_tool_chars = sum(len(json.dumps(d, ensure_ascii=False)) for d in decls)
    assert stage_chars <= 971
    assert all('{"type": "null"}' not in json.dumps(d) for d in decls)
    assert total_tool_chars <= 3800

    plan_si_chars = len(plan_req.config.system_instruction)
    single_si_chars = len(single_req.config.system_instruction)
    assert plan_si_chars <= 3820
    assert (single_si_chars + total_tool_chars) <= 7085
    assert (plan_si_chars + total_tool_chars) <= 7610
