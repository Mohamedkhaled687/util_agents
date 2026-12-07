from __future__ import annotations

from typing import Literal

FailureCode = Literal[
    "STALE_BASE",
    "BRANCH_CONFLICT",
    "MCP_ERROR",
    "GIT_ERROR",
    "INVALID_REQUEST",
    "CONFIG_ERROR",
]


class GitAgentError(Exception):
    """Every expected Git Agent failure; `code` is written to `git_state.failure_code`."""

    def __init__(self, code: FailureCode, message: str) -> None:
        super().__init__(message)
        self.code: FailureCode = code
