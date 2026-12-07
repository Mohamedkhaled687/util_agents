from __future__ import annotations

import base64
from pathlib import Path

import pytest
from conftest import Origin, git

from afrp.utility_agents.git_agent.adapters.local_git import check_base_drift, cleanup_workspace, git_env, prepare_workspace
from afrp.utility_agents.git_agent.core.errors import GitAgentError


def _prepare(origin: Origin, runs: Path, run_id: str = "run-1") -> Path:
    return prepare_workspace(repo_url=origin.url, target_sha=origin.target_sha, run_id=run_id, runs_dir=runs)


def test_prepare_clones_full_history_detached_at_target(origin: Origin, tmp_path: Path) -> None:
    ws = _prepare(origin, tmp_path / "runs")

    assert git("rev-parse", "HEAD", cwd=ws) == origin.target_sha
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=ws) == "HEAD"
    assert git("rev-parse", "--is-shallow-repository", cwd=ws) == "false"
    assert (ws / "src" / "calc.cpp").is_file()


def test_prepare_is_reentrant_and_keeps_draft(origin: Origin, tmp_path: Path) -> None:
    ws = _prepare(origin, tmp_path / "runs")
    (ws / "src" / "calc.cpp").write_text("draft\n")

    assert _prepare(origin, tmp_path / "runs") == ws
    assert (ws / "src" / "calc.cpp").read_text() == "draft\n"


def test_prepare_rejects_workspace_at_other_commit(origin: Origin, tmp_path: Path) -> None:
    ws = _prepare(origin, tmp_path / "runs")
    git("checkout", "--quiet", "--detach", "origin/feat/add-x", cwd=ws)

    with pytest.raises(GitAgentError) as err:
        _prepare(origin, tmp_path / "runs")
    assert err.value.code == "GIT_ERROR"


@pytest.mark.parametrize(("run_id", "sha"), [("../escape", "a" * 40), ("ok", "not-a-sha"), ("", "a" * 40)])
def test_prepare_validates_inputs(origin: Origin, tmp_path: Path, run_id: str, sha: str) -> None:
    with pytest.raises(GitAgentError) as err:
        prepare_workspace(repo_url=origin.url, target_sha=sha, run_id=run_id, runs_dir=tmp_path)
    assert err.value.code == "INVALID_REQUEST"


def test_prepare_reports_clone_failure(tmp_path: Path) -> None:
    with pytest.raises(GitAgentError) as err:
        prepare_workspace(repo_url=str(tmp_path / "missing.git"), target_sha="a" * 40, run_id="r", runs_dir=tmp_path)
    assert err.value.code == "GIT_ERROR"


@pytest.mark.parametrize("base", ["develop", "feat/add-x"])
def test_drift_guard_passes_when_paths_unchanged(origin: Origin, tmp_path: Path, base: str) -> None:
    ws = _prepare(origin, tmp_path / "runs")
    origin.commit(base, {"docs/unrelated.md": "x\n"})

    head = check_base_drift(
        workspace=ws, repo_url=origin.url, base_branch=base, target_sha=origin.target_sha, paths=["src/calc.cpp"]
    )
    assert head == git("rev-parse", base, cwd=origin.seed)


@pytest.mark.parametrize("base", ["develop", "feat/add-x"])
def test_drift_guard_detects_upstream_change(origin: Origin, tmp_path: Path, base: str) -> None:
    ws = _prepare(origin, tmp_path / "runs")
    origin.commit(base, {"src/calc.cpp": "changed upstream\n"})

    with pytest.raises(GitAgentError) as err:
        check_base_drift(
            workspace=ws, repo_url=origin.url, base_branch=base, target_sha=origin.target_sha,
            paths=["src/calc.cpp", "tests/new_test.cpp"],
        )
    assert err.value.code == "STALE_BASE"
    assert "src/calc.cpp" in str(err.value)


def test_drift_guard_ignores_working_tree_draft(origin: Origin, tmp_path: Path) -> None:
    ws = _prepare(origin, tmp_path / "runs")
    (ws / "src" / "calc.cpp").write_text("fixer draft\n")

    check_base_drift(
        workspace=ws, repo_url=origin.url, base_branch="develop", target_sha=origin.target_sha, paths=["src/calc.cpp"]
    )
    assert (ws / "src" / "calc.cpp").read_text() == "fixer draft\n"


def test_drift_guard_missing_base_branch(origin: Origin, tmp_path: Path) -> None:
    ws = _prepare(origin, tmp_path / "runs")
    with pytest.raises(GitAgentError) as err:
        check_base_drift(workspace=ws, repo_url=origin.url, base_branch="nope", target_sha=origin.target_sha, paths=[])
    assert err.value.code == "GIT_ERROR"


def test_cleanup_removes_run_folder(origin: Origin, tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    ws = _prepare(origin, runs)
    cleanup_workspace(ws, runs)
    assert not ws.exists()


def test_cleanup_refuses_paths_outside_runs(tmp_path: Path) -> None:
    outside = tmp_path / "precious"
    outside.mkdir()
    with pytest.raises(GitAgentError):
        cleanup_workspace(outside, tmp_path / "runs")
    assert outside.exists()


def test_token_only_in_env_header_for_https() -> None:
    env = git_env("https://github.com/acme/testbed.git", "secret-token")
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert base64.b64encode(b"x-access-token:secret-token").decode() in env["GIT_CONFIG_VALUE_0"]
    assert "GIT_CONFIG_COUNT" not in git_env("/local/path", "secret-token")
    assert "GIT_CONFIG_COUNT" not in git_env("https://github.com/acme/testbed.git", None)
