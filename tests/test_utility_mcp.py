from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from afrp.utility_agents.confluence_agent import ConfluenceAgent, ConfluenceAgentConfig
from afrp.utility_agents.git_agent import GitAgent, GitAgentConfig
from afrp.utility_agents.mcp_server import create_server


def test_git_tool_sequence_keeps_acknowledged_progress_for_retry() -> None:
    git = Mock(spec=GitAgent)
    git.prepare.return_value = {"git_state": {"status": "WORKSPACE_READY"}}
    git.reserve.return_value = {"git_state": {"status": "BRANCH_RESERVED"}}
    git.publish.side_effect = [
        {"git_state": {"status": "FAILED", "failed_hook": "publish", "failed_at": "PUSHED", "failure_code": "MCP_ERROR"}},
        {"git_state": {"status": "PR_OPENED", "pr_url": "https://github.com/demo/project/pull/7"}},
    ]
    server = create_server(GitAgentConfig("demo", "project"), ConfluenceAgentConfig("", ""), git=git)

    async def exercise() -> None:
        run = await server.call_tool("run_start", {"jira_key": "DEMO-42"})
        args = {"run_id": run.structured_content["run_id"]}
        with pytest.raises(ToolError, match="Complete git_prepare"):
            await server.call_tool("git_reserve", args)
        git.reserve.assert_not_awaited()
        await server.call_tool("git_prepare", {**args, "target_sha": "a" * 40, "base_branch": "main"})
        await server.call_tool("git_reserve", args)
        assert git.prepare.call_args.args[0]["repo_url"] == "https://github.com/demo/project.git"

        publish = {
            **args,
            "gate_3_decision": "PATH_1",
            "commit_request": {"fix_files": [{"path": "file.txt", "content": "corrected\n"}]},
        }
        first = await server.call_tool("git_publish", publish)
        assert first.structured_content["git_state"]["failed_at"] == "PUSHED"
        with pytest.raises(ToolError, match="original publish inputs"):
            await server.call_tool("git_publish", {**publish, "gate_3_decision": "PATH_2"})
        second = await server.call_tool("git_publish", publish)
        assert second.structured_content["pr_url"] == "https://github.com/demo/project/pull/7"
        assert git.publish.await_count == 2
        retried_state = git.publish.call_args.args[0]
        assert retried_state["git_state"]["failed_at"] == "PUSHED"
        assert retried_state["commit_request"]["test_files"] == []

    asyncio.run(exercise())


def test_confluence_retry_reuses_evidence_for_external_pr() -> None:
    docs = Mock(spec=ConfluenceAgent)
    docs.publish_record.return_value = {"confluence_state": {"record": {"status": "FAILED"}}}
    docs.retry_docs.return_value = {"confluence_state": {"record": {"status": "PUBLISHED", "page_id": "7"}}}
    server = create_server(GitAgentConfig("", ""), ConfluenceAgentConfig("", ""), docs=docs)

    async def exercise() -> None:
        run = await server.call_tool("run_start", {"jira_key": "DEMO-42"})
        args = {"run_id": run.structured_content["run_id"]}
        await server.call_tool("confluence_retry_docs", args)
        assert not docs.retry_docs.call_args.args[0]["git_state"].get("pr_url")

        pr_url = "https://github.com/demo/project/pull/7"
        record = {
            **args,
            "patch_diff": "diff --git a/file.txt b/file.txt",
            "local_test_results": {"passed": 1},
            "gate_3_decision": "PATH_1",
            "pr_url": pr_url,
        }
        with pytest.raises(ToolError, match="regression test results"):
            await server.call_tool("confluence_publish_record", record)
        await server.call_tool("confluence_publish_record", {**record, "regression_test_results": {"passed": 2}})
        result = await server.call_tool("confluence_retry_docs", args)
        assert result.structured_content["confluence_state"]["record"]["page_id"] == "7"
        assert result.structured_content["git_state"] == {}
        assert result.structured_content["pr_url"] == pr_url
        retried_state = docs.retry_docs.call_args.args[0]
        assert retried_state["git_state"]["pr_url"] == pr_url
        assert retried_state["regression_test_results"] == {"passed": 2}

    asyncio.run(exercise())
