"""Gmail read-only incremental sync (#162).

* **First sync:** INBOX messages from the last ``gmail_initial_days`` days, at
  most ``gmail_initial_max``, newest first. The history id is read *before*
  listing, so nothing that arrives during the listing is missed.
* **Then:** only messages added to INBOX since the stored history id (the
  Gmail History API), new or moved in (#188). An expired history id falls
  back to the bounded first sync; messages already stored are skipped.
* A Google error while listing ends the pass (the job retries) and is
  recorded on the connection as ``error``, so Settings doesn't say the last
  sync was fine (#177). A message Google answers under another id than the
  one asked for is dropped (#487).
* Each message goes through :mod:`jarvis_core.google.mail` (visible text
  only; hidden text never stored) and is stored sealed, with
  ``read_status = pending`` for the quarantined reader; Promotions and
  Social as ``skipped`` (#350). Mail stored before #350 without its labels
  is looked up once, a batch per sync (:mod:`jarvis_core.google.categories`).

No transaction spans a Google call. The write transaction locks the
connection row and checks it is the same connection; after a disconnect the
fetched messages are dropped, never written (disconnect = delete). Two
overlapping syncs are safe: the write is serialised on that lock and skips
messages already stored.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit, jobs
from jarvis_core.db.models import EmailMessage, GoogleConnection
from jarvis_core.google import categories, mail
from jarvis_core.google.client import (
    GoogleAuthError,
    GoogleClient,
    GoogleError,
    HistoryExpiredError,
    MessageGoneError,
)
from jarvis_core.google.connection import Notify, access_token, lock_connection
from jarvis_core.settings import Settings
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)
ACTOR = "system:gmail_sync"


@dataclass(frozen=True)
class SyncResult:
    """What one sync did (counts only)."""

    outcome: str
    stored: int = 0
    skipped: int = 0
    mode: str = "incremental"


def _known_ids(
    factory: sessionmaker[Session], owner_id: uuid.UUID, ids: list[str]
) -> set[str]:
    if not ids:
        return set()
    with factory() as db, db.begin():
        return set(
            db.scalars(
                select(EmailMessage.gmail_id).where(
                    EmailMessage.owner_id == owner_id, EmailMessage.gmail_id.in_(ids)
                )
            )
        )


def _list(
    client: GoogleClient,
    token: str,
    history: str | None,
    mode: str,
    *,
    limit: int,
    days: int,
) -> tuple[list[str], str | None, str]:
    """(message ids to look at, the history id after them, the mode)."""
    if mode == "incremental" and history is not None:
        try:
            ids, new_history = client.history(token, start=history, limit=limit)
        except HistoryExpiredError:
            mode = "resync"
        else:
            return ids, new_history, mode
    _, new_history = client.profile(token)
    ids = client.list_inbox(token, newer_than_days=days, limit=limit)
    return ids, new_history, mode


def _record_error(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    connection_id: uuid.UUID | None,
) -> None:
    """The pass failed before anything was fetched: say so on the connection,
    and change nothing else (the history id stays, so nothing is skipped).
    Best effort: the Google error, not this write, is what the job reports."""
    try:
        with factory() as db, db.begin():
            row = lock_connection(db, owner_id, connection_id)
            if row is not None and row.status == "active":
                row.last_sync_outcome = "error"
    except Exception:  # the caller re-raises the Google error
        logger.exception("could not record the failed Gmail sync")


def sync(
    factory: sessionmaker[Session],
    settings: Settings,
    owner_id: uuid.UUID,
    client: GoogleClient,
    *,
    notify: Notify | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> SyncResult:
    """One sync pass for one owner. Raises ``NotConnectedError`` or
    ``GoogleAuthError`` (the connection is then marked) to the caller."""
    with egress.acting_for(owner_id):
        try:
            access = access_token(
                factory, settings, owner_id, client, notify=notify, now=now
            )
        except GoogleAuthError:
            raise
        except GoogleError:
            _record_error(factory, owner_id, None)  # the token endpoint failed
            raise
        with factory() as db, db.begin():
            row = db.get(GoogleConnection, access.connection_id)
            if row is None:
                return SyncResult("disconnected")
            history = row.history_id
            first = row.last_sync_at is None
        limit = settings.gmail_initial_max
        mode = "initial" if first or history is None else "incremental"
        try:
            ids, new_history, mode = _list(
                client,
                access.token,
                history,
                mode,
                limit=limit,
                days=settings.gmail_initial_days,
            )
        except GoogleAuthError:
            raise
        except GoogleError:
            _record_error(factory, owner_id, access.connection_id)
            raise
        known = _known_ids(factory, owner_id, ids)
        parsed: list[mail.ParsedEmail] = []
        skipped = 0  # messages Google sent but that can't be parsed: dropped
        unfetched = 0  # fetches that failed (rate limit, 5xx): retried later
        gone = 0  # deleted since they showed in history (404): skipped for good
        for gmail_id in ids:
            if gmail_id in known:
                continue
            try:
                raw = client.message(access.token, gmail_id)
            except GoogleAuthError:
                raise
            except MessageGoneError:
                # A 404 stays a 404: counting it as unfetched would freeze
                # the history id and rescan from there forever (#189).
                gone += 1
                continue
            except GoogleError:
                unfetched += 1  # one failed fetch must not stop the sync
                continue
            try:
                email = mail.parse(raw)
            except GoogleError:
                skipped += 1
                continue
            if email.gmail_id != gmail_id:
                skipped += 1  # an answer to another question: not stored (#487)
                continue
            parsed.append(email)
    at = now()
    with factory() as db, db.begin():
        row = lock_connection(db, owner_id, access.connection_id)
        if row is None or row.status != "active":
            return SyncResult("disconnected", mode=mode)  # nothing written
        existing = set(
            db.scalars(
                select(EmailMessage.gmail_id).where(
                    EmailMessage.owner_id == owner_id,
                    EmailMessage.gmail_id.in_([p.gmail_id for p in parsed]),
                )
            )
        )
        stored = 0
        to_read = 0
        for p in parsed:
            if p.gmail_id in existing:
                continue
            db.add(
                EmailMessage(
                    owner_id=owner_id,
                    gmail_id=p.gmail_id,
                    thread_id=p.thread_id,
                    received_at=p.received_at,
                    sender=p.sender,
                    sender_domain=p.sender_domain,
                    subject=p.subject,
                    body=p.body,
                    message_id=p.message_id,
                    flags=list(p.flags),
                    # Promotions and Social are kept, never read (#350).
                    read_status="skipped" if p.not_read else "pending",
                )
            )
            existing.add(p.gmail_id)
            stored += 1
            to_read += 0 if p.not_read else 1
        # A failed fetch must not be skipped for good: keep the history id
        # (and, for a first sync, stay "first") so the next pass asks again;
        # messages already stored are skipped then.
        if (
            unfetched == 0
            and new_history is not None
            and (row.history_id is None or int(new_history) > int(row.history_id))
        ):
            row.history_id = new_history
        if unfetched == 0 or mode == "incremental":
            row.last_sync_at = at
        row.last_sync_outcome = "ok" if unfetched == 0 else "partial"
        db.flush()
        if stored or skipped or unfetched or gone or mode != "incremental":
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="google.sync",
                target=Ref.of("google_connection", row.id),
                details={
                    "mode": mode,
                    "stored": stored,
                    "not_read": stored - to_read,  # Promotions, Social (#350)
                    "skipped": skipped,
                    "unfetched": unfetched,
                    "gone": gone,
                },
                now=at,
            )
        if to_read:  # Promotions and Social alone need no reader run
            jobs.enqueue(
                db, owner_id=owner_id, kind="email_read", key=f"sync-{uuid.uuid4()}"
            )
    with egress.acting_for(owner_id):
        categories.check(
            factory, owner_id, access.connection_id, access.token, client, now=at
        )
    return SyncResult(
        "ok" if unfetched == 0 else "partial",
        stored=stored,
        skipped=skipped,
        mode=mode,
    )
