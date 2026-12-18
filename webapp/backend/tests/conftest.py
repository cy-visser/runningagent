"""Shared fake profile store, agent client, and test app builder for FastAPI web backend tests."""

from __future__ import annotations

import os
import sys
from typing import Any, AsyncIterator, Optional

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_PARENT = os.path.dirname(os.path.dirname(os.path.dirname(BACKEND_ROOT)))
for path in (REPO_PARENT, BACKEND_ROOT, os.path.dirname(__file__)):
    if path not in sys.path:
        sys.path.insert(0, path)

from app.main import create_app
from app.profile_model import (
    ProfileUpdatePayload,
    apply_profile_edit,
    profile_state_for,
    resolve_active_race_goal,
)
from app.profiles import ConnectConflictError
from app.settings import Settings
from app.trainingpeaks import ValidatedTpAccount, resolve_connect_account
from running_coach.shared.runner_identity import new_runner_id

EMAIL = "alex@example.com"
AUDIENCE = "/projects/123456789012/locations/europe-west4/services/running-coach-web"


class FakeProfileStore:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.creds: dict[str, dict[str, Any]] = {}
        self.race_projections: dict[str, dict[str, Any]] = {}
        self.year_reviews: dict[tuple[str, int], dict[str, Any]] = {}
        self.year_review_indices: dict[str, dict[str, Any]] = {}
        self.training_logs: dict[str, list[dict[str, Any]]] = {}
        self.volume_histories: dict[str, dict[str, Any]] = {}

    async def find_by_email(self, email: str) -> Optional[tuple[str, dict[str, Any]]]:
        for rid, doc in self.users.items():
            if (doc.get("email") or "").lower() == email.lower():
                return rid, dict(doc)
        return None

    async def get_tp_status(self, runner_id: Optional[str]) -> dict[str, Any]:
        cred = self.creds.get(runner_id or "")
        if not cred:
            return {"connected": False, "tp_name": None, "updated_at": None}
        return {"connected": True, "tp_name": cred["tp_name"], "updated_at": cred["updated_at"]}

    async def get_race_projection_cache(self, runner_id: Optional[str]) -> Optional[dict[str, Any]]:
        if not runner_id:
            return None
        doc = self.race_projections.get(runner_id)
        return dict(doc) if doc else None

    async def delete_race_projection_cache(self, runner_id: Optional[str]) -> None:
        if runner_id:
            self.race_projections.pop(runner_id, None)

    async def get_year_review_cache(self, runner_id: Optional[str], year: int) -> Optional[dict[str, Any]]:
        if not runner_id:
            return None
        doc = self.year_reviews.get((runner_id, int(year)))
        return dict(doc) if doc else None

    async def get_year_review_index(self, runner_id: Optional[str]) -> Optional[dict[str, Any]]:
        if not runner_id:
            return None
        doc = self.year_review_indices.get(runner_id)
        return dict(doc) if doc else None

    async def get_volume_history_cache(self, runner_id: Optional[str]) -> Optional[dict[str, Any]]:
        if not runner_id:
            return None
        doc = self.volume_histories.get(runner_id)
        return dict(doc) if doc else None

    async def list_training_records(
        self, runner_id: Optional[str], start_date: str, end_date: str
    ) -> list[dict[str, Any]]:
        if not runner_id:
            return []
        return [
            dict(r)
            for r in self.training_logs.get(runner_id, [])
            if start_date <= str(r.get("date") or "")[:10] <= end_date
        ]

    async def connect_trainingpeaks(self, email: str, account: ValidatedTpAccount) -> dict[str, Any]:
        account = resolve_connect_account(account, await self.find_by_email(email))
        existing = self.users.get(account.runner_id)
        if existing is not None and (existing.get("email") or "").lower() != email.lower():
            raise ConnectConflictError("Runner profile already exists with a different email.")
        self.creds[account.runner_id] = {"tp_name": account.tp_name, "updated_at": "2026-11-05T12:00:00Z"}
        if existing is None:
            self.users[account.runner_id] = {
                "firstname": account.firstname,
                "lastname": account.lastname,
                "email": email,
                "runner_id": account.runner_id,
                "onboarding_pending": True,
            }
        return {
            "connected": True,
            "runner_id": account.runner_id,
            "tp_name": account.tp_name,
            "updated_at": "2026-11-05T12:00:00Z",
            "profile_state": profile_state_for(self.users[account.runner_id]),
        }

    async def get_clean_profile(self, email: str) -> Optional[tuple[str, dict[str, Any]]]:
        return await self.find_by_email(email)

    async def update_profile(self, email: str, edit: ProfileUpdatePayload) -> tuple[str, dict[str, Any]]:
        found = await self.find_by_email(email)
        if not found:
            raise LookupError("Not found")
        rid, existing = found
        old_key = resolve_active_race_goal(existing)["goal_key"]
        updates, deleted = apply_profile_edit(existing, edit, today_iso="2026-11-05")
        merged = {**existing, **updates}
        for k in deleted:
            merged.pop(k, None)
        self.users[rid] = merged
        if resolve_active_race_goal(merged)["goal_key"] != old_key:
            await self.delete_race_projection_cache(rid)
        return rid, dict(merged)


class FakeAgentClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.ephemeral_calls: list[dict[str, Any]] = []
        self.on_ephemeral_action: Any = None
        self.created_sessions: int = 0

    async def create_session(self, adk_user_id: str, auth_email: str) -> dict[str, Any]:
        self.created_sessions += 1
        return {"id": f"sess-new-{self.created_sessions}", "events": []}

    async def run_ephemeral_quick_action(
        self,
        adk_user_id: str,
        auth_email: str,
        quick_action: dict[str, Any],
        message: str = "Refresh race projection",
    ) -> list[dict[str, Any]]:
        call = {
            "user_id": adk_user_id,
            "auth_email": auth_email,
            "quick_action": quick_action,
            "message": message,
        }
        self.ephemeral_calls.append(call)
        if callable(self.on_ephemeral_action):
            self.on_ephemeral_action(call)
        return []

    async def stream_run_sse(
        self,
        adk_user_id: str,
        session_id: str,
        auth_email: str,
        message: str,
        quick_action: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(
            {
                "user_id": adk_user_id,
                "session_id": session_id,
                "auth_email": auth_email,
                "message": message,
                "quick_action": quick_action,
            }
        )
        yield {"author": "coaching_agent", "partial": True, "content": {"parts": [{"text": "Coach "}]}}
        yield {"author": "coaching_agent", "partial": False, "content": {"parts": [{"text": "Coach reply"}]}}


def build_test_app():
    settings = Settings(
        auth_mode="iap",
        iap_audience=AUDIENCE,
        dev_user_email=None,
        project_id="test-project",
        firestore_database="running-coach",
        tp_cookie_kms_key="projects/p/locations/europe-west4/keyRings/r/cryptoKeys/k",
        agent_runtime_resource="projects/1/locations/europe-west4/reasoningEngines/2",
        agent_base_url=None,
        agent_app_name="running_coach",
        static_dir="/tmp/nonexistent-static",
        k_service=None,
    )
    store = FakeProfileStore()
    agent = FakeAgentClient()
    app = create_app(settings=settings, profile_store=store, agent_client=agent)  # type: ignore[arg-type]

    def fake_verify(assertion: str, audience: str) -> dict[str, Any]:
        if assertion == "valid-jwt":
            return {"iss": "https://cloud.google.com/iap", "aud": audience, "email": EMAIL}
        raise ValueError("bad token")

    async def fake_tp_validate(cookie: str) -> ValidatedTpAccount:
        return ValidatedTpAccount(
            cookie=cookie,
            firstname="Alex",
            lastname="Runner",
            runner_id=new_runner_id(2),
            tp_name="Alex Runner",
            tp_user_id=1,
            tp_athlete_id=2,
            legacy_runner_id="alex_runner",
        )

    app.state.iap_verifier = fake_verify
    app.state.tp_validator = fake_tp_validate
    return app, store, agent
