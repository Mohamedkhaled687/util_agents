from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from afrp.utility_agents.git_agent import GitAgent, GitAgentConfig, GitHubGateway

OWNER, REPO = "acme", "testbed"
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Expose afrp/.env to live tests only; real environment variables win, and nothing leaks to other tests."""
    dotenv = pytest.importorskip("dotenv")
    for key, value in dotenv.dotenv_values(ENV_FILE).items():
        if value and not os.environ.get(key):
            monkeypatch.setenv(key, value)


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


_IDENTITY = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "AFRP Test",
    "GIT_AUTHOR_EMAIL": "afrp@test.local",
    "GIT_COMMITTER_NAME": "AFRP Test",
    "GIT_COMMITTER_EMAIL": "afrp@test.local",
}


def _isolate(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    empty = root / "empty.gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    # Editors (e.g. VS Code) inject git config through GIT_CONFIG_COUNT/KEY_n/VALUE_n; drop it for hermetic runs.
    for key in list(os.environ):
        if key == "GIT_CONFIG_COUNT" or key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            monkeypatch.delenv(key)
    for key, value in _IDENTITY.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GITHUB_PERSONAL_ACCESS_TOKEN", raising=False)


@pytest.fixture(autouse=True)
def isolated_git(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not request.node.get_closest_marker("github"):
        _isolate(monkeypatch, tmp_path)


@dataclass
class Origin:
    """Bare repo acting as GitHub; `seed` is a scratch clone used to push upstream commits."""

    path: Path
    seed: Path
    target_sha: str

    @property
    def url(self) -> str:
        return str(self.path)

    def commit(self, branch: str, files: dict[str, str], message: str = "upstream change") -> str:
        if git("symbolic-ref", "--short", "HEAD", cwd=self.seed) != branch:
            git("checkout", "--quiet", branch, cwd=self.seed)
        for rel, content in files.items():
            target = self.seed / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", message, cwd=self.seed)
        git("push", "--quiet", "origin", branch, cwd=self.seed)
        return git("rev-parse", "HEAD", cwd=self.seed)


@pytest.fixture(scope="session")
def origin_template(tmp_path_factory: pytest.TempPathFactory) -> Origin:
    """Built once per session (git is slow to spawn on Windows); each test gets a copy."""
    root = tmp_path_factory.mktemp("origin-template")
    with pytest.MonkeyPatch.context() as mp:
        _isolate(mp, root)
        bare = root / "origin.git"
        git("init", "--quiet", "--bare", "--initial-branch=main", str(bare), cwd=root)
        seed = root / "seed"
        git("clone", "--quiet", str(bare), str(seed), cwd=root)
        git("checkout", "--quiet", "-B", "main", cwd=seed)
        repo = Origin(path=bare, seed=seed, target_sha="")
        repo.commit("main", {"src/calc.cpp": "int add(int a, int b) { return a - b; }\n", "tests/test_calc.cpp": "// t\n"}, "init")
        git("checkout", "--quiet", "-b", "develop", cwd=seed)
        git("push", "--quiet", "origin", "develop", cwd=seed)
        repo.target_sha = git("rev-parse", "HEAD", cwd=seed)
        git("checkout", "--quiet", "-b", "feat/add-x", cwd=seed)
        repo.commit("feat/add-x", {"src/x.cpp": "int x() { return 1; }\n"}, "feat: add x")
    return repo


@pytest.fixture
def origin(origin_template: Origin, tmp_path: Path) -> Origin:
    bare = Path(shutil.copytree(origin_template.path, tmp_path / "origin.git"))
    seed = Path(shutil.copytree(origin_template.seed, tmp_path / "seed"))
    git("remote", "set-url", "origin", str(bare), cwd=seed)
    return Origin(path=bare, seed=seed, target_sha=origin_template.target_sha)


class FakeGitHub:
    """In-memory stand-in for github-mcp-server, speaking the same tool names and argument shapes."""

    def __init__(self, branches: tuple[str, ...] = ("main", "develop", "feat/add-x")) -> None:
        self.branches: dict[str, str] = {name: f"{name}-head" for name in branches}
        self.prs: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_on: set[str] = set()
        self._seq = 0

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, dict(arguments)))
        if name in self.fail_on:
            raise RuntimeError(f"simulated {name} failure")
        assert (arguments["owner"], arguments["repo"]) == (OWNER, REPO)
        return getattr(self, f"_{name}")(arguments)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def _list_branches(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        names = sorted(self.branches)
        start = (a["page"] - 1) * a["perPage"]
        return [{"name": n, "commit": {"sha": self.branches[n]}} for n in names[start : start + a["perPage"]]]

    def _list_pull_requests(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        head = a["head"].split(":", 1)[1]
        return [p for p in self.prs if p["state"] == a["state"] and p["head"]["ref"] == head and p["base"]["ref"] == a["base"]]

    def _create_branch(self, a: dict[str, Any]) -> dict[str, Any]:
        if a["branch"] in self.branches:
            raise RuntimeError("Reference already exists")
        self.branches[a["branch"]] = self.branches[a["from_branch"]]
        return {"ref": f"refs/heads/{a['branch']}", "object": {"sha": self.branches[a["branch"]]}}

    def _push_files(self, a: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        sha = f"{self._seq:040x}"
        self.branches[a["branch"]] = sha
        return {"ref": f"refs/heads/{a['branch']}", "object": {"sha": sha}}

    def _create_pull_request(self, a: dict[str, Any]) -> dict[str, Any]:
        number = len(self.prs) + 1
        pr = {
            "number": number,
            "html_url": f"https://github.com/{OWNER}/{REPO}/pull/{number}",
            "state": "open",
            "head": {"ref": a["head"]},
            "base": {"ref": a["base"]},
            "title": a["title"],
            "body": a["body"],
        }
        self.prs.append(pr)
        return pr


@pytest.fixture
def config(tmp_path: Path) -> GitAgentConfig:
    return GitAgentConfig(owner=OWNER, repo=REPO, workspace_root=tmp_path / "ws")


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def agent(config: GitAgentConfig, github: FakeGitHub) -> GitAgent:
    @asynccontextmanager
    async def factory(base_branch: str) -> AsyncIterator[GitHubGateway]:
        yield GitHubGateway(config, github, base_branch)

    return GitAgent(config, gateway_factory=factory)
