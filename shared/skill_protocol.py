"""Feature rubrics (`SKILL.md` / trend `PROMPT.md`) returned with the report tool result.

Report tools end with `with_protocol(text, skill)` (ADK `load_skill` style): the rubric travels inside
the persisted `function_response`, so every later request carries it at the same position and
`contents` stays strictly append-only (Vertex AI implicit prefix cache) with no per-call pinning.
"""

import os
from typing import Optional

import yaml

from ..integrations import package_paths
from .athlete_settings import sport_family

SKILL_PROTOCOL_START = "<skill_protocol"
SKILL_PROTOCOL_END = "</skill_protocol>"

CHECK_IN_SKILL = "check-in-report"
PLAN_AUDIT_SKILL = "plan-audit"
RUN_WORKOUT_SKILL = "workout-analysis"
BIKE_WORKOUT_SKILL = "bike-workout-analysis"
TREND_ANALYSIS = "trend-analysis"

# Feature folders that ship a `SKILL.md` (verified by `tests/test_structure.py`).
SKILL_FEATURES = (
    "nutrition_planner",
    "check_in_report",
    "workout_analysis",
    "bike_workout_analysis",
    "plan_audit",
    "plan_builder",
    "shoe_advisor",
)
_TREND_PROMPT = ("trend_analysis", "PROMPT.md")

_SKILL_CACHE: dict[str, str] = {}


def _feature_path(*parts: str) -> str:
    return os.path.join(package_paths.PACKAGE_DIR, "features", *parts)


def _load_all_skills() -> dict[str, str]:
    if _SKILL_CACHE:
        return _SKILL_CACHE
    for feature in SKILL_FEATURES:
        path = _feature_path(feature, "SKILL.md")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        _, frontmatter_str, body = content.split("---", 2)
        meta = yaml.safe_load(frontmatter_str) or {}
        expected = feature.replace("_", "-")
        if meta.get("name") != expected:
            raise ValueError(f"{path}: skill name '{meta.get('name')}' must be '{expected}'")
        _SKILL_CACHE[expected] = body.strip()
    with open(_feature_path(*_TREND_PROMPT), encoding="utf-8") as f:
        _SKILL_CACHE[TREND_ANALYSIS] = f.read().strip()
    return _SKILL_CACHE


def get_skill_instructions(skill_name: str) -> Optional[str]:
    return _load_all_skills().get(skill_name)


def list_loaded_skill_names() -> set[str]:
    return set(_load_all_skills()) - {TREND_ANALYSIS}


def protocol_block(skill_name: str, body: str, *, scope: Optional[str] = None) -> str:
    scope_attr = f' scope="{scope}"' if scope else ""
    return f'{SKILL_PROTOCOL_START} name="{skill_name}"{scope_attr}>\n{body}\n{SKILL_PROTOCOL_END}'


def with_protocol(result_text: str, skill_name: str) -> str:
    """Appends the skill rubric to a successful report result (errors/empty results pass through)."""
    body = get_skill_instructions(skill_name)
    stripped = (result_text or "").lstrip()
    if not body or not stripped or stripped.startswith("Error"):
        return result_text
    return f"{result_text}\n\n{protocol_block(skill_name, body, scope='immediately-following-reply-only')}"


def with_workout_protocol(result_text: str, sport: Optional[str], *, standalone: bool) -> str:
    """Workout report rubric (run vs bike) on standalone analysis turns only (multi-tool edit turns get none)."""
    if not standalone:
        return result_text
    skill = BIKE_WORKOUT_SKILL if sport_family(sport or "") == "bike" else RUN_WORKOUT_SKILL
    return with_protocol(result_text, skill)


def strip_protocol(text: str) -> str:
    """Removes an appended `<skill_protocol>` rubric (e.g. from archived report memory)."""
    idx = text.find(SKILL_PROTOCOL_START)
    return text[:idx].rstrip() if idx >= 0 else text
