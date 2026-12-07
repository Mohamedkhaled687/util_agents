"""Stage 1: Investigation and Design document (AnalysisReport + ExecutionPlan)."""

from __future__ import annotations

from collections.abc import Mapping

from ..inputs import DesignFacts
from .common import (
    NA,
    Limits,
    PageMeta,
    bullets,
    cell,
    cell_md,
    clip,
    code,
    document_control,
    esc,
    excerpt,
    fence,
    link,
    para,
    revision_history,
    table,
)


def render_design(facts: DesignFacts, narrative: Mapping[str, str], meta: PageMeta, limits: Limits) -> str:
    parts = [
        document_control(meta),
        "## Summary",
        narrative["problem_summary"],
        "## Failure facts",
        table(
            ("Fact", "Value"),
            [
                ("Failing tests", cell(", ".join(facts.failing_tests))),
                ("CI job", cell_md(link("CI run", facts.ci_job_url)) if facts.ci_job_url else NA),
                ("First bad commit", cell_md(code(facts.first_bad_commit))),
                ("Affected code surfaces", cell(", ".join(facts.affected_surfaces))),
            ],
        ),
        "### Observed behaviour",
        para(facts.observed),
        "### Expected behaviour",
        para(facts.expected),
        "## Root cause",
        narrative["root_cause_explanation"],
        evidence(facts.reproduction, limits),
        "## Violated requirements",
        bullets(facts.violated_requirements),
        plan_section(facts, "## Execution plan"),
        "## Plan rationale",
        narrative["plan_rationale"],
        "## Assurance",
        assurance(facts),
        revision_history(meta),
    ]
    return "\n\n".join(p for p in parts if p) + "\n"


def evidence(reproduction: str, limits: Limits) -> str:
    if not reproduction.strip():
        return ""
    if limits.evidence_lines <= 0:
        return "### Reproduction evidence\n\n_Omitted to fit the page; see the CI run._"
    text, shown, total = excerpt(reproduction, limits.evidence_lines, tail=True)
    note = f"_Last {shown} of {total} lines (secrets redacted)._" if shown < total else "_Secrets redacted._"
    return f"### Reproduction evidence\n\n{fence(text, 'text')}\n\n{note}"


def plan_section(facts: DesignFacts, heading: str) -> str:
    return "\n\n".join(
        [
            heading,
            para(facts.plan_summary),
            "### Write-List",
            bullets(facts.write_list),
            "### Read-List",
            bullets(facts.read_list),
            "### Tests",
            "**New tests**",
            bullets(facts.new_tests),
            "**Impacted existing tests**",
            bullets(facts.impacted_tests),
            "### Steps",
            bullets(facts.steps, numbered=True),
            "### Risks",
            bullets(facts.risks),
        ]
    )


def assurance(facts: DesignFacts) -> str:
    threshold = facts.threshold
    if facts.judge_scores:
        rows = [
            (
                cell(name),
                f"{score:.2f}",
                f"{threshold:.2f}" if threshold is not None else NA,
                NA if threshold is None else ("meets R" if score >= threshold else "below R"),
            )
            for name, score in facts.judge_scores
        ]
        scores = table(("Judge criterion", "Score", "Threshold R", "Result"), rows)
    else:
        scores = "_No judge scores recorded._"
    if facts.gate_history:
        gates = table(("Gate", "Decision", "Note"), [(cell(g), cell(d), cell(n)) for g, d, n in facts.gate_history])
    else:
        gates = "_No gate decisions recorded._"
    parts = [scores, "**Gate decisions**", gates]
    if facts.feedback:
        rows = [(cell(i), cell(src), cell(tgt), cell(st), cell(txt)) for i, src, tgt, st, txt in facts.feedback]
        parts += ["**Feedback**", table(("ID", "Source", "Target", "Status", "Text"), rows)]
    if facts.steering_notes or not facts.feedback:
        parts += ["**Steering notes**", bullets(facts.steering_notes)]
    return "\n\n".join(parts)


def template_design_narrative(facts: DesignFacts) -> dict[str, str]:
    summary = " ".join(
        part
        for part in (
            f"**Observed:** {esc(clip(facts.observed, 400))}" if facts.observed else "",
            f"**Expected:** {esc(clip(facts.expected, 400))}" if facts.expected else "",
        )
        if part
    )
    return {
        "problem_summary": summary or f"Regression tracked in {esc(facts.jira_key)}; see the failure facts below.",
        "root_cause_explanation": esc(clip(facts.root_cause, 1500))
        or "_The AnalysisReport did not include a root-cause statement._",
        "plan_rationale": esc(clip(facts.plan_summary, 800))
        or f"The plan limits production changes to the {len(facts.write_list)} Write-List item(s) below.",
    }
