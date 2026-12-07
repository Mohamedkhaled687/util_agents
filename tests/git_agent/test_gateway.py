from __future__ import annotations

import asyncio

import pytest
from conftest import FakeGitHub

from afrp.utility_agents.git_agent import GitAgentConfig, GitAgentError, GitHubGateway

BRANCH = "bugfix/AFRP-1"


def _gw(config: GitAgentConfig, github: FakeGitHub, base: str = "develop") -> GitHubGateway:
    return GitHubGateway(config, github, base)


@pytest.mark.parametrize("branch", ["main", "develop", "feature/x", "bugfix/afrp-1", "bugfix/AFRP-1/x"])
def test_head_guard_rejects(config: GitAgentConfig, github: FakeGitHub, branch: str) -> None:
    with pytest.raises(GitAgentError) as err:
        _gw(config, github).validate_head(branch)
    assert err.value.code == "INVALID_REQUEST"


def test_head_guard_rejects_base_branch_itself(config: GitAgentConfig, github: FakeGitHub) -> None:
    with pytest.raises(GitAgentError):
        _gw(config, github, base=BRANCH).validate_head(BRANCH)


@pytest.mark.parametrize("base", ["", "-x", "a..b", "/x", "x/", "x.lock", "a b"])
def test_invalid_base_branch_rejected(config: GitAgentConfig, github: FakeGitHub, base: str) -> None:
    with pytest.raises(GitAgentError):
        _gw(config, github, base)


def test_create_branch_always_uses_run_base(config: GitAgentConfig, github: FakeGitHub) -> None:
    asyncio.run(_gw(config, github, "feat/add-x").create_branch(BRANCH))
    assert github.calls[-1] == (
        "create_branch",
        {"owner": "acme", "repo": "testbed", "branch": BRANCH, "from_branch": "feat/add-x"},
    )


def test_branch_exists_pages_through_results(config: GitAgentConfig) -> None:
    github = FakeGitHub(branches=tuple(f"b{i:03}" for i in range(150)) + (BRANCH,))
    gw = _gw(config, github)
    assert asyncio.run(gw.branch_exists(BRANCH)) is True
    assert asyncio.run(gw.branch_exists("bugfix/AFRP-2")) is False
    assert [c[1]["page"] for c in github.calls if c[0] == "list_branches"] == [1, 2, 1, 2]


def test_find_open_pr_filters_by_head_and_base(config: GitAgentConfig, github: FakeGitHub) -> None:
    github.prs.append({"number": 7, "html_url": "u7", "state": "open", "head": {"ref": BRANCH}, "base": {"ref": "main"}})
    gw = _gw(config, github)
    assert asyncio.run(gw.find_open_pr(BRANCH)) is None

    github.prs.append({"number": 8, "html_url": "u8", "state": "open", "head": {"ref": BRANCH}, "base": {"ref": "develop"}})
    pr = asyncio.run(gw.find_open_pr(BRANCH))
    assert (pr.number, pr.url) == (8, "u8")
    assert github.calls[-1][1]["head"] == f"acme:{BRANCH}"


def test_push_files_returns_commit_sha(config: GitAgentConfig, github: FakeGitHub) -> None:
    gw = _gw(config, github)
    asyncio.run(gw.create_branch(BRANCH))
    sha = asyncio.run(gw.push_files(BRANCH, [{"path": "a.txt", "content": "x"}], "fix: a"))
    assert sha == github.branches[BRANCH]


def test_pr_number_parsed_from_url_when_missing(config: GitAgentConfig) -> None:
    class Minimal(FakeGitHub):
        def _create_pull_request(self, a):  # type: ignore[override]
            return {"url": "https://github.com/acme/testbed/pull/42"}

    pr = asyncio.run(_gw(config, Minimal()).create_pull_request(BRANCH, "t", "b"))
    assert pr.number == 42


def test_transport_errors_become_mcp_error(config: GitAgentConfig, github: FakeGitHub) -> None:
    github.fail_on.add("create_branch")
    with pytest.raises(GitAgentError) as err:
        asyncio.run(_gw(config, github).create_branch(BRANCH))
    assert err.value.code == "MCP_ERROR"


def test_missing_sha_is_mcp_error(config: GitAgentConfig) -> None:
    class NoSha(FakeGitHub):
        def _push_files(self, a):  # type: ignore[override]
            return {"ok": True}

    with pytest.raises(GitAgentError) as err:
        asyncio.run(_gw(config, NoSha()).push_files(BRANCH, [], "fix: a"))
    assert err.value.code == "MCP_ERROR"
