"""Behavioural test for ADK-to-UI SSE event translation and end-to-end connect -> onboarding -> chat flow."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
import httpx
import pytest

from app.agent_client import AgentRuntimeClient
from app.events import TurnEventTranslator
from app.settings import Settings
from conftest import AUDIENCE, EMAIL, build_test_app


def test_event_translator_and_connect_onboarding_chat_sse_flow():
    tr = TurnEventTranslator()

    # Thinking part -> status thinking (no raw thought text leaked)
    assert tr.feed({"author": "coaching_agent", "content": {"parts": [{"thought": True, "text": "secret plan"}]}}) == [
        ("status", {"phase": "thinking"})
    ]

    # Tool call
    assert tr.feed({"author": "coaching_agent", "content": {"parts": [{"functionCall": {"name": "fetch_checkin_data"}}]}}) == [
        ("tool", {"name": "fetch_checkin_data", "label": "Pulling 14 days of TrainingPeaks data", "state": "start"})
    ]

    # Tool response with both whitelisted checkin_report_data and internal non-whitelisted state keys
    evs = tr.feed(
        {
            "author": "coaching_agent",
            "actions": {
                "stateDelta": {"user_profile": {"email": "private"}, "checkin_tables": "| table |"},
                # UI-only report payloads arrive as render_ui_widgets (shared/ui_channel.report), not state.
                "renderUiWidgets": [{
                    "id": "report:checkin_report_data:c0", "provider": "running_coach",
                    "payload": {"kind": "report", "data": {"key": "checkin_report_data",
                                                           "report": {"version": 1, "ctl": {"current": 62.4}}}},
                }],
            },
            "content": {"parts": [{"functionResponse": {"name": "fetch_checkin_data", "response": {"result": "ok"}}}]},
        }
    )
    assert evs == [
        ("report", {"kind": "checkin", "data": {"version": 1, "ctl": {"current": 62.4}}}),
        ("tool", {"name": "fetch_checkin_data", "label": "Pulling 14 days of TrainingPeaks data", "state": "done"}),
    ]

    # Partial text chunk + final spliced text
    assert tr.feed({"author": "coaching_agent", "partial": True, "content": {"parts": [{"text": "## Check-in"}]}}) == [
        ("delta", {"text": "## Check-in"})
    ]
    assert tr.feed({"author": "coaching_agent", "partial": False, "content": {"parts": [{"text": "## Check-in\nFull"}]}}) == [
        ("message", {"text": "## Check-in\nFull", "kind": "checkin"})
    ]

    # A tool's coded reply (UI widget; the turn ends without an LLM call) joins the turn's message.
    tr_reply = TurnEventTranslator()
    tr_reply.feed({"author": "coaching_agent", "content": {"parts": [{"text": "Move it: TSB is -18."}]}})
    stage_done = {"functionResponse": {"name": "stage_workout_changes", "response": {"result": "{}"}}}
    widget = {"id": "reply:c1", "provider": "running_coach", "payload": {"kind": "reply", "data": {"text": "📋 1 change staged."}}}
    assert tr_reply.feed({"author": "coaching_agent", "actions": {"skipSummarization": True, "renderUiWidgets": [widget]},
                          "content": {"parts": [stage_done]}}) == [
        ("tool", {"name": "stage_workout_changes", "label": "Staging plan changes", "state": "done"}),
        ("message", {"text": "Move it: TSB is -18.\n\n📋 1 change staged.", "kind": "chat"}),
    ]
    other = {**widget, "provider": "someone_else"}
    assert TurnEventTranslator().feed({"author": "coaching_agent", "actions": {"renderUiWidgets": [other]}}) == []

    # Audit report payload is also whitelisted
    tr_audit = TurnEventTranslator()
    audit_evs = tr_audit.feed(
        {
            "author": "coaching_agent",
            "actions": {"render_ui_widgets": [{
                "id": "report:audit_report_data:c1", "provider": "running_coach",
                "payload": {"kind": "report", "data": {"key": "audit_report_data", "report": {"version": 1, "weeks": []}}},
            }]},
            "content": {"parts": [{"text": "Audit summary"}]},
        }
    )
    assert audit_evs == [
        ("report", {"kind": "audit", "data": {"version": 1, "weeks": []}}),
        ("message", {"text": "Audit summary", "kind": "audit"}),
    ]

    # Workout banner payload is whitelisted too
    tr_workout = TurnEventTranslator()
    workout_evs = tr_workout.feed(
        {
            "author": "coaching_agent",
            "actions": {"stateDelta": {"workout_report_data": {"version": 1, "tiles": []}}},
            "content": {"parts": [{"text": "### 🎯 Execution"}]},
        }
    )
    assert workout_evs == [
        ("report", {"kind": "workout", "data": {"version": 1, "tiles": []}}),
        ("message", {"text": "### 🎯 Execution", "kind": "workout"}),
    ]

    # Staged workout changes -> "staged" card event; recommendations text + coded staged line both stay.
    staged = {"staged_id": "s-1", "changes": [{"kind": "workout", "action": "update", "title": "Tempo"}]}
    tr_stage = TurnEventTranslator()
    assert tr_stage.feed({"author": "coaching_agent", "partial": True, "content": {"parts": [{"text": "### Recs"}]}}) == [
        ("delta", {"text": "### Recs"})
    ]
    assert tr_stage.feed({"author": "coaching_agent", "content": {"parts": [
        {"text": "### Recommendations"}, {"functionCall": {"name": "stage_workout_changes"}}]}}) == [
        ("tool", {"name": "stage_workout_changes", "label": "Staging plan changes", "state": "start"}),
        ("message", {"text": "### Recommendations", "kind": "chat"}),
    ]
    assert tr_stage.feed({
        "author": "coaching_agent",
        "actions": {"stateDelta": {"staged_workout_changes": staged}},
        "content": {"parts": [{"functionResponse": {"name": "stage_workout_changes", "response": {"result": "{}"}}}]},
    }) == [
        ("staged", staged),
        ("tool", {"name": "stage_workout_changes", "label": "Staging plan changes", "state": "done"}),
    ]
    assert tr_stage.feed({"author": "coaching_agent", "partial": True, "content": {"parts": [{"text": "📋 1 change"}]}}) == [
        ("delta", {"text": "\n\n📋 1 change"})
    ]
    assert tr_stage.feed({"author": "coaching_agent", "content": {"parts": [{"text": "📋 1 change staged."}]}}) == [
        ("message", {"text": "### Recommendations\n\n📋 1 change staged.", "kind": "chat"})
    ]

    # Schedule payload (`get_schedule`) emits a "schedule" SSE event, including alongside "staged" in edit turns.
    sched_payload = {"version": 1, "window": {"start": "2026-11-02", "end": "2026-11-08"}, "weeks": []}
    tr_sched = TurnEventTranslator()
    assert tr_sched.feed({
        "author": "coaching_agent",
        "actions": {"stateDelta": {"schedule_data": sched_payload}},
        "content": {"parts": [{"functionResponse": {"name": "get_schedule", "response": {"result": "### Schedule"}}}]},
    }) == [
        ("schedule", sched_payload),
        ("tool", {"name": "get_schedule", "label": "Checking your TrainingPeaks calendar", "state": "done"}),
    ]
    assert tr_sched.feed({
        "author": "coaching_agent",
        "actions": {"stateDelta": {"staged_workout_changes": staged}},
        "content": {"parts": [{"functionResponse": {"name": "stage_workout_changes", "response": {"result": "{}"}}}]},
    }) == [
        ("staged", staged),
        ("tool", {"name": "stage_workout_changes", "label": "Staging plan changes", "state": "done"}),
    ]

    # Applying: staged key cleared (None, ignored) and an "applied" event marks the card.
    tr_apply = TurnEventTranslator()
    assert tr_apply.feed({
        "author": "coaching_agent",
        "actions": {"stateDelta": {"staged_workout_changes": None,
                                   "applied_workout_changes": {"staged_id": "s-1", "applied": 1, "failed": 0}}},
        "content": {"parts": [{"functionResponse": {"name": "apply_staged_changes", "response": {"result": "{}"}}}]},
    }) == [
        ("applied", {"staged_id": "s-1", "applied": 1, "failed": 0}),
        ("tool", {"name": "apply_staged_changes", "label": "Updating TrainingPeaks", "state": "done"}),
    ]

    # End-to-end API flow: connect -> onboarding profile edit -> chat SSE & session lifecycle
    app, _, agent = build_test_app()
    headers = {"X-Goog-IAP-JWT-Assertion": "valid-jwt"}
    with TestClient(app) as client:
        me0 = client.get("/api/me", headers=headers)
        assert me0.status_code == 200
        assert "Content-Security-Policy" in me0.headers
        assert me0.json()["profile_state"] == "none"

        conn = client.post("/api/trainingpeaks/connect", json={"cookie": "validcookie123"}, headers=headers)
        assert conn.status_code == 200
        assert conn.json()["profile_state"] == "needs_onboarding"

        edited = client.put(
            "/api/profile",
            headers=headers,
            json={
                "location": "Boulder, CO",
                "goal_type": "single",
                "training_goal": "Sub-3:30 Marathon",
                "timeline": "2027-04-11",
                "shoe_rotation": {"easy": "Asics Superblast 2"},
            },
        )
        assert edited.status_code == 200
        assert edited.json()["profile_state"] == "ready"
        assert edited.json()["profile"]["email"] == EMAIL

        assert client.get("/api/session", headers=headers).status_code == 404

        chat = client.post("/api/chat", json={"message": "Checking in"}, headers=headers)
        assert chat.status_code == 200
        assert "event: message" in chat.text
        assert "event: done" in chat.text
        assert agent.created_sessions == 1
        assert agent.calls[0]["session_id"] == "sess-new-1"
        assert agent.calls[0]["user_id"] == f"web_{EMAIL}"
        assert agent.calls[0]["auth_email"] == EMAIL
        assert agent.calls[0]["quick_action"] is None  # typed chat: full LLM routing and tool calling

        chat2 = client.post(
            "/api/chat",
            json={"message": "Follow up", "session_id": "sess-new-1"},
            headers=headers,
        )
        assert chat2.status_code == 200
        assert agent.created_sessions == 1
        assert agent.calls[1]["session_id"] == "sess-new-1"

        # Another quick-action button click (no session_id) starts a brand-new session and forwards its action
        chat3 = client.post(
            "/api/chat",
            json={"message": "Analyze today's run", "action": {"skill": "workout-analysis"}},
            headers=headers,
        )
        assert chat3.status_code == 200
        assert agent.created_sessions == 2
        assert agent.calls[2]["session_id"] == "sess-new-2"
        assert agent.calls[2]["quick_action"] == {
            "skill": "workout-analysis", "args": {"date_str": "today", "sport": "run"},
        }

        audit = client.post(
            "/api/chat",
            json={"message": "Audit my schedule", "action": {
                "skill": "plan-audit", "start_date": "2026-11-02", "end_date": "2026-12-27"}},
            headers=headers,
        )
        assert audit.status_code == 200
        assert agent.calls[3]["quick_action"] == {
            "skill": "plan-audit", "args": {"start_date": "2026-11-02", "end_date": "2026-12-27"},
        }

        # "Update TrainingPeaks" button: forwards the staged set id; never creates a session of its own.
        staged_id = "0f8fad5b-d9cb-469f-a165-70867728950e"
        apply = client.post(
            "/api/chat",
            json={"message": "Update TrainingPeaks", "session_id": "sess-new-2",
                  "action": {"skill": "workout-creator", "staged_id": staged_id}},
            headers=headers,
        )
        assert apply.status_code == 200
        assert agent.calls[4]["session_id"] == "sess-new-2"
        assert agent.calls[4]["quick_action"] == {"skill": "workout-creator", "args": {"staged_id": staged_id}}

        # Only allowlisted skills with valid arguments are forwarded.
        for bad in (
            {"skill": "workout-creator"},
            {"skill": "workout-creator", "staged_id": "not-a-uuid"},
            {"skill": "trend-analysis", "weeks": 500},
            {"skill": "plan-audit", "start_date": "next monday"},
            {"skill": "check-in-report", "extra": "x"},
        ):
            rejected = client.post("/api/chat", json={"message": "x", "action": bad}, headers=headers)
            assert rejected.status_code == 422, bad
        assert len(agent.calls) == 5

        # Clicking "New conversation" creates a new session immediately
        new_sess = client.post("/api/session/new", headers=headers)
        assert new_sess.status_code == 200
        assert new_sess.json()["session_id"] == "sess-new-4"
        assert agent.created_sessions == 4

        # Next message uses the session created by "New conversation"
        chat4 = client.post(
            "/api/chat",
            json={"message": "Hello in new session", "session_id": "sess-new-4"},
            headers=headers,
        )
        assert chat4.status_code == 200
        assert agent.created_sessions == 4
        assert agent.calls[5]["session_id"] == "sess-new-4"


def test_turn_event_translator_accumulates_token_usage_without_double_counting_partials():
    tr = TurnEventTranslator()

    # Call 1 (tool routing): partial chunk carries usageMetadata first, then partial=False repeats it.
    call1_usage = {
        "promptTokenCount": 4859,
        "candidatesTokenCount": 76,
    }
    assert tr.feed(
        {
            "id": "ev-call-1-partial",
            "author": "coaching_agent",
            "partial": True,
            "content": {"parts": [{"functionCall": {"name": "fetch_plan_audit_data"}}]},
            "usageMetadata": call1_usage,
        }
    ) == [
        ("tool", {"name": "fetch_plan_audit_data", "label": "Auditing weekly schedule & calendar notes", "state": "start"})
    ]

    assert tr.feed(
        {
            "id": "ev-call-1-final",
            "author": "coaching_agent",
            "partial": False,
            "content": {"parts": [{"functionCall": {"name": "fetch_plan_audit_data"}}]},
            "usageMetadata": call1_usage,
        }
    ) == [
        ("tool", {"name": "fetch_plan_audit_data", "label": "Auditing weekly schedule & calendar notes", "state": "start"}),
        (
            "usage",
            {
                "input_tokens": 4859,
                "cached_tokens": 0,
                "output_tokens": 76,
                "calls": 1,
                "steps": [{"input_tokens": 4859, "cached_tokens": 0, "output_tokens": 76}],
            },
        ),
    ]

    # Re-emitting the same event id (e.g. ADK artifact split) does not double-count.
    assert tr.feed({"id": "ev-call-1-final", "author": "coaching_agent", "usageMetadata": call1_usage}) == []

    # Call 2 (final answer with cached prefix + thinking tokens): sums cleanly across both calls.
    call2_evs = tr.feed(
        {
            "id": "ev-call-2-final",
            "author": "coaching_agent",
            "partial": False,
            "content": {"parts": [{"text": "### Assessment\nLooks solid."}]},
            "usage_metadata": {
                "prompt_token_count": 6550,
                "cached_content_token_count": 4284,
                "candidates_token_count": 269,
                "thoughts_token_count": 100,
            },
        }
    )
    assert call2_evs == [
        ("message", {"text": "### Assessment\nLooks solid.", "kind": "audit"}),
        (
            "usage",
            {
                "input_tokens": 11409,
                "cached_tokens": 4284,
                "output_tokens": 445,
                "calls": 2,
                "steps": [
                    {"input_tokens": 4859, "cached_tokens": 0, "output_tokens": 76},
                    {"input_tokens": 6550, "cached_tokens": 4284, "output_tokens": 369},
                ],
            },
        ),
    ]

    # modelVersion / model_version is attached per step when present (e.g. hedged fallback turns), omitted when blank.
    tr_model = TurnEventTranslator()
    tr_model.feed({
        "id": "ev-m1",
        "author": "coaching_agent",
        "partial": False,
        "modelVersion": "gemini-4-argon",
        "usageMetadata": {"promptTokenCount": 5000, "cachedContentTokenCount": 3000, "candidatesTokenCount": 50},
    })
    tr_model.feed({
        "id": "ev-m2",
        "author": "coaching_agent",
        "partial": False,
        "model_version": "gemini-4-hydrogen",
        "usage_metadata": {"prompt_token_count": 5944, "candidates_token_count": 113, "thoughts_token_count": 198},
    })
    m3 = tr_model.feed({
        "id": "ev-m3",
        "author": "coaching_agent",
        "partial": False,
        "modelVersion": "   ",
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10},
    })
    assert m3 == [
        (
            "usage",
            {
                "input_tokens": 11044,
                "cached_tokens": 3000,
                "output_tokens": 371,
                "calls": 3,
                "steps": [
                    {"input_tokens": 5000, "cached_tokens": 3000, "output_tokens": 50, "model": "gemini-4-argon"},
                    {"input_tokens": 5944, "cached_tokens": 0, "output_tokens": 311, "model": "gemini-4-hydrogen"},
                    {"input_tokens": 100, "cached_tokens": 0, "output_tokens": 10},
                ],
            },
        )
    ]


def test_agent_runtime_client_collapses_multiline_http_500_body_onto_single_line():
    multiline_500 = '{\n  "detail": "Fail to load \'running_coach\' module. SyntaxError: unmatched \'[\'"\n}\n'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, content=multiline_500.encode("utf-8"))

    settings = Settings(
        auth_mode="iap",
        iap_audience=AUDIENCE,
        dev_user_email=None,
        project_id="test-project",
        firestore_database="running-coach",
        tp_cookie_kms_key="projects/p/locations/europe-west4/keyRings/r/cryptoKeys/k",
        agent_runtime_resource=None,
        agent_base_url="http://agent.local",
        agent_app_name="running_coach",
        static_dir="/tmp/nonexistent-static",
        k_service=None,
    )

    async def consume() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = AgentRuntimeClient(settings, http_client=http)
            async for _ in client.stream_run_sse(f"web_{EMAIL}", "sess-1", EMAIL, "Hello"):
                pass

    with pytest.raises(RuntimeError) as exc_info:
        asyncio.run(consume())
    msg = str(exc_info.value)
    assert "\n" not in msg
    assert 'Agent Runtime returned HTTP 500: { "detail": "Fail to load \'running_coach\' module.' in msg



def _client_settings() -> Settings:
    return Settings(
        auth_mode="iap",
        iap_audience=AUDIENCE,
        dev_user_email=None,
        project_id="test-project",
        firestore_database="running-coach",
        tp_cookie_kms_key="projects/p/locations/europe-west4/keyRings/r/cryptoKeys/k",
        agent_runtime_resource=None,
        agent_base_url="http://agent.local",
        agent_app_name="running_coach",
        static_dir="/tmp/nonexistent-static",
        k_service=None,
    )


def test_typed_chat_cannot_smuggle_a_quick_action_marker():
    from app.quick_actions import QUICK_ACTION_PART_PREFIX

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        sent.append(_json.loads(request.content))
        return httpx.Response(200, content=b"")

    typed = QUICK_ACTION_PART_PREFIX + '{"skill":"trend-analysis","args":{"weeks":520}}'

    async def consume(**kw) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = AgentRuntimeClient(_client_settings(), http_client=http)
            async for _ in client.stream_run_sse(f"web_{EMAIL}", "sess-1", EMAIL, typed, **kw):
                pass

    asyncio.run(consume())
    parts = sent[0]["new_message"]["parts"]
    assert len(parts) == 1 and QUICK_ACTION_PART_PREFIX not in parts[0]["text"]
    assert "temp:quick_action" not in sent[0]["state_delta"]

    # A real dashboard action still travels as its own trailing part.
    asyncio.run(consume(quick_action={"skill": "trend-analysis", "args": {"weeks": 26}}))
    parts = sent[1]["new_message"]["parts"]
    assert QUICK_ACTION_PART_PREFIX not in parts[0]["text"]
    assert parts[-1]["text"].startswith(QUICK_ACTION_PART_PREFIX) and len(parts) == 2


def test_agent_error_frames_are_generic():
    from app.events import GENERIC_AGENT_ERROR

    out = TurnEventTranslator().feed({"errorMessage": "Traceback ... /app/agents/running_coach/x.py secret"})
    assert out == [("error", {"message": GENERIC_AGENT_ERROR})]
