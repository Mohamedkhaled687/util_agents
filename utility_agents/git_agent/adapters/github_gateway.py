"""Allowlisted access to the official github-mcp-server. Never bind this to an LLM."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from ...common.mcp_stdio import DockerStdioMcpCaller, McpCallerError
from ..core.config import BRANCH_PATTERN, GitAgentConfig
from ..core.errors import GitAgentError
from ..core.state import FileChange

_REF_NAME_RE = re.compile(r"(?![-/.])(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]+(?<![./])")
_PR_NUMBER_IN_URL = re.compile(r"/pulls?/(\d+)")
_PAGE_SIZE = 100


class ToolCaller(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


@dataclass(frozen=True, slots=True)
class PullRequestRef:
    number: int
    url: str


def is_valid_ref_name(name: str) -> bool:
    return bool(_REF_NAME_RE.fullmatch(name)) and not name.endswith(".lock")


class GitHubGateway:
    """One run, one repo, one base branch. owner/repo/base are fixed at construction so callers cannot redirect writes."""

    def __init__(self, config: GitAgentConfig, caller: ToolCaller, base_branch: str) -> None:
        if not is_valid_ref_name(base_branch):
            raise GitAgentError("INVALID_REQUEST", f"invalid base branch {base_branch!r}")
        self._config = config
        self._caller = caller
        self.base_branch = base_branch

    def validate_head(self, branch: str) -> None:
        if not BRANCH_PATTERN.fullmatch(branch):
            raise GitAgentError("INVALID_REQUEST", f"branch {branch!r} must match {BRANCH_PATTERN.pattern}")
        if branch == self.base_branch or branch in self._config.protected_branches:
            raise GitAgentError("INVALID_REQUEST", f"branch {branch!r} is protected or equals the base branch")

    async def branch_exists(self, branch: str) -> bool:
        page = 1
        while True:
            items = _as_list(await self._call("list_branches", {"page": page, "perPage": _PAGE_SIZE}))
            if any(item.get("name") == branch for item in items):
                return True
            if len(items) < _PAGE_SIZE:
                return False
            page += 1

    async def find_open_pr(self, branch: str) -> PullRequestRef | None:
        items = _as_list(
            await self._call(
                "list_pull_requests",
                {"state": "open", "head": f"{self._config.owner}:{branch}", "base": self.base_branch, "perPage": _PAGE_SIZE},
            )
        )
        for item in items:
            head_ref = (item.get("head") or {}).get("ref", branch)
            base_ref = (item.get("base") or {}).get("ref", self.base_branch)
            if head_ref == branch and base_ref == self.base_branch:
                return _pr_ref(item)
        return None

    async def create_branch(self, branch: str) -> None:
        self.validate_head(branch)
        await self._call("create_branch", {"branch": branch, "from_branch": self.base_branch})

    async def push_files(self, branch: str, files: Sequence[FileChange], message: str) -> str:
        """One atomic commit on `branch`; returns the new commit SHA."""
        self.validate_head(branch)
        result = await self._call(
            "push_files",
            {"branch": branch, "message": message, "files": [{"path": f["path"], "content": f["content"]} for f in files]},
        )
        sha = ((result.get("object") or {}).get("sha") or result.get("sha")) if isinstance(result, dict) else None
        if not isinstance(sha, str) or not sha:
            raise GitAgentError("MCP_ERROR", f"push_files returned no commit SHA: {str(result)[:200]}")
        return sha

    async def create_pull_request(self, branch: str, title: str, body: str) -> PullRequestRef:
        self.validate_head(branch)
        result = await self._call(
            "create_pull_request",
            {"title": title, "body": body, "head": branch, "base": self.base_branch, "draft": False},
        )
        if not isinstance(result, dict):
            raise GitAgentError("MCP_ERROR", f"create_pull_request returned {str(result)[:200]}")
        return _pr_ref(result)

    async def _call(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            return await self._caller.call_tool(name, {"owner": self._config.owner, "repo": self._config.repo, **arguments})
        except GitAgentError:
            raise
        except Exception as exc:
            raise GitAgentError("MCP_ERROR", f"{name} failed: {exc}") from exc


def _as_list(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    if isinstance(result, dict):
        for key in ("items", "branches", "pull_requests"):
            if isinstance(result.get(key), list):
                return _as_list(result[key])
    return []


def _pr_ref(item: dict[str, Any]) -> PullRequestRef:
    url = str(item.get("html_url") or item.get("url") or "")
    number = item.get("number")
    if not isinstance(number, int):
        match = _PR_NUMBER_IN_URL.search(url)
        number = int(match.group(1)) if match else None
    if number is None or not url:
        raise GitAgentError("MCP_ERROR", f"cannot read pull request number/url from {str(item)[:200]}")
    return PullRequestRef(number=number, url=url)


GatewayFactory = Callable[[str], AbstractAsyncContextManager[GitHubGateway]]


def stdio_gateway_factory(config: GitAgentConfig) -> GatewayFactory:
    """Pinned github-mcp-server over stdio, with startup and per-call timeouts (shared `DockerStdioMcpCaller`)."""

    @asynccontextmanager
    async def open_gateway(base_branch: str) -> AsyncIterator[GitHubGateway]:
        token = config.token()
        if not token:
            raise GitAgentError("CONFIG_ERROR", f"environment variable {config.token_env} is not set")
        caller = DockerStdioMcpCaller(
            config.mcp_image,
            {"GITHUB_PERSONAL_ACCESS_TOKEN": token, "GITHUB_TOOLSETS": config.mcp_toolsets},
            startup_timeout_s=config.mcp_startup_timeout_s,
            call_timeout_s=config.mcp_call_timeout_s,
        )
        try:
            await caller.__aenter__()
        except McpCallerError as exc:
            raise GitAgentError("MCP_ERROR", str(exc)) from exc
        try:
            yield GitHubGateway(config, caller, base_branch)
        finally:
            await caller.__aexit__(None, None, None)

    return open_gateway
