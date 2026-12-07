"""LLM settings owned by the Confluence Agent.

Each utility agent owns its model settings, so the Git Agent and the Confluence Agent can use different providers
(Gemini today; for example an OpenAI model later) without touching each other. Variables are read with the agent
prefix first, then the shared `AFRP_LLM_*` name, for example `AFRP_CONFLUENCE_LLM_MODEL` then `AFRP_LLM_MODEL`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_PROVIDER = "gemini"
DEFAULT_MODEL = "gemini-2.5-flash"
ENV_PREFIX = "AFRP_CONFLUENCE_LLM_"
SHARED_PREFIX = "AFRP_LLM_"
_DEFAULT_KEY_ENV = {"gemini": "GOOGLE_API_KEY"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True, slots=True)
class LlmSettings:
    enabled: bool = True
    provider: str = DEFAULT_PROVIDER
    model: str = DEFAULT_MODEL
    temperature: float = 0.2
    timeout_s: float = 30.0
    max_retries: int = 2
    # 0 disables "thinking" on Flash models; use None for models that cannot disable it (e.g. Pro).
    thinking_budget: int | None = 0
    api_key_env: str = "GOOGLE_API_KEY"
    # Optional second model tried when the primary fails (e.g. a paid key first, a free-tier key second).
    fallback_model: str | None = None
    fallback_api_key_env: str | None = None

    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) or None

    def fallback_api_key(self) -> str | None:
        if not self.fallback_api_key_env:
            return None
        return os.environ.get(self.fallback_api_key_env) or None

    @classmethod
    def from_env(cls, prefix: str = ENV_PREFIX) -> LlmSettings:
        def get(name: str, default: str = "") -> str:
            for key in (prefix + name, SHARED_PREFIX + name):
                if key in os.environ:
                    return os.environ[key].strip()
            return default

        provider = (get("PROVIDER") or DEFAULT_PROVIDER).lower()
        budget = get("THINKING_BUDGET", "0")
        return cls(
            enabled=get("ENABLED", "true").lower() not in _FALSE,
            provider=provider,
            model=get("MODEL") or DEFAULT_MODEL,
            temperature=float(get("TEMPERATURE") or 0.2),
            timeout_s=float(get("TIMEOUT_S") or 30),
            max_retries=int(get("MAX_RETRIES") or 2),
            thinking_budget=int(budget) if budget else None,
            api_key_env=get("API_KEY_ENV") or _DEFAULT_KEY_ENV.get(provider, "GOOGLE_API_KEY"),
            fallback_model=get("FALLBACK_MODEL") or None,
            fallback_api_key_env=get("FALLBACK_API_KEY_ENV") or None,
        )
