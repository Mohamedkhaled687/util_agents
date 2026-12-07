"""Live Gemini call. Opt-in: `pytest -m gemini`. Needs GOOGLE_API_KEY (shell or afrp/.env)."""

from __future__ import annotations

import asyncio

import pytest

from afrp.utility_agents.git_agent import LlmSettings, make_gemini_text_generator
from afrp.utility_agents.git_agent.core.messages import SUBJECT_RE, MessageContext
from afrp.utility_agents.git_agent.llm import PublishDraft

pytestmark = pytest.mark.gemini


def test_live_gemini_draft_is_usable(live_env: None) -> None:
    settings = LlmSettings.from_env()
    if not settings.api_key():
        pytest.skip(f"{settings.api_key_env} is not set")
    generate = make_gemini_text_generator(settings)
    assert generate is not None, "set AFRP_LLM_ENABLED=true"

    ctx = MessageContext(
        jira_key="AFRP-12",
        base_branch="develop",
        root_cause="Seat map rendering crashes when a cabin has zero available seats (division by zero in layout).",
        fix_paths=("src/booking/seat_map.cpp",),
        test_paths=("tests/booking/test_seat_map.cpp",),
        gate_decision="PATH_1",
    )
    draft = PublishDraft.model_validate(asyncio.run(generate(ctx)))

    scope = f"({draft.fix.scope})" if draft.fix.scope else ""
    assert SUBJECT_RE.fullmatch(f"fix{scope}: {draft.fix.subject}"), draft.fix
    assert draft.pr_title.startswith("[AFRP-12]") and len(draft.pr_title) <= 120, draft.pr_title
    assert draft.pr_summary.strip()
