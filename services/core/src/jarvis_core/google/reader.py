"""Run the quarantined inbox reader over synced emails (#163, ADR 0014).

For each pending email (newest first, at most the owner's daily limit per
day in the owner's time zone; #345, #351):

1. the policy gate is asked (``agent:inbox_reader`` / ``email.read``, marked
   as untrusted input; the kill switch stops it);
2. code prepares what the reader sees: links replaced by "link to <host>
   (not opened)", a fixed note for converter flags; DLP runs in the gateway;
3. one reader call (no tools) returns typed items, checked in code;
4. the items are stored and the email marked read, in a transaction that
   re-locks the connection (a disconnect in between wins).

The daily limit is the owner's setting (``settings.email_daily_limit``,
0-200, default 40; 0 pauses reading and leaves mail pending), never above
the server's ``JARVIS_GMAIL_READER_DAILY_CAP`` (#351). Promotions and
Social mail is stored as ``skipped`` at sync and never reaches here (#350).

Older mail can't use up the day: emails that were more than
``BACKLOG_AFTER`` old when read may use at most half the cap (at least
one), so a first sync's backlog doesn't hold back today's bill (#345).
Older emails stay pending and are read, newest first, on later days with
room; nothing is dropped.

Backlog starvation, by design: recent mail comes first, so on a day when
recent mail alone fills the limit, no backlog is read that day. Backlog is
read newest first because the newest old mail is the likeliest still to
matter (a bill due next week, not a receipt from last month). An owner
whose recent mail always fills the limit raises it in Settings > Email.

A refused answer marks the email ``failed`` (nothing stored). A budget stop
or provider error leaves it ``pending`` for a later run.

One run per owner at a time: a run holds a per-owner advisory lock for its
whole length (a session-level lock on a dedicated autocommit connection,
so no transaction stays open across model calls; released when the run
ends, or by the server if the process dies). A second run that overlaps it (two
job workers, a sync's run and a check-on-open run) returns ``busy`` at
once and spends nothing, so no email goes to the model twice; it queues
one more run a minute later, unless a read is already queued.
"""

from __future__ import annotations

import hashlib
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
from jarvis_agents.inbox_reader import EmailForReader, ReaderResult, read_email
from jarvis_agents.output import AgentOutputError
from jarvis_core import audit, gate, jobs
from jarvis_core.audit import ref
from jarvis_core.db.models import (
    DEFAULT_EMAIL_DAILY_LIMIT,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    Job,
    UserSettings,
)
from jarvis_core.google.connection import lock_connection
from jarvis_core.orchestrator import assistant_name
from jarvis_core.owner_time import zone_named
from jarvis_core.settings import Settings
from jarvis_core.untrusted.links import links_as_data
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)
ACTOR = "agent:inbox_reader"
BATCH = 10
MAX_READER_BODY = 8_000
# Mail received longer ago than this is backlog: it may use half the cap.
BACKLOG_AFTER = timedelta(hours=48)
# A run that found another going tries again this much later.
BUSY_RETRY = timedelta(minutes=1)

FLAG_NOTES = {
    "hidden_text": "hidden text was removed",
    "suspect": "text with unclear styling was removed",
    "plain_mismatch": "the plain-text version differed from what is shown",
    "external_styles": "it links a stylesheet that was not loaded",
    "suspicious_links": "some links look deceptive",
}


def note_for(flags: list[str]) -> str:
    """A fixed sentence for the stored flag codes (never email text)."""
    parts = [FLAG_NOTES[f] for f in flags if f in FLAG_NOTES]
    if not parts:
        return ""
    return "Flagged email: " + "; ".join(parts) + ". Treat it with extra care."


@dataclass(frozen=True)
class _Pending:
    id: uuid.UUID
    email: EmailForReader


def start_of_day(at: datetime, zone: str | None) -> datetime:
    """Midnight of ``at``'s day in the owner's time zone (#345)."""
    tz = zone_named(zone)
    return datetime.combine(at.astimezone(tz).date(), time(0), tzinfo=tz)


def daily_cap(owner_limit: int | None, settings: Settings) -> int:
    """Emails the owner's reader may read per day (#351): the owner's limit
    (0 pauses reading), never above the server's
    ``JARVIS_GMAIL_READER_DAILY_CAP``."""
    return settings.reader_cap(
        DEFAULT_EMAIL_DAILY_LIMIT if owner_limit is None else owner_limit
    )


def room_for(cap: int, used: int, backlog_used: int) -> tuple[int, int]:
    """(emails that may still be read today, of which backlog): backlog may
    use at most half the cap (at least one email, so a cap of 1 still
    reaches old mail), recent mail the rest."""
    room = max(cap - used, 0)
    share = max(1, cap // 2) if cap > 0 else 0
    return room, min(room, max(share - backlog_used, 0))


def _take_batch(
    factory: sessionmaker[Session],
    settings: Settings,
    owner_id: uuid.UUID,
    at: datetime,
) -> tuple[list[_Pending], str]:
    with factory() as db, db.begin():
        conn = db.scalar(
            select(GoogleConnection.status).where(GoogleConnection.owner_id == owner_id)
        )
        if conn != "active":
            return [], ""
        owner = db.execute(
            select(UserSettings.time_zone, UserSettings.email_daily_limit).where(
                UserSettings.owner_id == owner_id
            )
        ).first()
        zone, limit = (owner[0], owner[1]) if owner is not None else (None, None)
        cap = daily_cap(limit, settings)
        if cap == 0:
            return [], ""  # reading paused: mail stays pending, nothing lost
        backlog = at - BACKLOG_AFTER
        read_today = (
            select(func.count())
            .select_from(EmailMessage)
            .where(
                EmailMessage.owner_id == owner_id,
                EmailMessage.read_at >= start_of_day(at, zone),
            )
        )
        used = db.scalar(read_today) or 0
        # Backlog as it was when each email was read, not as of this run.
        backlog_used = (
            db.scalar(
                read_today.where(
                    EmailMessage.received_at < EmailMessage.read_at - BACKLOG_AFTER
                )
            )
            or 0
        )
        room, backlog_room = room_for(cap, int(used), int(backlog_used))
        pending = select(EmailMessage).where(
            EmailMessage.owner_id == owner_id,
            EmailMessage.read_status == "pending",
            # Stored before #350 and not yet looked up: may be a promotion.
            EmailMessage.categories_checked.is_(True),
        )
        newest = EmailMessage.received_at.desc()
        rows = list(
            db.scalars(
                pending.where(EmailMessage.received_at >= backlog)
                .order_by(newest)
                .limit(min(room, BATCH))
            ).all()
        )
        take = min(room - len(rows), backlog_room, BATCH - len(rows))
        if take > 0:
            rows += db.scalars(
                pending.where(EmailMessage.received_at < backlog)
                .order_by(newest)
                .limit(take)
            ).all()
        name = assistant_name(db, owner_id)
        batch = [
            _Pending(
                row.id,
                EmailForReader(
                    received=row.received_at.astimezone(UTC).date(),
                    sender_domain=row.sender_domain,
                    subject=links_as_data(row.subject),
                    body=links_as_data(row.body)[:MAX_READER_BODY],
                    note=note_for(list(row.flags)),
                ),
            )
            for row in rows
        ]
    return batch, name


def _allowed(
    factory: sessionmaker[Session], owner_id: uuid.UUID, email_id: uuid.UUID
) -> bool:
    with factory() as db, db.begin():
        verdict = gate.check(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="email.read",
            target=Ref.of("email", email_id),
            untrusted_input=True,
        )
    return verdict.decision is Decision.ALLOW


def _store(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    email_id: uuid.UUID,
    result: ReaderResult | None,
    at: datetime,
) -> bool:
    """Store the items (or mark the email failed). False if disconnected."""
    with factory() as db, db.begin():
        if lock_connection(db, owner_id) is None:
            return False
        row = db.get(EmailMessage, email_id, with_for_update=True)
        if row is None or row.owner_id != owner_id or row.read_status != "pending":
            return True
        row.read_at = at
        if result is None:
            row.read_status = "failed"
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="email.read.refused",
                target=Ref.of("email", email_id),
                details={},
                now=at,
            )
            return True
        row.read_status = "read"
        for item in result.items:
            db.add(
                EmailItem(
                    owner_id=owner_id,
                    email_id=email_id,
                    kind=item.kind,
                    on_date=item.on_date,
                    at_time=item.at_time,
                    amount=item.amount,
                    currency=item.currency,
                )
            )
        db.flush()
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="email.read",
            target=Ref.of("email", email_id),
            details={
                "items": len(result.items),
                "kinds": sorted({i.kind for i in result.items}),
                "request": ref(result.request_id),
                "prompt": result.prompt_ref,
            },
            now=at,
        )
    return True


def run(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    settings: Settings,
    owner_id: uuid.UUID,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Read one batch of pending emails. Returns an outcome code (``busy``
    if another run for this owner is going). Must run in a worker thread
    (it calls the async gateway through anyio)."""
    if gateway is None:
        return "no_model"
    with _owner_lock(factory, owner_id) as locked:
        if locked:
            return _run(factory, gateway, settings, owner_id, now)
    # Another run is going: look again after it, so mail its batch didn't
    # take isn't left for the next sync.
    # (Not if a read is already queued: that one is the retry.)
    with factory() as db, db.begin():
        queued = db.scalar(
            select(Job.id)
            .where(
                Job.owner_id == owner_id,
                Job.kind == "email_read",
                Job.status == "queued",
            )
            .limit(1)
        )
        if queued is None:
            jobs.enqueue(
                db,
                owner_id=owner_id,
                kind="email_read",
                key=f"busy-{uuid.uuid4()}",
                run_at=now() + BUSY_RETRY,
            )
    return "busy"


@contextmanager
def _owner_lock(factory: sessionmaker[Session], owner_id: uuid.UUID) -> Iterator[bool]:
    """Try this owner's reader lock: a session-level advisory lock on a
    connection of its own, in autocommit (no transaction is left open across
    model calls). Unlocked when the run ends; if the unlock fails the
    connection is discarded, which ends the lock, so it never goes back to
    the pool still held."""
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
                    logger.warning("reader lock unlock failed; connection dropped")
                    conn.invalidate()


def run_lock(owner_id: uuid.UUID) -> int:
    """The 64-bit advisory lock key for this owner's reader runs."""
    digest = hashlib.sha256(b"jarvis email read:" + owner_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _run(
    factory: sessionmaker[Session],
    gateway: Gateway[Any],
    settings: Settings,
    owner_id: uuid.UUID,
    now: Callable[[], datetime],
) -> str:
    batch, name = _take_batch(factory, settings, owner_id, now())
    if not batch:
        return "nothing"
    done = 0
    for pending in batch:
        if not _allowed(factory, owner_id, pending.id):
            return "denied"
        email = pending.email
        try:
            result: ReaderResult | None = anyio.from_thread.run(
                lambda e=email: read_email(  # type: ignore[misc]
                    gateway, owner_id=owner_id, assistant_name=name, email=e
                )
            )
        except AgentOutputError:
            result = None  # refused whole: nothing from it is kept
        except BudgetExceededError:
            return f"budget:{done}"
        except ProviderError:
            return f"provider:{done}"
        if not _store(factory, owner_id, pending.id, result, now()):
            return "disconnected"
        done += 1
    return f"read:{done}"
