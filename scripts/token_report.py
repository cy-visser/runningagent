#!/usr/bin/env python3
"""Read-only token/latency report per deployed agent version, from Cloud Trace.

    python scripts/token_report.py --project my-project --since-days 14 --min-version 40
    python scripts/token_report.py --input traces.jsonl            # analyze previously saved traces

Fetches COMPLETE traces with the Cloud Trace v1 API (gcloud user credentials, 429 backoff), groups agent turns
by `service.version` and reports, per version: turns, coach LLM calls/turn, input/output/thinking/cached
tokens per turn (ADK `gen_ai.usage.*`, falling back to `coach.*` agent attributes), cache ratio, turn latency,
model vs tool time, nested LLM calls inside tools, and ADK tool-node spans for TrainingPeaks calls (each one
persisted a session event before tp_calls stopped using `run_node`).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys
import time
from typing import Any, Iterable, Iterator, Optional
import urllib.error
import urllib.parse
import urllib.request

COACH_AGENT_SPAN = "invoke_agent coaching_agent"
TP_NODE_PREFIX = "invoke_node tp_"


def fetch_traces(project: str, since_days: int, *, max_retries: int = 8) -> Iterator[dict]:
    """Yields COMPLETE traces of the last `since_days` days (read-only)."""
    token = subprocess.check_output(["gcloud", "auth", "print-access-token"], text=True).strip()
    start = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {"view": "COMPLETE", "pageSize": "100", "startTime": start}
    while True:
        url = f"https://cloudtrace.googleapis.com/v1/projects/{project}/traces?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "x-goog-user-project": project})
        for attempt in range(max_retries):
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    raise
                time.sleep(min(60, 5 * 2 ** attempt))
        else:
            raise SystemExit("Cloud Trace kept rate limiting (HTTP 429)")
        yield from data.get("traces", [])
        if not data.get("nextPageToken"):
            return
        params["pageToken"] = data["nextPageToken"]


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _dur(span: dict) -> float:
    return (_ts(span["endTime"]) - _ts(span["startTime"])).total_seconds()


def _int(v: Any) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _q(vals: list[float], p: float) -> float:
    vals = sorted(vals)
    return vals[min(len(vals) - 1, max(0, round(p * (len(vals) - 1))))] if vals else 0


def _version(spans: list[dict]) -> str:
    return next((str(s["labels"]["service.version"]) for s in spans if s.get("labels", {}).get("service.version")), "?")


def _version_key(v: str) -> tuple:
    return (0, int(v), v) if v.isdigit() else (1, 0, v)


def _owner(span: dict, by_id: dict[str, dict]) -> Optional[str]:
    """Nearest ancestor that owns an LLM call: a tool, an agent or compaction."""
    parent = span.get("parentSpanId")
    while parent and parent in by_id:
        name = by_id[parent]["name"]
        if name.startswith(("execute_tool", "invoke_agent", "compact")):
            return name
        parent = by_id[parent].get("parentSpanId")
    return None


def turn_metrics(trace: dict) -> Optional[dict]:
    """Per-turn metrics for one trace, or None when it is not a coaching turn."""
    spans = trace.get("spans") or []
    agent = next((s for s in spans if s["name"] == COACH_AGENT_SPAN), None)
    if agent is None:
        return None
    by_id = {s["spanId"]: s for s in spans}
    root = min(spans, key=lambda s: s.get("startTime", ""))
    coach_calls, nested_calls = [], 0
    for g in spans:
        if not g["name"].startswith("generate_content"):
            continue
        owner = _owner(g, by_id)
        if owner == COACH_AGENT_SPAN:
            coach_calls.append(g)
        elif owner and owner.startswith("execute_tool"):
            nested_calls += 1

    def usage(key: str) -> int:
        return sum(_int(g.get("labels", {}).get(key)) for g in coach_calls)

    agent_labels = agent.get("labels", {})
    has_gen_ai_cache = any("gen_ai.usage.cache_read.input_tokens" in g.get("labels", {}) for g in coach_calls)
    input_tokens = usage("gen_ai.usage.input_tokens") or _int(agent_labels.get("coach.input_tokens"))
    tool_spans = [s for s in spans if s["name"].startswith("execute_tool")
                  and not (_owner(s, by_id) or "").startswith("execute_tool")]
    return {
        "version": _version(spans),
        "coach_calls": len(coach_calls),
        "input": input_tokens,
        "output": usage("gen_ai.usage.output_tokens") or _int(agent_labels.get("coach.output_tokens")),
        "thinking": usage("gen_ai.usage.reasoning.output_tokens") or _int(agent_labels.get("coach.thoughts_tokens")),
        "cached": usage("gen_ai.usage.cache_read.input_tokens") if has_gen_ai_cache
        else _int(agent_labels.get("coach.cached_tokens")),
        "latency_s": _dur(root),
        "model_s": sum(_dur(g) for g in coach_calls),
        "tool_s": sum(_dur(s) for s in tool_spans),
        "nested_llm_calls": nested_calls,
        "tp_node_events": sum(1 for s in spans if s["name"].startswith(TP_NODE_PREFIX)),
    }


def aggregate(traces: Iterable[dict], min_version: int = 0) -> dict[str, dict]:
    """Groups coaching turns by `service.version` (numeric versions below `min_version` are dropped)."""
    turns_by_version: dict[str, list[dict]] = {}
    for trace in traces:
        m = turn_metrics(trace)
        if m is None or (m["version"].isdigit() and int(m["version"]) < min_version):
            continue
        turns_by_version.setdefault(m["version"], []).append(m)

    report: dict[str, dict] = {}
    for version in sorted(turns_by_version, key=_version_key):
        turns = turns_by_version[version]
        col = lambda k: [t[k] for t in turns]  # noqa: E731
        stats = {k: {"p50": _q(col(k), 0.5), "p90": _q(col(k), 0.9)}
                 for k in ("coach_calls", "input", "output", "thinking", "cached", "latency_s", "model_s", "tool_s")}
        total_in = sum(col("input"))
        report[version] = {
            "turns": len(turns),
            **stats,
            "cache_ratio": sum(col("cached")) / total_in if total_in else 0.0,
            "nested_llm_calls": sum(col("nested_llm_calls")),
            "tp_node_events": sum(col("tp_node_events")),
        }
    return report


def format_report(report: dict[str, dict]) -> str:
    head = (f"{'version':>8} {'turns':>5} {'calls p50/90':>12} {'input p50/90':>15} {'output p50/90':>13} "
            f"{'think p50/90':>13} {'cached p50/90':>15} {'cache%':>6} {'lat s p50/90':>13} {'model s':>7} "
            f"{'tool s':>6} {'nestLLM':>7} {'tpNodes':>7}")
    lines = [head, "-" * len(head)]
    for v, r in report.items():
        pp = lambda k, f="{:.0f}": f"{f.format(r[k]['p50'])}/{f.format(r[k]['p90'])}"  # noqa: E731
        lines.append(
            f"{v:>8} {r['turns']:>5} {pp('coach_calls'):>12} {pp('input'):>15} {pp('output'):>13} {pp('thinking'):>13} "
            f"{pp('cached'):>15} {r['cache_ratio']:>6.1%} {pp('latency_s', '{:.1f}'):>13} "
            f"{r['model_s']['p50']:>7.1f} {r['tool_s']['p50']:>6.1f} {r['nested_llm_calls']:>7} {r['tp_node_events']:>7}"
        )
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help="GCP project with the agent's Cloud Trace data")
    ap.add_argument("--since-days", type=int, default=14)
    ap.add_argument("--min-version", type=int, default=0, help="drop numeric service.version below this")
    ap.add_argument("--input", help="read traces from a JSONL file instead of Cloud Trace")
    ap.add_argument("--save", help="also write fetched traces to this JSONL file")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)
    if not args.input and not args.project:
        ap.error("--project or --input is required")

    if args.input:
        with open(args.input, encoding="utf-8") as f:
            traces: list[dict] = [json.loads(line) for line in f if line.strip()]
    else:
        traces = list(fetch_traces(args.project, args.since_days))
        if args.save:
            with open(args.save, "w", encoding="utf-8") as f:
                f.writelines(json.dumps(t) + "\n" for t in traces)
    report = aggregate(traces, args.min_version)
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
