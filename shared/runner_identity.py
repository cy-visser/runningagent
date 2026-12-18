"""Canonical runner identity helpers (email normalisation and Firestore document IDs).

New runners get an opaque `runner_id` (stored in their profile doc). Legacy profiles created before that
have no `runner_id` field and keep their name-derived doc id, so no data migration is needed.
"""

import hashlib
from typing import Any, Optional
import uuid


def normalize_email(email: Optional[str]) -> Optional[str]:
    """Returns a canonical lowercase email address, or None when absent/invalid."""
    clean = str(email or "").strip().lower()
    if not clean or "@" not in clean or " " in clean:
        return None
    local, _, domain = clean.partition("@")
    return clean if local and "." in domain else None


def get_user_id(firstname: Optional[str], lastname: Optional[str] = "") -> str:
    """Legacy name-derived doc id (`<first>_<last>`); only for profiles created before opaque ids."""
    fn = str(firstname or "").strip().lower()
    ln = str(lastname or "").strip().lower()
    return f"{fn}_{ln}"


def new_runner_id(tp_athlete_id: Any = None) -> str:
    """Opaque doc id for a NEW runner: stable per TrainingPeaks athlete, never derived from names."""
    if tp_athlete_id is not None and str(tp_athlete_id).strip():
        return "r_" + hashlib.sha256(f"tp:{tp_athlete_id}".encode("utf-8")).hexdigest()[:12]
    return "r_" + uuid.uuid4().hex[:12]


def profile_user_id(profile: Optional[dict]) -> Optional[str]:
    """Returns the Firestore doc id for a profile: its `runner_id`, else the legacy name rule (None if no name)."""
    profile = profile or {}
    runner_id = profile.get("runner_id")
    if isinstance(runner_id, str) and runner_id.strip():
        return runner_id.strip()
    user_id = get_user_id(profile.get("firstname"), profile.get("lastname"))
    return None if user_id == "_" else user_id
