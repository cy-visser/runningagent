"""Behavioural tests for explicit web quick actions and 100% append-only prefix-cache stability."""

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
from running_coach.coach.coaching.model_callbacks import SKILL_PROTOCOL_START
from running_coach.coach.coaching.quick_actions import (
    QUICK_ACTION_PART_PREFIX,
    QUICK_ACTION_STATE_KEY,
    SYNTHETIC_THOUGHT_SIGNATURE,
)
from running_coach.features.plan_builder.stage_training_plan_tool import stage_training_plan
from running_coach.shared.session_state import AUTH_EMAIL_STATE_KEY
from running_coach.tests.fakes import EMAIL


class RecordingLlm(BaseLlm):
    requests: list = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.requests.append(llm_request.model_copy(deep=True))
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Coach reply")]))


def _system_text(req: LlmRequest) -> str:
    si = req.config.system_instruction if req.config else None
    if isinstance(si, str):
        return si
    return "".join(p.text or "" for p in getattr(si, "parts", None) or [])


async def _turn(runner, session_id: str, text: str, action: dict | None = None) -> list:
    parts = [types.Part(text=text)]
    if action:
        parts.append(types.Part(text=QUICK_ACTION_PART_PREFIX + json.dumps(action)))
    return [
        ev
        async for ev in runner.run_async(
            user_id="web_runner",
            session_id=session_id,
            state_delta={AUTH_EMAIL_STATE_KEY: EMAIL},
            new_message=types.Content(role="user", parts=parts),
        )
    ]


def _calls(events: list) -> list[tuple[str, dict]]:
    return [
        (p.function_call.name, dict(p.function_call.args or {}))
        for e in events
        if e.content
        for p in e.content.parts or []
        if p.function_call
    ]


def test_quick_action_dispatches_without_routing_and_preserves_exact_prefix_for_followups(runner, monkeypatch):
    llm = RecordingLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        feature = await _turn(
            r, session.id, "Trend analysis for the past 6 months", {"skill": "trend-analysis", "args": {"weeks": 12, "bogus": 1}}
        )
        chat = await _turn(r, session.id, "What should I do tomorrow?")
        s = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return feature, chat, s

    feature, chat, s = asyncio.run(scenario())

    assert _calls(feature) == [("fetch_trend_data", {"weeks": 12})]
    assert s.state.get("trend_report_data", {}).get("version") == 1
    assert _calls(chat) == []
    assert len(llm.requests) == 2

    report_req, chat_req = llm.requests[0], llm.requests[1]
    declared = {d.name for t in report_req.config.tools for d in getattr(t, "function_declarations", None) or []}
    assert "fetch_trend_data" not in declared
    assert '<skill_protocol name="trend-analysis" scope="immediately-following-reply-only">' in (
        report_req.contents[-1].parts[0].text or ""
    )
    assert "### Next Block: Top 3" in (report_req.contents[-1].parts[0].text or "")

    # Exact prefix-cache invariant across Turn 0 -> Turn 1 (pinned report rubric stays in-place, not at tail):
    assert report_req.config.thinking_config == chat_req.config.thinking_config
    assert _system_text(report_req) == _system_text(chat_req)
    assert report_req.config.tools == chat_req.config.tools
    assert report_req.contents[:4] == chat_req.contents[:4]
    assert sum(SKILL_PROTOCOL_START in (p.text or "") for c in chat_req.contents for p in c.parts or []) == 1
    assert SKILL_PROTOCOL_START not in (chat_req.contents[-1].parts[0].text or "")
    assert chat_req.contents[1].parts[0].thought_signature == SYNTHETIC_THOUGHT_SIGNATURE
    assert QUICK_ACTION_STATE_KEY not in s.state
    user_texts = [p.text or "" for e in s.events if e.author == "user" for p in e.content.parts or []]
    assert not any(QUICK_ACTION_PART_PREFIX in t for t in user_texts)


def test_update_trainingpeaks_button_applies_staged_changes_without_any_llm_call(runner, monkeypatch):
    llm = RecordingLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)
    staged_id = "0f8fad5b-d9cb-469f-a165-70867728950e"
    staged = {
        "staged_id": staged_id,
        "changes": [
            {
                "kind": "workout",
                "action": "update",
                "date": "2026-11-03",
                "sport": "Run",
                "title": "Threshold 4x2km",
                "workout_id": "w111",
                "replaces_title": "Threshold 2 x 15'",
                "distance_km": 12.0,
                "duration_minutes": 65.0,
                "tss_planned": 78.0,
            },
            {
                "kind": "workout",
                "action": "create",
                "date": "2026-11-04",
                "sport": "Run",
                "title": "Recovery Run",
                "workout_id": None,
                "distance_km": 6.0,
                "duration_minutes": None,
                "tss_planned": None,
            },
        ],
    }

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(
            app_name="running_coach", user_id="web_runner", state={"staged_workout_changes": staged}
        )
        events = await _turn(
            r, session.id, "Update TrainingPeaks", {"skill": "workout-creator", "args": {"staged_id": staged_id}}
        )
        s = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return events, s

    events, s = asyncio.run(scenario())
    assert llm.requests == []
    assert _calls(events) == [("apply_staged_changes", {"staged_id": staged_id})]
    writes = sorted(name for name, _ in runner.tp_calls if name.startswith("tp_") and name != "tp_get_workouts")
    assert writes == ["tp_create_workout", "tp_update_workout"]
    final = [w.payload["data"]["text"] for e in events for w in e.actions.render_ui_widgets or []][-1]
    assert events[-1].is_final_response() and events[-1].actions.skip_summarization
    assert final.startswith("✅ **TrainingPeaks updated:** 2 workouts.")
    assert s.state.get("staged_workout_changes") is None
    assert s.state["applied_workout_changes"]["staged_id"] == staged_id


def test_build_plan_intake_stage_and_revision_share_identical_static_prefix_at_medium_thinking(runner, monkeypatch):
    class StagingAndRevisingLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request.model_copy(deep=True))
            if len(self.requests) == 1:
                yield LlmResponse(
                    content=types.Content(role="model", parts=[types.Part(text="Proposed block — how many days?")])
                )
                return
            if len(self.requests) == 2:
                yield LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                function_call=types.FunctionCall(
                                    id="stage-1",
                                    name="stage_training_plan",
                                    args={
                                        "plan": {"weeks": ["W1 | base | Aerobic base | Tue: E 8 | Thu: T 2x15' r2' | Sun: L 18"]},
                                        "message": "### Block Strategy\n\n1. **Volume & Long Runs:** Base progression.",
                                    },
                                )
                            )
                        ],
                    )
                )
                return
            yield LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            function_call=types.FunctionCall(
                                id="stage-2",
                                name="stage_training_plan",
                                args={
                                    "plan": {"weeks": ["W1 | build | More quality | Tue: I 6x1k r2' | Thu: T 3x10' r2' | Sun: L 22 +6@M"]},
                                    "message": "### Plan Update\n\n1. **Intensity & Rhythm:** Added VO2max + MP finish.",
                                },
                            )
                        )
                    ],
                )
            )

    llm = StagingAndRevisingLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)
    runner.profiles["cyrille_visser"]["sub_goals"][1]["planned"] = True

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        e1 = await _turn(r, session.id, "I'd like to build a new training plan", {"skill": "plan-builder:intake"})
        runner.tp_calls.clear()
        e2 = await _turn(r, session.id, "6 days a week, long run on Sunday — build it!")
        s2 = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        first_id = s2.state["staged_training_plan"]["staged_id"]
        runner.tp_calls.clear()
        e3 = await _turn(r, session.id, "Add more quality in Week 1")
        s3 = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return e1, e2, e3, first_id, s3

    e1, e2, e3, first_id, s = asyncio.run(scenario())
    assert _calls(e1) == [("fetch_plan_context", {})]
    assert len(llm.requests) == 3

    r1, r2, r3 = llm.requests
    # All 3 turns share uniform MEDIUM thinking, byte-identical system_instruction, and byte-identical tools!
    for req in (r1, r2, r3):
        assert req.config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert _system_text(r1) == _system_text(r2) == _system_text(r3)
    assert r1.config.tools == r2.config.tools == r3.config.tools
    assert '<skill_protocol name="plan-intake">' in (r1.contents[-1].parts[0].text or "")
    assert '<skill_protocol name="plan-builder">' in (r2.contents[-1].parts[0].text or "")
    assert '<skill_protocol name="plan-builder">' in (r3.contents[-1].parts[0].text or "")
    assert [name for name, _ in _calls(e2)] == ["stage_training_plan"]
    assert [name for name, _ in _calls(e3)] == ["stage_training_plan"]
    assert "tp_get_athlete_settings" not in {n for n, _ in runner.tp_calls}
    assert s.state["staged_training_plan"]["staged_id"] != first_id
    assert s.state["staged_training_plan"]["weeks"][0]["phase"] == "build"


def test_apply_plan_button_writes_one_week_without_any_llm_call(runner, monkeypatch):
    llm = RecordingLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)
    ctx = runner.ctx()
    plan = {
        "start_date": "2026-11-02",
        "weeks": [
            {"week": n, "phase": "base", "days": {"Tue": "I 6x1k r2'", "Wed": "S 30' core-hips", "Sun": "L 20"}}
            for n in (1, 2)
        ],
    }
    staged_id = json.loads(asyncio.run(stage_training_plan(ctx, plan)))["staged_id"]
    staged = ctx.state["staged_training_plan"]
    runner.tp_calls.clear()

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(
            app_name="running_coach", user_id="web_runner", state={"staged_training_plan": staged}
        )
        events = await _turn(
            r, session.id, "", {"skill": "plan-builder:apply", "args": {"staged_id": staged_id, "week": 1}}
        )
        s = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return events, s

    events, s = asyncio.run(scenario())
    assert llm.requests == []
    assert _calls(events) == [("apply_training_plan", {"staged_id": staged_id, "week": 1})]
    writes = sorted({kw.get("date", "")[:10] for n, kw in runner.tp_calls if n in ("tp_create_workout", "tp_update_workout")})
    assert writes and all(d <= "2026-11-08" for d in writes)
    assert s.state["applied_training_plan"]["weeks_done"] == [1]
    assert events[-1].actions.skip_summarization
