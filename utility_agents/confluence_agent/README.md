# AFRP Confluence Agent

The Confluence Agent is the **documentation utility** of the Autonomous Failure Resolution Platform (AFRP). It runs as a set of deterministic LangGraph nodes and handles one job: publishing the two Confluence pages that document each resolution, the **Investigation and Design** page and the **Final Implementation Record**.

It runs no LLM tool loop. All Confluence reads and writes go through the community **`mcp-atlassian` MCP server** (`sooperset/mcp-atlassian`, Docker, pinned by digest), behind a small allowlisted gateway. The only LLM involvement is optional prose for six narrative fields (Gemini 2.5 Flash by default, see [section 15](#15-llm-narrative-gemini)). Every one of those fields has a deterministic fallback. **Documentation never blocks the fix:** every outcome is recorded in state and the pipeline always continues.

---

## Table of contents

1. [Responsibilities](#1-responsibilities)
2. [Architecture](#2-architecture)
3. [Package layout](#3-package-layout)
4. [Installation](#4-installation)
5. [Configuration](#5-configuration)
6. [State contract](#6-state-contract)
7. [Node: preflight](#7-node-preflight)
8. [Node: publish_design](#8-node-publish_design)
9. [Node: publish_record](#9-node-publish_record)
10. [Duplicate-safe publishing (upsert)](#10-duplicate-safe-publishing-upsert)
11. [HITL actions: Skip docs and Retry docs](#11-hitl-actions-skip-docs-and-retry-docs)
12. [End-to-end pipeline view](#12-end-to-end-pipeline-view)
13. [Wiring into LangGraph](#13-wiring-into-langgraph)

14. [Page content and rendering](#14-page-content-and-rendering)
15. [LLM narrative (Gemini)](#15-llm-narrative-gemini)
16. [Failure codes and recovery](#16-failure-codes-and-recovery)
17. [Security model](#17-security-model)
18. [Testing](#18-testing)
19. [Troubleshooting](#19-troubleshooting)
20. [Known limitations and extension points](#20-known-limitations-and-extension-points)

---

## 1. Responsibilities

| The Confluence Agent **does** | The Confluence Agent **does not** |
|---|---|
| Validate the Confluence config, credentials, space and parent page at run start | Block, pause or roll back the pipeline on any documentation failure |
| Publish the **Investigation and Design** page after every Gate 2 approval (AnalysisReport + ExecutionPlan) | Decide anything about the fix, the plan or the gates |
| Publish the **Final Implementation Record** once the PR exists (patch, verification, configuration record, metrics) | Copy raw logs or full diffs into Confluence (excerpts only, redacted) |
| Update the **same page** on every re-approval and keep a revision history | Create a second page for the same ticket, or rename someone else's page |
| Recover from lost replies, lost state and deleted pages without duplicates | Delete, move or archive pages |
| Scrub secrets before text reaches the LLM or Confluence | Let the LLM write facts (IDs, files, scores, counts, links) |

| Page | Node | Fixed title (the idempotency key) | Parent |
|---|---|---|---|
| Ticket page | first of `publish_design` / `publish_record` | `<KEY>` | `AFRP_CONFLUENCE_PARENT_PAGE_ID`, or the space root |
| Investigation and Design (spec Stage 1, Phase 4) | `publish_design` | `[<KEY>] Investigation and Design (AFRP)` | The ticket page |
| Final Implementation Record (spec Stage 2, Phase 9) | `publish_record` | `[<KEY>] Final Implementation Record (AFRP)` | The ticket page |

```
<AFRP_CONFLUENCE_PARENT_PAGE_ID or space root>
└── <KEY>                                      ticket page
    ├── [<KEY>] Investigation and Design (AFRP)
    └── [<KEY>] Final Implementation Record (AFRP)
```

The ticket page is titled with the Jira key itself (for example `AFRP-123`). It is a short, deterministic index (Jira link, generator, the two document titles); it is rewritten only when that content changes. If it cannot be created (for example `DOC_CONFLICT` with a hand-made page of the same title) or has been deleted, the documents go under the configured parent with a warning, and the next publish recreates the ticket page and moves them back under it.

**Core invariant: one page per document per ticket.** The title is unique per space in Confluence, so the agent never invents a new title. It updates by stored id, adopts its own page by title, or creates the page. It never creates a duplicate.

---

## 2. Architecture

```mermaid
flowchart LR
    subgraph LG[LangGraph pipeline]
        O[Orchestrator] --> G2{Gate 2} --> FX[Fixer] --> G3{Gate 3} --> GIT[Git Agent]
    end

    subgraph CA[afrp.utility_agents.confluence_agent]
        N[nodes.ConfluenceAgent<br/>preflight / publish_design / publish_record]
        IN[core.inputs + core.redact<br/>AgentState → redacted facts]
        R[core.render<br/>markdown pages + byte budget]
        NAR[core.narrative<br/>per-field validation + fallback]
        GEN[llm.narrator<br/>structured output]
        UP[adapters.upsert<br/>create / update / adopt]
        GW[adapters.gateway<br/>6 allowlisted tools + classify]
        STDIO[common.DockerStdioMcpCaller]
    end

    LG <-->|AgentState.confluence_state| N
    N --> IN
    N --> NAR
    NAR -.optional.-> GEN
    GEN -->|HTTPS, redacted facts| LLM[(Gemini 2.5 Flash)]
    N --> R
    N --> UP --> GW --> STDIO
    STDIO -->|JSON-RPC over stdio<br/>docker run -i| MCP[mcp-atlassian<br/>pinned image]
    MCP -->|REST| CF[(Confluence<br/>Cloud or Data Center)]
```

| Layer | Talks to | Writes to Confluence? |
|---|---|---|
| `core` (`inputs`, `redact`, `render`, `narrative`) | Nothing (pure functions) | No |
| `llm` | Gemini API (structured output) | No. It never sees tools or credentials. |
| `adapters.gateway` | `mcp-atlassian` over stdio | Yes, but only `create_page`, `update_page`, `add_label` |
| `adapters.upsert` | The gateway | Through the gateway only |
| `nodes` | Everything above; LangGraph state | Through the upsert only |

**MCP tool allowlist.** The container is started with `ENABLED_TOOLS` set to exactly these tools and `CONFLUENCE_SPACES_FILTER` set to the configured space:

| Tool | Kind | Used for |
|---|---|---|
| `confluence_get_space_page_tree` | read | Preflight: the space exists and the credentials can read it |
| `confluence_get_page` | read | Parent check (by id); exact-title lookup and ownership marker (by title + space) |
| `confluence_get_labels` | read | Ownership fallback when the marker was edited away |
| `confluence_create_page` | write | First publish of a page |
| `confluence_update_page` | write | Every later publish (full-body rewrite, server bumps the version) |
| `confluence_add_label` | write | Tag pages `afrp-managed` |

---

## 3. Package layout

Dependencies only point inwards: `nodes` → `adapters` / `llm` → `core`. `core` has no I/O, and `adapters` and `llm` never import each other. `common` is shared with other utility agents.

```
afrp/utility_agents/
├── common/
│   └── mcp_stdio.py              # DockerStdioMcpCaller, ToolCaller, McpStartupError, McpToolError
└── confluence_agent/
    ├── __init__.py               # public API re-exports (import from here)
    ├── nodes.py                  # ConfluenceAgent: preflight, publish_design, publish_record, skip_docs, retry_docs
    ├── core/                     # pure domain: no I/O
    │   ├── config.py             # ConfluenceAgentConfig, DEFAULT_MCP_IMAGE, ENABLED_TOOLS, MANAGED_LABEL
    │   ├── errors.py             # ConfluenceAgentError, ConfluenceToolError, FailureCode, ErrorKind
    │   ├── state.py              # ConfluenceState, DocState, Revision, ConfluenceAgentInput
    │   ├── inputs.py             # AgentState → DesignFacts / RecordFacts (one name per field, models, redaction)
    │   ├── redact.py             # Redactor (built-in secret patterns + custom regexes)
    │   ├── narrative.py          # FIELD_LIMITS, sanitize, merge, compose (retry + fallback)
    │   └── render/
    │       ├── common.py         # titles, PageMeta, Limits/LEVELS, escaping, marker, revision table
    │       ├── design.py         # render_design, template_design_narrative, plan_section
    │       ├── record.py         # render_record, template_record_narrative
    │       └── budget.py         # fit (degrade levels), hard_truncate
    ├── adapters/                 # I/O boundaries
    │   ├── gateway.py            # ConfluenceGateway, TOOL_ARGUMENTS, classify, docker_gateway_factory
    │   └── upsert.py             # upsert(), DocSpec, UpsertResult
    ├── llm/                      # optional narrator
    │   ├── schema.py             # DesignNarrative, RecordNarrative
    │   ├── prompts.py            # system prompts, render_design_context, render_record_context
    │   └── narrator.py           # make_gemini_narrator (reuses git_agent LlmSettings)
    ├── README.md                 # this guide
    └── our_plan.md               # the team's original draft (kept for history)

afrp/tests/confluence_agent/
├── confluence_fakes.py               # FakeConfluence MCP double, Sessions counter, sample states
├── conftest.py                       # env isolation, config/fake/gateway/agent fixtures, live_env
├── test_confluence_gateway.py        # classify, tool arguments, config, server env
├── test_confluence_upsert.py         # every duplicate-safety scenario
├── test_confluence_render.py         # page layout, escaping, budget, inputs
├── test_confluence_redact.py         # secret patterns
├── test_confluence_llm.py            # narrative validation, fallback, prompts
├── test_confluence_nodes.py          # full node flows, HITL actions
├── test_confluence_contract.py       # opt-in (-m confluence_contract): real image tool contract
└── test_live_confluence.py           # opt-in (-m confluence): live run against a sandbox space
```

---

## 4. Installation

**Prerequisites**

| Requirement | Why |
|---|---|
| Python ≥ 3.12 | Modern typing, `datetime.UTC` |
| Docker | Runs the `mcp-atlassian` image (all nodes that touch Confluence) |
| Confluence Cloud **or** Data Center/Server | Cloud: account email + API token. Data Center: Personal Access Token. |
| A space per product (+ optional parent page) | All AFRP pages for a product live there |
| Space permissions for the account | View, Add pages, Edit pages and Add labels in the target space |
| Gemini API key (optional) | Without it, deterministic templates write the narrative |

```bash
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"   # or: python -m venv .venv && .venv/bin/pip install -e ".[dev]"
docker pull ghcr.io/sooperset/mcp-atlassian@sha256:5b7c9b64d4eb3210cab74be8bf3e6aeea9ed14f3042dc59ba5c5287bd4dbe466
cp afrp/.env.example afrp/.env      # then fill in the Confluence section
.venv/bin/python -m pytest -m confluence_contract   # verifies the image still matches our tool contract
```

> The image is pinned by **digest** (v0.23.1) because the server is pre-1.0 and tool schemas may change. Run the contract test before changing `AFRP_CONFLUENCE_MCP_IMAGE`.

---

## 5. Configuration

`ConfluenceAgentConfig.from_env()` **never raises**: empty numeric variables use their defaults and malformed ones are reported as problems. `config.problems()` lists anything missing or invalid, and `preflight` reports it as `CONFIG_ERROR` without starting a container.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `CONFLUENCE_URL` | yes | — | Site URL. Cloud: `https://<site>.atlassian.net/wiki` |
| `CONFLUENCE_USERNAME` + `CONFLUENCE_API_TOKEN` | Cloud | — | Account email + [API token](https://id.atlassian.com/manage-profile/security/api-tokens) |
| `CONFLUENCE_PERSONAL_TOKEN` | Data Center | — | Personal Access Token (takes precedence over username/token) |
| `CONFLUENCE_SSL_VERIFY` | no | server default | `false` for self-signed Data Center certificates |
| `AFRP_CONFLUENCE_SPACE_KEY` | yes | — | Target space key (one space per product) |
| `AFRP_CONFLUENCE_PARENT_PAGE_ID` | no | space root | Numeric id of the page that holds every per-ticket `<KEY>` page (not the ticket page itself); empty = the `<KEY>` pages sit at the space root |
| `AFRP_CONFLUENCE_ENABLED` | no | `true` | Master switch; `false` marks both pages `SKIPPED` |
| `AFRP_CONFLUENCE_MCP_IMAGE` | no | pinned v0.23.1 digest | Override only with a contract-tested image |
| `AFRP_CONFLUENCE_TIMEOUT_S` | no | `60` | Per tool call (container start: 120 s) |
| `AFRP_CONFLUENCE_MAX_BODY_KB` | no | `16` | Page body byte budget (minimum 4) |
| `AFRP_CONFLUENCE_REDACT_PATTERNS` | no | — | Extra comma-separated regexes to redact; an invalid regex is a `CONFIG_ERROR` |
| `GOOGLE_API_KEY`, `AFRP_LLM_*` | no | see Git Agent | Shared with the Git Agent's `LlmSettings` |

Fixed policies (constructor arguments, not env): `max_retries=2`, `retry_backoff_s=(1.0, 3.0)`, `startup_timeout_s=120`.

**What the container receives.** Only `CONFLUENCE_URL`, the credentials for the detected mode, `CONFLUENCE_SSL_VERIFY` (if set), `TOOLSETS=all` (pins the server's toolset default), `ENABLED_TOOLS`, `CONFLUENCE_SPACES_FILTER` and `READ_ONLY_MODE=false`. No Jira or other variables are forwarded.

---

## 6. State contract

### 6.1 Keys the Confluence Agent reads from `AgentState`

[core/inputs.py](core/inputs.py) is the **only** module that knows upstream field names, and every fact has **exactly one name** (no aliases), typed by `ConfluenceAgentInput` in [core/state.py](core/state.py). Fields shared with the Git Agent use the Git Agent's names and types: `run_id`, `jira_key`, `base_branch`, `target_sha`, `gate_3_decision` (`GateDecision`) and `git_state` (`GitState`, written by the Git Agent). Values may be dicts or pydantic models. All values are redacted before use.

| Key | Used by | Required |
|---|---|---|
| `jira_key` | both | **yes** |
| `run_id` | both | **yes** |
| `jira_url`, `base_branch`, `target_sha` | both | no |
| `analysis_report`: `observed_behavior`, `expected_behavior`, `root_cause`, `reproduction_logs`, `affected_code_surfaces`, `violated_requirements`, `failing_tests`, `ci_job_url`, `first_bad_commit` | design (`root_cause` also record) | **yes** (object) for design |
| `execution_plan`: `summary`, `write_list`, `read_list`, `new_tests`, `impacted_tests`, `steps`, `risks` (items: strings or objects like `{path, functions}`) | design | **yes** (object) |
| `judge_scores` (`C1`, `C2`, `C3`), `judge_threshold` | both | no |
| `gate_history`: `[{gate, decision, note}]`, `steering_notes` | design | no |
| `revision_reason` | both | no (names the revision; redacted) |
| `git_state.pr_url` | record | **yes** |
| `patch_diff` | record | **yes** |
| `local_test_results` | record | **yes** |
| `regression_test_results` | record | **yes** unless `gate_3_decision == "PATH_2"` |
| `git_state.branch_name`, `git_state.commits` (`[{kind, sha}]`), `git_state.pr_number`, `git_state.base_head_sha` | record | no |
| `reviewer_result`: `mode`, `verdict`, `c3`, `findings` | record | no |
| `gate_3_decision` (`PATH_1` / `PATH_2`) | record | no |
| `config_snapshot`, `run_metrics` | record | no (rendered as tables) |

Test results may be `{passed, failed, skipped, duration_s, iterations, summary, tests: [{name, status}]}`, a list of test rows, or plain text. A missing optional field renders as `n/a` or "None recorded." Any other spelling (for example `jira_ticket_key`, `pull_request_url`, `observed_behaviour`, `num_passed`) is ignored, so a producer that uses it gets `MISSING_INPUT` or an `n/a` instead of silently working.

### 6.2 `confluence_state` (written only by the Confluence Agent)

```python
class ConfluenceState(TypedDict, total=False):
    docs_enabled: bool        # False after CONFIG/AUTH errors, Skip docs, or AFRP_CONFLUENCE_ENABLED=false
    preflight_ok: bool        # space/parent verified; publish nodes re-verify lazily when False
    skipped_by_user: bool
    space_key: str
    parent_page_id: str
    failure_code: FailureCode # last agent-level failure
    last_error: str
    ticket: DocState          # the per-ticket parent page <KEY> (status, page_id, url, title, version, content_sha256)
    design: DocState
    record: DocState

class DocState(TypedDict, total=False):
    status: Literal["PENDING", "PUBLISHED", "SKIPPED", "FAILED"]
    page_id: str
    url: str
    title: str
    version: int                   # last version AFRP wrote; a gap on the next write = manual edit
    content_sha256: str            # skip republishing unchanged content
    narrative: dict[str, str]      # cached LLM/template prose
    narrative_input_sha256: str    # cache key (hash of the LLM context)
    narrative_source: Literal["llm", "template", "mixed"]
    revisions: list[Revision]      # {rev, at, run_id, reason}
    warnings: list[str]            # dashboard notices
    failure_code: FailureCode
    last_error: str
```

Nodes also write the top-level **`confluence_doc_id`** (the design page id, as named in the spec) whenever the design page exists.

### 6.3 Document status machine

```mermaid
stateDiagram-v2
    [*] --> PUBLISHED: publish ok
    [*] --> FAILED: MISSING_INPUT / DOC_CONFLICT / MCP_ERROR / CONFIG / AUTH
    [*] --> SKIPPED: Skip docs / disabled
    PUBLISHED --> PUBLISHED: re-publish (same page, revision +1)
    FAILED --> PUBLISHED: Retry docs / next run of the node
    PUBLISHED --> PUBLISHED: unchanged content (no call)
```

A missing `design` or `record` key means the node has not run yet. `PENDING` is reserved in the type for Orchestrator use. `SKIPPED` is sticky until Retry docs.

---

## 7. Node: preflight

Runs once at **run start** (next to `git.prepare`) so configuration problems surface in seconds, not after the analysis.

1. Return `{}` if already `preflight_ok` or skipped by the user.
2. `AFRP_CONFLUENCE_ENABLED=false` → `docs_enabled=False`, no container.
3. `config.problems()` non-empty → `CONFIG_ERROR`, `docs_enabled=False`, **no container started**.
4. Start the container, call `confluence_get_space_page_tree(space_key, limit=1)`, then `confluence_get_page(page_id=parent)` if a parent is configured.

| Outcome | `docs_enabled` | `preflight_ok` | Meaning |
|---|---|---|---|
| OK | `true` | `true` | Publish nodes skip re-verification |
| `CONFIG_ERROR` / `AUTH_ERROR` | `false` | `false` | Later nodes make **no calls** and mark their page `FAILED`; fix and Retry docs |
| `MCP_ERROR` (transient after 2 retries) | `true` | `false` | Publish nodes re-verify inside their own session |

---

## 8. Node: publish_design

Runs after **every Gate 2 approval**, before the Jira plan update and the Fixer. Re-approvals (`REJECTED_SCOPE`, Path 3 to Proposer/Analyzer, regression failure routed back) update the same page.

```mermaid
flowchart TB
    A{docs enabled?} -- no --> S[SKIPPED or FAILED<br/>no calls]
    A -- yes --> B{required inputs?}
    B -- no --> F1[FAILED: MISSING_INPUT<br/>docs stay enabled]
    B -- yes --> C[build redacted facts]
    C --> D{narrative cache hit?}
    D -- yes --> E
    D -- no --> L[LLM: 1 call, 1 retry<br/>per-field fallback] --> E[content hash]
    E --> U{same content already published?}
    U -- yes --> Z["return {} (no container)"]
    U -- no --> R[render + byte budget<br/>revision n+1] --> UP[upsert] --> P[PUBLISHED<br/>confluence_doc_id]
    UP -- error --> F2[FAILED + code]
```

**Call sequence**

| Situation | MCP calls |
|---|---|
| First publish (preflight already OK) | ticket page `get_page(title)` → `create_page` → `add_label`, then the same 3 for the design page (6) |
| Re-approval (page id in state) | `update_page` (1) |
| Unchanged content | none, and no container |
| State lost, pages exist | ticket page and design page each `get_page(title)` → `update_page` → `add_label` (6) |
| Preflight not yet OK | + `get_space_page_tree` (+ `get_page(parent)`) first |

Revision reasons: `initial publication`, then `plan re-approved at Gate 2`, or `revision_reason` from state when provided. Each update sets Confluence's version comment to `AFRP rev <n>: <reason>`.

---

## 9. Node: publish_record

Runs once the **PR exists**: after Gate 3 Path 1 once full regression passes, or right away on Path 2 (fast-track). Order: Git → Confluence → Jira, so Jira can link both pages.

1. Build redacted record facts (`MISSING_INPUT` if required fields are absent).
2. Get the record narrative (cache or LLM) **before** starting the container.
3. If the ticket, design and record pages are already published and the content is unchanged → `{}`.
4. In one MCP session:
   1. Verify the space if `preflight_ok` is false.
   2. **`ensure_ticket`:** reuse the ticket page from state (0 calls), or create/adopt `<KEY>` under the configured parent.
   3. **`ensure_design`:**
      - Design `PUBLISHED` in state → reuse its id and URL (0 calls).
      - Otherwise, if design inputs exist → publish it with the **cached narrative or templates, never the LLM** (revision reason `published at closure (self-heal)`).
      - If the self-heal fails (non-auth) → mark design `FAILED` and continue without it.
   4. Render the record: recap + **link to the design page**, or the **full approved plan** when there is no design page.
   5. Upsert as a **child of the ticket page** (a sibling of the design page). If the ticket page was deleted, fall back to the configured parent; the next publish recreates the ticket page and moves the record back.

A published design page is never rewritten by `publish_record` (that would replace its LLM prose with templates); its content and position belong to `publish_design`.

---

## 10. Duplicate-safe publishing (upsert)

[adapters/upsert.py](adapters/upsert.py) is the only code that writes pages.

```
for attempt in 1 .. 1 + max_retries:
    1. page_id in state      -> update_page                      (1 call)
                                NOT_FOUND (deleted) -> drop id, continue with 2
    2. get_page(title)       -> found and ours (marker or label) -> update_page + add_label  ("adopt")
                                found and not ours               -> DOC_CONFLICT (no rename, no write)
    3. not found             -> create_page + add_label
                                TITLE_EXISTS (lost reply / race) -> next attempt adopts it
                                NOT_FOUND parent                 -> retry under the fallback parent
       adopt update NOT_FOUND    -> the page exists, so its new parent is gone: retry under the fallback parent
    TRANSIENT / CONFLICT     -> sleep 1 s, 3 s, then retry
    TOO_LARGE                -> hard-truncate the body once, retry
    AUTH / STARTUP / OTHER   -> stop immediately
```

**Ownership.** A page is AFRP's when its body contains the marker line `Generated by AFRP for **<KEY>**`, or the document-control rows `Jira key … <KEY>` and `Generated by … AFRP`, **or** it carries the `afrp-managed` label. The marker survives the server's Markdown → storage → Markdown round trip (verified with the server's own converter). `run_id` is not part of ownership, so reruns on the same ticket adopt the page.

**Scenarios covered**

| Scenario | Result |
|---|---|
| Create succeeded but the reply was lost | Retry finds the page by title, sees the marker, updates it. One page. |
| Workflow state lost / new run on the same ticket | Title lookup adopts the existing page. |
| A human deleted the page | Stored id fails with NOT_FOUND → lookup → create. The server's 404 text ("no content with the given id, or ... does not have permission") is classified NOT_FOUND, not AUTH. |
| A human edited the page between publishes | Overwritten; warning `overwrote N manual edit(s) made since AFRP version V`. |
| A hand-made page already uses our exact title | `DOC_CONFLICT`; nothing is written or renamed. |
| Label could not be added | Warning only; ownership relies on the marker. |
| Title lookup masks a transient error as "not found" (server quirk) | Create returns "already exists" → next attempt adopts. |

---

## 11. HITL actions: Skip docs and Retry docs

| Action | Method | Effect |
|---|---|---|
| **Skip docs** | `agent.skip_docs(state)` (sync) | `docs_enabled=False`, `skipped_by_user=True`; unpublished pages → `SKIPPED` (warning `skipped by user`). Published pages are kept. Later nodes make no calls. |
| **Retry docs** | `await agent.retry_docs(state)` | Clears failures and the skip flag, re-runs `preflight`, then `publish_design` if it is not published and `execution_plan` exists, then `publish_record` if it is not published and a PR URL exists. Returns the merged update. |

Both return a normal state update to merge into `AgentState`. Because every node is idempotent, Retry docs is safe at any time, including after workspace cleanup.

---

## 12. End-to-end pipeline view

```mermaid
flowchart LR
  ingest[Ingestion] --> gp[git.prepare] --> pf[confluence.preflight] --> an[Analyzer] --> g1{Gate 1} --> pr[Proposer] --> g2{Gate 2}
  g2 -- approve --> pd[confluence.publish_design] --> ju[Jira: plan + design link] --> fx[Fixer]
  fx --> rv[Reviewer] --> g3{Gate 3}
  rv -- REJECTED_SCOPE --> pr
  g3 -- Path 3 --> pr
  g3 -- "Path 1: regression passes / Path 2" --> gpub[git.publish] --> prc[confluence.publish_record] --> jr[Jira: In Review + links] --> close[Close]
```

| Event | Node | Typical result |
|---|---|---|
| Run starts | `preflight` | `preflight_ok=true` |
| Gate 2 approve #1 | `publish_design` | Design page v1, revision 1 |
| Re-plan, Gate 2 approve #2 | `publish_design` | Same page v2, revision 2 |
| Fixer / Reviewer / Gate 3 loops | — | No Confluence activity |
| PR opened | `publish_record` | Record page v1 under the design page |
| Closure retried | `publish_record` | No-op if unchanged, else revision 2 |

---

## 13. Wiring into LangGraph

```python
from afrp.utility_agents.confluence_agent import (
    ConfluenceAgent, ConfluenceAgentConfig, make_gemini_narrator, route_on_docs_status,
)

docs = ConfluenceAgent(
    ConfluenceAgentConfig.from_env(),
    # None when AFRP_LLM_ENABLED=false or GOOGLE_API_KEY is empty -> templates only.
    narrator=make_gemini_narrator(),
)

graph.add_node("confluence_preflight", docs.preflight)
graph.add_node("confluence_design", docs.publish_design)
graph.add_node("confluence_record", docs.publish_record)

graph.add_edge("git_prepare", "confluence_preflight")
graph.add_edge("gate_2_approved", "confluence_design")
graph.add_edge("confluence_design", "jira_update_plan")
graph.add_edge("git_publish_ok", "confluence_record")      # only after git_state.status == PR_OPENED
graph.add_conditional_edges("confluence_record", route_on_docs_status, {"continue": "jira_in_review"})
```

Jira hand-off: read `confluence_state.design.url` and `confluence_state.record.url`. Omit a link when the page status is not `PUBLISHED`.

Merge `ConfluenceAgentInput` keys (see [6.1](#61-keys-the-confluence-agent-reads-from-agentstate); shared keys are identical to `GitAgentInput`) and `confluence_state` / `confluence_doc_id` into the shared `AgentState` TypedDict.

### Using a custom gateway (tests, alternative transport)

```python
from contextlib import asynccontextmanager
from afrp.utility_agents.confluence_agent import ConfluenceAgent, ConfluenceGateway

@asynccontextmanager
async def factory():
    yield ConfluenceGateway(config, my_tool_caller)   # anything with: async call_tool(name, arguments)

agent = ConfluenceAgent(config, gateway_factory=factory)
```

---

## 14. Page content and rendering

Pages are rendered as Markdown and sent with `content_format="markdown"`. The server converts them to Confluence storage format, so code blocks become Code macros and tables become native tables.

### 14.1 Investigation and Design

| # | Section | Source |
|---|---|---|
| 1 | Marker line + **Document control** table (Jira key, document, run id, revision, base branch, target SHA, AFRP version, last published) | code |
| 2 | Summary | LLM `problem_summary` |
| 3 | Failure facts (failing tests, CI job, first bad commit, affected surfaces), observed and expected behaviour | code |
| 4 | Root cause + **Reproduction evidence** (last N log lines, redacted) | LLM `root_cause_explanation` + code |
| 5 | Violated requirements | code |
| 6 | Execution plan: summary, Write-List, Read-List, new and impacted tests, steps, risks | code |
| 7 | Plan rationale | LLM `plan_rationale` |
| 8 | Assurance: Judge C1/C2 vs threshold R, gate decisions, steering notes | code |
| 9 | Revision history | code (from state) |

### 14.2 Final Implementation Record

| # | Section | Source |
|---|---|---|
| 1 | Marker + Document control | code |
| 2 | Recap + design page link (**or** the full approved plan when no design page exists) | LLM `recap_paragraph` + code |
| 3 | Outcome: PR, branch, commits (kind + short SHA), Gate 3 path, full regression | code |
| 4 | Patch: files changed (+/−), rationale, diff excerpt | code + LLM `patch_rationale` |
| 5 | Verification: local tests, Reviewer (mode, verdict, C3, findings), full regression or "Delegated to CI (Gate 3 Path 2)" | code |
| 6 | **Configuration record**: target SHA, base head at publish, everything in `config_snapshot` (flattened) | code |
| 7 | **Execution metrics**: everything in `run_metrics` (flattened) + Judge scores | code |
| 8 | Outcome summary | LLM `outcome_summary` |
| 9 | Revision history | code |

### 14.3 Byte budget

`fit()` renders at progressively smaller levels until the body is within `AFRP_CONFLUENCE_MAX_BODY_KB`:

| Level | Diff lines | Evidence lines | Test rows | Finding details |
|---|---|---|---|---|
| 0 | 150 | 30 | 50 | yes |
| 1 | 60 | 30 | 50 | yes |
| 2 | 0 (link to PR) | 15 | 25 | yes |
| 3 | 0 | 0 | 10 | yes |
| 4 | 0 | 0 | 0 | count only |

If level 4 is still too large, the body is hard-truncated at a line boundary, an open code fence is closed, a "Truncated" note is appended, and a warning is recorded. Facts, links and narrative are never degraded. Failing tests are listed before passing ones.

### 14.4 Escaping

- Facts are HTML-escaped. Line-start block syntax (`#`, `>`, `|`, `=`, `---`, `1.`) is neutralised, so data cannot create headings or quotes.
- Table cells escape `|` and flatten newlines.
- Inline code and fences grow their backtick runs to fit the content. `]]>` is broken up because the server stores code blocks as CDATA.
- Links are emitted only for `http(s)` URLs.

---

## 15. LLM narrative (Gemini)

### 15.1 Pipeline

1. Code builds a **trimmed, redacted context**. Design: facts, plan and the last 40 log lines. Record: plan summary, file stats, the first 120 diff lines, test counts, Reviewer result.
2. Cache check: `sha256(kind + context)` equals `narrative_input_sha256` → reuse, no call.
3. **One** structured-output call (`DesignNarrative` / `RecordNarrative`). It is retried once if the call fails or yields no usable field.
4. Every field is validated separately. A valid field is used; an invalid one falls back to its deterministic template.
5. `narrative_source` records `llm`, `mixed` or `template`. Fallbacks add a warning (`narrative written by template fallback: the LLM step failed` or `N narrative field(s) used the template fallback`).

The LLM is never called by `ensure_design` (self-heal) or by Retry docs when the inputs are unchanged.

### 15.2 Field rules (`core/narrative.py`)

| Document | Field | Max chars |
|---|---|---|
| design | `problem_summary` | 1200 |
| design | `root_cause_explanation` | 2500 |
| design | `plan_rationale` | 1500 |
| record | `recap_paragraph` | 1200 |
| record | `patch_rationale` | 1500 |
| record | `outcome_summary` | 1000 |

Sanitising: control characters, HTML tags and heading markers are removed. Markdown links are kept only when their host is the PR, Jira, CI or Confluence host; bare foreign URLs become `[link removed]`. Outside inline code, `<` and `&` are escaped; single-line inline code spans are kept verbatim so C++ such as `std::vector<int>` survives (links are vetted before code spans are split out, so a span cannot hide a foreign link). Empty or oversized fields are rejected and replaced by the template.

### 15.3 Prompt design (`llm/prompts.py`)

- The Gemini client is built once per event loop (`common/event_loop.py`): `publish_design` and `publish_record` may run in different loops, and a client reused across loops fails with `Event loop is closed`.
- The context states every number next to its label ("2 passed, 0 failed; Fixer iterations: 1") and the prompt forbids combining or reinterpreting counts.
- One system prompt per document. The model writes only the requested prose fields, grounded in the context, with no headings, tables, HTML or code blocks, no invented facts, and no mention of AI or AFRP.
- Context is wrapped in `<context>…</context>` and declared as **data**. Any `<context>` tags inside it are stripped, so the block cannot be closed early.

### 15.4 Using it

```python
from afrp.utility_agents.confluence_agent import make_gemini_narrator
from afrp.utility_agents.git_agent import LlmSettings

narrator = make_gemini_narrator()                          # from AFRP_LLM_* / GOOGLE_API_KEY
narrator = make_gemini_narrator(LlmSettings(model="gemini-2.5-pro", thinking_budget=None))
narrator = make_gemini_narrator(llm=my_langchain_chat_model)   # any model with structured output
```

Any `async (kind, context) -> Mapping` callable can be passed as `narrator`.

---

## 16. Failure codes and recovery

| Code | Raised in | Meaning | Effect | Suggested recovery |
|---|---|---|---|---|
| `CONFIG_ERROR` | preflight, publish | Missing/invalid config, Docker or image unavailable, space or parent page not found, invalid redaction regex | `docs_enabled=false`; later nodes make no calls | Fix `afrp/.env` / Docker, then Retry docs |
| `AUTH_ERROR` | preflight, publish | 401/403 or missing space permission | `docs_enabled=false` | Fix the token or permissions, then Retry docs |
| `MISSING_INPUT` | publish | A required `AgentState` field is absent (an Orchestrator bug, since the gates already passed) | That page `FAILED`; docs stay enabled | Fix the producing agent, re-run the node |
| `DOC_CONFLICT` | publish | A page with our exact title exists but is not AFRP-managed | That page `FAILED`; nothing written | Rename or delete the foreign page (or add the `afrp-managed` label), then Retry docs |
| `MCP_ERROR` | preflight, publish | Retries exhausted (429/5xx/timeout/conflict) or an unexpected server response | That page `FAILED` (preflight: docs stay enabled) | Inspect `last_error`; Retry docs |

On every failure:
- `route_on_docs_status` still returns `"continue"`. The Fixer, Jira and closure proceed, and Jira omits the missing link.
- `failure_code` and `last_error` are written on the page's `DocState` (and on `confluence_state` for agent-level failures).
- Nothing is rolled back; published pages remain.

---

## 17. Security model

| Concern | Control |
|---|---|
| Token in argv / process list | `docker run -e NAME` (no value). Values are passed through the child environment only. |
| Token reaching other services | The container receives only Confluence variables; no Jira/GitHub/LLM secrets are forwarded. |
| Over-privileged server | `ENABLED_TOOLS` exposes 6 tools; `CONFLUENCE_SPACES_FILTER` limits it to one space. Delete/move/permission tools are unreachable. |
| LLM misuse of Confluence | The gateway is never bound to an LLM; the LLM returns JSON prose only. |
| Secrets in pages or LLM prompts | `Redactor` runs on every input before rendering and before the LLM: GitHub/Atlassian/AWS/Google/Slack tokens, JWTs, `Authorization`/`Bearer`/`Basic`, URL credentials, `password=`-style pairs, PEM keys, plus custom regexes. |
| Data sent to the LLM provider | Redacted, trimmed facts: Jira key, behaviours, root cause, a 40-line log tail, plan items, file stats, the first 120 diff lines, test counts. No credentials and no full logs. |
| Markup / prompt injection from CI logs or Jira text | Facts are escaped (section 14.4); the LLM context is fenced as data; every LLM field is sanitised or replaced by a template. |
| Overwriting someone else's page | Ownership check (marker or label) before any update; `DOC_CONFLICT` otherwise. |
| Silent page bloat | Byte budget and hard truncation with a visible note. |
| Supply chain | Image pinned by digest; `pytest -m confluence_contract` verifies its tool contract. |
| Secrets in the repo | `afrp/.env` and every `.env.*` except `.env.example` are git-ignored. |

---

## 18. Testing

```bash
.venv/bin/python -m pytest afrp/tests/confluence_agent   # 115 offline tests (default excludes opt-in tests)
.venv/bin/python -m pytest -m confluence_contract        # real image: tool names + argument contract (Docker only)
.venv/bin/python -m pytest -m confluence                 # live run against a sandbox space
```

**Offline suite.** It needs no network, Docker or credentials.
- `FakeConfluence` is an in-memory `mcp-atlassian` v0.23.1 with the same tool names, argument shapes, result shapes and error texts. It can inject errors, lose replies, hide pages from title lookup and simulate human edits.
- `isolated_env` strips real Confluence/LLM settings and sets dummy credentials.
- It covers: every upsert scenario in [section 10](#10-duplicate-safe-publishing-upsert), preflight outcomes, re-approval revisions, the narrative cache, LLM fallback, self-heal, Path 1/2 rules, HITL actions, the ticket page tree, page layout, escaping, byte budget, single-name inputs, redaction patterns and error classification.

**Contract test.** It starts the pinned image with dummy credentials and asserts that it exposes exactly our 6 tools, accepts every argument we send, and requires nothing we don't send.

**Live test.** It needs `CONFLUENCE_URL`, `AFRP_CONFLUENCE_SPACE_KEY`, credentials and Docker (optionally `AFRP_CONFLUENCE_PARENT_PAGE_ID` and `GOOGLE_API_KEY`). It runs preflight → design → re-approval (same page, higher version) → a run with empty state (adopts, no duplicate) → record, and asserts both documents sit under the `<KEY>` ticket page. It leaves the ticket page and its two children for inspection.

Per-file details: [afrp/tests/confluence_agent/TESTS.md](../../tests/confluence_agent/TESTS.md).

---

## 19. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `CONFIG_ERROR set CONFLUENCE_USERNAME + CONFLUENCE_API_TOKEN ...` | Credentials not exported or `afrp/.env` not loaded | Load the env file before `from_env()` |
| `CONFIG_ERROR cannot start MCP server` / `'docker' is not on PATH` | Docker not running or image not pulled | Start Docker; `docker pull` the pinned digest |
| `CONFIG_ERROR space 'X': ... Not Found` | Wrong space key (keys are case-sensitive) or no View permission | Check the key and the account's space permissions |
| `CONFIG_ERROR parent page N not found or not visible` | Wrong `AFRP_CONFLUENCE_PARENT_PAGE_ID` | Use the numeric id from the page URL |
| `AUTH_ERROR ... 401` | Expired or revoked token; Cloud URL missing `/wiki` | Recreate the token; use `https://<site>.atlassian.net/wiki` |
| `AUTH_ERROR ... permission` | Account cannot add or edit pages or labels | Grant Add/Edit page and label permissions in the space |
| `DOC_CONFLICT a page titled ... is not AFRP-managed` | A human created a page with the exact AFRP title | Rename it, or label it `afrp-managed` if it should be adopted |
| Page published but uses template prose | Gemini failed (quota, timeout, key) or `AFRP_LLM_ENABLED=false` | Check `narrative_source` and `warnings`; see the Git Agent's LLM troubleshooting |
| Warning `page body was truncated ...` | Very large diff/logs even at level 4 | Raise `AFRP_CONFLUENCE_MAX_BODY_KB` |
| Warning `overwrote N manual edit(s) ...` | Someone edited an AFRP page | Expected; earlier versions remain in Confluence page history |
| A document sits under the configured parent, not under `<KEY>` | The ticket page was deleted, or its title is taken by a hand-made page (`ticket.failure_code = DOC_CONFLICT`) | Remove/rename the conflicting page, then Retry docs or the next publish; the documents are moved back under the ticket page |
| Server log lines `Can't find '<title>' page` / `Page ... not found in space` | Normal: every publish looks the exact title up before creating it (that is what prevents duplicates) | Nothing; these lines are captured and only shown with `--log-cli-level=DEBUG` |
| Warning `label 'afrp-managed' could not be added` with `[Errno -3] Try again` | DNS inside the container failed temporarily; it is retried with backoff first | Usually nothing (the marker still proves ownership). If it recurs, set DNS servers for Docker (`"dns"` in the daemon's `daemon.json`) |
| `pytest -m confluence_contract` fails after an image bump | Server changed tool names or arguments | Keep the old digest, or update `TOOL_ARGUMENTS` and the gateway |
| Self-signed TLS errors on Data Center | Corporate CA | `CONFLUENCE_SSL_VERIFY=false` (or install the CA in the image) |

---

## 20. Known limitations and extension points

* **One space per config.** Run one `ConfluenceAgent` per product configuration.
* **Full-body rewrite.** Inline comments anchored to rewritten text may become unresolved; manual edits are overwritten (with a warning). Page history keeps every version.
* **No attachments, deletion, archiving or moves.** Those tools are deliberately not enabled.
* **Markdown fidelity is the server's.** Conversion to storage format is done by `mcp-atlassian`; complex Markdown is avoided on purpose.
* **Ticket key is the identity.** If a Jira key changes mid-run, the new key gets new pages.
* **Concurrent runs on one ticket** converge on the same page (last writer wins); they never duplicate.
* **Upstream schemas are provisional.** The Analyzer, Proposer and Reviewer outputs are not frozen yet; adapt [core/inputs.py](core/inputs.py) only.
* **Swapping transport.** Anything implementing `async call_tool(name, arguments)` can replace `DockerStdioMcpCaller`, for example a Rovo MCP v2 adapter. The nodes and the upsert are unaffected as long as the gateway keeps its six methods.
* **Shared caller.** `common.DockerStdioMcpCaller` is ready for the Jira Agent (same image). The Git Agent still uses its own `StdioMcpCaller`.

---