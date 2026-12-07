from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

from ...git_agent.core.state import GateDecision, GitState
from .errors import FailureCode

DocKind = Literal["design", "record"]
DocStatus = Literal["PENDING", "PUBLISHED", "SKIPPED", "FAILED"]
NarrativeSource = Literal["llm", "template", "mixed"]


class Revision(TypedDict):
    rev: int
    at: str
    run_id: str
    reason: str


class DocState(TypedDict, total=False):
    status: DocStatus
    page_id: str
    url: str
    title: str
    version: int
    content_sha256: str
    narrative: dict[str, str]
    narrative_input_sha256: str
    narrative_source: NarrativeSource
    revisions: list[Revision]
    warnings: list[str]
    failure_code: FailureCode
    last_error: str
    facts: dict[str, object]  # design only: redacted facts snapshot of the published page
    closed_status: str  # design only: set by mark_closed


class ConfluenceState(TypedDict, total=False):
    docs_enabled: bool
    preflight_ok: bool
    skipped_by_user: bool
    space_key: str
    parent_page_id: str
    failure_code: FailureCode
    last_error: str
    ticket: DocState  # per-ticket parent page "<KEY>"; design and record are its children
    design: DocState
    record: DocState


class ConfluenceAgentInput(TypedDict):
    """Slice of the shared AgentState that the Confluence Agent reads; merge into AgentState.

    One name per field, shared with the Git Agent where both read it (`run_id`, `jira_key`, `base_branch`,
    `target_sha`, `gate_3_decision`, `git_state`). The PR URL, branch, commits and base head SHA are read only
    from `git_state`, exactly as the Git Agent writes them.
    """

    run_id: str
    base_branch: str
    target_sha: str
    jira_key: NotRequired[str]
    jira_url: NotRequired[str]
    analysis_report: NotRequired[object]
    execution_plan: NotRequired[object]
    judge_scores: NotRequired[dict[str, float]]
    judge_threshold: NotRequired[float]
    gate_history: NotRequired[list[dict[str, object]]]
    steering_notes: NotRequired[list[object]]  # strings, or Orchestrator feedback records {id, source, target, status, text}
    revision_reason: NotRequired[str]
    git_state: NotRequired[GitState]
    patch_diff: NotRequired[str]
    local_test_results: NotRequired[object]
    regression_test_results: NotRequired[object]
    reviewer_result: NotRequired[object]
    gate_3_decision: NotRequired[GateDecision]
    run_metrics: NotRequired[dict[str, object]]
    config_snapshot: NotRequired[dict[str, object]]
    confluence_doc_id: NotRequired[str]
    confluence_state: NotRequired[ConfluenceState]
