"""Tool that applies staged workout / note changes (1 to 150+) to TrainingPeaks with rate-limit protection."""

import asyncio
import json
from typing import Optional

from google.adk.tools import FunctionTool, ToolContext

from ...integrations.trainingpeaks import tp_calls
from ...shared.session_state import PLAN_CONTEXT_STATE_KEY
from ...shared.ui_channel import reply
from ...shared.workout_upsert import (
    ACTION_CREATE,
    CALENDAR_UNAVAILABLE_TEXT,
    KIND_WORKOUT,
    already_saved,
    write_changes_throttled,
)
from .helpers.staged_changes import (
    APPLIED_CHANGES_STATE_KEY,
    STAGED_CHANGES_STATE_KEY,
    compact_applied_payload,
    confirmation_text,
)

NOTHING_STAGED_TEXT = "There are no staged changes to apply. Ask me to plan the changes first."
REPLACED_TEXT = (
    "These changes were replaced by a newer set. Use the **Update TrainingPeaks** button on the latest changes."
)
ALREADY_APPLYING_TEXT = "These changes are already being saved to TrainingPeaks. Wait a moment for the result."
_sleep = asyncio.sleep  # module-level hook so tests can skip real 429 backoff
# staged_ids being written by this process: a second apply of the same set (another tab) is refused.
_APPLYING: set[str] = set()


def _coded(tool_context: ToolContext, text: str, reason: str) -> str:
    reply(tool_context, text)
    return json.dumps({"success": False, "reason": reason}, ensure_ascii=False, separators=(",", ":"))


async def _drop_saved_creates(tool_context: ToolContext, changes: list[dict]) -> tuple[list[dict], list[dict]]:
    """(changes still to write, results of creates TrainingPeaks already has) on Resume: a create whose call
    errored may have been saved anyway, so the affected days are re-read uncached first (raises when unreadable)."""
    days = sorted(str(c["date"])[:10] for c in changes if c.get("kind") == KIND_WORKOUT and c.get("action") == ACTION_CREATE)
    if not days:
        return changes, []
    workouts = await tp_calls.fetch_workouts(tool_context, days[0], days[-1], bypass_cache=True)
    todo, saved = [], []
    for change in changes:
        existing = already_saved(change, workouts) if change.get("action") == ACTION_CREATE else None
        if existing is None:
            todo.append(change)
        else:
            saved.append({**{k: v for k, v in change.items() if k not in ("structured_workout", "builder_thr")},
                          "ok": True, "id": str(existing.get("id") or "")})
    return todo, saved


async def apply_staged_changes(tool_context: ToolContext, staged_id: Optional[str] = None) -> str:
    """Applies already-staged changes on chat approval (never call to stage new edits)."""
    staged = tool_context.state.get(STAGED_CHANGES_STATE_KEY)
    if not isinstance(staged, dict) or not staged.get("changes"):
        return _coded(tool_context, NOTHING_STAGED_TEXT, "nothing_staged")
    if staged_id and staged_id != staged.get("staged_id"):
        return _coded(tool_context, REPLACED_TEXT, "replaced")
    key = str(staged.get("staged_id") or "")
    if key in _APPLYING:
        return _coded(tool_context, ALREADY_APPLYING_TEXT, "already_applying")

    _APPLYING.add(key)
    try:
        orig_changes = list(staged["changes"])
        saved: list[dict] = []
        if staged.get("resume"):
            try:
                orig_changes, saved = await _drop_saved_creates(tool_context, orig_changes)
            except Exception:  # never re-create without knowing what TrainingPeaks already saved
                return _coded(tool_context, CALENDAR_UNAVAILABLE_TEXT, "calendar_unavailable")
        written = await write_changes_throttled(tool_context, orig_changes, sleep=_sleep)
    finally:
        _APPLYING.discard(key)
        tp_calls.invalidate_session_tp_cache(tool_context)
    results = [*saved, *written]
    remaining = [orig for orig, res in zip(orig_changes, written) if not res.get("ok")]
    if remaining:
        # Keep only unapplied failed items staged so pressing Update TrainingPeaks retries them with 0 LLM calls;
        # `resume` makes that retry re-read the calendar first (a failed create may have been saved).
        tool_context.state[STAGED_CHANGES_STATE_KEY] = {**staged, "changes": remaining, "resume": True}
    else:
        tool_context.state[STAGED_CHANGES_STATE_KEY] = None
        tool_context.state[APPLIED_CHANGES_STATE_KEY] = {
            "staged_id": staged.get("staged_id"),
            "applied": sum(1 for r in results if r.get("ok")),
            "failed": 0,
        }
    if any(r.get("ok") for r in results):
        tool_context.state[PLAN_CONTEXT_STATE_KEY] = None
    reply(tool_context, confirmation_text(results))
    return json.dumps(compact_applied_payload(results, len(remaining)), ensure_ascii=False, separators=(",", ":"))


apply_staged_changes_tool = FunctionTool(apply_staged_changes)
