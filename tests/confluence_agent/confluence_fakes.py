"""Test doubles for the Confluence Agent (kept out of conftest.py so test modules can import them by name)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from afrp.utility_agents.common.mcp_stdio import McpToolError
from afrp.utility_agents.confluence_agent import ConfluenceAgentConfig, ConfluenceGateway

SPACE = "AFRP"
SITE = "https://acme.atlassian.net/wiki"
PARENT_ID = "100"
TITLE_EXISTS = "A page with this title already exists: A page already exists with the same TITLE in this space"
# atlassian-python-api's 404 text for get_page_by_id/history; it mentions "permission" but means "not found".
NO_CONTENT = (
    "There is no content with the given id, or the calling user does not have permission to view the content"
)


class FakeConfluence:
    """In-memory stand-in for mcp-atlassian v0.23.1: same tool names, argument shapes, result shapes and error texts."""

    def __init__(self, space_key: str = SPACE, parent_ids: tuple[str, ...] = (PARENT_ID,)) -> None:
        self.space_key = space_key
        self.pages: dict[str, dict[str, Any]] = {
            pid: {"id": pid, "title": f"Parent {pid}", "content": "", "version": 1, "parent_id": None, "labels": set()}
            for pid in parent_ids
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.errors: dict[str, list[str]] = {}
        self.lose_reply: set[str] = set()
        self.blind_title_lookups = 0
        self.version_comments: list[str] = []
        self._seq = 1000

    # ------------------------------------------------------------ test API
    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def fail(self, tool: str, *details: str) -> None:
        self.errors.setdefault(tool, []).extend(details)

    def by_title(self, title: str) -> dict[str, Any] | None:
        return next((p for p in self.pages.values() if p["title"] == title), None)

    def add_page(self, title: str, content: str, labels: tuple[str, ...] = ()) -> str:
        self._seq += 1
        pid = str(self._seq)
        self.pages[pid] = {"id": pid, "title": title, "content": content, "version": 1, "parent_id": None, "labels": set(labels)}
        return pid

    def human_edit(self, page_id: str, content: str = "edited by a human") -> None:
        page = self.pages[page_id]
        page["content"], page["version"] = content, page["version"] + 1

    # ------------------------------------------------------------ MCP surface
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, dict(arguments)))
        short = name.removeprefix("confluence_")
        queue = self.errors.get(name)
        if queue:
            raise McpToolError(name, f"Error calling tool '{short}': {queue.pop(0)}")
        result = getattr(self, f"_{short}")(arguments)
        if name in self.lose_reply:
            self.lose_reply.discard(name)
            raise McpToolError(name, "timeout after 60.0s")
        return result

    def _url(self, page_id: str) -> str:
        return f"{SITE}/spaces/{self.space_key}/pages/{page_id}"

    def _simple(self, page: dict[str, Any], *, content: bool) -> dict[str, Any]:
        data = {
            "id": page["id"],
            "title": page["title"],
            "type": "page",
            "url": self._url(page["id"]),
            "version": page["version"],
            "attachments": [],
        }
        if content and page["content"]:
            data["content"] = {"value": page["content"], "format": "markdown"}
        return data

    def _get_space_page_tree(self, a: dict[str, Any]) -> dict[str, Any]:
        if a["space_key"] != self.space_key:
            raise McpToolError("confluence_get_space_page_tree", "Error calling tool 'get_space_page_tree': 404 Client Error: Not Found")
        return {"space_key": self.space_key, "total_pages": len(self.pages), "pages": []}

    def _get_page(self, a: dict[str, Any]) -> dict[str, Any]:
        if a.get("page_id"):
            page = self.pages.get(a["page_id"])
            if page is None:
                return {"error": f"Failed to retrieve page by ID '{a['page_id']}': {NO_CONTENT}"}
        else:
            if self.blind_title_lookups:
                self.blind_title_lookups -= 1
                page = None
            else:
                page = self.by_title(a["title"])
            if page is None:
                return {"error": f"Page with title '{a['title']}' not found in space '{a['space_key']}'."}
        return {"metadata": self._simple(page, content=True)}

    def _create_page(self, a: dict[str, Any]) -> dict[str, Any]:
        if self.by_title(a["title"]):
            raise McpToolError("confluence_create_page", f"Error calling tool 'create_page': {TITLE_EXISTS}")
        parent = a.get("parent_id")
        if parent and parent not in self.pages:
            raise McpToolError("confluence_create_page", "Error calling tool 'create_page': 404 Client Error: Not Found")
        pid = self.add_page(a["title"], a.get("content", ""))
        self.pages[pid]["parent_id"] = parent
        return {"message": "Page created successfully", "page": self._simple(self.pages[pid], content=False)}

    def _update_page(self, a: dict[str, Any]) -> dict[str, Any]:
        page = self.pages.get(a["page_id"])
        if page is None:
            raise McpToolError(
                "confluence_update_page",
                f"Error calling tool 'update_page': Failed to update page {a['page_id']}: {NO_CONTENT}",
            )
        if a.get("parent_id") and a["parent_id"] not in self.pages:
            raise McpToolError("confluence_update_page", "Error calling tool 'update_page': 404 Client Error: Not Found")
        page.update(title=a["title"], content=a.get("content", ""), version=page["version"] + 1)
        if a.get("parent_id"):
            page["parent_id"] = a["parent_id"]
        self.version_comments.append(a.get("version_comment", ""))
        return {"message": "Page updated successfully", "page": self._simple(page, content=False)}

    def _add_label(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        self.pages[a["page_id"]]["labels"].add(a["name"])
        return [{"id": "1", "name": n, "prefix": "global"} for n in sorted(self.pages[a["page_id"]]["labels"])]

    def _get_labels(self, a: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"id": "1", "name": n, "prefix": "global"} for n in sorted(self.pages[a["page_id"]]["labels"])]


class Sessions:
    """Counts how many MCP sessions (containers) a node opened."""

    def __init__(self, config: ConfluenceAgentConfig, fake: FakeConfluence) -> None:
        self.config, self.fake, self.opened = config, fake, 0

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[ConfluenceGateway]:
        self.opened += 1
        yield ConfluenceGateway(self.config, self.fake)


DIFF = """\
diff --git a/src/calc.cpp b/src/calc.cpp
index 1111111..2222222 100644
--- a/src/calc.cpp
+++ b/src/calc.cpp
@@ -1,3 +1,3 @@
 int add(int a, int b) {
-    return a - b;
+    return a + b;
 }
diff --git a/tests/test_add.cpp b/tests/test_add.cpp
new file mode 100644
--- /dev/null
+++ b/tests/test_add.cpp
@@ -0,0 +1,2 @@
+// add test
+TEST(Calc, Add) { EXPECT_EQ(add(2, 3), 5); }
"""


def design_state(**extra: Any) -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "jira_key": "AFRP-12",
        "jira_url": "https://acme.atlassian.net/browse/AFRP-12",
        "base_branch": "develop",
        "target_sha": "a" * 40,
        "analysis_report": {
            "observed_behavior": "add(2, 3) returns -1.",
            "expected_behavior": "add(2, 3) returns 5.",
            "root_cause": "add() subtracts its operands instead of adding them.",
            "reproduction_logs": "running test_add\nFAILED: expected 5, got -1",
            "affected_code_surfaces": ["src/calc.cpp::add"],
            "violated_requirements": ["REQ-7: arithmetic helpers return exact sums"],
            "failing_tests": ["CalcTest.Add"],
            "ci_job_url": "https://ci.acme.dev/job/42",
        },
        "execution_plan": {
            "summary": "Swap the operator in add() and cover positive operands.",
            "write_list": [{"path": "src/calc.cpp", "functions": ["add"]}],
            "read_list": ["src/calc.h"],
            "new_tests": [{"name": "CalcTest.AddPositive", "assertion": "add(2, 3) == 5"}],
            "impacted_tests": [],
            "steps": ["Replace '-' with '+' in add()", "Add CalcTest.AddPositive"],
            "risks": ["None beyond add() callers"],
        },
        "judge_scores": {"C1": 0.91, "C2": 0.86},
        "judge_threshold": 0.8,
        "gate_history": [{"gate": "Gate 1", "decision": "approve"}, {"gate": "Gate 2", "decision": "approve"}],
        **extra,
    }


def record_state(**extra: Any) -> dict[str, Any]:
    state = design_state()
    state.update(
        git_state={
            "status": "PR_OPENED",
            "branch_name": "bugfix/AFRP-12",
            "pr_url": "https://github.com/acme/calc/pull/7",
            "pr_number": 7,
            "base_head_sha": "b" * 40,
            "commits": [{"kind": "fix", "sha": "c" * 40}, {"kind": "test", "sha": "d" * 40}],
        },
        patch_diff=DIFF,
        local_test_results={"passed": 2, "failed": 0, "iterations": 1},
        regression_test_results={"passed": 120, "failed": 0, "skipped": 3, "duration_s": 512.4},
        reviewer_result={"mode": "STRICT", "verdict": "PASS", "c3": 0.93, "findings": []},
        gate_3_decision="PATH_1",
        run_metrics={"total_wall_s": 1830, "iterations": {"fixer": 1, "reviewer": 1}},
        config_snapshot={"image_digest": "sha256:feed", "models": {"analyzer": "gemini-2.5-pro"}},
    )
    state.update(extra)
    if "git_state" not in extra:  # keep the placeholder branch consistent with the (possibly overridden) key
        state["git_state"]["branch_name"] = f"bugfix/{state['jira_key']}"
    return state
