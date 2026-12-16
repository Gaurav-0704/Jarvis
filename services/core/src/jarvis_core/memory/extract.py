"""Memory extraction (Phase 13.2a, #662; docs/phases/phase-13.md, "How
extraction works"; ADR 0046 decision 12).

A job per chat thread reads the owner's new messages and turns what is
worth keeping into memories. The model only proposes typed ops
(:mod:`jarvis_agents.memory_extractor`); code checks each one and writes
through the memory write gate and store, so the gate's rules hold whatever
the model says: only the owner's own words, memory on, topics off, DLP.

**When.** :func:`schedule_due` (the job tick) queues a thread 10 minutes
after its last owner message, or at once when 15 owner messages are
waiting. "Remember that ..." queues it at once (:func:`on_owner_message`)
and makes what it cites importance 5. Only messages sent since memory was
switched on are read (``memory_settings.enabled_at``).

**Never runs** for an owner with memory off, in an off-the-record task, or
without a memory budget: ``JARVIS_MEMORY_MONTHLY_BUDGET_USD`` unset means no
extraction at all (fails closed, owner decision D9). It also stops when the
memory role's spend this month, plus this call's worst case, would pass
that cap. The spend guard's day and month caps still apply to the call.

**Checks in code (L0/L1, free)**, after :func:`memory_extractor.parse_answer`:

- a ``valid_from`` after the newest message it cites is dropped;
- a name (a capitalised word) found in no message, reply or memory shown is
  dropped: an invented person is a hard fail;
- text with no word in common with the owner's cited messages, or with two
  or more words found only in the assistant's replies, is ``derived``: at
  most a suggestion the owner accepts, never auto-saved;
- ``conflict`` ops are held, not written; the owner's question is 13.4.

Nothing here logs or audits memory text; the store audits ids and codes.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import anyio.from_thread
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import memory_extractor as mx
from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.output import AgentOutputError
from jarvis_agents.roles import Role
from jarvis_core import jobs
from jarvis_core.db.models import (
    LlmUsage,
    MemoryCursor,
    MemorySettings,
    Message,
    Task,
)
from jarvis_core.jobs import Claimed, Handler
from jarvis_core.llm.spend import period_starts
from jarvis_core.memory import gate, store, terms, vectors
from jarvis_core.orchestrator import assistant_name
from jarvis_core.owner_time import owner_zone
from jarvis_core.settings import Settings

logger = logging.getLogger(__name__)

KIND = "memory_extract"
ACTOR = "agent:memory"
MAIN = "main"
QUIET = timedelta(minutes=10)
BURST = 15
MAX_BATCH = 30
MAX_CONTEXT = 30
KNOWN = 30
# A run holds its thread this long (the model call plus writing), so two
# runs never read the same messages; a run that died lets it lapse.
BUSY = timedelta(minutes=15)
SCHEDULE_LIMIT = 50

# "Remember that ...", in English, Hindi and Telugu (both scripts, D4).
REMEMBER = re.compile(
    r"\b(remember|don'?t forget|do not forget|keep in mind|note that|make a note)\b"
    r"|\byaad\s+rakh|याद\s*रख|\bgurtu\s*(pettuko|unchuko|pettukondi|unchukondi)"
    r"|గుర్తు\s*పెట్టుకో|గుర్తుంచుకో",
    re.IGNORECASE,
)
# Messages that are only an acknowledgement carry nothing to remember.
_ACK_WORD = (
    r"(?:ok(?:ay)?|k|thanks?(?: you)?|thx|ty|cool|great|nice|sure|yes|yeah|yep|"
    r"no|nope|got it|done|fine|alright|hmm+|haan|ha|accha|theek hai|sari|avunu)"
)
_ACK = re.compile(rf"{_ACK_WORD}(?:[\s,.!?]+{_ACK_WORD})*[\s,.!?]*", re.IGNORECASE)
_NAME = re.compile(r"(?<![\w'\u2019])([A-Z][a-z]+)")
_CALENDAR = frozenset(
    [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
        "Prefers",
        "Likes",
        "Wants",
        "Owner",
    ]
)


class BusyError(RuntimeError):
    """Another run holds this thread; the job is retried later."""


def thread_of(task_id: uuid.UUID | None) -> str:
    """The cursor's thread key: ``main`` or the task id."""
    return MAIN if task_id is None else str(task_id)


def only_ack(text: str) -> bool:
    """True for a message that is only an acknowledgement or emoji."""
    stripped = text.strip()
    if not any(ch.isalnum() for ch in stripped):
        return True
    return _ACK.fullmatch(stripped) is not None


def wants_remembered(text: str) -> bool:
    """True when the owner asks to remember something ("remember that")."""
    return REMEMBER.search(text) is not None


def _after(cursor_at: Any, cursor_id: Any) -> Any:
    """Messages after a cursor position (time, then id)."""
    return or_(
        Message.created_at > cursor_at,
        and_(Message.created_at == cursor_at, Message.id > cursor_id),
    )


# --- scheduling ----------------------------------------------------------------


def schedule_due(db: Session, now: datetime, settings: Settings | None) -> int:
    """Queue an extraction job for every thread that is due. No model call;
    cheap enough for every tick. Returns how many were queued."""
    if settings is None or settings.memory_monthly_budget_usd is None:
        return 0
    thread = func.coalesce(Message.task_id.cast(MemoryCursor.thread.type), MAIN)
    newest = func.max(Message.created_at)
    rows = db.execute(
        select(
            Message.owner_id,
            Message.task_id,
            func.count(),
            newest,
        )
        .join(
            MemorySettings,
            and_(MemorySettings.owner_id == Message.owner_id, MemorySettings.enabled),
        )
        .outerjoin(Task, Task.id == Message.task_id)
        .outerjoin(
            MemoryCursor,
            and_(
                MemoryCursor.owner_id == Message.owner_id,
                MemoryCursor.thread == thread,
            ),
        )
        .where(
            Message.role == "user",
            Message.created_at >= MemorySettings.enabled_at,
            func.coalesce(Task.off_the_record, False).is_(False),
            or_(
                MemoryCursor.owner_id.is_(None),
                _after(MemoryCursor.last_at, MemoryCursor.last_message_id),
            ),
        )
        .group_by(Message.owner_id, Message.task_id)
        .having(or_(func.count() >= BURST, newest <= now - QUIET))
        .limit(SCHEDULE_LIMIT)
    ).all()
    queued = 0
    for owner_id, task_id, _count, last in rows:
        # The key names the newest message, so new messages make a new job.
        key = f"{thread_of(task_id)}:{last.isoformat()}"
        queued += jobs.enqueue(db, owner_id=owner_id, kind=KIND, key=key)
    return queued


def on_owner_message(db: Session, message: Message) -> bool:
    """Called when the owner posts: "remember that ..." queues the thread at
    once (memory on, not off the record). True if a job was queued."""
    if message.role != "user" or not wants_remembered(message.body):
        return False
    if not gate.settings_for(db, message.owner_id).enabled:
        return False
    if message.task_id is not None and db.scalar(
        select(Task.off_the_record).where(Task.id == message.task_id)
    ):
        return False
    key = f"{thread_of(message.task_id)}:{message.id}"
    return jobs.enqueue(db, owner_id=message.owner_id, kind=KIND, key=key)


# --- one run ---------------------------------------------------------------------


@dataclass
class Outcome:
    """What one run did, as counts (no text): the job's outcome string."""

    saved: int = 0
    suggested: int = 0
    superseded: int = 0
    held: int = 0
    dropped: list[str] = field(default_factory=list)

    def code(self) -> str:
        """``add1 sug0 sup0 held0 drop0`` for the job row (at most 32
        characters: each count is at most 20, the extractor's op cap)."""
        return (
            f"add{self.saved} sug{self.suggested} sup{self.superseded} "
            f"held{self.held} drop{len(self.dropped)}"
        )


@dataclass(frozen=True)
class Prepared:
    """A batch ready for the model, and how to map its refs back."""

    batch: mx.Batch
    messages: dict[str, Message]  # S ref -> the owner's message
    known: dict[str, uuid.UUID]  # M ref -> memory id
    context_text: str
    remember: frozenset[str]  # S refs that asked to be remembered
    last: tuple[datetime, uuid.UUID]  # where the cursor moves after this run
    name: str


def memory_spend(db: Session, owner_id: uuid.UUID, now: datetime) -> Decimal:
    """The memory role's spend this month, in the owner's time zone
    (settled costs plus open holds)."""
    _, month = period_starts(now, owner_zone(db, owner_id))
    total = db.scalar(
        select(
            func.coalesce(
                func.sum(func.coalesce(LlmUsage.cost_usd, LlmUsage.reserved_usd)), 0
            )
        ).where(
            LlmUsage.owner_id == owner_id,
            LlmUsage.role == Role.MEMORY.value,
            LlmUsage.status != "released",
            LlmUsage.created_at >= month,
        )
    )
    return Decimal(total or 0)


def _cursor(db: Session, owner_id: uuid.UUID, thread: str) -> MemoryCursor | None:
    return db.get(MemoryCursor, (owner_id, thread), with_for_update=True)


def _move(
    db: Session,
    owner_id: uuid.UUID,
    thread: str,
    last: tuple[datetime, uuid.UUID] | None,
) -> None:
    """Move the cursor to ``last`` (if given) and free the thread."""
    row = _cursor(db, owner_id, thread)
    if row is None:
        if last is None:
            return
        row = MemoryCursor(owner_id=owner_id, thread=thread, last_at=last[0])
        db.add(row)
    if last is not None:
        row.last_at, row.last_message_id = last
    row.busy_until = None


def _prepare(
    db: Session,
    owner_id: uuid.UUID,
    thread: str,
    task_id: uuid.UUID | None,
    now: datetime,
) -> Prepared | str:
    """Read the batch and hold the thread, or return a done-code."""
    settings = gate.settings_for(db, owner_id)
    if not settings.enabled or settings.enabled_at is None:
        return "memory_off"
    if task_id is not None:
        task = db.get(Task, task_id)
        if task is None or task.owner_id != owner_id:
            return "no_thread"
        if task.off_the_record:
            return "off_the_record"
    cursor = _cursor(db, owner_id, thread)
    if cursor is not None and cursor.busy_until and cursor.busy_until > now:
        raise BusyError(thread)
    in_thread = and_(
        Message.owner_id == owner_id,
        Message.task_id.is_(None) if task_id is None else Message.task_id == task_id,
    )
    query = select(Message).where(
        in_thread,
        Message.role == "user",
        Message.created_at >= settings.enabled_at,
    )
    if cursor is not None:
        query = query.where(_after(cursor.last_at, cursor.last_message_id))
    pending = list(
        db.scalars(query.order_by(Message.created_at, Message.id).limit(MAX_BATCH))
    )
    if not pending:
        return "nothing"
    last = (pending[-1].created_at, pending[-1].id)
    worth = [m for m in pending if not only_ack(m.body)]
    if not worth:
        _move(db, owner_id, thread, last)
        return "nothing"
    # The assistant's turns from just before the first message to the last.
    before = db.scalar(
        select(Message.created_at)
        .where(
            in_thread,
            Message.role == "assistant",
            Message.created_at < pending[0].created_at,
        )
        .order_by(Message.created_at.desc())
        .limit(1)
    )
    replies = list(
        db.scalars(
            select(Message)
            .where(
                in_thread,
                Message.role == "assistant",
                Message.created_at >= (before or pending[0].created_at),
                Message.created_at <= pending[-1].created_at,
            )
            .order_by(Message.created_at, Message.id)
            .limit(MAX_CONTEXT)
        )
    )
    zone = owner_zone(db, owner_id)
    ordered = sorted([*worth, *replies], key=lambda m: (m.created_at, m.id))
    turns: list[mx.OwnerLine | mx.ContextLine] = []
    messages: dict[str, Message] = {}
    context: list[str] = []
    for m in ordered:
        if m.role == "user":
            ref = f"S{len(messages) + 1}"
            messages[ref] = m
            turns.append(
                mx.OwnerLine(ref, m.created_at.astimezone(zone).date(), m.body)
            )
        else:
            ref = f"C{len(context) + 1}"
            context.append(m.body)
            turns.append(mx.ContextLine(ref, m.body))
    found = store.search(
        db,
        owner_id,
        " ".join(m.body for m in worth),
        statuses=store.LIVE,
        limit=KNOWN,
    )
    known: dict[str, uuid.UUID] = {}
    shown: list[mx.KnownMemory] = []
    for item in found:
        ref = f"M{len(known) + 1}"
        known[ref] = item.id
        shown.append(
            mx.KnownMemory(ref, item.kind, item.text, item.valid_from, item.status)
        )
    batch = mx.Batch(
        today=now.astimezone(zone).date(),
        zone=str(zone),
        turns=turns,
        known=shown,
        topics_off=tuple(settings.topics_off),
    )
    if cursor is None:
        cursor = MemoryCursor(
            owner_id=owner_id, thread=thread, last_at=settings.enabled_at
        )
        db.add(cursor)
    cursor.busy_until = now + BUSY
    return Prepared(
        batch=batch,
        messages=messages,
        known=known,
        context_text=" ".join(context + [item.text for item in found]),
        remember=frozenset(r for r, m in messages.items() if wants_remembered(m.body)),
        last=last,
        name=assistant_name(db, owner_id),
    )


def _check(op: mx.Op, prep: Prepared) -> tuple[bool, str | None]:
    """L0/L1 checks on one op. Returns (derived, drop code or None)."""
    cited = [prep.messages[r] for r in op.sources]
    newest = max(m.created_at for m in cited).date()
    if op.valid_from is not None and op.valid_from > newest:
        return False, "valid_from_future"
    said = " ".join(m.body for m in cited)
    everything = f"{said} {prep.context_text}".casefold()
    # A name in no message, reply or memory shown: invented (hard fail).
    for name in _NAME.findall(op.text)[1:]:
        if name not in _CALENDAR and name.casefold() not in everything:
            return False, "unknown_name"
    words = set(terms.words(op.text))
    from_owner = words & set(terms.words(said))
    only_context = (words - from_owner) & set(terms.words(prep.context_text))
    derived = not from_owner or len(only_context) >= 2
    return derived, None


def _apply(
    db: Session, owner_id: uuid.UUID, prep: Prepared, ops: tuple[mx.Op, ...]
) -> Outcome:
    """Write what passes, through the gate and store (owner lock first)."""
    vectors.lock_owner(db, owner_id)
    outcome = Outcome()
    for op in ops:
        if op.op == "conflict":
            outcome.held += 1  # asked in the digest from 13.4
            continue
        derived, drop = _check(op, prep)
        if drop is not None:
            outcome.dropped.append(drop)
            continue
        importance = 5 if prep.remember & set(op.sources) else op.importance
        proposed = gate.Proposed(
            kind=op.kind,
            text=op.text,
            why=op.why,
            sources=tuple(f"message:{prep.messages[r].id}" for r in op.sources),
            importance=importance,
            sensitivity=op.sensitivity,
            topic=op.topic,
            valid_from=op.valid_from,
            valid_to=op.valid_to,
            derived=derived,
        )
        try:
            with db.begin_nested():
                if op.op == "supersede" and op.replaces is not None:
                    item = store.supersede(
                        db,
                        owner_id,
                        prep.known[op.replaces],
                        proposed,
                        "extractor",
                        who=ACTOR,
                    )
                    outcome.superseded += 1
                else:
                    item = store.add(db, owner_id, proposed, "extractor", who=ACTOR)
        except gate.Refused as exc:
            outcome.dropped.append(exc.code)
            continue
        except (store.StateError, store.NotFoundError) as exc:
            outcome.dropped.append(str(exc) or type(exc).__name__)
            continue
        if item.status == "suggested":
            outcome.suggested += 1
        else:
            outcome.saved += 1
    return outcome


def run(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    settings: Settings | None,
    job: Claimed,
    now: datetime | None = None,
) -> None:
    """One extraction job: read, ask the model, check, write."""
    at = now or datetime.now(UTC)
    thread = job.key.partition(":")[0]
    task_id = None if thread == MAIN else uuid.UUID(thread)
    cap = None if settings is None else settings.memory_monthly_budget_usd
    with factory() as db, db.begin():
        if gateway is None or cap is None:
            jobs.mark_done(db, job, "no_budget" if cap is None else "no_model")
            return
        prep = _prepare(db, job.owner_id, thread, task_id, at)
        if isinstance(prep, str):
            jobs.mark_done(db, job, prep)
            return
        worst = gateway.worst_case_usd(Role.MEMORY, mx.request_text(prep.batch))
        if memory_spend(db, job.owner_id, at) + worst > cap:
            _move(db, job.owner_id, thread, None)
            jobs.mark_done(db, job, "budget")
            logger.info("memory extraction skipped: budget")
            return
    try:
        result = anyio.from_thread.run(
            lambda: mx.extract(
                gateway,
                owner_id=job.owner_id,
                assistant_name=prep.name,
                batch=prep.batch,
            )
        )
    except BudgetExceededError:
        with factory() as db, db.begin():
            _move(db, job.owner_id, thread, None)
            jobs.mark_done(db, job, "budget")
        return
    except AgentOutputError as exc:
        # A refused answer is not asked for again: the batch is passed over
        # (the messages stay in the chat), so a bad answer costs once.
        with factory() as db, db.begin():
            _move(db, job.owner_id, thread, prep.last)
            jobs.mark_done(db, job, "refused")
        logger.warning("memory extraction refused", extra={"error": type(exc).__name__})
        return
    except (ProviderError, Exception):
        with factory() as db, db.begin():
            _move(db, job.owner_id, thread, None)
        raise  # retried with backoff
    with factory() as db, db.begin():
        outcome = _apply(db, job.owner_id, prep, result.ops)
        outcome.dropped.extend(result.dropped)
        _move(db, job.owner_id, thread, prep.last)
        jobs.mark_done(db, job, outcome.code())
    logger.info(
        "memory extracted",
        extra={"outcome": outcome.code(), "prompt": result.prompt_ref},
    )


def handlers(
    gateway: Gateway[Any] | None, settings: Settings | None
) -> dict[str, Handler]:
    """The extraction job's handler, bound to this process's gateway."""

    def handle(factory: sessionmaker[Session], job: Claimed) -> str | None:
        run(factory, gateway, settings, job)
        return None

    return {KIND: handle}
