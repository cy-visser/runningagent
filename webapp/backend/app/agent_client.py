"""HTTP passthrough client for the Running Coach ADK app on Vertex AI Agent Runtime (or local ADK server)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, AsyncIterator, Optional
from urllib.parse import quote

import google.auth
from google.auth.transport import requests as google_requests
import httpx

from running_coach.shared.session_state import AUTH_EMAIL_STATE_KEY

from .quick_actions import QUICK_ACTION_PART_PREFIX, QUICK_ACTION_STATE_KEY
from .settings import Settings

logger = logging.getLogger(__name__)

_RESOURCE_RE = re.compile(
    r"^projects/(?P<project>[^/]+)/locations/(?P<location>[^/]+)/reasoningEngines/(?P<engine>[^/]+)$"
)


def resolve_agent_api_base(settings: Settings) -> tuple[str, bool]:
    """Returns `(base_url, requires_gcp_bearer_token)`."""
    if settings.agent_base_url:
        return settings.agent_base_url.rstrip("/"), False
    if not settings.agent_runtime_resource:
        raise RuntimeError(
            "Neither AGENT_BASE_URL nor AGENT_RUNTIME_RESOURCE is configured."
        )
    match = _RESOURCE_RE.match(settings.agent_runtime_resource.strip())
    if not match:
        raise RuntimeError(
            f"Invalid AGENT_RUNTIME_RESOURCE={settings.agent_runtime_resource!r}; "
            "expected projects/{project}/locations/{location}/reasoningEngines/{id}."
        )
    loc = match.group("location")
    resource = settings.agent_runtime_resource.strip()
    return f"https://{loc}-aiplatform.googleapis.com/reasoningEngines/v1/{resource}/api", True


class AgentRuntimeClient:
    """Calls ADK session and `/run_sse` endpoints with `user_id = web_<email>`."""

    def __init__(self, settings: Settings, http_client: Optional[httpx.AsyncClient] = None) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=880.0, write=30.0, pool=15.0)
        )
        self._owns_http = http_client is None
        self._creds: Any = None
        self._creds_lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    def _refresh_token_sync(self) -> str:
        if self._creds is None:
            self._creds, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
        if not self._creds.valid or self._creds.expired or not self._creds.token:
            self._creds.refresh(google_requests.Request())
        return str(self._creds.token)

    async def _headers(self, requires_token: bool) -> dict[str, str]:
        if not requires_token:
            return {}
        async with self._creds_lock:
            token = await asyncio.to_thread(self._refresh_token_sync)
        return {"Authorization": f"Bearer {token}"}

    def _sessions_url(self, base: str, adk_user_id: str, session_id: Optional[str] = None) -> str:
        app = quote(self._settings.agent_app_name, safe="")
        uid = quote(adk_user_id, safe="")
        url = f"{base}/apps/{app}/users/{uid}/sessions"
        if session_id:
            url = f"{url}/{quote(session_id, safe='')}"
        return url

    async def create_session(self, adk_user_id: str, auth_email: str) -> dict[str, Any]:
        base, need_token = resolve_agent_api_base(self._settings)
        headers = {**(await self._headers(need_token)), "Content-Type": "application/json"}
        resp = await self._http.post(
            self._sessions_url(base, adk_user_id),
            headers=headers,
            json={"state": {AUTH_EMAIL_STATE_KEY: auth_email}},
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def stream_run_sse(
        self,
        adk_user_id: str,
        session_id: str,
        auth_email: str,
        message: str,
        quick_action: Optional[dict[str, Any]] = None,
    ) -> AsyncIterator[dict[str, Any]]:
        base, need_token = resolve_agent_api_base(self._settings)
        headers = {
            **(await self._headers(need_token)),
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        state_delta: dict[str, Any] = {AUTH_EMAIL_STATE_KEY: auth_email}
        # Typed text must never carry the quick-action marker (only real dashboard actions do, below).
        parts: list[dict[str, Any]] = [{"text": message.replace(QUICK_ACTION_PART_PREFIX, "")}]
        if quick_action:
            # Agent Runtime's /api/run_sse drops `state_delta`, so the action travels as an extra message
            # part; the agent's QuickActionPlugin strips it before persisting and moves it to per-turn
            # `temp:` state. The state_delta copy serves local ADK servers. Typed chat sends no action.
            parts.append({"text": QUICK_ACTION_PART_PREFIX + json.dumps(quick_action, separators=(",", ":"))})
            state_delta[QUICK_ACTION_STATE_KEY] = quick_action
        payload = {
            "app_name": self._settings.agent_app_name,
            "user_id": adk_user_id,
            "session_id": session_id,
            "streaming": True,
            "state_delta": state_delta,
            "new_message": {"role": "user", "parts": parts},
        }
        async with self._http.stream(
            "POST",
            f"{base}/run_sse",
            params={"alt": "sse"},
            headers=headers,
            json=payload,
        ) as resp:
            if resp.status_code >= 400:
                raw_body = (await resp.aread()).decode("utf-8", errors="replace")
                body = " ".join(raw_body.split())[:500]
                raise RuntimeError(f"Agent Runtime returned HTTP {resp.status_code}: {body}")

            data_lines: list[str] = []
            async for raw_line in resp.aiter_lines():
                line = raw_line.rstrip("\r")
                if not line:
                    if data_lines:
                        joined = "\n".join(data_lines)
                        data_lines.clear()
                        if joined != "[DONE]":
                            try:
                                parsed = json.loads(joined)
                                if isinstance(parsed, dict):
                                    yield parsed
                            except json.JSONDecodeError:
                                logger.warning("Ignoring non-JSON SSE payload from agent: %s", joined[:200])
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data_lines.append(line[5:].lstrip(" "))

            if data_lines:
                joined = "\n".join(data_lines)
                if joined != "[DONE]":
                    try:
                        parsed = json.loads(joined)
                        if isinstance(parsed, dict):
                            yield parsed
                    except json.JSONDecodeError:
                        pass

    async def delete_session(self, adk_user_id: str, session_id: str) -> None:
        """Best-effort deletion of an ephemeral ADK session and its event subcollection."""
        if not session_id:
            return
        try:
            base, need_token = resolve_agent_api_base(self._settings)
            headers = await self._headers(need_token)
            resp = await self._http.delete(
                self._sessions_url(base, adk_user_id, session_id),
                headers=headers,
            )
            if resp.status_code >= 400 and resp.status_code != 404:
                logger.warning("Failed to delete ephemeral session %s (HTTP %d)", session_id, resp.status_code)
        except Exception as exc:
            logger.warning("Ignoring error deleting ephemeral session %s: %s", session_id, exc)

    async def run_ephemeral_quick_action(
        self,
        adk_user_id: str,
        auth_email: str,
        quick_action: dict[str, Any],
        message: str = "Refresh race projection",
    ) -> None:
        """Runs a skill-free quick action in an isolated background session and deletes it afterwards."""
        session = await self.create_session(adk_user_id, auth_email)
        session_id = str(session.get("id") or "")
        if not session_id:
            raise RuntimeError("Could not establish a background agent session.")
        try:
            async for ev in self.stream_run_sse(
                adk_user_id=adk_user_id,
                session_id=session_id,
                auth_email=auth_email,
                message=message,
                quick_action=quick_action,
            ):
                err = ev.get("errorMessage") or ev.get("error_message")
                if err:
                    raise RuntimeError(str(err))
        finally:
            await self.delete_session(adk_user_id, session_id)
