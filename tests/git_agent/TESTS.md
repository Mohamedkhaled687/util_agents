# Git Agent Test Suite

> Docker, credentials and cleanup of live artifacts: [afrp/tests/README.md](../README.md).

Tests for the **Git Agent** (`afrp.utility_agents.git_agent`): the LangGraph nodes that prepare a local workspace, reserve a `bugfix/<JIRA-KEY>` branch, publish fix/test commits, and open a pull request on GitHub through `github-mcp-server`.

## Setup

Requires Python ≥ 3.12 and `git` ≥ 2.32.

```bash
uv venv .venv                                 # or: python -m venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"   # or: .venv/bin/pip install -e ".[dev]"
```

## Running

| Command | What runs |
|---|---|
| `.venv/bin/python -m pytest afrp/tests/git_agent` | The 71 offline tests (live tests are deselected via `addopts`; no Docker, network or credentials) |
| `.venv/bin/python -m pytest afrp/tests/git_agent -m gemini -v` | Live Gemini call (needs `GOOGLE_API_KEY`) |
| `.venv/bin/python -m pytest afrp/tests/git_agent -m github -v` | Live GitHub end-to-end run (needs Docker, `AFRP_GITHUB_OWNER`, `AFRP_GITHUB_REPO`, `GITHUB_PERSONAL_ACCESS_TOKEN`) |
| `.venv/bin/python -m pytest afrp/tests/git_agent -m "" -rs` | Every Git Agent test, including live ones (73 tests); `-rs` shows why a live test was skipped |

Live tests read credentials from the shell or from `afrp/.env`; they skip when credentials are missing. The GitHub live test **leaves one branch and PR open** in the sandbox repo for inspection.

## Test infrastructure — [conftest.py](conftest.py)

Shared fixtures used by every test file:

| Fixture / helper | Purpose |
|---|---|
| `isolated_git` (autouse) | Hermetic git: empty global config, fixed author identity, strips inherited `GIT_CONFIG_*` env config (e.g. from VS Code) and `GITHUB_PERSONAL_ACCESS_TOKEN`. Skipped for `github`-marked tests. |
| `origin_template` / `origin` | A local bare repo acting as "GitHub" with branches `main`, `develop`, `feat/add-x`. Built once per session, copied per test. `origin.commit()` pushes upstream changes to simulate other developers. |
| `FakeGitHub` / `github` | In-memory stand-in for `github-mcp-server` implementing `list_branches`, `list_pull_requests`, `create_branch`, `push_files`, `create_pull_request`. Records calls and can simulate failures via `fail_on`. |
| `config`, `agent` | A `GitAgentConfig` for `acme/testbed` and a `GitAgent` wired to `FakeGitHub`. |
| `live_env` | Loads `afrp/.env` for live tests only (real env vars take precedence). |

## Test files

### [test_nodes.py](test_nodes.py) — 20 tests · Agent workflow (integration)

Drives the `GitAgent` nodes (`prepare` → `reserve` → `publish` → `cleanup`) end-to-end against a real local origin and `FakeGitHub`.

- **Happy path:** opens a PR with two commits (fix, then test) from both `develop` and a feature base; verifies exact order and arguments of remote writes and `route_on_git_status == "ok"`.
- **Single commit** when there are no test files.
- **Fixer loop-back:** re-running `prepare` is a no-op and the Fixer's draft in the workspace survives.
- **Stale base:** an upstream change to a touched file fails with `STALE_BASE` *before any remote write*; workspace is kept.
- **Idempotent reserve:** adopts an already-open PR for the branch; fails with `BRANCH_CONFLICT` if the branch exists without a PR.
- **MCP failure** mid-publish records partial progress (commits, base head SHA) with `MCP_ERROR`.
- **Invalid commit requests** (9 cases): missing request, no fix files, path traversal, absolute paths, backslashes, `.git/` paths, `./` prefixes, a path in both fix and test, missing `content` → `INVALID_REQUEST` and no branch created.
- **Ordering guards:** `reserve` before `prepare` fails; a malicious base branch (`-evil`) is rejected.
- **Cleanup** only deletes the workspace after the PR is opened.

### [test_gateway.py](test_gateway.py) — 20 tests · GitHub gateway

Unit tests for `GitHubGateway`, the safety layer over MCP tool calls.

- **Head branch guard:** only `bugfix/<UPPERCASE-KEY>` is allowed — rejects `main`, `develop`, lowercase keys, nested paths, and the base branch itself.
- **Base branch validation:** rejects empty, `-x`, `a..b`, leading/trailing `/`, `.lock`, and whitespace names.
- `create_branch` always branches from the run's base branch.
- `branch_exists` paginates through `list_branches` (150+ branches).
- `find_open_pr` filters by head **and** base and qualifies the head as `owner:branch`.
- `push_files` returns the new commit SHA; missing SHA → `MCP_ERROR`.
- PR number is parsed from the URL when the response lacks `number`.
- Transport exceptions are wrapped as `GitAgentError("MCP_ERROR")`.

### [test_local_git.py](test_local_git.py) — 16 tests · Local git adapter

Tests `prepare_workspace`, `check_base_drift`, `cleanup_workspace`, and `git_env` using real `git` subprocesses.

- **Workspace prep:** full (non-shallow) clone, detached at the target SHA; re-entrant (keeps the draft); rejects an existing workspace at a different commit (`GIT_ERROR`).
- **Input validation:** path-traversal run IDs, non-SHA targets, empty run IDs → `INVALID_REQUEST`; unreachable repo → `GIT_ERROR`.
- **Drift guard:** passes when upstream changed unrelated files; raises `STALE_BASE` (naming the file) when a touched path changed upstream; ignores working-tree drafts; missing base branch → `GIT_ERROR`. Run for both `develop` and a feature base.
- **Cleanup:** removes the run folder, refuses paths outside the runs directory.
- **Token handling:** the token is passed only as an env-scoped `http.extraheader` for HTTPS URLs — never for local paths or when no token is given.

### [test_messages.py](test_messages.py) — 5 tests · Commit/PR text composition

Tests `compose_texts`, which builds commit messages and the PR title/body.

- Template output without a generator: Conventional-Commit subjects, `Refs: <JIRA>` trailer, root cause in body.
- Valid generator output is used verbatim in the expected format.
- Invalid fields (bad scope, too-long subject/title) fall back **individually** to templates.
- Generator exceptions or non-mapping output fall back entirely.
- PR body content: Jira link, test section, regression note for `PATH_1`; "fast-tracked" wording and no test section for `PATH_2`.

### [test_llm.py](test_llm.py) — 10 tests · Gemini text generator (offline)

Tests the LangChain/Gemini integration with a `FakeChatModel` — no network.

- Drafts flow into final texts; the system prompt and a `<context>` data block are sent with the file paths.
- Model errors (e.g. quota) fall back to templates; invalid fields fall back individually.
- **Prompt-injection guard:** context content cannot close the `<context>` block.
- `PublishDraft` schema defaults missing fields and drops extra keys.
- `LlmSettings` defaults (`gemini-2.5-flash`, thinking budget 0) and parsing from `AFRP_LLM_*` env vars.
- Generator is `None` when disabled or without an API key; a real client builds offline with a dummy key.
- The Gemini client is rebuilt per event loop, so a node run in a new loop (e.g. after a HITL resume) does not fail with `Event loop is closed`.

### [test_live_gemini.py](test_live_gemini.py) — 1 test · `-m gemini`

Calls the real Gemini API and checks the draft is usable: valid Conventional-Commit subject, PR title starting with `[AFRP-12]` and ≤ 120 chars, non-empty summary.

### [test_live_github.py](test_live_github.py) — 1 test · `-m github`

Full live run against a real sandbox repo via `github-mcp-server` in Docker: resolves the base head SHA, runs `prepare` → `reserve` → `publish` with a unique `AFRP-<timestamp>` key, and asserts the PR is opened (Gemini drafts texts if `GOOGLE_API_KEY` is set).

## Latest results

```
pytest afrp/tests/git_agent                     → 71 passed, 2 deselected
pytest afrp/tests/git_agent -m "github or gemini" → 2 passed
```
