"""Gemini-backed narrator. The Confluence Agent owns its LLM settings (`AFRP_CONFLUENCE_LLM_*`, then `AFRP_LLM_*`)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from ...common.event_loop import PerLoop
from ..core.narrative import Narrator
from ..core.state import DocKind
from .prompts import PROMPTS
from .schema import DesignNarrative, RecordNarrative
from .settings import LlmSettings

logger = logging.getLogger(__name__)

SCHEMAS: dict[DocKind, type[BaseModel]] = {"design": DesignNarrative, "record": RecordNarrative}


def make_narrator(settings: LlmSettings | None = None) -> Narrator | None:
    """Build the narrator for the configured provider, or None (templates only)."""
    settings = settings or LlmSettings.from_env()
    if not settings.enabled:
        return None
    if settings.provider == "gemini":
        return make_gemini_narrator(settings)
    logger.warning("LLM provider %r is not supported by the Confluence Agent; pages will use templates", settings.provider)
    return None


def make_gemini_narrator(settings: LlmSettings | None = None, *, llm: BaseChatModel | None = None) -> Narrator | None:
    """Return a narrator for `ConfluenceAgent(narrator=...)`, or None (templates only) when disabled or keyless.

    The Gemini client is built once per event loop: publish_design and publish_record may run in different loops
    (separate graph invocations), and a client reused across loops fails with "Event loop is closed".
    """
    settings = settings or LlmSettings.from_env()
    build: Callable[[], dict[DocKind, Runnable[dict[str, str], Any]]]
    if llm is not None:
        injected = llm

        def build() -> dict[DocKind, Runnable[dict[str, str], Any]]:
            return {kind: PROMPTS[kind] | injected.with_structured_output(schema) for kind, schema in SCHEMAS.items()}

    else:
        if not settings.enabled:
            return None
        key = settings.api_key()
        if key is None:
            logger.warning("%s is not set; Confluence narrative will use templates", settings.api_key_env)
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

        def build() -> dict[DocKind, Runnable[dict[str, str], Any]]:
            primary = model(settings.model, key)
            backup = model(settings.fallback_model or settings.model, fallback_key) if fallback_key else None
            chains: dict[DocKind, Runnable[dict[str, str], Any]] = {}
            for kind, schema in SCHEMAS.items():
                chain = PROMPTS[kind] | primary.with_structured_output(schema)
                if backup is not None:
                    chain = chain.with_fallbacks([PROMPTS[kind] | backup.with_structured_output(schema)])
                chains[kind] = chain
            return chains

    chains = PerLoop(build)

    async def narrate(kind: DocKind, context: str) -> Mapping[str, Any]:
        draft = await chains.get()[kind].ainvoke({"context": context})
        return draft.model_dump() if isinstance(draft, BaseModel) else draft

    return narrate
