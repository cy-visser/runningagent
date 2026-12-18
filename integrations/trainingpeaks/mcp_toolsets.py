"""Per-cookie `tp-mcp` subprocess pool.

Each runner's cookie gets its own `tp-mcp` subprocess (the tp_mcp client keeps class-level token/athlete
caches, so runners never share a process). Callers borrow a tool with `async with tp_tool(name, cookie)`;
an entry in use is never evicted, idle entries are evicted LRU above TP_MCP_MAX_TOOLSETS or after
TP_MCP_IDLE_TTL_S, and evicted toolsets are closed in a background task. Tools are looked up from the live
entry on every call, so no stale McpTool can outlive its toolset and respawn an untracked subprocess.
"""

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import hashlib
import logging
import os
import shutil
import time
from typing import Any, AsyncIterator

from google.adk.tools import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from mcp import StdioServerParameters

from ..package_paths import PACKAGE_DIR

logger = logging.getLogger(__name__)

tp_mcp_path = shutil.which("tp-mcp") or os.path.join(
    PACKAGE_DIR, "trainingpeaks-mcp", ".venv", "bin", "tp-mcp"
)

TP_MCP_CONNECT_TIMEOUT_S = float(os.environ.get("TP_MCP_CONNECT_TIMEOUT_S", "30"))
TP_MCP_MAX_TOOLSETS = max(1, int(os.environ.get("TP_MCP_MAX_TOOLSETS", "8")))
TP_MCP_IDLE_TTL_S = float(os.environ.get("TP_MCP_IDLE_TTL_S", "900"))


@dataclass
class _ToolsetEntry:
    toolset: Any
    tools_by_name: dict[str, Any] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    in_use: int = 0
    last_used: float = 0.0


_toolsets_by_key: OrderedDict[str, _ToolsetEntry] = OrderedDict()
_close_tasks: set[asyncio.Task] = set()


def _now() -> float:
    return time.monotonic()


def _cookie_key(cookie: str) -> str:
    """Non-reversible cache key so a rotated cookie starts a fresh tp-mcp subprocess."""
    return hashlib.sha256(cookie.encode("utf-8")).hexdigest()[:16]


def _build_toolset(cookie: str) -> Any:
    """Builds an isolated tp-mcp subprocess scoped to a single runner's cookie."""
    return McpToolset(
        connection_params=StdioConnectionParams(
            server_params=StdioServerParameters(
                command=tp_mcp_path,
                args=["serve"],
                env={"TP_AUTH_COOKIE": cookie},
            ),
            timeout=TP_MCP_CONNECT_TIMEOUT_S,
        )
    )


async def _close_entry(entry: _ToolsetEntry) -> None:
    close_fn = getattr(entry.toolset, "close", None)
    if callable(close_fn):
        try:
            res = close_fn()
            if asyncio.iscoroutine(res):
                await res
        except Exception as exc:
            logger.debug("Ignoring error closing evicted tp-mcp toolset: %s", exc)


def _discard(key: str, entry: _ToolsetEntry) -> None:
    """Drops the entry (and its tools) from the pool and closes its subprocess in the background."""
    if _toolsets_by_key.get(key) is entry:
        del _toolsets_by_key[key]
    entry.tools_by_name.clear()
    task = asyncio.get_running_loop().create_task(_close_entry(entry))
    _close_tasks.add(task)
    task.add_done_callback(_close_tasks.discard)


def _evict_idle() -> None:
    now = _now()
    for key, entry in list(_toolsets_by_key.items()):
        if entry.in_use == 0 and now - entry.last_used > TP_MCP_IDLE_TTL_S:
            _discard(key, entry)
    idle_lru = [(k, e) for k, e in _toolsets_by_key.items() if e.in_use == 0]
    for key, entry in idle_lru[: max(0, len(_toolsets_by_key) - TP_MCP_MAX_TOOLSETS)]:
        _discard(key, entry)


async def _load_tools(entry: _ToolsetEntry) -> None:
    tools = await entry.toolset.get_tools()
    entry.tools_by_name.clear()
    entry.tools_by_name.update({t.name: t for t in tools})


@asynccontextmanager
async def _borrow_entry(cookie: str) -> AsyncIterator[_ToolsetEntry]:
    clean_cookie = (cookie or "").strip()
    if not clean_cookie:
        raise ValueError("A TrainingPeaks auth cookie is required to resolve MCP tools.")

    key = _cookie_key(clean_cookie)
    entry = _toolsets_by_key.get(key)
    if entry is None:
        entry = _ToolsetEntry(toolset=_build_toolset(clean_cookie))
        _toolsets_by_key[key] = entry
    _toolsets_by_key.move_to_end(key)
    entry.in_use += 1
    entry.last_used = _now()
    try:
        _evict_idle()
        async with entry.lock:
            if not entry.tools_by_name:
                try:
                    await _load_tools(entry)
                except Exception:
                    _discard(key, entry)
                    raise
        yield entry
    finally:
        entry.in_use -= 1
        entry.last_used = _now()
        _evict_idle()


async def warm_tp_toolset(cookie: str) -> None:
    """Pre-starts and initializes the runner's tp-mcp subprocess if not already warm."""
    async with _borrow_entry(cookie):
        pass


@asynccontextmanager
async def tp_tool(name: str, cookie: str) -> AsyncIterator[Any]:
    """Borrows the named TrainingPeaks MCP tool from that cookie's own tp-mcp subprocess.

    Use the tool only inside the `async with` block: the subprocess is never evicted while borrowed.
    """
    async with _borrow_entry(cookie) as entry:
        if name not in entry.tools_by_name:
            async with entry.lock:
                if name not in entry.tools_by_name:
                    await _load_tools(entry)
        try:
            tool = entry.tools_by_name[name]
        except KeyError:
            raise ValueError(f"Tool '{name}' not found in TrainingPeaks MCP toolset.") from None
        yield tool
