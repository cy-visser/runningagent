"""`firestore://` session service: ADK's FirestoreSessionService plus a 4 h context window and a 7-day TTL.

Registered with ADK's service registry on import (see agents_dir_services.py for why the container imports it
before server start). Unknown session ids are not created here: the server runs with `--auto_create_session`.
"""

import os
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from urllib.parse import urlparse

from dotenv import load_dotenv

from .package_paths import DOTENV_PATH

if os.path.exists(DOTENV_PATH):
    load_dotenv(DOTENV_PATH)

from google.adk.cli.service_registry import get_service_registry
from google.adk.events.event import Event
from google.adk.integrations.firestore.firestore_session_service import FirestoreSessionService
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.sessions.base_session_service import GetSessionConfig
from google.adk.sessions.session import Session
from google.cloud import firestore

from .config import firestore_database, gcp_project_id
from .firestore import make_async_client

logger = logging.getLogger("google_adk.running_coach.services")

# The model only sees events from the last CONTEXT_WINDOW (an idle session starts clean);
# Firestore TTL (`expire_at`) deletes session docs and events after STORAGE_TTL of inactivity.
CONTEXT_WINDOW = timedelta(hours=4)
STORAGE_TTL = timedelta(days=7)
EXPIRE_AT_FIELD = "expire_at"
_MAX_BATCH_WRITES = 500  # Firestore batch limit


def _root_collection_from_uri(uri: Optional[str]) -> Optional[str]:
    """`firestore://<name>` -> '<name>' (used as the root collection), or None."""
    return urlparse(uri).netloc or None if uri else None


class CoachFirestoreSessionService(FirestoreSessionService):
    def __init__(self, *args, client: Optional[firestore.AsyncClient] = None, root_collection: Optional[str] = None, **kwargs):
        root_collection = root_collection or _root_collection_from_uri(kwargs.pop("uri", None))
        # Without a configured project, firestore://<name> is used as the project ID.
        project = gcp_project_id() or root_collection
        database = firestore_database()

        if (client is None
            or not hasattr(client, "_database")
            or client._database != database):
            logger.info("Initializing Firestore AsyncClient for database '%s' (project: '%s')", database, project)
            client = make_async_client(project)
        super().__init__(client=client, root_collection=root_collection)

    async def create_session(self, **kwargs: Any) -> Session:
        session = await super().create_session(**kwargs)
        await self.refresh_expiry(session, ())  # a session that never gets a turn still expires
        return session

    async def get_session(self, *args, **kwargs) -> Optional[Session]:
        if not kwargs.get("config"):
            kwargs["config"] = GetSessionConfig(after_timestamp=time.time() - CONTEXT_WINDOW.total_seconds())
        return await super().get_session(*args, **kwargs)

    async def append_event(self, session: Session, event: Event) -> Event:
        event = await super().append_event(session, event)
        if not event.partial and event.actions and event.actions.compaction:
            # Compaction is appended after `after_run_callback`, so SessionTtlPlugin never sees it.
            await self.refresh_expiry(session, (event.id,))
        return event

    async def refresh_expiry(self, session: Session, event_ids: Iterable[str]) -> None:
        """Pushes the session doc's TTL forward and stamps `event_ids` (TTL never cascades to events)."""
        expire_at = datetime.now(timezone.utc) + STORAGE_TTL
        try:
            session_ref = self._get_sessions_ref(session.app_name, session.user_id).document(session.id)
            refs = [session_ref, *(session_ref.collection(self.events_collection).document(eid) for eid in event_ids)]
            for start in range(0, len(refs), _MAX_BATCH_WRITES):
                batch = self.client.batch()
                for ref in refs[start:start + _MAX_BATCH_WRITES]:
                    batch.update(ref, {EXPIRE_AT_FIELD: expire_at})
                await batch.commit()
        except Exception as e:
            logger.warning("Failed to refresh expire_at for session '%s': %s", session.id, e)


class SessionTtlPlugin(BasePlugin):
    """Refreshes the Firestore TTL once per turn: the session doc plus the events this turn persisted."""

    def __init__(self) -> None:
        super().__init__(name="session_ttl")

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        await _refresh_turn_expiry(invocation_context)

    async def on_run_error_callback(self, *, invocation_context: Any, error: Exception) -> None:
        await _refresh_turn_expiry(invocation_context)


async def _refresh_turn_expiry(invocation_context: Any) -> None:
    service = getattr(invocation_context, "session_service", None)
    if not isinstance(service, CoachFirestoreSessionService):
        return
    session = invocation_context.session
    event_ids = [
        e.id for e in session.events
        if e.invocation_id == invocation_context.invocation_id and not e.partial
    ]
    await service.refresh_expiry(session, event_ids)


def firestore_session_factory(uri: str, **kwargs):
    return CoachFirestoreSessionService(root_collection=_root_collection_from_uri(uri))


get_service_registry().register_session_service("firestore", firestore_session_factory)
