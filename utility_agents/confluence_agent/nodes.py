"""LangGraph nodes for the Confluence Agent.

Page tree per Jira ticket, under the configured parent (or the space root):
    <KEY>                                       ticket page (created on the first publish)
    ├── [<KEY>] Investigation and Design (AFRP)      publish_design
    └── [<KEY>] Final Implementation Record (AFRP)   publish_record
If the ticket page cannot be created, or disappears, the documents go under the configured parent and the ticket
page is retried (and the documents moved back under it) on the next publish.

Documentation never blocks the fix: every node returns `{"confluence_state": ...}` (plus `confluence_doc_id`
once the design page exists) or `{}` when nothing changed, and `route_on_docs_status` always continues.
Nodes are idempotent, so the Orchestrator can re-run them for "Retry docs" or after a checkpoint resume.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast

from .adapters.gateway import ConfluenceGateway, GatewayFactory, docker_gateway_factory
from .adapters.upsert import DocSpec, upsert
from .core.config import ConfluenceAgentConfig
from .core.errors import ConfluenceAgentError, ConfluenceToolError, failure_code_for
from .core.inputs import DesignFacts, RecordFacts, build_design_facts, build_record_facts, design_facts_from_snapshot
from .core.narrative import Narrator, allowed_hosts, compose
from .core.redact import Redactor
from .core.render import (
    LEVELS,
    Limits,
    PageMeta,
    design_title,
    fit,
    record_title,
    render_design,
    render_record,
    render_ticket,
    template_design_narrative,
    template_record_narrative,
    ticket_title,
)
from .core.render.common import DESIGN_DOC, RECORD_DOC
from .core.state import DocKind, DocState, NarrativeSource, Revision
from .llm.prompts import render_design_context, render_record_context

logger = logging.getLogger(__name__)

StateUpdate = dict[str, Any]
_DISABLING = ("CONFIG_ERROR", "AUTH_ERROR")


@dataclass(slots=True)
class _Draft:
    narrative: dict[str, str]
    narrative_sha: str
    source: NarrativeSource
    warnings: list[str]


@dataclass(slots=True)
class _Prepared:
    spec: DocSpec
    body: str
    content_sha: str
    draft: _Draft
    revisions: list[Revision]
    hard_truncated: bool
    facts: dict[str, Any] | None = None


class ConfluenceAgent:
    def __init__(
        self,
        config: ConfluenceAgentConfig,
        *,
        gateway_factory: GatewayFactory | None = None,
        narrator: Narrator | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._open_gateway = gateway_factory or docker_gateway_factory(config)
        self._narrate = narrator
        self._now = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep

    # ---------------------------------------------------------------- nodes

    async def preflight(self, state: Mapping[str, Any]) -> StateUpdate:
        """Run start: validate config, credentials, space and parent page so problems surface early."""
        cs = _cs(state)
        if cs.get("skipped_by_user") or cs.get("preflight_ok"):
            return {}
        if not self._config.enabled:
            return _update({**cs, "docs_enabled": False, "preflight_ok": False, "last_error": "disabled by configuration"})
        try:
            async with self._session() as gw:
                await self._verify(gw)
        except ConfluenceAgentError as exc:
            logger.error("confluence preflight failed [%s]: %s", exc.code, exc)
            disabled = exc.code in _DISABLING
            return _update(
                {**cs, "docs_enabled": not disabled, "preflight_ok": False, "failure_code": exc.code, "last_error": str(exc)}
            )
        logger.info("confluence preflight ok (space %s)", self._config.space_key)
        return _update({**_clear(cs), **self._ready_fields()})

    async def publish_design(self, state: Mapping[str, Any]) -> StateUpdate:
        """After every Gate 2 approval: create or update the Investigation and Design page."""
        cs = _cs(state)
        doc: dict[str, Any] = dict(cs.get("design") or {})
        if (skipped := self._skipped(cs, "design")) is not None:
            return skipped
        try:
            facts = cast(DesignFacts, build_design_facts(state, self._redactor()))
            draft = await self._design_draft(facts, doc, use_llm=True)
            if _is_current(cs, doc, lambda parent: self._prepare_design(facts, draft, doc, state, parent, reason=None)):
                return {}
            async with self._session() as gw:
                await self._ensure_ready(gw, cs)
                parent = await self._ensure_ticket(gw, cs, facts.jira_key, facts.jira_url)
                prepared = self._prepare_design(facts, draft, doc, state, parent, reason=None)
                if prepared is not None:
                    doc = await self._publish(gw, prepared, doc, cs)
        except ConfluenceAgentError as exc:
            return self._doc_failed(cs, "design", doc, exc)
        logger.info("design doc published: %s (v%s)", doc.get("url"), doc.get("version"))
        return self._doc_ok(cs, "design", doc)

    async def publish_record(self, state: Mapping[str, Any]) -> StateUpdate:
        """After the PR exists (Gate 3 Path 1 pass or Path 2): create or update the Final Implementation Record."""
        cs = _cs(state)
        doc: dict[str, Any] = dict(cs.get("record") or {})
        if (skipped := self._skipped(cs, "record")) is not None:
            return skipped
        try:
            facts = build_record_facts(state, self._redactor())
            draft = await self._compose_draft(
                "record", render_record_context(facts), template_record_narrative(facts), doc, use_llm=True, hosts=_hosts(facts, self._config)
            )
            design = cs.get("design") or {}
            design_url = design.get("url") or None
            if design.get("status") == "PUBLISHED" and _is_current(
                cs, doc, lambda parent: self._prepare_record(facts, draft, doc, state, design_url, parent)
            ):
                return {}
            async with self._session() as gw:
                await self._ensure_ready(gw, cs)
                parent = await self._ensure_ticket(gw, cs, facts.jira_key, facts.jira_url)
                design_url = await self._ensure_design(gw, state, cs, parent)
                prepared = self._prepare_record(facts, draft, doc, state, design_url, parent)
                if prepared is not None:
                    doc = await self._publish(gw, prepared, doc, cs)
        except ConfluenceAgentError as exc:
            return self._doc_failed(cs, "record", doc, exc)
        logger.info("final record published: %s (v%s)", doc.get("url"), doc.get("version"))
        return self._doc_ok(cs, "record", doc)

    def skip_docs(self, state: Mapping[str, Any]) -> StateUpdate:
        """HITL "Skip docs": stop publishing for this run; Jira proceeds without page links."""
        cs = {**_cs(state), "docs_enabled": False, "skipped_by_user": True}
        for kind in ("design", "record"):
            doc = dict(cs.get(kind) or {})
            if doc.get("status") != "PUBLISHED":
                cs[kind] = {**_strip_failure(doc), "status": "SKIPPED", "warnings": ["skipped by user"]}
        return _update(cs)

    async def retry_docs(self, state: Mapping[str, Any]) -> StateUpdate:
        """HITL "Retry docs": re-run preflight, then any page that is not published yet and whose inputs exist."""
        local = dict(state)
        cs = {**_clear(_cs(state)), "skipped_by_user": False, "preflight_ok": False}
        cs.pop("docs_enabled", None)
        local["confluence_state"] = cs
        update: StateUpdate = {"confluence_state": cs}
        steps: list[tuple[str, Callable[[Mapping[str, Any]], Any]]] = [("preflight", self.preflight)]
        if (cs.get("design") or {}).get("status") != "PUBLISHED" and local.get("execution_plan"):
            steps.append(("design", self.publish_design))
        if (cs.get("record") or {}).get("status") != "PUBLISHED" and (local.get("git_state") or {}).get("pr_url"):
            steps.append(("record", self.publish_record))
        for _, step in steps:
            result = await step(local)
            local.update(result)
            update.update(result)
        return update

    async def mark_closed(self, state: Mapping[str, Any], *, status: str, reason: str = "") -> StateUpdate:
        """Run closed without a fix (aborted, flaky, fixed upstream, ...): mark the design page so it no longer reads as
        an active fix. Re-renders the published facts snapshot with a "Run status" row and a revision entry; no LLM."""
        cs = _cs(state)
        doc: dict[str, Any] = dict(cs.get("design") or {})
        snapshot = doc.get("facts")
        if doc.get("status") != "PUBLISHED" or not doc.get("page_id") or not isinstance(snapshot, Mapping):
            return {}
        if not self._config.enabled or cs.get("skipped_by_user") or cs.get("docs_enabled") is False:
            return {}
        closed = f"{status}: {self._redactor()(reason.strip())}" if reason.strip() else status
        if doc.get("closed_status") == closed:
            return {}
        try:
            facts = design_facts_from_snapshot(snapshot)
            narrative = doc.get("narrative")
            if not isinstance(narrative, dict) or not narrative:
                narrative = template_design_narrative(facts)
            draft = _Draft(dict(narrative), str(doc.get("narrative_input_sha256", "")), doc.get("narrative_source", "template"), [])
            async with self._session() as gw:
                await self._ensure_ready(gw, cs)
                ticket = cs.get("ticket") or {}
                parent = ticket.get("page_id") if ticket.get("status") == "PUBLISHED" else None
                prepared = self._prepare_design(
                    facts, draft, doc, state, parent, reason=f"run closed as {closed}", run_status=closed
                )
                if prepared is not None:
                    doc = await self._publish(gw, prepared, doc, cs)
        except ConfluenceAgentError as exc:
            logger.warning("marking the design page closed failed [%s]: %s", exc.code, exc)
            warnings = [*list(doc.get("warnings") or []), f"could not mark the page closed: {exc}"]
            return _update({**cs, "design": {**doc, "warnings": warnings}})
        logger.info("design doc marked closed (%s): %s", closed, doc.get("url"))
        return self._doc_ok(cs, "design", {**doc, "closed_status": closed})

    # -------------------------------------------------------------- helpers

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[ConfluenceGateway]:
        problems = self._config.problems()
        if problems:
            raise ConfluenceAgentError("CONFIG_ERROR", "; ".join(problems))
        try:
            async with self._open_gateway() as gw:
                yield gw
        except ConfluenceToolError as exc:
            raise ConfluenceAgentError(failure_code_for(exc.kind), str(exc)) from exc

    async def _verify(self, gw: ConfluenceGateway) -> None:
        attempts = 1 + self._config.max_retries
        for attempt in range(attempts):
            try:
                await gw.check_space()
                parent = self._config.parent_page_id
                if parent and await gw.get_by_id(parent) is None:
                    raise ConfluenceAgentError("CONFIG_ERROR", f"parent page {parent} not found or not visible")
                return
            except ConfluenceToolError as exc:
                if exc.kind in ("TRANSIENT", "CONFLICT") and attempt + 1 < attempts:
                    backoff = self._config.retry_backoff_s
                    await self._sleep(backoff[min(attempt, len(backoff) - 1)] if backoff else 0)
                    continue
                code = failure_code_for(exc.kind)
                raise ConfluenceAgentError(code, f"space {self._config.space_key!r}: {exc}") from exc

    async def _ensure_ready(self, gw: ConfluenceGateway, cs: dict[str, Any]) -> None:
        if not cs.get("preflight_ok"):
            await self._verify(gw)
        cs.update(self._ready_fields())

    def _ready_fields(self) -> dict[str, Any]:
        fields: dict[str, Any] = {"docs_enabled": True, "preflight_ok": True, "space_key": self._config.space_key}
        if self._config.parent_page_id:
            fields["parent_page_id"] = self._config.parent_page_id
        return fields

    def _reason(self, state: Mapping[str, Any]) -> str:
        """HITL free text: redacted like every other input before it reaches a version comment or the page."""
        return self._redactor()(_text(state.get("revision_reason")))

    def _redactor(self) -> Redactor:
        try:
            return Redactor(self._config.redact_patterns)
        except re.error as exc:
            raise ConfluenceAgentError("CONFIG_ERROR", f"invalid redaction pattern: {exc}") from exc

    async def _design_draft(self, facts: DesignFacts, doc: Mapping[str, Any], *, use_llm: bool) -> _Draft:
        return await self._compose_draft(
            "design",
            render_design_context(facts),
            template_design_narrative(facts),
            doc,
            use_llm=use_llm,
            hosts=allowed_hosts(facts.jira_url, facts.ci_job_url, self._config.site_url),
        )

    async def _compose_draft(
        self,
        kind: DocKind,
        context: str,
        templates: dict[str, str],
        doc: Mapping[str, Any],
        *,
        use_llm: bool,
        hosts: frozenset[str],
    ) -> _Draft:
        sha = _sha({"kind": kind, "context": context})
        cached = doc.get("narrative")
        if doc.get("narrative_input_sha256") == sha and isinstance(cached, dict) and set(cached) >= set(templates):
            return _Draft(dict(cached), sha, doc.get("narrative_source", "template"), [])
        narrator = self._narrate if use_llm else None
        narrative, source, warnings = await compose(kind, context, templates, narrator, hosts)
        return _Draft(narrative, sha, source, warnings)

    def _prepare_design(
        self,
        facts: DesignFacts,
        draft: _Draft,
        doc: Mapping[str, Any],
        state: Mapping[str, Any],
        ticket_id: str | None,
        *,
        reason: str | None,
        run_status: str = "",
    ) -> _Prepared | None:
        default = "plan re-approved at Gate 2" if doc.get("revisions") else "initial publication"
        snapshot = asdict(facts)
        prepared = self._prepare(
            doc=doc,
            draft=draft,
            content={"facts": snapshot, "narrative": draft.narrative, "run_status": run_status},
            jira_key=facts.jira_key,
            run_id=facts.run_id,
            document=DESIGN_DOC,
            title=design_title(facts.jira_key),
            meta_extra={
                "jira_url": facts.jira_url,
                "base_branch": facts.base_branch,
                "target_sha": facts.target_sha,
                "run_status": run_status,
            },
            render=lambda meta, limits: render_design(facts, draft.narrative, meta, limits),
            parent_id=ticket_id or self._config.parent_page_id,
            fallback_parent_id=self._config.parent_page_id,
            reason=reason or self._reason(state) or default,
        )
        if prepared is not None:
            prepared.facts = snapshot
        return prepared

    def _prepare_record(
        self,
        facts: RecordFacts,
        draft: _Draft,
        doc: Mapping[str, Any],
        state: Mapping[str, Any],
        design_url: str | None,
        ticket_id: str | None,
    ) -> _Prepared | None:
        default = "closure retried" if doc.get("revisions") else "initial publication"
        return self._prepare(
            doc=doc,
            draft=draft,
            content={"facts": asdict(facts), "narrative": draft.narrative, "design_url": design_url},
            jira_key=facts.jira_key,
            run_id=facts.run_id,
            document=RECORD_DOC,
            title=record_title(facts.jira_key),
            meta_extra={"jira_url": facts.jira_url, "base_branch": facts.base_branch, "target_sha": facts.target_sha},
            render=lambda meta, limits: render_record(facts, draft.narrative, meta, limits, design_url=design_url),
            parent_id=ticket_id or self._config.parent_page_id,
            fallback_parent_id=self._config.parent_page_id,
            reason=self._reason(state) or default,
        )

    def _prepare(
        self,
        *,
        doc: Mapping[str, Any],
        draft: _Draft,
        content: Mapping[str, Any],
        jira_key: str,
        run_id: str,
        document: str,
        title: str,
        meta_extra: Mapping[str, Any],
        render: Callable[[PageMeta, Limits], str],
        parent_id: str | None,
        fallback_parent_id: str | None,
        reason: str,
    ) -> _Prepared | None:
        content_sha = _sha({**content, "parent": parent_id})
        if doc.get("status") == "PUBLISHED" and doc.get("page_id") and doc.get("content_sha256") == content_sha:
            return None
        revisions: list[Revision] = list(doc.get("revisions") or [])
        rev = len(revisions) + 1
        revisions.append({"rev": rev, "at": self._now().strftime("%Y-%m-%d %H:%M"), "run_id": run_id, "reason": reason})
        meta = PageMeta(
            jira_key=jira_key,
            run_id=run_id,
            document=document,
            revision=rev,
            published_at=self._now().strftime("%Y-%m-%d %H:%M UTC"),
            afrp_version=self._config.afrp_version,
            revisions=tuple(revisions),
            **meta_extra,
        )
        body, level = fit(lambda limits: render(meta, limits), self._config.max_body_bytes)
        spec = DocSpec(
            jira_key=jira_key,
            title=title,
            parent_id=parent_id,
            version_comment=f"AFRP rev {rev}: {reason}",
            fallback_parent_id=fallback_parent_id,
        )
        return _Prepared(spec, body, content_sha, draft, revisions, hard_truncated=level >= len(LEVELS))

    async def _publish(
        self, gw: ConfluenceGateway, prepared: _Prepared, doc: Mapping[str, Any], cs: dict[str, Any]
    ) -> dict[str, Any]:
        result = await upsert(
            gw,
            prepared.spec,
            prepared.body,
            page_id=doc.get("page_id"),
            last_version=doc.get("version"),
            max_retries=self._config.max_retries,
            backoff_s=self._config.retry_backoff_s,
            sleep=self._sleep,
        )
        warnings = list(prepared.draft.warnings) + result.warnings
        if prepared.hard_truncated or result.truncated:
            warnings.append("page body was truncated to fit the size limit")
        ticket: dict[str, Any] = dict(cs.get("ticket") or {})
        wanted = prepared.spec.parent_id
        if wanted and result.parent_id != wanted and ticket.get("page_id") == wanted:
            warnings.append(f"ticket page {wanted} was not found; published under the configured parent instead")
            cs["ticket"] = {**ticket, "status": "PENDING", "warnings": ["page not found; recreated on the next publish"]}
        page = result.page
        published: dict[str, Any] = {
            **_strip_failure(doc),
            "status": "PUBLISHED",
            "page_id": page.id,
            "url": page.url or doc.get("url", ""),
            "title": prepared.spec.title,
            "content_sha256": prepared.content_sha,
            "narrative": prepared.draft.narrative,
            "narrative_input_sha256": prepared.draft.narrative_sha,
            "narrative_source": prepared.draft.source,
            "revisions": prepared.revisions,
            "warnings": warnings,
        }
        if prepared.facts is not None:
            # Redacted facts of what the page shows, so `mark_closed` can re-render it after the inputs are cleared.
            published["facts"] = prepared.facts
        if page.version is not None:
            published["version"] = page.version
        for warning in warnings:
            logger.warning("%s: %s", prepared.spec.title, warning)
        return published

    async def _ensure_ticket(self, gw: ConfluenceGateway, cs: dict[str, Any], jira_key: str, jira_url: str) -> str | None:
        """Create or adopt the per-ticket parent page `<KEY>`; return its id, or None to use the configured parent.

        Costs no call while the stored page is current. A non-disabling failure only degrades the tree.
        """
        ticket: dict[str, Any] = dict(cs.get("ticket") or {})
        parent = self._config.parent_page_id
        body = render_ticket(jira_key, jira_url, self._config.afrp_version)
        sha = _sha({"body": body, "parent": parent})
        if ticket.get("status") == "PUBLISHED" and ticket.get("page_id") and ticket.get("content_sha256") == sha:
            return ticket["page_id"]
        spec = DocSpec(
            jira_key=jira_key,
            title=ticket_title(jira_key),
            parent_id=parent,
            version_comment="AFRP: ticket page",
            fallback_parent_id=parent,
        )
        try:
            result = await upsert(
                gw,
                spec,
                body,
                page_id=ticket.get("page_id"),
                last_version=ticket.get("version"),
                max_retries=self._config.max_retries,
                backoff_s=self._config.retry_backoff_s,
                sleep=self._sleep,
            )
        except ConfluenceAgentError as exc:
            if exc.code in _DISABLING:
                raise
            logger.warning("ticket page failed [%s]: %s; using the configured parent", exc.code, exc)
            cs["ticket"] = {**ticket, "status": "FAILED", "failure_code": exc.code, "last_error": str(exc)}
            return None
        page = result.page
        published: dict[str, Any] = {
            "status": "PUBLISHED",
            "page_id": page.id,
            "url": page.url or ticket.get("url", ""),
            "title": spec.title,
            "content_sha256": sha,
            "warnings": result.warnings,
        }
        if page.version is not None:
            published["version"] = page.version
        cs["ticket"] = published
        return page.id

    async def _ensure_design(
        self, gw: ConfluenceGateway, state: Mapping[str, Any], cs: dict[str, Any], ticket_id: str | None
    ) -> str | None:
        """Make sure the design page exists before the record links to it; return its URL. Never calls the LLM."""
        design: dict[str, Any] = dict(cs.get("design") or {})
        # A published design page is never rewritten here (that would replace its LLM prose with templates);
        # publish_design owns its content and its place in the tree.
        if design.get("status") == "PUBLISHED" and design.get("page_id"):
            return design.get("url") or None
        facts = build_design_facts(state, self._redactor(), required=False)
        if facts is None:
            return None
        draft = await self._design_draft(facts, design, use_llm=False)
        prepared = self._prepare_design(facts, draft, design, state, ticket_id, reason="published at closure (self-heal)")
        if prepared is None:
            return design.get("url") or None
        try:
            design = await self._publish(gw, prepared, design, cs)
        except ConfluenceAgentError as exc:
            if exc.code in _DISABLING:
                raise
            logger.warning("design doc self-heal failed [%s]: %s", exc.code, exc)
            cs["design"] = {**design, "status": "FAILED", "failure_code": exc.code, "last_error": str(exc)}
            return design.get("url") or None
        cs["design"] = design
        return design.get("url") or None

    def _skipped(self, cs: dict[str, Any], kind: DocKind) -> StateUpdate | None:
        doc: dict[str, Any] = dict(cs.get(kind) or {})
        if not self._config.enabled or cs.get("skipped_by_user"):
            if doc.get("status") in ("SKIPPED", "PUBLISHED"):
                return {}
            reason = "skipped by user" if cs.get("skipped_by_user") else "disabled by configuration"
            return _update({**cs, kind: {**_strip_failure(doc), "status": "SKIPPED", "warnings": [reason]}})
        if cs.get("docs_enabled") is False:
            code = cs.get("failure_code", "CONFIG_ERROR")
            error = f"documentation disabled after {code}: {cs.get('last_error', '')}".strip()
            return _update({**cs, kind: {**doc, "status": "FAILED", "failure_code": code, "last_error": error}})
        return None

    def _doc_ok(self, cs: dict[str, Any], kind: DocKind, doc: dict[str, Any]) -> StateUpdate:
        cs = {**_clear(cs), kind: doc}
        return _update(cs)

    def _doc_failed(self, cs: dict[str, Any], kind: DocKind, doc: dict[str, Any], exc: ConfluenceAgentError) -> StateUpdate:
        logger.error("%s doc failed [%s]: %s", kind, exc.code, exc)
        failed = {**doc, "status": "FAILED", "failure_code": exc.code, "last_error": str(exc)}
        cs = {**cs, kind: failed}
        if exc.code in _DISABLING:
            cs.update({"docs_enabled": False, "preflight_ok": False, "failure_code": exc.code, "last_error": str(exc)})
        return _update(cs)


def route_on_docs_status(state: Mapping[str, Any]) -> Literal["continue"]:
    """Conditional-edge helper. Documentation never blocks the pipeline; dashboards read `confluence_state`."""
    return "continue"


def _is_current(cs: Mapping[str, Any], doc: Mapping[str, Any], prepare: Callable[[str], _Prepared | None]) -> bool:
    """True when the published page already matches, so the node needs no container at all."""
    ticket = cs.get("ticket") or {}
    if doc.get("status") != "PUBLISHED" or ticket.get("status") != "PUBLISHED" or not ticket.get("page_id"):
        return False
    return prepare(ticket["page_id"]) is None


def _cs(state: Mapping[str, Any]) -> dict[str, Any]:
    return dict(state.get("confluence_state") or {})


def _update(cs: Mapping[str, Any]) -> StateUpdate:
    update: StateUpdate = {"confluence_state": dict(cs)}
    design: DocState = cs.get("design") or {}
    if design.get("page_id"):
        update["confluence_doc_id"] = design["page_id"]
    return update


def _clear(cs: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in cs.items() if k not in ("failure_code", "last_error")}


def _strip_failure(doc: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in ("failure_code", "last_error")}


def _sha(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _hosts(facts: RecordFacts, config: ConfluenceAgentConfig) -> frozenset[str]:
    return allowed_hosts(facts.pr_url, facts.jira_url, config.site_url)
