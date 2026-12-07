"""Scrub secrets from free text before it reaches an LLM, a pull request or a Confluence page."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

MASK = "[REDACTED]"

# (pattern, replacement); replacements keep the non-secret prefix so the text stays readable.
_BUILTIN: tuple[tuple[str, str], ...] = (
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----", MASK),
    (r"\bgithub_pat_[A-Za-z0-9_]{20,}", MASK),
    (r"\bgh[pousr]_[A-Za-z0-9]{20,}", MASK),
    (r"\bATATT[A-Za-z0-9_\-=]{20,}", MASK),
    (r"\bAKIA[0-9A-Z]{16}\b", MASK),
    (r"\bAIza[0-9A-Za-z_\-]{35}", MASK),
    (r"\bxox[abprs]-[A-Za-z0-9-]{10,}", MASK),
    (r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", MASK),
    (r"(?i)\b(authorization\s*[:=]\s*)((?:bearer|basic|token)\s+)?[^\s,;]+", rf"\1\2{MASK}"),
    (
        r"\b(Bearer|Basic)(\s+)(?:(?=[A-Za-z0-9._~+/=-]*[0-9._~+/=-])[A-Za-z0-9._~+/=-]{8,}|[A-Za-z0-9._~+/=-]{16,})",
        rf"\1\2{MASK}",
    ),
    (r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@", rf"\1{MASK}@"),
    (
        r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|client[_-]?secret)\b"
        r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        rf"\1\2{MASK}",
    ),
)


class Redactor:
    def __init__(self, extra_patterns: Iterable[str] = ()) -> None:
        rules = [(re.compile(p), r) for p, r in _BUILTIN]
        rules += [(re.compile(p), MASK) for p in extra_patterns]
        self._rules = tuple(rules)

    def __call__(self, text: str) -> str:
        for pattern, replacement in self._rules:
            text = pattern.sub(replacement, text)
        return text

    def deep(self, value: Any) -> Any:
        """Redact every string inside nested mappings/sequences; other values pass through."""
        if isinstance(value, str):
            return self(value)
        if isinstance(value, Mapping):
            return {key: self.deep(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.deep(item) for item in value]
        return value
