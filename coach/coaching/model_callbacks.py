"""Lightweight, cache-preserving model callbacks and `InternalTool` for `coaching_agent`.

Invariants for zero-config Vertex AI Implicit Prefix Caching:
1. Uniform `MEDIUM` thinking (`COACH_THINKING_LEVEL`) across every call so token-0 never flips.
2. Static `config.tools` across every call: UI-only tools use `InternalTool` (executable in `tools_dict`,
   0 LLM schema tokens), and ADK schema noise (`response_json_schema`, Pydantic `title`, `Optional`'s
   `| null`, internal kwargs) is stripped identically on every call.
3. `strip_stale_thoughts` drops `part.thought=True` text and empty SSE parts on all turns. On Gemini 4,
   decrypted `thought_signature` tokens are billed in `prompt_token_count` (even though `count_tokens`
   reports 0); active-turn and intermediate routing signatures stay verbatim for validation and prefix
   caching, while completed-turn terminal staging calls (`stage_workout_changes`, `stage_training_plan`)
   drop their signatures (never part of the prior turn's cached prefix; rationale is in `args["message"]`).
4. `contents` stay strictly append-only across turns: the 5 report rubrics come back inside their tool's
   `function_response` (`shared/skill_protocol.with_protocol`, persisted like ADK `load_skill`). Only the
   nutrition, shoe and plan-builder rubrics attach transiently at the tail of the active step
   (`_append_transient`), never persisted and never mutating `system_instruction`.
   Note: `gemini-4-argon` on `eu` uses implicit caching (explicit caching unsupported) with a ~2,049-token
   uncached tail; live traces hit `prev_in - 2,049` whenever `new_in >= prev_in`.
"""

import re
from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools import FunctionTool, ToolContext
from google.genai import types
from opentelemetry import trace

from ...shared.session_state import APPLIED_PLAN_STATE_KEY, STAGED_PLAN_STATE_KEY
from ...shared.skill_protocol import (
    SKILL_FEATURES,
    SKILL_PROTOCOL_START,
    get_skill_instructions,
    list_loaded_skill_names,
    protocol_block,
)
from ..model_config import COACH_THINKING_LEVEL, is_skill_protocol_message

__all__ = ["SKILL_FEATURES", "SKILL_PROTOCOL_START", "get_skill_instructions", "list_loaded_skill_names"]

PLAN_BUILDER_SKILL = "plan-builder"

DEFAULT_THINKING = types.ThinkingConfig(
    thinking_level=types.ThinkingLevel[COACH_THINKING_LEVEL],
    include_thoughts=True,
)

# Transient (tail) rubrics; report rubrics travel inside their tool results instead.
_TOOL_TO_SKILL = {
    "fetch_nutrition_context": "nutrition-planner",
    "lookup_shoes": "shoe-advisor",
}
_TERMINAL_STAGE_TOOLS = frozenset({"stage_workout_changes", "stage_training_plan"})
_PLAN_BUILDER_TOOLS = frozenset({"fetch_plan_context", "apply_training_plan", "stage_plan_deletion"})
_PLAN_TURN_RE = re.compile(r"\b(plans?|block|build|restage|staged?|week\s*\d+)\b", re.IGNORECASE)

# Python-only parameters used by direct callers / quick actions / tests, omitted from LLM JSON schemas.
_HIDDEN_PARAMS: dict[str, frozenset[str]] = {
    "analyze_workout": frozenset({"include_weather", "include_recovery"}),
    "fetch_checkin_data": frozenset({"refresh_analysis_cache"}),
    "fetch_plan_audit_data": frozenset({"weeks_forward", "weeks_back"}),
    "apply_staged_changes": frozenset({"staged_id"}),
}
_SCHEMA_MAP_KEYS = frozenset({"properties", "$defs", "definitions"})
_SCHEMA_LIST_KEYS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})


class InternalTool(FunctionTool):
    """Executable via `tools_dict` for UI `QuickAction` dispatches; emits zero LLM schema declarations."""

    async def process_llm_request(self, *, tool_context: ToolContext, llm_request: LlmRequest) -> None:
        llm_request.tools_dict[self.name] = self


# ------------------------------------------------------------------------------
# Static tool-declaration cleanup
# ------------------------------------------------------------------------------

_NULL_SCHEMA = {"type": "null"}


def _clean_json_schema(node: Any) -> Any:
    """Drops Pydantic noise: `title`, empty defaults and `Optional`'s `| null` branch.

    Optional parameters are already expressed by being absent from `required`, so `anyOf: [X, null]`
    collapses to `X` and the Vertex AI form `nullable: true` is dropped (~18-30 chars per optional
    parameter on every call).
    """
    if isinstance(node, list):
        return [_clean_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    any_of = node.get("anyOf")
    if isinstance(any_of, list) and _NULL_SCHEMA in any_of:
        rest = [s for s in any_of if s != _NULL_SCHEMA]
        if len(rest) == 1 and isinstance(rest[0], dict):
            merged = {**{k: v for k, v in node.items() if k != "anyOf"}, **rest[0]}
            return _clean_json_schema(merged)
    cleaned: dict[str, Any] = {}
    for k, v in node.items():
        if k == "title" or (k == "default" and v in (None, "")) or (k == "nullable" and v is True):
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


def _is_runner_message(content: types.Content) -> bool:
    return (
        content.role == "user"
        and not is_skill_protocol_message(content)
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
    if not isinstance(staged, dict) or staged.get("mode") == "delete":
        return None
    staged_id = staged.get("staged_id")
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


def _is_plan_builder_turn(runner_message: Optional[types.Content], active_resps: list) -> bool:
    """The runner's latest message is about the plan, or the active step ran a plan-builder tool."""
    if any(r.name in _PLAN_BUILDER_TOOLS for r in active_resps):
        return True
    text = " ".join(p.text or "" for p in (runner_message.parts or [])) if runner_message else ""
    return bool(_PLAN_TURN_RE.search(text))


def inject_active_skill_protocol(
    callback_context: Optional[CallbackContext], llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Attaches the active step's nutrition / shoe / plan-builder rubric transiently at the tail."""
    contents = llm_request.contents or []
    if not contents:
        return None
    state = callback_context.state if callback_context is not None else None
    turn_start = max((i for i, c in enumerate(contents) if _is_runner_message(c)), default=-1)
    active_slice = contents[turn_start + 1 :]
    if any(SKILL_PROTOCOL_START in (p.text or "") for c in active_slice for p in (c.parts or [])):
        return None

    active_resps = [
        p.function_response
        for c in active_slice
        for p in (c.parts or [])
        if p.function_response and p.function_response.name
    ]
    if any(r.name in _TERMINAL_STAGE_TOOLS for r in active_resps):
        return None

    for resp in reversed(active_resps):
        text = _response_text(resp)
        if not text or text.startswith("Error"):
            continue
        if SKILL_PROTOCOL_START in text:
            return None  # the latest report rubric came back with its tool result
        if resp.name in _TOOL_TO_SKILL:
            skill_name = _TOOL_TO_SKILL[resp.name]
            body = get_skill_instructions(skill_name)
            if body:
                _append_transient(llm_request, protocol_block(skill_name, body))
            return None

    # Plan-builder: while PLAN CONTEXT is active, or for plan-related turns with an unapplied staged plan
    # (e.g. revisions after compaction dropped the context) — never just because an old staged plan exists.
    staged_id = unapplied_staged_plan_id(state)
    runner_message = contents[turn_start] if turn_start >= 0 else None
    if not (
        has_active_plan_context(contents)
        or (staged_id and _is_plan_builder_turn(runner_message, active_resps))
    ):
        return None
    body = get_skill_instructions(PLAN_BUILDER_SKILL)
    if not body:
        return None
    if staged_id and not _staged_id_in_contents(contents, staged_id):
        body = f'{body}\n\n[Active unapplied staged plan: staged_id="{staged_id}"]'
    _append_transient(llm_request, protocol_block(PLAN_BUILDER_SKILL, body))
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
