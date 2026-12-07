# Confluence Agent Test Suite

> Docker, credentials and cleanup of live artifacts: [afrp/tests/README.md](../README.md).

Tests for the **Confluence Agent** (`afrp.utility_agents.confluence_agent`): the LangGraph nodes that publish, per Jira ticket, a parent page `<KEY>` with two children, the *Investigation and Design* page and the *Final Implementation Record*, through the `mcp-atlassian` MCP server. See the [agent README](../../utility_agents/confluence_agent/README.md) for the design.

## Setup

Requires Python ≥ 3.12; the contract and live tests also need Docker.

```bash
uv venv .venv                                          # or: python -m venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"   # or: .venv/bin/pip install -e ".[dev]"
docker pull ghcr.io/sooperset/mcp-atlassian@sha256:5b7c9b64d4eb3210cab74be8bf3e6aeea9ed14f3042dc59ba5c5287bd4dbe466
```

## Running

| Command | What runs |
|---|---|
| `.venv/bin/python -m pytest afrp/tests/confluence_agent` | The 144 offline tests (default; no Docker, network or credentials) |
| `.venv/bin/python -m pytest afrp/tests/confluence_agent -m confluence_contract -v` | Starts the pinned `mcp-atlassian` image and checks our tool/argument contract (Docker only, dummy credentials) |
| `.venv/bin/python -m pytest afrp/tests/confluence_agent -m confluence -v -s` | Live end-to-end run against a Confluence sandbox space (Docker + credentials); `-s` prints the page URLs |
| `.venv/bin/python -m pytest "afrp/tests/confluence_agent/test_live_confluence.py::test_live_gemini_narrative_is_published" -m confluence -v -s` | Only the Gemini live test: real Gemini prose for both pages, published to the fixed `AFRP-LIVE-GEMINI` pages (Docker + Confluence credentials + `GOOGLE_API_KEY`) |
| `.venv/bin/python -m pytest afrp/tests/confluence_agent -m "" -rs` | Every Confluence Agent test, including contract and live (147 tests); `-rs` shows why a test was skipped |

Live and contract tests are deselected by default through `addopts` in `pyproject.toml`. The live test reads `afrp/.env` (real environment variables win) and skips when anything is missing. It needs `CONFLUENCE_URL`, `AFRP_CONFLUENCE_SPACE_KEY` and either `CONFLUENCE_USERNAME` + `CONFLUENCE_API_TOKEN` (Cloud) or `CONFLUENCE_PERSONAL_TOKEN` (Data Center); `AFRP_CONFLUENCE_PARENT_PAGE_ID` and `GOOGLE_API_KEY` are optional. It **leaves the ticket page `AFRP-<timestamp>` with its design and record child pages** for inspection.

Test files are prefixed `test_confluence_` because the repo uses pytest's default *prepend* import mode, where basenames must be unique across test folders.

## Test infrastructure

| File | Purpose |
|---|---|
| [confluence_fakes.py](confluence_fakes.py) | `FakeConfluence`: in-memory `mcp-atlassian` v0.23.1 with the same tool names, argument shapes, result shapes and error texts (unique titles per space, version bumps, labels, `{"error": ...}` payloads for "not found", and the real ambiguous 404 text *"no content with the given id, or ... does not have permission"*). It can inject tool errors, lose a reply after applying a write, hide a page from title lookups, and simulate human edits. Also `Sessions` (counts container sessions), sample `design_state()` / `record_state()` and a sample diff. |
| [conftest.py](conftest.py) | `isolated_env` (autouse; strips real `CONFLUENCE_*`, `AFRP_CONFLUENCE_*`, `AFRP_LLM_*`, `GOOGLE_API_KEY` and sets dummy Cloud credentials; skipped for `confluence`-marked tests), `config`, `fake`, `gateway`, `sessions`, `make_agent` / `agent` (fixed clock, no-op sleep), `live_env`. |

## Test files

### [test_confluence_nodes.py](test_confluence_nodes.py): 28 tests · agent workflow

Drives `preflight`, `publish_design`, `publish_record`, `skip_docs` and `retry_docs` against `FakeConfluence`.

- **Preflight:** success (space + parent checked once, then no-op); config problems never start a container; auth error and missing parent disable docs; transient errors keep docs enabled for a lazy re-check; disabled agent skips everything.
- **Ticket page tree:** the first publish creates the labelled ticket page `<KEY>` under the configured parent and the design page under it; design and record are siblings under the ticket page, and a current ticket page costs no call; pages from the old layout move under the ticket page on their next publish; a hand-made page holding the ticket title gives `ticket.failure_code = DOC_CONFLICT` and the documents go under the configured parent without disabling docs; a deleted ticket page makes the record fall back to the configured parent (warning, ticket `PENDING`), then the next publish recreates the ticket page and moves the record and the design back under it.
- **Design page:** created under the ticket page with label, revision 1 and `confluence_doc_id`; an unchanged republish costs zero calls and zero containers; a re-approval updates the **same page** with revision 2 and a version comment; the HITL revision reason is redacted; state loss adopts the existing page instead of duplicating; the LLM narrative is generated once and cached; LLM failure publishes from templates with a warning; missing inputs fail the doc without disabling docs; a foreign page with our title gives `DOC_CONFLICT` with no rename; an auth error disables docs so later nodes make no calls.
- **Final record:** links to the design page; self-heals a missing design page (under the ticket page) without calling the LLM; without plan inputs it still goes under the ticket page with the plan note; a deleted design page does not affect it; Path 2 needs no regression results; Path 1 does; an unchanged republish is free.
- **HITL actions:** Skip docs marks both pages `SKIPPED`; Retry docs recovers after credentials are fixed and publishes both pages.

### [test_confluence_upsert.py](test_confluence_upsert.py): 25 tests · duplicate-safe publishing

The create-or-update algorithm: first publish = lookup + create + label; known page = **one** update call; deleted page → lookup → create; adopt by marker after state loss; adopt by label when the marker was edited away; foreign page → `DOC_CONFLICT`; **lost create reply never duplicates**; title-lookup race adopts; transient/409 retries with backoff; exhausted retries → `MCP_ERROR`; auth/unknown errors stop immediately; too-large body truncated once and still owned; manual edits reported (a lost update reply is not mistaken for one); missing parent falls back on create, and on update of an existing page whose new parent is gone (or `CONFIG_ERROR` without a fallback); the result reports the parent actually used; label failure is only a warning, and a transient one (the DNS `[Errno -3] Try again` seen live) is retried first; a transient label lookup is retried instead of becoming a false `DOC_CONFLICT`; repeated "title exists" gives up cleanly.

### [test_confluence_gateway.py](test_confluence_gateway.py): 33 tests · MCP gateway and config

- `classify()` maps 20 representative server/transport messages to error kinds (title exists, auth, not found, conflict, too large, transient, other), including a page ID that only looks like `404`, the ambiguous 404 text that mentions "permission" (not found, not auth) and an "Invalid payload" 400 (not too large).
- Title and ID lookups, `{"error": ...}` payload handling, exact create/update arguments (Markdown, no content echo), label round trip, startup and malformed-response failures.
- Every call stays within `TOOL_ARGUMENTS`, which matches `ENABLED_TOOLS`.
- `server_env()` is least-privilege: our tools only, our space only, Cloud or Data Center credentials, no Jira variables leak.
- `ConfluenceAgentConfig.from_env()` / `problems()` (empty numeric values use defaults, malformed ones become problems instead of exceptions), and `DockerStdioMcpCaller` reports a missing Docker binary and captures the server's stderr (logged at DEBUG, tail attached to startup errors) instead of printing it.

### [test_confluence_render.py](test_confluence_render.py): 17 tests · page rendering and inputs

Section order of both pages; document-control marker and ownership check; record with design link vs embedded plan; Path 2 wording; HTML, heading and table-pipe injection escaped; placeholders for missing optional data; byte budget drops the diff before facts; hard truncation closes code fences; the ticket page body is deterministic, owned and lists both documents; helper escaping (including CDATA `]]>`); pydantic models as inputs; **one name per field** (old spellings such as `jira_ticket_key`, `pull_request_url`, `git_branch`, `root_cause_summary`, `num_passed` are ignored); every missing required field reported; inputs redacted; test-result shapes; diff statistics for new and deleted files, and for content lines that look like `---`/`+++` file headers.

### [test_confluence_redact.py](test_confluence_redact.py): 19 tests · secret scrubbing

13 secret formats masked (GitHub, Atlassian, AWS, Google, Slack, JWT, Bearer/Basic, URL credentials, `password=`/`api_key:` pairs, PEM keys); 5 ordinary strings untouched (SHAs, Jira keys, `tokens: 20`, "Basic arithmetic", PR URLs); custom patterns and nested data.

### [test_confluence_llm.py](test_confluence_llm.py): 22 tests · narrative step (offline)

Full LLM output used; invalid fields fall back individually; one retry then templates; no narrator means templates without a warning; sanitizer keeps allowed links, strips foreign links, HTML and headings, escapes `<`/`&`; keeps inline code verbatim (C++ templates) without letting code spans hide links, HTML or CDATA terminators; rejects empty/oversized fields; Gemini narrator uses the per-document system prompt; `<context>` cannot be closed by input; narrator is `None` when disabled or keyless; the Gemini client is rebuilt per event loop (regression for the live `Event loop is closed` failure when `publish_record` ran in a new loop); the record context labels every number (regression for Gemini turning "2 passed, 1 iteration" into "2 successful iterations").

### [test_confluence_contract.py](test_confluence_contract.py): 1 test · `-m confluence_contract`

Starts the pinned image with `ENABLED_TOOLS` and asserts the server exposes exactly our 6 tools, accepts every argument we send, and requires nothing we don't send. Run it before bumping `DEFAULT_MCP_IMAGE`.

### [test_live_confluence.py](test_live_confluence.py): 2 tests · `-m confluence`

**`test_live_publish_is_idempotent`.** Real sandbox space: preflight → design page → re-approval updates the same page (version increases) → a run with empty state adopts the page (no duplicate) → final record published; asserts the ticket page `<KEY>` is published and neither document fell back to the configured parent. Prints the ticket, design and record URLs.

**`test_live_gemini_narrative_is_published`.** Requires Gemini (skips without `GOOGLE_API_KEY`). Makes a real Gemini request for the design and the record prose, then publishes the ticket page `AFRP-LIVE-GEMINI` and its two children. The key is fixed: the first run creates the pages, later runs find and update the same pages instead of adding new ones. Fails if a Gemini call errors (quota, key, timeout) or a page's prose fell back to templates. Prints, per page, `created` or `updated (vN)`, the prose source and the URL, plus the start of Gemini's summary.

## Latest results

```
pytest afrp/tests/confluence_agent                        → 144 passed, 2 deselected
pytest afrp/tests/confluence_agent -m confluence_contract → not re-run after the ticket-page refactor (tool contract unchanged)
pytest afrp/tests/confluence_agent -m confluence          → not re-run after the ticket-page refactor (re-run to verify the new page tree)
```
