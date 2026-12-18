"""Web quick actions: deterministic data-tool dispatch for explicit dashboard buttons.

Dashboard feature buttons attach `QUICK_ACTION_PART_PREFIX + json` to the runner's message (Agent
Runtime's `/api/run_sse` drops `state_delta`). `QuickActionPlugin` strips that part before persistence
and stores the action in `temp:quick_action` for that turn. On the turn's first model call,
`dispatch_quick_action` synthesizes the data-tool call directly while keeping `(thinking_config,
system_instruction, tools, tool_config)` 100% identical across turns for Vertex AI implicit caching.
"""

import json
import logging
import re
import uuid
from datetime import date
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
from ...features.plan_builder.stage_plan_deletion_tool import stage_plan_deletion_tool
from ...features.trend_analysis.fetch_trend_data_tool import fetch_trend_data_tool
from ...features.workout_analysis.analyze_workout_tool import analyze_workout_tool
from ...features.workout_creator.apply_staged_changes_tool import apply_staged_changes_tool
from ...features.year_review.refresh_year_review_tool import refresh_year_review_tool
from ...shared.skill_protocol import RUN_WORKOUT_SKILL, TREND_ANALYSIS
from ..model_config import SKIP_SIGNATURE

logger = logging.getLogger(__name__)

# Set per turn from the web BFF (`webapp/backend/app/quick_actions.py`; contract in test_structure).
QUICK_ACTION_STATE_KEY = "temp:quick_action"
QUICK_ACTION_PART_PREFIX = "[[running_coach:quick_action]]"

PLAN_INTAKE = "plan-builder:intake"
PLAN_DELETE = "plan-builder:delete"
PROJECT_RACE = "check-in-report:project"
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
    PLAN_INTAKE: (fetch_plan_context_tool, frozenset({"start_date", "end_date", "mode"})),
    PLAN_DELETE: (stage_plan_deletion_tool, frozenset({"start_date", "end_date", "delete_events"})),
    "plan-builder:apply": (apply_training_plan_tool, frozenset({"staged_id", "week"})),
}
# Actions that execute code, use a non-SKILL.md prompt, or use a `:`-suffixed key whose skill is
# attached from tool output (`plan-builder:intake` activates `plan-builder` via `has_active_plan_context`).
SKILL_FREE_ACTIONS = frozenset({
    TREND_ANALYSIS,
    YEAR_REVIEW,
    "workout-creator",
    "plan-builder:apply",
    PLAN_INTAKE,
    PLAN_DELETE,
    PROJECT_RACE,
})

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
            thought_signature=SKIP_SIGNATURE,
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
    return LlmResponse(content=types.Content(role="model", parts=parts))


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STAGED_ID_RE = re.compile(r"^[0-9a-f-]{36}$")


def _iso_date(v: Any) -> bool:
    if not isinstance(v, str) or not _ISO_DATE_RE.match(v):
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _int_in(lo: int, hi: int) -> Any:
    return lambda v: type(v) is int and lo <= v <= hi


# Same types/ranges as the web BFF contract (`webapp/backend/app/quick_actions.py`).
_ARG_VALIDATORS = {
    "start_date": _iso_date,
    "end_date": _iso_date,
    "date_str": lambda v: v == "today" or _iso_date(v),
    "sport": lambda v: v in ("run", "bike"),
    "weeks": _int_in(6, 52),
    "week": _int_in(1, 52),
    "year": _int_in(2000, 2100),
    "refresh_analysis_cache": lambda v: isinstance(v, bool),
    "force_full": lambda v: isinstance(v, bool),
    "delete_events": lambda v: isinstance(v, bool),
    "staged_id": lambda v: isinstance(v, str) and bool(_STAGED_ID_RE.match(v)),
    "mode": lambda v: v in ("new", "overhaul"),
}


def _invalid_args(action: dict) -> list[str]:
    """Names of set, allowed arguments whose value fails its type/range check (unknown skill -> ["skill"])."""
    if action.get("skill") not in QUICK_ACTIONS:
        return ["skill"]
    args = action.get("args")
    if args is None:
        return []
    if not isinstance(args, dict):
        return ["args"]
    allowed = QUICK_ACTIONS[action["skill"]][1]
    return [k for k, v in args.items() if k in allowed and v is not None and not _ARG_VALIDATORS[k](v)]


def extract_quick_action(message: Optional[types.Content]) -> Optional[dict]:
    """Strips a trailing quick-action part from `message` in place; returns the validated action.

    Only the LAST part may carry the marker (the web BFF appends it after the runner's text); invalid
    actions (unknown skill, bad argument types/ranges) are rejected with a log line.
    """
    if not message or not message.parts:
        return None
    text = message.parts[-1].text or ""
    if not text.startswith(QUICK_ACTION_PART_PREFIX):
        return None
    message.parts = message.parts[:-1]
    try:
        action = json.loads(text[len(QUICK_ACTION_PART_PREFIX):])
    except json.JSONDecodeError:
        logger.warning("Ignoring malformed quick-action part")
        return None
    if not isinstance(action, dict):
        logger.warning("Ignoring non-object quick-action part")
        return None
    invalid = _invalid_args(action)
    if invalid:
        logger.warning("Rejecting quick action %s: invalid %s", action.get("skill"), ", ".join(invalid))
        return None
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
