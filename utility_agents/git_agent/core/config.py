from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

BRANCH_PATTERN = re.compile(r"bugfix/[A-Z][A-Z0-9]+-[0-9]+")
DEFAULT_MCP_IMAGE = "ghcr.io/github/github-mcp-server"
DEFAULT_WORKSPACE_ROOT = Path.home() / ".afrp" / "workspace"

_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SCP_URL = re.compile(r"^[\w.-]+@(?P<host>[\w.-]+):(?P<path>.+)$")


@dataclass(frozen=True, slots=True)
class GitAgentConfig:
    owner: str
    repo: str
    workspace_root: Path = DEFAULT_WORKSPACE_ROOT
    protected_branches: frozenset[str] = frozenset({"main", "develop"})
    mcp_image: str = DEFAULT_MCP_IMAGE
    mcp_toolsets: str = "repos,pull_requests"
    token_env: str = "GITHUB_PERSONAL_ACCESS_TOKEN"
    git_timeout_s: float = 300.0
    mcp_startup_timeout_s: float = 120.0
    mcp_call_timeout_s: float = 60.0
    redact_patterns: tuple[str, ...] = ()

    @property
    def runs_dir(self) -> Path:
        return self.workspace_root / "runs"

    def token(self) -> str | None:
        return os.environ.get(self.token_env) or None

    def problems(self, *, include_token: bool = True) -> list[str]:
        """Static configuration errors; an empty list means the GitHub hooks can run.

        The agent itself checks with `include_token=False`: the token is checked where it is used (the MCP gateway
        factory), so injected gateways in tests and demos need none.
        """
        issues: list[str] = []
        if not _NAME_RE.fullmatch(self.owner or ""):
            issues.append("AFRP_GITHUB_OWNER is missing or invalid")
        if not _NAME_RE.fullmatch(self.repo or ""):
            issues.append("AFRP_GITHUB_REPO is missing or invalid")
        if include_token and self.token() is None:
            issues.append(f"{self.token_env} is not set")
        for pattern in self.redact_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                issues.append(f"invalid redaction pattern {pattern!r}: {exc}")
        return issues

    def for_repo(self, repo_url: str, *, protected_branches: frozenset[str] | None = None) -> GitAgentConfig:
        """Per-product copy whose owner/repo come from the repository URL (one source of truth, fix G3)."""
        slug = github_slug(repo_url)
        if slug is None:
            raise ValueError(f"{repo_url!r} is not a GitHub repository URL")
        owner, repo = slug
        changes: dict[str, object] = {"owner": owner, "repo": repo}
        if protected_branches is not None:
            changes["protected_branches"] = frozenset(protected_branches)
        return replace(self, **changes)  # type: ignore[arg-type]

    @classmethod
    def from_env(cls) -> GitAgentConfig:
        """Never raises for missing values: `problems()` reports them, so a run fails with CONFIG_ERROR, not KeyError."""
        env = os.environ
        protected = env.get("AFRP_PROTECTED_BRANCHES", "main,develop")
        root = env.get("AFRP_WORKSPACE_ROOT")
        patterns = tuple(p.strip() for p in env.get("AFRP_GIT_REDACT_PATTERNS", "").split(",") if p.strip())
        return cls(
            owner=env.get("AFRP_GITHUB_OWNER", "").strip(),
            repo=env.get("AFRP_GITHUB_REPO", "").strip(),
            workspace_root=Path(root).expanduser().resolve() if root else DEFAULT_WORKSPACE_ROOT,
            protected_branches=frozenset(b.strip() for b in protected.split(",") if b.strip()),
            mcp_image=env.get("AFRP_GITHUB_MCP_IMAGE") or DEFAULT_MCP_IMAGE,
            redact_patterns=patterns,
        )


def github_slug(repo_url: str) -> tuple[str, str] | None:
    """(owner, repo) of a github.com URL (https or scp-style ssh); None for any other remote, e.g. a local mirror."""
    url = (repo_url or "").strip()
    scp = _SCP_URL.match(url)
    if scp:
        host, path = scp.group("host"), scp.group("path")
    else:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http", "ssh", "git"):
            return None
        host, path = parts.hostname or "", parts.path
    if host.lower() not in ("github.com", "www.github.com"):
        return None
    segments = [s for s in path.strip("/").split("/") if s]
    if len(segments) != 2:
        return None
    owner, repo = segments[0], segments[1].removesuffix(".git")
    if not (_NAME_RE.fullmatch(owner) and _NAME_RE.fullmatch(repo)):
        return None
    return owner, repo
