"""AFRP Git Agent: deterministic VCS nodes backed by the official GitHub MCP server."""

from .adapters.github_gateway import GatewayFactory, GitHubGateway, PullRequestRef, stdio_gateway_factory
from .core.config import GitAgentConfig, github_slug
from .core.errors import FailureCode, GitAgentError
from .core.messages import MessageContext, PublishTexts, TextGenerator, compose_texts
from .core.state import CommitRecord, CommitRequest, FileChange, GitAgentInput, GitHook, GitState, GitStatus
from .llm import LlmSettings, make_gemini_text_generator, make_text_generator
from .nodes import GitAgent, is_safe_repo_path, route_on_git_status

__all__ = [
    "CommitRecord",
    "CommitRequest",
    "FailureCode",
    "FileChange",
    "GatewayFactory",
    "GitAgent",
    "GitAgentConfig",
    "GitAgentError",
    "GitAgentInput",
    "GitHook",
    "GitHubGateway",
    "GitState",
    "GitStatus",
    "LlmSettings",
    "MessageContext",
    "PublishTexts",
    "PullRequestRef",
    "TextGenerator",
    "compose_texts",
    "github_slug",
    "is_safe_repo_path",
    "make_gemini_text_generator",
    "make_text_generator",
    "route_on_git_status",
    "stdio_gateway_factory",
]
