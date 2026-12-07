"""Map the shared AgentState onto typed, redacted facts.

This is the only module that knows upstream field names. Every fact has exactly one field name (see
`ConfluenceAgentInput` and the README input table); there are no alias spellings. Upstream payloads
(AnalysisReport, ExecutionPlan, ReviewerResult, test results) may be dicts or pydantic models.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, is_dataclass
from typing import Any

from .errors import ConfluenceAgentError
from .redact import Redactor

_STATE_KEYS = (
    "run_id", "jira_key", "jira_url", "base_branch", "target_sha", "analysis_report", "execution_plan",
    "judge_scores", "judge_threshold", "gate_history", "steering_notes", "git_state", "patch_diff",
    "local_test_results", "regression_test_results", "reviewer_result", "gate_3_decision", "run_metrics",
    "config_snapshot",
)
_PRIMARY_KEYS = ("path", "file", "name", "test", "id", "title", "requirement", "message", "description")
_DIFF_FILE = re.compile(r"^\+\+\+ (?:b/)?(.+)$")
_DIFF_OLD = re.compile(r"^--- (?:a/)?(.+)$")
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


@dataclass(frozen=True, slots=True)
class SuiteResult:
    passed: int | None = None
    failed: int | None = None
    skipped: int | None = None
    duration_s: float | None = None
    iterations: int | None = None
    rows: tuple[tuple[str, str], ...] = ()
    raw: str = ""

    @property
    def verdict(self) -> str:
        if self.failed is None and self.passed is None:
            return "recorded"
        return "passed" if not self.failed else "failed"


@dataclass(frozen=True, slots=True)
class ReviewerSummary:
    mode: str = ""
    verdict: str = ""
    confidence: float | None = None
    findings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DesignFacts:
    jira_key: str
    run_id: str
    jira_url: str = ""
    base_branch: str = ""
    target_sha: str = ""
    observed: str = ""
    expected: str = ""
    root_cause: str = ""
    reproduction: str = ""
    affected_surfaces: tuple[str, ...] = ()
    violated_requirements: tuple[str, ...] = ()
    failing_tests: tuple[str, ...] = ()
    ci_job_url: str = ""
    first_bad_commit: str = ""
    plan_summary: str = ""
    write_list: tuple[str, ...] = ()
    read_list: tuple[str, ...] = ()
    new_tests: tuple[str, ...] = ()
    impacted_tests: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    judge_scores: tuple[tuple[str, float], ...] = ()
    threshold: float | None = None
    gate_history: tuple[tuple[str, str, str], ...] = ()
    steering_notes: tuple[str, ...] = ()
    # Structured feedback records from the Orchestrator: (id, source, target, status, text).
    feedback: tuple[tuple[str, str, str, str, str], ...] = ()


_NESTED_TUPLES = ("judge_scores", "gate_history", "feedback")


def design_facts_from_snapshot(snapshot: Mapping[str, Any]) -> DesignFacts:
    """Rebuild facts stored in `confluence_state.design.facts` (lists after a checkpoint round trip)."""
    known = {f.name for f in fields(DesignFacts)}
    kwargs: dict[str, Any] = {}
    for name, value in snapshot.items():
        if name not in known:
            continue
        if name in _NESTED_TUPLES:
            value = tuple(tuple(item) for item in value or ())
        elif isinstance(value, list):
            value = tuple(value)
        kwargs[name] = value
    return DesignFacts(**kwargs)


@dataclass(frozen=True, slots=True)
class RecordFacts:
    jira_key: str
    run_id: str
    pr_url: str
    jira_url: str = ""
    base_branch: str = ""
    target_sha: str = ""
    base_head_sha: str = ""
    branch: str = ""
    pr_number: int | None = None
    commits: tuple[tuple[str, str], ...] = ()
    gate_3_decision: str = ""
    patch_diff: str = ""
    files_changed: tuple[tuple[str, int, int], ...] = ()
    local_tests: SuiteResult = SuiteResult()
    regression: SuiteResult | None = None
    reviewer: ReviewerSummary = ReviewerSummary()
    judge_scores: tuple[tuple[str, float], ...] = ()
    config_record: tuple[tuple[str, str], ...] = ()
    metrics: tuple[tuple[str, str], ...] = ()
    root_cause: str = ""
    design: DesignFacts | None = None

    @property
    def fast_tracked(self) -> bool:
        return self.gate_3_decision == "PATH_2"


def build_design_facts(state: Mapping[str, Any], redact: Redactor, *, required: bool = True) -> DesignFacts | None:
    src = _redacted_slice(state, redact)
    analysis = _mapping(src.get("analysis_report"))
    plan = _mapping(src.get("execution_plan"))
    jira_key, run_id = _text(src.get("jira_key")), _text(src.get("run_id"))
    missing = [
        name
        for name, ok in (
            ("jira_key", jira_key),
            ("run_id", run_id),
            ("analysis_report", analysis),
            ("execution_plan", plan),
        )
        if not ok
    ]
    if missing:
        if required:
            raise ConfluenceAgentError("MISSING_INPUT", f"design doc needs {', '.join(missing)}")
        return None
    scores = _scores(src.get("judge_scores"))
    return DesignFacts(
        jira_key=jira_key,
        run_id=run_id,
        jira_url=_text(src.get("jira_url")),
        base_branch=_text(src.get("base_branch")),
        target_sha=_text(src.get("target_sha")),
        observed=_text(analysis.get("observed_behavior")),
        expected=_text(analysis.get("expected_behavior")),
        root_cause=_text(analysis.get("root_cause")),
        reproduction=_text(analysis.get("reproduction_logs")),
        affected_surfaces=_lines(analysis.get("affected_code_surfaces")),
        violated_requirements=_lines(analysis.get("violated_requirements")),
        failing_tests=_lines(analysis.get("failing_tests")),
        ci_job_url=_text(analysis.get("ci_job_url")),
        first_bad_commit=_text(analysis.get("first_bad_commit")),
        plan_summary=_text(plan.get("summary")),
        write_list=_lines(plan.get("write_list")),
        read_list=_lines(plan.get("read_list")),
        new_tests=_lines(plan.get("new_tests")),
        impacted_tests=_lines(plan.get("impacted_tests")),
        steps=_lines(plan.get("steps")),
        risks=_lines(plan.get("risks")),
        judge_scores=tuple((k, v) for k, v in scores if k in ("C1", "C2")),
        threshold=_float(src.get("judge_threshold")),
        gate_history=_gates(src.get("gate_history")),
        steering_notes=_lines([n for n in _seq(src.get("steering_notes")) if not _is_feedback(n)]),
        feedback=_feedback([n for n in _seq(src.get("steering_notes")) if _is_feedback(n)]),
    )


def build_record_facts(state: Mapping[str, Any], redact: Redactor) -> RecordFacts:
    src = _redacted_slice(state, redact)
    git = _mapping(src.get("git_state"))
    decision = _text(src.get("gate_3_decision")).upper()
    regression_raw = src.get("regression_test_results")
    required = [
        ("jira_key", src.get("jira_key")),
        ("run_id", src.get("run_id")),
        ("git_state.pr_url", git.get("pr_url")),
        ("patch_diff", src.get("patch_diff")),
        ("local_test_results", src.get("local_test_results")),
    ]
    if decision != "PATH_2":
        required.append(("regression_test_results", regression_raw))
    missing = [name for name, value in required if _empty(value)]
    if missing:
        raise ConfluenceAgentError("MISSING_INPUT", f"final record needs {', '.join(missing)}")

    diff = _text(src.get("patch_diff"))
    analysis = _mapping(src.get("analysis_report"))
    config_record = [("Target SHA", _text(src.get("target_sha"))), ("Base head at publish", _text(git.get("base_head_sha")))]
    config_record += list(_flatten(_mapping(src.get("config_snapshot"))))
    return RecordFacts(
        jira_key=_text(src.get("jira_key")),
        run_id=_text(src.get("run_id")),
        pr_url=_text(git.get("pr_url")),
        jira_url=_text(src.get("jira_url")),
        base_branch=_text(src.get("base_branch")),
        target_sha=_text(src.get("target_sha")),
        base_head_sha=_text(git.get("base_head_sha")),
        branch=_text(git.get("branch_name")),
        pr_number=_int(git.get("pr_number")),
        commits=tuple(
            (_text(c.get("kind")) or "commit", _text(c.get("sha")))
            for c in (_mapping(item) for item in _seq(git.get("commits")))
            if c
        ),
        gate_3_decision=decision,
        patch_diff=diff,
        files_changed=diff_stats(diff),
        local_tests=suite_result(src.get("local_test_results")) or SuiteResult(),
        regression=suite_result(regression_raw),
        reviewer=_reviewer(src.get("reviewer_result")),
        judge_scores=_scores(src.get("judge_scores")),
        config_record=tuple((k, v) for k, v in config_record if v),
        metrics=_flatten(_mapping(src.get("run_metrics"))),
        root_cause=_text(analysis.get("root_cause")),
        design=build_design_facts(state, redact, required=False),
    )


def suite_result(value: Any) -> SuiteResult | None:
    value = _plain(value)
    if _empty(value):
        return None
    if isinstance(value, str):
        return SuiteResult(raw=value.strip())
    if isinstance(value, Mapping):
        rows = _test_rows(value.get("tests"))
        counts = _row_counts(rows)
        return SuiteResult(
            passed=_int(value["passed"]) if value.get("passed") is not None else counts[0],
            failed=_int(value["failed"]) if value.get("failed") is not None else counts[1],
            skipped=_int(value["skipped"]) if value.get("skipped") is not None else counts[2],
            duration_s=_float(value.get("duration_s")),
            iterations=_int(value.get("iterations")),
            rows=rows,
            raw=_text(value.get("summary")),
        )
    rows = _test_rows(value)
    passed, failed, skipped = _row_counts(rows)
    return SuiteResult(passed=passed, failed=failed, skipped=skipped, rows=rows)


def diff_stats(diff: str) -> tuple[tuple[str, int, int], ...]:
    """Per-file (+, -) line counts of a unified diff, in file order.

    Hunk bodies are consumed by the line counts in their `@@` header, so content lines that look like file headers
    (a removed "-- comment" shows up as "--- comment") are counted, not parsed as a new file.
    """
    stats: dict[str, list[int]] = {}
    current: str | None = None
    old: str | None = None
    old_left = new_left = 0
    for line in diff.splitlines():
        if current is not None and (old_left > 0 or new_left > 0):
            if line.startswith("+"):
                stats[current][0] += 1
                new_left -= 1
            elif line.startswith("-"):
                stats[current][1] += 1
                old_left -= 1
            elif line.startswith("\\"):  # "\ No newline at end of file"
                pass
            else:
                old_left, new_left = old_left - 1, new_left - 1
            continue
        if line.startswith("@@"):
            match = _HUNK.match(line)
            if match:
                old_left = int(match.group(1)) if match.group(1) is not None else 1
                new_left = int(match.group(2)) if match.group(2) is not None else 1
            continue
        if line.startswith("--- "):
            match = _DIFF_OLD.match(line)
            old = match.group(1).strip() if match else None
            continue
        if line.startswith("+++ "):
            match = _DIFF_FILE.match(line)
            path = match.group(1).strip() if match else ""
            current = old if path == "/dev/null" else path
            if current:
                stats.setdefault(current, [0, 0])
            continue
        if current is None or line.startswith(("diff --git", "index ", "@@")):
            continue
        if line.startswith("+"):
            stats[current][0] += 1
        elif line.startswith("-"):
            stats[current][1] += 1
    return tuple((path, added, removed) for path, (added, removed) in stats.items())


def describe(item: Any) -> str:
    """One readable line for a string, mapping or list item."""
    item = _plain(item)
    if item is None:
        return ""
    if isinstance(item, str):
        return " ".join(item.split())
    if isinstance(item, Mapping):
        primary = next((describe(item[k]) for k in _PRIMARY_KEYS if not _empty(item.get(k))), "")
        rest = [
            f"{k}: {describe(v)}"
            for k, v in item.items()
            if k not in _PRIMARY_KEYS and not _empty(v) and describe(v)
        ]
        detail = "; ".join(rest)
        return f"{primary} ({detail})" if primary and detail else primary or detail
    if isinstance(item, Sequence):
        return ", ".join(d for d in (describe(v) for v in item) if d)
    return str(item)


def _redacted_slice(state: Mapping[str, Any], redact: Redactor) -> dict[str, Any]:
    return {key: redact.deep(_plain_deep(state.get(key))) for key in _STATE_KEYS if key in state}


def _plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


def _plain_deep(value: Any) -> Any:
    value = _plain(value)
    if isinstance(value, Mapping):
        return {k: _plain_deep(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_deep(v) for v in value]
    return value


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, tuple, dict)) and not (value.strip() if isinstance(value, str) else value))


def _mapping(value: Any) -> dict[str, Any]:
    value = _plain(value)
    return dict(value) if isinstance(value, Mapping) else {}


def _seq(value: Any) -> list[Any]:
    value = _plain(value)
    if _empty(value):
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _text(value: Any) -> str:
    value = _plain(value)
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return "\n".join(t for t in (_text(v) for v in value) if t)
    if isinstance(value, Mapping):
        return describe(value)
    return str(value)


def _lines(value: Any) -> tuple[str, ...]:
    value = _plain(value)
    if isinstance(value, str):
        return tuple(line.strip(" -*\t") for line in value.splitlines() if line.strip(" -*\t"))
    return tuple(d for d in (describe(v) for v in _seq(value)) if d)


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def _scores(value: Any) -> tuple[tuple[str, float], ...]:
    scores = []
    for key, raw in _mapping(value).items():
        number = _float(raw)
        if number is not None:
            scores.append((str(key).upper(), number))
    return tuple(sorted(scores))


def _gates(value: Any) -> tuple[tuple[str, str, str], ...]:
    gates = []
    for item in _seq(value):
        entry = _mapping(item)
        if entry:
            gates.append(
                (_text(entry.get("gate")), _text(entry.get("decision")), _text(entry.get("note")))
            )
        elif describe(item):
            gates.append(("", describe(item), ""))
    return tuple(gates)


def _is_feedback(item: Any) -> bool:
    entry = _mapping(item)
    return bool(entry) and not _empty(entry.get("id")) and not _empty(entry.get("text"))


def _feedback(items: list[Any]) -> tuple[tuple[str, str, str, str, str], ...]:
    rows = []
    for item in items:
        entry = _mapping(item)
        rows.append(
            (
                _text(entry.get("id")),
                _text(entry.get("source")),
                _text(entry.get("target")),
                _text(entry.get("status")),
                _text(entry.get("text")),
            )
        )
    return tuple(rows)


def _reviewer(value: Any) -> ReviewerSummary:
    review = _mapping(value)
    if not review:
        return ReviewerSummary()
    return ReviewerSummary(
        mode=_text(review.get("mode")),
        verdict=_text(review.get("verdict")),
        confidence=_float(review.get("c3")),
        findings=_lines(review.get("findings")),
    )


def _test_rows(value: Any) -> tuple[tuple[str, str], ...]:
    rows = []
    for item in _seq(value):
        entry = _mapping(item)
        if entry:
            name = _text(entry.get("name"))
            status = _text(entry.get("status")).lower()
            if name:
                rows.append((name, status or "unknown"))
        elif describe(item):
            rows.append((describe(item), "unknown"))
    return tuple(rows)


def _row_counts(rows: tuple[tuple[str, str], ...]) -> tuple[int | None, int | None, int | None]:
    if not rows:
        return None, None, None
    statuses = [s for _, s in rows]
    return (
        sum(s in ("passed", "pass", "ok") for s in statuses),
        sum(s in ("failed", "fail", "error") for s in statuses),
        sum(s in ("skipped", "skip") for s in statuses),
    )


def _flatten(source: Mapping[str, Any], prefix: str = "") -> tuple[tuple[str, str], ...]:
    rows: list[tuple[str, str]] = []
    for key, value in source.items():
        name = f"{prefix}{key}"
        value = _plain(value)
        if isinstance(value, Mapping):
            rows += _flatten(value, f"{name}.")
        elif not _empty(value):
            rows.append((name, describe(value)))
    return tuple(rows)
