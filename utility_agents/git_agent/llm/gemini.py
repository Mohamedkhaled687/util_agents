"""Gemini-backed `TextGenerator` (default: gemini-2.5-flash via Google AI Studio)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from ...common.event_loop import PerLoop
from ..core.messages import MessageContext, TextGenerator
from .prompts import PROMPT, render_context
from .schema import PublishDraft
from .settings import DEFAULT_MODEL, LlmSettings

logger = logging.getLogger(__name__)

__all__ = ["DEFAULT_MODEL", "LlmSettings", "make_gemini_text_generator", "make_text_generator"]


def make_text_generator(settings: LlmSettings | None = None) -> TextGenerator | None:
    """Build the generator for the configured provider, or None (templates only)."""
    settings = settings or LlmSettings.from_env()
    if not settings.enabled:
        return None
    if settings.provider == "gemini":
        return make_gemini_text_generator(settings)
    logger.warning("LLM provider %r is not supported by the Git Agent; commit and PR texts will use templates", settings.provider)
    return None


def make_gemini_text_generator(
    settings: LlmSettings | None = None, *, llm: BaseChatModel | None = None
) -> TextGenerator | None:
    """Return a generator for `GitAgent(text_generator=...)`, or None (templates only) when disabled or keyless.

    The Gemini client is built once per event loop; a client reused across loops fails with "Event loop is closed".
    """
    settings = settings or LlmSettings.from_env()
    build: Callable[[], Runnable[dict[str, str], Any]]
    if llm is not None:
        injected = llm
        build = lambda: PROMPT | injected.with_structured_output(PublishDraft)  # noqa: E731
    else:
        if not settings.enabled:
            return None
        key = settings.api_key()
        if key is None:
            logger.warning("%s is not set; commit and PR texts will use templates", settings.api_key_env)
            return None
        from langchain_google_genai import ChatGoogleGenerativeAI

        def model(name: str, api_key: str) -> BaseChatModel:
            return ChatGoogleGenerativeAI(
                model=name,
                google_api_key=api_key,
                temperature=settings.temperature,
                timeout=settings.timeout_s,
                max_retries=settings.max_retries,
                thinking_budget=settings.thinking_budget,
            )

        fallback_key = settings.fallback_api_key()

        def build() -> Runnable[dict[str, str], Any]:
            chain = PROMPT | model(settings.model, key).with_structured_output(PublishDraft)
            if fallback_key:
                backup = model(settings.fallback_model or settings.model, fallback_key)
                chain = chain.with_fallbacks([PROMPT | backup.with_structured_output(PublishDraft)])
            return chain

    chains = PerLoop(build)

    async def generate(ctx: MessageContext) -> Mapping[str, Any]:
        draft = await chains.get().ainvoke({"context": render_context(ctx)})
        return draft.model_dump() if isinstance(draft, BaseModel) else draft

    return generate
