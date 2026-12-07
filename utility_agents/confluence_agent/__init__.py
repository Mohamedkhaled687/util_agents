"""AFRP Confluence Agent: deterministic documentation nodes backed by the mcp-atlassian MCP server."""

from .adapters.gateway import TOOL_ARGUMENTS, ConfluenceGateway, GatewayFactory, PageInfo, classify, docker_gateway_factory
from .adapters.upsert import DocSpec, UpsertResult, upsert
from .core.config import DEFAULT_MCP_IMAGE, ENABLED_TOOLS, MANAGED_LABEL, ConfluenceAgentConfig
from .core.errors import ConfluenceAgentError, ConfluenceToolError, ErrorKind, FailureCode
from .core.inputs import DesignFacts, RecordFacts, build_design_facts, build_record_facts, design_facts_from_snapshot
from .core.narrative import Narrator
from .core.redact import Redactor
from .core.render import design_title, record_title, ticket_title
from .core.state import ConfluenceAgentInput, ConfluenceState, DocState, DocStatus, Revision
from .llm import LlmSettings, make_gemini_narrator, make_narrator
from .nodes import ConfluenceAgent, route_on_docs_status

__all__ = [
    "DEFAULT_MCP_IMAGE",
    "ENABLED_TOOLS",
    "MANAGED_LABEL",
    "TOOL_ARGUMENTS",
    "ConfluenceAgent",
    "ConfluenceAgentConfig",
    "ConfluenceAgentError",
    "ConfluenceAgentInput",
    "ConfluenceGateway",
    "ConfluenceState",
    "ConfluenceToolError",
    "DesignFacts",
    "DocSpec",
    "DocState",
    "DocStatus",
    "ErrorKind",
    "FailureCode",
    "GatewayFactory",
    "LlmSettings",
    "Narrator",
    "PageInfo",
    "RecordFacts",
    "Redactor",
    "Revision",
    "UpsertResult",
    "build_design_facts",
    "build_record_facts",
    "classify",
    "design_facts_from_snapshot",
    "design_title",
    "docker_gateway_factory",
    "make_gemini_narrator",
    "make_narrator",
    "record_title",
    "route_on_docs_status",
    "ticket_title",
    "upsert",
]
