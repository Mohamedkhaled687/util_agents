from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

from .errors import FailureCode

GitStatus = Literal[
    "NOT_INITIALIZED",
    "WORKSPACE_READY",
    "BRANCH_RESERVED",
    "BRANCH_CREATED",
    "PUSHED",
    "PR_OPENED",
    "FAILED",
]
GateDecision = Literal["PATH_1", "PATH_2", "PATH_3"]
GitHook = Literal["prepare", "reserve", "publish"]


class FileChange(TypedDict):
    path: str
    content: str


class CommitRequest(TypedDict):
    fix_files: list[FileChange]
    test_files: list[FileChange]


class CommitRecord(TypedDict):
    kind: Literal["fix", "test"]
    sha: str


class GitState(TypedDict, total=False):
    status: GitStatus
    workspace_path: str
    base_branch: str
    base_sha: str
    base_head_sha: str
    branch_name: str
    commits: list[CommitRecord]
    pr_number: int
    pr_url: str
    failure_code: FailureCode
    last_error: str
    # Set together with status FAILED: the hook that failed and the status it had reached. A retry of that hook
    # resumes from `failed_at`, so a publish that failed after create_branch never creates the branch twice.
    failed_hook: GitHook
    failed_at: GitStatus


class GitAgentInput(TypedDict):
    """Slice of the shared AgentState that the Git Agent reads; merge into AgentState."""

    run_id: str
    repo_url: str
    base_branch: str
    target_sha: str
    jira_key: NotRequired[str]
    jira_url: NotRequired[str]
    root_cause_summary: NotRequired[str]
    gate_3_decision: NotRequired[GateDecision]
    commit_request: NotRequired[CommitRequest]
    git_state: NotRequired[GitState]
