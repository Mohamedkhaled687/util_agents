from __future__ import annotations

import pytest

from afrp.utility_agents.confluence_agent import Redactor

R = Redactor()


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("token ghp_" + "a" * 36, "ghp_" + "a" * 36),
        ("pat github_pat_" + "B" * 40, "github_pat_" + "B" * 40),
        ("atlassian ATATT3xFfGF0" + "c" * 30, "ATATT3xFfGF0" + "c" * 30),
        ("aws AKIAABCDEFGHIJKLMNOP here", "AKIAABCDEFGHIJKLMNOP"),
        ("gemini AIza" + "d" * 35, "AIza" + "d" * 35),
        ("slack xoxb-1234-5678-abcdef", "xoxb-1234-5678-abcdef"),
        ("Authorization: Bearer abc.def.ghi-123", "abc.def.ghi-123"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("clone https://bot:s3cr3t@github.com/acme/x.git", "bot:s3cr3t"),
        ("password=hunter2 next", "hunter2"),
        ('api_key: "k-123"', "k-123"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlLXZhbHVl", "eyJhbGciOiJIUzI1NiJ9"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----", "MIIE"),
    ],
)
def test_builtin_secrets_are_masked(text: str, secret: str) -> None:
    out = R(text)
    assert secret not in out and "[REDACTED]" in out


@pytest.mark.parametrize(
    "text",
    [
        "commit 0123456789abcdef0123456789abcdef01234567",
        "ticket AFRP-1234 and run run-42",
        "llm_tokens: 1500 and tokens: 20",
        "Basic arithmetic works",
        "https://github.com/acme/calc/pull/7",
    ],
)
def test_ordinary_text_is_untouched(text: str) -> None:
    assert R(text) == text


def test_custom_patterns_and_deep_redaction() -> None:
    redact = Redactor([r"build-host-\d+\.internal"])
    data = {"log": ["ok", "connect build-host-7.internal"], "n": 3, "nested": {"pwd": "pwd=abc"}}
    assert redact.deep(data) == {"log": ["ok", "connect [REDACTED]"], "n": 3, "nested": {"pwd": "pwd=[REDACTED]"}}
