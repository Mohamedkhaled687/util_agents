"""Local stdio MCP interface to the AFRP utility agents."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from .common.redact import Redactor
from .confluence_agent import ConfluenceAgent, ConfluenceAgentConfig
from .git_agent import GitAgent, GitAgentConfig
from .git_agent.adapters.github_gateway import is_valid_ref_name
from .git_agent.core.config import BRANCH_PATTERN, github_slug

RunState = dict[str, Any]
CommitSHA = Annotated[str, Field(pattern=r"^[0-9a-fA-F]{7,}$")]
GateDecision = Literal["PATH_1", "PATH_2"]


class FileChange(BaseModel):
    path: str = Field(description="Repository-relative POSIX path.")
    content: str = Field(description="Complete text file contents.")


class CommitRequest(BaseModel):
    fix_files: list[FileChange] = Field(min_length=1)
    test_files: list[FileChange] = Field(default_factory=list)


def _web_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and parts.username is None


def create_server(
    git_config: GitAgentConfig,
    docs_config: ConfluenceAgentConfig,
    *,
    git: GitAgent | None = None,
    docs: ConfluenceAgent | None = None,
) -> MCPServer:
    server = MCPServer("afrp-utilities")
    git = git if git is not None else GitAgent(git_config)
    docs = docs if docs is not None else ConfluenceAgent(docs_config)
    runs: dict[str, RunState] = {}
    lock = asyncio.Lock()
    redact = Redactor()
    read = ToolAnnotations(read_only_hint=True)
    local = ToolAnnotations(destructive_hint=False, open_world_hint=False)
    remote = ToolAnnotations(destructive_hint=True)
    cleanup = ToolAnnotations(destructive_hint=True, open_world_hint=False)

    def get_run(run_id: str) -> RunState:
        if run_id not in runs:
            raise ToolError("Unknown run_id. Run IDs belong to the current MCP server process.")
        return runs[run_id]

    def summary(state: RunState) -> dict[str, Any]:
        docs_state = dict(state.get("confluence_state", {}))
        git_state = state.get("git_state", {})
        for key in ("ticket", "design", "record"):
            if key in docs_state:
                docs_state[key] = {
                    field: value for field, value in docs_state[key].items()
                    if field in {"status", "page_id", "url", "title", "version", "closed_status",
                                 "failure_code", "last_error", "warnings"}
                }
        return redact.deep({
            "run_id": state["run_id"],
            "jira_key": state["jira_key"],
            "base_branch": state.get("base_branch"),
            "target_sha": state.get("target_sha"),
            "pr_url": git_state.get("pr_url") or state.get("record_inputs", {}).get("record_pr_url"),
            "git_state": git_state,
            "confluence_state": docs_state,
        })

    @server.tool(annotations=read)
    def configuration() -> dict[str, Any]:
        """Show configured targets and environment problems. Makes no remote calls."""
        return redact.deep({
            "github": {"owner": git_config.owner, "repo": git_config.repo, "problems": git_config.problems()},
            "confluence": {
                "space_key": docs_config.space_key,
                "enabled": docs_config.enabled,
                "problems": docs_config.problems() if docs_config.enabled else [],
            },
        })

    @server.tool(annotations=local)
    async def run_start(jira_key: str, jira_url: str | None = None) -> dict[str, Any]:
        """Start a utility run for an existing Jira key. Keep the returned run_id for later calls."""
        if not BRANCH_PATTERN.fullmatch(f"bugfix/{jira_key}"):
            raise ToolError("Use a Jira key such as DEMO-42.")
        if jira_url and not _web_url(jira_url):
            raise ToolError("jira_url must be an HTTPS URL without credentials.")
        async with lock:
            run_id = uuid4().hex
            state = {"run_id": run_id, "jira_key": jira_key, "jira_url": jira_url}
            runs[run_id] = state
            return summary(state)

    @server.tool(annotations=read)
    async def run_status(run_id: str) -> dict[str, Any]:
        """Return Git progress, the PR link, and Confluence page statuses for this run."""
        async with lock:
            return summary(get_run(run_id))

    @server.tool(annotations=ToolAnnotations(destructive_hint=False))
    async def git_prepare(run_id: str, base_branch: str, target_sha: CommitSHA) -> dict[str, Any]:
        """Clone the configured GitHub repository locally and check out the supplied commit."""
        problems = git_config.problems(include_token=False)
        if problems:
            raise ToolError(redact("; ".join(problems)))
        repo_url = f"https://github.com/{git_config.owner}/{git_config.repo}.git"
        if (
            github_slug(repo_url) != (git_config.owner, git_config.repo)
            or {git_config.owner, git_config.repo} & {".", ".."}
            or not is_valid_ref_name(base_branch)
        ):
            raise ToolError("Configure a valid GitHub owner/repository and supply a valid base branch.")
        async with lock:
            state = get_run(run_id)
            target = {"base_branch": base_branch, "target_sha": target_sha.lower(), "repo_url": repo_url}
            if "repo_url" in state and any(state[key] != value for key, value in target.items()):
                raise ToolError("This run already has a Git target. Start a new run to change it.")
            state.update(target)
            state.update(await git.prepare(state))
            return summary(state)

    @server.tool(annotations=read)
    async def git_reserve(run_id: str) -> dict[str, Any]:
        """Check remote branch availability after prepare. May adopt an existing open PR."""
        async with lock:
            state = get_run(run_id)
            progress = state.get("git_state", {})
            if progress.get("status") in {"BRANCH_RESERVED", "PR_OPENED"}:
                return summary(state)
            if progress.get("status") != "WORKSPACE_READY" and progress.get("failed_hook") != "reserve":
                raise ToolError("Complete git_prepare before reserving a branch.")
            state.update(await git.reserve(state))
            return summary(state)

    @server.tool(annotations=remote)
    async def git_publish(
        run_id: str,
        commit_request: CommitRequest,
        gate_3_decision: GateDecision,
        root_cause_summary: str = "",
    ) -> dict[str, Any]:
        """Publish reviewed, approved file contents to GitHub as fix/test commits and a PR."""
        async with lock:
            state = get_run(run_id)
            progress = state.get("git_state", {})
            status = progress.get("status")
            if status == "PR_OPENED":
                return summary(state)
            if status != "BRANCH_RESERVED" and progress.get("failed_hook") != "publish":
                raise ToolError("Complete git_prepare and git_reserve before publication.")
            request = {
                "commit_request": commit_request.model_dump(),
                "gate_3_decision": gate_3_decision,
                "root_cause_summary": root_cause_summary,
            }
            digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
            previous = state.get("publish_digest")
            if previous is not None and previous != digest:
                raise ToolError("Keep the original publish inputs when retrying a potentially partial write.")
            state["publish_digest"] = digest
            state.update(await git.publish({**state, **request}))
            progress = state.get("git_state", {})
            if progress.get("failure_code") in {"INVALID_REQUEST", "CONFIG_ERROR", "STALE_BASE"} and (
                progress.get("failed_at") == "BRANCH_RESERVED" and previous is None
            ):
                state.pop("publish_digest")
            return summary(state)

    @server.tool(annotations=cleanup)
    async def git_cleanup(run_id: str) -> dict[str, Any]:
        """Delete the local run clone after successful PR publication and completed handoff."""
        async with lock:
            state = get_run(run_id)
            state.update(await git.cleanup(state))
            return summary(state)

    @server.tool(annotations=read)
    async def confluence_preflight(run_id: str) -> dict[str, Any]:
        """Check Confluence credentials, space, and optional parent page."""
        async with lock:
            state = get_run(run_id)
            state.update(await docs.preflight(state))
            return summary(state)

    @server.tool(annotations=remote)
    async def confluence_publish_design(
        run_id: str,
        analysis_report: dict[str, Any],
        execution_plan: dict[str, Any],
        revision_reason: str = "",
    ) -> dict[str, Any]:
        """Publish the approved Investigation and Design page from canonical AFRP evidence."""
        if not analysis_report or not execution_plan:
            raise ToolError("Provide a nonempty analysis_report and execution_plan.")
        async with lock:
            state = get_run(run_id)
            state.update(analysis_report=analysis_report, execution_plan=execution_plan, revision_reason=revision_reason)
            state.update(await docs.publish_design(state))
            return summary(state)

    @server.tool(annotations=remote)
    async def confluence_publish_record(
        run_id: str,
        patch_diff: str,
        local_test_results: dict[str, Any],
        gate_3_decision: GateDecision,
        regression_test_results: dict[str, Any] | None = None,
        pr_url: str | None = None,
        reviewer_result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Publish the Final Implementation Record using an existing PR and actual test evidence."""
        if not patch_diff.strip() or not local_test_results:
            raise ToolError("Provide a patch diff and actual local test results.")
        if gate_3_decision == "PATH_1" and not regression_test_results:
            raise ToolError("PATH_1 requires actual regression test results.")
        async with lock:
            state = get_run(run_id)
            managed_pr = state.get("git_state", {}).get("pr_url")
            if managed_pr and pr_url and managed_pr != pr_url:
                raise ToolError("pr_url must match the PR already recorded by the Git Agent.")
            link = managed_pr or pr_url
            if not link or not _web_url(link):
                raise ToolError("Provide an existing PR's HTTPS URL or publish through the Git Agent first.")
            state["record_inputs"] = {
                "patch_diff": patch_diff,
                "local_test_results": local_test_results,
                "gate_3_decision": gate_3_decision,
                "regression_test_results": regression_test_results,
                "reviewer_result": reviewer_result,
                "record_pr_url": link,
            }
            state.update(await docs.publish_record(record_state(state)))
            return summary(state)

    def record_state(state: RunState) -> RunState:
        inputs = dict(state.get("record_inputs", {}))
        link = inputs.pop("record_pr_url", None)
        git_state = dict(state.get("git_state", {}))
        if not link:
            git_state.pop("pr_url", None)
            return {**state, "git_state": git_state}
        if git_state.get("pr_url") not in (None, link):
            git_state = {}
        return {**state, **inputs, "git_state": {**git_state, "pr_url": link}}

    @server.tool(annotations=local)
    async def confluence_skip_docs(run_id: str) -> dict[str, Any]:
        """Skip further documentation for this run. Previously published pages stay published."""
        async with lock:
            state = get_run(run_id)
            state.update(docs.skip_docs(state))
            return summary(state)

    @server.tool(annotations=remote)
    async def confluence_retry_docs(run_id: str) -> dict[str, Any]:
        """Re-run preflight and retry eligible unpublished pages with the evidence already supplied."""
        async with lock:
            state = get_run(run_id)
            state.update(await docs.retry_docs(record_state(state)))
            return summary(state)

    @server.tool(annotations=remote)
    async def confluence_mark_closed(run_id: str, status: str, reason: str = "") -> dict[str, Any]:
        """Mark the published design page closed for a run that ended without a fix."""
        if not status.strip():
            raise ToolError("Provide the actual closure status.")
        async with lock:
            state = get_run(run_id)
            if state.get("git_state", {}).get("pr_url") or state.get("record_inputs"):
                raise ToolError("Use closure for runs that ended without a PR.")
            state.update(await docs.mark_closed(state, status=status.strip(), reason=reason))
            return summary(state)

    return server


def main() -> None:
    create_server(GitAgentConfig.from_env(), ConfluenceAgentConfig.from_env()).run("stdio")


if __name__ == "__main__":
    main()
