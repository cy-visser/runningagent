"""TrainingPeaks MCP tool invocation and range-chunked calendar/metrics fetch helpers."""

import asyncio
from collections import OrderedDict
from datetime import date, timedelta
import logging
import time
from typing import Any, Optional

from google.adk.tools import ToolContext
from opentelemetry import trace

from .credentials import get_runner_tp_cookie, resolve_tp_cookie
from .mcp_toolsets import tp_tool, warm_tp_toolset
from ...shared.dates import ISO_DATE_FMT, parse_date
from ...shared.health_metrics import extract_health_metrics_dated
from ...shared.tp_payloads import coerce_mcp_payload

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer(__name__)

TP_MAX_RANGE_DAYS = 89  # TP list endpoints reject ranges > 90 days
SESSION_TP_CACHE_TTL_S = 900.0  # 15 minutes per active coaching session
# Bounded by count, not bytes: an entry holds one session's TP lists (typically <1 MB), so 64 caps memory at
# tens of MB per replica; entries also expire after SESSION_TP_CACHE_TTL_S of inactivity.
MAX_SESSION_TP_CACHES = 64
_SESSION_TP_CACHE: "OrderedDict[tuple[str, str], dict[str, Any]]" = OrderedDict()


class TPFetchError(RuntimeError):
    """A TrainingPeaks list call answered with an error envelope instead of data."""


async def warm_runner_tp(runner_id: Optional[str]) -> None:
    """Best-effort background pre-warm of KMS cookie decryption and the runner's tp-mcp subprocess."""
    if not runner_id:
        return
    try:
        cookie = await get_runner_tp_cookie(runner_id)
        if cookie:
            await warm_tp_toolset(cookie)
    except Exception as exc:
        logger.warning("Background tp-mcp warm-up failed: %s: %s", type(exc).__name__, exc)


async def run_tp_tool(tool_context: ToolContext, tool_name: str, /, **node_input: Any) -> Any:
    """Resolves a TrainingPeaks MCP tool by name for the active runner and invokes it directly.

    Not via `tool_context.run_node`: an ADK tool node persists its full output (the raw TP payload)
    as a session event, i.e. one blocking Firestore write per MCP call. The span carries no payload.
    """
    cookie = await resolve_tp_cookie(tool_context.state)
    with _tracer.start_as_current_span(f"tp_mcp {tool_name}", attributes={"tp_mcp.tool": tool_name}):
        async with tp_tool(tool_name, cookie) as tool:
            return await tool.run_async(args=dict(node_input), tool_context=tool_context)


def clear_session_tp_cache() -> None:
    """Clears all in-memory session-scoped TrainingPeaks read caches."""
    _SESSION_TP_CACHE.clear()


def _session_cache_key(tool_context: Any) -> Optional[tuple[str, str]]:
    session = getattr(tool_context, "session", None)
    session_id = getattr(session, "id", None) if session is not None else None
    if not session_id or not isinstance(session_id, str):
        return None
    state = getattr(tool_context, "state", None) or {}
    profile = state.get("user_profile") if hasattr(state, "get") else None
    email = (profile.get("email") if isinstance(profile, dict) else None) or getattr(session, "user_id", None) or ""
    return (session_id, str(email).lower())


def _get_session_cache(tool_context: Any) -> Optional[dict[str, Any]]:
    cache_key = _session_cache_key(tool_context)
    if cache_key is None:
        return None
    now_ts = time.monotonic()
    entry = _SESSION_TP_CACHE.get(cache_key)
    if entry is not None and (now_ts - entry["ts"]) <= SESSION_TP_CACHE_TTL_S:
        entry["ts"] = now_ts
        _SESSION_TP_CACHE.move_to_end(cache_key)
        return entry
    entry = {"ts": now_ts, "lists": {}, "has_settings": False, "settings": None, "details": {}}
    _SESSION_TP_CACHE[cache_key] = entry
    _SESSION_TP_CACHE.move_to_end(cache_key)
    while len(_SESSION_TP_CACHE) > MAX_SESSION_TP_CACHES:
        _SESSION_TP_CACHE.popitem(last=False)
    return entry


def invalidate_session_tp_cache(tool_context: Any, *, include_settings: bool = False) -> None:
    """Invalidates cached calendar lists & workout details for `tool_context`'s session after a TP write or refresh."""
    cache_key = _session_cache_key(tool_context)
    if cache_key is None:
        return
    entry = _SESSION_TP_CACHE.get(cache_key)
    if entry is None:
        return
    entry["lists"].clear()
    entry["details"].clear()
    if include_settings:
        entry["has_settings"] = False
        entry["settings"] = None


def _merge_intervals(intervals: list[tuple[date, date]], new_iv: tuple[date, date]) -> list[tuple[date, date]]:
    merged: list[tuple[date, date]] = []
    for s, e in sorted([*intervals, new_iv]):
        if merged and s <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _missing_intervals(s: date, e: date, covered: list[tuple[date, date]]) -> list[tuple[date, date]]:
    cur = s
    missing: list[tuple[date, date]] = []
    for cs, ce in covered:
        if ce < cur:
            continue
        if cs > e:
            break
        if cs > cur:
            missing.append((cur, cs - timedelta(days=1)))
        cur = ce + timedelta(days=1)
        if cur > e:
            break
    if cur <= e:
        missing.append((cur, e))
    return missing


def _item_date(item: dict) -> Optional[date]:
    return parse_date(
        item.get("date") or item.get("start_time") or item.get("eventDate")
        or item.get("noteDate") or item.get("timeStamp")
    )


def _item_store_key(item: dict, key: str, fallback_idx: int) -> str:
    item_id = item.get("id")
    if item_id is not None:
        return str(item_id)
    if key == "daily_data" and item.get("date"):
        return str(item["date"])
    if key == "metrics" and item.get("timeStamp"):
        types = ",".join(str(d.get("type")) for d in (item.get("details") or []) if isinstance(d, dict))
        return f"{item['timeStamp']}:{types}"
    return f"_{fallback_idx}_{item.get('date')}_{item.get('title')}"


async def _fetch_list_chunk(tool_context: ToolContext, tool_name: str, key: str, start: str, end: str) -> list[dict]:
    raw = await run_tp_tool(tool_context, tool_name, start_date=start, end_date=end)
    payload = coerce_mcp_payload(raw) if raw else {}
    items = payload.get(key)
    if isinstance(items, list):
        return items
    if payload.get("isError") or payload.get("error_code") or payload.get("message"):
        raise TPFetchError(f"{tool_name} {start}..{end}: {payload.get('message') or 'error response'}")
    return []  # an empty calendar


async def fetch_list(
    tool_context: ToolContext,
    tool_name: str,
    key: str,
    start: Any,
    end: Any,
    *,
    bypass_cache: bool = False,
    chunk: bool = True,
) -> list[dict]:
    """Fetches a dated TP list payload over any range, subtracting subranges already cached in
    the active session so no day is fetched twice before a write/refresh."""
    s, e = parse_date(start), parse_date(end)
    if s is None or e is None:
        raise TPFetchError(f"{tool_name}: invalid date range {start!r}..{end!r}")
    if e < s:
        s, e = e, s

    session_cache = None if bypass_cache else _get_session_cache(tool_context)
    bucket = (
        session_cache["lists"].setdefault(tool_name, {"intervals": [], "items": {}})
        if session_cache is not None
        else None
    )
    subranges = _missing_intervals(s, e, bucket["intervals"]) if bucket is not None else [(s, e)]
    chunks = (
        [c for ms, me in subranges for c in date_chunks(ms, me)]
        if chunk
        else [(ms.strftime(ISO_DATE_FMT), me.strftime(ISO_DATE_FMT)) for ms, me in subranges]
    )
    parts = await asyncio.gather(*(_fetch_list_chunk(tool_context, tool_name, key, cs, ce) for cs, ce in chunks)) if chunks else []

    if bucket is None:
        merged: dict[str, dict] = {}
        for item in (i for part in parts for i in part):
            if isinstance(item, dict):
                merged.setdefault(_item_store_key(item, key, len(merged)), item)
        return list(merged.values())

    store: dict[str, dict] = bucket["items"]
    for item in (i for part in parts for i in part):
        if isinstance(item, dict):
            store[_item_store_key(item, key, len(store))] = item
    bucket["intervals"] = _merge_intervals(bucket["intervals"], (s, e))
    return [dict(item) for item in store.values() if (d := _item_date(item)) is not None and s <= d <= e]


async def fetch_workouts(
    tool_context: ToolContext, start: Any, end: Any, *, bypass_cache: bool = False
) -> list[dict]:
    return await fetch_list(tool_context, "tp_get_workouts", "workouts", start, end, bypass_cache=bypass_cache)


async def fetch_notes(
    tool_context: ToolContext, start: Any, end: Any, *, bypass_cache: bool = False
) -> list[dict]:
    return await fetch_list(tool_context, "tp_list_notes", "notes", start, end, bypass_cache=bypass_cache)


async def fetch_events(
    tool_context: ToolContext, start: Any, end: Any, *, bypass_cache: bool = False
) -> list[dict]:
    return await fetch_list(tool_context, "tp_get_events", "events", start, end, bypass_cache=bypass_cache)


async def fetch_athlete_settings(tool_context: ToolContext, *, bypass_cache: bool = False) -> Any:
    """Fetches `tp_get_athlete_settings` once per session (cached across schedule checks and staging)."""
    session_cache = None if bypass_cache else _get_session_cache(tool_context)
    if session_cache is not None and session_cache.get("has_settings"):
        return session_cache["settings"]
    raw = await run_tp_tool(tool_context, "tp_get_athlete_settings")
    payload = coerce_mcp_payload(raw) if raw else {}
    if session_cache is not None and isinstance(payload, dict) and not payload.get("isError"):
        session_cache["has_settings"] = True
        session_cache["settings"] = raw
    return raw


async def fetch_workout_detail(
    tool_context: ToolContext, workout_id: str, *, bypass_cache: bool = False
) -> Any:
    """Fetches `tp_get_workout` once per `workout_id` per session (invalidated on TP writes)."""
    wid = str(workout_id)
    session_cache = None if bypass_cache else _get_session_cache(tool_context)
    if session_cache is not None and wid in session_cache["details"]:
        return session_cache["details"][wid]
    raw = await run_tp_tool(tool_context, "tp_get_workout", workout_id=wid)
    payload = coerce_mcp_payload(raw) if raw else {}
    if session_cache is not None and isinstance(payload, dict) and not payload.get("isError"):
        session_cache["details"][wid] = raw
    return raw


def date_chunks(start: Any, end: Any) -> list[tuple[str, str]]:
    chunks, cur = [], start
    while cur <= end:
        chunk_end = min(end, cur + timedelta(days=TP_MAX_RANGE_DAYS))
        chunks.append((cur.strftime(ISO_DATE_FMT), chunk_end.strftime(ISO_DATE_FMT)))
        cur = chunk_end + timedelta(days=1)
    return chunks


async def fetch_fitness(
    tool_context: ToolContext, start: Any, end: Any, *, bypass_cache: bool = False
) -> dict:
    """Fetches `tp_get_fitness` daily PMC rows via the session interval cache."""
    rows = await fetch_list(tool_context, "tp_get_fitness", "daily_data", start, end, bypass_cache=bypass_cache, chunk=False)
    return {"daily_data": sorted(rows, key=lambda r: str(r.get("date") or ""))}


async def fetch_metrics(
    tool_context: ToolContext, start: Any, end: Any, *, bypass_cache: bool = False
) -> dict:
    """Fetches `tp_get_metrics` entries (chunked at 89 days) via the session interval cache."""
    rows = await fetch_list(tool_context, "tp_get_metrics", "metrics", start, end, bypass_cache=bypass_cache)
    return {"metrics": sorted(rows, key=lambda r: str(r.get("timeStamp") or ""))}


async def fetch_metrics_range(tool_context: ToolContext, start: Any, end: Any) -> dict:
    return extract_health_metrics_dated(await fetch_metrics(tool_context, start, end))
