from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from importlib import metadata
from typing import Literal, TypeVar
from urllib.parse import urlsplit

# mcp-atlassian v0.23.1. Pin by digest: the tool contract is checked by `pytest -m confluence_contract`.
DEFAULT_MCP_IMAGE = (
    "ghcr.io/sooperset/mcp-atlassian@sha256:5b7c9b64d4eb3210cab74be8bf3e6aeea9ed14f3042dc59ba5c5287bd4dbe466"
)
ENABLED_TOOLS = (
    "confluence_get_page",
    "confluence_create_page",
    "confluence_update_page",
    "confluence_add_label",
    "confluence_get_labels",
    "confluence_get_space_page_tree",
)
MANAGED_LABEL = "afrp-managed"

_SPACE_KEY_RE = re.compile(r"~?[A-Za-z0-9_]{1,255}")
_PAGE_ID_RE = re.compile(r"[0-9]{1,30}")
_FALSE = {"0", "false", "no", "off"}

CredentialMode = Literal["cloud", "datacenter"]
_N = TypeVar("_N", int, float)


def _afrp_version() -> str:
    try:
        return metadata.version("afrp")
    except metadata.PackageNotFoundError:
        return "0.0.0"


@dataclass(frozen=True, slots=True)
class ConfluenceAgentConfig:
    site_url: str
    space_key: str
    parent_page_id: str | None = None
    enabled: bool = True
    mcp_image: str = DEFAULT_MCP_IMAGE
    timeout_s: float = 60.0
    startup_timeout_s: float = 120.0
    max_body_kb: int = 16
    max_retries: int = 2
    retry_backoff_s: tuple[float, ...] = (1.0, 3.0)
    redact_patterns: tuple[str, ...] = ()
    afrp_version: str = field(default_factory=_afrp_version)
    # Unparseable numeric env values found by from_env(); reported by problems() instead of raising.
    env_errors: tuple[str, ...] = ()

    @property
    def max_body_bytes(self) -> int:
        return self.max_body_kb * 1024

    @property
    def site_host(self) -> str:
        return (urlsplit(self.site_url).hostname or "").lower()

    @staticmethod
    def credential_mode() -> CredentialMode | None:
        env = os.environ
        if env.get("CONFLUENCE_PERSONAL_TOKEN"):
            return "datacenter"
        if env.get("CONFLUENCE_USERNAME") and env.get("CONFLUENCE_API_TOKEN"):
            return "cloud"
        return None

    def problems(self) -> list[str]:
        """Static configuration errors; an empty list means the config is usable."""
        issues: list[str] = list(self.env_errors)
        parts = urlsplit(self.site_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            issues.append("CONFLUENCE_URL must be an http(s) URL, e.g. https://<site>.atlassian.net/wiki")
        if not _SPACE_KEY_RE.fullmatch(self.space_key or ""):
            issues.append("AFRP_CONFLUENCE_SPACE_KEY is missing or invalid")
        if self.parent_page_id and not _PAGE_ID_RE.fullmatch(self.parent_page_id):
            issues.append("AFRP_CONFLUENCE_PARENT_PAGE_ID must be a numeric page id")
        if self.credential_mode() is None:
            issues.append("set CONFLUENCE_USERNAME + CONFLUENCE_API_TOKEN (Cloud) or CONFLUENCE_PERSONAL_TOKEN (Data Center)")
        if self.max_body_kb < 4:
            issues.append("AFRP_CONFLUENCE_MAX_BODY_KB must be at least 4")
        if self.timeout_s <= 0:
            issues.append("AFRP_CONFLUENCE_TIMEOUT_S must be greater than 0")
        for pattern in self.redact_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                issues.append(f"invalid AFRP_CONFLUENCE_REDACT_PATTERNS entry {pattern!r}: {exc}")
        return issues

    def for_profile(self, *, space_key: str, parent_page_id: str | None = None) -> ConfluenceAgentConfig:
        """Per-product copy: each product documents into its own space (and optional parent page), fix C2."""
        return replace(self, space_key=space_key.strip(), parent_page_id=(parent_page_id or "").strip() or None)

    def server_env(self) -> dict[str, str]:
        """Environment for the mcp-atlassian container: Confluence only, our tools only, our space only."""
        env = {
            "CONFLUENCE_URL": self.site_url,
            # Explicit: the server's implicit TOOLSETS default is changing; ENABLED_TOOLS still narrows to our tools.
            "TOOLSETS": "all",
            "ENABLED_TOOLS": ",".join(ENABLED_TOOLS),
            "CONFLUENCE_SPACES_FILTER": self.space_key,
            "READ_ONLY_MODE": "false",
        }
        names = ["CONFLUENCE_SSL_VERIFY"]
        names += ["CONFLUENCE_PERSONAL_TOKEN"] if self.credential_mode() == "datacenter" else ["CONFLUENCE_USERNAME", "CONFLUENCE_API_TOKEN"]
        env.update({name: os.environ[name] for name in names if os.environ.get(name)})
        return env

    @classmethod
    def from_env(cls) -> ConfluenceAgentConfig:
        """Never raises for missing or malformed values: `problems()` reports them so docs degrade instead of crashing."""
        env = os.environ
        patterns = tuple(p for p in env.get("AFRP_CONFLUENCE_REDACT_PATTERNS", "").split(",") if p.strip())
        errors: list[str] = []
        return cls(
            site_url=env.get("CONFLUENCE_URL", "").strip(),
            space_key=env.get("AFRP_CONFLUENCE_SPACE_KEY", "").strip(),
            parent_page_id=env.get("AFRP_CONFLUENCE_PARENT_PAGE_ID", "").strip() or None,
            enabled=env.get("AFRP_CONFLUENCE_ENABLED", "true").strip().lower() not in _FALSE,
            mcp_image=env.get("AFRP_CONFLUENCE_MCP_IMAGE", "").strip() or DEFAULT_MCP_IMAGE,
            timeout_s=_env_number("AFRP_CONFLUENCE_TIMEOUT_S", 60.0, float, errors),
            max_body_kb=_env_number("AFRP_CONFLUENCE_MAX_BODY_KB", 16, int, errors),
            redact_patterns=tuple(p.strip() for p in patterns),
            env_errors=tuple(errors),
        )


def _env_number(name: str, default: _N, parse: type[_N], errors: list[str]) -> _N:
    """Empty or unset -> default; unparseable -> default plus a problem, so a typo surfaces as CONFIG_ERROR."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return parse(raw)
    except ValueError:
        errors.append(f"{name} must be a number, got {raw!r}")
        return default
