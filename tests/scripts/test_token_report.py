"""scripts/token_report.py aggregation on a synthetic Cloud Trace v1 trace."""

import importlib.util
import pathlib

_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "token_report.py"
_spec = importlib.util.spec_from_file_location("token_report", _PATH)
token_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(token_report)


def _span(sid, name, start, end, parent=None, **labels):
    s = {"spanId": sid, "name": name, "startTime": f"2026-12-01T10:00:{start:06.3f}Z",
         "endTime": f"2026-12-01T10:00:{end:06.3f}Z", "labels": {k.replace("__", "."): str(v) for k, v in labels.items()}}
    if parent:
        s["parentSpanId"] = parent
    return s


def _turn(version="42", trace_id="t1"):
    usage = lambda i, o, r, c: {"gen_ai__usage__input_tokens": i, "gen_ai__usage__output_tokens": o,  # noqa: E731
                                "gen_ai__usage__reasoning__output_tokens": r, "gen_ai__usage__cache_read__input_tokens": c}
    return {"traceId": trace_id, "spans": [
        _span("1", "POST /run_sse", 0, 10, **{"service__version": version}),
        _span("2", "invoke_agent coaching_agent", 0.5, 9.5, "1"),
        _span("3", "generate_content gemini-4-argon", 1, 3, "2", **usage(1000, 100, 50, 600)),
        _span("4", "execute_tool fetch_trend_data", 3, 6, "2"),
        _span("5", "invoke_node tp_get_workouts", 3.1, 3.5, "4"),
        _span("6", "invoke_node tp_get_workouts", 3.6, 4.0, "4"),
        _span("7", "generate_content gemini-flash-lite", 4, 5, "4", **usage(300, 30, 0, 0)),
        _span("8", "generate_content gemini-4-argon", 6, 9, "2", **usage(2000, 200, 0, 1500)),
    ]}


def test_aggregate_per_version():
    bff_only = {"traceId": "b", "spans": [_span("1", "/api/me", 0, 1)]}
    report = token_report.aggregate([_turn(), _turn(trace_id="t2"), _turn("7", "old"), bff_only], min_version=10)

    assert list(report) == ["42"]
    r = report["42"]
    assert r["turns"] == 2
    assert r["coach_calls"] == {"p50": 2, "p90": 2}
    assert r["input"]["p50"] == 3000 and r["output"]["p50"] == 300 and r["thinking"]["p50"] == 50
    assert r["cached"]["p50"] == 2100 and abs(r["cache_ratio"] - 0.7) < 1e-9
    assert r["latency_s"]["p50"] == 10 and r["model_s"]["p50"] == 5 and r["tool_s"]["p50"] == 3
    assert r["nested_llm_calls"] == 2 and r["tp_node_events"] == 4
    assert "42" in token_report.format_report(report)


def test_falls_back_to_coach_attributes_without_gen_ai_cache_usage():
    trace = _turn()
    for s in trace["spans"]:
        s["labels"].pop("gen_ai.usage.cache_read.input_tokens", None)
    trace["spans"][1]["labels"]["coach.cached_tokens"] = "900"
    assert token_report.turn_metrics(trace)["cached"] == 900
