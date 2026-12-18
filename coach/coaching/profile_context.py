"""Runner-profile guard for the coaching agent.

`build_coach_instruction` (the agent's InstructionProvider) puts `<runner_profile>` into
`system_instruction` on every model call. ADK runs instruction processors before
`before_model_callback`s, so when the profile is missing from state `ensure_profile_context`
reloads it and appends the block once to this request only; with no profile it returns a fixed reply.
"""

import logging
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
from .instruction import build_profile_context

logger = logging.getLogger(__name__)


async def _reload_profile(callback_context: CallbackContext) -> Optional[dict]:
    email = caller_email(callback_context.state)
    if not email:
        return None
    try:
        found = await find_profile_by_email(email)
        return await activate_profile(callback_context, *found) if found else None
    except Exception:
        logger.exception("Failed to reload the runner profile (email lookup)")
        return None


async def ensure_profile_context(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """before_model_callback: guarantees the runner profile is in the prompt exactly once."""
    if callback_context.state.get("user_profile"):
        return None  # already rendered by `build_coach_instruction`
    logger.warning("user_profile missing from state at model call; reloading from Firestore")
    profile = await _reload_profile(callback_context)
    if not profile:
        return LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=PROFILE_UNAVAILABLE_MESSAGE)])
        )
    llm_request.append_instructions([build_profile_context(profile, get_today_date())])
    return None
