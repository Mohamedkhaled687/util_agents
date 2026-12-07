"""Generic client for an MCP server shipped as a Docker image and spoken to over stdio.

Secrets are forwarded as `-e NAME` (value taken from the child environment), so they never appear in argv.
The server's stderr (its own logging, e.g. "page not found" during a lookup-before-create) is captured instead of
being printed to the terminal: every line is logged at DEBUG, and the last lines are attached to startup errors.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
from collections.abc import Mapping
from contextlib import AsyncExitStack
from typing import IO, Any, Protocol

logger = logging.getLogger(__name__)
_LOG_TAIL_LINES = 20


class ToolCaller(Protocol):
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any: ...


class McpCallerError(Exception):
    """Base class for transport-level failures raised by `DockerStdioMcpCaller`."""


class McpStartupError(McpCallerError):
    """Docker is missing, the image cannot start, or the MCP handshake failed."""


class McpToolError(McpCallerError):
    """A tool call failed; `detail` carries the server's error text."""

    def __init__(self, tool: str, detail: str) -> None:
        super().__init__(f"{tool}: {detail}")
        self.tool = tool
        self.detail = detail


class DockerStdioMcpCaller:
    """Runs `docker run -i --rm <image>` for the lifetime of the async context."""

    def __init__(
        self,
        image: str,
        env: Mapping[str, str],
        *,
        docker: str = "docker",
        startup_timeout_s: float = 120.0,
        call_timeout_s: float | None = 60.0,
    ) -> None:
        self._image = image
        self._env = dict(env)
        self._docker = docker
        self._startup_timeout_s = startup_timeout_s
        self._call_timeout_s = call_timeout_s
        self._stack: AsyncExitStack | None = None
        self._session: Any = None
        self._errlog: IO[str] | None = None

    async def __aenter__(self) -> DockerStdioMcpCaller:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        if shutil.which(self._docker) is None:
            raise McpStartupError(f"'{self._docker}' is not on PATH")
        args = ["run", "-i", "--rm"]
        for name in self._env:
            args += ["-e", name]
        params = StdioServerParameters(command=self._docker, args=[*args, self._image], env=self._env)
        errlog = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        stack = AsyncExitStack()
        try:
            read, write = await stack.enter_async_context(stdio_client(params, errlog=errlog))
            session = await stack.enter_async_context(ClientSession(read, write))
            await asyncio.wait_for(session.initialize(), self._startup_timeout_s)
        except Exception as exc:
            await _close_quietly(stack)
            tail = _drain(errlog, self._image)
            detail = f"cannot start MCP server {self._image}: {exc or type(exc).__name__}"
            raise McpStartupError(detail + (f"\nserver log (last lines):\n{tail}" if tail else "")) from exc
        self._stack, self._session, self._errlog = stack, session, errlog
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        stack, self._stack, self._session = self._stack, None, None
        errlog, self._errlog = self._errlog, None
        if stack is not None:
            await _close_quietly(stack)
        if errlog is not None:
            _drain(errlog, self._image)

    async def list_tools(self) -> list[dict[str, Any]]:
        """Return `[{"name", "input_schema"}]` for contract checks."""
        session = self._require_session()
        tools = (await session.list_tools()).tools
        return [
            {"name": t.name, "input_schema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", {})}
            for t in tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        session = self._require_session()
        try:
            result = await asyncio.wait_for(session.call_tool(name, arguments), self._call_timeout_s)
        except TimeoutError as exc:
            raise McpToolError(name, f"timeout after {self._call_timeout_s}s") from exc
        except McpCallerError:
            raise
        except Exception as exc:
            raise McpToolError(name, str(exc) or type(exc).__name__) from exc
        text = "".join(getattr(part, "text", "") for part in result.content)
        # mcp>=2 renamed `isError` to `is_error`.
        if getattr(result, "is_error", None) or getattr(result, "isError", None):
            raise McpToolError(name, text[:2000])
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def _require_session(self) -> Any:
        if self._session is None:
            raise McpStartupError("MCP session is not open")
        return self._session


def _drain(errlog: IO[str], image: str) -> str:
    """Log the captured server stderr at DEBUG, close it, and return its last lines."""
    try:
        errlog.seek(0)
        lines = [line.rstrip() for line in errlog.read().splitlines() if line.strip()]
    except (OSError, ValueError):
        lines = []
    finally:
        errlog.close()
    for line in lines:
        logger.debug("[%s] %s", image, line)
    return "\n".join(lines[-_LOG_TAIL_LINES:])[-2000:]


async def _close_quietly(stack: AsyncExitStack) -> None:
    try:
        await stack.aclose()
    except Exception:  # noqa: BLE001 - teardown of a dead container must not mask the original error
        pass
