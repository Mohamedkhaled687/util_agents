from __future__ import annotations

import asyncio
import logging
import sys

import pytest
from confluence_fakes import NO_CONTENT, FakeConfluence

from afrp.utility_agents.common.mcp_stdio import DockerStdioMcpCaller, McpStartupError
from afrp.utility_agents.confluence_agent import (
    ENABLED_TOOLS,
    TOOL_ARGUMENTS,
    ConfluenceAgentConfig,
    ConfluenceGateway,
    ConfluenceToolError,
    classify,
)


@pytest.mark.parametrize(
    ("detail", "kind"),
    [
        ("A page with this title already exists: A page already exists with the same TITLE", "TITLE_EXISTS"),
        ("401 Client Error: Unauthorized for url", "AUTH"),
        ("403 Client Error: Forbidden", "AUTH"),
        ("You do not have permission to edit this page", "AUTH"),
        ("Failed to update page 9: There is no content with the given id", "NOT_FOUND"),
        (f"Failed to retrieve page by ID '9': {NO_CONTENT}", "NOT_FOUND"),
        (f"Error calling tool 'update_page': Failed to update page 9: {NO_CONTENT}", "NOT_FOUND"),
        ("400 Client Error: Invalid payload: body is malformed", "OTHER"),
        ("413 Payload Too Large", "TOO_LARGE"),
        ("Page with title 'x' not found in space 'AFRP'.", "NOT_FOUND"),
        ("404 Client Error: Not Found", "NOT_FOUND"),
        ("409 Client Error: Conflict", "CONFLICT"),
        ("Version must be incremented on update", "CONFLICT"),
        ("413 Request Entity Too Large", "TOO_LARGE"),
        ("429 Too Many Requests", "TRANSIENT"),
        ("503 Service Unavailable", "TRANSIENT"),
        ("timeout after 60.0s", "TRANSIENT"),
        ("HTTPSConnectionPool: Max retries exceeded (Connection refused)", "TRANSIENT"),
        ("something odd happened", "OTHER"),
        ("page 4041234 failed", "OTHER"),
    ],
)
def test_classify(detail: str, kind: str) -> None:
    assert classify(detail) == kind


def test_get_by_title_returns_page_with_body(gateway: ConfluenceGateway, fake: FakeConfluence) -> None:
    pid = fake.add_page("[AFRP-12] Investigation and Design (AFRP)", "body")
    page = asyncio.run(gateway.get_by_title("[AFRP-12] Investigation and Design (AFRP)"))
    assert page is not None and (page.id, page.version, page.content) == (pid, 1, "body")
    assert page.url.endswith(f"/pages/{pid}")
    assert fake.calls[-1] == (
        "confluence_get_page",
        {"title": "[AFRP-12] Investigation and Design (AFRP)", "space_key": "AFRP", "include_metadata": True, "convert_to_markdown": True},
    )


def test_missing_pages_return_none(gateway: ConfluenceGateway) -> None:
    assert asyncio.run(gateway.get_by_title("nope")) is None
    assert asyncio.run(gateway.get_by_id("424242")) is None


def test_json_error_payload_is_classified(gateway: ConfluenceGateway, fake: FakeConfluence) -> None:
    async def unauthorized(name, arguments):
        return {"error": "Failed to retrieve page by ID '1': 401 Client Error: Unauthorized"}

    fake.call_tool = unauthorized  # type: ignore[method-assign]
    with pytest.raises(ConfluenceToolError) as err:
        asyncio.run(gateway.get_by_id("1"))
    assert err.value.kind == "AUTH"


def test_create_and_update_send_markdown_without_echoing_content(gateway: ConfluenceGateway, fake: FakeConfluence) -> None:
    created = asyncio.run(gateway.create("T", "# body", "100"))
    assert fake.calls[-1] == (
        "confluence_create_page",
        {"space_key": "AFRP", "title": "T", "content": "# body", "content_format": "markdown", "include_content": False, "parent_id": "100"},
    )
    updated = asyncio.run(gateway.update(created.id, "T", "new", "AFRP rev 2: x", None))
    assert fake.calls[-1] == (
        "confluence_update_page",
        {
            "page_id": created.id, "title": "T", "content": "new", "content_format": "markdown",
            "version_comment": "AFRP rev 2: x", "is_minor_edit": False, "include_content": False,
        },
    )
    assert (created.version, updated.version) == (1, 2)


def test_tool_errors_are_classified(gateway: ConfluenceGateway) -> None:
    asyncio.run(gateway.create("T", "x", None))
    with pytest.raises(ConfluenceToolError) as err:
        asyncio.run(gateway.create("T", "x", None))
    assert (err.value.kind, err.value.tool) == ("TITLE_EXISTS", "confluence_create_page")


def test_startup_and_unknown_failures(config: ConfluenceAgentConfig) -> None:
    class Broken:
        async def call_tool(self, name, arguments):
            raise McpStartupError("docker exited")

    with pytest.raises(ConfluenceToolError) as err:
        asyncio.run(ConfluenceGateway(config, Broken()).check_space())
    assert err.value.kind == "STARTUP"

    class Garbage:
        async def call_tool(self, name, arguments):
            return {"message": "Page created successfully", "page": {}}

    with pytest.raises(ConfluenceToolError) as err:
        asyncio.run(ConfluenceGateway(config, Garbage()).create("T", "x", None))
    assert err.value.kind == "OTHER"


def test_labels_round_trip(gateway: ConfluenceGateway) -> None:
    page = asyncio.run(gateway.create("T", "x", None))
    asyncio.run(gateway.add_label(page.id, "afrp-managed"))
    assert asyncio.run(gateway.labels(page.id)) == ["afrp-managed"]


def test_every_call_stays_within_the_contract(gateway: ConfluenceGateway, fake: FakeConfluence) -> None:
    async def exercise() -> None:
        await gateway.check_space()
        page = await gateway.create("T", "x", "100")
        await gateway.get_by_title("T")
        await gateway.get_by_id(page.id)
        await gateway.update(page.id, "T", "y", "c", "100")
        await gateway.add_label(page.id, "afrp-managed")
        await gateway.labels(page.id)

    asyncio.run(exercise())
    assert {name for name, _ in fake.calls} == set(TOOL_ARGUMENTS) == set(ENABLED_TOOLS)
    for name, arguments in fake.calls:
        assert set(arguments) <= TOOL_ARGUMENTS[name], name


def test_server_env_is_least_privilege(config: ConfluenceAgentConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIRA_API_TOKEN", "must-not-leak")
    env = config.server_env()
    assert env["ENABLED_TOOLS"] == ",".join(ENABLED_TOOLS) and env["TOOLSETS"] == "all"
    assert env["CONFLUENCE_SPACES_FILTER"] == "AFRP"
    assert env["CONFLUENCE_USERNAME"] == "bot@acme.dev" and env["CONFLUENCE_API_TOKEN"] == "dummy-token"
    assert not any(key.startswith("JIRA") for key in env)

    monkeypatch.setenv("CONFLUENCE_PERSONAL_TOKEN", "pat")
    dc = config.server_env()
    assert dc["CONFLUENCE_PERSONAL_TOKEN"] == "pat" and "CONFLUENCE_API_TOKEN" not in dc


def test_config_problems_and_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ConfluenceAgentConfig.from_env().problems()  # URL and space missing
    monkeypatch.setenv("CONFLUENCE_URL", "https://acme.atlassian.net/wiki")
    monkeypatch.setenv("AFRP_CONFLUENCE_SPACE_KEY", "AFRP")
    monkeypatch.setenv("AFRP_CONFLUENCE_PARENT_PAGE_ID", "123")
    monkeypatch.setenv("AFRP_CONFLUENCE_MAX_BODY_KB", "32")
    cfg = ConfluenceAgentConfig.from_env()
    assert cfg.problems() == []
    assert (cfg.space_key, cfg.parent_page_id, cfg.max_body_bytes, cfg.enabled) == ("AFRP", "123", 32 * 1024, True)
    assert cfg.mcp_image.startswith("ghcr.io/sooperset/mcp-atlassian@sha256:")

    monkeypatch.delenv("CONFLUENCE_API_TOKEN")
    monkeypatch.setenv("AFRP_CONFLUENCE_PARENT_PAGE_ID", "not-a-number")
    monkeypatch.setenv("AFRP_CONFLUENCE_REDACT_PATTERNS", "([")
    problems = " ".join(ConfluenceAgentConfig.from_env().problems())
    assert "CONFLUENCE_API_TOKEN" in problems and "PARENT_PAGE_ID" in problems and "REDACT_PATTERNS" in problems


def test_from_env_never_raises_on_empty_or_bad_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONFLUENCE_URL", "https://acme.atlassian.net/wiki")
    monkeypatch.setenv("AFRP_CONFLUENCE_SPACE_KEY", "AFRP")
    monkeypatch.setenv("AFRP_CONFLUENCE_TIMEOUT_S", "")
    monkeypatch.setenv("AFRP_CONFLUENCE_MAX_BODY_KB", " ")
    cfg = ConfluenceAgentConfig.from_env()
    assert (cfg.timeout_s, cfg.max_body_kb, cfg.problems()) == (60.0, 16, [])

    monkeypatch.setenv("AFRP_CONFLUENCE_TIMEOUT_S", "sixty")
    monkeypatch.setenv("AFRP_CONFLUENCE_MAX_BODY_KB", "16kb")
    problems = " ".join(ConfluenceAgentConfig.from_env().problems())
    assert "AFRP_CONFLUENCE_TIMEOUT_S must be a number" in problems and "AFRP_CONFLUENCE_MAX_BODY_KB" in problems

    monkeypatch.setenv("AFRP_CONFLUENCE_TIMEOUT_S", "0")
    monkeypatch.delenv("AFRP_CONFLUENCE_MAX_BODY_KB")
    assert ConfluenceAgentConfig.from_env().problems() == ["AFRP_CONFLUENCE_TIMEOUT_S must be greater than 0"]


def test_server_stderr_is_captured_not_printed(capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> None:
    """The server's own log lines must not flood the terminal; startup errors carry their tail instead.

    The Python interpreter stands in for the docker binary: `python run -i --rm image` fails at once with a message
    on stderr, which exercises the capture path without Docker.
    """
    caller = DockerStdioMcpCaller("image", {}, docker=sys.executable, startup_timeout_s=30)
    with caplog.at_level(logging.DEBUG, logger="afrp.utility_agents.common.mcp_stdio"):
        with pytest.raises(McpStartupError) as err:
            asyncio.run(caller.__aenter__())
    assert "server log (last lines)" in str(err.value) and "run" in str(err.value)
    assert any("[image]" in record.getMessage() for record in caplog.records)
    assert "can't open file" not in capfd.readouterr().err


def test_docker_caller_reports_missing_docker() -> None:
    caller = DockerStdioMcpCaller("image", {"A": "1"}, docker="definitely-not-docker-xyz")
    with pytest.raises(McpStartupError):
        asyncio.run(caller.__aenter__())
