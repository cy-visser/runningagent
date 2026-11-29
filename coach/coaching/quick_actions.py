"""Web quick actions: deterministic data-tool dispatch for explicit dashboard buttons.

Dashboard feature buttons attach `QUICK_ACTION_PART_PREFIX + json` to the runner's message (Agent
Runtime's `/api/run_sse` drops `state_delta`). `QuickActionPlugin` strips that part before persistence
and stores the action in `temp:quick_action` for that turn. On the turn's first model call,
`dispatch_quick_action` synthesizes the data-tool call directly while keeping `(thinking_config,
system_instruction, tools, tool_config)` 100% identical across turns for Vertex AI implicit caching.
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

from ...features.check_in_report.fetch_checkin_data_tool import fetch_checkin_data_tool
from ...features.check_in_report.refresh_race_projection_tool import (
    refresh_race_projection_tool,
)
from ...features.plan_audit.fetch_plan_audit_data_tool import (
    fetch_plan_audit_data_tool,
)
from ...features.plan_builder.apply_training_plan_tool import apply_training_plan_tool
from ...features.plan_builder.fetch_plan_context_tool import fetch_plan_context_tool
from ...features.trend_analysis.fetch_trend_data_tool import fetch_trend_data_tool
from ...features.workout_analysis.analyze_workout_tool import analyze_workout_tool
from ...features.workout_creator.apply_staged_changes_tool import apply_staged_changes_tool
from ...features.year_review.refresh_year_review_tool import refresh_year_review_tool

logger = logging.getLogger(__name__)

# Set per turn from the web BFF (`webapp/backend/app/quick_actions.py`; contract in test_structure).
QUICK_ACTION_STATE_KEY = "temp:quick_action"
QUICK_ACTION_PART_PREFIX = "[[running_coach:quick_action]]"
# Marks the Build Plan opener invocation so `prepare_coach_request` attaches the brief intake prompt.
PLAN_INTAKE_STATE_KEY = "temp:plan_intake_invocation"

BIKE_WORKOUT_SKILL = "bike-workout-analysis"
RUN_WORKOUT_SKILL = "workout-analysis"
PLAN_INTAKE = "plan-builder:intake"
PROJECT_RACE = "check-in-report:project"
TREND_ANALYSIS = "trend-analysis"
YEAR_REVIEW = "year-review"

# skill -> (data tool, arguments the web app may set)
QUICK_ACTIONS = {
    "check-in-report": (fetch_checkin_data_tool, frozenset({"start_date", "end_date"})),
    PROJECT_RACE: (refresh_race_projection_tool, frozenset({"refresh_analysis_cache"})),
    TREND_ANALYSIS: (fetch_trend_data_tool, frozenset({"weeks"})),
    YEAR_REVIEW: (refresh_year_review_tool, frozenset({"year", "force_full"})),
    "plan-audit": (fetch_plan_audit_data_tool, frozenset({"start_date", "end_date"})),
    RUN_WORKOUT_SKILL: (analyze_workout_tool, frozenset({"date_str", "sport"})),
    "workout-creator": (apply_staged_changes_tool, frozenset({"staged_id"})),
    PLAN_INTAKE: (fetch_plan_context_tool, frozenset()),
    "plan-builder:apply": (apply_training_plan_tool, frozenset({"staged_id", "week"})),
}
# Actions that execute code or use a dedicated non-SKILL.md prompt.
SKILL_FREE_ACTIONS = frozenset({
    TREND_ANALYSIS,
    YEAR_REVIEW,
    "workout-creator",
    "plan-builder:apply",
    PLAN_INTAKE,
    PROJECT_RACE,
})

SYNTHETIC_THOUGHT_SIGNATURE = b"skip_thought_signature_validator"


def is_plan_intake(state: Any, invocation_id: Optional[str]) -> bool:
    """True during the Build Plan opener call (`plan-builder:intake`, this invocation only)."""
    return bool(invocation_id) and bool(state) and state.get(PLAN_INTAKE_STATE_KEY) == invocation_id


def _is_turn_start(llm_request: LlmRequest) -> bool:
    if not llm_request.contents:
        return False
    last = llm_request.contents[-1]
    parts = last.parts or []
    return last.role == "user" and any(p.text for p in parts) and not any(p.function_response for p in parts)


def _no_model_step_yet(callback_context: CallbackContext) -> bool:
    """Covers silent actions whose message has no text (e.g. per-week plan apply)."""
    session = getattr(callback_context, "session", None)
    invocation_id, agent = callback_context.invocation_id, callback_context.agent_name
    return session is not None and not any(
        e.invocation_id == invocation_id and e.author == agent for e in session.events or []
    )


def quick_action_calls(action: Any) -> list[types.Part]:
    """The function-call part for a valid web quick action (`[]` when unknown)."""
    if not isinstance(action, dict) or action.get("skill") not in QUICK_ACTIONS:
        return []
    tool, allowed = QUICK_ACTIONS[action["skill"]]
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
    """before_model_callback: runs an explicit web quick action without a routing LLM call."""
    state = callback_context.state
    action = state.get(QUICK_ACTION_STATE_KEY)
    if not action:
        return None
    if not (_is_turn_start(llm_request) or _no_model_step_yet(callback_context)):
        return None
    state[QUICK_ACTION_STATE_KEY] = None  # consumed once per turn
    parts = quick_action_calls(action)
    if not parts:
        return None
    if action.get("skill") == PLAN_INTAKE:
        state[PLAN_INTAKE_STATE_KEY] = callback_context.invocation_id
    return LlmResponse(content=types.Content(role="model", parts=parts))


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
