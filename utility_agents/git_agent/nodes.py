"""LangGraph nodes for the three Git Agent hooks plus post-handoff cleanup.

Every node takes the shared AgentState and returns only `{"git_state": ...}` (or `{}` when already done),
so nodes are safe to re-run after a checkpoint resume.

A failed hook records `failed_hook` and `failed_at` (the status it had reached). Calling the same hook again
resumes from `failed_at`: `publish` skips the branch, the commits and the pull request that already exist, so a
retry never duplicates a remote write.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

from ..common.redact import Redactor
from .adapters.github_gateway import GatewayFactory, is_valid_ref_name, stdio_gateway_factory
from .adapters.local_git import check_base_drift, cleanup_workspace, prepare_workspace
from .core.config import GitAgentConfig, github_slug
from .core.errors import GitAgentError
from .core.messages import MessageContext, TextGenerator, compose_texts
from .core.state import CommitRecord, FileChange, GitHook, GitState

logger = logging.getLogger(__name__)

StateUpdate = dict[str, GitState]

# Statuses from which each hook may start (or resume after its own failure).
_ENTRY: dict[GitHook, tuple[str, ...]] = {
    "prepare": ("NOT_INITIALIZED",),
    "reserve": ("WORKSPACE_READY",),
    "publish": ("BRANCH_RESERVED", "BRANCH_CREATED", "PUSHED"),
}
_FAILURE_KEYS = ("failure_code", "last_error", "failed_hook", "failed_at")


class GitAgent:
    def __init__(
        self,
        config: GitAgentConfig,
        *,
        gateway_factory: GatewayFactory | None = None,
        text_generator: TextGenerator | None = None,
    ) -> None:
        self._config = config
        self._open_gateway = gateway_factory or stdio_gateway_factory(config)
        self._generate = text_generator

    async def prepare(self, state: Mapping[str, Any]) -> StateUpdate:
        """Hook 0 (ingestion): partial clone at target_sha. Local only."""
        git = _resume(_git_state(state), "prepare")
        if git.get("status", "NOT_INITIALIZED") != "NOT_INITIALIZED":
            return {}
        git = {**git, "status": "NOT_INITIALIZED"}
        try:
            base_branch = _require_ref(state, "base_branch")
            target_sha = _require(state, "target_sha")
            workspace = await asyncio.to_thread(
                prepare_workspace,
                repo_url=_require(state, "repo_url"),
                target_sha=target_sha,
                run_id=_require(state, "run_id"),
                runs_dir=self._config.runs_dir,
                token=self._config.token(),
                timeout=self._config.git_timeout_s,
            )
        except GitAgentError as exc:
            return _fail(git, exc, "prepare")
        logger.info("hook0: workspace ready at %s (%s)", workspace, target_sha[:12])
        return _ok(git, status="WORKSPACE_READY", workspace_path=str(workspace), base_branch=base_branch, base_sha=target_sha)

    async def reserve(self, state: Mapping[str, Any]) -> StateUpdate:
        """Hook 1 (after Jira key exists): reserve bugfix/<KEY>. Read-only on the remote."""
        git = _resume(_git_state(state), "reserve")
        if git.get("status") in ("BRANCH_RESERVED", "PR_OPENED"):
            return {}
        try:
            _expect(git, "WORKSPACE_READY")
            self._check_target(state)
            branch = f"bugfix/{_require(state, 'jira_key')}"
            async with self._open_gateway(git["base_branch"]) as gateway:
                gateway.validate_head(branch)
                if not await gateway.branch_exists(branch):
                    logger.info("hook1: reserved %s", branch)
                    return _ok(git, status="BRANCH_RESERVED", branch_name=branch)
                pr = await gateway.find_open_pr(branch)
            if pr is None:
                raise GitAgentError("BRANCH_CONFLICT", f"{branch} already exists on the remote without an open PR")
        except GitAgentError as exc:
            return _fail(git, exc, "reserve")
        logger.info("hook1: %s already published as PR #%s; adopting", branch, pr.number)
        return _ok(git, status="PR_OPENED", branch_name=branch, pr_number=pr.number, pr_url=pr.url)

    async def publish(self, state: Mapping[str, Any]) -> StateUpdate:
        """Hook 2 (Gate 3 Path 1 pass or Path 2): drift guard, branch, fix/test commits, PR. Resumable step by step."""
        git = _resume(_git_state(state), "publish")
        if git.get("status") == "PR_OPENED":
            return {}
        try:
            if git.get("status") not in _ENTRY["publish"]:
                raise GitAgentError("INVALID_REQUEST", f"expected git_state.status BRANCH_RESERVED, got {git.get('status')}")
            self._check_target(state)
            fix_files, test_files = _commit_request(state.get("commit_request"))
            branch, base_branch = git["branch_name"], git["base_branch"]
            fix_paths = tuple(f["path"] for f in fix_files)
            test_paths = tuple(f["path"] for f in test_files)

            base_head = await asyncio.to_thread(
                check_base_drift,
                workspace=Path(git["workspace_path"]),
                repo_url=_require(state, "repo_url"),
                base_branch=base_branch,
                target_sha=git["base_sha"],
                paths=fix_paths + test_paths,
                token=self._config.token(),
                timeout=self._config.git_timeout_s,
            )
            git = {**git, "base_head_sha": base_head}

            texts = await compose_texts(
                MessageContext(
                    jira_key=_require(state, "jira_key"),
                    base_branch=base_branch,
                    root_cause=str(state.get("root_cause_summary") or ""),
                    fix_paths=fix_paths,
                    test_paths=test_paths,
                    gate_decision=state.get("gate_3_decision"),
                    jira_url=state.get("jira_url"),
                ),
                self._generate,
                redact=self._redactor(),
            )

            # `git` is advanced after every remote write so a failure reports exactly how far we got.
            async with self._open_gateway(base_branch) as gateway:
                if git["status"] == "BRANCH_RESERVED" or not await gateway.branch_exists(branch):
                    await gateway.create_branch(branch)
                    git = {**git, "status": "BRANCH_CREATED", "commits": []}

                commits: list[CommitRecord] = list(git.get("commits") or [])
                if git["status"] != "PUSHED":
                    done = {c["kind"] for c in commits}
                    if "fix" not in done:
                        commits.append({"kind": "fix", "sha": await gateway.push_files(branch, fix_files, texts.fix_commit)})
                        git = {**git, "commits": list(commits)}
                    if test_files and "test" not in done:
                        commits.append({"kind": "test", "sha": await gateway.push_files(branch, test_files, texts.test_commit)})
                    git = {**git, "status": "PUSHED", "commits": list(commits)}

                # A create whose reply was lost may have landed: adopt the open PR instead of opening a second one.
                pr = await gateway.find_open_pr(branch)
                if pr is None:
                    pr = await gateway.create_pull_request(branch, texts.pr_title, texts.pr_body)
        except GitAgentError as exc:
            return _fail(git, exc, "publish")
        logger.info("hook2: opened PR #%s %s", pr.number, pr.url)
        return _ok(git, status="PR_OPENED", pr_number=pr.number, pr_url=pr.url)

    async def cleanup(self, state: Mapping[str, Any]) -> StateUpdate:
        """After Jira/Confluence handoff: delete the run folder. Failed runs keep it for debugging."""
        git = _git_state(state)
        workspace = git.get("workspace_path")
        if git.get("status") != "PR_OPENED" or not workspace:
            return {}
        try:
            await asyncio.to_thread(cleanup_workspace, workspace, self._config.runs_dir)
        except (GitAgentError, OSError) as exc:
            logger.warning("cleanup of %s failed: %s", workspace, exc)
            return {}
        git = dict(git)
        git.pop("workspace_path")
        return _update(git)

    async def discard_workspace(self, state: Mapping[str, Any], *, reset: bool) -> StateUpdate:
        """Delete the run folder whatever the status. Local only; nothing on the remote changes.

        `reset=True` (REBASE) returns `git_state` to NOT_INITIALIZED so `prepare` clones again at the new target SHA.
        `reset=False` (a run closed without a PR) keeps the status for the record and drops only the workspace path.
        """
        git = _git_state(state)
        workspace = git.get("workspace_path")
        if workspace:
            try:
                await asyncio.to_thread(cleanup_workspace, workspace, self._config.runs_dir)
            except (GitAgentError, OSError) as exc:
                logger.warning("discarding %s failed: %s", workspace, exc)
        if reset:
            return _update({"status": "NOT_INITIALIZED"})
        if not workspace:
            return {}
        git.pop("workspace_path")
        return _update(git)

    def _check_target(self, state: Mapping[str, Any]) -> None:
        """One source of truth for the repository (G3): the clone URL must name the repo the gateway writes to."""
        problems = self._config.problems(include_token=False)
        if problems:
            raise GitAgentError("CONFIG_ERROR", "; ".join(problems))
        slug = github_slug(str(state.get("repo_url") or ""))
        configured = (self._config.owner.lower(), self._config.repo.lower())
        if slug is not None and (slug[0].lower(), slug[1].lower()) != configured:
            raise GitAgentError(
                "INVALID_REQUEST",
                f"repo_url points to {slug[0]}/{slug[1]} but the agent writes to {self._config.owner}/{self._config.repo}",
            )

    def _redactor(self) -> Redactor:
        try:
            return Redactor(self._config.redact_patterns)
        except re.error as exc:
            raise GitAgentError("CONFIG_ERROR", f"invalid redaction pattern: {exc}") from exc


def route_on_git_status(state: Mapping[str, Any]) -> Literal["ok", "failed"]:
    """Conditional-edge helper: send FAILED runs to the HITL notice node."""
    return "failed" if (state.get("git_state") or {}).get("status") == "FAILED" else "ok"


# Nodes work on a plain dict and rely on `_expect` for key presence; GitState is the published contract.
def _git_state(state: Mapping[str, Any]) -> dict[str, Any]:
    return dict(state.get("git_state") or {})


def _resume(git: dict[str, Any], hook: GitHook) -> dict[str, Any]:
    """A FAILED state is accepted again by the hook that failed, from the status it had reached."""
    if git.get("status") == "FAILED" and git.get("failed_hook") == hook and git.get("failed_at") in _ENTRY[hook]:
        return {**_strip_failure(git), "status": git["failed_at"]}
    return git


def _strip_failure(git: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in git.items() if key not in _FAILURE_KEYS}


def _update(git: Mapping[str, Any]) -> StateUpdate:
    return {"git_state": cast(GitState, dict(git))}


def _ok(git: Mapping[str, Any], **changes: Any) -> StateUpdate:
    return _update({**_strip_failure(git), **changes})


def _fail(git: Mapping[str, Any], exc: GitAgentError, hook: GitHook) -> StateUpdate:
    logger.error("%s failed [%s]: %s", hook, exc.code, exc)
    if git.get("status") == "FAILED":
        # A hook called out of turn must not overwrite the retry point of the hook that really failed.
        failed_hook, failed_at = git.get("failed_hook", hook), git.get("failed_at", "NOT_INITIALIZED")
    else:
        failed_hook, failed_at = hook, git.get("status", "NOT_INITIALIZED")
    return _update(
        {
            **git,
            "status": "FAILED",
            "failure_code": exc.code,
            "last_error": str(exc),
            "failed_hook": failed_hook,
            "failed_at": failed_at,
        }
    )


def _expect(git: Mapping[str, Any], status: str) -> None:
    if git.get("status") != status:
        raise GitAgentError("INVALID_REQUEST", f"expected git_state.status {status}, got {git.get('status')}")


def _require(state: Mapping[str, Any], key: str) -> str:
    value = state.get(key)
    if not isinstance(value, str) or not value.strip():
        raise GitAgentError("INVALID_REQUEST", f"state.{key} is required")
    return value.strip()


def _require_ref(state: Mapping[str, Any], key: str) -> str:
    value = _require(state, key)
    if not is_valid_ref_name(value):
        raise GitAgentError("INVALID_REQUEST", f"state.{key} {value!r} is not a valid branch name")
    return value


def _commit_request(raw: Any) -> tuple[list[FileChange], list[FileChange]]:
    if not isinstance(raw, Mapping):
        raise GitAgentError("INVALID_REQUEST", "state.commit_request is required")
    seen: set[str] = set()
    fix_files = _files(raw.get("fix_files"), "fix_files", seen)
    test_files = _files(raw.get("test_files"), "test_files", seen)
    if not fix_files:
        raise GitAgentError("INVALID_REQUEST", "commit_request.fix_files must not be empty")
    return fix_files, test_files


def _files(raw: Any, field: str, seen: set[str]) -> list[FileChange]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise GitAgentError("INVALID_REQUEST", f"commit_request.{field} must be a list")
    files: list[FileChange] = []
    for item in raw:
        path = item.get("path") if isinstance(item, Mapping) else None
        content = item.get("content") if isinstance(item, Mapping) else None
        if not isinstance(path, str) or not isinstance(content, str):
            raise GitAgentError("INVALID_REQUEST", f"commit_request.{field} entries need string 'path' and 'content'")
        if not is_safe_repo_path(path):
            raise GitAgentError("INVALID_REQUEST", f"unsafe repository path {path!r}")
        if path in seen:
            raise GitAgentError("INVALID_REQUEST", f"duplicate path {path!r} in commit_request")
        seen.add(path)
        files.append({"path": path, "content": content})
    return files


def is_safe_repo_path(path: str) -> bool:
    """Relative POSIX path inside the repository, never into `.git`."""
    pure = PurePosixPath(path)
    return (
        bool(path)
        and "\\" not in path
        and ":" not in path
        and not pure.is_absolute()
        and str(pure) == path
        and ".." not in pure.parts
        and bool(pure.parts)
        and pure.parts[0] != ".git"
    )
