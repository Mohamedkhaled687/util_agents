"""Optional LLM text generator for commit messages and PR text. The provider is chosen per agent (`LlmSettings`)."""

from .gemini import make_gemini_text_generator, make_text_generator
from .prompts import PROMPT, SYSTEM_PROMPT, render_context
from .schema import CommitDraft, PublishDraft
from .settings import DEFAULT_MODEL, DEFAULT_PROVIDER, LlmSettings

__all__ = [
    "DEFAULT_MODEL",
    "DEFAULT_PROVIDER",
    "PROMPT",
    "SYSTEM_PROMPT",
    "CommitDraft",
    "LlmSettings",
    "PublishDraft",
    "make_gemini_text_generator",
    "make_text_generator",
    "render_context",
]
