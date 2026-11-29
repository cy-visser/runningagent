"""Web quick actions: deterministic data-tool dispatch without an LLM routing call.

A dashboard feature button sends a structured action. The web BFF appends it to the runner's message
as one extra text part `QUICK_ACTION_PART_PREFIX + json` (Agent Runtime's `/api/run_sse` drops
`state_delta`, so state cannot carry it). `QuickActionPlugin` removes that part from the message
before it is persisted and puts the action in `temp:quick_action` state for that one turn (`temp:`
keys are never persisted). On the turn's first model call `dispatch_quick_action` returns the
data-tool call directly, eliminating the LLM routing call while `inject_active_skill_protocol`
attaches the matching `SKILL.md` transiently on synthesis.

Prefix-cache invariant:
- Report, workout, and schedule dispatches keep the full `(system_instruction + tools)` prefix
  intact from Turn 0 onward (`SYNTHESIS_GUARD_STATE_KEY`), warming the implicit prefix cache on
  Turn 0 while `drop_disabled_tool_calls` strips any stray function calls returned on synthesis.
- Only `plan-builder:intake` (`PLAN_INTAKE_STATE_KEY`) runs with `_PLAN_INTAKE_RULES`, zero tools,
  and `LOW` thinking. Zero-LLM code actions end inside the tool via `skip_summarization=True`.
"""

import json
import logging
import uuid
from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types
from opentelemetry import trace

from ...features.check_in_report.fetch_checkin_data_tool import fetch_checkin_data_tool
from ...features.check_in_report.refresh_race_projection_tool import (
    refresh_race_projection_tool,
)
from ...features.plan_audit.fetch_plan_audit_data_tool import (
    fetch_plan_audit_data_tool,
)
from ...features.plan_builder.apply_training_plan_tool import apply_training_plan_tool
from ...features.plan_builder.fetch_plan_context_tool import fetch_plan_context_tool
from ...features.schedule_lookup.get_schedule_tool import get_schedule_tool
from ...features.schedule_lookup.get_workout_tool import get_workout_tool
from ...features.trend_analysis.fetch_trend_data_tool import (
    TREND_SYNTHESIS_PROMPT,
    fetch_trend_data_tool,
)
from ...features.workout_analysis.analyze_workout_tool import analyze_workout_tool
from ...features.workout_creator.apply_staged_changes_tool import apply_staged_changes_tool
from ...features.year_review.refresh_year_review_tool import refresh_year_review_tool
from .typed_dispatch import (
    BIKE_WORKOUT_SKILL,
    RUN_WORKOUT_SKILL,
    SCHEDULE_LOOKUP,
    WORKOUT_LOOKUP,
    has_action_or_event_intent,
    infer_typed_quick_action,
)

logger = logging.getLogger(__name__)

# Set per turn from the web BFF (`webapp/backend/app/quick_actions.py`; contract in test_structure).
QUICK_ACTION_STATE_KEY = "temp:quick_action"
# Message part carrying the action: this prefix followed by the action JSON.
QUICK_ACTION_PART_PREFIX = "[[running_coach:quick_action]]"
# Invocation id of the Build Plan opener (`plan-builder:intake`): uses `_PLAN_INTAKE_RULES`, tools=[], LOW thinking.
PLAN_INTAKE_STATE_KEY = "temp:plan_intake_invocation"
# Invocation id of a pre-dispatched/button report synthesis call: drops all function calls on synthesis.
SYNTHESIS_GUARD_STATE_KEY = "temp:report_synthesis_guard"
# Invocation id of a free-text 2-call report/schedule synthesis step: drops stray lookup/skill calls while keeping
# intentional action tools (`stage_workout_changes`, `stage_training_plan`, `apply_staged_changes`, `request_new_goal`)
# unlocked in every human language (no English intent regexes required).
LOOKUP_GUARD_STATE_KEY = "temp:report_lookup_guard"
# Invocation id of a synthesis/intake recovery step after the model returned only tool call(s) with no prose.
FORCE_PROSE_STATE_KEY = "temp:force_prose_invocation"
# Invocation id of a UI-button Trend Analysis turn: authorizes `fetch_trend_data` and injects the transient rubric.
TREND_SYNTHESIS_STATE_KEY = "temp:trend_synthesis_invocation"

_ALLOWED_ACTION_TOOLS = frozenset({
    "stage_workout_changes",
    "apply_staged_changes",
    "stage_training_plan",
    "request_new_goal",
})

PLAN_INTAKE = "plan-builder:intake"
PROJECT_RACE = "check-in-report:project"
TREND_ANALYSIS = "trend-analysis"
YEAR_REVIEW = "year-review"
TREND_PROTOCOL_START = "<trend_analysis_protocol>"
TREND_PROTOCOL_END = "</trend_analysis_protocol>"

# skill -> (data tool, arguments the web app may set)
QUICK_ACTIONS = {
    "check-in-report": (fetch_checkin_data_tool, frozenset({"start_date", "end_date"})),
    PROJECT_RACE: (refresh_race_projection_tool, frozenset({"refresh_analysis_cache"})),
    TREND_ANALYSIS: (fetch_trend_data_tool, frozenset({"weeks"})),
    YEAR_REVIEW: (refresh_year_review_tool, frozenset({"year", "force_full"})),
    "plan-audit": (fetch_plan_audit_data_tool, frozenset({"start_date", "end_date"})),
    RUN_WORKOUT_SKILL: (analyze_workout_tool, frozenset({"date_str", "sport"})),
    # "Update TrainingPeaks" button: applies the staged changes in code (zero LLM calls).
    "workout-creator": (apply_staged_changes_tool, frozenset({"staged_id"})),
    # Build Plan button: fetches plan context in code; one short opener call with tools off.
    PLAN_INTAKE: (fetch_plan_context_tool, frozenset()),
    # Apply to TrainingPeaks on a staged plan: one silent action per week in code (zero LLM calls).
    "plan-builder:apply": (apply_training_plan_tool, frozenset({"staged_id", "week"})),
}
# Internal dispatch table adds bike-workout-analysis, schedule-lookup, and workout-lookup for typed chat pre-dispatch
# (UI-only `trend-analysis` and `year-review` are excluded so typed chat can never dispatch them).
_TYPED_DISPATCH_ACTIONS = {
    **{k: v for k, v in QUICK_ACTIONS.items() if k not in (TREND_ANALYSIS, YEAR_REVIEW)},
    BIKE_WORKOUT_SKILL: (analyze_workout_tool, frozenset({"date_str", "sport"})),
    SCHEDULE_LOOKUP: (get_schedule_tool, frozenset({"start_date", "end_date"})),
    WORKOUT_LOOKUP: (get_workout_tool, frozenset({"date_str", "sport"})),
}
# Actions that only execute code or need no SKILL.md instructions loaded.
SKILL_FREE_ACTIONS = frozenset({
    TREND_ANALYSIS,
    YEAR_REVIEW,
    "workout-creator",
    "plan-builder:apply",
    PLAN_INTAKE,
    PROJECT_RACE,
    SCHEDULE_LOOKUP,
    WORKOUT_LOOKUP,
})
# Pure-code actions that end inside the tool via `skip_summarization=True` (no LLM call follows).
_ZERO_LLM_ACTIONS = frozenset({"workout-creator", "plan-builder:apply", PROJECT_RACE, YEAR_REVIEW})

LOAD_SKILL = "load_skill"
# Gemini 3/4 validates thought signatures on the current turn's function calls; calls synthesized in code
# carry the documented dummy signature on the first call part (preserved across turns for prefix caching).
SYNTHETIC_THOUGHT_SIGNATURE = b"skip_thought_signature_validator"
NO_TOOL_CALLS = types.ToolConfig(
    function_calling_config=types.FunctionCallingConfig(mode=types.FunctionCallingConfigMode.NONE)
)


def is_plan_intake(state: Any, invocation_id: Optional[str]) -> bool:
    """True during the Build Plan opener call (`plan-builder:intake`, this invocation only)."""
    return bool(invocation_id) and state.get(PLAN_INTAKE_STATE_KEY) == invocation_id


def is_synthesis_guard(state: Any, invocation_id: Optional[str]) -> bool:
    """True during a button/pre-dispatched report synthesis call (drops all function calls on synthesis)."""
    return bool(invocation_id) and state.get(SYNTHESIS_GUARD_STATE_KEY) == invocation_id


def is_lookup_guard(state: Any, invocation_id: Optional[str]) -> bool:
    """True on Step 2+ of a free-text report/schedule turn (drops stray lookups while keeping action tools open in any language)."""
    return bool(invocation_id) and state.get(LOOKUP_GUARD_STATE_KEY) == invocation_id


def is_force_prose(state: Any, invocation_id: Optional[str]) -> bool:
    """True on the recovery step after a synthesis/intake call returned only tool call(s) with no prose."""
    return bool(invocation_id) and state.get(FORCE_PROSE_STATE_KEY) == invocation_id


def is_trend_synthesis(state: Any, invocation_id: Optional[str]) -> bool:
    """True during a UI-button Trend Analysis turn (this invocation only)."""
    return bool(invocation_id) and state.get(TREND_SYNTHESIS_STATE_KEY) == invocation_id


def _inject_trend_synthesis_prompt(llm_request: LlmRequest) -> None:
    """Attaches the UI-only Trend Analysis rubric transiently after `fetch_trend_data`'s response.

    Never placed in `system_instruction` and never persisted in session history, so Turn 0 warms and
    Turn 1 hits the byte-identical `(system_instruction + tools + trend_data)` prefix cache with zero
    rubric tokens carried into follow-up turns.
    """
    if any(
        TREND_PROTOCOL_START in (p.text or "")
        for c in (llm_request.contents or [])
        for p in (c.parts or [])
    ):
        return
    prompt = f"{TREND_PROTOCOL_START}\n{TREND_SYNTHESIS_PROMPT}\n{TREND_PROTOCOL_END}"
    transient = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
    insert = getattr(llm_request, "_insert_transient_user_content", None)
    if callable(insert):
        insert([transient])
    else:
        llm_request.contents = [*(llm_request.contents or []), transient]


def _is_turn_start(llm_request: LlmRequest) -> bool:
    """The turn's first model call: the last content is the runner's message, not a tool response."""
    if not llm_request.contents:
        return False
    last = llm_request.contents[-1]
    parts = last.parts or []
    return last.role == "user" and any(p.text for p in parts) and not any(p.function_response for p in parts)


def _turn_start_text(llm_request: LlmRequest) -> Optional[str]:
    if not _is_turn_start(llm_request):
        return None
    return " ".join(p.text for p in (llm_request.contents[-1].parts or []) if p.text).strip() or None


def _no_model_step_yet(callback_context: CallbackContext) -> bool:
    """Covers silent actions whose message has no text (e.g. per-week plan apply)."""
    session = getattr(callback_context, "session", None)
    invocation_id, agent = callback_context.invocation_id, callback_context.agent_name
    return session is not None and not any(
        e.invocation_id == invocation_id and e.author == agent for e in session.events or []
    )


def _consume_or_infer_action(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> tuple[Optional[dict[str, Any]], bool]:
    state = callback_context.state
    action = state.get(QUICK_ACTION_STATE_KEY)
    if action:
        if not (_is_turn_start(llm_request) or _no_model_step_yet(callback_context)):
            return None, False
        state[QUICK_ACTION_STATE_KEY] = None  # consumed: never dispatched twice
        return action, False
    if _is_turn_start(llm_request):
        inferred = infer_typed_quick_action(_turn_start_text(llm_request))
        return inferred, inferred is not None
    return None, False


def quick_action_calls(
    action: Any, _llm_request: Optional[LlmRequest] = None, *, allow_typed: bool = False
) -> list[types.Part]:
    """The function-call parts for a valid action (`[]` when the action is unknown)."""
    registry = _TYPED_DISPATCH_ACTIONS if allow_typed else QUICK_ACTIONS
    if not isinstance(action, dict) or action.get("skill") not in registry:
        return []
    skill = action["skill"]
    tool, allowed = registry[skill]
    raw_args = action.get("args") if isinstance(action.get("args"), dict) else {}
    args = {k: v for k, v in raw_args.items() if k in allowed and v is not None}
    return [
        types.Part(
            function_call=types.FunctionCall(
                id=f"qa_{uuid.uuid4().hex[:12]}",
                name=tool.name,
                args=args,
            ),
            thought_signature=SYNTHETIC_THOUGHT_SIGNATURE,
        )
    ]


def dispatch_quick_action(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: runs a web quick action (or standalone typed prompt) without a routing LLM call."""
    state = callback_context.state
    invocation_id = callback_context.invocation_id
    if is_plan_intake(state, invocation_id):
        llm_request.config = llm_request.config or types.GenerateContentConfig()
        llm_request.config.tool_config = NO_TOOL_CALLS
        llm_request.config.tools = []
        return None
    if is_synthesis_guard(state, invocation_id) or is_lookup_guard(state, invocation_id):
        if is_trend_synthesis(state, invocation_id):
            _inject_trend_synthesis_prompt(llm_request)
        if is_force_prose(state, invocation_id):
            llm_request.config = llm_request.config or types.GenerateContentConfig()
            llm_request.config.tool_config = NO_TOOL_CALLS
        return None

    action, inferred = _consume_or_infer_action(callback_context, llm_request)
    if not action:
        return None
    parts = quick_action_calls(action, allow_typed=inferred)
    if not parts:
        return None  # unknown action: fall back to normal LLM routing

    skill = action["skill"]
    if skill == PLAN_INTAKE:
        state[PLAN_INTAKE_STATE_KEY] = invocation_id
    elif skill not in _ZERO_LLM_ACTIONS:
        state[SYNTHESIS_GUARD_STATE_KEY] = invocation_id
        if skill == TREND_ANALYSIS and not inferred:
            state[TREND_SYNTHESIS_STATE_KEY] = invocation_id
    if inferred:
        trace.get_current_span().set_attribute("coach.typed_pre_dispatch", skill)
    return LlmResponse(content=types.Content(role="model", parts=parts))


def _has_visible_text(parts: list[types.Part]) -> bool:
    return any(not getattr(p, "thought", False) and p.text and p.text.strip() for p in parts)


def drop_disabled_tool_calls(
    callback_context: CallbackContext, llm_response: LlmResponse
) -> Optional[LlmResponse]:
    """after_model_callback: drops disabled function calls on synthesis/intake steps (keeping terminal action tools
    open under `LOOKUP_GUARD_STATE_KEY` so free-text turns work identically across all human languages)."""
    content = llm_response.content
    if llm_response.partial or not content or not content.parts:
        return None
    strict_guard = is_plan_intake(callback_context.state, callback_context.invocation_id) or is_synthesis_guard(
        callback_context.state, callback_context.invocation_id
    )
    lookup_guard = is_lookup_guard(callback_context.state, callback_context.invocation_id)
    if not (strict_guard or lookup_guard):
        return None
    kept = [
        p
        for p in content.parts
        if not p.function_call or (lookup_guard and not strict_guard and p.function_call.name in _ALLOWED_ACTION_TOOLS)
    ]
    if len(kept) == len(content.parts):
        return None
    dropped = len(content.parts) - len(kept)
    has_allowed_call = any(p.function_call for p in kept)
    if not _has_visible_text(kept) and not has_allowed_call:
        callback_context.state[FORCE_PROSE_STATE_KEY] = callback_context.invocation_id
        trace.get_current_span().set_attribute("coach.synthesis_tool_only_recovery", dropped)
        logger.warning("Synthesis/intake call returned %d tool call(s) with no prose; forcing prose retry", dropped)
        return None
    trace.get_current_span().set_attribute("coach.dropped_tool_calls", dropped)
    logger.warning("Dropped %d function call(s) from a synthesis/intake call", dropped)
    return llm_response.model_copy(update={"content": content.model_copy(update={"parts": kept})})


def extract_quick_action(message: Optional[types.Content]) -> Optional[dict]:
    """Removes the quick-action part(s) from `message` in place; returns the action (None if absent/invalid)."""
    if not message or not message.parts:
        return None
    action, kept = None, []
    for part in message.parts:
        text = part.text or ""
        if text.startswith(QUICK_ACTION_PART_PREFIX):
            try:
                parsed = json.loads(text[len(QUICK_ACTION_PART_PREFIX):])
                action = parsed if isinstance(parsed, dict) else action
            except json.JSONDecodeError:
                logger.warning("Ignoring malformed quick-action part")
            continue
        kept.append(part)
    if len(kept) != len(message.parts):
        message.parts = kept
    return action


class QuickActionPlugin(BasePlugin):
    """Moves a web quick action from the runner's message into per-turn `temp:` state."""

    def __init__(self) -> None:
        super().__init__(name="quick_action")

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> Optional[types.Content]:
        action = extract_quick_action(user_message)
        if action is not None:
            invocation_context.session.state[QUICK_ACTION_STATE_KEY] = action
            logger.info("Quick action received: %s", action.get("skill"))
        return None


__all__ = [
    "BIKE_WORKOUT_SKILL",
    "FORCE_PROSE_STATE_KEY",
    "LOAD_SKILL",
    "LOOKUP_GUARD_STATE_KEY",
    "NO_TOOL_CALLS",
    "PLAN_INTAKE",
    "PLAN_INTAKE_STATE_KEY",
    "PROJECT_RACE",
    "QUICK_ACTIONS",
    "QUICK_ACTION_PART_PREFIX",
    "QUICK_ACTION_STATE_KEY",
    "QuickActionPlugin",
    "RUN_WORKOUT_SKILL",
    "SCHEDULE_LOOKUP",
    "SKILL_FREE_ACTIONS",
    "SYNTHESIS_GUARD_STATE_KEY",
    "SYNTHETIC_THOUGHT_SIGNATURE",
    "TREND_ANALYSIS",
    "TREND_PROTOCOL_END",
    "TREND_PROTOCOL_START",
    "TREND_SYNTHESIS_STATE_KEY",
    "WORKOUT_LOOKUP",
    "YEAR_REVIEW",
    "dispatch_quick_action",
    "drop_disabled_tool_calls",
    "extract_quick_action",
    "has_action_or_event_intent",
    "infer_typed_quick_action",
    "is_force_prose",
    "is_lookup_guard",
    "is_plan_intake",
    "is_synthesis_guard",
    "is_trend_synthesis",
    "quick_action_calls",
]
