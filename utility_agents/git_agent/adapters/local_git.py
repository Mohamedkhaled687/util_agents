"""Local git operations. Read-only with respect to the remote: nothing here pushes."""

from __future__ import annotations

import base64
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from ..core.errors import GitAgentError

_SHA_RE = re.compile(r"[0-9a-fA-F]{7,40}")
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def git_env(repo_url: str, token: str | None) -> dict[str, str]:
    """Environment for git subprocesses; the token travels as an env-scoped header, never in argv or .git/config."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LITERAL_PATHSPECS": "1"}
    parts = urlsplit(repo_url)
    if token and parts.scheme == "https" and parts.hostname:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env |= {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.https://{parts.hostname}/.extraheader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }
    return env


def _git(args: list[str], *, env: Mapping[str, str], timeout: float, cwd: Path | None = None) -> str:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitAgentError("GIT_ERROR", f"git {args[0]} failed: {exc}") from exc
    if proc.returncode != 0:
        raise GitAgentError("GIT_ERROR", f"git {args[0]} exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def prepare_workspace(
    *,
    repo_url: str,
    target_sha: str,
    run_id: str,
    runs_dir: Path,
    token: str | None = None,
    timeout: float = 300.0,
) -> Path:
    """Hook 0: partial clone (`--filter=blob:none`) into `runs_dir/run_id`, detached at `target_sha`.

    Blobs are fetched on demand, so `diff` and `fetch` still work. Re-entrant for resumed runs.
    """
    if not _RUN_ID_RE.fullmatch(run_id):
        raise GitAgentError("INVALID_REQUEST", f"run_id {run_id!r} is not a safe directory name")
    if not _SHA_RE.fullmatch(target_sha):
        raise GitAgentError("INVALID_REQUEST", f"target_sha {target_sha!r} is not a commit SHA")

    workspace = runs_dir / run_id
    env = git_env(repo_url, token)

    if (workspace / ".git").is_dir():
        # Resumed run: never touch the files, they may already hold the Fixer's draft.
        head = _git(["rev-parse", "HEAD"], cwd=workspace, env=env, timeout=timeout)
        wanted = _git(["rev-parse", "--verify", f"{target_sha}^{{commit}}"], cwd=workspace, env=env, timeout=timeout)
        if head != wanted:
            raise GitAgentError("GIT_ERROR", f"existing workspace {workspace} is at {head}, expected {wanted}")
        return workspace

    if workspace.exists() and any(workspace.iterdir()):
        raise GitAgentError("GIT_ERROR", f"{workspace} exists and is not a git workspace")

    runs_dir.mkdir(parents=True, exist_ok=True)
    _git(
        ["clone", "--quiet", "--filter=blob:none", "--no-checkout", "--", repo_url, str(workspace)], env=env, timeout=timeout
    )
    _git(["checkout", "--quiet", "--detach", target_sha], cwd=workspace, env=env, timeout=timeout)
    return workspace


def check_base_drift(
    *,
    workspace: Path,
    repo_url: str,
    base_branch: str,
    target_sha: str,
    paths: Iterable[str],
    token: str | None = None,
    timeout: float = 300.0,
) -> str:
    """Hook 2 guard: fail if any `paths` changed on `base_branch` since `target_sha`. Returns the base head SHA."""
    env = git_env(repo_url, token)
    tracking = f"refs/remotes/origin/{base_branch}"
    _git(["fetch", "--quiet", "origin", f"+refs/heads/{base_branch}:{tracking}"], cwd=workspace, env=env, timeout=timeout)
    base_head = _git(["rev-parse", "--verify", f"{tracking}^{{commit}}"], cwd=workspace, env=env, timeout=timeout)

    path_list = list(paths)
    if path_list:
        changed = _git(
            ["diff", "--name-only", target_sha, base_head, "--", *path_list], cwd=workspace, env=env, timeout=timeout
        )
        if changed:
            files = ", ".join(changed.splitlines())
            raise GitAgentError(
                "STALE_BASE", f"{files} changed on '{base_branch}' since {target_sha[:12]}; pushing would overwrite them"
            )
    return base_head


def cleanup_workspace(workspace: Path | str, runs_dir: Path) -> None:
    """Delete a run folder. Refuses anything that is not a direct child of `runs_dir`."""
    target = Path(workspace).resolve()
    if target.parent != runs_dir.resolve():
        raise GitAgentError("INVALID_REQUEST", f"refusing to delete {target}: not inside {runs_dir}")
    if target.exists():
        shutil.rmtree(target, onexc=_force_remove)


def _force_remove(func, path, _exc) -> None:
    # git object files are read-only on Windows.
    os.chmod(path, stat.S_IWRITE)
    func(path)
