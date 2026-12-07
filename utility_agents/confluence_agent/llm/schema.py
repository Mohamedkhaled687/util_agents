"""Structured-output contracts for the narrative step. Lengths are enforced per field in core.narrative."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class DesignNarrative(BaseModel):
    model_config = ConfigDict(extra="ignore")

    problem_summary: str = Field(
        default="", description="2-4 sentences: what fails, where, and the observed vs expected behaviour."
    )
    root_cause_explanation: str = Field(
        default="", description="1-2 short paragraphs explaining the root cause, grounded only in the context."
    )
    plan_rationale: str = Field(
        default="", description="1 paragraph: why this bounded plan fixes the root cause and how the tests prove it."
    )


class RecordNarrative(BaseModel):
    model_config = ConfigDict(extra="ignore")

    recap_paragraph: str = Field(
        default="", description="3-5 sentences: the problem, what the design decided, and how the fix landed."
    )
    patch_rationale: str = Field(
        default="", description="1 paragraph: what the patch changes and why it stays within the plan."
    )
    outcome_summary: str = Field(
        default="",
        description="2-3 sentences: verification outcome with the counts exactly as given, and what reviewers should check.",
    )
