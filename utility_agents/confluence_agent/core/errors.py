from __future__ import annotations

from typing import Literal

FailureCode = Literal["CONFIG_ERROR", "AUTH_ERROR", "MISSING_INPUT", "DOC_CONFLICT", "MCP_ERROR"]
ErrorKind = Literal["AUTH", "NOT_FOUND", "TITLE_EXISTS", "CONFLICT", "TRANSIENT", "TOO_LARGE", "STARTUP", "OTHER"]


class ConfluenceAgentError(Exception):
    """Every expected Confluence Agent failure; `code` is written to the doc state."""

    def __init__(self, code: FailureCode, message: str) -> None:
        super().__init__(message)
        self.code: FailureCode = code


class ConfluenceToolError(Exception):
    """A classified MCP failure raised by the gateway and handled by the upsert algorithm."""

    def __init__(self, kind: ErrorKind, tool: str, detail: str) -> None:
        super().__init__(f"{tool}: {detail}")
        self.kind: ErrorKind = kind
        self.tool = tool
        self.detail = detail


def failure_code_for(kind: ErrorKind) -> FailureCode:
    """Map a classified MCP failure onto the code surfaced to the Orchestrator."""
    if kind == "AUTH":
        return "AUTH_ERROR"
    if kind in ("STARTUP", "NOT_FOUND"):
        return "CONFIG_ERROR"
    return "MCP_ERROR"
