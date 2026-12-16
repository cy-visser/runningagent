"""Lightweight, cache-preserving model callbacks and `InternalTool` for `coaching_agent`.

Invariants for zero-config Vertex AI Implicit Prefix Caching:
1. Uniform `MEDIUM` thinking (`COACH_THINKING_LEVEL`) across every call so token-0 never flips.
2. Static `config.tools` across every call: UI-only tools use `InternalTool` (executable in `tools_dict`,
   0 LLM schema tokens), and ADK schema noise (`response_json_schema`, Pydantic `title`, internal kwargs)
   is stripped identically on every call.
3. `strip_stale_thoughts` drops `part.thought=True` text and empty SSE parts on all turns. On Gemini 4,
   decrypted `thought_signature` tokens are billed in `prompt_token_count` (even though `count_tokens`
   reports 0); active-turn and intermediate routing signatures stay verbatim for validation and prefix
   caching, while completed-turn terminal staging calls (`stage_workout_changes`, `stage_training_plan`)
   drop their signatures (never part of the prior turn's cached prefix; rationale is in `args["message"]`).
4. Feature `SKILL.md` / `PROMPT.md` rubrics attach transiently at the tail of `contents` (`_append_transient`)
   only on the active step—never persisted to `session.events` and never mutating `system_instruction`.
   `_PINNED_SKILLS` (the 5 report rubrics: `plan-audit`, `workout-analysis`, `bike-workout-analysis`,
   `check-in-report`, `trend-analysis`) are re-inserted statelessly right after their non-error
   `function_response` on later turns too, keeping `contents` strictly append-only so short follow-ups do
   not shrink below the prior turn's implicit-cache checkpoint (`new_in < prev_in`).
   Note: `gemini-4-argon` on `eu` uses implicit caching (explicit caching unsupported) with a ~2,049-token
   uncached tail; live traces hit `prev_in - 2,049` down to `prev_in = 3,270` whenever `new_in >= prev_in`
   (and `prev_in - 2,049 >= ~1,024`), while shorter Turn-1 prompts log `cached_tokens=0`.
"""

import os
import re
from typing import Any, Optional

import yaml
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools import FunctionTool, ToolContext
from google.genai import types
from opentelemetry import trace

from ...features.trend_analysis.fetch_trend_data_tool import TREND_SYNTHESIS_PROMPT
from ...integrations import package_paths
from ...shared.athlete_settings import sport_family
from ...shared.session_state import (
    APPLIED_PLAN_STATE_KEY,
    STAGED_PLAN_STATE_KEY,
    STANDALONE_WORKOUT_ALLOWED_TOOLS,
    WORKOUT_REPORT_STATE_KEY,
)
from ...shared.sports import BIKE_SPORTS, RUN_SPORTS
from ..model_config import COACH_THINKING_LEVEL, SKILL_PROTOCOL_START
from .quick_actions import (
    BIKE_WORKOUT_SKILL,
    RUN_WORKOUT_SKILL,
    TREND_ANALYSIS,
    is_plan_intake,
)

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

PLAN_BUILDER_SKILL = "plan-builder"
SKILL_PROTOCOL_END = "</skill_protocol>"
SPAN_USAGE_STATE_KEY = "temp:span_usage"

DEFAULT_THINKING = types.ThinkingConfig(
    thinking_level=types.ThinkingLevel[COACH_THINKING_LEVEL],
    include_thoughts=True,
)

_TOOL_TO_SKILL = {
    "fetch_checkin_data": "check-in-report",
    "fetch_plan_audit_data": "plan-audit",
    "fetch_trend_data": TREND_ANALYSIS,
    "fetch_nutrition_context": "nutrition-planner",
    "lookup_shoes": "shoe-advisor",
}
# Report rubrics whose capped replies can be shorter than the rubric stay pinned right after their
# function_response so `new_in < prev_in` never drops the implicit prefix cache.
_PINNED_SKILLS = frozenset({
    "plan-audit",
    RUN_WORKOUT_SKILL,
    BIKE_WORKOUT_SKILL,
    "check-in-report",
    TREND_ANALYSIS,
})
_WORKOUT_HEADER_SPORT_RE = re.compile(r"^### Workout Analysis\b.*\(([^()]+)\)\s*$", re.MULTILINE)
_KNOWN_WORKOUT_SPORTS = frozenset(RUN_SPORTS | BIKE_SPORTS)
_TERMINAL_STAGE_TOOLS = frozenset({"stage_workout_changes", "stage_training_plan"})
_PLAN_INTAKE_PROMPT = (
    "Propose the training block for the NEXT UNPLANNED GOAL from `PLAN CONTEXT` above (<= 160 words, do NOT call "
    "tools yet):\n"
    "1. One personal opening line grounded in the runner's profile/PRs.\n"
    "2. Proposed block in 3-4 bullets: dates & weeks, phases & role-scaled taper, start->peak weekly km & peak LR, complementary quality + goal-pace margin, strength.\n"
    "3. Up to 3 concise questions only the runner can answer: available run days & LR day, travel/tune-up races, "
    "and target place or PR goal for the race event."
)

# Python-only parameters used by direct callers / quick actions / tests, omitted from LLM JSON schemas.
_HIDDEN_PARAMS: dict[str, frozenset[str]] = {
    "analyze_workout": frozenset({"include_weather", "include_recovery"}),
    "fetch_checkin_data": frozenset({"refresh_analysis_cache"}),
    "fetch_plan_audit_data": frozenset({"weeks_forward", "weeks_back"}),
    "apply_staged_changes": frozenset({"staged_id"}),
}
_SCHEMA_MAP_KEYS = frozenset({"properties", "$defs", "definitions"})
_SCHEMA_LIST_KEYS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})

_SKILL_CACHE: dict[str, str] = {}


class InternalTool(FunctionTool):
    """Executable via `tools_dict` for UI `QuickAction` dispatches; emits zero LLM schema declarations."""

    async def process_llm_request(self, *, tool_context: ToolContext, llm_request: LlmRequest) -> None:
        llm_request.tools_dict[self.name] = self


def _load_all_skills() -> dict[str, str]:
    if _SKILL_CACHE:
        return _SKILL_CACHE
    for feature in SKILL_FEATURES:
        path = os.path.join(package_paths.PACKAGE_DIR, "features", feature, "SKILL.md")
        with open(path, encoding="utf-8") as f:
            content = f.read()
        _, frontmatter_str, body = content.split("---", 2)
        meta = yaml.safe_load(frontmatter_str) or {}
        expected = feature.replace("_", "-")
        if meta.get("name") != expected:
            raise ValueError(f"{path}: skill name '{meta.get('name')}' must be '{expected}'")
        _SKILL_CACHE[expected] = body.strip()
    return _SKILL_CACHE


def get_skill_instructions(skill_name: str) -> Optional[str]:
    return _load_all_skills().get(skill_name)


def list_loaded_skill_names() -> set[str]:
    return set(_load_all_skills().keys())


# ------------------------------------------------------------------------------
# Static tool-declaration cleanup
# ------------------------------------------------------------------------------

def _clean_json_schema(node: Any) -> Any:
    if isinstance(node, list):
        return [_clean_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    cleaned: dict[str, Any] = {}
    for k, v in node.items():
        if k == "title" or (k == "default" and v in (None, "")):
            continue
        if k in _SCHEMA_MAP_KEYS and isinstance(v, dict):
            cleaned[k] = {prop: _clean_json_schema(sub) for prop, sub in v.items()}
        elif k == "items":
            cleaned[k] = _clean_json_schema(v)
        elif k in _SCHEMA_LIST_KEYS and isinstance(v, list):
            cleaned[k] = [_clean_json_schema(sub) for sub in v]
        elif k == "additionalProperties" and isinstance(v, dict):
            cleaned[k] = _clean_json_schema(v)
        else:
            cleaned[k] = v
    return cleaned


def _prune_params(schema: dict[str, Any], hidden: frozenset[str]) -> Optional[dict[str, Any]]:
    out = dict(schema)
    props = out.get("properties")
    if hidden and isinstance(props, dict):
        kept = {k: v for k, v in props.items() if k not in hidden}
        if kept:
            out["properties"] = kept
        else:
            out.pop("properties", None)
    req = out.get("required")
    if hidden and isinstance(req, list):
        kept_req = [r for r in req if r not in hidden]
        if kept_req:
            out["required"] = kept_req
        else:
            out.pop("required", None)
    if out.get("type") == "object" and not out.get("properties") and not out.get("additionalProperties"):
        return None
    return out


def _clean_declaration(decl: types.FunctionDeclaration) -> types.FunctionDeclaration:
    updates: dict[str, Any] = {}
    hidden = _HIDDEN_PARAMS.get(decl.name or "", frozenset())
    if decl.response_json_schema is not None:
        updates["response_json_schema"] = None
    if decl.response is not None:
        updates["response"] = None
    if isinstance(decl.parameters_json_schema, dict):
        cleaned_json = _prune_params(_clean_json_schema(decl.parameters_json_schema), hidden)
        if cleaned_json != decl.parameters_json_schema:
            updates["parameters_json_schema"] = cleaned_json
    if decl.parameters is not None:
        raw_params = decl.parameters.model_dump(exclude_none=True)
        cleaned_params = _prune_params(_clean_json_schema(raw_params), hidden)
        if cleaned_params is None:
            updates["parameters"] = None
        elif cleaned_params != raw_params or "default" in decl.parameters.model_fields_set:
            updates["parameters"] = types.Schema.model_validate(cleaned_params)
    return decl.model_copy(update=updates) if updates else decl


def clean_tool_declarations(llm_request: LlmRequest) -> None:
    config = llm_request.config
    if not config or not config.tools:
        return
    cleaned_tools = []
    for tool in config.tools:
        decls = getattr(tool, "function_declarations", None)
        if not decls:
            cleaned_tools.append(tool)
            continue
        cleaned_tools.append(tool.model_copy(update={"function_declarations": [_clean_declaration(d) for d in decls]}))
    config.tools = cleaned_tools


# ------------------------------------------------------------------------------
# Thought stripping & transient skill protocol attachment
# ------------------------------------------------------------------------------

def _has_payload(part: types.Part) -> bool:
    return bool(
        part.text
        or part.function_call
        or part.function_response
        or part.inline_data
        or part.file_data
        or part.executable_code
        or part.code_execution_result
    )


def strip_stale_thoughts(
    callback_context: Optional[CallbackContext], llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Drops `part.thought=True` text and empty SSE parts on all turns, plus completed-turn terminal staging signatures.

    On Gemini 4, `thought_signature` bytes are decrypted and billed in `prompt_token_count`.
    Active-turn signatures (`ci >= turn_start`) and intermediate routing signatures stay verbatim
    for API validation and prefix-cache stability; completed-turn terminal staging calls
    (`stage_workout_changes`, `stage_training_plan`) drop their signatures because they were never
    part of the preceding turn's cached prefix and carry their rationale in `args["message"]`.
    """
    contents = llm_request.contents or []
    turn_start = max((i for i, c in enumerate(contents) if _is_runner_message(c)), default=0)
    kept = []
    for ci, content in enumerate(contents):
        if content.role == "model":
            parts = []
            for p in content.parts or []:
                if p.thought or not _has_payload(p):
                    continue
                if (
                    ci < turn_start
                    and p.thought_signature is not None
                    and p.function_call is not None
                    and p.function_call.name in _TERMINAL_STAGE_TOOLS
                ):
                    p = p.model_copy(update={"thought_signature": None})
                parts.append(p)
            if not parts:
                continue
            content = content.model_copy(update={"parts": parts})
        kept.append(content)
    llm_request.contents = kept
    return None


def _is_skill_protocol_content(content: types.Content) -> bool:
    parts = content.parts or []
    return (
        content.role == "user"
        and bool(parts)
        and all(p.function_response is None for p in parts)
        and any((p.text or "").lstrip().startswith(SKILL_PROTOCOL_START) for p in parts)
    )


def _is_pinned_skill_protocol(content: types.Content) -> bool:
    if not _is_skill_protocol_content(content):
        return False
    text = "\n".join(p.text or "" for p in (content.parts or []))
    return any(f'{SKILL_PROTOCOL_START} name="{name}"' in text for name in _PINNED_SKILLS)


def _is_runner_message(content: types.Content) -> bool:
    return (
        content.role == "user"
        and not _is_skill_protocol_content(content)
        and any(not p.function_response for p in content.parts or [])
    )


def _response_text(resp: types.FunctionResponse) -> str:
    payload = resp.response
    raw = payload.get("result", payload) if isinstance(payload, dict) else payload
    return str(raw or "").lstrip()


def has_active_plan_context(contents: list[types.Content] | None) -> bool:
    active = False
    for content in contents or []:
        for part in content.parts or []:
            resp = part.function_response
            if not resp:
                continue
            if resp.name == "fetch_plan_context":
                active = _response_text(resp).startswith("PLAN CONTEXT")
            elif resp.name in ("apply_training_plan", "apply_staged_changes"):
                active = False
    return active


def unapplied_staged_plan_id(state: Any) -> Optional[str]:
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


def _staged_id_in_contents(contents: list[types.Content], staged_id: str) -> bool:
    return any(
        (p.text and staged_id in p.text) or (p.function_response and staged_id in str(p.function_response.response or ""))
        for c in contents
        for p in c.parts or []
    )


def _append_transient(llm_request: LlmRequest, text: str) -> None:
    transient = types.Content(role="user", parts=[types.Part.from_text(text=text)])
    llm_request.contents = [*(llm_request.contents or []), transient]


def _skill_body(skill_name: str) -> Optional[str]:
    return TREND_SYNTHESIS_PROMPT if skill_name == TREND_ANALYSIS else get_skill_instructions(skill_name)


def _workout_skill_for_response(text: str, state: Any, *, is_active_turn: bool) -> str:
    m = _WORKOUT_HEADER_SPORT_RE.search(text)
    if m and m.group(1).strip().lower() in _KNOWN_WORKOUT_SPORTS:
        return BIKE_WORKOUT_SKILL if sport_family(m.group(1)) == "bike" else RUN_WORKOUT_SKILL
    # Legacy responses or synthetic fixtures without a trailing `(Sport)` tag: consult mutable
    # `state` only on the active turn so a later run/bike analysis never flips an older prefix.
    if is_active_turn and state:
        report = state.get(WORKOUT_REPORT_STATE_KEY)
        if isinstance(report, dict) and report.get("sport_family") == "bike":
            return BIKE_WORKOUT_SKILL
    return RUN_WORKOUT_SKILL


def _pin_skill_protocols(contents: list[types.Content], state: Any = None) -> list[types.Content]:
    """Re-inserts `_PINNED_SKILLS` immediately after each non-error `function_response` (stateless, idempotent)."""
    turn_start = max((i for i, c in enumerate(contents) if _is_runner_message(c)), default=-1)
    out: list[types.Content] = []
    changed = False
    turn_tools: set[str] = set()
    for idx, content in enumerate(contents):
        out.append(content)
        if _is_runner_message(content):
            turn_tools = set()
            continue
        if content.role == "model":
            for part in content.parts or []:
                if part.function_call and part.function_call.name:
                    turn_tools.add(part.function_call.name)
            continue
        resps = [
            p.function_response
            for p in (content.parts or [])
            if p.function_response and p.function_response.name
        ]
        if not resps:
            continue
        for resp in resps:
            text = _response_text(resp)
            if resp.name in _TERMINAL_STAGE_TOOLS or (text and not text.startswith("Error")):
                turn_tools.add(resp.name)
        if turn_tools & _TERMINAL_STAGE_TOOLS:
            continue
        is_active_turn = idx > turn_start
        pinned: list[str] = []
        for resp in resps:
            text = _response_text(resp)
            if not text or text.startswith("Error"):
                continue
            if resp.name == "analyze_workout":
                # Standalone workout analysis gets the report rubric; multi-tool schedule/edit turns do not.
                if "### Workout Analysis" not in text or (turn_tools - STANDALONE_WORKOUT_ALLOWED_TOOLS):
                    continue
                skill_name: Optional[str] = _workout_skill_for_response(text, state, is_active_turn=is_active_turn)
            else:
                skill_name = _TOOL_TO_SKILL.get(resp.name)
            if skill_name in _PINNED_SKILLS and skill_name not in pinned:
                pinned.append(skill_name)
        if not pinned:
            continue
        following_texts: list[str] = []
        j = idx + 1
        while j < len(contents) and _is_skill_protocol_content(contents[j]):
            following_texts.extend(p.text or "" for p in (contents[j].parts or []))
            j += 1
        following_blob = "\n".join(following_texts)
        for skill_name in pinned:
            tag = f'{SKILL_PROTOCOL_START} name="{skill_name}"'
            if tag in following_blob:
                continue
            body = _skill_body(skill_name)
            if not body:
                continue
            out.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_text(
                            text=f'{tag} scope="immediately-following-reply-only">\n{body}\n{SKILL_PROTOCOL_END}'
                        )
                    ],
                )
            )
            changed = True
    return out if changed else contents


def inject_active_skill_protocol(
    callback_context: Optional[CallbackContext], llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Pins `_PINNED_SKILLS` in-place and attaches the active step's `SKILL.md` / `PROMPT.md` at the tail."""
    contents = llm_request.contents or []
    if not contents:
        return None
    state = callback_context.state if callback_context is not None else None
    inv_id = getattr(callback_context, "invocation_id", None) if callback_context is not None else None
    contents = _pin_skill_protocols(contents, state=state)
    llm_request.contents = contents

    turn_start = max((i for i, c in enumerate(contents) if _is_runner_message(c)), default=-1)
    active_slice = contents[turn_start + 1 :]
    if _is_skill_protocol_content(contents[-1]) or any(
        SKILL_PROTOCOL_START in (p.text or "")
        for c in active_slice
        if not _is_pinned_skill_protocol(c)
        for p in (c.parts or [])
    ):
        return None

    if is_plan_intake(state, inv_id):
        _append_transient(llm_request, f'{SKILL_PROTOCOL_START} name="plan-intake">\n{_PLAN_INTAKE_PROMPT}\n{SKILL_PROTOCOL_END}')
        return None

    active_resps = [
        p.function_response
        for c in active_slice
        for p in (c.parts or [])
        if p.function_response and p.function_response.name
    ]
    if any(r.name in _TERMINAL_STAGE_TOOLS for r in active_resps):
        return None

    data_tools = {
        r.name for r in active_resps if r.name and _response_text(r) and not _response_text(r).startswith("Error")
    }
    skill_name: Optional[str] = None
    body: Optional[str] = None
    for resp in reversed(active_resps):
        text = _response_text(resp)
        if not text or text.startswith("Error"):
            continue
        if resp.name == "analyze_workout" and "### Workout Analysis" in text:
            # Standalone workout analysis gets the report rubric; multi-tool schedule/edit turns do not.
            if data_tools - STANDALONE_WORKOUT_ALLOWED_TOOLS:
                continue
            skill_name = _workout_skill_for_response(text, state, is_active_turn=True)
            body = _skill_body(skill_name)
            break
        if resp.name in _TOOL_TO_SKILL:
            skill_name = _TOOL_TO_SKILL[resp.name]
            body = _skill_body(skill_name)
            break

    if not body:
        staged_id = unapplied_staged_plan_id(state)
        if has_active_plan_context(contents) or staged_id:
            skill_name = PLAN_BUILDER_SKILL
            body = get_skill_instructions(PLAN_BUILDER_SKILL)
            if body and staged_id and not _staged_id_in_contents(contents, staged_id):
                body = f'{body}\n\n[Active unapplied staged plan: staged_id="{staged_id}"]'

    if skill_name and body and skill_name not in _PINNED_SKILLS:
        _append_transient(llm_request, f'{SKILL_PROTOCOL_START} name="{skill_name}">\n{body}\n{SKILL_PROTOCOL_END}')
    return None


def apply_thinking_policy(
    callback_context: Optional[CallbackContext], llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Sets uniform `MEDIUM` thinking on every coaching call so token-0 never flips."""
    llm_request.config = llm_request.config or types.GenerateContentConfig()
    llm_request.config.thinking_config = DEFAULT_THINKING
    span = trace.get_current_span()
    span.set_attribute("coach.thinking_level", DEFAULT_THINKING.thinking_level.name)
    span.set_attribute("coach.thinking_reason", "default")
    return None


def prepare_coach_request(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Single request-preparation callback preserving a 100% append-only prefix across turns."""
    apply_thinking_policy(callback_context, llm_request)
    clean_tool_declarations(llm_request)
    strip_stale_thoughts(callback_context, llm_request)
    inject_active_skill_protocol(callback_context, llm_request)
    return None


# ------------------------------------------------------------------------------
# OpenTelemetry span token tracking
# ------------------------------------------------------------------------------

def _int_metric(val: Any) -> int:
    return val if isinstance(val, int) and not isinstance(val, bool) else 0


def after_coach_model(
    callback_context: CallbackContext, llm_response: LlmResponse
) -> Optional[LlmResponse]:
    """Records cumulative per-invocation input, cached, and thinking token counts on the active OTel span."""
    if llm_response.partial:
        return None
    usage = getattr(llm_response, "usage_metadata", None)
    if usage is None:
        return None
    inv_id = getattr(callback_context, "invocation_id", None) if callback_context is not None else None
    state = getattr(callback_context, "state", None) if callback_context is not None else None
    step_input = _int_metric(getattr(usage, "prompt_token_count", None)) + _int_metric(
        getattr(usage, "tool_use_prompt_token_count", None)
    )
    step_cached = _int_metric(getattr(usage, "cached_content_token_count", None))
    step_uncached = max(0, step_input - step_cached)
    step_thoughts = _int_metric(getattr(usage, "thoughts_token_count", None))
    step_output = _int_metric(getattr(usage, "candidates_token_count", None)) + step_thoughts

    prev = state.get(SPAN_USAGE_STATE_KEY) if state is not None else None
    if isinstance(prev, dict) and inv_id and prev.get("invocation") == inv_id:
        totals = {
            "invocation": inv_id,
            "input_tokens": prev.get("input_tokens", 0) + step_input,
            "cached_tokens": prev.get("cached_tokens", 0) + step_cached,
            "uncached_tokens": prev.get("uncached_tokens", 0) + step_uncached,
            "thoughts_tokens": prev.get("thoughts_tokens", 0) + step_thoughts,
            "output_tokens": prev.get("output_tokens", 0) + step_output,
            "llm_calls": prev.get("llm_calls", 0) + 1,
        }
    else:
        totals = {
            "invocation": inv_id,
            "input_tokens": step_input,
            "cached_tokens": step_cached,
            "uncached_tokens": step_uncached,
            "thoughts_tokens": step_thoughts,
            "output_tokens": step_output,
            "llm_calls": 1,
        }
    if state is not None and inv_id:
        state[SPAN_USAGE_STATE_KEY] = totals

    span = trace.get_current_span()
    span.set_attribute("coach.input_tokens", totals["input_tokens"])
    span.set_attribute("coach.cached_tokens", totals["cached_tokens"])
    span.set_attribute("coach.uncached_tokens", totals["uncached_tokens"])
    span.set_attribute("coach.thoughts_tokens", totals["thoughts_tokens"])
    span.set_attribute("coach.output_tokens", totals["output_tokens"])
    span.set_attribute("coach.llm_calls", totals["llm_calls"])
    return None
