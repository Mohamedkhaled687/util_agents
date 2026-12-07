from __future__ import annotations

import asyncio

from afrp.utility_agents.git_agent.core.messages import SUBJECT_RE, MessageContext, compose_texts

CTX = MessageContext(
    jira_key="AFRP-12",
    base_branch="develop",
    root_cause="add() subtracts instead of adding.",
    fix_paths=("src/calc.cpp",),
    test_paths=("tests/test_calc.cpp",),
    gate_decision="PATH_1",
    jira_url="https://jira.example/browse/AFRP-12",
)


def _gen(payload):
    async def generate(_ctx):
        return payload

    return generate


def test_templates_without_generator() -> None:
    texts = asyncio.run(compose_texts(CTX))
    for message in (texts.fix_commit, texts.test_commit):
        assert SUBJECT_RE.fullmatch(message.splitlines()[0])
        assert message.endswith("Refs: AFRP-12")
    assert texts.fix_commit.startswith("fix: resolve AFRP-12 regression")
    assert "add() subtracts" in texts.fix_commit
    assert texts.pr_title == "[AFRP-12] Fix regression on develop"


def test_valid_generator_output_is_used() -> None:
    texts = asyncio.run(
        compose_texts(
            CTX,
            _gen({
                "fix": {"scope": "calc", "subject": "use addition in add()", "body": "Swap operator."},
                "test": {"scope": "calc", "subject": "cover add() with positives"},
                "pr_title": "Fix add() regression",
                "pr_summary": "Corrects the operator.",
            }),
        )
    )
    assert texts.fix_commit == "fix(calc): use addition in add()\n\nSwap operator.\n\nRefs: AFRP-12"
    assert texts.test_commit == "test(calc): cover add() with positives\n\nRefs: AFRP-12"
    assert texts.pr_title == "Fix add() regression"
    assert texts.pr_body.startswith("## Summary\nCorrects the operator.")


def test_invalid_fields_fall_back_individually() -> None:
    texts = asyncio.run(
        compose_texts(
            CTX,
            _gen({
                "fix": {"scope": "Calc Module", "subject": "x"},
                "test": {"scope": "calc", "subject": "y" * 90},
                "pr_title": "t" * 121,
            }),
        )
    )
    assert texts.fix_commit.startswith("fix: resolve AFRP-12")
    assert texts.test_commit.startswith("test: cover AFRP-12")
    assert texts.pr_title.startswith("[AFRP-12]")


def test_generator_exception_and_garbage_fall_back() -> None:
    async def boom(_ctx):
        raise RuntimeError("llm down")

    assert asyncio.run(compose_texts(CTX, boom)).pr_title.startswith("[AFRP-12]")
    assert asyncio.run(compose_texts(CTX, _gen(["not", "a", "mapping"]))).pr_title.startswith("[AFRP-12]")


def test_pr_body_content() -> None:
    body = asyncio.run(compose_texts(CTX)).pr_body
    assert "[AFRP-12](https://jira.example/browse/AFRP-12)" in body
    assert "Full regression suite passed" in body
    assert "- `src/calc.cpp`" in body and "### Tests" in body

    fast = MessageContext(
        jira_key="AFRP-12", base_branch="feat/add-x", root_cause="", fix_paths=("a",), test_paths=(), gate_decision="PATH_2"
    )
    fast_body = asyncio.run(compose_texts(fast)).pr_body
    assert "fast-tracked" in fast_body and "### Tests" not in fast_body and "`feat/add-x`" in fast_body


def test_secrets_in_root_cause_never_reach_the_model_or_the_pr() -> None:
    import asyncio

    from afrp.utility_agents.git_agent import MessageContext, compose_texts

    secret = "ghp_" + "a" * 36
    seen: list[str] = []

    async def generator(ctx: MessageContext) -> dict[str, str]:
        seen.append(ctx.root_cause)
        return {"pr_summary": f"Leaked {secret} here."}

    ctx = MessageContext(
        jira_key="AFRP-7", base_branch="develop", root_cause=f"token={secret} in log", fix_paths=("a.cpp",), test_paths=()
    )
    texts = asyncio.run(compose_texts(ctx, generator))
    assert secret not in seen[0] and secret not in texts.pr_body and secret not in texts.fix_commit
    assert "[REDACTED]" in texts.pr_body
