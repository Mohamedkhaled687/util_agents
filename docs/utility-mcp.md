# AFRP utility MCP setup and user guide

The local `afrp-utilities` server gives Codex, Claude Code, and other stdio MCP clients access to AFRP’s Git and Confluence workflows. [AGENTS.md](../AGENTS.md) provides the workflow instructions that coding agents can load from a project. The MCP client configuration tells the client how to start the Python server and pass its environment.

For worker development or integration into your own workflow, see [AFRP workers and other LangChain or LangGraph systems](#afrp-workers-and-other-langchain-or-langgraph-systems).

## How the interface works

```mermaid
flowchart LR
    Client["Coding agent"] -->|"MCP over stdio"| AFRP["AFRP utility MCP server"]
    AFRP --> Git["Git Agent"]
    AFRP --> Docs["Confluence Agent"]
    Git --> Local["Host Git CLI"]
    Git --> GitHub["GitHub MCP server in Docker"]
    Docs --> Atlassian["mcp-atlassian in Docker"]
```

| Component | Behavior |
| --- | --- |
| [Git Agent](../afrp/utility_agents/git_agent/README.md) | Uses host Git to clone at a specific commit and fetch the base branch. Checks whether the base changed any submitted file. Uses the official GitHub MCP server to list branches and PRs, create the fix branch, push complete text files as fix and optional test commits, and open a PR. |
| [Confluence Agent](../afrp/utility_agents/confluence_agent/README.md) | Checks the configured space and optional parent page. Renders evidence into a ticket page with **Investigation and Design** and **Final Implementation Record** child pages. Uses the pinned `mcp-atlassian` server for page lookup, creation, update, labels, and the space tree check. Managed-page ownership and manual-edit checks remain in the publishing workflow. |
| [AFRP MCP entry point](../afrp/utility_agents/mcp_server.py) | Reuses the utility agents and keeps run state in memory. Takes a Jira key for naming and linking. Uses deterministic text templates, so no Gemini key is needed. Testing, approval decisions, issue creation, and merge operations are outside this interface. The Python Git Agent’s explicit workspace discard/reset operation remains available to its existing callers. |

## 1. Install the local server

Use a trusted AFRP checkout, Python 3.12 or later, Git on `PATH`, and a running Docker engine. Install the package in a dedicated environment. The coding-agent process needs access to the same Docker daemon and Git executable.

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
git --version
docker info
```

**macOS or Linux**

```sh
python3.12 -m venv .venv
./.venv/bin/python -m pip install -e .
git --version
docker info
```

Run these commands from the AFRP checkout. The first remote operation may pull the corresponding container image. GitHub uses `ghcr.io/github/github-mcp-server` by default. Set `AFRP_GITHUB_MCP_IMAGE` to a tested release tag for team use. Confluence has a digest-pinned default in its [configuration](../afrp/utility_agents/confluence_agent/core/config.py).

## 2. Supply credentials and select targets

Set the relevant variables in the environment of the process that launches the coding agent. Use your own credentials and a test repository or space for initial remote calls. See [the environment template](../afrp/.env.example) for optional settings. The MCP entry point reads environment variables. If you keep an `.env` file, load its values into the client’s launch environment first.

| Integration | Environment variables |
| --- | --- |
| GitHub | `AFRP_GITHUB_OWNER`, `AFRP_GITHUB_REPO`, and `GITHUB_PERSONAL_ACCESS_TOKEN`. Use a fine-grained token restricted to that repository with Contents and Pull requests read/write and Metadata read. |
| Confluence Cloud | `CONFLUENCE_URL` including `/wiki`, `AFRP_CONFLUENCE_SPACE_KEY`, `CONFLUENCE_USERNAME` (account email), and `CONFLUENCE_API_TOKEN`. |
| Confluence Data Center | `CONFLUENCE_URL`, `AFRP_CONFLUENCE_SPACE_KEY`, and `CONFLUENCE_PERSONAL_TOKEN`. A set personal token selects Data Center authentication. |
| Optional targets | `AFRP_WORKSPACE_ROOT` for Git clones (default `~/.afrp/workspace`) and numeric `AFRP_CONFLUENCE_PARENT_PAGE_ID` to group ticket pages under an existing page. Without a parent, ticket pages go at the space root. |

The workflows are independent. For GitHub-only use, set `AFRP_CONFLUENCE_ENABLED=false`. For Confluence-only use, leave GitHub unconfigured and use a PR URL from your existing workflow if publishing a final record. Use a Confluence account with read access to the space and parent and permission to create, update, and label pages for publication. Load secrets through your local secret manager or shell environment and keep them out of prompts, committed client settings, and `AGENTS.md`.

## 3. Register the server

Use the absolute path of the environment’s Python executable so the MCP client can start it from any project. The common launch command is `<python-executable> -m afrp.utility_agents.mcp_server`. It starts a stdio server and waits for MCP messages.

### Codex

Merge this into `~/.codex/config.toml` for personal use, or into `.codex/config.toml` in a trusted project for project scope. Replace the example path, and add any other environment variable names you use to `env_vars`. For macOS and Linux, use a path ending in `.venv/bin/python`. Start a fresh session after configuration changes. See [Codex MCP configuration](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) and [AGENTS.md discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md).

```toml
[mcp_servers.afrp-utilities]
command = 'C:\src\afrp\.venv\Scripts\python.exe'
args = ["-m", "afrp.utility_agents.mcp_server"]
startup_timeout_sec = 30
tool_timeout_sec = 900
env_vars = [
  "AFRP_GITHUB_OWNER", "AFRP_GITHUB_REPO", "GITHUB_PERSONAL_ACCESS_TOKEN",
  "AFRP_WORKSPACE_ROOT", "AFRP_GITHUB_MCP_IMAGE",
  "CONFLUENCE_URL", "CONFLUENCE_USERNAME", "CONFLUENCE_API_TOKEN",
  "CONFLUENCE_PERSONAL_TOKEN", "AFRP_CONFLUENCE_SPACE_KEY",
  "AFRP_CONFLUENCE_PARENT_PAGE_ID", "AFRP_CONFLUENCE_ENABLED",
]
```

Check registration with `codex mcp list` and check the connection with `/mcp` in an interactive session. For the IDE, make the same variables available to the IDE process and open a new session.

### Claude Code

From the project where you want to use the tools, register the server in project-local user settings. Run Claude Code from the same environment containing the variables in step 2. Replace the Python path for your installation. See [Claude Code MCP setup](https://code.claude.com/docs/en/mcp).

```powershell
claude mcp add --transport stdio --scope local afrp-utilities -- 'C:\src\afrp\.venv\Scripts\python.exe' -m afrp.utility_agents.mcp_server
claude mcp list
```

Use `/mcp` inside Claude Code to check the connection. For team registration, merge this example into the project’s `.mcp.json` and have each user set `AFRP_MCP_PYTHON` to their Python executable’s absolute path. Use one registration method per project.

```json
{
  "mcpServers": {
    "afrp-utilities": {
      "type": "stdio",
      "command": "${AFRP_MCP_PYTHON}",
      "args": ["-m", "afrp.utility_agents.mcp_server"],
      "timeout": 900000
    }
  }
}
```

Claude Code v2.1.277 or later can load `AGENTS.md` directly. If the project already uses `CLAUDE.md`, add `@AGENTS.md` to it or set **Project instructions** to read both files. The import also works for older clients. See [Claude Code project instructions](https://code.claude.com/docs/en/memory#agentsmd).

### Other stdio MCP clients and project sharing

Register the same command and argument list, with stdio transport and the variables from step 2. In an application running elsewhere, the checkout, Python environment, Git, Docker, and credentials must be available where the MCP server actually executes. For a different product repository, add or merge the root `AGENTS.md` guidance there and update its guide link. Share the AFRP checkout or a package built from the same revision along with this guide.

## 4. Verify and use the tools

Start with this prompt in a new coding-agent session:

> Use the AFRP utility MCP `configuration` tool. Tell me which GitHub repository and Confluence space are configured and report any missing variables. Make no remote calls.

This checks the client connection and environment. `confluence_preflight` checks live access without creating pages. `git_reserve` checks live branch availability after `git_prepare` has created a local clone.

| Tool | Use and result |
| --- | --- |
| `configuration` | Inspect configured targets and static configuration problems. |
| `run_start`, `run_status` | Open a run with an existing Jira key and inspect its progress. Save the returned `run_id`. |
| `git_prepare` | Provide the base branch and a hexadecimal target object ID of at least 7 characters. Look for `WORKSPACE_READY` and the clone path. |
| `git_reserve` | Look for `BRANCH_RESERVED` or `PR_OPENED` if an open PR already exists for the ticket branch and base. |
| `git_publish` | Provide the reviewed full-text files and approved decision. Success is `PR_OPENED` with a URL. |
| `git_cleanup` | Delete the local run clone after an opened PR and completed handoff. |
| `confluence_preflight` | Check credentials, space, and optional parent. Look for `preflight_ok: true`. |
| `confluence_publish_design` | Publish or update design documentation. Supply `analysis_report` and `execution_plan`. A documented revision can include `revision_reason`. |
| `confluence_publish_record` | Publish the final record using the PR, diff, test results, and gate decision. |
| `confluence_skip_docs` | Record a user decision to skip further documentation for this run. |
| `confluence_retry_docs` | Re-run preflight and attempt eligible unpublished pages using evidence already provided. |
| `confluence_mark_closed` | Add the actual closure status and optional reason to a published design when a run ends without a PR. |

### Example prompts

> Start an AFRP run for DEMO-42. Prepare a Git workspace for branch `develop` at the full commit SHA I provide, then check its ticket branch. Give me the run ID, workspace path, and Git status. Stop before publishing.

> For that run, publish the approved changes we tested. Put code changes in `fix_files` and test-only changes in `test_files`. Use the approved `PATH_1` decision, preserve the workspace, and report the PR URL.

> For that same run, check Confluence access and publish the approved design using the supplied analysis and plan. After the PR is available, use its link, the actual patch diff, and the local and regression results to publish the final record. Report the page links and warnings.

### Payload details

- Git publish takes `commit_request` with `fix_files` and optional `test_files`. Each entry is an object with `path` and `content`. For example, `{"path":"docs/example.txt","content":"Updated text\n"}` replaces or creates the whole text file. A diff or a file path alone cannot serve as the contents. File deletion and binary uploads are outside this payload.
- Design takes nonempty objects. Typical analysis keys include `observed_behavior`, `expected_behavior`, `root_cause`, and `failing_tests`. Typical plan keys include `summary`, `write_list`, `steps`, and `risks`. Use the [evidence mapping](../afrp/utility_agents/confluence_agent/core/inputs.py) for supported nested keys.
- A final record requires `patch_diff`, `local_test_results`, and a PR link. The server reuses the run’s GitHub PR URL, or accepts an existing PR’s HTTPS URL in `pr_url` for Confluence-only use. A result object can contain `passed`, `failed`, `skipped`, and `duration_s`. `PATH_1` also requires `regression_test_results`. `PATH_2` records the approved fast track. The server formats evidence supplied by the caller, so the coding agent must run or obtain the checks and report the real result.

## Recovery and run lifetime

- **MCP transport or discovery failure.** Check the configured Python path and installation, inspect the client’s MCP diagnostics, and start a new session. A working `configuration` call can still report missing service credentials. For a Docker startup failure, verify `docker info`, image availability, and the client process’s Docker access.
- **Git `STALE_BASE` or `BRANCH_CONFLICT`.** Review the current base or remote ticket branch before continuing. After reviewing and retesting against the new base, start a new run if the target must change.
- **A publication call failed or timed out.** Inspect `run_status` and check GitHub or Confluence for side effects. The agent records acknowledged Git steps and can reuse the known progress. A lost write response may leave an unrecorded remote change. If the state and remote effects disagree, reconcile them before repeating a write. Use `confluence_retry_docs` for eligible unpublished pages once the failure is understood.
- **Manual edit or title collision.** Inspect the reported page and its ownership before deciding how to proceed. Confluence page status, failure codes, and warnings are part of the tool result.
- **Unknown run ID after a restart.** The MCP process keeps run state in memory, including the evidence needed for retries. A reconnect that starts a fresh process loses that state. Local clones and remote changes persist. Record the clone path, branch, PR, and page links before ending the session. After an interruption, inspect existing remote state before creating a replacement run.

## AFRP workers and other LangChain or LangGraph systems

### Embed AFRP from a shared AGENTS.md

`AGENTS.md` is the handoff for the coding agent implementing the integration. To share it with another team, give them access to the AFRP source at a specific revision or a Python package built from that revision. Also share this guide. The team should merge the **Embed AFRP in another multi-agent project** section from [AGENTS.md](../AGENTS.md) into the receiving repository's root `AGENTS.md` and update the two links to point to the shared guide. The receiving project keeps its own graph structure, worker interfaces, and runtime configuration.

Start the coding agent in the receiving repository and give it the scope of the integration. For example:

> Follow the AFRP embedding instructions in AGENTS.md. Add Git workspace preparation and branch reservation to our existing LangGraph supervisor, and add Confluence preflight as an independent node. Use the AFRP checkout I supplied. Keep utility state in our existing graph channels, document the environment settings, and verify with fakes. Leave publication out of this integration.

Install the shared code with `python -m pip install -e /path/to/afrp` from the receiving project's virtual environment, or install the package the team supplied. Set the selected integration's variables in its runtime using [step 2](#2-supply-credentials-and-select-targets). Keep one configured utility instance per repository or Confluence scope in Python, or one configured pair of targets per MCP subprocess. Use the [Python example](#reuse-the-python-utilities-in-another-supervisor) to add methods as graph nodes, or the [stdio example](#connect-another-application-over-stdio-mcp) to call a subprocess from nodes. These runtime settings and registrations are implemented in the receiving application. Coding-agent instructions guide that work.

### Operation map

Select the operations the receiving graph needs. Node names can follow that project's conventions. Python method calls consume graph state and return updates. MCP calls take explicit parameters and return a run summary. With MCP, start with `configuration` and `run_start`, then use `run_status` with the returned `run_id` when you need a status snapshot. The server holds managed fields between calls.

| Python method | MCP tool | Inputs or graph condition |
| --- | --- | --- |
| `GitAgent.prepare` | `git_prepare` | Run ID, base branch, and target SHA. Python also takes `repo_url` in state. MCP uses the configured GitHub repository and requires a full SHA. Continue on `WORKSPACE_READY`. |
| `GitAgent.reserve` | `git_reserve` | Prepared workspace and Jira key. Continue on `BRANCH_RESERVED`, or inspect the existing PR if it returns `PR_OPENED`. |
| `GitAgent.publish` | `git_publish` | Reserved branch, authorized `commit_request`, and the actual gate decision. Check for `PR_OPENED` and save the URL. |
| `GitAgent.cleanup` | `git_cleanup` | Open PR and completed handoff. Removes the local run clone. |
| `GitAgent.discard_workspace` | | Python only. Explicitly discard the run clone. Pass `reset=True` when an approved rebase will prepare a fresh checkout. |
| `ConfluenceAgent.preflight` | `confluence_preflight` | Configured site, credentials, space, and optional parent. Inspect `preflight_ok` and any reported failure. |
| `ConfluenceAgent.publish_design` | `confluence_publish_design` | Jira key, run ID, analysis, and approved plan. Provide a revision reason when applicable. Inspect the design status and URL. |
| `ConfluenceAgent.publish_record` | `confluence_publish_record` | PR URL, patch diff, local test results, and gate decision. Include regression evidence on `PATH_1`. Inspect the record status and URL. |
| `ConfluenceAgent.skip_docs` | `confluence_skip_docs` | Authorized decision to skip. The Python method is synchronous. |
| `ConfluenceAgent.retry_docs` | `confluence_retry_docs` | Authorized retry with eligible unpublished pages and their original evidence. |
| `ConfluenceAgent.mark_closed` | `confluence_mark_closed` | A published design for a run closed without a PR. Pass the actual closure status and optional reason. |

For the full field contracts, see the [Git state schema](../afrp/utility_agents/git_agent/core/state.py), [Confluence state schema](../afrp/utility_agents/confluence_agent/core/state.py), and [MCP tool signatures](../afrp/utility_agents/mcp_server.py). Record a utility-level failure separately from a transport error so the graph can route each correctly.

### Workers supervised by the AFRP Orchestrator

The existing runtime already wires the utilities into the Orchestrator. The worker implementations are the remaining plug-ins. `open_runtime()` creates a Git Agent and a Confluence Agent per product profile and supplies them through `GitPort` and `DocsPort`. For GitHub profiles, the repository and protected branches come from the profile. A profile can also set the Confluence space and parent. The graph calls the Python methods directly. Those methods use the upstream GitHub and Atlassian MCP servers for service calls, with Git also using the host CLI for clone and fetch. The Orchestrator stores the resulting `git_state` and `confluence_state` updates in its LangGraph checkpoints, keyed by the AFRP run ID. [Runtime wiring](../afrp/runtime.py) · [Utility and worker ports](../afrp/orchestrator/ports.py) · [Graph nodes](../afrp/orchestrator/graph/nodes.py)

| Point in the graph | Utility or worker handoff |
| --- | --- |
| Before analysis | Git prepares the checkout at the target SHA. Confluence preflight checks its configured destination. Worker inputs carry the checkout path, target, profile, and available evidence. |
| Analysis and planning | The Analyzer and Proposer return an `AnalysisReport` and `ExecutionPlan`. The Judge evaluates those artifacts. Once a ticket key exists, Git checks whether the ticket branch is available. On Gate 2 approval, the graph publishes the design page. |
| Fixing and review | The Fixer returns `patch_diff`, `commit_request`, and `local_test_results`. The Orchestrator validates the worker result and checks the commit request against the plan and profile. The Reviewer receives the evidence and reports its verdict. |
| Delivery | Gate 3 routes approval through regression verification on `PATH_1` or the authorized fast track on `PATH_2`. The graph calls Git publication, then uses the PR and stored evidence to publish the Confluence record. Git failures can route to human intervention. Documentation failures surface as warnings. |

Implement the worker protocols using any internal model or subgraph that returns the expected artifact. Expose all five ports from a `module:factory`, then set `AFRP_AGENTS` to that reference. The runtime calls the factory with `sandbox` and `profile_for`; the existing worker guide has the factory example and launch command. Use the supplied workspace and sandbox for code and test evidence, and return the artifacts to the supervisor for validation and delivery. The Codex and Claude Code registration does not take part in this path. The default runtime still uses demo workers and a stub Jira port, so replacing the workers alone does not provision live Jira. [Plugging in workers](../afrp/orchestrator/README.md#7-plugging-in-the-real-sub-agents) · [Input and output contracts](../afrp/orchestrator/CONTRACTS.md) · [Graph topology](../afrp/orchestrator/graph/build.py)

### Reuse the Python utilities in another supervisor

For a Python system that owns its workflow state, install AFRP from the same revision and import `GitAgent` and `ConfluenceAgent` with their respective config classes. Give each service instance the intended repository or space. Call the async methods in supervisor nodes and apply the returned state updates. For example, a setup node can run Confluence preflight with this graph:

```python
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from afrp.utility_agents.confluence_agent import ConfluenceAgent, ConfluenceAgentConfig


class SetupState(TypedDict, total=False):
    run_id: str
    confluence_state: dict[str, Any]


docs = ConfluenceAgent(ConfluenceAgentConfig.from_env())


async def preflight(state: SetupState) -> dict[str, Any]:
    return await docs.preflight(state)


builder = StateGraph(SetupState)
builder.add_node("docs_preflight", preflight)
builder.add_edge(START, "docs_preflight")
builder.add_edge("docs_preflight", END)
setup_graph = builder.compile()
# In your async entry point:
# result = await setup_graph.ainvoke({"run_id": "setup-check"})
```

To extend this graph, add the input fields used by each operation and carry both utility state mappings across nodes. Git prepare needs `run_id`, `repo_url`, `base_branch`, and `target_sha`; reserve also needs `jira_key`. Put the approved `commit_request` in graph state before calling publish. For Confluence, pass the design and record inputs described in this guide and carry forward the actual PR URL in `git_state`. Each utility returns a top-level patch such as `{"git_state": ...}`; the nested mapping is the replacement value for that channel. An empty patch means there was no state change. [Git input and state](../afrp/utility_agents/git_agent/core/state.py) · [Confluence input and state](../afrp/utility_agents/confluence_agent/core/state.py)

For runs that pause for approval, compile with a durable checkpointer, reuse the same `thread_id` on resume, and place publishing in a separate node reached only after approval and the required verification. Checkpointing preserves acknowledged graph state. If a write response is lost, reconcile the remote effect before retrying. The utility classes handle Git and Confluence operations while the calling system owns plan validation, approval, test execution, and routing. [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) · [LangGraph interrupts and side effects](https://docs.langchain.com/oss/python/langgraph/interrupts#side-effects-called-before-interrupt-must-be-idempotent)

### Connect another application over stdio MCP

Use this path when the supervisor should talk to a subprocess instead of importing AFRP. Install AFRP in the server environment and start it with the same executable and module arguments as the coding clients. The example below uses the MCP SDK already required by AFRP. It makes local calls only and demonstrates why a workflow must keep one subprocess open across calls.

```python
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check_afrp(python_executable: str) -> dict:
    params = StdioServerParameters(
        command=python_executable,
        args=["-m", "afrp.utility_agents.mcp_server"],
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            started = await session.call_tool("run_start", {"jira_key": "DEMO-42"})
            if started.is_error or started.structured_content is None:
                raise RuntimeError("AFRP could not start a utility run")
            status = await session.call_tool(
                "run_status", {"run_id": started.structured_content["run_id"]}
            )
            if status.is_error or status.structured_content is None:
                raise RuntimeError("AFRP could not retrieve utility run state")
            return status.structured_content
```

For real operations, supply the selected server variables from step 2 in `StdioServerParameters.env`. Keep the session in the supervisor’s runtime, outside serializable graph state. Store the returned run ID in state and pass it across graph nodes. Check both the MCP `is_error` flag and workflow fields such as `git_state.status` and `confluence_state.record.status`.

If your application uses LangChain’s `MCPAdapter`, it can discover the same catalog as LangChain tools. Use its documented pattern for holding one connection across calls. Keep publication tools in the supervisor’s approved execution path. If a worker needs tool access, expose only its required capabilities through the caller or adapter allowlist. The current stdio server binds one configured repository and space per process. All callers on that process share its run lifetime. A LangGraph checkpoint that contains the MCP run ID cannot restore the server’s in-memory data after a restart. For independently deployed workers or runs that must survive worker restarts, use the durable Python-node approach where possible. A shared remote service would require a separate implementation with authentication, per-project authorization, durable run state, and write reconciliation. [LangChain MCP tools](https://docs.langchain.com/oss/python/langchain/mcp) · [LangChain connection lifetimes](https://docs.langchain.com/oss/python/langchain/mcp/connections)
