"""Pure translation between ADK `/run_sse` / session events and the browser SSE protocol."""

from __future__ import annotations

import json
import logging
from typing import Any, Literal, Optional

logger = logging.getLogger(__name__)

# The browser never sees raw agent/server error text (details are logged server-side).
GENERIC_AGENT_ERROR = "The coach ran into a problem. Please try again in a moment."

MessageKind = Literal["checkin", "trend", "workout", "audit", "nutrition", "chat"]

WHITELISTED_REPORT_KEYS: dict[str, Literal["checkin", "trend", "audit", "workout"]] = {
    "checkin_report_data": "checkin",
    "trend_report_data": "trend",
    "audit_report_data": "audit",
    "workout_report_data": "workout",
}

# Staged workout changes (web card with the "Update TrainingPeaks" button) and their application.
# Separate from reports so one coach message can carry both a report and a staged-changes card.
# A staged training plan (plan-builder card, applied week by week) follows the same pattern.
CHANGE_EVENT_KEYS: dict[str, Literal["staged", "applied", "plan_staged", "plan_applied", "schedule"]] = {
    "staged_workout_changes": "staged",
    "applied_workout_changes": "applied",
    "staged_training_plan": "plan_staged",
    "applied_training_plan": "plan_applied",
    "schedule_data": "schedule",
}
PLAN_BACKEND_ONLY_KEYS = ("spec", "zones")

TOOL_LABELS: dict[str, str] = {
    "fetch_checkin_data": "Pulling 14 days of TrainingPeaks data",
    "refresh_race_projection": "Refreshing race prediction",
    "refresh_year_review": "Compiling your annual review",
    "fetch_trend_data": "Analysing 6-month training log & load capacity",
    "analyze_workout": "Analysing workout telemetry & recovery",
    "fetch_plan_audit_data": "Auditing weekly schedule & calendar notes",
    "get_schedule": "Checking your TrainingPeaks calendar",
    "fetch_nutrition_context": "Loading fueling & weather forecast",
    "stage_workout_changes": "Staging plan changes",
    "apply_staged_changes": "Updating TrainingPeaks",
    "fetch_plan_context": "Reading your training history",
    "stage_training_plan": "Building your plan",
    "stage_plan_deletion": "Checking planned workouts to remove",
    "apply_training_plan": "Updating TrainingPeaks",
    "get_weather": "Checking local weather forecast",
    "lookup_shoes": "Looking up current shoe specs & reviews",
    "request_new_goal": "Starting goal setup",
}

TOOL_TO_MESSAGE_KIND: dict[str, MessageKind] = {
    "fetch_checkin_data": "checkin",
    "fetch_trend_data": "trend",
    "analyze_workout": "workout",
    "fetch_plan_audit_data": "audit",
    "fetch_nutrition_context": "nutrition",
}


def label_for_tool(name: str) -> str:
    return TOOL_LABELS.get(name, f"Running {name.replace('_', ' ')}")


def infer_message_kind(tools_used: set[str], report_kind: Optional[str] = None) -> MessageKind:
    if report_kind in ("checkin", "trend", "audit", "workout"):
        return report_kind  # type: ignore[return-value]
    for tool_name in ("fetch_checkin_data", "fetch_trend_data", "analyze_workout", "fetch_plan_audit_data", "fetch_nutrition_context"):
        if tool_name in tools_used:
            return TOOL_TO_MESSAGE_KIND[tool_name]
    return "chat"


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# Coded replies and UI-only report payloads of the agent's tools (`renderUiWidgets`; contract in
# running_coach/shared/ui_channel.py).
UI_PROVIDER = "running_coach"
REPLY = "reply"
REPORT = "report"


def _widget_data(adk_event: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    actions = adk_event.get("actions")
    widgets = (actions.get("renderUiWidgets") or actions.get("render_ui_widgets")) if isinstance(actions, dict) else None
    out = []
    for widget in widgets if isinstance(widgets, list) else []:
        payload = widget.get("payload") if isinstance(widget, dict) else None
        if widget.get("provider") == UI_PROVIDER and isinstance(payload, dict) and payload.get("kind") == kind:
            data = payload.get("data")
            if isinstance(data, dict):
                out.append(data)
    return out


def _reply_texts(adk_event: dict[str, Any]) -> list[str]:
    return [t for d in _widget_data(adk_event, REPLY) if isinstance(t := d.get("text"), str) and t]


def _report_payloads(adk_event: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted report payloads keyed like WHITELISTED_REPORT_KEYS: UI widgets (check-in, trend, audit)
    plus the session-state ones (workout report, also read back by the agent)."""
    found = dict(_extract_state_delta(adk_event))
    for d in _widget_data(adk_event, REPORT):
        if isinstance(d.get("key"), str):
            found[d["key"]] = d.get("report")
    return found


def _extract_state_delta(adk_event: dict[str, Any]) -> dict[str, Any]:
    actions = adk_event.get("actions")
    if not isinstance(actions, dict):
        return {}
    sd = actions.get("stateDelta") or actions.get("state_delta")
    return sd if isinstance(sd, dict) else {}


def _int_field(mapping: dict[str, Any], *keys: str) -> Optional[int]:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


def _extract_call_usage(adk_event: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Extracts one LLM call's token counts (and optional model version) from an ADK event."""
    raw = adk_event.get("usageMetadata") or adk_event.get("usage_metadata")
    if not isinstance(raw, dict):
        return None
    prompt = _int_field(raw, "promptTokenCount", "prompt_token_count")
    tool_prompt = _int_field(raw, "toolUsePromptTokenCount", "tool_use_prompt_token_count")
    cached = _int_field(raw, "cachedContentTokenCount", "cached_content_token_count")
    candidates = _int_field(raw, "candidatesTokenCount", "candidates_token_count")
    thoughts = _int_field(raw, "thoughtsTokenCount", "thoughts_token_count")
    if prompt is None and tool_prompt is None and candidates is None and thoughts is None:
        return None
    step: dict[str, Any] = {
        "input_tokens": (prompt or 0) + (tool_prompt or 0),
        "cached_tokens": cached or 0,
        "output_tokens": (candidates or 0) + (thoughts or 0),
    }
    model = adk_event.get("modelVersion") or adk_event.get("model_version")
    if isinstance(model, str) and model.strip():
        step["model"] = model.strip()
    return step


class TurnEventTranslator:
    """Stateful per-turn translator turning raw ADK SSE JSON events into UI `(event_name, payload)` pairs."""

    def __init__(self) -> None:
        self.tools_used: set[str] = set()
        self.report_kind: Optional[str] = None
        self._thinking_emitted: bool = False
        # Final texts of this turn's model responses: a turn can hold several (e.g. recommendations,
        # then the coded "changes staged" line), and the bubble shows all of them.
        self._final_texts: list[str] = []
        self._delta_open: bool = False
        self._usage_steps: list[dict[str, Any]] = []
        self._seen_usage_ids: set[str] = set()

    def _record_usage(self, adk_event: dict[str, Any], out: list[tuple[str, dict[str, Any]]]) -> None:
        """Records token usage on finalized (`partial=False`) model events to avoid streaming double-counts."""
        if bool(adk_event.get("partial")):
            return
        step = _extract_call_usage(adk_event)
        if step is None:
            return
        event_id = str(adk_event.get("id") or "").strip()
        if event_id:
            if event_id in self._seen_usage_ids:
                return
            self._seen_usage_ids.add(event_id)
        self._usage_steps.append(step)
        out.append(
            (
                "usage",
                {
                    "input_tokens": sum(s["input_tokens"] for s in self._usage_steps),
                    "cached_tokens": sum(s["cached_tokens"] for s in self._usage_steps),
                    "output_tokens": sum(s["output_tokens"] for s in self._usage_steps),
                    "calls": len(self._usage_steps),
                    "steps": list(self._usage_steps),
                },
            )
        )

    def feed(self, adk_event: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        out: list[tuple[str, dict[str, Any]]] = []

        err = adk_event.get("errorMessage") or adk_event.get("error_message")
        if err:
            logger.warning("Agent turn failed: %s", str(err)[:500])
            out.append(("error", {"message": GENERIC_AGENT_ERROR}))
            return out

        state_delta = _extract_state_delta(adk_event)
        reports = _report_payloads(adk_event)
        for state_key, r_kind in WHITELISTED_REPORT_KEYS.items():
            payload = reports.get(state_key)
            if isinstance(payload, dict):
                self.report_kind = r_kind
                out.append(("report", {"kind": r_kind, "data": payload}))
        for state_key, ev_name in CHANGE_EVENT_KEYS.items():
            payload = state_delta.get(state_key)
            if isinstance(payload, dict):
                if ev_name == "plan_staged":
                    # The plan spec and zones are backend-only (re-expanded at apply time).
                    payload = {k: v for k, v in payload.items() if k not in PLAN_BACKEND_ONLY_KEYS}
                out.append((ev_name, payload))

        author = str(adk_event.get("author") or "")
        if author == "user":
            return out

        content = adk_event.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            self._add_replies(adk_event, out)
            self._record_usage(adk_event, out)
            return out

        is_partial = bool(adk_event.get("partial"))
        visible_texts: list[str] = []

        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("thought"):
                if not self._thinking_emitted:
                    self._thinking_emitted = True
                    out.append(("status", {"phase": "thinking"}))
                continue

            fn_call = part.get("functionCall") or part.get("function_call")
            if isinstance(fn_call, dict) and fn_call.get("name"):
                t_name = str(fn_call["name"])
                self.tools_used.add(t_name)
                self._thinking_emitted = False
                out.append(("tool", {"name": t_name, "label": label_for_tool(t_name), "state": "start"}))
                continue

            fn_resp = part.get("functionResponse") or part.get("function_response")
            if isinstance(fn_resp, dict) and fn_resp.get("name"):
                t_name = str(fn_resp["name"])
                self.tools_used.add(t_name)
                out.append(("tool", {"name": t_name, "label": label_for_tool(t_name), "state": "done"}))
                continue

            text = part.get("text")
            if isinstance(text, str) and text:
                visible_texts.append(text)

        if visible_texts:
            joined = "".join(visible_texts)
            if is_partial:
                if self._final_texts and not self._delta_open:
                    joined = "\n\n" + joined  # a new response after an earlier one in this turn
                self._delta_open = True
                out.append(("delta", {"text": joined}))
            else:
                if not self._final_texts or self._final_texts[-1] != joined:
                    self._final_texts.append(joined)
                self._delta_open = False
                kind = infer_message_kind(self.tools_used, self.report_kind)
                out.append(("message", {"text": "\n\n".join(self._final_texts), "kind": kind}))
                self._thinking_emitted = False

        self._add_replies(adk_event, out)
        self._record_usage(adk_event, out)
        return out

    def _add_replies(self, adk_event: dict[str, Any], out: list) -> list[tuple[str, dict[str, Any]]]:
        """A tool's coded reply joins the turn's message, after any text the coach wrote."""
        replies = _reply_texts(adk_event)
        if replies:
            self._final_texts.extend(replies)
            kind = infer_message_kind(self.tools_used, self.report_kind)
            out.append(("message", {"text": "\n\n".join(self._final_texts), "kind": kind}))
        return out
