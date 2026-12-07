"""Allowlisted access to the mcp-atlassian server. Never bind this to an LLM.

Server quirks handled here (verified against mcp-atlassian v0.23.1):
- `confluence_get_page` reports "not found" (and, for title lookups, *any* failure) as a normal JSON
  result `{"error": ...}` rather than a tool error.
- Other failures arrive as tool errors: "Error calling tool '<name>': <detail>".
- Updates need only `page_id` + `title`; the server reads and increments the version itself.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from ...common.mcp_stdio import DockerStdioMcpCaller, McpStartupError, McpToolError, ToolCaller
from ..core.config import ConfluenceAgentConfig
from ..core.errors import ConfluenceToolError, ErrorKind

# Arguments we send per tool; `pytest -m confluence_contract` checks them against the pinned image.
TOOL_ARGUMENTS: dict[str, frozenset[str]] = {
    "confluence_get_space_page_tree": frozenset({"space_key", "limit"}),
    "confluence_get_page": frozenset({"page_id", "title", "space_key", "include_metadata", "convert_to_markdown"}),
    "confluence_create_page": frozenset(
        {"space_key", "title", "content", "content_format", "parent_id", "include_content"}
    ),
    "confluence_update_page": frozenset(
        {"page_id", "title", "content", "content_format", "version_comment", "is_minor_edit", "parent_id", "include_content"}
    ),
    "confluence_add_label": frozenset({"page_id", "name"}),
    "confluence_get_labels": frozenset({"page_id"}),
}

_RULES: tuple[tuple[ErrorKind, re.Pattern[str]], ...] = (
    ("TITLE_EXISTS", re.compile(r"already exists", re.I)),
    # atlassian-python-api turns every content 404 into "There is no content with the given id, or the calling user
    # does not have permission to view the content". It means "not found" and must win over the AUTH rule below.
    ("NOT_FOUND", re.compile(r"no content with the given id", re.I)),
    ("AUTH", re.compile(r"\b(401|403)\b|unauthori[sz]ed|forbidden|authenticat|permission|not permitted|credential", re.I)),
    ("NOT_FOUND", re.compile(r"\b404\b|not found|does not exist|cannot find", re.I)),
    ("CONFLICT", re.compile(r"\b409\b|conflict|version must be incremented|stale", re.I)),
    ("TOO_LARGE", re.compile(r"\b413\b|too large|exceeds the maximum", re.I)),
    (
        "TRANSIENT",
        re.compile(
            r"\b(429|500|502|503|504)\b|rate limit|too many requests|time(d)? ?out|temporar|connection|network|unavailable",
            re.I,
        ),
    ),
)


def classify(detail: str) -> ErrorKind:
    for kind, pattern in _RULES:
        if pattern.search(detail):
            return kind
    return "OTHER"


@dataclass(frozen=True, slots=True)
class PageInfo:
    id: str
    title: str
    url: str = ""
    version: int | None = None
    content: str = ""


class ConfluenceGateway:
    def __init__(self, config: ConfluenceAgentConfig, caller: ToolCaller) -> None:
        self._config = config
        self._caller = caller

    @property
    def space_key(self) -> str:
        return self._config.space_key

    async def check_space(self) -> None:
        await self._call("confluence_get_space_page_tree", {"space_key": self.space_key, "limit": 1})

    async def get_by_id(self, page_id: str) -> PageInfo | None:
        return await self._get({"page_id": page_id})

    async def get_by_title(self, title: str) -> PageInfo | None:
        return await self._get({"title": title, "space_key": self.space_key})

    async def create(self, title: str, body: str, parent_id: str | None) -> PageInfo:
        args: dict[str, Any] = {
            "space_key": self.space_key,
            "title": title,
            "content": body,
            "content_format": "markdown",
            "include_content": False,
        }
        if parent_id:
            args["parent_id"] = parent_id
        return _page(await self._call("confluence_create_page", args), "confluence_create_page")

    async def update(self, page_id: str, title: str, body: str, version_comment: str, parent_id: str | None) -> PageInfo:
        args: dict[str, Any] = {
            "page_id": page_id,
            "title": title,
            "content": body,
            "content_format": "markdown",
            "version_comment": version_comment,
            "is_minor_edit": False,
            "include_content": False,
        }
        if parent_id:
            args["parent_id"] = parent_id
        return _page(await self._call("confluence_update_page", args), "confluence_update_page")

    async def labels(self, page_id: str) -> list[str]:
        result = await self._call("confluence_get_labels", {"page_id": page_id})
        items = result if isinstance(result, list) else (result.get("labels", []) if isinstance(result, dict) else [])
        return [str(item.get("name", "")) if isinstance(item, dict) else str(item) for item in items]

    async def add_label(self, page_id: str, name: str) -> None:
        await self._call("confluence_add_label", {"page_id": page_id, "name": name})

    async def _get(self, selector: dict[str, Any]) -> PageInfo | None:
        try:
            result = await self._call(
                "confluence_get_page", {**selector, "include_metadata": True, "convert_to_markdown": True}
            )
        except ConfluenceToolError as exc:
            if exc.kind == "NOT_FOUND":
                return None
            raise
        return _page(result, "confluence_get_page")

    async def _call(self, tool: str, arguments: dict[str, Any]) -> Any:
        try:
            result = await self._caller.call_tool(tool, arguments)
        except McpStartupError as exc:
            raise ConfluenceToolError("STARTUP", tool, str(exc)) from exc
        except McpToolError as exc:
            raise ConfluenceToolError(classify(exc.detail), tool, exc.detail) from exc
        except ConfluenceToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - any transport failure is classified, never leaked raw
            detail = str(exc) or type(exc).__name__
            raise ConfluenceToolError(classify(detail), tool, detail) from exc
        if isinstance(result, dict) and isinstance(result.get("error"), str):
            raise ConfluenceToolError(classify(result["error"]), tool, result["error"])
        return result


def _page(result: Any, tool: str) -> PageInfo:
    data = result if isinstance(result, dict) else {}
    page = data.get("page") or data.get("metadata") or data
    page_id = str(page.get("id") or "") if isinstance(page, dict) else ""
    if not page_id:
        raise ConfluenceToolError("OTHER", tool, f"unexpected response: {str(result)[:200]}")
    content = page.get("content")
    version = page.get("version")
    return PageInfo(
        id=page_id,
        title=str(page.get("title") or ""),
        url=str(page.get("url") or ""),
        version=version if isinstance(version, int) else None,
        content=str(content.get("value", "")) if isinstance(content, dict) else str(content or ""),
    )


GatewayFactory = Callable[[], AbstractAsyncContextManager[ConfluenceGateway]]


def docker_gateway_factory(config: ConfluenceAgentConfig) -> GatewayFactory:
    @asynccontextmanager
    async def open_gateway() -> AsyncIterator[ConfluenceGateway]:
        caller = DockerStdioMcpCaller(
            config.mcp_image,
            config.server_env(),
            startup_timeout_s=config.startup_timeout_s,
            call_timeout_s=config.timeout_s,
        )
        try:
            await caller.__aenter__()
        except McpStartupError as exc:
            raise ConfluenceToolError("STARTUP", "docker", str(exc)) from exc
        try:
            yield ConfluenceGateway(config, caller)
        finally:
            await caller.__aexit__(None, None, None)

    return open_gateway
