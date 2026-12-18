"""Tests for `model_callbacks.py`: thought stripping, static schema cleanup, `InternalTool`, and transient skills."""

import asyncio
import base64
import re
from types import SimpleNamespace

from google.adk.integrations.firestore.firestore_session_service import FirestoreSessionService
from google.adk.models.llm_request import LlmRequest
from google.adk.sessions.session import Session
from google.genai import types

from running_coach.coach.coaching.model_callbacks import (
    SKILL_PROTOCOL_START,
    InternalTool,
    apply_thinking_policy,
    clean_tool_declarations,
    inject_active_skill_protocol,
    strip_stale_thoughts,
)
from running_coach.coach.model_config import SKIP_SIGNATURE
from running_coach.integrations.session_service import CoachFirestoreSessionService
from running_coach.shared.skill_protocol import strip_protocol, with_protocol, with_workout_protocol
from running_coach.integrations.trainingpeaks import credentials

SIG = b"sig"


def _user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


def _model(*parts: types.Part) -> types.Content:
    return types.Content(role="model", parts=list(parts))


def _call(name: str, sig: bytes = SIG) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=name, args={}), thought_signature=sig)


def _resp(name: str, text: str = "ok") -> types.Content:
    return types.Content(
        role="user",
        parts=[types.Part(function_response=types.FunctionResponse(name=name, response={"result": text}))],
    )


def test_strip_stale_thoughts_drops_thought_and_empty_parts_while_preserving_signatures():
    req = LlmRequest(contents=[
        _user("audit my plan"),
        _model(
            types.Part(text="thinking...", thought=True),
            _call("fetch_plan_audit_data", sig=SKIP_SIGNATURE),
        ),
        _resp("fetch_plan_audit_data"),
        _model(types.Part(text="### Assessment", thought_signature=SIG), types.Part(text="", thought_signature=SIG)),
        _user("yes update it"),
        _model(
            types.Part(text="active turn thought...", thought=True),
            _call("stage_workout_changes", sig=SIG),
            types.Part(text=""),
        ),
        _resp("stage_workout_changes"),
    ])
    strip_stale_thoughts(None, req)
    out = req.contents
    assert len(out) == 7
    first_model, second_model, active_model = out[1], out[3], out[5]
    assert [p.function_call.name for p in first_model.parts] == ["fetch_plan_audit_data"]
    assert first_model.parts[0].thought_signature == SKIP_SIGNATURE
    assert all(not p.thought for p in first_model.parts + second_model.parts + active_model.parts)
    assert [p.text for p in second_model.parts] == ["### Assessment"]
    assert second_model.parts[0].thought_signature == SIG
    assert len(active_model.parts) == 1
    assert active_model.parts[0].function_call.name == "stage_workout_changes"
    assert active_model.parts[0].thought_signature == SIG


def test_strip_stale_thoughts_drops_completed_terminal_staging_signatures_only():
    req = LlmRequest(contents=[
        _user("adjust my next 2 weeks"),
        _model(
            types.Part(text="routing thought", thought=True),
            _call("get_schedule", sig=b"routing-sig"),
            _call("analyze_workout", sig=None),
        ),
        types.Content(
            role="user",
            parts=[
                types.Part(function_response=types.FunctionResponse(name="get_schedule", response={"result": "ok"})),
                types.Part(function_response=types.FunctionResponse(name="analyze_workout", response={"result": "ok"})),
            ],
        ),
        _model(
            types.Part(text="long synthesis thought", thought=True),
            _call("stage_workout_changes", sig=b"huge-stage-sig"),
            types.Part(text=""),
        ),
        _resp("stage_workout_changes", '{"staged": 6}'),
        _user("what about building a new block?"),
        _model(_call("stage_training_plan", sig=b"huge-plan-sig")),
        _resp("stage_training_plan", '{"staged": 1}'),
        _user("so no threshold this week"),
    ])
    strip_stale_thoughts(None, req)
    # Intermediate routing call keeps its signature verbatim (preserves prefix cache).
    assert req.contents[1].parts[0].thought_signature == b"routing-sig"
    # Completed-turn terminal staging calls drop their signatures (never in prior prefix; saves decrypted tokens).
    assert req.contents[3].parts[0].function_call.name == "stage_workout_changes"
    assert req.contents[3].parts[0].thought_signature is None
    assert req.contents[6].parts[0].function_call.name == "stage_training_plan"
    assert req.contents[6].parts[0].thought_signature is None


def test_internal_tool_emits_zero_declarations_and_clean_tool_declarations_strips_noise():
    async def secret_op() -> str:
        return "done"

    internal = InternalTool(secret_op)
    req = LlmRequest(
        contents=[_user("hi")],
        config=types.GenerateContentConfig(
            tools=[
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name="analyze_workout",
                            parameters_json_schema={
                                "type": "object",
                                "title": "analyzeParams",
                                "properties": {
                                    "date_str": {"type": "string", "title": "Date", "default": None, "nullable": True},
                                    "query": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None},
                                    "models": {
                                        "anyOf": [{"items": {"type": "string"}, "type": "array"}, {"type": "null"}],
                                        "default": None,
                                    },
                                    "mixed": {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
                                    "include_weather": {"type": "boolean", "default": True},
                                    "include_recovery": {"type": "boolean", "default": True},
                                },
                            },
                            response_json_schema={"type": "string"},
                        ),
                        types.FunctionDeclaration(
                            name="apply_staged_changes",
                            parameters_json_schema={
                                "type": "object",
                                "properties": {"staged_id": {"type": "string", "nullable": True}},
                            },
                            response_json_schema={"type": "string"},
                        ),
                    ]
                )
            ]
        ),
    )
    asyncio.run(internal.process_llm_request(tool_context=None, llm_request=req))
    clean_tool_declarations(req)
    by_name = {d.name: d for t in req.config.tools for d in t.function_declarations}
    assert "secret_op" not in by_name
    assert by_name["analyze_workout"].parameters_json_schema == {
        "type": "object",
        "properties": {
            # Vertex `nullable: true` is dropped and Pydantic `Optional[X]` collapses to `X`:
            # optionality is already "not in `required`".
            "date_str": {"type": "string"},
            "query": {"type": "string"},
            "models": {"items": {"type": "string"}, "type": "array"},
            "mixed": {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
        },
    }
    assert by_name["analyze_workout"].response_json_schema is None
    assert by_name["apply_staged_changes"].parameters_json_schema is None
    assert by_name["apply_staged_changes"].response_json_schema is None


def _protocols(req: LlmRequest) -> list[str]:
    """Every `<skill_protocol name=...>` tag in `contents` (text parts and tool results)."""
    blob = "\n".join(
        (p.text or "") + (str(p.function_response.response) if p.function_response else "")
        for c in req.contents
        for p in c.parts or []
    )
    return re.findall(r'<skill_protocol name="([^"]+)"', blob)


def test_report_rubrics_come_back_with_the_tool_result():
    assert with_protocol("Error: TP down.", "plan-audit") == "Error: TP down."
    assert with_protocol("", "plan-audit") == ""
    audit = with_protocol("### Training Plan Audit", "plan-audit")
    assert audit.startswith("### Training Plan Audit\n\n")
    assert '<skill_protocol name="plan-audit" scope="immediately-following-reply-only">\n' in audit
    assert audit.endswith("</skill_protocol>") and strip_protocol(audit) == "### Training Plan Audit"
    trend = with_protocol("### Trends", "trend-analysis")
    assert "### Next Block: Top 3" in trend  # trend PROMPT.md
    bike = with_workout_protocol("### Workout Analysis [2] Morning Bike (Bike)", "Bike", standalone=True)
    run = with_workout_protocol("### Workout Analysis [1] Easy (Run)", "Run", standalone=True)
    assert '<skill_protocol name="bike-workout-analysis"' in bike and '<skill_protocol name="workout-analysis"' in run
    # Multi-tool schedule/edit turns: no report rubric.
    assert with_workout_protocol("### Workout Analysis [1] Easy (Run)", "Run", standalone=False) == (
        "### Workout Analysis [1] Easy (Run)"
    )


def test_inject_active_skill_protocol_attaches_transiently_only_when_needed():
    plain_req = LlmRequest(contents=[_user("Should I wear carbon shoes?")])
    inject_active_skill_protocol(SimpleNamespace(state={}), plain_req)
    assert len(plain_req.contents) == 1

    sched_req = LlmRequest(contents=[
        _user("What's my workout tomorrow?"),
        _model(_call("get_schedule")),
        _resp("get_schedule", "### Workout (2026-11-17)"),
    ])
    inject_active_skill_protocol(SimpleNamespace(state={}), sched_req)
    assert _protocols(sched_req) == []

    # Report results carry their rubric: nothing is pinned or appended, now or on later turns.
    audit = with_protocol("### Training Plan Audit", "plan-audit")
    active_audit = LlmRequest(contents=[_user("Audit my plan"), _model(_call("fetch_plan_audit_data")), _resp("fetch_plan_audit_data", audit)])
    inject_active_skill_protocol(SimpleNamespace(state={}), active_audit)
    assert len(active_audit.contents) == 3 and _protocols(active_audit) == ["plan-audit"]
    followup = LlmRequest(contents=[*active_audit.contents, _model(types.Part(text="### Assessment")), _user("What about Week 3?")])
    inject_active_skill_protocol(SimpleNamespace(state={}), followup)
    assert len(followup.contents) == 5 and _protocols(followup) == ["plan-audit"]

    # A report rubric from an earlier turn does not block later `shoe-advisor` turns.
    shoe_after_audit = LlmRequest(contents=[
        *followup.contents,
        _model(_call("lookup_shoes")),
        _resp("lookup_shoes", "### Verified Shoe Specs\n- **Brooks Ghost 18**: Drop 10mm"),
    ])
    inject_active_skill_protocol(SimpleNamespace(state={}), shoe_after_audit)
    assert '<skill_protocol name="shoe-advisor">' in (shoe_after_audit.contents[-1].parts[0].text or "")

    # Goal, custom, overhaul, and 52w-capped PLAN CONTEXT all attach `plan-builder` directly on Turn 1.
    for ctx_body in (
        "PLAN CONTEXT (new): 2026-11-30 → 2027-02-21",
        "PLAN CONTEXT (new): 2027-06-14 → 2027-07-20 · 6 weeks\n\n"
        "Target block: Custom block (no goal race in window; no race taper).",
        "PLAN CONTEXT (overhaul): 2026-12-17 → 2027-02-07 · 8 weeks",
        "PLAN CONTEXT (new): 2026-11-02 → 2027-10-31 · 52 weeks\n\n"
        "Target block: Sub-3:15 Marathon on 2028-04-16 (window capped at 52 weeks; race is outside window)",
    ):
        req = LlmRequest(contents=[
            _user("Build plan · Run: 5/wk"),
            _model(_call("fetch_plan_context")),
            _resp("fetch_plan_context", ctx_body),
        ])
        inject_active_skill_protocol(SimpleNamespace(state={}, invocation_id="inv-in"), req)
        tail = req.contents[-1].parts[0].text or ""
        assert '<skill_protocol name="plan-builder">' in tail
        assert "plan-intake" not in tail

    # Errors from fetch_plan_context and unapplied mode="delete" previews never inject `plan-builder`.
    err_intake = LlmRequest(contents=[
        _user("Build a custom block"),
        _model(_call("fetch_plan_context")),
        _resp("fetch_plan_context", "Error: end_date (2027-06-01) must be on or after start_date (2027-06-14)."),
    ])
    inject_active_skill_protocol(SimpleNamespace(state={}, invocation_id="inv-err"), err_intake)
    assert _protocols(err_intake) == []

    del_req = LlmRequest(contents=[_user("What does deleting keep?")])
    inject_active_skill_protocol(
        SimpleNamespace(state={"staged_training_plan": {"staged_id": "del-1", "mode": "delete"}}),
        del_req,
    )
    assert _protocols(del_req) == []

    pb_req = LlmRequest(contents=[
        _user("Build a plan"),
        _model(_call("fetch_plan_context")),
        _resp("fetch_plan_context", "PLAN CONTEXT (new): 2026-11-30 → 2027-02-21"),
        _model(types.Part(text="How many days can you run?")),
        _user("5 days, Sunday long run"),
    ])
    inject_active_skill_protocol(SimpleNamespace(state={}, invocation_id="inv-stage"), pb_req)
    assert '<skill_protocol name="plan-builder">' in (pb_req.contents[-1].parts[-1].text or "")

    # 4g: an old unapplied staged plan alone does not attach plan-builder to unrelated chat turns...
    old_staged = {"staged_training_plan": {"staged_id": "pl-7", "mode": "new"}}
    unrelated = LlmRequest(contents=[_user("Should I wear carbon shoes for my 10K?")])
    inject_active_skill_protocol(SimpleNamespace(state=old_staged), unrelated)
    assert _protocols(unrelated) == []
    # ...but plan-related turns (e.g. revisions after compaction dropped PLAN CONTEXT) get it + the staged_id hint.
    revise = LlmRequest(contents=[_user("Make the plan's Saturday long runs 18 km")])
    inject_active_skill_protocol(SimpleNamespace(state=old_staged), revise)
    tail = revise.contents[-1].parts[0].text or ""
    assert '<skill_protocol name="plan-builder">' in tail and 'staged_id="pl-7"' in tail
    applied = {**old_staged, "applied_training_plan": {"staged_id": "pl-7", "done": True}}
    revise_applied = LlmRequest(contents=[_user("Make the plan's Saturday long runs 18 km")])
    inject_active_skill_protocol(SimpleNamespace(state=applied), revise_applied)
    assert _protocols(revise_applied) == []

    # Non-report rubrics (`shoe-advisor`, `nutrition-planner`) stay transient: none on follow-up chat turns.
    for tool_name, payload in (
        ("lookup_shoes", "### Verified Shoe Specs\n- **Brooks Ghost 18**: Drop 10mm"),
        ("fetch_nutrition_context", "### Nutrition Context"),
    ):
        active = LlmRequest(contents=[_user("Help"), _model(_call(tool_name)), _resp(tool_name, payload)])
        inject_active_skill_protocol(SimpleNamespace(state={}), active)
        assert _protocols(active) == [{"lookup_shoes": "shoe-advisor"}.get(tool_name, "nutrition-planner")]
        transient_followup = LlmRequest(contents=[
            _user("Help"),
            _model(_call(tool_name)),
            _resp(tool_name, payload),
            _model(types.Part(text="Here you go.")),
            _user("Thanks, one more question"),
        ])
        inject_active_skill_protocol(SimpleNamespace(state={}), transient_followup)
        assert _protocols(transient_followup) == []

    shoe_err_req = LlmRequest(contents=[
        _user("Tell me about Adios Pro 5"),
        _model(_call("lookup_shoes")),
        _resp("lookup_shoes", "Error: Live running shoe lookup is temporarily unavailable."),
    ])
    inject_active_skill_protocol(SimpleNamespace(state={}), shoe_err_req)
    assert _protocols(shoe_err_req) == []

    # A report result after a shoe lookup in the same step: the report rubric wins, no extra tail.
    shoe_then_report = LlmRequest(contents=[
        _user("Shoes and a check-in"),
        _model(_call("lookup_shoes")),
        _resp("lookup_shoes", "### Verified Shoe Specs"),
        _model(_call("fetch_checkin_data")),
        _resp("fetch_checkin_data", with_protocol("### Check-in", "check-in-report")),
    ])
    inject_active_skill_protocol(SimpleNamespace(state={}), shoe_then_report)
    assert _protocols(shoe_then_report) == ["check-in-report"]


def test_warm_staging_retries_keep_medium_thinking():
    ctx = SimpleNamespace(state={}, invocation_id="inv-warm")
    retry_req = LlmRequest(contents=[
        _user("Swap Thursday to a custom pyramid session"),
        _model(_call("stage_workout_changes")),
        _resp("stage_workout_changes", '{"staged": 0, "needs_structure": [{}]}'),
    ])
    assert apply_thinking_policy(ctx, retry_req) is None
    assert retry_req.config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM


def test_create_session_does_not_append_greeting_event(monkeypatch):
    svc = object.__new__(CoachFirestoreSessionService)
    appended = []

    async def fake_super_create(self, *, app_name, user_id, state=None, session_id=None):
        return Session(id=session_id or "s1", app_name=app_name, user_id=user_id, state=state or {})

    async def fake_append(session, event):
        appended.append(event)
        return event

    monkeypatch.setattr(FirestoreSessionService, "create_session", fake_super_create)
    monkeypatch.setattr(svc, "append_event", fake_append)

    session = asyncio.run(svc.create_session(app_name="running_coach", user_id="u1", state={"__k": "v"}))
    assert session.state == {"__k": "v"}
    assert appended == [] and session.events == []


def test_get_runner_tp_cookie_singleflights_concurrent_kms_decrypts(monkeypatch):
    credentials.clear_tp_credential_cache()
    reads, decrypts = 0, 0

    async def fake_read(collection: str, doc_id: str):
        nonlocal reads
        reads += 1
        await asyncio.sleep(0.01)
        return {"cookie_ciphertext": base64.b64encode(b"cipher-bytes").decode("ascii")}

    def fake_decrypt(request: dict):
        nonlocal decrypts
        decrypts += 1
        return SimpleNamespace(plaintext=b"tp-secret-cookie")

    monkeypatch.setattr(credentials, "read_document", fake_read)
    monkeypatch.setattr(credentials, "tp_cookie_kms_key", lambda: "projects/p/locations/l/keyRings/r/cryptoKeys/k")
    monkeypatch.setattr(credentials, "_get_kms_client", lambda: SimpleNamespace(decrypt=fake_decrypt))

    async def run():
        return await asyncio.gather(*(credentials.get_runner_tp_cookie("runner_1") for _ in range(5)))

    try:
        cookies = asyncio.run(run())
        assert cookies == ["tp-secret-cookie"] * 5
        assert reads == 1 and decrypts == 1
    finally:
        credentials.clear_tp_credential_cache()


def test_fallback_gemini_ttfc_timeout_429_and_signature_normalization(monkeypatch):
    from google.adk.models.google_llm import Gemini
    from google.adk.models.llm_response import LlmResponse
    from google.genai.errors import ClientError
    from running_coach.coach import model_config
    from running_coach.coach.model_config import FallbackGemini, SKIP_SIGNATURE

    span_attrs: dict[str, object] = {}

    class FakeSpan:
        def set_attribute(self, k: str, v: object) -> None:
            span_attrs[k] = v

    monkeypatch.setattr(model_config.trace, "get_current_span", lambda: FakeSpan())

    calls: list[str] = []
    closed_primary = False
    mode = "stall_primary"

    async def fake_super_gen(self, llm_request: LlmRequest, stream: bool = False):
        nonlocal closed_primary
        calls.append(llm_request.model)
        if llm_request.model == "gemini-4-argon":
            if mode == "stall_primary":
                try:
                    await asyncio.sleep(0.08)
                    yield LlmResponse(content=_model(types.Part(text="too slow")))
                finally:
                    closed_primary = True
                return
            if mode == "synth_ok":
                await asyncio.sleep(0.04)
                yield LlmResponse(content=_model(types.Part(text="Primary synthesis", thought_signature=SIG)))
                return
            if mode == "http_429":
                raise ClientError(429, {"error": {"message": "throttled"}})
            if mode == "http_400":
                raise ClientError(400, {"error": {"message": "bad request"}})

        # Fallback gemini-4-hydrogen response with its own model signature on function_call & text
        yield LlmResponse(
            content=_model(
                types.Part(
                    function_call=types.FunctionCall(name="fetch_plan_audit_data", args={"start_date": "2026-11-30"}),
                    thought_signature=b"hydrogen-sig",
                ),
                types.Part(text="ok", thought_signature=b"hydrogen-text-sig"),
            )
        )

    monkeypatch.setattr(Gemini, "generate_content_async", fake_super_gen)
    llm = FallbackGemini(
        model="gemini-4-argon",
        fallback_model="gemini-4-hydrogen",
        routing_ttfc_timeout_s=0.02,
        synthesis_ttfc_timeout_s=0.15,
    )

    # 1. Routing call stalls > 0.02s -> hedges, fallback wins, cancels/closes primary, normalizes signatures
    routing_req = LlmRequest(model="gemini-4-argon", contents=[_user("Audit my 5k block")])
    out = asyncio.run(_collect(llm.generate_content_async(routing_req, stream=True)))
    assert calls == ["gemini-4-argon", "gemini-4-hydrogen"]
    assert closed_primary is True
    assert span_attrs == {
        "coach.hedged": True,
        "coach.hedge_winner": "fallback",
        "coach.fallback": "gemini-4-hydrogen",
        "coach.fallback_reason": "ttfc_timeout",
    }
    fc_part, txt_part = out[0].content.parts
    assert fc_part.thought_signature == SKIP_SIGNATURE
    assert txt_part.thought_signature is None

    # 2. Synthesis call (ends with function_response) uses synthesis_ttfc_timeout_s (0.15s) -> stays on gemini-4-argon
    calls.clear()
    span_attrs.clear()
    mode = "synth_ok"
    synth_req = LlmRequest(
        model="gemini-4-argon",
        contents=[_user("Audit"), _model(_call("fetch_plan_audit_data")), _resp("fetch_plan_audit_data")],
    )
    synth_out = asyncio.run(_collect(llm.generate_content_async(synth_req, stream=True)))
    assert calls == ["gemini-4-argon"] and span_attrs == {}
    assert synth_out[0].content.parts[0].text == "Primary synthesis"

    # 2b. Synthesis call followed by a transient <skill_protocol> message still uses synthesis_ttfc_timeout_s (0.15s)
    calls.clear()
    span_attrs.clear()
    rubric_req = LlmRequest(
        model="gemini-4-argon",
        contents=[
            _user("Analyze yesterday's run"),
            _model(_call("analyze_workout")),
            _resp("analyze_workout"),
            _user('<skill_protocol name="workout-analysis">\n# Rubric\n</skill_protocol>'),
        ],
    )
    rubric_out = asyncio.run(_collect(llm.generate_content_async(rubric_req, stream=True)))
    assert calls == ["gemini-4-argon"] and span_attrs == {}
    assert rubric_out[0].content.parts[0].text == "Primary synthesis"

    # 2c. Active skill-protocol turn (e.g. plan-builder revision after a user message) uses synthesis_ttfc_timeout_s
    calls.clear()
    span_attrs.clear()
    plan_rev_req = LlmRequest(
        model="gemini-4-argon",
        contents=[
            _user("Add a second quality session to W2"),
            _user('<skill_protocol name="plan-builder">\n# Plan Builder\n</skill_protocol>'),
        ],
    )
    plan_rev_out = asyncio.run(_collect(llm.generate_content_async(plan_rev_req, stream=True)))
    assert calls == ["gemini-4-argon"] and span_attrs == {}
    assert plan_rev_out[0].content.parts[0].text == "Primary synthesis"

    # 2d. Plain follow-up after an earlier pinned <skill_protocol> still uses routing_ttfc_timeout_s (0.02s)
    calls.clear()
    span_attrs.clear()
    closed_primary = False
    mode = "stall_primary"
    followup_req = LlmRequest(
        model="gemini-4-argon",
        contents=[
            _user("Analyze yesterday's run"),
            _model(_call("analyze_workout")),
            _resp("analyze_workout"),
            _user(
                '<skill_protocol name="workout-analysis" scope="immediately-following-reply-only">'
                "\n# Rubric\n</skill_protocol>"
            ),
            _model(types.Part(text="### Assessment\nSolid.")),
            _user("Should I jog the recoveries slower?"),
        ],
    )
    asyncio.run(_collect(llm.generate_content_async(followup_req, stream=True)))
    assert calls == ["gemini-4-argon", "gemini-4-hydrogen"]
    assert closed_primary is True
    assert span_attrs["coach.fallback_reason"] == "ttfc_timeout"

    # 3. HTTP 429 fails over immediately (no hedge) to gemini-4-hydrogen; HTTP 400 re-raises
    calls.clear()
    span_attrs.clear()
    mode = "http_429"
    asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
    assert calls == ["gemini-4-argon", "gemini-4-hydrogen"]
    assert span_attrs == {"coach.fallback": "gemini-4-hydrogen", "coach.fallback_reason": "http_429"}

    mode = "http_400"
    import pytest
    with pytest.raises(ClientError):
        asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))


def test_fallback_gemini_hedge_race_edge_cases_and_contextvars(monkeypatch):
    import contextvars
    import pytest
    from google.adk.models.google_llm import Gemini
    from google.adk.models.llm_response import LlmResponse
    from google.genai.errors import ClientError
    from running_coach.coach import model_config
    from running_coach.coach.model_config import FallbackGemini, SKIP_SIGNATURE, fallback_request

    span_attrs: dict[str, object] = {}

    class FakeSpan:
        def set_attribute(self, k: str, v: object) -> None:
            span_attrs[k] = v

    monkeypatch.setattr(model_config.trace, "get_current_span", lambda: FakeSpan())

    # fallback_request enables include_thoughts, honors thinking_level, and respects strip_signatures
    src_req = LlmRequest(
        model="gemini-4-argon",
        contents=[_user("Hi"), _model(types.Part(function_call=types.FunctionCall(name="get_weather", args={}), thought_signature=SIG))],
    )
    fb_req = fallback_request(src_req, "gemini-4-hydrogen", thinking_level="low")
    assert fb_req.config.thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert fb_req.config.thinking_config.include_thoughts is True
    assert fb_req.contents[1].parts[0].thought_signature == SKIP_SIGNATURE
    same_req = fallback_request(src_req, "gemini-4-argon", strip_signatures=False)
    assert same_req.contents[1].parts[0].thought_signature == SIG

    active_span_var: contextvars.ContextVar[str] = contextvars.ContextVar("active_span", default="root")
    ctx_errors: list[BaseException] = []
    calls: list[str] = []
    closed: list[str] = []
    seen_fb_configs: list[types.ThinkingConfig] = []
    mode = "primary_wins"

    async def fake_super_gen(self, llm_request: LlmRequest, stream: bool = False):
        model = llm_request.model
        calls.append(model)
        token = active_span_var.set(model)
        try:
            if model == "gemini-4-argon":
                if mode == "primary_wins":
                    await asyncio.sleep(0.05)
                    yield LlmResponse(content=_model(types.Part(text="p1", thought_signature=SIG)))
                    await asyncio.sleep(0.01)
                    yield LlmResponse(content=_model(types.Part(text="p2", thought_signature=SIG)))
                elif mode == "primary_429_during_hedge":
                    await asyncio.sleep(0.04)
                    raise ClientError(429, {"error": {"message": "throttled"}})
                elif mode == "fallback_fails":
                    await asyncio.sleep(0.06)
                    yield LlmResponse(content=_model(types.Part(text="primary recovered", thought_signature=SIG)))
                elif mode == "primary_400_during_hedge":
                    await asyncio.sleep(0.04)
                    raise ClientError(400, {"error": {"message": "bad request"}})
                elif mode == "caller_cancel":
                    await asyncio.sleep(1.0)
                    yield LlmResponse(content=_model(types.Part(text="never")))
                elif mode == "same_model_429":
                    raise ClientError(429, {"error": {"message": "throttled"}})
                elif mode == "same_model_hedge":
                    if len(calls) == 1:
                        await asyncio.sleep(0.2)
                    else:
                        seen_fb_configs.append(llm_request.config.thinking_config)
                    yield LlmResponse(content=_model(types.Part(text="same", thought_signature=SIG)))
                elif mode == "empty_primary":
                    return
                return

            seen_fb_configs.append(llm_request.config.thinking_config)
            if mode == "primary_wins":
                await asyncio.sleep(0.2)
                yield LlmResponse(content=_model(types.Part(text="fb late")))
            elif mode == "primary_429_during_hedge":
                await asyncio.sleep(0.05)
                yield LlmResponse(content=_model(types.Part(text="fb1", thought_signature=b"h")))
                yield LlmResponse(content=_model(types.Part(text="fb2", thought_signature=b"h")))
            elif mode == "fallback_fails":
                await asyncio.sleep(0.01)
                raise ClientError(429, {"error": {"message": "fb throttled"}})
            elif mode == "primary_400_during_hedge":
                await asyncio.sleep(0.2)
                yield LlmResponse(content=_model(types.Part(text="fb ignored")))
            elif mode == "caller_cancel":
                await asyncio.sleep(1.0)
                yield LlmResponse(content=_model(types.Part(text="never")))
        finally:
            try:
                active_span_var.reset(token)
            except BaseException as exc:
                ctx_errors.append(exc)
            closed.append(model)

    monkeypatch.setattr(Gemini, "generate_content_async", fake_super_gen)
    llm = FallbackGemini(
        model="gemini-4-argon",
        fallback_model="gemini-4-hydrogen",
        fallback_thinking_level="LOW",
        routing_ttfc_timeout_s=0.02,
        synthesis_ttfc_timeout_s=0.15,
    )

    def reset(new_mode: str) -> None:
        nonlocal mode
        mode = new_mode
        calls.clear()
        closed.clear()
        span_attrs.clear()
        seen_fb_configs.clear()

    # 1. Primary finishes after hedge starts -> primary wins, keeps signatures, fallback cancelled & closed
    reset("primary_wins")
    out = asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
    assert calls == ["gemini-4-argon", "gemini-4-hydrogen"]
    assert [r.content.parts[0].text for r in out] == ["p1", "p2"]
    assert all(r.content.parts[0].thought_signature == SIG for r in out)
    assert set(closed) == {"gemini-4-argon", "gemini-4-hydrogen"}
    assert span_attrs == {"coach.hedged": True, "coach.hedge_winner": "primary"}
    assert seen_fb_configs[0].thinking_level == types.ThinkingLevel.LOW
    assert seen_fb_configs[0].include_thoughts is True

    # 2. Primary 429 during hedge reuses in-flight fallback (only 2 calls) and records http_429
    reset("primary_429_during_hedge")
    out = asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
    assert calls == ["gemini-4-argon", "gemini-4-hydrogen"]
    assert [r.content.parts[0].text for r in out] == ["fb1", "fb2"]
    assert all(r.content.parts[0].thought_signature is None for r in out)
    assert span_attrs == {
        "coach.hedged": True,
        "coach.hedge_winner": "fallback",
        "coach.fallback": "gemini-4-hydrogen",
        "coach.fallback_reason": "http_429",
    }

    # 3. Fallback fails during hedge -> waits for primary and succeeds
    reset("fallback_fails")
    out = asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
    assert [r.content.parts[0].text for r in out] == ["primary recovered"]
    assert out[0].content.parts[0].thought_signature == SIG
    assert span_attrs == {"coach.hedged": True, "coach.hedge_winner": "primary"}

    # 4. Primary 400 during hedge -> cancels fallback and re-raises
    reset("primary_400_during_hedge")
    with pytest.raises(ClientError) as exc_info:
        asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
    assert exc_info.value.code == 400
    assert set(closed) == {"gemini-4-argon", "gemini-4-hydrogen"}

    # 5. Caller cancellation mid-race closes both generators
    reset("caller_cancel")

    async def run_and_cancel():
        t = asyncio.create_task(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    asyncio.run(run_and_cancel())
    assert set(closed) == {"gemini-4-argon", "gemini-4-hydrogen"}

    # 6. Empty primary stream returns cleanly without starting fallback
    reset("empty_primary")
    assert asyncio.run(_collect(llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True))) == []
    assert calls == ["gemini-4-argon"]

    # 7. Same primary & fallback model skips 429 failover and preserves signatures + thinking_level on hedge win
    same_llm = FallbackGemini(
        model="gemini-4-argon",
        fallback_model="gemini-4-argon",
        fallback_thinking_level="LOW",
        routing_ttfc_timeout_s=0.02,
        synthesis_ttfc_timeout_s=0.15,
    )
    reset("same_model_429")
    with pytest.raises(ClientError):
        asyncio.run(_collect(same_llm.generate_content_async(LlmRequest(model="gemini-4-argon", contents=[_user("Hi")]), stream=True)))
    assert calls == ["gemini-4-argon"]

    reset("same_model_hedge")
    same_src = LlmRequest(
        model="gemini-4-argon",
        contents=[_user("Hi")],
        config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM, include_thoughts=True)
        ),
    )
    out = asyncio.run(_collect(same_llm.generate_content_async(same_src, stream=True)))
    assert out[0].content.parts[0].thought_signature == SIG
    assert seen_fb_configs[0].thinking_level == types.ThinkingLevel.MEDIUM

    # Every stream (winner and cancelled loser) detached its ContextVar token in the owning task
    assert ctx_errors == []


async def _collect(agen):
    return [item async for item in agen]
