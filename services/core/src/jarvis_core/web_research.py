"""Web research after an approved fetch (Phase 5 slice 3b, #149, ADR 0029).

1. **Read** (job ``web_read``, keyed by the approval, queued by the execute
   job once a ``web.fetch`` has run): for each fetched page, the policy gate
   is asked (``agent:web_reader`` / ``web.read``, untrusted input), then the
   quarantined web reader (no tools) reads the page's stored visible text.
   Its answer is checked by code (every quote verbatim on the page, no web
   addresses); a refused answer keeps nothing. The checked claims are
   stored sealed on the page; the audit records counts and ids only.
2. **Research:** when every page of the card is done and the card belongs
   to an open Business task, a task run starts. Strategy & Research gets
   the read pages as web findings (``W1``... -> ``web:<page id>``); the
   verifier gets each page's quotes in its untrusted block.
3. **Pages the department names** become one ``web.fetch`` card (actor
   ``agent:strategy_research``), only while no page of the task has been
   fetched: once web text is in a task, no proposal comes from it (#68),
   so a page can never get the assistant to fetch another page.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import anyio.from_thread
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.output import AgentOutputError
from jarvis_agents.strategy_research import WebSource
from jarvis_agents.web_reader import PageForReader, WebReading, read_page
from jarvis_core import approvals, audit, gate
from jarvis_core.actions import MAX_WEB_PAGES, WebFetch
from jarvis_core.audit import ref
from jarvis_core.db.models import Approval, Task, WebPage
from jarvis_core.orchestrator import assistant_name
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)
ACTOR = "agent:web_reader"
DEPARTMENT_ACTOR = "agent:strategy_research"
JOB_KIND = "web_read"
MAX_READER_TEXT = 12_000  # of the stored (capped) visible text
NOTES = {
    "hidden": "Some hidden text was removed from this page.",
    "suspect": "Parts of this page looked suspicious and were flagged.",
    "truncated": "Only the start of this page is shown.",
}


def note_for(flags: Sequence[str]) -> str:
    """A fixed note for the page's converter flags (never page content)."""
    keys = {"hidden" if f.startswith("hidden:") else f for f in flags}
    return " ".join(NOTES[k] for k in ("hidden", "suspect", "truncated") if k in keys)


def host_of(url: str) -> str:
    """The host of a canonical ``https://host/path`` URL."""
    return url.split("/", 3)[2]


def _allowed(
    factory: sessionmaker[Session], owner_id: uuid.UUID, page_id: uuid.UUID
) -> bool:
    with factory() as db, db.begin():
        verdict = gate.check(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="web.read",
            target=Ref.of("web_page", page_id),
            untrusted_input=True,
        )
    return verdict.decision is Decision.ALLOW


def _store(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    page_id: uuid.UUID,
    reading: WebReading | None,
    at: datetime,
) -> None:
    with factory() as db, db.begin():
        row = db.get(WebPage, page_id, with_for_update=True)
        if row is None or row.owner_id != owner_id or row.read_status != "pending":
            return
        if reading is None:
            row.read_status = "refused"
        else:
            row.read_status = "read"
            row.reading = json.dumps(
                {
                    "claims": [
                        {"text": c.text, "quote": c.quote} for c in reading.claims
                    ]
                },
                ensure_ascii=False,
            )
        row.read_at = at
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="web.read",
            target=Ref.of("web_page", page_id),
            details={
                "outcome": row.read_status,
                "claims": len(reading.claims) if reading else 0,
                "request": ref(reading.request_id) if reading else None,
                "prompt": reading.prompt_ref if reading else None,
            },
            now=at,
        )


def _pending(
    factory: sessionmaker[Session], owner_id: uuid.UUID, approval_id: uuid.UUID
) -> tuple[list[tuple[uuid.UUID, PageForReader]], str, uuid.UUID | None]:
    """Pages still to read, the assistant's name and the card's task."""
    with factory() as db:
        approval = db.get(Approval, approval_id)
        if approval is None or approval.owner_id != owner_id:
            return [], "", None
        task = db.get(Task, approval.task_id) if approval.task_id else None
        scope = (task.scope or task.title) if task is not None else ""
        rows = db.scalars(
            select(WebPage)
            .where(
                WebPage.owner_id == owner_id,
                WebPage.approval_id == approval_id,
                WebPage.read_status == "pending",
            )
            .order_by(WebPage.position)
        ).all()
        pages = [
            (
                r.id,
                PageForReader(
                    host=host_of(r.url),
                    scope=scope or "(the owner gave no scope)",
                    note=note_for(r.flags),
                    text=(r.text or "")[:MAX_READER_TEXT],
                ),
            )
            for r in rows
            if r.status == "fetched"
        ]
        for r in rows:  # a failed fetch has nothing to read
            if r.status != "fetched":
                r.read_status = "skipped"
        if any(r.status != "fetched" for r in rows):
            db.commit()
        return pages, assistant_name(db, owner_id), approval.task_id


class ReadLaterError(RuntimeError):
    """The model provider failed: the job is retried with backoff."""


FAILED_NOTE = {
    "denied": "the security gate stopped it (the kill switch may be on)",
    "budget": "the daily model budget is used up",
    "provider": "the model service kept failing",
    "no_model": "no model is set up on this instance",
    "error": "something went wrong while reading them",
}


def _fail(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
    task_id: uuid.UUID | None,
    reason: str,
    at: datetime,
) -> str:
    """Mark the card's unread pages failed with ``reason`` and tell the
    owner in the task (code's words; nothing from the pages is used)."""
    from jarvis_core.db.models import Message

    with factory() as db, db.begin():
        rows = db.scalars(
            select(WebPage)
            .where(
                WebPage.owner_id == owner_id,
                WebPage.approval_id == approval_id,
                WebPage.read_status == "pending",
            )
            .with_for_update()
        ).all()
        for row in rows:
            row.read_status = "failed"
            row.read_error = reason
            row.read_at = at
        if rows:  # nothing to record when no page was waiting
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="web.read_failed",
                target=Ref.of("approval", approval_id),
                details={"reason": reason, "pages": len(rows)},
                now=at,
            )
        if rows and task_id is not None:
            db.add(
                Message(
                    owner_id=owner_id,
                    task_id=task_id,
                    role="system",
                    body=(
                        "I couldn't read the pages you approved: "
                        f"{FAILED_NOTE[reason]}. Nothing from them was used. "
                        "You can approve them again later."
                    ),
                    created_at=at,
                )
            )
    return f"failed:{reason}"


def run(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
    *,
    start_research: Callable[[uuid.UUID], None] | None = None,
    last_attempt: bool = True,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Read the pages of one executed card. Must run in a worker thread
    (it calls the async gateway through anyio). Then, if the card has an
    open Business task, ``start_research(task_id)``.

    A gate refusal or a spent budget marks the unread pages failed and tells
    the owner. A provider failure raises :class:`ReadLaterError` so the job
    retries with backoff; on the last attempt it fails the pages instead."""
    pages, name, task_id = _pending(factory, owner_id, approval_id)
    if gateway is None:
        # No model: the pages would wait forever (#299). Say so instead.
        return _fail(factory, owner_id, approval_id, task_id, "no_model", now())
    done = 0
    for page_id, page in pages:
        if not _allowed(factory, owner_id, page_id):
            return _fail(factory, owner_id, approval_id, task_id, "denied", now())
        try:
            reading: WebReading | None = anyio.from_thread.run(
                lambda p=page: read_page(  # type: ignore[misc]
                    gateway, owner_id=owner_id, assistant_name=name, page=p
                )
            )
        except AgentOutputError:
            reading = None  # refused whole: nothing from it is kept
        except BudgetExceededError:
            return _fail(factory, owner_id, approval_id, task_id, "budget", now())
        except ProviderError:
            if not last_attempt:
                raise ReadLaterError("provider") from None
            return _fail(factory, owner_id, approval_id, task_id, "provider", now())
        _store(factory, owner_id, page_id, reading, now())
        done += 1
    if (
        task_id is not None
        and start_research is not None
        and _research_ready(factory, owner_id, task_id)
    ):
        start_research(task_id)
    return f"read:{done}"


def _research_ready(
    factory: sessionmaker[Session], owner_id: uuid.UUID, task_id: uuid.UUID
) -> bool:
    with factory() as db:
        task = db.get(Task, task_id)
        return (
            task is not None
            and task.owner_id == owner_id
            and task.status == "open"
            and task.ceo == "business"
        )


# --- research wiring -----------------------------------------------------------------


def web_sources(
    db: Session, owner_id: uuid.UUID, task_id: uuid.UUID
) -> list[WebSource]:
    """The task's read pages, oldest first, as the department sees them
    (``W1``...). A page with no usable claim is listed too (#640 review), so
    the plan and the department know it was read; it gives nothing to cite."""
    rows = db.scalars(
        select(WebPage)
        .where(
            WebPage.owner_id == owner_id,
            WebPage.task_id == task_id,
            WebPage.read_status == "read",
        )
        .order_by(WebPage.fetched_at, WebPage.position)
    ).all()
    out: list[WebSource] = []
    for r in rows:
        claims = tuple(
            (c["text"], c["quote"])
            for c in json.loads(r.reading or "{}").get("claims", [])
        )
        out.append(
            WebSource(
                label=f"W{len(out) + 1}",
                source_id=f"web:{r.id}",
                host=host_of(r.url),
                claims=claims,
            )
        )
    return out


def source_text(web: Sequence[WebSource]) -> dict[str, str]:
    """Source id -> the page's quoted words, for grounding and the verifier
    (untrusted block). Never the reader's own sentences."""
    return {w.source_id: " ... ".join(words for _, words in w.claims) for w in web}


def has_web_text(db: Session, owner_id: uuid.UUID, task_id: uuid.UUID) -> bool:
    """Whether any page has been fetched for this task (and possibly purged
    since): from then on, no page proposal comes from the task (#68)."""
    return (
        db.scalar(
            select(WebPage.id)
            .where(
                WebPage.owner_id == owner_id,
                WebPage.task_id == task_id,
                WebPage.status.in_(("fetched", "purged")),
            )
            .limit(1)
        )
        is not None
    )


def propose_pages(
    db: Session,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    pages: Sequence[str],
    verification_id: uuid.UUID | None = None,
) -> tuple[Approval | None, list[str], int]:
    """One ``web.fetch`` card for the department's pages: those that pass the
    fetch rules, at most :data:`MAX_WEB_PAGES`. Returns the card (or None),
    the URLs on it, and how many were dropped. ``verification_id``: the desk
    run of the result that named them, if it was verified (Phase 12 D4)."""
    kept: list[str] = []
    for raw in pages:
        try:
            (url,) = WebFetch(urls=(raw,)).urls
        except ValueError:
            continue
        if url not in kept:
            kept.append(url)
    kept = kept[:MAX_WEB_PAGES]
    dropped = len(pages) - len(kept)
    if not kept:
        return None, [], dropped
    count = len(kept)
    card = approvals.propose(
        db,
        owner_id=owner_id,
        actor=DEPARTMENT_ACTOR,
        action="web.fetch",
        payload={"urls": kept},
        summary=f"Read {count} web page{'s' if count > 1 else ''} for research",
        target=", ".join(dict.fromkeys(host_of(u) for u in kept))[:500],
        source_ref=f"task:{task_id}",
        task_id=task_id,
        verification_id=verification_id,
    )
    return card, kept, dropped


# --- jobs ----------------------------------------------------------------------------


def queue_read(db: Session, owner_id: uuid.UUID, approval_id: uuid.UUID) -> bool:
    """Queue the reader for an executed ``web.fetch`` card (in the caller's
    transaction). False for any other kind."""
    approval = db.get(Approval, approval_id)
    if (
        approval is None
        or approval.owner_id != owner_id
        or approval.action != "web.fetch"
        or approval.exec_status != "executed"
    ):
        return False
    from jarvis_core import jobs

    return bool(
        jobs.enqueue(db, owner_id=owner_id, kind=JOB_KIND, key=str(approval_id))
    )


def schedule_due(db: Session) -> int:
    """Queue the reader for any executed card whose fetched pages are still
    unread (the execute job queues it right after the run; this sweep covers
    a crash between the executor's write and that queueing). Idempotent:
    one job per card."""
    from jarvis_core import jobs

    rows = db.execute(
        select(WebPage.owner_id, WebPage.approval_id)
        .join(Approval, Approval.id == WebPage.approval_id)
        .where(
            WebPage.status == "fetched",
            WebPage.read_status == "pending",
            Approval.exec_status == "executed",
            Approval.action == "web.fetch",
        )
        .distinct()
    ).all()
    return sum(
        int(
            jobs.enqueue(db, owner_id=r.owner_id, kind=JOB_KIND, key=str(r.approval_id))
        )
        for r in rows
    )


def handlers(gateway: Gateway[Any] | None) -> dict[str, Any]:
    """The ``web_read`` handler, bound to this process's gateway."""
    from jarvis_core.jobs import Claimed

    def web_read(factory: sessionmaker[Session], job: Claimed) -> str | None:
        owner_id = job.owner_id

        def start_research(task_id: uuid.UUID) -> None:
            from jarvis_core import personal

            if gateway is None:
                return
            with factory() as db, db.begin():
                run_id = personal.claim_run(db, owner_id=owner_id, task_id=task_id)
            if run_id is not None:
                personal.run_task(
                    factory, gateway, owner_id=owner_id, task_id=task_id, run_id=run_id
                )

        last = job.attempt >= job.max_attempts
        try:
            return run(
                factory,
                gateway,
                owner_id,
                uuid.UUID(job.key),
                start_research=start_research,
                last_attempt=last,
            )[:32]
        except ReadLaterError:
            raise
        except Exception as exc:
            # An unexpected failure retries; on the last attempt the pages
            # are marked failed and the owner told, so none waits forever
            # (#299). Type only in the log: errors can carry row values.
            logger.error("web read failed", extra={"error": type(exc).__name__})
            if not last:
                raise
            with factory() as db:
                approval = db.get(Approval, uuid.UUID(job.key))
                task_id = approval.task_id if approval is not None else None
            return _fail(
                factory,
                owner_id,
                uuid.UUID(job.key),
                task_id,
                "error",
                datetime.now(UTC),
            )

    return {JOB_KIND: web_read}


# --- retention and deletion (#269) ---------------------------------------------------


def purge(db: Session, rows: Sequence[WebPage], at: datetime) -> int:
    """Drop the text and reading of fetched pages (in the caller's
    transaction). The row stays as the record: sealed URL, status, size,
    flags. Returns how many were purged."""
    done = 0
    for row in rows:
        if row.status != "fetched":
            continue
        row.status = "purged"
        row.text = None
        row.reading = None
        row.read_status = "purged"
        row.read_error = None
        row.read_at = row.read_at or at
        done += 1
    return done


def purge_expired(db: Session, retention_days: int, at: datetime) -> int:
    """Purge every owner's pages fetched more than ``retention_days`` ago
    (the scheduler's daily pass). Audited per owner, counts only."""
    from datetime import timedelta

    rows = db.scalars(
        select(WebPage)
        .where(
            WebPage.status == "fetched",
            WebPage.fetched_at < at - timedelta(days=retention_days),
        )
        .with_for_update(skip_locked=True)
    ).all()
    by_owner: dict[uuid.UUID, list[WebPage]] = {}
    for row in rows:
        by_owner.setdefault(row.owner_id, []).append(row)
    total = 0
    for owner_id, owned in by_owner.items():
        count = purge(db, owned, at)
        total += count
        if not count:
            continue
        audit.append(
            db,
            owner_id=owner_id,
            actor="system",
            action="web.pages_purged",
            target=Ref("retention"),
            details={"pages": count, "reason": "retention", "days": retention_days},
            now=at,
        )
    return total
