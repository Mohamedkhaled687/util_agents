"""Validate LLM narrative per field and fall back to templates field by field."""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urlsplit

from .state import DocKind, NarrativeSource

logger = logging.getLogger(__name__)

Narrator = Callable[[DocKind, str], Awaitable[Mapping[str, Any]]]

FIELD_LIMITS: dict[DocKind, dict[str, int]] = {
    "design": {"problem_summary": 1200, "root_cause_explanation": 2500, "plan_rationale": 1500},
    "record": {"recap_paragraph": 1200, "patch_rationale": 1500, "outcome_summary": 1000},
}

# Only tag-shaped text ("<b>", "</p>", "<!-- -->"); "a < b > c" in prose is escaped instead of deleted.
_TAG = re.compile(r"</?[A-Za-z!][^<>\n]*>")
# Single-line inline code spans, never opened by an escaped backtick. Markdown shows their content literally, so
# they are kept verbatim (C++ templates survive). Stricter than CommonMark on purpose: whatever this calls a code
# span, a Markdown parser does too, so raw HTML can never hide behind a mis-detected span.
_CODE_SPAN = re.compile(r"(?<![\\`])(`+)(?!`)([^\n]+?)(?<!`)\1(?!`)")
_MD_LINK = re.compile(r"\[([^\]\n]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_BARE_URL = re.compile(r"(?<![(\[])\bhttps?://[^\s)\]]+")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def allowed_hosts(*urls: str) -> frozenset[str]:
    return frozenset(h for h in ((urlsplit(u).hostname or "").lower() for u in urls if u) if h)


def sanitize(text: Any, limit: int, hosts: frozenset[str]) -> str | None:
    """Return safe Markdown prose, or None when the field must fall back to the template."""
    if not isinstance(text, str):
        return None
    text = _CONTROL.sub("", text).strip()
    if not text or len(text) > limit:
        return None
    text = _HEADING.sub("", text)

    def keep_link(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        host = (urlsplit(url).hostname or "").lower()
        return match.group(0) if url.startswith(("https://", "http://")) and host in hosts else label

    def keep_bare(match: re.Match[str]) -> str:
        host = (urlsplit(match.group(0)).hostname or "").lower()
        return match.group(0) if host in hosts else "[link removed]"

    # Links are vetted on the whole text first, so a code span inside a link label cannot hide a foreign URL.
    text = _MD_LINK.sub(keep_link, text)
    text = _BARE_URL.sub(keep_bare, text)
    pieces: list[str] = []
    last = 0
    for match in _CODE_SPAN.finditer(text):
        pieces.append(_escape_prose(text[last : match.start()]))
        pieces.append(match.group(0).replace("]]>", "]]\u200b>"))  # same CDATA guard as render.common.fence
        last = match.end()
    pieces.append(_escape_prose(text[last:]))
    text = "".join(pieces).strip()
    return text or None


def _escape_prose(text: str) -> str:
    """Prose outside code spans: tags dropped, everything else HTML-escaped."""
    return html.escape(_TAG.sub("", text), quote=False)


def merge(kind: DocKind, raw: Any, templates: Mapping[str, str], hosts: frozenset[str]) -> tuple[dict[str, str], int]:
    """Field-wise merge of LLM output over templates; returns (narrative, number of LLM fields kept)."""
    source = raw if isinstance(raw, Mapping) else {}
    narrative: dict[str, str] = {}
    kept = 0
    for name, limit in FIELD_LIMITS[kind].items():
        clean = sanitize(source.get(name), limit, hosts)
        if clean is None:
            narrative[name] = templates[name]
        else:
            narrative[name] = clean
            kept += 1
    return narrative, kept


async def compose(
    kind: DocKind,
    context: str,
    templates: Mapping[str, str],
    narrator: Narrator | None,
    hosts: Iterable[str] = (),
) -> tuple[dict[str, str], NarrativeSource, list[str]]:
    """One LLM call, retried once when it fails or yields no usable field. Never raises."""
    hosts = frozenset(hosts)
    if narrator is None:
        return dict(templates), "template", []
    total = len(FIELD_LIMITS[kind])
    narrative, kept = dict(templates), 0
    for attempt in (1, 2):
        try:
            raw = await narrator(kind, context)
        except Exception as exc:  # noqa: BLE001 - any model/transport failure degrades to templates
            logger.warning("%s narrative attempt %d failed: %s", kind, attempt, exc)
            continue
        narrative, kept = merge(kind, raw, templates, hosts)
        if kept:
            break
    if kept == total:
        return narrative, "llm", []
    if kept:
        return narrative, "mixed", [f"{total - kept} narrative field(s) used the template fallback"]
    return narrative, "template", ["narrative written by template fallback: the LLM step failed"]
