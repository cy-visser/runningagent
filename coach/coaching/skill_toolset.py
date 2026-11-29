import os
from typing import Any

import yaml
from google.adk.skills import Frontmatter, Resources, Skill
from google.adk.tools import ToolContext
from google.adk.tools.skill_toolset import SkillToolset
from google.genai import types

from ...integrations import package_paths
from ...shared.session_state import APPLIED_PLAN_STATE_KEY, STAGED_PLAN_STATE_KEY
from .quick_actions import is_plan_intake

# Feature folders that ship a SKILL.md, in catalog order.
SKILL_FEATURES = (
    "nutrition_planner",
    "check_in_report",
    "workout_analysis",
    "bike_workout_analysis",
    "plan_audit",
    "plan_builder",
)

PLAN_BUILDER_SKILL = "plan-builder"
SKILL_CATALOG_END = "</available_skills>"

PRELOADED_PLAN_BUILDER_NOTE = (
    "PLAN CONTEXT & `plan-builder` protocol are active: call `stage_training_plan` directly "
    "(revisions: pass `base_staged_id` with ONLY the changed weeks + delta-only `### Plan Update` `message`; "
    "re-call `fetch_plan_context` only if `start_date`/`end_date`/`mode` changed)."
)
_PRELOADED_PLAN_BUILDER_NOTE = PRELOADED_PLAN_BUILDER_NOTE


def has_active_plan_context(contents: list[types.Content] | None) -> bool:
    """True when `contents` has a usable `fetch_plan_context` result with no calendar apply after it."""
    active = False
    for content in contents or []:
        for part in content.parts or []:
            resp = part.function_response
            if not resp:
                continue
            payload = resp.response if isinstance(resp.response, dict) else {}
            result = payload.get("result", payload)
            text = result if isinstance(result, str) else ""
            if resp.name == "fetch_plan_context":
                active = text.lstrip().startswith("PLAN CONTEXT")
            elif resp.name in ("apply_training_plan", "apply_staged_changes"):
                active = False
    return active


def unapplied_staged_plan_id(state: Any) -> str | None:
    """`staged_id` of an unapplied `staged_training_plan` in session state, or None."""
    if not state:
        return None
    staged = state.get(STAGED_PLAN_STATE_KEY)
    staged_id = staged.get("staged_id") if isinstance(staged, dict) else None
    if not staged_id:
        return None
    applied = state.get(APPLIED_PLAN_STATE_KEY)
    if isinstance(applied, dict) and applied.get("staged_id") == staged_id and applied.get("done"):
        return None
    return staged_id


def load_feature_skill(feature: str) -> Skill:
    """Loads features/<feature>/SKILL.md; the skill name is the kebab-case form of the folder."""
    path = os.path.join(package_paths.PACKAGE_DIR, "features", feature, "SKILL.md")
    with open(path, encoding="utf-8") as f:
        content = f.read()
    _, frontmatter_str, body = content.split("---", 2)
    frontmatter = Frontmatter.model_validate(yaml.safe_load(frontmatter_str))
    expected_name = feature.replace("_", "-")
    if frontmatter.name != expected_name:
        raise ValueError(f"{path}: skill name '{frontmatter.name}' must be '{expected_name}'")
    return Skill(frontmatter=frontmatter, instructions=body.strip(), resources=Resources())


def _staged_id_in_contents(contents: list[types.Content] | None, staged_id: str) -> bool:
    for content in contents or []:
        for part in content.parts or []:
            if part.text and staged_id in part.text:
                return True
            resp = part.function_response
            if resp and staged_id in str(resp.response or ""):
                return True
    return False


class CompactSkillToolset(SkillToolset):
    """Registry of feature `SKILL.md` protocols (auto-attached in Python; declares zero LLM tools)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tools = []

    async def get_tools(self, readonly_context: Any = None) -> list:
        return []

    def get_skill_instructions(self, skill_name: str) -> str | None:
        skill = next((s for s in self._list_skills() if s.name == skill_name), None)
        return skill.instructions if skill else None

    async def process_llm_request(self, *, tool_context: ToolContext, llm_request: Any) -> None:
        # Build Plan intake opener uses `_PLAN_INTAKE_RULES` and cannot call tools.
        if is_plan_intake(tool_context.state, tool_context.invocation_id):
            return
        contents = getattr(llm_request, "contents", None)
        staged_id = unapplied_staged_plan_id(tool_context.state)
        if has_active_plan_context(contents) or staged_id:
            pb_instructions = self.get_skill_instructions(PLAN_BUILDER_SKILL)
            if pb_instructions:
                llm_request.append_instructions([
                    f"{PRELOADED_PLAN_BUILDER_NOTE}\n<plan_builder_protocol>\n{pb_instructions}\n</plan_builder_protocol>"
                ])
                if staged_id and not _staged_id_in_contents(contents, staged_id):
                    insert = getattr(llm_request, "_insert_transient_user_content", None)
                    note = f'[Active unapplied staged plan: staged_id="{staged_id}"]'
                    transient = types.Content(role="user", parts=[types.Part.from_text(text=note)])
                    if callable(insert):
                        insert([transient])
                    else:
                        llm_request.contents = [*(contents or []), transient]


skill_toolset = CompactSkillToolset(
    skills=[load_feature_skill(feature) for feature in SKILL_FEATURES],
)
