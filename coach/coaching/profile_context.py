"""Runner-profile context for the coaching agent.

`ensure_profile_context` injects `<runner_profile>` into `system_instruction` once per model call
(never stored in session history) and strips ADK's auto-injected agent identity boilerplate.
"""

import logging
import re
from typing import Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from ...shared.dates import get_today_date
from ..profile_lookup import (
    PROFILE_UNAVAILABLE_MESSAGE,
    activate_profile,
    caller_email,
    find_profile_by_email,
)
from .instruction import PROFILE_CONTEXT_END, PROFILE_CONTEXT_START, build_profile_context

logger = logging.getLogger(__name__)

_SKILL_CATALOG_END = "</available_skills>"
_PROFILE_BLOCK_RE = re.compile(
    rf"\n*{re.escape(PROFILE_CONTEXT_START)}.*?{re.escape(PROFILE_CONTEXT_END)}", re.DOTALL
)
_ADK_IDENTITY_RE = re.compile(
    r'\n*You are an agent\. Your internal name is "coaching_agent"\.'
    r'(?: The description about you is "[^"]*?"\.)?'
)


def inject_profile_context(llm_request: LlmRequest, block: str) -> None:
    """Puts `block` in `system_instruction` exactly once."""
    llm_request.config = llm_request.config or types.GenerateContentConfig()
    current = llm_request.config.system_instruction
    if current is not None and not isinstance(current, str):
        logger.warning("Unexpected system_instruction type %s; appending profile block", type(current))
        llm_request.append_instructions([block])
        return
    base = _ADK_IDENTITY_RE.sub("", _PROFILE_BLOCK_RE.sub("", current or "")).rstrip()
    if _SKILL_CATALOG_END in base:
        head, tail = base.split(_SKILL_CATALOG_END, 1)
        tail = tail.strip()
        prefix = f"{head}{_SKILL_CATALOG_END}\n\n{block}"
        llm_request.config.system_instruction = f"{prefix}\n\n{tail}" if tail else prefix
        return
    llm_request.config.system_instruction = f"{base}\n\n{block}" if base else block


async def _reload_profile(callback_context: CallbackContext) -> Optional[dict]:
    email = caller_email(callback_context.state)
    if not email:
        return None
    try:
        found = await find_profile_by_email(email)
        return await activate_profile(callback_context, *found) if found else None
    except Exception:
        logger.exception("Failed to reload the runner profile for %s", email)
        return None


async def ensure_profile_context(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: guarantees the runner profile is in the prompt exactly once."""
    profile = callback_context.state.get("user_profile")
    if not profile:
        logger.warning("user_profile missing from state at model call; reloading from Firestore")
        profile = await _reload_profile(callback_context)
    if not profile:
        return LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=PROFILE_UNAVAILABLE_MESSAGE)])
        )
    inject_profile_context(llm_request, build_profile_context(profile, get_today_date()))
    return None
