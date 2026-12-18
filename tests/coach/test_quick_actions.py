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
)
from running_coach.coach.model_config import SKIP_SIGNATURE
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
    # The UI-only report travels on the tool's response event (render_ui_widgets), never in session state.
    widgets = [w for e in feature for w in (e.actions.render_ui_widgets or []) if w.payload.get("kind") == "report"]
    assert widgets and widgets[0].payload["data"]["key"] == "trend_report_data"
    assert widgets[0].payload["data"]["report"]["version"] == 1
    assert "trend_report_data" not in s.state
    assert _calls(chat) == []
    assert len(llm.requests) == 2

    report_req, chat_req = llm.requests[0], llm.requests[1]
    declared = {d.name for t in report_req.config.tools for d in getattr(t, "function_declarations", None) or []}
    assert "fetch_trend_data" not in declared
    # The trend rubric comes back inside the tool result (persisted), not as a pinned/tail message.
    result = str(report_req.contents[-1].parts[0].function_response.response)
    assert '<skill_protocol name="trend-analysis" scope="immediately-following-reply-only">' in result
    assert "### Next Block: Top 3" in result

    # Exact prefix-cache invariant across Turn 0 -> Turn 1: contents are strictly append-only.
    assert report_req.config.thinking_config == chat_req.config.thinking_config
    assert _system_text(report_req) == _system_text(chat_req)
    assert report_req.config.tools == chat_req.config.tools
    assert chat_req.contents[: len(report_req.contents)] == report_req.contents
    assert sum(
        str(p.function_response.response if p.function_response else p.text).count(SKILL_PROTOCOL_START)
        for c in chat_req.contents
        for p in c.parts or []
    ) == 1
    assert SKILL_PROTOCOL_START not in (chat_req.contents[-1].parts[0].text or "")
    assert chat_req.contents[1].parts[0].thought_signature == SKIP_SIGNATURE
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


def test_build_plan_stages_in_one_turn_reuses_temp_cache_and_keeps_static_prefix(runner, monkeypatch):
    tp_calls_before_stage: list[int] = []

    class StagingAndRevisingLlm(BaseLlm):
        requests: list = []

        async def generate_content_async(
            self, llm_request: LlmRequest, stream: bool = False
        ) -> AsyncGenerator[LlmResponse, None]:
            self.requests.append(llm_request.model_copy(deep=True))
            if len(self.requests) == 1:
                tp_calls_before_stage.append(len(runner.tp_calls))
                yield LlmResponse(
                    content=types.Content(
                        role="model",
                        parts=[
                            types.Part(
                                function_call=types.FunctionCall(
                                    id="stage-1",
                                    name="stage_training_plan",
                                    args={
                                        "plan": {"weeks": ["W1 | base | Aerobic base | Tue: E 8 | Fri: T 2x15' r2' | Sun: L 18"]},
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
                                    "plan": {"weeks": ["W1 | build | More quality | Tue: I 6x1k r2' | Fri: T 3x10' r2' | Sun: L 22 +6@M"]},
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
    runner.profiles["alex_runner"]["sub_goals"][1]["planned"] = True

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        brief = (
            "Build plan · Sub-3:15 Marathon\n"
            "Run: 5/wk (Tue, Wed, Thu, Fri, Sun) · LR: Sun\n"
            "Quality: Tue, Fri · min 2 easy days between\n"
            "Strength: 1/wk · Bike: 0/wk"
        )
        e1 = await _turn(r, session.id, brief, {"skill": "plan-builder:intake"})
        tp_during_stage = list(runner.tp_calls[tp_calls_before_stage[0]:])
        s1 = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        first_id = s1.state["staged_training_plan"]["staged_id"]
        runner.tp_calls.clear()
        e2 = await _turn(r, session.id, "Add more quality in Week 1")
        s2 = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=session.id)
        return e1, tp_during_stage, e2, first_id, s2

    e1, tp_during_stage, e2, first_id, s = asyncio.run(scenario())
    assert [name for name, _ in _calls(e1)] == ["fetch_plan_context", "stage_training_plan"]
    # Same-turn stage_training_plan reuses temp:plan_workouts, temp:plan_events, and cached zones (0 extra TP calls).
    assert tp_during_stage == []
    assert len(llm.requests) == 2

    r1, r2 = llm.requests
    for req in (r1, r2):
        assert req.config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert _system_text(r1) == _system_text(r2)
    assert r1.config.tools == r2.config.tools
    assert '<skill_protocol name="plan-builder">' in (r1.contents[-1].parts[0].text or "")
    assert '<skill_protocol name="plan-builder">' in (r2.contents[-1].parts[0].text or "")
    assert [name for name, _ in _calls(e2)] == ["stage_training_plan"]
    assert "tp_get_athlete_settings" not in {n for n, _ in runner.tp_calls}
    assert s.state["staged_training_plan"]["staged_id"] != first_id
    assert s.state["staged_training_plan"]["weeks"][0]["phase"] == "build"


def test_custom_and_overhaul_intake_forward_allowed_args_and_delete_runs_with_zero_llm_calls(runner, monkeypatch):
    llm = RecordingLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)
    runner.profiles["alex_runner"]["sub_goals"] = [
        {"goal": "Sub-1:35 Half Marathon", "race_name": "Summer HM", "start_date": "2027-03-29", "race_date": "2027-06-12", "planned": True},
        {"goal": "Sub-1:34 Half Marathon", "race_name": "Autumn HM", "start_date": "2027-08-02", "race_date": "2027-10-31", "planned": False},
    ]

    async def scenario():
        r = InMemoryRunner(app=app)
        s_overhaul = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        e_overhaul = await _turn(
            r,
            s_overhaul.id,
            "Update plan (overhaul) · 2027-03-29 to 2027-06-12",
            {
                "skill": "plan-builder:intake",
                "args": {"start_date": "2027-03-29", "end_date": "2027-06-12", "mode": "overhaul", "bogus": 1},
            },
        )
        s_goal = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        e_goal = await _turn(r, s_goal.id, "Build plan · Sub-1:34 Half Marathon", {"skill": "plan-builder:intake"})
        calls_before_delete = len(llm.requests)
        s_del = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        e_del = await _turn(
            r,
            s_del.id,
            "Delete plan · 2026-11-02 to 2026-11-15\nRace events: keep",
            {
                "skill": "plan-builder:delete",
                "args": {"start_date": "2026-11-02", "end_date": "2026-11-15", "delete_events": False, "bogus": 1},
            },
        )
        s_del_after = await r.session_service.get_session(app_name="running_coach", user_id="web_runner", session_id=s_del.id)
        return e_overhaul, e_goal, e_del, calls_before_delete, s_del_after

    e_overhaul, e_goal, e_del, calls_before_delete, s_del_after = asyncio.run(scenario())
    assert _calls(e_overhaul) == [
        ("fetch_plan_context", {"start_date": "2027-03-29", "end_date": "2027-06-12", "mode": "overhaul"})
    ]
    assert _calls(e_goal) == [("fetch_plan_context", {})]
    assert _calls(e_del) == [
        ("stage_plan_deletion", {"start_date": "2026-11-02", "end_date": "2026-11-15", "delete_events": False})
    ]
    assert len(llm.requests) == calls_before_delete == 2
    assert e_del[-1].actions.skip_summarization
    assert s_del_after.state["staged_training_plan"]["mode"] == "delete"
    req_overhaul, req_goal = llm.requests
    assert _system_text(req_overhaul) == _system_text(req_goal)
    assert req_overhaul.config.tools == req_goal.config.tools
    declared = {d.name for t in req_overhaul.config.tools for d in getattr(t, "function_declarations", None) or []}
    assert "fetch_plan_context" not in declared
    assert "stage_plan_deletion" not in declared
    assert '<skill_protocol name="plan-builder">' in (req_overhaul.contents[-1].parts[0].text or "")
    assert '<skill_protocol name="plan-builder">' in (req_goal.contents[-1].parts[0].text or "")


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


class ScriptedLlm(BaseLlm):
    """Calls the report/shoe tool on matching runner messages, then answers in text."""

    requests: list = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.requests.append(llm_request.model_copy(deep=True))
        last = llm_request.contents[-1]
        text = " ".join(p.text or "" for p in last.parts or [])
        tool = None
        if not any(p.function_response for p in last.parts or []) and SKILL_PROTOCOL_START not in text:
            tool = "fetch_plan_audit_data" if "Audit" in text else "lookup_shoes" if "shoe" in text else None
        part = (
            types.Part(function_call=types.FunctionCall(id=f"c{len(self.requests)}", name=tool, args={}), thought_signature=b"sig")
            if tool
            else types.Part(text="Short reply.", thought_signature=b"sig")
        )
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


def test_contents_stay_append_only_across_turns_with_report_rubric_exactly_once(runner, monkeypatch):
    llm = ScriptedLlm(model="fake")
    llm.requests = []
    monkeypatch.setattr(coaching_agent, "model", llm)

    async def scenario():
        r = InMemoryRunner(app=app)
        session = await r.session_service.create_session(app_name="running_coach", user_id="web_runner")
        await _turn(r, session.id, "Audit my plan for the next 4 weeks")
        await _turn(r, session.id, "Why is week 3 so light?")
        await _turn(r, session.id, "Which shoe for the tempo?")

    asyncio.run(scenario())

    reqs = llm.requests
    assert len(reqs) == 5  # (tool call + synthesis), chat, (tool call + synthesis)
    for prev, nxt in zip(reqs, reqs[1:]):
        # The transient shoe rubric is only ever the tail of the very last request.
        assert nxt.contents[: len(prev.contents)] == prev.contents
        assert _system_text(prev) == _system_text(nxt) and prev.config.tools == nxt.config.tools

    def tags(req: LlmRequest) -> list[str]:
        blob = "\n".join(
            (p.text or "") + (str(p.function_response.response) if p.function_response else "")
            for c in req.contents
            for p in c.parts or []
        )
        return [t.split('"')[1] for t in blob.split(SKILL_PROTOCOL_START + " name=")[1:]]

    assert [tags(r) for r in reqs] == [
        [], ["plan-audit"], ["plan-audit"], ["plan-audit"], ["plan-audit", "shoe-advisor"]
    ]


def test_extract_quick_action_accepts_only_a_trailing_marker_with_valid_arguments(caplog):
    from running_coach.coach.coaching.quick_actions import extract_quick_action

    def msg(*texts: str) -> types.Content:
        return types.Content(role="user", parts=[types.Part(text=t) for t in texts])

    def marker(action: dict) -> str:
        return QUICK_ACTION_PART_PREFIX + json.dumps(action)

    # D6: typed text carrying the prefix with an out-of-range argument is rejected (and logged).
    spoof = msg(marker({"skill": "trend-analysis", "args": {"weeks": 520}}))
    assert extract_quick_action(spoof) is None
    assert "Rejecting quick action trend-analysis" in caplog.text

    # A marker that is not the LAST part is ordinary text: never an action, never stripped.
    early = msg(marker({"skill": "trend-analysis", "args": {"weeks": 12}}), "and tell me more")
    assert extract_quick_action(early) is None and len(early.parts) == 2

    ok = msg("Trends", marker({"skill": "trend-analysis", "args": {"weeks": 12, "bogus": 1}}))
    assert extract_quick_action(ok) == {"skill": "trend-analysis", "args": {"weeks": 12, "bogus": 1}}
    assert [p.text for p in ok.parts] == ["Trends"]

    for bad in (
        {"skill": "workout-analysis", "args": {"date_str": "2026-13-45"}},
        {"skill": "workout-analysis", "args": {"sport": "swim"}},
        {"skill": "plan-builder:apply", "args": {"staged_id": "0f8fad5b-d9cb-469f-a165-70867728950e", "week": 0}},
        {"skill": "plan-builder:delete", "args": {"start_date": "2027-01-04", "end_date": "2027-02-01", "delete_events": "yes"}},
        {"skill": "workout-creator", "args": {"staged_id": "../../etc"}},
        {"skill": "year-review", "args": {"year": True}},
        {"skill": "nope"},
    ):
        assert extract_quick_action(msg("x", marker(bad))) is None, bad
    for good in (
        {"skill": "workout-analysis", "args": {"date_str": "today", "sport": "bike"}},
        {"skill": "plan-builder:intake", "args": {"start_date": "2027-01-04", "end_date": "2027-02-28", "mode": "overhaul"}},
        {"skill": "check-in-report:project", "args": {"refresh_analysis_cache": True}},
        {"skill": "check-in-report"},
    ):
        assert extract_quick_action(msg("x", marker(good))) == good, good
