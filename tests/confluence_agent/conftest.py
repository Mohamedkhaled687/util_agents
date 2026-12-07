from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from confluence_fakes import PARENT_ID, SITE, SPACE, FakeConfluence, Sessions

from afrp.utility_agents.confluence_agent import ConfluenceAgent, ConfluenceAgentConfig, ConfluenceGateway

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
_ISOLATED_PREFIXES = ("CONFLUENCE_", "AFRP_CONFLUENCE_", "AFRP_LLM_")


@pytest.fixture(autouse=True)
def isolated_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline tests never see real Atlassian/LLM settings; they get dummy Cloud credentials instead."""
    if request.node.get_closest_marker("confluence"):
        return
    for key in list(os.environ):
        if key.startswith(_ISOLATED_PREFIXES) or key == "GOOGLE_API_KEY":
            monkeypatch.delenv(key)
    monkeypatch.setenv("CONFLUENCE_USERNAME", "bot@acme.dev")
    monkeypatch.setenv("CONFLUENCE_API_TOKEN", "dummy-token")


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Expose afrp/.env to live tests only; real environment variables win."""
    dotenv = pytest.importorskip("dotenv")
    for key, value in dotenv.dotenv_values(ENV_FILE).items():
        if value and not os.environ.get(key):
            monkeypatch.setenv(key, value)


@pytest.fixture
def config() -> ConfluenceAgentConfig:
    return ConfluenceAgentConfig(
        site_url=SITE, space_key=SPACE, parent_page_id=PARENT_ID, retry_backoff_s=(0.0,), afrp_version="9.9.9"
    )


@pytest.fixture
def fake() -> FakeConfluence:
    return FakeConfluence()


@pytest.fixture
def gateway(config: ConfluenceAgentConfig, fake: FakeConfluence) -> ConfluenceGateway:
    return ConfluenceGateway(config, fake)


@pytest.fixture
def sessions(config: ConfluenceAgentConfig, fake: FakeConfluence) -> Sessions:
    return Sessions(config, fake)


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
def make_agent(config: ConfluenceAgentConfig, sessions: Sessions):
    def build(cfg: ConfluenceAgentConfig | None = None, narrator=None) -> ConfluenceAgent:
        return ConfluenceAgent(
            cfg or config,
            gateway_factory=sessions,
            narrator=narrator,
            clock=lambda: datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
            sleep=_no_sleep,
        )

    return build


@pytest.fixture
def agent(make_agent) -> ConfluenceAgent:
    return make_agent()
