import asyncio
import logging
import os
from typing import AsyncGenerator, cast

from google.adk.models.google_llm import Gemini
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from google.genai.errors import ClientError
from opentelemetry import trace

from ..integrations import config

logger = logging.getLogger(__name__)

# Set in .env (agents-cli passes it to the Agent Runtime); the defaults only serve tests and local runs.
COACH_MODEL = config.coach_model()
COACH_THINKING_LEVEL = os.getenv("COACH_THINKING_LEVEL", "MEDIUM").upper()
COACH_FALLBACK_MODEL = config.coach_fallback_model()
COACH_FALLBACK_THINKING_LEVEL = os.getenv("COACH_FALLBACK_THINKING_LEVEL", "MEDIUM").upper()
ONBOARDING_MODEL = config.onboarding_model()

# Pre-first-chunk (TTFC) hedge delays guard against Vertex AI capacity queue stalls (55s-218s) without
# cutting off normal slow Argon EU calls (up to ~35s, often cache hits) or losing prefix-cache warmth.
# Because the fallback emits its first chunk in ~1.5-5s, Argon gets ~27-30s turn-start / ~37-40s synthesis.
COACH_ROUTING_TTFC_TIMEOUT_S = float(os.getenv("COACH_ROUTING_TTFC_TIMEOUT_S", "25"))
COACH_SYNTHESIS_TTFC_TIMEOUT_S = float(os.getenv("COACH_SYNTHESIS_TTFC_TIMEOUT_S", "35"))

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


def _is_synthesis_request(llm_request: LlmRequest) -> bool:
    """True for post-tool synthesis and active skill-protocol turns (e.g. plan-builder revisions)."""
    contents = llm_request.contents or []
    if not contents:
        return False
    last = contents[-1]
    return _is_transient_skill_message(last) or any(
        p.function_response is not None for p in (last.parts or [])
    )


def _normalize_fallback_response(response: LlmResponse) -> LlmResponse:
    """Rewrites fallback model signatures so subsequent primary-model turns never fail validation."""
    if response.content and response.content.parts:
        for part in response.content.parts:
            part.thought_signature = SKIP_SIGNATURE if part.function_call else None
    return response


_ITEM = "item"
_DONE = "done"
_ERR = "err"


def _is_429(exc: object) -> bool:
    return isinstance(exc, ClientError) and exc.code == 429


class _StreamRunner:
    """Drains one async generator inside a single Task so OTel contextvar tokens detach safely."""

    def __init__(self, gen: AsyncGenerator[LlmResponse, None]) -> None:
        self.first: asyncio.Future[tuple[str, object]] = asyncio.get_running_loop().create_future()
        self.rest: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
        self._cancelled = False
        self.task = asyncio.create_task(self._pump(gen))

    def _emit(self, event: tuple[str, object]) -> None:
        if not self.first.done():
            self.first.set_result(event)
        else:
            self.rest.put_nowait(event)

    async def _pump(self, gen: AsyncGenerator[LlmResponse, None]) -> None:
        try:
            async for item in gen:
                self._emit((_ITEM, item))
            self._emit((_DONE, None))
        except asyncio.CancelledError as exc:
            if not self._cancelled:
                self._emit((_ERR, exc))
            raise
        except BaseException as exc:
            self._emit((_ERR, exc))
        finally:
            await gen.aclose()

    async def cancel(self) -> None:
        self._cancelled = True
        if not self.task.done():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


async def _drain(
    runner: _StreamRunner, first_item: LlmResponse, *, normalize: bool
) -> AsyncGenerator[LlmResponse, None]:
    yield _normalize_fallback_response(first_item) if normalize else first_item
    while True:
        kind, payload = await runner.rest.get()
        if kind == _ITEM:
            item = cast(LlmResponse, payload)
            yield _normalize_fallback_response(item) if normalize else item
        elif kind == _DONE:
            return
        else:
            raise cast(BaseException, payload)


class FallbackGemini(Gemini):
    """Gemini that hedges with `fallback_model` on TTFC queue stalls and fails over on HTTP 429."""

    fallback_model: str
    fallback_thinking_level: str = COACH_FALLBACK_THINKING_LEVEL
    routing_ttfc_timeout_s: float = COACH_ROUTING_TTFC_TIMEOUT_S
    synthesis_ttfc_timeout_s: float = COACH_SYNTHESIS_TTFC_TIMEOUT_S

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        span = trace.get_current_span()
        same_model = self.fallback_model == (llm_request.model or self.model)
        timeout_s = (
            self.synthesis_ttfc_timeout_s
            if _is_synthesis_request(llm_request)
            else self.routing_ttfc_timeout_s
        )

        def start_fallback() -> _StreamRunner:
            req = fallback_request(
                llm_request,
                self.fallback_model,
                # Keep the primary thinking_level on same-model hedges so Gemini 4's token-0 prefix cache stays intact.
                thinking_level=None if same_model else self.fallback_thinking_level,
                strip_signatures=not same_model,
            )
            return _StreamRunner(super(FallbackGemini, self).generate_content_async(req, stream))

        primary = _StreamRunner(super().generate_content_async(llm_request, stream))
        fallback: _StreamRunner | None = None
        try:
            await asyncio.wait({primary.first}, timeout=timeout_s)

            if primary.first.done():
                p_kind, p_val = primary.first.result()
                if p_kind == _ITEM:
                    winner, first_item, use_fallback = primary, p_val, False
                elif p_kind == _DONE:
                    return
                elif _is_429(p_val) and not same_model:
                    await primary.cancel()
                    logger.warning(
                        "Primary model %s returned 429; failing over to %s",
                        self.model,
                        self.fallback_model,
                    )
                    span.set_attribute("coach.fallback", self.fallback_model)
                    span.set_attribute("coach.fallback_reason", "http_429")
                    fallback = start_fallback()
                    f_kind, f_val = await fallback.first
                    if f_kind == _ERR:
                        raise cast(BaseException, f_val)
                    if f_kind == _DONE:
                        return
                    winner, first_item, use_fallback = fallback, f_val, True
                else:
                    raise cast(BaseException, p_val)
            else:
                span.set_attribute("coach.hedged", True)
                logger.warning(
                    "Primary model %s exceeded TTFC hedge delay (%.1fs); hedging with %s",
                    self.model,
                    timeout_s,
                    self.fallback_model,
                )
                fallback = start_fallback()
                await asyncio.wait(
                    {primary.first, fallback.first},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if primary.first.done():
                    p_kind, p_val = primary.first.result()
                    if p_kind == _ITEM:
                        await fallback.cancel()
                        span.set_attribute("coach.hedge_winner", "primary")
                        winner, first_item, use_fallback = primary, p_val, False
                    elif p_kind == _DONE:
                        await fallback.cancel()
                        span.set_attribute("coach.hedge_winner", "primary")
                        return
                    elif _is_429(p_val) and not same_model:
                        await primary.cancel()
                        logger.warning(
                            "Primary model %s returned 429 during hedge; awaiting %s",
                            self.model,
                            self.fallback_model,
                        )
                        span.set_attribute("coach.hedge_winner", "fallback")
                        span.set_attribute("coach.fallback", self.fallback_model)
                        span.set_attribute("coach.fallback_reason", "http_429")
                        f_kind, f_val = await fallback.first
                        if f_kind == _ERR:
                            raise cast(BaseException, f_val)
                        if f_kind == _DONE:
                            return
                        winner, first_item, use_fallback = fallback, f_val, True
                    else:
                        await fallback.cancel()
                        raise cast(BaseException, p_val)
                else:
                    f_kind, f_val = fallback.first.result()
                    if f_kind == _ITEM:
                        await primary.cancel()
                        span.set_attribute("coach.hedge_winner", "fallback")
                        span.set_attribute("coach.fallback", self.fallback_model)
                        span.set_attribute("coach.fallback_reason", "ttfc_timeout")
                        winner, first_item, use_fallback = fallback, f_val, True
                    else:
                        await fallback.cancel()
                        if f_kind == _ERR:
                            logger.warning(
                                "Hedged fallback model %s failed (%s); waiting for primary %s",
                                self.fallback_model,
                                f_val,
                                self.model,
                            )
                        else:
                            logger.warning(
                                "Hedged fallback model %s returned empty stream; waiting for primary %s",
                                self.fallback_model,
                                self.model,
                            )
                        p_kind, p_val = await primary.first
                        if p_kind == _ERR:
                            raise cast(BaseException, p_val)
                        span.set_attribute("coach.hedge_winner", "primary")
                        if p_kind == _DONE:
                            return
                        winner, first_item, use_fallback = primary, p_val, False

            normalize = use_fallback and not same_model
            async for response in _drain(winner, cast(LlmResponse, first_item), normalize=normalize):
                yield response
        finally:
            runners = (primary,) if fallback is None else (primary, fallback)
            await asyncio.gather(*(r.cancel() for r in runners), return_exceptions=True)


def fallback_request(
    llm_request: LlmRequest,
    model: str,
    *,
    thinking_level: str | None = COACH_FALLBACK_THINKING_LEVEL,
    strip_signatures: bool = True,
) -> LlmRequest:
    request = llm_request.model_copy(deep=True)
    request.model = model
    request.config = request.config or types.GenerateContentConfig()
    if thinking_level is not None:
        request.config.thinking_config = types.ThinkingConfig(
            thinking_level=types.ThinkingLevel[thinking_level.upper()],
            include_thoughts=True,
        )
    if strip_signatures:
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
        fallback_thinking_level=COACH_FALLBACK_THINKING_LEVEL,
        retry_options=MODEL_RETRY_OPTIONS,
    )
