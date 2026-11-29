"""Model callbacks for the coaching agent.

- Per call: uniform thinking (`COACH_THINKING_LEVEL`, default `MEDIUM`) across all warm coaching turns
  so Vertex's token-0 `THINKING_SI` never flips mid-session and busts the implicit prefix cache; `LOW`
  is used only for the separate `plan-builder:intake` opener, with `include_thoughts=True` for live UI status.
- Internal & gated tools: `apply_training_plan`, `refresh_race_projection`, `refresh_year_review`,
  and `fetch_trend_data` stay runnable in `tools_dict` for code dispatches (`plan-builder:apply`,
  `check-in-report:project`, `year-review`, `trend-analysis`) and are never declared as tools to
  the LLM. `stage_training_plan` is declared only once `PLAN CONTEXT` or an unapplied
  `staged_training_plan` is active. Feature `SKILL.md` protocols are auto-attached transiently in
  Python when their data tool runs (`0` `load_skill` tool/catalog tokens on every call, `0` rubric
  tokens persisted to follow-up turns).
- History: thought text and empty parts are dropped on all model turns (including active-turn Call 2),
  while `thought_signature` bytes stay verbatim on retained parts (0 billable input tokens; prevents
  completed-turn prefix-cache invalidation across follow-up turns).
"""

from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from opentelemetry import trace

from ...shared.session_state import WORKOUT_REPORT_STATE_KEY
from ..model_config import COACH_THINKING_LEVEL
from .quick_actions import (
    BIKE_WORKOUT_SKILL,
    RUN_WORKOUT_SKILL,
    drop_disabled_tool_calls,
    is_plan_intake,
)
from .report_tool_guard import track_turn_calls
from .skill_toolset import (
    has_active_plan_context,
    skill_toolset,
    unapplied_staged_plan_id,
)

# ------------------------------------------------------------------------------
# Internal tools & transient skill-protocol injection
# ------------------------------------------------------------------------------
INTERNAL_TOOLS = frozenset({
    "apply_training_plan",
    "refresh_race_projection",
    "refresh_year_review",
    "fetch_trend_data",
})
STAGE_TRAINING_PLAN = "stage_training_plan"
ANALYZE_WORKOUT = "analyze_workout"
SKILL_PROTOCOL_START = "<skill_protocol"
SKILL_PROTOCOL_END = "</skill_protocol>"
_TOOL_TO_SKILL = {
    "fetch_checkin_data": "check-in-report",
    "fetch_plan_audit_data": "plan-audit",
    "fetch_nutrition_context": "nutrition-planner",
}
_TERMINAL_STAGE_TOOLS = frozenset({"stage_workout_changes", "stage_training_plan"})


def _has_unapplied_staged_plan(state: Any) -> bool:
    return bool(unapplied_staged_plan_id(state))


def _has_plan_builder_in_context(state: Any, contents: list[types.Content]) -> bool:
    return _has_unapplied_staged_plan(state) or has_active_plan_context(contents)


def _response_text(resp: types.FunctionResponse) -> str:
    payload = resp.response
    raw = payload.get("result", payload) if isinstance(payload, dict) else payload
    return str(raw or "").lstrip()


def inject_active_skill_protocol(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: auto-attaches the matching `SKILL.md` transiently on the active tool synthesis
    step (selecting `bike-workout-analysis` vs `workout-analysis` from `workout_report_data.sport_family`).
    Never persisted in session history, so follow-up turns carry 0 rubric/stub tokens."""
    contents = llm_request.contents or []
    if not contents or any(
        SKILL_PROTOCOL_START in (p.text or "") for c in contents for p in (c.parts or [])
    ):
        return None
    turn_start = max((i for i, c in enumerate(contents) if _is_runner_message(c)), default=-1)
    active_contents = contents[turn_start + 1 :]
    if not active_contents:
        return None
    active_resps = [
        p.function_response
        for c in active_contents
        for p in (c.parts or [])
        if p.function_response and p.function_response.name
    ]
    if not active_resps or any(r.name in _TERMINAL_STAGE_TOOLS for r in active_resps):
        return None

    state = callback_context.state if callback_context is not None else None
    skill_name: Optional[str] = None
    for resp in reversed(active_resps):
        text = _response_text(resp)
        if not text or text.startswith("Error") or text.startswith(f"{resp.name} was not run:"):
            continue
        if resp.name == ANALYZE_WORKOUT:
            if "### Workout Analysis" not in text:
                continue
            report = state.get(WORKOUT_REPORT_STATE_KEY) if state else None
            skill_name = (
                BIKE_WORKOUT_SKILL
                if isinstance(report, dict) and report.get("sport_family") == "bike"
                else RUN_WORKOUT_SKILL
            )
            break
        if resp.name in _TOOL_TO_SKILL:
            skill_name = _TOOL_TO_SKILL[resp.name]
            break

    if not skill_name:
        return None
    instructions = skill_toolset.get_skill_instructions(skill_name)
    if not instructions:
        return None
    prompt = f'{SKILL_PROTOCOL_START} name="{skill_name}">\n{instructions}\n{SKILL_PROTOCOL_END}'
    transient = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    insert = getattr(llm_request, "_insert_transient_user_content", None)
    if callable(insert):
        insert([transient])
    else:
        llm_request.contents = [*contents, transient]
    return None


_SCHEMA_MAP_KEYS = frozenset({"properties", "$defs", "definitions"})
_SCHEMA_LIST_KEYS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})
# Parameters used only by Python callers / quick actions / tests (kept on Python signatures, hidden from LLM schemas).
INTERNAL_TOOL_PARAMS: dict[str, frozenset[str]] = {
    "analyze_workout": frozenset({"include_weather", "include_recovery"}),
    "fetch_checkin_data": frozenset({"refresh_analysis_cache"}),
    "fetch_plan_audit_data": frozenset({"weeks_forward", "weeks_back"}),
    "apply_staged_changes": frozenset({"staged_id"}),
}


def _clean_json_schema(node: Any) -> Any:
    """Strips redundant Pydantic `title` metadata and null/empty `default` entries while preserving property names."""
    if isinstance(node, list):
        return [_clean_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    cleaned: dict[str, Any] = {}
    for k, v in node.items():
        if k == "title" or (k == "default" and v in (None, "")):
            continue
        if k in _SCHEMA_MAP_KEYS and isinstance(v, dict):
            cleaned[k] = {prop: _clean_json_schema(sub) for prop, sub in v.items()}
        elif k == "items":
            cleaned[k] = _clean_json_schema(v)
        elif k in _SCHEMA_LIST_KEYS and isinstance(v, list):
            cleaned[k] = [_clean_json_schema(sub) for sub in v]
        elif k == "additionalProperties" and isinstance(v, dict):
            cleaned[k] = _clean_json_schema(v)
        else:
            cleaned[k] = v
    return cleaned


def _prune_internal_params(schema: dict[str, Any], hidden_params: frozenset[str]) -> Optional[dict[str, Any]]:
    out = dict(schema)
    props = out.get("properties")
    if hidden_params and isinstance(props, dict):
        kept_props = {k: v for k, v in props.items() if k not in hidden_params}
        if kept_props:
            out["properties"] = kept_props
        else:
            out.pop("properties", None)
    req = out.get("required")
    if hidden_params and isinstance(req, list):
        kept_req = [r for r in req if r not in hidden_params]
        if kept_req:
            out["required"] = kept_req
        else:
            out.pop("required", None)
    if out.get("type") == "object" and not out.get("properties") and not out.get("additionalProperties"):
        return None
    return out


def _clean_declaration(decl: types.FunctionDeclaration) -> types.FunctionDeclaration:
    updates: dict[str, Any] = {}
    hidden_params = INTERNAL_TOOL_PARAMS.get(decl.name or "", frozenset())
    if decl.response_json_schema is not None:
        updates["response_json_schema"] = None
    if decl.response is not None:
        updates["response"] = None
    if isinstance(decl.parameters_json_schema, dict):
        cleaned_json = _prune_internal_params(_clean_json_schema(decl.parameters_json_schema), hidden_params)
        if cleaned_json != decl.parameters_json_schema:
            updates["parameters_json_schema"] = cleaned_json
    if decl.parameters is not None:
        raw_params = decl.parameters.model_dump(exclude_none=True)
        cleaned_params = _prune_internal_params(_clean_json_schema(raw_params), hidden_params)
        if cleaned_params is None:
            updates["parameters"] = None
        elif cleaned_params != raw_params or "default" in decl.parameters.model_fields_set:
            updates["parameters"] = types.Schema.model_validate(cleaned_params)
    return decl.model_copy(update=updates) if updates else decl


def hide_internal_tools(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: removes internal/unloaded tools from `config.tools` and strips schema noise."""
    config = llm_request.config
    if not config or not config.tools:
        return None
    state = callback_context.state if callback_context is not None else None
    hidden = set(INTERNAL_TOOLS)
    if not _has_plan_builder_in_context(state, llm_request.contents or []):
        hidden.add(STAGE_TRAINING_PLAN)
    kept_tools = []
    for tool in config.tools:
        declarations = getattr(tool, "function_declarations", None)
        if not declarations:
            kept_tools.append(tool)
            continue
        kept = [_clean_declaration(d) for d in declarations if d.name not in hidden]
        if kept:
            kept_tools.append(tool.model_copy(update={"function_declarations": kept}))
    config.tools = kept_tools
    return None


SPAN_USAGE_STATE_KEY = "temp:span_usage"


def _int_metric(val: Any) -> int:
    return val if isinstance(val, int) and not isinstance(val, bool) else 0


def _record_span_usage(callback_context: Optional[CallbackContext], llm_response: LlmResponse) -> None:
    """Exposes cumulative per-invocation input, cached, and thinking token counts on the active OpenTelemetry span."""
    if llm_response.partial:
        return
    usage = getattr(llm_response, "usage_metadata", None)
    if usage is None:
        return
    inv_id = getattr(callback_context, "invocation_id", None) if callback_context is not None else None
    state = getattr(callback_context, "state", None) if callback_context is not None else None
    step_input = _int_metric(getattr(usage, "prompt_token_count", None)) + _int_metric(
        getattr(usage, "tool_use_prompt_token_count", None)
    )
    step_cached = _int_metric(getattr(usage, "cached_content_token_count", None))
    step_thoughts = _int_metric(getattr(usage, "thoughts_token_count", None))

    prev = state.get(SPAN_USAGE_STATE_KEY) if state is not None else None
    if isinstance(prev, dict) and inv_id and prev.get("invocation") == inv_id:
        totals = {
            "invocation": inv_id,
            "input_tokens": prev.get("input_tokens", 0) + step_input,
            "cached_tokens": prev.get("cached_tokens", 0) + step_cached,
            "thoughts_tokens": prev.get("thoughts_tokens", 0) + step_thoughts,
            "llm_calls": prev.get("llm_calls", 0) + 1,
        }
    else:
        totals = {
            "invocation": inv_id,
            "input_tokens": step_input,
            "cached_tokens": step_cached,
            "thoughts_tokens": step_thoughts,
            "llm_calls": 1,
        }
    if state is not None and inv_id:
        state[SPAN_USAGE_STATE_KEY] = totals

    span = trace.get_current_span()
    span.set_attribute("coach.input_tokens", totals["input_tokens"])
    span.set_attribute("coach.cached_tokens", totals["cached_tokens"])
    span.set_attribute("coach.thoughts_tokens", totals["thoughts_tokens"])
    span.set_attribute("coach.llm_calls", totals["llm_calls"])


def after_coach_model(
    callback_context: CallbackContext, llm_response: LlmResponse
) -> Optional[LlmResponse]:
    """Single `after_model_callback` composing disabled-tool dropping and turn tracking."""
    _record_span_usage(callback_context, llm_response)
    shaped = drop_disabled_tool_calls(callback_context, llm_response)
    track_turn_calls(callback_context, shaped or llm_response)
    return shaped


# ------------------------------------------------------------------------------
# Thinking policy
# ------------------------------------------------------------------------------
# LOW, not MINIMAL: Gemini 4 Argon accepts LOW / MEDIUM / HIGH only.
EXECUTION_THINKING = types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW, include_thoughts=True)
DEFAULT_THINKING = types.ThinkingConfig(
    thinking_level=types.ThinkingLevel[COACH_THINKING_LEVEL], include_thoughts=True
)


def _is_runner_message(content: types.Content) -> bool:
    """A user content that is not just tool responses (i.e. a real runner message)."""
    return content.role == "user" and any(not p.function_response for p in content.parts or [])


def thinking_for(
    state: Any, invocation_id: Optional[str] = None
) -> tuple[types.ThinkingConfig, str]:
    """The state-driven thinking config for this call and why (recorded on the trace span).

    Warm coaching turns share `DEFAULT_THINKING` uniformly so changing `thinking_level` never
    invalidates the model's prefix cache; only the cold `plan-builder:intake` opener uses `LOW`.
    """
    if is_plan_intake(state, invocation_id):
        return EXECUTION_THINKING, "intake"  # short Build Plan opener: the data is already in the request
    return DEFAULT_THINKING, "default"


def apply_thinking_policy(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: sets the call's thinking level without mutating the prompt."""
    thinking, reason = thinking_for(callback_context.state, callback_context.invocation_id)
    llm_request.config = llm_request.config or types.GenerateContentConfig()
    llm_request.config.thinking_config = thinking
    span = trace.get_current_span()  # no-op span when tracing is off
    span.set_attribute("coach.thinking_level", thinking.thinking_level.name)
    span.set_attribute("coach.thinking_reason", reason)
    return None  # never short-circuits the model call


# ------------------------------------------------------------------------------
# Stale reasoning in history
# ------------------------------------------------------------------------------
# Gemini model turns may carry `part.thought=True` reasoning text and trailing empty SSE
# `Part(text="")`, which are stripped on ALL model turns (including active-turn Call 2).
# `thought_signature` bytes are preserved verbatim on all retained parts: they cost 0 billable
# input tokens (opaque TYPE_BYTES payload) and stripping them from completed turns invalidates
# implicit prefix caching at that turn.


def _has_payload(part: types.Part) -> bool:
    return bool(
        part.text
        or part.function_call
        or part.function_response
        or part.inline_data
        or part.file_data
        or part.executable_code
        or part.code_execution_result
    )


def strip_stale_thoughts(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: drop thought text and empty SSE parts on all model turns."""
    contents = llm_request.contents or []
    kept = []
    for content in contents:
        if content.role == "model":
            parts = [p for p in content.parts or [] if not p.thought and _has_payload(p)]
            if not parts:
                continue
            content = content.model_copy(update={"parts": parts})
        kept.append(content)
    llm_request.contents = kept
    return None  # never short-circuits the model call
