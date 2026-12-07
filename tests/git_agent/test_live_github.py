"""Live end-to-end run against a real GitHub sandbox repo. Opt-in: `pytest -m github`.

Required env (shell or afrp/.env): AFRP_GITHUB_OWNER, AFRP_GITHUB_REPO, GITHUB_PERSONAL_ACCESS_TOKEN, Docker on PATH.
Optional: AFRP_LIVE_BASE_BRANCH (default develop); GOOGLE_API_KEY to draft texts with Gemini.
Leaves one PR + branch open for manual inspection.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from afrp.utility_agents.git_agent import GitAgent, GitAgentConfig, make_gemini_text_generator
from afrp.utility_agents.git_agent.adapters.local_git import git_env

pytestmark = pytest.mark.github

_REQUIRED = ("AFRP_GITHUB_OWNER", "AFRP_GITHUB_REPO", "GITHUB_PERSONAL_ACCESS_TOKEN")


@pytest.fixture
def live_config(live_env: None, tmp_path: Path) -> GitAgentConfig:
    missing = [k for k in _REQUIRED if not os.environ.get(k)]
    if missing or shutil.which("docker") is None:
        pytest.skip(f"live GitHub test needs {missing or 'docker'}")
    return GitAgentConfig(owner=os.environ["AFRP_GITHUB_OWNER"], repo=os.environ["AFRP_GITHUB_REPO"], workspace_root=tmp_path)


def test_live_publish(live_config: GitAgentConfig) -> None:
    base = os.environ.get("AFRP_LIVE_BASE_BRANCH", "develop")
    url = f"https://github.com/{live_config.owner}/{live_config.repo}.git"
    head = subprocess.run(
        ["git", "ls-remote", url, f"refs/heads/{base}"],
        capture_output=True, text=True, check=True, env=git_env(url, live_config.token()),
    )
    key = f"AFRP-{int(time.time())}"
    state = {
        "run_id": key.lower(), "repo_url": url, "base_branch": base, "target_sha": head.stdout.split()[0],
        "jira_key": key, "gate_3_decision": "PATH_2", "root_cause_summary": "Live smoke test.",
    }
    agent = GitAgent(live_config, text_generator=make_gemini_text_generator())

    for node in (agent.prepare, agent.reserve):
        state.update(asyncio.run(node(state)))
        assert state["git_state"]["status"] != "FAILED", state["git_state"]

    state["commit_request"] = {
        "fix_files": [{"path": f"afrp_live/{key}.txt", "content": "fix\n"}],
        "test_files": [{"path": f"afrp_live/{key}_test.txt", "content": "test\n"}],
    }
    state.update(asyncio.run(agent.publish(state)))
    assert state["git_state"]["status"] == "PR_OPENED", state["git_state"]
