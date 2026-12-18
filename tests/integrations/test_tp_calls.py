"""The real `run_tp_tool` calls the MCP tool directly (no ADK node, so no persisted session event)."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from running_coach.integrations.trainingpeaks import tp_calls
from running_coach.shared.tp_payloads import coerce_mcp_payload


class _FakeMcpTool:
    name = "tp_get_workouts"

    def __init__(self) -> None:
        self.calls: list[tuple[dict, Any]] = []

    async def run_async(self, *, args: dict, tool_context: Any) -> dict:
        self.calls.append((args, tool_context))
        # Same shape McpTool._run_async_impl returns (a dumped CallToolResult).
        return {"content": [{"type": "text", "text": '{"workouts": [{"id": 1, "date": "2026-01-02"}]}'}],
                "isError": False}


class _FakeToolContext:
    def __init__(self) -> None:
        self.state = {"user_profile": {"first_name": "Ada", "last_name": "Lovelace"}}
        self.nodes: list[Any] = []

    async def run_node(self, node: Any, node_input: Any = None, **_: Any) -> Any:
        self.nodes.append(node)  # would persist the TP payload as a session event
        raise AssertionError("run_tp_tool must not run the MCP tool as an ADK node")


def test_run_tp_tool_calls_mcp_tool_directly_without_node_event(monkeypatch):
    tool = _FakeMcpTool()
    resolved: list[tuple[str, str]] = []

    async def fake_resolve(state: Any) -> str:
        return "cookie-ada"

    @asynccontextmanager
    async def fake_tp_tool(name: str, cookie: str) -> Any:
        resolved.append((name, cookie))
        yield tool

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tp_calls, "resolve_tp_cookie", fake_resolve)
    monkeypatch.setattr(tp_calls, "tp_tool", fake_tp_tool)
    monkeypatch.setattr(tp_calls, "_tracer", provider.get_tracer("test"))

    ctx = _FakeToolContext()
    raw = asyncio.run(tp_calls.run_tp_tool(ctx, "tp_get_workouts", start_date="2026-01-01", end_date="2026-01-31"))

    assert resolved == [("tp_get_workouts", "cookie-ada")]
    assert tool.calls == [({"start_date": "2026-01-01", "end_date": "2026-01-31"}, ctx)]
    assert ctx.nodes == []
    assert coerce_mcp_payload(raw)["workouts"][0]["id"] == 1

    spans = exporter.get_finished_spans()
    assert [s.name for s in spans] == ["tp_mcp tp_get_workouts"]
    assert dict(spans[0].attributes) == {"tp_mcp.tool": "tp_get_workouts"}  # no payload/args/cookie


def test_run_tp_tool_without_args_passes_empty_dict(monkeypatch):
    tool = _FakeMcpTool()

    async def fake_resolve(state: Any) -> str:
        return "c"

    @asynccontextmanager
    async def fake_tp_tool(name: str, cookie: str) -> Any:
        yield tool

    monkeypatch.setattr(tp_calls, "resolve_tp_cookie", fake_resolve)
    monkeypatch.setattr(tp_calls, "tp_tool", fake_tp_tool)
    asyncio.run(tp_calls.run_tp_tool(_FakeToolContext(), "tp_get_athlete_settings"))
    assert tool.calls[0][0] == {}
