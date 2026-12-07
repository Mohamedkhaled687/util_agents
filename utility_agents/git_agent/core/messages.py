"""Commit-message and PR text. The LLM is optional; every field falls back to a deterministic template."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from ...common.redact import Redactor

logger = logging.getLogger(__name__)

SUBJECT_RE = re.compile(r"(fix|test)(\([a-z0-9_./-]+\))?: \S.{0,70}")
PR_TITLE_MAX = 120


@dataclass(frozen=True, slots=True)
class MessageContext:
    jira_key: str
    base_branch: str
    root_cause: str
    fix_paths: tuple[str, ...]
    test_paths: tuple[str, ...]
    gate_decision: str | None = None
    jira_url: str | None = None


@dataclass(frozen=True, slots=True)
class PublishTexts:
    fix_commit: str
    test_commit: str
    pr_title: str
    pr_body: str


# Expected output: {"fix": {"scope", "subject", "body"}, "test": {...}, "pr_title": str, "pr_summary": str}
TextGenerator = Callable[[MessageContext], Awaitable[Mapping[str, Any]]]


async def compose_texts(
    ctx: MessageContext, generator: TextGenerator | None = None, *, redact: Callable[[str], str] | None = None
) -> PublishTexts:
    """Redacts the root cause first, so a secret in a log excerpt reaches neither the model nor the PR body."""
    redact = redact or Redactor()
    ctx = replace(ctx, root_cause=redact(ctx.root_cause))
    draft: Mapping[str, Any] = {}
    if generator is not None:
        try:
            draft = await generator(ctx)
        except Exception:
            logger.warning("text generator failed for %s; using templates", ctx.jira_key, exc_info=True)
        if not isinstance(draft, Mapping):
            draft = {}

    title = " ".join(str(draft.get("pr_title") or "").split())
    if not title or len(title) > PR_TITLE_MAX:
        title = f"[{ctx.jira_key}] Fix regression on {ctx.base_branch}"[:PR_TITLE_MAX]
    summary = str(draft.get("pr_summary") or "").strip() or (
        f"Automated fix for {ctx.jira_key} produced by the AFRP pipeline and approved at Gate 3."
    )

    return PublishTexts(
        fix_commit=_commit_message("fix", draft.get("fix"), ctx),
        test_commit=_commit_message("test", draft.get("test"), ctx),
        pr_title=title,
        pr_body=build_pr_body(ctx, summary, redact=redact),
    )


def _commit_message(kind: Literal["fix", "test"], raw: Any, ctx: MessageContext) -> str:
    header = body = ""
    if isinstance(raw, Mapping):
        scope = str(raw.get("scope") or "").strip()
        subject = " ".join(str(raw.get("subject") or "").split())
        candidate = f"{kind}({scope}): {subject}" if scope else f"{kind}: {subject}"
        if SUBJECT_RE.fullmatch(candidate):
            header, body = candidate, str(raw.get("body") or "").strip()
    if not header:
        if kind == "fix":
            header, body = f"fix: resolve {ctx.jira_key} regression", ctx.root_cause.strip()
        else:
            header, body = f"test: cover {ctx.jira_key} regression scenario", ""
    return "\n\n".join(part for part in (header, body, f"Refs: {ctx.jira_key}") if part)


_VERIFICATION = {
    "PATH_1": "Full regression suite passed (Gate 3, Path 1).",
    "PATH_2": "**Warning:** fast-tracked at Gate 3 (Path 2). The full regression suite was not run.",
}


def build_pr_body(ctx: MessageContext, summary: str, *, redact: Callable[[str], str] | None = None) -> str:
    redact = redact or Redactor()
    summary = redact(summary)
    jira = f"[{ctx.jira_key}]({ctx.jira_url})" if ctx.jira_url else ctx.jira_key
    lines = [
        "## Summary",
        summary,
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Jira | {jira} |",
        f"| Base branch | `{ctx.base_branch}` |",
        f"| Verification | {_VERIFICATION.get(ctx.gate_decision or '', 'Not recorded.')} |",
        "",
        "## Root cause",
        redact(ctx.root_cause).strip() or "_Not provided._",
        "",
        "## Changed files",
        "### Fix",
        *(f"- `{p}`" for p in ctx.fix_paths),
    ]
    if ctx.test_paths:
        lines += ["### Tests", *(f"- `{p}`" for p in ctx.test_paths)]
    lines += ["", "---", "_Opened by the AFRP Git Agent._"]
    return "\n".join(lines)
