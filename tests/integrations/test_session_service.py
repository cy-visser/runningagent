"""Session service: 4 h context window, no silent auto-create, and a once-per-turn Firestore TTL refresh."""

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions, EventCompaction
from google.adk.integrations.firestore.firestore_session_service import FirestoreSessionService
from google.adk.sessions.base_session_service import GetSessionConfig
from google.adk.sessions.session import Session
from google.genai import types

from running_coach.integrations import session_service as ss
from running_coach.integrations.config import firestore_database


class _Ref:
    def __init__(self, client: "_FakeClient", path: str) -> None:
        self.client, self.path = client, path

    def collection(self, name: str) -> "_Ref":
        return _Ref(self.client, f"{self.path}/{name}")

    def document(self, name: str) -> "_Ref":
        return _Ref(self.client, f"{self.path}/{name}")

    async def update(self, data: dict) -> None:
        self.client.writes.append([(self.path, data)])


class _Batch:
    def __init__(self, client: "_FakeClient") -> None:
        self.client, self.ops = client, []

    def update(self, ref: _Ref, data: dict) -> None:
        self.ops.append((ref.path, data))

    async def commit(self) -> None:
        self.client.writes.append(list(self.ops))


class _FakeClient:
    def __init__(self) -> None:
        self._database = firestore_database()
        self.writes: list[list[tuple[str, dict]]] = []

    def collection(self, name: str) -> _Ref:
        return _Ref(self, name)

    def batch(self) -> _Batch:
        return _Batch(self)


def _service() -> tuple[ss.CoachFirestoreSessionService, _FakeClient]:
    client = _FakeClient()
    return ss.CoachFirestoreSessionService(client=client, root_collection="root"), client


def _session(events: list[Event] | None = None) -> Session:
    return Session(id="s1", app_name="running_coach", user_id="web_u", state={}, events=events or [])


def _event(eid: str, invocation_id: str = "inv1", **kw: Any) -> Event:
    return Event(id=eid, invocation_id=invocation_id, author="coach",
                 content=types.Content(role="model", parts=[types.Part(text="hi")]), **kw)


def _assert_expire_at(data: dict) -> None:
    expire_at = data[ss.EXPIRE_AT_FIELD]
    assert abs((expire_at - (datetime.now(timezone.utc) + timedelta(days=7))).total_seconds()) < 60


SESSION_DOC = "root/running_coach/users/web_u/sessions/s1"


def test_get_session_defaults_to_4h_window_and_does_not_auto_create(monkeypatch):
    seen: list[Any] = []

    async def fake_get(self, **kwargs):
        seen.append(kwargs.get("config"))
        return None

    monkeypatch.setattr(FirestoreSessionService, "get_session", fake_get)
    svc, client = _service()

    assert asyncio.run(svc.get_session(app_name="running_coach", user_id="web_u", session_id="s1")) is None
    assert abs(seen[0].after_timestamp - (time.time() - 4 * 3600)) < 60
    explicit = GetSessionConfig(num_recent_events=0)
    asyncio.run(svc.get_session(app_name="running_coach", user_id="web_u", session_id="s1", config=explicit))
    assert seen[1] is explicit
    assert client.writes == []  # nothing created


def test_create_session_stamps_expiry_and_keeps_dunder_state_verbatim(monkeypatch):
    async def fake_create(self, *, app_name, user_id, state=None, session_id=None):
        return Session(id=session_id or "s1", app_name=app_name, user_id=user_id, state=dict(state or {}))

    monkeypatch.setattr(FirestoreSessionService, "create_session", fake_create)
    svc, client = _service()
    session = asyncio.run(svc.create_session(app_name="running_coach", user_id="web_u", state={"__x": 1}, session_id="s1"))

    assert session.state == {"__x": 1}
    assert [[p for p, _ in w] for w in client.writes] == [[SESSION_DOC]]
    _assert_expire_at(client.writes[0][0][1])


def test_append_event_writes_no_ttl_per_event_except_post_run_compaction(monkeypatch):
    async def fake_append(self, session, event):
        return event

    monkeypatch.setattr(FirestoreSessionService, "append_event", fake_append)
    svc, client = _service()
    session = _session()

    asyncio.run(svc.append_event(session, _event("e1")))
    assert client.writes == []

    compaction = _event("c1", actions=EventActions(compaction=EventCompaction(
        start_timestamp=0.0, end_timestamp=1.0, compacted_content=types.Content(role="model", parts=[]))))
    asyncio.run(svc.append_event(session, compaction))
    assert [[p for p, _ in w] for w in client.writes] == [[SESSION_DOC, f"{SESSION_DOC}/events/c1"]]


def test_ttl_plugin_refreshes_session_and_turn_events_once_per_turn():
    svc, client = _service()
    session = _session([_event("old", invocation_id="inv0"), _event("e1"), _event("e2")])
    ctx = SimpleNamespace(session_service=svc, session=session, invocation_id="inv1")
    plugin = ss.SessionTtlPlugin()

    asyncio.run(plugin.after_run_callback(invocation_context=ctx))
    assert len(client.writes) == 1
    assert [p for p, _ in client.writes[0]] == [SESSION_DOC, f"{SESSION_DOC}/events/e1", f"{SESSION_DOC}/events/e2"]
    for _, data in client.writes[0]:
        _assert_expire_at(data)

    asyncio.run(plugin.on_run_error_callback(invocation_context=ctx, error=RuntimeError("x")))
    assert len(client.writes) == 2  # a failed turn's persisted events still get a TTL


def test_ttl_plugin_is_a_noop_for_other_session_services():
    ctx = SimpleNamespace(session_service=object(), session=_session([_event("e1")]), invocation_id="inv1")
    asyncio.run(ss.SessionTtlPlugin().after_run_callback(invocation_context=ctx))


def test_ttl_refresh_chunks_large_turns_under_the_batch_limit():
    svc, client = _service()
    asyncio.run(svc.refresh_expiry(_session(), [f"e{i}" for i in range(700)]))
    assert [len(w) for w in client.writes] == [500, 201]


def test_no_service_factory_monkeypatch():
    import google.adk.cli.utils.service_factory as service_factory

    assert service_factory.create_session_service_from_options.__module__ == service_factory.__name__
    assert not hasattr(ss, "sanitize_state")
