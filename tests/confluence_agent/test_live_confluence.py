"""Live end-to-end run against a real Confluence sandbox space. Opt-in: `pytest -m confluence`.

Required env (shell or afrp/.env): CONFLUENCE_URL, AFRP_CONFLUENCE_SPACE_KEY and either
CONFLUENCE_USERNAME + CONFLUENCE_API_TOKEN (Cloud) or CONFLUENCE_PERSONAL_TOKEN (Data Center); Docker on PATH.
Optional: AFRP_CONFLUENCE_PARENT_PAGE_ID; GOOGLE_API_KEY to write the narrative with Gemini.

- test_live_publish_is_idempotent: new AFRP-<timestamp> ticket page + two children per run (Gemini optional).
- test_live_gemini_narrative_is_published: Gemini is required; uses the fixed key AFRP-LIVE-GEMINI, so the first
  run creates the three pages and every later run finds and updates the same pages (no new pages).
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import Mapping
from typing import Any

import pytest
from confluence_fakes import record_state

from afrp.utility_agents.confluence_agent import ConfluenceAgent, ConfluenceAgentConfig, make_gemini_narrator
from afrp.utility_agents.confluence_agent.core.state import DocKind

GEMINI_LIVE_KEY = "AFRP-LIVE-GEMINI"

pytestmark = pytest.mark.confluence


@pytest.fixture
def live_config(live_env: None) -> ConfluenceAgentConfig:
    config = ConfluenceAgentConfig.from_env()
    problems = config.problems()
    if problems or shutil.which("docker") is None:
        pytest.skip(f"live Confluence test needs: {problems or 'docker'}")
    return config


def _run(node, state: dict[str, Any]) -> dict[str, Any]:
    state.update(asyncio.run(node(state)))
    return state["confluence_state"]


def test_live_publish_is_idempotent(live_config: ConfluenceAgentConfig) -> None:
    key = f"AFRP-{int(time.time())}"
    state = record_state(run_id=key.lower(), jira_key=key, jira_url="")
    agent = ConfluenceAgent(live_config, narrator=make_gemini_narrator())

    cs = _run(agent.preflight, state)
    assert cs["preflight_ok"], cs

    design = _run(agent.publish_design, state)["design"]
    assert design["status"] == "PUBLISHED", design

    state["execution_plan"] = {**state["execution_plan"], "summary": "Replanned in the live test."}
    state["revision_reason"] = "live re-approval"
    redesign = _run(agent.publish_design, state)["design"]
    assert redesign["page_id"] == design["page_id"] and redesign["version"] > design["version"], redesign

    fresh = {k: v for k, v in state.items() if k not in ("confluence_state", "confluence_doc_id")}
    adopted = _run(agent.publish_design, fresh)["design"]
    assert adopted["page_id"] == design["page_id"], "state loss must adopt, not duplicate"

    cs = _run(agent.publish_record, state)
    record, ticket = cs["record"], cs["ticket"]
    assert record["status"] == "PUBLISHED", record
    assert ticket["status"] == "PUBLISHED" and ticket["title"] == key, ticket
    fallbacks = [w for doc in (cs["design"], record) for w in doc.get("warnings", []) if "ticket page" in w]
    assert not fallbacks, "both documents must sit under the ticket page"
    print(f"\nticket: {ticket['url']}\ndesign: {redesign['url']}\nrecord: {record['url']}")


def test_live_gemini_narrative_is_published(live_config: ConfluenceAgentConfig) -> None:
    """Real Gemini call for each page's prose, then create-or-update of the fixed AFRP-LIVE-GEMINI pages."""
    gemini = make_gemini_narrator()
    if gemini is None:
        pytest.skip("needs GOOGLE_API_KEY in afrp/.env (and AFRP_LLM_ENABLED not false)")

    calls: list[DocKind] = []
    errors: list[str] = []

    async def narrator(kind: DocKind, context: str) -> Mapping[str, Any]:
        calls.append(kind)
        try:
            return await gemini(kind, context)
        except Exception as exc:  # recorded so the test fails loudly instead of passing on template prose
            errors.append(f"{kind}: {type(exc).__name__}: {exc}")
            raise

    state = record_state(run_id=f"live-gemini-{int(time.time())}", jira_key=GEMINI_LIVE_KEY, jira_url="")
    agent = ConfluenceAgent(live_config, narrator=narrator)

    cs = _run(agent.preflight, state)
    assert cs["preflight_ok"], cs
    cs = _run(agent.publish_design, state)
    cs = _run(agent.publish_record, state)

    assert not errors, f"Gemini request failed: {errors}"
    assert "design" in calls and "record" in calls, f"Gemini was not asked for both pages: {calls}"
    ticket, design, record = cs["ticket"], cs["design"], cs["record"]
    assert ticket["status"] == "PUBLISHED" and ticket["title"] == GEMINI_LIVE_KEY, ticket
    for name, doc in (("design", design), ("record", record)):
        assert doc["status"] == "PUBLISHED", (name, doc)
        assert doc["narrative_source"] in ("llm", "mixed"), f"{name} prose fell back to templates: {doc['warnings']}"
        assert not [w for w in doc["warnings"] if "ticket page" in w], f"{name} is not under the ticket page"

    action = lambda doc: "created" if doc.get("version") == 1 else f"updated (v{doc.get('version')})"  # noqa: E731
    print(f"\nGemini calls: {calls}")
    for name, doc in (("ticket", ticket), ("design", design), ("record", record)):
        source = f", prose: {doc['narrative_source']}" if "narrative_source" in doc else ""
        print(f"{name}: {action(doc)}{source} -> {doc['url']}")
    print(f"design summary by Gemini: {design['narrative']['problem_summary'][:300]}")
