import asyncio
import logging
import os
from typing import AsyncGenerator

from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from google.genai.errors import ClientError
from opentelemetry import trace

logger = logging.getLogger(__name__)

# Set in .env (agents-cli passes it to the Agent Runtime); the defaults only serve tests and local runs.
COACH_MODEL = os.getenv("COACH_MODEL", "gemini-4-argon")
COACH_THINKING_LEVEL = os.getenv("COACH_THINKING_LEVEL", "MEDIUM").upper()
COACH_FALLBACK_MODEL = os.getenv("COACH_FALLBACK_MODEL", "gemini-4-hydrogen")
ONBOARDING_MODEL = os.getenv("ONBOARDING_MODEL", "gemini-3.1-flash-lite")

# Pre-first-chunk (TTFC) failover guards against Vertex AI EU capacity queue stalls (empirical max normal:
# 14.0s on turn-start routing calls, 33.1s on post-tool synthesis calls; queue stalls hang 55s-218s).
COACH_ROUTING_TTFC_TIMEOUT_S = float(os.getenv("COACH_ROUTING_TTFC_TIMEOUT_S", "18"))
COACH_SYNTHESIS_TTFC_TIMEOUT_S = float(os.getenv("COACH_SYNTHESIS_TTFC_TIMEOUT_S", "40"))

# Retry 429s once at the model call so tool side effects are never replayed (2 attempts = 1 retry).
MODEL_RETRY_OPTIONS = types.HttpRetryOptions(
    attempts=2, initial_delay=2, exp_base=4, http_status_codes=[429]
)
# Documented Gemini escape hatch: cross-model history cannot validate another model's signatures.
SKIP_SIGNATURE = b"skip_thought_signature_validator"
# Shared prefix for transient skill rubrics attached after tool responses (`coach/coaching/model_callbacks.py`).
SKILL_PROTOCOL_START = "<skill_protocol"


def _is_transient_skill_message(content: types.Content) -> bool:
    parts = content.parts or []
    return (
        content.role == "user"
        and bool(parts)
        and all(p.function_response is None for p in parts)
        and any((p.text or "").lstrip().startswith(SKILL_PROTOCOL_START) for p in parts)
    )


def _has_function_response(llm_request: LlmRequest) -> bool:
    for content in reversed(llm_request.contents or []):
        if _is_transient_skill_message(content):
            continue
        return any(p.function_response is not None for p in (content.parts or []))
    return False


def _normalize_fallback_response(response: LlmResponse) -> LlmResponse:
    """Rewrites fallback model signatures so subsequent primary-model turns never fail validation."""
    if response.content and response.content.parts:
        for part in response.content.parts:
            part.thought_signature = SKIP_SIGNATURE if part.function_call else None
    return response


class FallbackGemini(Gemini):
    """Gemini that fails over to `fallback_model` (MEDIUM thinking) on HTTP 429 or TTFC queue stalls."""

    fallback_model: str
    routing_ttfc_timeout_s: float = COACH_ROUTING_TTFC_TIMEOUT_S
    synthesis_ttfc_timeout_s: float = COACH_SYNTHESIS_TTFC_TIMEOUT_S

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        timeout_s = (
            self.synthesis_ttfc_timeout_s
            if _has_function_response(llm_request)
            else self.routing_ttfc_timeout_s
        )
        gen = super().generate_content_async(llm_request, stream)
        fallback_reason: str | None = None
        try:
            first = await asyncio.wait_for(gen.__anext__(), timeout=timeout_s)
        except StopAsyncIteration:
            return
        except TimeoutError:
            fallback_reason = "ttfc_timeout"
            logger.warning(
                "Primary model %s exceeded TTFC timeout (%.1fs); failing over to %s",
                self.model,
                timeout_s,
                self.fallback_model,
            )
            await gen.aclose()
        except ClientError as e:
            await gen.aclose()
            if e.code != 429:
                raise
            fallback_reason = "http_429"
            logger.warning(
                "Primary model %s returned 429; failing over to %s",
                self.model,
                self.fallback_model,
            )
        except BaseException:
            await gen.aclose()
            raise
        else:
            try:
                yield first
                async for response in gen:
                    yield response
            finally:
                await gen.aclose()
            return

        span = trace.get_current_span()
        span.set_attribute("coach.fallback", self.fallback_model)
        span.set_attribute("coach.fallback_reason", fallback_reason)
        async for response in super().generate_content_async(
            fallback_request(llm_request, self.fallback_model), stream
        ):
            yield _normalize_fallback_response(response)


def fallback_request(llm_request: LlmRequest, model: str) -> LlmRequest:
    request = llm_request.model_copy(deep=True)
    request.model = model
    request.config = request.config or types.GenerateContentConfig()
    request.config.thinking_config = types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM)
    for content in request.contents or []:
        for part in content.parts or []:
            part.thought_signature = SKIP_SIGNATURE if part.function_call else None
    return request


def build_model(name: str) -> Gemini:
    return Gemini(model=name, retry_options=MODEL_RETRY_OPTIONS)


def build_coach_model() -> Gemini:
    return FallbackGemini(
        model=COACH_MODEL,
        fallback_model=COACH_FALLBACK_MODEL,
        retry_options=MODEL_RETRY_OPTIONS,
    )
