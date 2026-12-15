"""Shared ADK session-state keys and profile state synchronisation."""

from typing import Any

# ADK user-scoped state key set by the Cloud Run web backend on every turn with the IAP-verified email.
AUTH_EMAIL_STATE_KEY = "user:auth_email"
# Cached plan-builder window, mode and resolved zones (cleared only when workouts are applied to TrainingPeaks).
PLAN_CONTEXT_STATE_KEY = "plan_context_cache"
STAGED_PLAN_STATE_KEY = "staged_training_plan"
APPLIED_PLAN_STATE_KEY = "applied_training_plan"
WORKOUT_REPORT_STATE_KEY = "workout_report_data"
SCHEDULE_DATA_STATE_KEY = "schedule_data"
STANDALONE_WORKOUT_ALLOWED_TOOLS = frozenset({"analyze_workout", "get_weather"})


def sync_profile_to_state(ctx: Any, profile: dict) -> None:
    """Stores `user_profile` in session state.

    Everything else the coach needs (date, summary, goal plan) is derived from the
    profile when the instruction is built, so it is not duplicated in state.
    """
    ctx.state["user_profile"] = profile


def count_invocation_attempts(tool_context: Any, state_key: str) -> int:
    """Increments and returns a per-invocation retry counter stored in temporary session state."""
    invocation = getattr(tool_context, "invocation_id", None)
    seen = tool_context.state.get(state_key) or {}
    count = (seen.get("count", 0) if seen.get("invocation") == invocation else 0) + 1
    tool_context.state[state_key] = {"invocation": invocation, "count": count}
    return count


def wrote_text_this_turn(tool_context: Any) -> bool:
    """True when the coach already emitted visible non-thought text in the current invocation."""
    invocation = getattr(tool_context, "invocation_id", None)
    session = getattr(tool_context, "session", None)
    for event in reversed(getattr(session, "events", None) or []):
        if event.invocation_id != invocation:
            break
        if event.author == "user" or event.partial or not event.content:
            continue
        if any(p.text and p.text.strip() and not p.thought for p in event.content.parts or []):
            return True
    return False


def invocation_tool_calls(tool_context: Any) -> list[str]:
    """Names of non-partial tool calls emitted by the active agent in the current invocation."""
    invocation = getattr(tool_context, "invocation_id", None)
    session = getattr(tool_context, "session", None)
    agent_name = getattr(tool_context, "agent_name", None)
    names: list[str] = []
    for event in reversed(getattr(session, "events", None) or []):
        if event.invocation_id != invocation:
            break
        if event.author == "user" or event.partial or not event.content:
            continue
        if agent_name and event.author != agent_name:
            continue
        for part in event.content.parts or []:
            if part.function_call and part.function_call.name:
                names.append(part.function_call.name)
    return names
