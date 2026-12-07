"""Run the quarantined peer-message reader (Phase 10 slice 4b, ADR 0014).

A ``peer_read`` job is queued when a message from a paired assistant is
stored (``federation_inbox``). A run takes this owner's unread messages,
oldest first, at most ``BATCH`` at a time and ``DAILY_CAP`` a day, and for
each one:

1. the policy gate is asked (``agent:peer_reader`` / ``peer_message.read``,
   marked as untrusted input; the kill switch stops it);
2. one reader call (no tools; DLP runs in the gateway) returns closed typed
   fields, checked in code (:mod:`jarvis_agents.peer_reader`);
3. the fields are stored sealed on the message and it is marked ``read``,
   or ``refused`` when the answer failed a check (nothing kept from it).

Nothing here proposes, sends or starts anything: the fields are data for
the app and, later, for agents under the ``peer_message:<id>`` ref.

Every model call counts as a try on its message (``read_tries``,
``tried_at``), and the daily cap counts tries, so retries count against it
too. A provider error (including the second redaction layer refusing, #155)
leaves the message ``pending`` and tries again 15 minutes later; after
``MAX_TRIES`` the message is marked ``refused``, so one message that always
fails can't hold back the ones after it. A gate denial (kill switch) or a
budget stop tries again an hour later, so reading resumes on its own once
the switch is off or the budget resets.

One run per owner at a time (a session-level advisory lock on an
autocommit connection, as the email reader does): a run that finds another
going returns ``busy`` and queues one more run a minute later, so a message
stored just as the other run finished isn't left unread.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any

import anyio.from_thread
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.output import AgentOutputError
from jarvis_agents.peer_reader import MessageForReader, PeerReading, read_message
from jarvis_core import audit, gate, jobs
from jarvis_core.audit import ref
from jarvis_core.db.models import FederationPeer, Job, PeerMessage
from jarvis_core.orchestrator import assistant_name
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)
ACTOR = "agent:peer_reader"
JOB_KIND = "peer_read"
BATCH = 10
# Messages read per owner per UTC day: bounds model spend if a peer (or
# many) fills the inbox. Past it, messages wait for the next day.
DAILY_CAP = 100
MAX_READER_TEXT = 8_000
BUSY_RETRY = timedelta(minutes=1)
# After a provider error, try again this much later.
PROVIDER_RETRY = timedelta(minutes=15)
# Model calls one message may cost before it is refused.
MAX_TRIES = 3
# After a gate denial or a budget stop, look again this much later.
STOP_RETRY = timedelta(hours=1)


@dataclass(frozen=True)
class _Pending:
    id: uuid.UUID
    message: MessageForReader


def reading_json(reading: PeerReading) -> str:
    """The stored form of a checked reading: closed fields only."""
    return json.dumps(
        {
            "kind": reading.kind,
            "topic": reading.topic,
            "needs_reply": reading.needs_reply,
            "times": [
                {"date": t.on_date.isoformat(), "time": t.at_time}
                for t in reading.times
            ],
        }
    )


def _text(body: str) -> str:
    try:
        value = json.loads(body).get("text")
    except (ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def _day_start(at: datetime) -> datetime:
    return datetime.combine(at.astimezone(UTC).date(), time(0), tzinfo=UTC)


def _take_batch(
    factory: sessionmaker[Session], owner_id: uuid.UUID, at: datetime
) -> tuple[list[_Pending], str, bool]:
    """(the batch, the assistant's name, whether the day's cap stopped it).

    Today's use is the tries of messages last tried today. A message tried
    yesterday and again today counts all its tries today: an overcount of at
    most ``MAX_TRIES - 1``, on the safe side."""
    with factory() as db, db.begin():
        used = (
            db.scalar(
                select(func.coalesce(func.sum(PeerMessage.read_tries), 0)).where(
                    PeerMessage.owner_id == owner_id,
                    PeerMessage.tried_at >= _day_start(at),
                )
            )
            or 0
        )
        room = max(DAILY_CAP - int(used), 0)
        rows = list(
            db.execute(
                # Whole rows: the sealed body is opened on load only.
                select(PeerMessage, FederationPeer.level)
                .join(FederationPeer, FederationPeer.id == PeerMessage.peer_id)
                .where(
                    PeerMessage.owner_id == owner_id,
                    FederationPeer.owner_id == owner_id,
                    PeerMessage.read_status == "pending",
                )
                .order_by(PeerMessage.received_at, PeerMessage.id)
                .limit(min(room, BATCH))
            ).all()
        )
        capped = room == 0 and _has_pending(db, owner_id)
        name = assistant_name(db, owner_id)
        batch = [
            _Pending(
                m.id,
                MessageForReader(
                    sent=m.sent_at.astimezone(UTC).date(),
                    level=level,
                    text=_text(m.body)[:MAX_READER_TEXT],
                ),
            )
            for m, level in rows
        ]
    return batch, name, capped


def _has_pending(db: Session, owner_id: uuid.UUID) -> bool:
    return (
        db.scalar(
            select(PeerMessage.id)
            .where(
                PeerMessage.owner_id == owner_id, PeerMessage.read_status == "pending"
            )
            .limit(1)
        )
        is not None
    )


def _allowed(
    factory: sessionmaker[Session], owner_id: uuid.UUID, message_id: uuid.UUID
) -> bool:
    with factory() as db, db.begin():
        verdict = gate.check(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="peer_message.read",
            target=Ref.of("peer_message", message_id),
            untrusted_input=True,
        )
    return verdict.decision is Decision.ALLOW


def _store(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    message_id: uuid.UUID,
    reading: PeerReading | None,
    at: datetime,
) -> None:
    """Store the checked fields, or mark the message refused. A message
    deleted meanwhile (unpaired) or already read is left alone."""
    with factory() as db, db.begin():
        row = db.get(PeerMessage, message_id, with_for_update=True)
        if row is None or row.owner_id != owner_id or row.read_status != "pending":
            return
        row.read_at = row.tried_at = at
        row.read_tries += 1
        target = f"peer_message:{message_id}"
        if reading is None:
            row.read_status = "refused"
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="peer_message.read.refused",
                target=target,
                details={},
                now=at,
            )
            return
        row.read_status = "read"
        row.reading = reading_json(reading)
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="peer_message.read",
            target=target,
            details={
                "kind": reading.kind,
                "times": len(reading.times),
                "request": ref(reading.request_id),
                "prompt": reading.prompt_ref,
            },
            now=at,
        )


def _failed(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    message_id: uuid.UUID,
    at: datetime,
) -> None:
    """Count a try that ended in a provider error; after ``MAX_TRIES`` the
    message is refused, so it can't block the ones after it."""
    with factory() as db, db.begin():
        row = db.get(PeerMessage, message_id, with_for_update=True)
        if row is None or row.owner_id != owner_id or row.read_status != "pending":
            return
        row.read_tries += 1
        row.tried_at = at
        if row.read_tries < MAX_TRIES:
            return
        row.read_status = "refused"
        row.read_at = at
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="peer_message.read.failed",
            target=f"peer_message:{message_id}",
            details={"tries": row.read_tries},
            now=at,
        )


def _queue(
    factory: sessionmaker[Session], owner_id: uuid.UUID, key: str, run_at: datetime
) -> None:
    """One more run later, unless a run is already queued."""
    with factory() as db, db.begin():
        queued = db.scalar(
            select(Job.id)
            .where(
                Job.owner_id == owner_id,
                Job.kind == JOB_KIND,
                Job.status == "queued",
            )
            .limit(1)
        )
        if queued is None:
            jobs.enqueue(db, owner_id=owner_id, kind=JOB_KIND, key=key, run_at=run_at)


def run(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    owner_id: uuid.UUID,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Read one batch of this owner's unread peer messages. Returns an
    outcome code. Must run in a worker thread (it calls the async gateway
    through anyio)."""
    if gateway is None:
        return "no_model"
    with _owner_lock(factory, owner_id) as locked:
        if locked:
            outcome, again = _run(factory, gateway, owner_id, now)
        else:
            outcome, again = "busy", BUSY_RETRY
    if outcome == "cap":
        tomorrow = _day_start(now()) + timedelta(days=1)
        _queue(factory, owner_id, f"cap-{tomorrow.date().isoformat()}", tomorrow)
    elif again is not None:
        _queue(factory, owner_id, f"more-{uuid.uuid4()}", now() + again)
    return outcome


def _run(
    factory: sessionmaker[Session],
    gateway: Gateway[Any],
    owner_id: uuid.UUID,
    now: Callable[[], datetime],
) -> tuple[str, timedelta | None]:
    """(outcome, when another run should follow, if one should)."""
    batch, name, capped = _take_batch(factory, owner_id, now())
    if not batch:
        return ("cap" if capped else "nothing"), None
    done = 0
    for pending in batch:
        if not _allowed(factory, owner_id, pending.id):
            return "denied", STOP_RETRY
        message = pending.message
        try:
            reading: PeerReading | None = anyio.from_thread.run(
                lambda m=message: read_message(  # type: ignore[misc]
                    gateway, owner_id=owner_id, assistant_name=name, message=m
                )
            )
        except AgentOutputError:
            reading = None  # refused whole: nothing from it is kept
        except BudgetExceededError:
            return f"budget:{done}", STOP_RETRY
        except ProviderError:
            _failed(factory, owner_id, pending.id, now())
            return f"provider:{done}", PROVIDER_RETRY
        _store(factory, owner_id, pending.id, reading, now())
        done += 1
    return f"read:{done}", (timedelta(0) if len(batch) == BATCH else None)


@contextmanager
def _owner_lock(factory: sessionmaker[Session], owner_id: uuid.UUID) -> Iterator[bool]:
    """Try this owner's peer-reader lock (see the email reader's
    ``_owner_lock``): unlocked when the run ends; if the unlock fails the
    connection is discarded, which ends the lock."""
    engine = factory.kw["bind"]
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        key = run_lock(owner_id)
        locked = bool(conn.scalar(select(func.pg_try_advisory_lock(key))))
        try:
            yield locked
        finally:
            if locked:
                try:
                    conn.execute(select(func.pg_advisory_unlock(key)))
                except Exception:  # never return it to the pool still locked
                    logger.warning("peer reader unlock failed; connection dropped")
                    conn.invalidate()


def run_lock(owner_id: uuid.UUID) -> int:
    """The 64-bit advisory lock key for this owner's peer-reader runs."""
    digest = hashlib.sha256(b"jarvis peer read:" + owner_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def handlers(gateway: Gateway[Any] | None) -> dict[str, Any]:
    """The ``peer_read`` handler, bound to this process's gateway."""
    from jarvis_core.jobs import Claimed

    def peer_read(factory: sessionmaker[Session], job: Claimed) -> str | None:
        return run(factory, gateway, job.owner_id)

    return {JOB_KIND: peer_read}
