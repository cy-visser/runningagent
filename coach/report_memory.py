"""Session compaction summarizer (`ReportMemorySummarizer`).

Normal multi-turn requests keep `llm_request.contents` 100% append-only (no per-turn mutation of
completed turns) so Vertex AI's implicit prefix cache reuses the entire growing conversation.
Once a session exceeds `EventsCompactionConfig.token_threshold` (`24,000` tokens in `agent.py`),
`ReportMemorySummarizer` summarizes older turns in `<= 160` words (`ONBOARDING_MODEL`) and appends
the latest usable output of each report tool inside `<report ...>` blocks so `[workout_id]`s
and exact telemetry survive rolling compactions (per-lap tables in archived `analyze_workout`
blocks are stripped to avoid carrying multi-KB lap tables indefinitely).
"""

from datetime import datetime, timezone
import json
import re
from typing import Optional

from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.events.event import Event
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.genai import types

REPORT_LABELS = {
    "fetch_plan_audit_data": "Plan audit",
    "get_schedule": "Schedule",
    "analyze_workout": "Workout analysis",
    "fetch_checkin_data": "Check-in",
    "fetch_trend_data": "Trend analysis",
}
PLAN_APPLY = "apply_training_plan"
PLAN_CONTEXT = "fetch_plan_context"
LOAD_SKILL = "load_skill"
MAX_SUMMARY_OUTPUT_TOKENS = 450

REPORT_MEMORY_HEADER = (
    "REPORT MEMORY: the latest report output from this part of the conversation, verbatim. Use it to "
    "answer follow-ups (planned sessions carry their [workout_id])."
)

COACH_SUMMARY_PROMPT = (
    "Summarize this runner-coach conversation in <= 160 words using compact bullets. Preserve: "
    "(1) runner requests, preferences, constraints, and dates; "
    "(2) coach recommendations and agreed decisions; "
    "(3) TrainingPeaks changes strictly separated into APPLIED (confirmed by apply_staged_changes / "
    "apply_training_plan) vs STAGED/PROPOSED (never mark staged or discussed ideas as applied); "
    "(4) open questions. Report data is stored separately: do not restate report numbers or calendars.\n\n"
    "{conversation_history}"
)


def result_text(response: types.FunctionResponse) -> str:
    payload = response.response or {}
    value = payload.get("result", payload) if isinstance(payload, dict) else payload
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _result_json(response: types.FunctionResponse) -> dict:
    try:
        parsed = json.loads(result_text(response))
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_usable(text: str) -> bool:
    stripped = text.lstrip()
    return bool(stripped) and not stripped.startswith("Error")


def _args_label(args: Optional[dict]) -> str:
    return ", ".join(f"{k}={v}" for k, v in (args or {}).items() if v not in (None, ""))


def _run_label(timestamp: Optional[float]) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def report_block(tool: str, args: Optional[dict], timestamp: Optional[float], text: str) -> str:
    attrs = f'tool="{tool}" label="{REPORT_LABELS.get(tool, tool)}"'
    if _args_label(args):
        attrs += f' args="{_args_label(args).replace(chr(34), chr(39))}"'
    if _run_label(timestamp):
        attrs += f' run="{_run_label(timestamp)}"'
    return f"<report {attrs}>\n{text.strip()}\n</report>"


_REPORT_BLOCK_RE = re.compile(r'<report\s+tool="([^"]+)"([^>]*)>\n?(.*?)\n?</report>', re.DOTALL)
_TABLE_HEADING_PREFIXES = ("### Planned structure & execution", "Laps Breakdown:")


def _compact_report_text(tool: str, text: str) -> str:
    """Strips multi-row per-step/lap markdown tables from archived `analyze_workout` report memory."""
    if tool != "analyze_workout":
        return text
    raw_lines = text.splitlines()
    kept: list[str] = []
    i = 0
    while i < len(raw_lines):
        ln = raw_lines[i]
        if ln.lstrip().startswith("|"):
            i += 1
            continue
        if (
            ln.startswith(_TABLE_HEADING_PREFIXES)
            and i + 1 < len(raw_lines)
            and raw_lines[i + 1].lstrip().startswith("|")
        ):
            i += 1
            continue
        if not ln.strip() and kept and not kept[-1].strip():
            i += 1
            continue
        kept.append(ln)
        i += 1
    return "\n".join(kept).strip()


def latest_report_blocks(events: list[Event]) -> list[str]:
    """One `<report>` block per report tool from `events`, carrying forward prior report memory."""
    calls: dict[str, dict] = {}
    latest: dict[str, str] = {}
    for event in events:
        for part in (event.content.parts if event.content else None) or []:
            if part.text and part.text.lstrip().startswith(REPORT_MEMORY_HEADER):
                for m in _REPORT_BLOCK_RE.finditer(part.text):
                    tool_name, attrs, body = m.group(1), m.group(2), m.group(3)
                    if tool_name in REPORT_LABELS:
                        compact = _compact_report_text(tool_name, body.strip())
                        latest[tool_name] = f'<report tool="{tool_name}"{attrs}>\n{compact}\n</report>'
                continue
            if part.function_call and part.function_call.id:
                calls[part.function_call.id] = part.function_call.args or {}
            response = part.function_response
            if not response or response.name not in REPORT_LABELS:
                continue
            text = result_text(response)
            if _is_usable(text):
                latest[response.name] = report_block(
                    response.name,
                    calls.get(response.id or ""),
                    event.timestamp,
                    _compact_report_text(response.name, text),
                )
    return [latest[tool] for tool in REPORT_LABELS if tool in latest]


def _is_mid_plan_apply(events: list[Event]) -> bool:
    """True when the compaction slice ends on an incomplete per-week `apply_training_plan` event."""
    for event in reversed(events):
        if not event.content or not event.content.parts:
            continue
        for part in reversed(event.content.parts):
            response = part.function_response
            if not response:
                continue
            if response.name != PLAN_APPLY:
                return False
            state = _result_json(response).get("applied_training_plan")
            return isinstance(state, dict) and state.get("done") is False
    return False


def _prepare_events_for_summary(events: list[Event]) -> list[Event]:
    """Strips thoughts, legacy skill loads, and raw report dumps before LLM summarization."""
    out: list[Event] = []
    for event in events:
        if not event.content or not event.content.parts or (event.actions and event.actions.compaction):
            out.append(event)
            continue
        parts: list[types.Part] = []
        changed = False
        for part in event.content.parts:
            if getattr(part, "thought", False):
                changed = True
                continue
            if part.text and part.text.lstrip().startswith(REPORT_MEMORY_HEADER):
                changed = True
                continue
            call, response = part.function_call, part.function_response
            if (call and call.name == LOAD_SKILL) or (response and response.name == LOAD_SKILL):
                changed = True
                continue
            if response and (response.name in REPORT_LABELS or response.name == PLAN_CONTEXT):
                part = part.model_copy(
                    update={
                        "function_response": response.model_copy(
                            update={"response": {"result": "[report output kept verbatim in report memory]"}}
                        )
                    }
                )
                changed = True
            if not (part.text or part.function_call or part.function_response or part.inline_data or part.file_data):
                changed = True
                continue
            parts.append(part)
        if not parts:
            continue
        out.append(
            event.model_copy(update={"content": event.content.model_copy(update={"parts": parts})})
            if changed
            else event
        )
    return out


class _CappedSummarizerLlm:
    def __init__(self, inner: BaseLlm):
        self._inner = inner
        self.model = getattr(inner, "model", "")

    def generate_content_async(self, llm_request: LlmRequest, stream: bool = False):
        cfg = llm_request.config or types.GenerateContentConfig()
        llm_request.config = cfg.model_copy(update={"max_output_tokens": MAX_SUMMARY_OUTPUT_TOKENS})
        return self._inner.generate_content_async(llm_request, stream=stream)


class ReportMemorySummarizer(LlmEventSummarizer):
    """LLM summary of older turns plus the latest report output verbatim."""

    def __init__(self, llm: BaseLlm, prompt_template: Optional[str] = None):
        super().__init__(llm=_CappedSummarizerLlm(llm), prompt_template=prompt_template or COACH_SUMMARY_PROMPT)

    def _format_events_for_prompt(self, events: list[Event]) -> str:
        return super()._format_events_for_prompt(_prepare_events_for_summary(events))

    async def maybe_summarize_events(self, *, events: list[Event]) -> Optional[Event]:
        if _is_mid_plan_apply(events):
            return None
        compacted = await super().maybe_summarize_events(events=events)
        blocks = latest_report_blocks(events)
        if compacted is None or not blocks:
            return compacted
        content = compacted.actions.compaction.compacted_content
        memory = "\n\n".join([REPORT_MEMORY_HEADER, *blocks])
        content.parts = [*(content.parts or []), types.Part(text=memory)]
        return compacted
