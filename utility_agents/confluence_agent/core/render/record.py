"""Stage 2: Final Implementation Record (patch, verification, configuration record, metrics)."""

from __future__ import annotations

from collections.abc import Mapping

from ..inputs import RecordFacts, SuiteResult
from .common import (
    NA,
    Limits,
    PageMeta,
    bullets,
    cell,
    cell_md,
    clip,
    code,
    design_title,
    document_control,
    esc,
    excerpt,
    fence,
    kv_table,
    link,
    revision_history,
    table,
)
from .design import plan_section

_PATHS = {
    "PATH_1": "Path 1: accepted with full regression",
    "PATH_2": "Path 2: fast-track (regression delegated to CI)",
}


def render_record(
    facts: RecordFacts, narrative: Mapping[str, str], meta: PageMeta, limits: Limits, *, design_url: str | None
) -> str:
    parts = [
        document_control(meta),
        "## Recap",
        narrative["recap_paragraph"],
        _design_reference(facts, design_url),
        "## Outcome",
        _outcome(facts),
        "## Patch",
        _files(facts),
        narrative["patch_rationale"],
        _diff(facts, limits),
        "## Verification",
        "### Local tests (Fixer inner loop)",
        _suite(facts.local_tests, limits),
        "### Reviewer",
        _reviewer(facts, limits),
        "### Full regression",
        _suite(facts.regression, limits) if facts.regression and not facts.fast_tracked else _delegated(facts),
        "## Configuration record",
        kv_table(facts.config_record) if facts.config_record else "_No configuration snapshot recorded._",
        "## Execution metrics",
        _metrics(facts),
        "## Outcome summary",
        narrative["outcome_summary"],
        revision_history(meta),
    ]
    return "\n\n".join(p for p in parts if p) + "\n"


def _design_reference(facts: RecordFacts, design_url: str | None) -> str:
    if design_url:
        return f"Design document: {link(design_title(facts.jira_key), design_url)}"
    if facts.design is None:
        return "_The design document is unavailable and the plan was not provided._"
    return "_The design document is unavailable, so the approved plan is included here._\n\n" + plan_section(
        facts.design, "## Approved execution plan"
    )


def _outcome(facts: RecordFacts) -> str:
    pr_label = f"#{facts.pr_number}" if facts.pr_number else "Pull request"
    commits = ", ".join(f"{kind} {code(sha[:12])}" for kind, sha in facts.commits) or NA
    if facts.fast_tracked:
        regression = "Delegated to CI"
    elif facts.regression:
        regression = _suite_line(facts.regression)
    else:
        regression = NA
    rows = [
        ("Pull request", cell_md(link(pr_label, facts.pr_url))),
        ("Branch", cell_md(code(facts.branch))),
        ("Commits", cell_md(commits)),
        ("Gate 3 path", cell(_PATHS.get(facts.gate_3_decision, facts.gate_3_decision or NA))),
        ("Full regression", cell(regression)),
    ]
    return table(("Item", "Value"), rows)


def _files(facts: RecordFacts) -> str:
    if not facts.files_changed:
        return "_No file statistics could be derived from the patch._"
    rows = [(cell_md(code(path)), f"+{added}", f"-{removed}") for path, added, removed in facts.files_changed]
    return table(("File", "Added", "Removed"), rows)


def _diff(facts: RecordFacts, limits: Limits) -> str:
    if not facts.patch_diff.strip():
        return ""
    if limits.diff_lines <= 0:
        return f"_Diff omitted to fit the page; see the {link('pull request', facts.pr_url)}._"
    text, shown, total = excerpt(facts.patch_diff, limits.diff_lines)
    note = f"_Showing {shown} of {total} lines; full diff in the {link('pull request', facts.pr_url)}._"
    return fence(text, "diff") + ("\n\n" + note if shown < total else "")


def _suite_line(suite: SuiteResult) -> str:
    counts = [
        f"{value} {label}"
        for value, label in ((suite.passed, "passed"), (suite.failed, "failed"), (suite.skipped, "skipped"))
        if value is not None
    ]
    return f"{suite.verdict} ({', '.join(counts)})" if counts else suite.verdict


def _suite(suite: SuiteResult | None, limits: Limits) -> str:
    if suite is None:
        return "_No results recorded._"
    fmt = lambda v: NA if v is None else str(v)  # noqa: E731
    summary = table(
        ("Passed", "Failed", "Skipped", "Duration (s)", "Iterations"),
        [(fmt(suite.passed), fmt(suite.failed), fmt(suite.skipped), fmt(suite.duration_s), fmt(suite.iterations))],
    )
    parts = [summary]
    if suite.rows and limits.test_rows > 0:
        failing_first = sorted(suite.rows, key=lambda r: r[1] in ("passed", "pass", "ok"))
        shown = failing_first[: limits.test_rows]
        parts.append(table(("Test", "Status"), [(cell_md(code(n)), cell(s)) for n, s in shown]))
        if len(suite.rows) > len(shown):
            parts.append(f"_…and {len(suite.rows) - len(shown)} more._")
    if suite.raw and limits.evidence_lines > 0:
        text, shown_lines, total = excerpt(suite.raw, limits.evidence_lines, tail=True)
        parts.append(fence(text, "text") + (f"\n\n_Last {shown_lines} of {total} lines._" if shown_lines < total else ""))
    return "\n\n".join(parts)


def _reviewer(facts: RecordFacts, limits: Limits) -> str:
    r = facts.reviewer
    summary = table(
        ("Mode", "Verdict", "C3"),
        [(cell(r.mode), cell(r.verdict), f"{r.confidence:.2f}" if r.confidence is not None else NA)],
    )
    if not r.findings:
        return summary + "\n\n_No findings._"
    if not limits.finding_detail:
        return summary + f"\n\n_{len(r.findings)} finding(s); details omitted to fit the page._"
    return summary + "\n\n**Findings**\n\n" + bullets([clip(f, 300) for f in r.findings])


def _delegated(facts: RecordFacts) -> str:
    if facts.fast_tracked:
        return "_Delegated to CI (Gate 3 Path 2). The pull request pipeline runs the full regression suite._"
    return "_No results recorded._"


def _metrics(facts: RecordFacts) -> str:
    rows = list(facts.metrics) + [(f"Judge {name}", f"{score:.2f}") for name, score in facts.judge_scores]
    return kv_table(rows, ("Metric", "Value")) if rows else "_No execution metrics recorded._"


def template_record_narrative(facts: RecordFacts) -> dict[str, str]:
    base = f" on {code(facts.base_branch)}" if facts.base_branch else ""
    cause = esc(clip(facts.root_cause, 300))
    recap = f"{esc(facts.jira_key)} resolved a regression{base}" + (f": {cause}" if cause else ".")
    added = sum(a for _, a, _ in facts.files_changed)
    removed = sum(r for _, _, r in facts.files_changed)
    if facts.fast_tracked:
        outcome = "The fix was fast-tracked at Gate 3; full regression is delegated to CI and the pull request is open for review."
    elif facts.regression:
        outcome = f"Full regression {esc(_suite_line(facts.regression))}; the pull request is open for review."
    else:
        outcome = "The pull request is open for review."
    return {
        "recap_paragraph": recap,
        "patch_rationale": f"The patch changes {len(facts.files_changed)} file(s) (+{added}/-{removed} lines) "
        "within the approved Write-List.",
        "outcome_summary": outcome,
    }
