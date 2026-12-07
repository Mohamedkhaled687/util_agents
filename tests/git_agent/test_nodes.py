from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeGitHub, Origin

from afrp.utility_agents.git_agent import GitAgent, route_on_git_status

FIX = {"path": "src/calc.cpp", "content": "int add(int a, int b) { return a + b; }\n"}
TEST = {"path": "tests/test_add.cpp", "content": "// add test\n"}


def _state(origin: Origin, base: str = "develop", **extra: Any) -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "repo_url": origin.url,
        "base_branch": base,
        "target_sha": origin.target_sha,
        "jira_key": "AFRP-7",
        "root_cause_summary": "add() subtracts.",
        "gate_3_decision": "PATH_1",
        **extra,
    }


def _step(agent_call, state: dict[str, Any]) -> dict[str, Any]:
    state.update(asyncio.run(agent_call(state)))
    return state["git_state"]


def _ready(agent: GitAgent, origin: Origin, base: str = "develop") -> dict[str, Any]:
    state = _state(origin, base)
    _step(agent.prepare, state)
    _step(agent.reserve, state)
    return state


@pytest.mark.parametrize("base", ["develop", "feat/add-x"])
def test_full_flow_opens_pr_with_two_commits(agent: GitAgent, github: FakeGitHub, origin: Origin, base: str) -> None:
    state = _ready(agent, origin, base)
    assert state["git_state"]["status"] == "BRANCH_RESERVED"

    state["commit_request"] = {"fix_files": [FIX], "test_files": [TEST]}
    git = _step(agent.publish, state)

    assert git["status"] == "PR_OPENED"
    assert git["branch_name"] == "bugfix/AFRP-7"
    assert [c["kind"] for c in git["commits"]] == ["fix", "test"]
    assert git["pr_url"].endswith("/pull/1")
    assert route_on_git_status(state) == "ok"

    writes = [(n, a) for n, a in github.calls if n in ("create_branch", "push_files", "create_pull_request")]
    assert [n for n, _ in writes] == ["create_branch", "push_files", "push_files", "create_pull_request"]
    assert writes[0][1]["from_branch"] == base
    assert writes[1][1]["files"] == [FIX] and writes[1][1]["message"].startswith("fix")
    assert writes[2][1]["files"] == [TEST] and writes[2][1]["message"].startswith("test")
    assert writes[3][1]["base"] == base and writes[3][1]["head"] == "bugfix/AFRP-7"


def test_single_commit_when_no_tests(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    state = _ready(agent, origin)
    state["commit_request"] = {"fix_files": [FIX], "test_files": []}
    git = _step(agent.publish, state)
    assert git["status"] == "PR_OPENED"
    assert github.names().count("push_files") == 1


def test_draft_persists_across_loops(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    state = _ready(agent, origin)
    workspace = Path(state["git_state"]["workspace_path"])
    calc = workspace / "src" / "calc.cpp"

    calc.write_text("attempt 1\n")  # Fixer, then regression fails and loops back
    assert asyncio.run(agent.prepare(state)) == {}  # no Git node resets on loop-back
    assert calc.read_text() == "attempt 1\n"
    calc.write_text(FIX["content"])  # Fixer continues from its draft

    state["commit_request"] = {"fix_files": [{"path": "src/calc.cpp", "content": calc.read_text()}], "test_files": []}
    _step(agent.publish, state)
    pushed = next(a for n, a in github.calls if n == "push_files")
    assert pushed["files"][0]["content"] == FIX["content"]
    assert calc.read_text() == FIX["content"]


def test_stale_base_stops_before_any_remote_write(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    state = _ready(agent, origin)
    origin.commit("develop", {"src/calc.cpp": "someone else's change\n"})

    state["commit_request"] = {"fix_files": [FIX], "test_files": [TEST]}
    git = _step(agent.publish, state)

    assert (git["status"], git["failure_code"]) == ("FAILED", "STALE_BASE")
    assert not {"create_branch", "push_files", "create_pull_request"} & set(github.names())
    assert route_on_git_status(state) == "failed"
    assert Path(git["workspace_path"]).exists()


def test_reserve_adopts_existing_open_pr(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    github.branches["bugfix/AFRP-7"] = "x"
    github.prs.append({"number": 3, "html_url": "https://pr/3", "state": "open",
                       "head": {"ref": "bugfix/AFRP-7"}, "base": {"ref": "develop"}})
    state = _ready(agent, origin)
    assert state["git_state"]["status"] == "PR_OPENED" and state["git_state"]["pr_number"] == 3

    assert asyncio.run(agent.publish(state)) == {}
    assert "create_branch" not in github.names()


def test_reserve_conflict_when_branch_exists_without_pr(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    github.branches["bugfix/AFRP-7"] = "x"
    git = _ready(agent, origin)["git_state"]
    assert (git["status"], git["failure_code"]) == ("FAILED", "BRANCH_CONFLICT")


def test_mcp_failure_records_progress(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    state = _ready(agent, origin)
    github.fail_on.add("create_pull_request")
    state["commit_request"] = {"fix_files": [FIX], "test_files": [TEST]}
    git = _step(agent.publish, state)

    assert (git["status"], git["failure_code"]) == ("FAILED", "MCP_ERROR")
    assert len(git["commits"]) == 2 and git["base_head_sha"]


@pytest.mark.parametrize(
    "request_",
    [
        None,
        {"fix_files": [], "test_files": [TEST]},
        {"fix_files": [{"path": "../evil", "content": ""}]},
        {"fix_files": [{"path": "/abs", "content": ""}]},
        {"fix_files": [{"path": "a\\b", "content": ""}]},
        {"fix_files": [{"path": ".git/config", "content": ""}]},
        {"fix_files": [{"path": "./a", "content": ""}]},
        {"fix_files": [FIX], "test_files": [FIX]},
        {"fix_files": [{"path": "a"}]},
    ],
)
def test_invalid_commit_request(agent: GitAgent, github: FakeGitHub, origin: Origin, request_: Any) -> None:
    state = _ready(agent, origin)
    state["commit_request"] = request_
    git = _step(agent.publish, state)
    assert (git["status"], git["failure_code"]) == ("FAILED", "INVALID_REQUEST")
    assert "create_branch" not in github.names()


def test_hooks_enforce_order(agent: GitAgent, origin: Origin) -> None:
    state = _state(origin)
    git = _step(agent.reserve, state)
    assert git["failure_code"] == "INVALID_REQUEST"


def test_prepare_rejects_bad_base_branch(agent: GitAgent, origin: Origin) -> None:
    git = _step(agent.prepare, _state(origin, base="-evil"))
    assert git["failure_code"] == "INVALID_REQUEST"


def test_cleanup_only_after_pr(agent: GitAgent, origin: Origin) -> None:
    state = _ready(agent, origin)
    workspace = Path(state["git_state"]["workspace_path"])
    assert asyncio.run(agent.cleanup(state)) == {}
    assert workspace.exists()

    state["commit_request"] = {"fix_files": [FIX], "test_files": []}
    _step(agent.publish, state)
    git = _step(agent.cleanup, state)
    assert not workspace.exists() and "workspace_path" not in git and git["status"] == "PR_OPENED"


# ------------------------------------------------------------------ G1: a failed hook resumes, never duplicates


class FlakyGitHub(FakeGitHub):
    """Fails the n-th call of one tool once, before it has any effect."""

    def __init__(self, tool: str, nth: int) -> None:
        super().__init__()
        self._tool, self._nth, self._seen = tool, nth, 0

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if name == self._tool:
            self._seen += 1
            if self._seen == self._nth:
                self.calls.append((name, dict(arguments)))
                raise RuntimeError(f"simulated {name} failure")
        return await super().call_tool(name, arguments)


@pytest.mark.parametrize(
    ("tool", "nth", "failed_at"),
    [
        ("create_branch", 1, "BRANCH_RESERVED"),
        ("push_files", 1, "BRANCH_CREATED"),
        ("push_files", 2, "BRANCH_CREATED"),
        ("create_pull_request", 1, "PUSHED"),
    ],
)
def test_publish_retry_resumes_without_duplicates(config, origin: Origin, tool: str, nth: int, failed_at: str) -> None:
    from contextlib import asynccontextmanager

    from afrp.utility_agents.git_agent import GitHubGateway

    github = FlakyGitHub(tool, nth)

    @asynccontextmanager
    async def factory(base_branch: str):
        yield GitHubGateway(config, github, base_branch)

    agent = GitAgent(config, gateway_factory=factory)
    state = _ready(agent, origin)
    state["commit_request"] = {"fix_files": [FIX], "test_files": [TEST]}

    git = _step(agent.publish, state)
    assert (git["status"], git["failed_hook"], git["failed_at"]) == ("FAILED", "publish", failed_at)

    git = _step(agent.publish, state)
    assert git["status"] == "PR_OPENED", git
    assert "failed_hook" not in git and "failure_code" not in git
    assert [c["kind"] for c in git["commits"]] == ["fix", "test"]
    assert sorted(b for b in github.branches if b.startswith("bugfix/")) == ["bugfix/AFRP-7"]
    assert github._seq == 2, "exactly two commits pushed"
    assert len(github.prs) == 1


def test_retry_of_reserve_and_prepare_resume_their_own_hook(agent: GitAgent, github: FakeGitHub, origin: Origin) -> None:
    state = _state(origin)
    _step(agent.prepare, state)
    github.fail_on.add("list_branches")
    git = _step(agent.reserve, state)
    assert (git["failed_hook"], git["failed_at"]) == ("reserve", "WORKSPACE_READY")

    assert asyncio.run(agent.publish(state))["git_state"]["failed_hook"] == "reserve", "an out-of-turn hook keeps the retry point"
    github.fail_on.clear()
    assert _step(agent.reserve, state)["status"] == "BRANCH_RESERVED"


def test_discard_workspace_resets_for_rebase(agent: GitAgent, origin: Origin) -> None:
    state = _ready(agent, origin)
    workspace = Path(state["git_state"]["workspace_path"])
    assert workspace.is_dir()
    assert _step(lambda s: agent.discard_workspace(s, reset=True), state) == {"status": "NOT_INITIALIZED"}
    assert not workspace.exists()


# ------------------------------------------------------------------ G2-G4: transport timeouts, one repo, config


def test_hanging_mcp_call_times_out_as_mcp_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: Origin) -> None:
    import time

    from afrp.utility_agents.common.mcp_stdio import DockerStdioMcpCaller
    from afrp.utility_agents.git_agent import GitAgentConfig
    from afrp.utility_agents.git_agent.adapters import github_gateway

    class HangingCaller(DockerStdioMcpCaller):
        async def __aenter__(self) -> HangingCaller:
            class Session:
                async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
                    await asyncio.sleep(3600)

            self._session = Session()
            return self

        async def __aexit__(self, *exc_info: object) -> None:
            self._session = None

    monkeypatch.setattr(github_gateway, "DockerStdioMcpCaller", HangingCaller)
    monkeypatch.setenv("GITHUB_PERSONAL_ACCESS_TOKEN", "dummy")
    agent = GitAgent(GitAgentConfig(owner="acme", repo="testbed", workspace_root=tmp_path / "ws", mcp_call_timeout_s=0.2))
    state = _state(origin)
    _step(agent.prepare, state)
    started = time.monotonic()
    git = _step(agent.reserve, state)
    assert (git["status"], git["failure_code"]) == ("FAILED", "MCP_ERROR")
    assert "timeout" in git["last_error"] and time.monotonic() - started < 5


def test_missing_token_is_a_config_error(tmp_path: Path, origin: Origin) -> None:
    from afrp.utility_agents.git_agent import GitAgentConfig

    agent = GitAgent(GitAgentConfig(owner="acme", repo="testbed", workspace_root=tmp_path / "ws"))
    state = _state(origin)
    _step(agent.prepare, state)
    assert _step(agent.reserve, state)["failure_code"] == "CONFIG_ERROR"


def test_repo_url_must_match_the_configured_repository(agent: GitAgent, github: FakeGitHub) -> None:
    state = {
        "repo_url": "https://github.com/someone-else/testbed.git",
        "jira_key": "AFRP-7",
        "git_state": {"status": "WORKSPACE_READY", "base_branch": "develop"},
    }
    git = _step(agent.reserve, state)
    assert (git["status"], git["failure_code"]) == ("FAILED", "INVALID_REQUEST")
    assert github.calls == [], "nothing reaches GitHub"


def test_config_from_env_never_raises_and_reports_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    from afrp.utility_agents.git_agent import GitAgentConfig, github_slug

    for key in ("AFRP_GITHUB_OWNER", "AFRP_GITHUB_REPO"):
        monkeypatch.delenv(key, raising=False)
    config = GitAgentConfig.from_env()
    assert {"AFRP_GITHUB_OWNER is missing or invalid", "AFRP_GITHUB_REPO is missing or invalid"} <= set(config.problems())
    derived = config.for_repo("git@github.com:Acme/Testbed.git", protected_branches=frozenset({"main"}))
    assert (derived.owner, derived.repo, derived.protected_branches) == ("Acme", "Testbed", frozenset({"main"}))
    assert github_slug("https://github.com/acme/testbed") == ("acme", "testbed")
    assert github_slug("/srv/mirrors/testbed.git") is None
