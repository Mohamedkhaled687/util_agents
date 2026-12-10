# AFRP Git Agent

The Git Agent is the **version-control utility** of the Autonomous Failure Resolution Platform (AFRP). It runs as a set of deterministic LangGraph nodes and handles one job: getting a verified fix from the Fixer's workspace onto GitHub as a reviewable Pull Request.

It runs no LLM tool loop. All remote writes go through the **official GitHub MCP server** (`github/github-mcp-server`), behind a small allowlisted gateway. The only LLM involvement is optional text generation for commit messages and PR descriptions (Gemini 2.5 Flash by default, see [section 13](#13-llm-text-generator-gemini)). Every one of those fields has a deterministic fallback.


---

## Table of contents

1. [Responsibilities](#1-responsibilities)
2. [Architecture](#2-architecture)
3. [Package layout](#3-package-layout)
4. [Installation](#4-installation)
5. [Configuration](#5-configuration)
6. [State contract](#6-state-contract)
7. [Hook 0: Ingestion](#7-hook-0-ingestion)
8. [Hook 1: Branch reservation](#8-hook-1-branch-reservation)
9. [Hook 2: Commit, push and Pull Request](#9-hook-2-commit-push-and-pull-request)
10. [Cleanup](#10-cleanup)
11. [End-to-end pipeline view](#11-end-to-end-pipeline-view)
12. [Wiring into LangGraph](#12-wiring-into-langgraph)
13. [LLM text generator (Gemini)](#13-llm-text-generator-gemini)
14. [Commit and PR conventions](#14-commit-and-pr-conventions)
15. [Failure codes and recovery](#15-failure-codes-and-recovery)
16. [Security model](#16-security-model)
17. [Testing](#17-testing)
18. [Troubleshooting](#18-troubleshooting)
19. [Known limitations and extension points](#19-known-limitations-and-extension-points)

---

## 1. Responsibilities

| The Git Agent **does** | The Git Agent **does not** |
|---|---|
| Clone the target repo per run, detached at the failing commit (`target_sha`) | Read, review or diff the Fixer's code |
| Reserve `bugfix/<JIRA-KEY>` once the Jira ticket exists | Enforce ExecutionPlan boundaries (that belongs to the Judge and the gates) |
| Create the branch from **any** base branch (`develop`, `feat/add-x`, ...) | Reset or discard the Fixer's draft |
| Push the fix and its tests as two atomic Conventional Commits | Merge PRs, delete branches, force-push |
| Open a PR into the same base branch | Touch protected/trunk branches as a head |
| Refuse to push if upstream changed the same files (drift guard) | Retry failed MCP calls on its own |

**Core invariant: the workspace is never reset.** After the Fixer starts editing, the run folder *is* the Fixer's draft. Every loop back keeps that draft: Path 3 feedback, plan revision, and full-regression failure. The Fixer continues from where it stopped.

---

## 2. Architecture

```mermaid
flowchart LR
    subgraph LG[LangGraph pipeline]
        O[Orchestrator] --> AN[Analyzer] --> PR[Proposer] --> FX[Fixer] --> J[Judge / HITL gates]
    end

    subgraph GA[afrp.utility_agents.git_agent]
        N[nodes.GitAgent<br/>prepare / reserve / publish / cleanup]
        LGIT[adapters.local_git<br/>clone, drift guard, cleanup]
        MSG[core.messages<br/>commit + PR text]
        GEN[llm.gemini<br/>structured draft]
        GW[adapters.github_gateway<br/>5 allowlisted tools + guards]
        STDIO[StdioMcpCaller]
    end

    LG <-->|AgentState.git_state| N
    N --> LGIT
    N --> MSG
    MSG -.optional.-> GEN
    GEN -->|HTTPS, metadata only| LLM[(Gemini 2.5 Flash)]
    N --> GW --> STDIO
    STDIO -->|JSON-RPC over stdio<br/>docker run -i| MCP[github-mcp-server<br/>pinned image]
    MCP -->|REST| GH[(GitHub)]
    LGIT -->|git clone / fetch<br/>read-only| GH
    LGIT --> WS[("runs/run_id<br/>workspace = Fixer draft")]
    FX -->|edits files| WS
```

| Layer | Talks to | Writes to remote? |
|---|---|---|
| `adapters.local_git` | `git` CLI on the host | **No.** Only `clone` and `fetch`. |
| `adapters.github_gateway` | `github-mcp-server` over stdio | Yes, but only `create_branch`, `push_files`, `create_pull_request` |
| `core.messages` | Optional `TextGenerator` | No |
| `llm` | Gemini API (structured output) | No. It never sees tools or file contents. |
| `nodes` | Everything above; LangGraph state | Through the gateway only |

**MCP tool allowlist.** These are the only tools the agent can reach:

| Tool | Kind | Used in |
|---|---|---|
| `list_branches` | read | Hook 1 |
| `list_pull_requests` | read | Hook 1 |
| `create_branch` | write | Hook 2 |
| `push_files` | write | Hook 2 (×1 or ×2) |
| `create_pull_request` | write | Hook 2 |

---

## 3. Package layout

The package is layered so that dependencies only point inwards: `nodes` → `adapters` / `llm` → `core`. `core` has no I/O and no third-party imports, and `adapters` and `llm` never import each other.

```
afrp/
├── .env.example                 # documented template of every variable (committed)
├── .env                         # your local values (git-ignored)
└── utility_agents/git_agent/
    ├── __init__.py              # public API re-exports (import from here)
    ├── nodes.py                 # GitAgent.prepare/reserve/publish/cleanup, route_on_git_status
    ├── core/                    # pure domain: no I/O
    │   ├── config.py            # GitAgentConfig, BRANCH_PATTERN
    │   ├── errors.py            # GitAgentError + FailureCode
    │   ├── state.py             # GitState, GitAgentInput, CommitRequest, FileChange, CommitRecord
    │   └── messages.py          # compose_texts, MessageContext, TextGenerator, PR body template
    ├── adapters/                # I/O boundaries
    │   ├── local_git.py         # prepare_workspace, check_base_drift, cleanup_workspace, git_env
    │   └── github_gateway.py    # GitHubGateway (guards), StdioMcpCaller, stdio_gateway_factory
    ├── llm/                     # optional text generator
    │   ├── schema.py            # PublishDraft / CommitDraft (structured-output contract)
    │   ├── prompts.py           # SYSTEM_PROMPT, PROMPT, render_context
    │   └── gemini.py            # LlmSettings, make_gemini_text_generator
    ├── README.md                # this guide

afrp/tests/git_agent/
├── conftest.py          # bare-repo origin fixture, FakeGitHub MCP double, live_env
├── test_local_git.py    # clone, drift guard, cleanup, auth env
├── test_gateway.py      # guards, paging, response parsing, error mapping
├── test_messages.py     # Conventional Commit validation and fallbacks
├── test_llm.py          # prompt, schema, settings, fallback (fake chat model, offline)
├── test_nodes.py        # full hook flows, draft persistence, failure paths
├── test_live_gemini.py  # opt-in (-m gemini): one real Gemini call
└── test_live_github.py  # opt-in (-m github): live run against a real sandbox repo
```

---

## 4. Installation

**Prerequisites**

| Requirement | Why |
|---|---|
| Python ≥ 3.12 | `shutil.rmtree(onexc=...)`, modern typing |
| `git` ≥ 2.32 on `PATH` | Local clone, fetch and diff (`GIT_CONFIG_COUNT` env config) |
| Docker | Runs the `github-mcp-server` image (Hooks 1 and 2 only) |
| Fine-grained GitHub PAT | Contents RW, Pull requests RW, Metadata R, scoped to the target repo |
| Gemini API key (optional) | Free key from Google AI Studio; without it the templates are used |

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
docker pull ghcr.io/github/github-mcp-server:<pinned-tag>
Copy-Item afrp\.env.example afrp\.env   # then fill in afrp\.env
```

> Pin the MCP image to a specific tag (`AFRP_GITHUB_MCP_IMAGE`). The gateway parses tool responses defensively, but tool schemas can change between server releases.

---

## 5. Configuration

`GitAgentConfig.from_env()` reads:

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `AFRP_GITHUB_OWNER` | yes | — | Repository owner. Every MCP call is pinned to it. |
| `AFRP_GITHUB_REPO` | yes | — | Repository name. Every MCP call is pinned to it. |
| `GITHUB_PERSONAL_ACCESS_TOKEN` | yes (private repos / MCP) | — | Used by `git` (as an env-scoped header) and by the MCP container |
| `AFRP_WORKSPACE_ROOT` | no | `~/.afrp/workspace` | Run folders live in `<root>/runs/<run_id>` |
| `AFRP_PROTECTED_BRANCHES` | no | `main,develop` | Never allowed as a PR **head** |
| `AFRP_GITHUB_MCP_IMAGE` | no | `ghcr.io/github/github-mcp-server` | Set to a pinned tag |

Constructor-only knobs: `mcp_toolsets` (default `repos,pull_requests`), `token_env`, `git_timeout_s` (default 300 s).

`LlmSettings.from_env()` reads:

| Variable | Default | Purpose |
|---|---|---|
| `GOOGLE_API_KEY` | — | Gemini key. When empty, `make_gemini_text_generator` returns `None` and templates are used. |
| `AFRP_LLM_ENABLED` | `true` | `false`/`0`/`no`/`off` turns the LLM off even with a key |
| `AFRP_LLM_MODEL` | `gemini-2.5-flash` | Any Gemini chat model |
| `AFRP_LLM_TEMPERATURE` | `0.2` | Low for consistent wording |
| `AFRP_LLM_TIMEOUT_S` | `30` | Per request |
| `AFRP_LLM_MAX_RETRIES` | `2` | SDK-level retries (429/5xx); keep low on the free tier |
| `AFRP_LLM_THINKING_BUDGET` | `0` | `0` disables thinking on Flash; leave empty for models that cannot disable it (Pro) |

**Where values come from.** The library reads `os.environ` only and never loads files itself. `afrp/.env` is a convenience: the live tests load it through the `live_env` fixture (real environment variables win), and an application entry point should load it once at startup, e.g. `dotenv.load_dotenv("afrp/.env")`. `afrp/.env.example` documents every variable and is the only env file that is committed.

The branch name is always `bugfix/<JIRA-KEY>` and must match `^bugfix/[A-Z][A-Z0-9]+-[0-9]+$`.

---

## 6. State contract

### 6.1 Keys the Git Agent reads from `AgentState`

| Key | Set by | Used in | Notes |
|---|---|---|---|
| `run_id` | Orchestrator | Hook 0 | Safe folder name `[A-Za-z0-9][A-Za-z0-9._-]*` |
| `repo_url` | Webhook | Hooks 0, 2 | HTTPS URL (or a local path in tests) |
| `base_branch` | Webhook | Hook 0 | Any valid branch: `develop`, `feat/add-x`, `release/1.2`, ... |
| `target_sha` | Webhook | Hook 0 | The failing commit |
| `jira_key` | Jira Agent | Hooks 1, 2 | e.g. `AFRP-123` |
| `jira_url` | Jira Agent | Hook 2 | Optional; linked in the PR body |
| `root_cause_summary` | Analyzer | Hook 2 | Optional; used in the commit body and PR body |
| `gate_3_decision` | Gate 3 | Hook 2 | `PATH_1` or `PATH_2`; shown as the verification status |
| `commit_request` | Fixer | Hook 2 | See below |

```python
commit_request = {
    "fix_files":  [{"path": "src/calc.cpp",        "content": "<full file text>"}],
    "test_files": [{"path": "tests/test_calc.cpp", "content": "<full file text>"}],
}
```

* `fix_files` must not be empty. `test_files` may be empty, in which case only one commit is made.
* Paths are repo-relative POSIX paths. Absolute paths, `..`, `\`, `:`, `./` prefixes, `.git/...` and duplicates are rejected with `INVALID_REQUEST`.
* `content` is the **full** new file text. The Git Agent does not read the workspace to build it; the Fixer is the source of truth.

### 6.2 `git_state` (written only by the Git Agent)

| Field | Set in | Meaning |
|---|---|---|
| `status` | all | See the state machine below |
| `workspace_path` | Hook 0 | Run folder; mounted by the Docker sandbox. Removed by cleanup. |
| `base_branch` | Hook 0 | Branch to fork from and PR into |
| `base_sha` | Hook 0 | `= target_sha` |
| `branch_name` | Hook 1 | `bugfix/<JIRA-KEY>` |
| `base_head_sha` | Hook 2 | Head of `base_branch` when the drift guard ran |
| `commits` | Hook 2 | `[{"kind": "fix", "sha": ...}, {"kind": "test", "sha": ...}]` |
| `pr_number`, `pr_url` | Hook 1 (adopt) / Hook 2 | The opened or adopted PR |
| `failure_code`, `last_error` | on failure | See [§14](#14-failure-codes-and-recovery). Cleared on the next success. |

### 6.3 Status machine

```mermaid
stateDiagram-v2
    [*] --> NOT_INITIALIZED
    NOT_INITIALIZED --> WORKSPACE_READY: Hook 0 clone ok
    WORKSPACE_READY --> BRANCH_RESERVED: Hook 1 name free
    WORKSPACE_READY --> PR_OPENED: Hook 1 branch + open PR exist (adopt)
    BRANCH_RESERVED --> BRANCH_CREATED: Hook 2 create_branch
    BRANCH_CREATED --> PUSHED: push_files fix (+ test)
    PUSHED --> PR_OPENED: create_pull_request
    PR_OPENED --> [*]: cleanup removes workspace

    NOT_INITIALIZED --> FAILED: GIT_ERROR / INVALID_REQUEST
    WORKSPACE_READY --> FAILED: BRANCH_CONFLICT / MCP_ERROR
    BRANCH_RESERVED --> FAILED: STALE_BASE / INVALID_REQUEST / MCP_ERROR
    BRANCH_CREATED --> FAILED: MCP_ERROR
    PUSHED --> FAILED: MCP_ERROR
    FAILED --> [*]: HITL notice, workspace kept
```

Every node is **idempotent**. A node that finds its work already done returns `{}`, so LangGraph checkpoint resumes are safe:
- `prepare` does nothing unless the status is `NOT_INITIALIZED`.
- `reserve` does nothing once the status is `BRANCH_RESERVED` or `PR_OPENED`.
- `publish` does nothing once the status is `PR_OPENED`.
ذ
---

## 7. Hook 0: Ingestion

**Node:** `GitAgent.prepare` · **When:** right after the CI webhook is parsed, before the Mind Map is built · **Remote writes:** none

```mermaid
flowchart TD
    A([AgentState: run_id, repo_url, base_branch, target_sha]) --> B{git_state.status<br/>== NOT_INITIALIZED?}
    B -- no --> Z0(["return {} - already prepared"])
    B -- yes --> C{base_branch valid ref name?<br/>run_id safe? target_sha hex, at least 7 characters?}
    C -- no --> F1[FAILED: INVALID_REQUEST]
    C -- yes --> D{runs/run_id/.git exists?}
    D -- yes: resumed run --> E[git rev-parse HEAD<br/>git rev-parse target_sha^commit]
    E --> E2{equal?}
    E2 -- no --> F2[FAILED: GIT_ERROR<br/>workspace at another commit]
    E2 -- yes --> OK[reuse folder as-is<br/>draft untouched]
    D -- no --> G{folder exists and non-empty?}
    G -- yes --> F3[FAILED: GIT_ERROR]
    G -- no --> H["git clone --no-checkout -- repo_url runs/run_id<br/>full history - no --depth<br/>auth: env-scoped http.extraheader"]
    H --> I["git checkout --detach target_sha"]
    I --> OK
    OK --> S([git_state: status=WORKSPACE_READY<br/>workspace_path, base_branch, base_sha=target_sha])
    H -. clone fails .-> F4[FAILED: GIT_ERROR]
```

**Step by step**

1. **Validation.**
   - `base_branch` must be a sane ref name: no leading `-` / `/` / `.`, no `..` or `//`, no trailing `/` / `.` / `.lock`.
   - `run_id` must be a safe directory name.
   - `target_sha` must be a hexadecimal object ID of at least 7 characters.
+     Git must be able to resolve it to a commit in the cloned repository.
2. **Clone.**
   - Run `git clone --no-checkout -- <repo_url> <root>/runs/<run_id>`.
   - The clone has full history on purpose; the drift guard in Hook 2 needs to diff `target_sha` against the current base head.
   - `--` stops a malicious URL from being read as an option.
3. **Checkout.** Run `git checkout --detach <target_sha>`. The local HEAD is detached; no local branch is ever created, because branches only exist on GitHub.
4. **Resume safety.** If the folder already contains a repo at the same commit, it is reused **without touching any file**. This matters because a resumed graph may already have the Fixer's draft in it.
5. **Result.**
   - The Orchestrator builds the Mind Map from `workspace_path`.
   - The Analyzer and Fixer mount the same folder into the Docker sandbox.

---

## 8. Hook 1: Branch reservation

**Node:** `GitAgent.reserve` · **When:** after the Jira Agent returns `jira_key` (Phase 2) · **Remote writes:** none (read-only MCP)

```mermaid
flowchart TD
    A([AgentState: jira_key, git_state.status=WORKSPACE_READY]) --> B{status already<br/>BRANCH_RESERVED or PR_OPENED?}
    B -- yes --> Z0(["return {}"])
    B -- no --> C{status == WORKSPACE_READY?}
    C -- no --> F0[FAILED: INVALID_REQUEST<br/>hooks out of order]
    C -- yes --> D[branch = bugfix/ + jira_key]
    D --> E[open MCP session<br/>docker run -i github-mcp-server]
    E --> G{validate_head:<br/>matches regex?<br/>!= base_branch?<br/>not protected?}
    G -- no --> F1[FAILED: INVALID_REQUEST]
    G -- yes --> H[MCP list_branches<br/>page 1..n, perPage=100]
    H --> I{branch found?}
    I -- no --> R([git_state: status=BRANCH_RESERVED<br/>branch_name])
    I -- yes --> J[MCP list_pull_requests<br/>state=open, head=owner:branch, base=base_branch]
    J --> K{open PR into base_branch?}
    K -- yes --> P([git_state: status=PR_OPENED<br/>pr_number, pr_url - adopted])
    K -- no --> F2[FAILED: BRANCH_CONFLICT<br/>human decides]
    E -. docker / token / transport error .-> F3[FAILED: MCP_ERROR]
```

**Why reserve instead of create?** The branch is created only at closure (Hook 2), for two reasons:
- Runs that are rejected at Gates 1–3 never leave orphan branches on GitHub.
- The branch is forked from the **current** base head at closure time, which keeps PR drift as small as possible.

Hook 1 only claims the name and finds conflicts early, while a human is still involved.

**Adopt path.** If `bugfix/<KEY>` already exists **and** has an open PR into the same base, an earlier run already published this fix. The PR is reused, and Hook 2 becomes a no-op.

---

## 9. Hook 2: Commit, push and Pull Request

**Node:** `GitAgent.publish` · **When:** Gate 3 Path 1 after the full regression passes, or Gate 3 Path 2 (fast-track) · **Remote writes:** `create_branch`, `push_files` ×1–2, `create_pull_request`

### 9.1 Flow

```mermaid
flowchart TD
    A([AgentState: commit_request, jira_key, gate_3_decision,<br/>root_cause_summary, git_state.status=BRANCH_RESERVED]) --> B{status == PR_OPENED?}
    B -- yes --> Z0(["return {} - adopted or already done"])
    B -- no --> C{status == BRANCH_RESERVED?}
    C -- no --> F0[FAILED: INVALID_REQUEST]
    C -- yes --> D[validate commit_request<br/>fix_files non-empty, safe unique paths,<br/>string content]
    D -- invalid --> F1[FAILED: INVALID_REQUEST]
    D -- ok --> E

    subgraph DG[Drift guard - local, read-only]
        E["git fetch origin +refs/heads/base:refs/remotes/origin/base"] --> E2["base_head = rev-parse origin/base"]
        E2 --> E3{"git diff --name-only target_sha base_head<br/>-- all commit_request paths<br/>empty?"}
    end
    E3 -- no: upstream touched same files --> F2[FAILED: STALE_BASE<br/>no remote write happened]
    E3 -- yes --> G[git_state.base_head_sha = base_head]

    G --> H[compose_texts<br/>LLM draft - validate - template fallback]

    subgraph REM[Remote writes - one MCP session]
        H --> I[MCP create_branch<br/>branch=bugfix/KEY, from_branch=base_branch]
        I --> I2[status = BRANCH_CREATED]
        I2 --> J[MCP push_files<br/>files=fix_files<br/>message=fix scope: subject + Refs]
        J --> J2[commits = fix sha]
        J2 --> K{test_files empty?}
        K -- no --> L[MCP push_files<br/>files=test_files<br/>message=test scope: subject + Refs]
        L --> M
        K -- yes --> M[status = PUSHED<br/>commits = fix, test]
        M --> N[MCP create_pull_request<br/>head=bugfix/KEY, base=base_branch,<br/>title, body, draft=false]
    end

    N --> S([git_state: status=PR_OPENED<br/>pr_number, pr_url])
    I & J & L & N -. MCP error .-> F3[FAILED: MCP_ERROR<br/>git_state keeps progress:<br/>BRANCH_CREATED / commits so far]
```

### 9.2 Call sequence

```mermaid
sequenceDiagram
    autonumber
    participant N as GitAgent.publish
    participant L as local_git (runs/run_id)
    participant M as messages (+ optional LLM)
    participant G as GitHubGateway
    participant S as github-mcp-server
    participant GH as GitHub

    N->>N: validate commit_request
    N->>L: check_base_drift(paths)
    L->>GH: git fetch origin base_branch (read-only)
    L->>L: git diff --name-only target_sha origin/base -- paths
    alt paths changed upstream
        L-->>N: GitAgentError(STALE_BASE)
        N-->>N: status=FAILED (no remote writes)
    else unchanged
        L-->>N: base_head_sha
        N->>M: compose_texts(MessageContext)
        M-->>N: fix msg, test msg, PR title, PR body
        N->>G: create_branch(bugfix/KEY)
        G->>S: tools/call create_branch {from_branch: base_branch}
        S->>GH: GET ref, POST /git/refs
        N->>G: push_files(fix_files, fix msg)
        G->>S: tools/call push_files
        S->>GH: blobs, tree, commit, update ref
        GH-->>N: fix commit sha
        opt test_files not empty
            N->>G: push_files(test_files, test msg)
            G->>S: tools/call push_files
            S->>GH: blobs, tree, commit, update ref
            GH-->>N: test commit sha
        end
        N->>G: create_pull_request(head, base, title, body)
        G->>S: tools/call create_pull_request
        S->>GH: POST /pulls
        GH-->>N: pr_number, pr_url
    end
```

### 9.3 Why the drift guard exists

`push_files` sends **whole file contents**, and the branch is forked from the **current** base head, not from `target_sha`. Suppose someone changed `src/calc.cpp` on the base branch after `target_sha`. Pushing the Fixer's version of that file would silently erase their change.

The guard compares only the files being pushed:
- If any of them changed upstream, the run stops with `STALE_BASE` before anything is written to the remote.
- Changes to other files are fine. GitHub CI on the PR covers semantic interaction.

It checks git history only (`target_sha` vs. the fetched base head) and never reads the working tree. The Fixer's draft is not inspected.

### 9.4 Progress on failure

The node updates its in-memory `git_state` after **every** remote write. If, say, `create_pull_request` fails, the returned state still shows the branch was created and lists the commit SHAs that were pushed. An operator can then see exactly what exists on GitHub.

---

## 10. Cleanup

**Node:** `GitAgent.cleanup` · **When:** after the Jira and Confluence handoff

```mermaid
flowchart TD
    A([git_state]) --> B{status == PR_OPENED<br/>and workspace_path set?}
    B -- no --> Z(["return {} - failed runs keep their workspace"])
    B -- yes --> C{workspace is a direct child<br/>of root/runs?}
    C -- no --> W["log warning, return {}"]
    C -- yes --> D[shutil.rmtree<br/>clears read-only git objects on Windows]
    D --> E([git_state without workspace_path])
```

Cleanup errors are logged and never fail the pipeline; the PR already exists.

---

## 11. End-to-end pipeline view

This diagram shows where the three hooks sit in the AFRP graph and how loops back **keep the draft**.

```mermaid
flowchart TD
    WH([CI webhook]) --> H0[Hook 0: prepare]
    H0 --> MM[Mind Map] --> AN[Analyzer] --> JI[Jira: create ticket] --> H1[Hook 1: reserve]
    H1 --> G1{Gate 1}
    G1 -- reject --> AN
    G1 -- approve --> PRO[Proposer]
    PRO --> G2{Gate 2}
    G2 -- plan issue --> PRO
    G2 -- premise issue<br/>before any Fixer edit --> AN
    G2 -- approve --> FX[Fixer<br/>edits runs/run_id<br/>continues its own draft]
    FX --> G3{Gate 3}
    G3 -- Path 3: implementation --> FX
    G3 -- Path 3: plan revision --> PRO
    G3 -- Path 1 --> RG{Full regression}
    RG -- fail in written files --> FX
    RG -- fail downstream --> PRO
    RG -- pass --> H2
    G3 -- Path 2 --> H2[Hook 2: publish]
    H2 --> HO[Jira In Review + Confluence record] --> CL[cleanup]
    H0 & H1 & H2 -. FAILED .-> HITL([HITL notice])
```

No edge resets the workspace. When the plan changes, the Fixer reconciles its draft with the new plan itself. For example, it restores a file the new plan no longer touches by writing back its original content, which it can read with `git show <target_sha>:<path>`.

---

## 12. Wiring into LangGraph

```python
from typing import TypedDict
from langgraph.graph import StateGraph, END

from afrp.utility_agents.git_agent import (
    CommitRequest, GitAgent, GitAgentConfig, GitState, LlmSettings, make_gemini_text_generator, route_on_git_status,
)


class AgentState(TypedDict, total=False):
    run_id: str
    repo_url: str
    base_branch: str
    target_sha: str
    jira_key: str
    jira_url: str
    root_cause_summary: str
    gate_3_decision: str
    commit_request: CommitRequest
    git_state: GitState
    # ... analysis_report, execution_plan, reviewer_result, etc.


# None when AFRP_LLM_ENABLED=false or GOOGLE_API_KEY is empty -> templates only.
git = GitAgent(GitAgentConfig.from_env(), text_generator=make_gemini_text_generator(LlmSettings.from_env()))

graph = StateGraph(AgentState)
graph.add_node("git_prepare", git.prepare)
graph.add_node("git_reserve", git.reserve)
graph.add_node("git_publish", git.publish)
graph.add_node("git_cleanup", git.cleanup)

graph.add_conditional_edges("git_prepare", route_on_git_status, {"ok": "build_mind_map", "failed": "hitl_notice"})
graph.add_edge("jira_create_ticket", "git_reserve")
graph.add_conditional_edges("git_reserve", route_on_git_status, {"ok": "gate_1", "failed": "hitl_notice"})
graph.add_conditional_edges("git_publish", route_on_git_status, {"ok": "jira_in_review", "failed": "hitl_notice"})
graph.add_edge("confluence_final_record", "git_cleanup")
graph.add_edge("git_cleanup", END)
```

All nodes are `async`. Use `await graph.ainvoke(...)` or `graph.astream(...)`.

### Using a custom gateway (tests, alternative transport)

```python
from contextlib import asynccontextmanager
from afrp.utility_agents.git_agent import GitHubGateway

@asynccontextmanager
async def factory(base_branch: str):
    yield GitHubGateway(config, my_tool_caller, base_branch)  # my_tool_caller.call_tool(name, args)

agent = GitAgent(config, gateway_factory=factory)
```

---

## 13. LLM text generator (Gemini)

The LLM writes **text only**: two commit messages, the PR title and a short PR summary. It cannot call tools, it never sees file contents, and none of its output is trusted until `compose_texts` has validated it field by field.

### 13.1 Pipeline

```mermaid
flowchart LR
    A["MessageContext<br/>jira_key, base_branch,<br/>root_cause, file paths, gate"] --> B["render_context<br/>strips context tags"]
    B --> C["PROMPT<br/>system: SYSTEM_PROMPT<br/>human: context block"]
    C --> D["ChatGoogleGenerativeAI<br/>gemini-2.5-flash<br/>temperature 0.2, thinking 0"]
    D --> E["with_structured_output<br/>PublishDraft (JSON schema)"]
    E --> F{"compose_texts<br/>per-field validation"}
    F -- "subject matches SUBJECT_RE" --> G["use LLM header + body"]
    F -- "invalid / missing" --> H["template for that field"]
    D -. "timeout, 429, bad JSON" .-> I["exception logged<br/>all templates"]
    G --> J["PublishTexts"]
    H --> J
    I --> J
```

### 13.2 Output schema (`llm/schema.py`)

```json
{
  "fix":  {"scope": "calc", "subject": "return the sum in add", "body": "add() used subtraction ..."},
  "test": {"scope": "calc", "subject": "cover add with positive operands", "body": ""},
  "pr_title": "[AFRP-12] Fix add() returning a difference",
  "pr_summary": "Restores addition semantics in add() ..."
}
```

| Field | Rule (enforced by `compose_texts`) | Fallback |
|---|---|---|
| `fix.scope` + `fix.subject` | `fix(<scope>): <subject>` must match `SUBJECT_RE` | `fix: resolve <KEY> regression` + root cause |
| `test.scope` + `test.subject` | `test(<scope>): <subject>` must match `SUBJECT_RE` | `test: cover <KEY> regression scenario` |
| `pr_title` | non-empty, ≤ 120 characters | `[<KEY>] Fix regression on <base>` |
| `pr_summary` | non-empty | fixed sentence |

The Pydantic models deliberately carry **no** length or regex constraints. A single violation would make the whole structured response fail to parse, while per-field validation keeps every good field and replaces only the bad one. The rules are still given to the model through the field descriptions and the system prompt.

### 13.3 Prompt design (`llm/prompts.py`)

* **Role and scope:** a senior Git/GitHub and version-control expert describing an already verified fix; only the listed files and the given root cause may be described.
* **Prompt-injection defence:** all upstream text (Jira, CI logs, Analyzer output) is placed in a `<context>` block that the system prompt declares as data. `render_context` removes any `<context>`/`</context>` tags from that text so it cannot close the block early.
* **Separation of duties:** the model must not add the `fix:`/`test:` prefix, `Refs:` footer, headings or file lists; the code adds them, so they are always correct.
* **No braces in the system prompt**, so it is safe inside `ChatPromptTemplate`.

### 13.4 Using it

```python
from afrp.utility_agents.git_agent import GitAgent, GitAgentConfig, LlmSettings, make_gemini_text_generator

generator = make_gemini_text_generator(LlmSettings.from_env())   # or LlmSettings(model="gemini-2.5-flash")
agent = GitAgent(GitAgentConfig.from_env(), text_generator=generator)
```

* Returns `None` when disabled or keyless, which `GitAgent` treats as "templates only".
* `make_gemini_text_generator(settings, llm=my_chat_model)` accepts any LangChain chat model that supports `with_structured_output`. Tests pass a fake; another provider can be swapped in the same way.
* Any other async callable `(MessageContext) -> Mapping` is also a valid `TextGenerator`.

**Free tier notes.** `gemini-2.5-flash` has per-minute and per-day request quotas on the free tier (one request per published PR). On quota errors the SDK retries `AFRP_LLM_MAX_RETRIES` times, then the PR is published with template texts; the run is never blocked by the LLM. Free-tier prompts may be used by Google to improve its products, which is why only metadata is sent.

---

## 14. Commit and PR conventions

| Item | Rule |
|---|---|
| Branch | `bugfix/<JIRA-KEY>`, e.g. `bugfix/AFRP-123` |
| Commits | 1 `fix` commit (all `fix_files`), then 1 `test` commit (all `test_files`, if any) |
| Subject | `^(fix\|test)(\([a-z0-9_./-]+\))?: \S.{0,70}$` |
| Footer | `Refs: <JIRA-KEY>` on every commit |
| PR title | ≤ 120 characters |
| PR base | the run's `base_branch` |
| PR body | Summary · Jira link · base branch · verification status (Path 1 passed / Path 2 fast-track warning) · root cause · changed files |

Fallback templates, used for any field the LLM gets wrong or when there is no LLM:

```
fix: resolve AFRP-123 regression

<root_cause_summary>

Refs: AFRP-123
```
```
test: cover AFRP-123 regression scenario

Refs: AFRP-123
```
PR title: `[AFRP-123] Fix regression on <base_branch>`

---

## 15. Failure codes and recovery

| Code | Raised in | Meaning | Remote state | Suggested recovery |
|---|---|---|---|---|
| `INVALID_REQUEST` | any | Bad/missing input, unsafe path, hooks called out of order, guard violation | untouched | Fix the producing agent's output and re-run the node |
| `GIT_ERROR` | Hook 0, Hook 2 | `git` failed (clone, fetch, unknown base branch, workspace at other commit) | untouched | Check the URL, token, network and base branch; remove a stale run folder |
| `BRANCH_CONFLICT` | Hook 1 | `bugfix/<KEY>` exists without an open PR | untouched | Human: delete or rename the stale branch, or close the ticket as a duplicate |
| `STALE_BASE` | Hook 2 | Upstream changed the files being pushed since `target_sha` | untouched | Re-run the pipeline on a new `target_sha`, or let the Fixer rebase its draft manually |
| `MCP_ERROR` | Hooks 1, 2 | Docker, token, transport or GitHub API error | may be partial: check `status` and `commits` | Inspect `last_error`. If the branch exists without a PR, finish manually or delete the branch and re-run |

On every failure:
- `status` is set to `FAILED` and `route_on_git_status` returns `"failed"`.
- The workspace and draft are **kept** for debugging.

---

## 16. Security model

| Concern | Control |
|---|---|
| Token in argv / process list | `docker run -e GITHUB_PERSONAL_ACCESS_TOKEN` (no value). The token is passed through the child env only. |
| Token on disk | `git` auth uses `GIT_CONFIG_COUNT`/`KEY`/`VALUE` env vars for `http.https://<host>/.extraheader`. Nothing is written to `.git/config`, so the Docker sandbox that mounts the workspace cannot read it. |
| Token leaking to other hosts | The extra header is scoped to the repo URL's host. |
| Interactive credential prompts | `GIT_TERMINAL_PROMPT=0`. |
| Writes to trunk | The head branch must match `bugfix/...` and must not be `base_branch` or in `protected_branches`. Owner, repo and base are fixed when the gateway is built. |
| LLM misuse of GitHub | The gateway is never bound to an LLM. Only 5 tools are reachable; `merge_pull_request`, `delete_file`, etc. do not exist in the code path. |
| Prompt injection via logs / Jira text | Context is fenced in `<context>` and declared as data; context tags are stripped; every LLM field is validated or replaced by a template. |
| Data sent to the LLM provider | Metadata only (Jira key, base branch, root-cause text, file paths). No file contents, tokens or diffs. |
| Secrets in the repo | `afrp/.env` and every `.env.*` except `.env.example` are git-ignored. |
| Path traversal in `push_files` | Repo-relative POSIX paths only; `..`, absolute, `\`, `:`, `.git/` rejected. |
| Pathspec / option injection | `GIT_LITERAL_PATHSPECS=1`; `--` before URLs and paths; base branch validated as a ref name. |
| Deleting the wrong folder | Cleanup only removes direct children of `<workspace_root>/runs`. |
| Server-side backstop | Configure branch protection on `main`/`develop` (PR required, no force push). |

---

## 17. Testing

```powershell
pytest                    # offline suite (default excludes live tests)
pytest -m gemini          # one real Gemini call (needs GOOGLE_API_KEY)
pytest -m github          # live run against a real sandbox repo
pytest -m ""              # everything; live tests skip when their env is missing
```

Live tests read credentials from the shell environment or from `afrp/.env` (through the `live_env` fixture, which never overrides real environment variables and is undone after each test).

**Offline suite.** It needs no network, Docker or token.
- `conftest.Origin` builds a **bare git repo** with `main`, `develop` and `feat/add-x` once per session and copies it for each test. `Origin.commit()` simulates upstream pushes.
- `conftest.FakeGitHub` is an in-memory stand-in for `github-mcp-server`. It uses the same tool names and argument shapes and records every call.
- It covers:
  - Full clone at `target_sha` (detached, not shallow) and resume reuse.
  - The drift guard on both `develop` and `feat/add-x`.
  - Gateway guards, branch paging and PR parsing.
  - Message validation and fallback.
  - The Gemini generator with a fake chat model: prompt shape, structured output, per-field fallback, model failure, context-tag stripping, settings parsing, and offline construction of the real client.
  - The full Hook 0 → 1 → 2 flow with two commits and with one.
  - **Draft persistence across loops.**
  - `STALE_BASE` before any remote write, adopt and conflict in Hook 1, partial progress on `MCP_ERROR`, invalid `commit_request` variants, and cleanup.

**Live Gemini test** (`test_live_gemini.py`). It needs `GOOGLE_API_KEY`. It makes one real call and checks that the draft parses and passes the commit-subject and PR-title rules.

**Live GitHub test** (`test_live_github.py`). It needs `AFRP_GITHUB_OWNER`, `AFRP_GITHUB_REPO`, `GITHUB_PERSONAL_ACCESS_TOKEN`, Docker, and optionally `AFRP_LIVE_BASE_BRANCH`. It also uses Gemini when `GOOGLE_API_KEY` is set. It runs the real hooks against a sandbox repo and leaves the PR open for inspection. Close it and delete the branch by hand afterwards.

---

## 18. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `GIT_ERROR ... could not read Username` | Private repo with no token | Export `GITHUB_PERSONAL_ACCESS_TOKEN` |
| `GIT_ERROR existing workspace ... expected ...` | `run_id` reused for another `target_sha` | Use a new `run_id` or delete the old run folder |
| `MCP_ERROR environment variable ... is not set` | Token missing for the MCP container | Export the token |
| `MCP_ERROR ... docker` | Docker not running or not on `PATH` | Start Docker Desktop and `docker pull` the image |
| `MCP_ERROR push_files returned no commit SHA` | MCP server version returns a different shape | Pin a tested image tag |
| `STALE_BASE src/x.cpp changed on 'develop'` | Upstream edited a file the fix overwrites | Re-run on the new base head |
| Slow test suite on Windows | Each `git` call spawns a process | Normal; the session-scoped origin template keeps it to about a minute |
| PR uses template texts although a key is set | Gemini call failed (quota, timeout, invalid key) or `AFRP_LLM_ENABLED=false` | Check the `text generator failed` warning in the logs |
| `400 ... thinking budget` from Gemini | Model cannot disable thinking (e.g. Pro) | Leave `AFRP_LLM_THINKING_BUDGET` empty |
| `429 RESOURCE_EXHAUSTED` | Free-tier quota reached | Wait for the quota window, lower usage, or use a paid key |
| `ModuleNotFoundError: langchain_google_genai` | Dependencies not installed | `pip install -e ".[dev]"` |

---

## 19. Known limitations and extension points

* **Text files only, add or modify only.** `push_files` cannot delete files, rename files, or keep executable bits (it writes mode `100644`).
* **No automatic retry or resume after `MCP_ERROR`** partway through Hook 2. `git_state` records exactly what was written so an operator can finish or roll back.
* **One run at a time** per `run_id`; folders are independent, so concurrent runs only need distinct `run_id`s.
* **PR base = branch source.** To open the PR into a different branch than the one forked from, add a `pr_base` field and pass it to `GitHubGateway`. The guards would then need to allow that one extra branch.
* **Swapping transport.** Anything that implements `async call_tool(name, arguments)` can replace `StdioMcpCaller`, e.g. an HTTP MCP endpoint or a GitHub App token broker.
