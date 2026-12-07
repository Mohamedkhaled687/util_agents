"""Duplicate-safe create-or-update of one AFRP page.

Confluence allows one page per title per space, so the fixed title is the idempotency key:
  1. stored page id  -> update in place (1 call); a deleted page drops the id and falls through
  2. exact title     -> ours (marker or label): update; someone else's: DOC_CONFLICT
  3. not found       -> create (+ label); "already exists" means a lost reply or a race: look up again
A missing parent (create or update answers NOT_FOUND for a page that exists) retries under `fallback_parent_id`;
`UpsertResult.parent_id` reports the parent actually used.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from ..core.config import MANAGED_LABEL
from ..core.errors import ConfluenceAgentError, ConfluenceToolError, failure_code_for
from ..core.render import hard_truncate, owned_by_afrp, size
from .gateway import ConfluenceGateway, PageInfo

logger = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class DocSpec:
    jira_key: str
    title: str
    parent_id: str | None
    version_comment: str
    fallback_parent_id: str | None = None


@dataclass(slots=True)
class UpsertResult:
    page: PageInfo
    created: bool = False
    adopted: bool = False
    truncated: bool = False
    parent_id: str | None = None
    warnings: list[str] = field(default_factory=list)


async def upsert(
    gw: ConfluenceGateway,
    spec: DocSpec,
    body: str,
    *,
    page_id: str | None = None,
    last_version: int | None = None,
    max_retries: int = 2,
    backoff_s: Sequence[float] = (1.0, 3.0),
    sleep: Sleep = asyncio.sleep,
) -> UpsertResult:
    parent_id = spec.parent_id
    truncated = False
    last_error: ConfluenceToolError | None = None
    # Updates whose reply was lost may still have landed, each adding a version that is ours, not a human's.
    unconfirmed_updates = 0
    attempts = 1 + max_retries
    for attempt in range(attempts):
        try:
            if page_id:
                try:
                    page = await gw.update(page_id, spec.title, body, spec.version_comment, parent_id)
                    result = UpsertResult(page=page, truncated=truncated, parent_id=parent_id)
                    _note_manual_edit(result, last_version, unconfirmed_updates)
                    return result
                except ConfluenceToolError as exc:
                    if exc.kind != "NOT_FOUND":
                        raise
                    logger.warning("page %s no longer exists; looking it up by title", page_id)
                    page_id, last_version = None, None

            existing = await gw.get_by_title(spec.title)
            if existing is None:
                try:
                    page = await gw.create(spec.title, body, parent_id)
                except ConfluenceToolError as exc:
                    if exc.kind == "TITLE_EXISTS":
                        last_error = exc
                        continue
                    if exc.kind == "NOT_FOUND" and parent_id and parent_id != spec.fallback_parent_id:
                        logger.warning("parent page %s not found; using fallback parent", parent_id)
                        parent_id = spec.fallback_parent_id
                        last_error = exc
                        continue
                    raise
                result = UpsertResult(page=page, created=True, truncated=truncated, parent_id=parent_id)
                await _label(gw, page.id, result, max_retries, backoff_s, sleep)
                return result

            if not await _owned(gw, existing, spec.jira_key):
                raise ConfluenceAgentError(
                    "DOC_CONFLICT", f"a page titled {spec.title!r} exists in the space but is not AFRP-managed"
                )
            try:
                page = await gw.update(existing.id, spec.title, body, spec.version_comment, parent_id)
            except ConfluenceToolError as exc:
                # The page exists (we just found it), so NOT_FOUND here means its new parent is gone.
                if exc.kind == "NOT_FOUND" and parent_id and parent_id != spec.fallback_parent_id:
                    logger.warning("parent page %s not found; using fallback parent", parent_id)
                    parent_id = spec.fallback_parent_id
                    last_error = exc
                    continue
                raise
            result = UpsertResult(page=page, adopted=True, truncated=truncated, parent_id=parent_id)
            await _label(gw, page.id, result, max_retries, backoff_s, sleep)
            return result

        except ConfluenceToolError as exc:
            last_error = exc
            if exc.kind == "TRANSIENT" and exc.tool == "confluence_update_page":
                unconfirmed_updates += 1
            if exc.kind in ("TRANSIENT", "CONFLICT"):
                if attempt + 1 < attempts:
                    await sleep(backoff_s[min(attempt, len(backoff_s) - 1)] if backoff_s else 0)
                continue
            if exc.kind == "TOO_LARGE" and not truncated:
                body = hard_truncate(body, max(4096, size(body) // 2))
                truncated = True
                continue
            raise ConfluenceAgentError(failure_code_for(exc.kind), str(exc)) from exc

    detail = str(last_error) if last_error else "unknown error"
    raise ConfluenceAgentError("MCP_ERROR", f"publishing {spec.title!r} failed after {attempts} attempt(s): {detail}")


async def _owned(gw: ConfluenceGateway, page: PageInfo, jira_key: str) -> bool:
    if owned_by_afrp(page.content, jira_key):
        return True
    try:
        return MANAGED_LABEL in await gw.labels(page.id)
    except ConfluenceToolError as exc:
        # Only a definite answer may say "not ours"; a transient failure is retried by the upsert loop instead of
        # turning into a false DOC_CONFLICT.
        if exc.kind in ("AUTH", "STARTUP", "TRANSIENT", "CONFLICT"):
            raise
        return False


async def _label(
    gw: ConfluenceGateway, page_id: str, result: UpsertResult, max_retries: int, backoff_s: Sequence[float], sleep: Sleep
) -> None:
    """Add the ownership label; transient failures (e.g. DNS hiccups in the container) are retried with backoff."""
    for attempt in range(1 + max_retries):
        try:
            await gw.add_label(page_id, MANAGED_LABEL)
            return
        except ConfluenceToolError as exc:
            if exc.kind == "TRANSIENT" and attempt < max_retries:
                await sleep(backoff_s[min(attempt, len(backoff_s) - 1)] if backoff_s else 0)
                continue
            logger.warning("could not label page %s: %s", page_id, exc)
            result.warnings.append(f"label '{MANAGED_LABEL}' could not be added; ownership relies on the page marker")
            return


def _note_manual_edit(result: UpsertResult, last_version: int | None, unconfirmed_updates: int = 0) -> None:
    new_version = result.page.version
    if last_version is None or new_version is None:
        return
    foreign = new_version - last_version - 1 - unconfirmed_updates
    if foreign > 0:
        result.warnings.append(f"overwrote {foreign} manual edit(s) made since AFRP version {last_version}")
