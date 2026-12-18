"""Tests for `ReportMemorySummarizer` at the session compaction threshold."""

import asyncio
import json

from google.adk.events.event import Event
from google.adk.flows.llm_flows.contents import _process_compaction_events
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from running_coach.coach.report_memory import MAX_SUMMARY_OUTPUT_TOKENS, ReportMemorySummarizer
from running_coach.shared.skill_protocol import with_protocol

AUDIT = (
    "### Training Plan Audit\n* Nov 09 - Nov 15: 0 km run\n"
    "  - Fri 13 Nov · Strength · General S&C Work · 45 min [3937622001]"
)
ANALYSIS_OLD = "### Workout Analysis [11] Easy Run 2026-11-05, Pa:Hr 3.1%"
ANALYSIS_NEW = "### Workout Analysis [12] Threshold 2026-11-06, 4x2km @ 4:47/km"


class FakeLlm:
    model = "fake-summarizer"

    def __init__(self):
        self.prompts: list[str] = []
        self.max_tokens: list[int | None] = []

    async def generate_content_async(self, llm_request, stream=False):
        self.prompts.append(llm_request.contents[0].parts[0].text)
        self.max_tokens.append(llm_request.config.max_output_tokens if llm_request.config else None)
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Runner audited the plan.")]))


def _call(name: str, call_id: str, **args) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=name, id=call_id, args=args))


def _resp(name: str, call_id: str, payload: dict) -> types.Part:
    return types.Part(function_response=types.FunctionResponse(name=name, id=call_id, response=payload))


def _event(author: str, ts: float, inv: str, *parts: types.Part) -> Event:
    role = "model" if author != "user" else "user"
    return Event(author=author, timestamp=ts, invocation_id=inv, content=types.Content(role=role, parts=list(parts)))


def test_compacted_history_preserves_latest_reports_verbatim_and_caps_output_tokens():
    events = [
        _event("user", 1.0, "i1", types.Part(text="Audit my schedule")),
        _event("coaching_agent", 2.0, "i1", _call("fetch_plan_audit_data", "c2", start_date="2026-11-02", end_date="2026-11-29")),
        _event("coaching_agent", 3.0, "i1", _resp("fetch_plan_audit_data", "c2", {"result": with_protocol(AUDIT, "plan-audit")})),
        _event("coaching_agent", 4.0, "i1", types.Part(text="thinking...", thought=True), types.Part(text="### Assessment")),
        _event("user", 5.0, "i2", types.Part(text="Analyze Thursday")),
        _event("coaching_agent", 6.0, "i2", _call("analyze_workout", "c3", date_str="2026-11-05")),
        _event("coaching_agent", 7.0, "i2", _resp("analyze_workout", "c3", {"result": ANALYSIS_OLD})),
        _event("user", 8.0, "i3", types.Part(text="And Friday?")),
        _event("coaching_agent", 9.0, "i3", _call("analyze_workout", "c4", date_str="2026-11-06")),
        _event("coaching_agent", 10.0, "i3", _resp("analyze_workout", "c4", {"result": ANALYSIS_NEW})),
    ]
    llm = FakeLlm()
    compacted = asyncio.run(ReportMemorySummarizer(llm=llm).maybe_summarize_events(events=events))

    assert llm.max_tokens == [MAX_SUMMARY_OUTPUT_TOKENS]
    assert "thinking..." not in llm.prompts[0]
    assert "[3937622001]" not in llm.prompts[0]  # raw audit replaced by placeholder in summarizer input

    later = _event("user", 11.0, "i4", types.Part(text="ok add strength training on Nov 13th"))
    processed = _process_compaction_events([*events, compacted, later])
    texts = [p.text for e in processed for p in (e.content.parts if e.content else []) if p.text]
    assert any("[3937622001]" in t for t in texts)
    assert any("Threshold 2026-11-06" in t for t in texts)
    assert not any("Easy Run 2026-11-05" in t for t in texts)
    assert not any("<skill_protocol" in t for t in texts)  # archived report text drops the rubric


def test_compaction_skips_incomplete_mid_plan_apply_slice():
    events = [
        _event("user", 1.0, "i1", types.Part(text="")),
        _event("coaching_agent", 2.0, "i1", _call("apply_training_plan", "a1", staged_id="s1", week=1)),
        _event(
            "coaching_agent",
            3.0,
            "i1",
            _resp(
                "apply_training_plan",
                "a1",
                {"result": json.dumps({"success": True, "week": 1, "applied_training_plan": {"done": False}})},
            ),
        ),
    ]
    llm = FakeLlm()
    assert asyncio.run(ReportMemorySummarizer(llm=llm).maybe_summarize_events(events=events)) is None
    assert llm.prompts == []


def test_rolling_second_compaction_preserves_prior_plan_audit_strips_memory_from_prompt_and_compacts_workout_tables():
    workout_with_table = (
        "### Workout Analysis [99] Intervals 6x600m (Run)\n"
        "Totals: Distance: 9.0km | NGP: 5:45/km\n\n"
        "### Planned structure & execution (threshold pace 4:45/km, LTHR 172 bpm)\n"
        "| Step | Target | Pace (/km) | HR | Form (Cad/SL/GCT/VR) | Δ (s/km) |\n"
        "|---|---|---|---|---|---|\n"
        "| VO2max 1/6 | 600 m @ 3:56–3:59 | 4:13 | 157/169 | 188/1.26/218/6.0 | +14 |\n"
        "| Walk 1/6 | 1:30 @ 8:38–11:52 | 10:24 | 147/169 | 112 | 0 |\n\n"
        "**Repeated blocks:**\n"
        "- 6× 600 m VO2max / 1:30 Walk -> VO2max: spread 2s, HR 157→160 (+3 bpm)"
    )
    first_events = [
        _event("user", 1.0, "i1", types.Part(text="Audit my schedule")),
        _event("coaching_agent", 2.0, "i1", _call("fetch_plan_audit_data", "c1", start_date="2026-12-07", end_date="2027-02-07")),
        _event("coaching_agent", 3.0, "i1", _resp("fetch_plan_audit_data", "c1", {"result": AUDIT})),
        _event("coaching_agent", 4.0, "i1", types.Part(text="### Assessment")),
    ]
    llm = FakeLlm()
    summarizer = ReportMemorySummarizer(llm=llm)
    first_compaction = asyncio.run(summarizer.maybe_summarize_events(events=first_events))
    assert first_compaction is not None

    # Simulate ADK's rolling compaction seed_event (actions=None, content=previous compacted_content).
    seed_event = Event(
        timestamp=first_compaction.actions.compaction.start_timestamp,
        author="model",
        content=first_compaction.actions.compaction.compacted_content,
        invocation_id="seed-1",
    )
    second_slice = [
        seed_event,
        _event("user", 5.0, "i2", types.Part(text="Check Tuesday's intervals")),
        _event("coaching_agent", 6.0, "i2", _call("analyze_workout", "c2", date_str="2026-12-08")),
        _event("coaching_agent", 7.0, "i2", _resp("analyze_workout", "c2", {"result": workout_with_table})),
        _event("coaching_agent", 8.0, "i2", types.Part(text="Solid pacing across the 600s.")),
    ]
    second_compaction = asyncio.run(summarizer.maybe_summarize_events(events=second_slice))
    assert second_compaction is not None

    # Bug 1 regression: prior REPORT MEMORY is stripped from the summarizer LLM prompt.
    assert "REPORT MEMORY:" not in llm.prompts[1]
    assert "[3937622001]" not in llm.prompts[1]
    assert "Runner audited the plan." in llm.prompts[1]

    # Bug 2 regression: prior Plan Audit survives into the 2nd compaction's REPORT MEMORY,
    # while archived analyze_workout strips per-step markdown table rows and keeps Totals + Repeated blocks.
    memory_text = "\n".join(p.text for p in second_compaction.actions.compaction.compacted_content.parts if p.text)
    assert '<report tool="fetch_plan_audit_data"' in memory_text and "[3937622001]" in memory_text
    assert '<report tool="analyze_workout"' in memory_text
    assert "Totals: Distance: 9.0km | NGP: 5:45/km" in memory_text
    assert "**Repeated blocks:**" in memory_text
    assert "| VO2max 1/6 |" not in memory_text and "### Planned structure & execution" not in memory_text
