"""Structured-output contract for the text generator; mirrors what `compose_texts` consumes."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# No length/regex constraints here: a single violation would discard the whole draft,
# whereas `compose_texts` validates each field and falls back per field.


class CommitDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    scope: str = Field(
        default="",
        description="Optional Conventional Commit scope: one short lowercase module or folder name "
        "using only a-z, 0-9, '_', '.', '/', '-'. Empty string when unclear.",
    )
    subject: str = Field(
        description="Imperative summary, starts lowercase, no trailing period, max 70 characters, "
        "without the 'fix:'/'test:' prefix.",
    )
    body: str = Field(
        default="",
        description="Plain-text explanation of what changed and why, max 5 short lines.",
    )


class PublishDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    fix: CommitDraft = Field(description="Message for the commit containing the production fix.")
    test: CommitDraft = Field(description="Message for the commit containing the regression tests.")
    pr_title: str = Field(description="Pull-request title, max 120 characters, starting with '[<JIRA-KEY>] '.")
    pr_summary: str = Field(description="2-4 sentences of Markdown prose summarising the fix; no headings or lists.")
