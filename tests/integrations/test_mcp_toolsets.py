"""tp-mcp subprocess pool: borrowed entries are never evicted, idle ones are LRU/TTL-evicted and closed."""

import asyncio
from typing import Any

import pytest

from running_coach.integrations.trainingpeaks import mcp_toolsets as pool


class _FakeTool:
    def __init__(self, name: str, toolset: "_FakeToolset") -> None:
        self.name, self.toolset = name, toolset


class _FakeToolset:
    instances: list["_FakeToolset"] = []

    def __init__(self, cookie: str, fail: bool = False) -> None:
        self.cookie, self.fail, self.closed, self.get_tools_calls = cookie, fail, False, 0
        _FakeToolset.instances.append(self)

    async def get_tools(self) -> list[_FakeTool]:
        self.get_tools_calls += 1
        if self.fail:
            raise ConnectionError("spawn failed")
        return [_FakeTool("tp_get_workouts", self), _FakeTool("tp_get_workout", self)]

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_pool(monkeypatch):
    clock = {"t": 1000.0}
    _FakeToolset.instances = []
    monkeypatch.setattr(pool, "_toolsets_by_key", pool.OrderedDict())
    monkeypatch.setattr(pool, "_build_toolset", lambda cookie: _FakeToolset(cookie, fail=cookie.startswith("bad")))
    monkeypatch.setattr(pool, "_now", lambda: clock["t"])
    monkeypatch.setattr(pool, "TP_MCP_MAX_TOOLSETS", 2)
    monkeypatch.setattr(pool, "TP_MCP_IDLE_TTL_S", 900.0)
    return clock


def _by_cookie(cookie: str) -> _FakeToolset:
    return next(t for t in _FakeToolset.instances if t.cookie == cookie)


async def _settle() -> None:
    await asyncio.sleep(0)
    await asyncio.gather(*list(pool._close_tasks))


def test_borrowed_entry_is_never_evicted_and_idle_lru_is_closed_in_background(fake_pool):
    async def scenario() -> None:
        async with pool.tp_tool("tp_get_workouts", "a") as tool_a:
            await pool.warm_tp_toolset("b")
            await pool.warm_tp_toolset("c")  # over capacity: "b" is the oldest idle entry, "a" is borrowed
            await _settle()
            assert tool_a.toolset is _by_cookie("a") and not _by_cookie("a").closed
            assert _by_cookie("b").closed and not _by_cookie("c").closed
            await pool.warm_tp_toolset("d")  # still over: evicts idle "c", never borrowed "a"
            await _settle()
            assert _by_cookie("c").closed and not _by_cookie("a").closed
        await _settle()
        assert len(pool._toolsets_by_key) == 2 and not _by_cookie("a").closed
        await pool.warm_tp_toolset("e")  # "a" is now an idle LRU entry and can go
        await _settle()
        assert _by_cookie("a").closed and set(pool._toolsets_by_key) == {pool._cookie_key("d"), pool._cookie_key("e")}

    asyncio.run(scenario())


def test_idle_entries_are_reaped_after_ttl(fake_pool):
    async def scenario() -> None:
        await pool.warm_tp_toolset("a")
        fake_pool["t"] += 901
        await pool.warm_tp_toolset("b")
        await _settle()
        assert _by_cookie("a").closed and not _by_cookie("b").closed
        assert len(pool._toolsets_by_key) == 1

    asyncio.run(scenario())


def test_tools_are_fetched_from_the_live_entry_so_evicted_tools_are_not_reused(fake_pool):
    async def scenario() -> None:
        async with pool.tp_tool("tp_get_workouts", "a") as first:
            pass
        fake_pool["t"] += 901
        await pool.warm_tp_toolset("b")  # reaps "a"
        await _settle()
        async with pool.tp_tool("tp_get_workouts", "a") as second:
            assert second is not first and second.toolset is not first.toolset
            assert not second.toolset.closed

    asyncio.run(scenario())
    assert [t.cookie for t in _FakeToolset.instances] == ["a", "b", "a"]


def test_failed_spawn_is_dropped_and_closed(fake_pool):
    async def scenario() -> None:
        with pytest.raises(ConnectionError):
            async with pool.tp_tool("tp_get_workouts", "bad-cookie"):
                pass
        await _settle()
        assert _by_cookie("bad-cookie").closed
        assert not pool._toolsets_by_key

    asyncio.run(scenario())


def test_unknown_tool_raises_and_releases(fake_pool):
    async def scenario() -> None:
        with pytest.raises(ValueError, match="not found"):
            async with pool.tp_tool("tp_nope", "a"):
                pass
        assert all(e.in_use == 0 for e in pool._toolsets_by_key.values())

    asyncio.run(scenario())


def test_concurrent_borrows_share_one_subprocess(fake_pool):
    async def call() -> Any:
        async with pool.tp_tool("tp_get_workouts", "a") as tool:
            await asyncio.sleep(0)
            return tool.toolset

    async def scenario() -> list[Any]:
        return await asyncio.gather(*(call() for _ in range(5)))

    toolsets = asyncio.run(scenario())
    assert len({id(t) for t in toolsets}) == 1 and toolsets[0].get_tools_calls == 1
