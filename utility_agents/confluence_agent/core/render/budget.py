"""Keep page bodies under a byte budget by degrading bulky sections first, never facts or links."""

from __future__ import annotations

import re
from collections.abc import Callable

from .common import LEVELS, Limits

TRUNCATION_NOTE = (
    "\n\n> **Truncated:** this page reached the size limit. "
    "See the linked pull request and CI run for the full details.\n"
)
_FENCE = re.compile(r"^(`{3,})")


def size(text: str) -> int:
    return len(text.encode("utf-8"))


def fit(render: Callable[[Limits], str], max_bytes: int) -> tuple[str, int]:
    """Return (body, level). Level == len(LEVELS) means the body was hard-truncated."""
    body = ""
    for level, limits in enumerate(LEVELS):
        body = render(limits)
        if size(body) <= max_bytes:
            return body, level
    return hard_truncate(body, max_bytes), len(LEVELS)


def hard_truncate(body: str, max_bytes: int) -> str:
    if size(body) <= max_bytes:
        return body
    budget = max(0, max_bytes - size(TRUNCATION_NOTE) - 16)
    cut = body.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    if "\n" in cut:
        cut = cut[: cut.rindex("\n")]
    open_fence: str | None = None
    for line in cut.splitlines():
        match = _FENCE.match(line)
        if not match:
            continue
        if open_fence is None:
            open_fence = match.group(1)
        elif line.strip() == open_fence:
            open_fence = None
    if open_fence:
        cut += f"\n{open_fence}"
    return cut + TRUNCATION_NOTE
