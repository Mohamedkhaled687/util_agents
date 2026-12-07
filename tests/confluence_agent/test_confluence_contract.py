"""Contract check against the pinned mcp-atlassian image. Opt-in: `pytest -m confluence_contract` (Docker only).

Starts the real container with dummy credentials (tool listing needs no Atlassian access) and verifies that
ENABLED_TOOLS exposes exactly our tools and that every argument we send exists with the expected required set.
"""

from __future__ import annotations

import asyncio
import shutil

import pytest

from afrp.utility_agents.common.mcp_stdio import DockerStdioMcpCaller
from afrp.utility_agents.confluence_agent import ENABLED_TOOLS, TOOL_ARGUMENTS, ConfluenceAgentConfig

pytestmark = pytest.mark.confluence_contract


def test_pinned_image_matches_tool_contract(config: ConfluenceAgentConfig) -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker is not on PATH")

    async def list_tools() -> list[dict]:
        async with DockerStdioMcpCaller(config.mcp_image, config.server_env(), startup_timeout_s=300) as caller:
            return await caller.list_tools()

    tools = {t["name"]: t["input_schema"] for t in asyncio.run(list_tools())}
    assert set(tools) == set(ENABLED_TOOLS), "ENABLED_TOOLS filtering changed"
    for name, sent in TOOL_ARGUMENTS.items():
        properties = set(tools[name].get("properties", {}))
        required = set(tools[name].get("required", []))
        assert sent <= properties, f"{name}: server no longer accepts {sorted(sent - properties)}"
        assert required <= sent, f"{name}: server now requires {sorted(required - sent)}"
