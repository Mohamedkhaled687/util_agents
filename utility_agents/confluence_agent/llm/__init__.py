"""Optional LLM narrator for the prose fields of both Confluence pages. The provider is chosen per agent."""

from .narrator import SCHEMAS, make_gemini_narrator, make_narrator
from .prompts import DESIGN_SYSTEM_PROMPT, PROMPTS, RECORD_SYSTEM_PROMPT, render_design_context, render_record_context
from .schema import DesignNarrative, RecordNarrative
from .settings import LlmSettings

__all__ = [
    "DESIGN_SYSTEM_PROMPT",
    "PROMPTS",
    "RECORD_SYSTEM_PROMPT",
    "SCHEMAS",
    "DesignNarrative",
    "LlmSettings",
    "RecordNarrative",
    "make_gemini_narrator",
    "make_narrator",
    "render_design_context",
    "render_record_context",
]
