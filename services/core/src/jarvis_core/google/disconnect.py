"""Disconnect Google = delete, with a deletion receipt (#164).

Master brief: "My data ... is deleted when I disconnect a service" and
"Disconnect = delete, with a deletion receipt".

1. Revoke the grant at Google (best effort; the outcome is on the receipt).
   No transaction is open during that call.
2. In one transaction, with the connection row locked (so a sync or reader
   run that finishes afterwards finds nothing to write to): delete the
   tokens, every synced email, every item the reader found, the checklist
   lines that pointed at them, pending OAuth states and queued Google jobs,
   and replace the email-item lines quoted in posted briefs and nudges with
   a fixed marker. Stored verifications keep only ids (``email_item:<id>``),
   which then point at nothing.
3. Append ``google.disconnect`` to the owner's hash-chained audit log with
   the counts, and store a receipt that names that entry (sequence and
   hash). The receipt holds counts and codes only, so it can outlive the
   data it describes.

Not covered here: database backups (Phase 6 sets their retention), anything
Google itself keeps, and text the owner wrote themselves.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.daily import DAILY_SCOPE, DAILY_TITLE, email_item_line
from jarvis_core.db.models import (
    AuditLogEntry,
    ChecklistItem,
    Commitment,
    DeletionReceipt,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    HeldItem,
    Job,
    Message,
    OAuthState,
    Task,
    UserSettings,
)
from jarvis_core.google.client import GoogleClient
from jarvis_core.google.connection import NotConnectedError, lock_connection
from jarvis_core.personal_marks import FACTS_USED
from jarvis_core.settings import Settings
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)
GOOGLE_JOB_KINDS = ("gmail_sync", "email_read")
MAX_REVOKE_ROUNDS = 3


class DisconnectBusyError(RuntimeError):
    """The grant kept changing while disconnecting (reconnects racing in).
    Nothing was deleted; trying again shortly is safe (#189)."""


def _count_delete(db: Session, model: type, *where: ColumnElement[bool]) -> int:
    count = db.scalar(select(func.count()).select_from(model).where(*where)) or 0
    db.execute(delete(model).where(*where))
    return int(count)


def disconnect(
    factory: sessionmaker[Session],
    settings: Settings,
    client: GoogleClient,
    *,
    owner_id: uuid.UUID,
    actor: str,
    now: datetime | None = None,
) -> DeletionReceipt:
    """Revoke, delete everything synced from Google, and return the receipt.
    Raises :class:`NotConnectedError` if there is nothing to disconnect.

    No transaction is open while Google is called. If the grant changed
    between the revocation and the delete (a reconnect raced in), the new
    grant is revoked too before anything is deleted."""
    with factory() as db, db.begin():
        row = db.scalar(
            select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
        )
        if row is None:
            raise NotConnectedError
        connection_id = row.id
        refresh = row.refresh_token
    revoked: set[str] = set()
    outcomes: list[str] = []
    for _ in range(MAX_REVOKE_ROUNDS):
        if settings.google_configured():
            with egress.acting_for(owner_id):
                outcomes.append("revoked" if client.revoke(refresh) else "failed")
        else:
            outcomes.append("not_configured")
        revoked.add(refresh)
        with factory() as db, db.begin():
            row = lock_connection(db, owner_id, connection_id)
            if row is None:
                raise NotConnectedError  # another disconnect won
            if row.refresh_token not in revoked:
                refresh = row.refresh_token  # reconnected meanwhile: revoke it too
                continue
            receipt = _delete_all(
                db,
                row,
                owner_id=owner_id,
                actor=actor,
                revocation=_overall(outcomes),
                now=now or datetime.now(UTC),
            )
        return receipt
    # Kept changing: refuse rather than half-delete. Grants were revoked at
    # Google all the same, so that goes on record (codes only, #253).
    try:
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner_id,
                actor=actor,
                action="google.disconnect.busy",
                target=Ref.of("google_connection", connection_id),
                details={"rounds": MAX_REVOKE_ROUNDS, "revocations": outcomes},
                now=now or datetime.now(UTC),
            )
    except Exception:  # the owner still gets the retryable answer
        logger.exception("busy disconnect not recorded")
    raise DisconnectBusyError


def _overall(outcomes: list[str]) -> str:
    if "failed" in outcomes:
        return "failed"
    return outcomes[-1]


REMOVED_LINE = "[Removed when Gmail was disconnected]"


def _inbox_commitments(db: Session, owner_id: uuid.UUID) -> list[Commitment]:
    """Suggestions and reminders made from inbox data (Personal Finance,
    slice 5), accepted or not: their source is an ``email_item:``, or they
    were made in a task that used inbox facts (an item can cite only the
    owner's message and still repeat a fact's amount)."""
    tasks = _inbox_tasks(db, owner_id)
    return list(
        db.scalars(
            select(Commitment).where(
                Commitment.owner_id == owner_id,
                or_(
                    Commitment.source_ref.like("email_item:%"),
                    Commitment.task_id.in_(tasks),
                ),
            )
        )
    )


def _inbox_tasks(db: Session, owner_id: uuid.UUID) -> list[uuid.UUID]:
    """Tasks a department ran on with inbox facts (the code-written
    ``agent.facts_used`` audit marker, Personal Finance)."""
    targets = db.scalars(
        select(AuditLogEntry.target).where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.action == FACTS_USED,
        )
    ).all()
    out: list[uuid.UUID] = []
    for target in dict.fromkeys(targets):
        kind, _, raw = target.partition(":")
        if kind == "task":
            try:
                out.append(uuid.UUID(raw))
            except ValueError:
                continue
    return out


def _redact_inbox_tasks(
    db: Session, owner_id: uuid.UUID, tasks: list[uuid.UUID]
) -> int:
    """Every assistant message in a task that used inbox facts is replaced
    whole by the marker: replies, suggestions and notes can all carry
    inbox-derived text. Returns how many changed."""
    if not tasks:
        return 0
    changed = 0
    for message in db.scalars(
        select(Message).where(
            Message.owner_id == owner_id,
            Message.task_id.in_(tasks),
            Message.role == "assistant",
        )
    ):
        if message.body != REMOVED_LINE:
            message.body = REMOVED_LINE
            changed += 1
    return changed


# A line in a brief or nudge: an optional bullet, an optional fixed label
# ("Do first: "), then the item's own text.
_BRIEF_LINE = re.compile(r"^(?P<bullet>\s*[-*]\s+)?(?:[A-Z][A-Za-z ]{0,24}:\s+)?")
# Shorter texts are not matched: too likely to be an ordinary line.
MIN_REDACT_CHARS = 6


def _is_item_line(content: str, needles: Sequence[str]) -> bool:
    """The line shows one of ``needles`` as its whole text, or as its start
    followed by the suffix code adds to reminders (" (from Sam)",
    ", due today")."""
    return any(
        content == n or content.startswith((n + " (", n + ", ")) for n in needles
    )


def _daily_tasks(db: Session, owner_id: uuid.UUID) -> list[uuid.UUID]:
    """The owner's Daily threads: the current one and any older one (if
    ``daily_task_id`` ever changed, #189). Titles and scopes are sealed, so
    they're compared here."""
    current = db.scalar(
        select(UserSettings.daily_task_id).where(UserSettings.owner_id == owner_id)
    )
    out = [] if current is None else [current]
    for task in db.scalars(select(Task).where(Task.owner_id == owner_id)):
        if (
            task.id not in out
            and task.title == DAILY_TITLE
            and task.scope == DAILY_SCOPE
        ):
            out.append(task.id)
    return out


def _redact_briefs(db: Session, owner_id: uuid.UUID) -> int:
    """Briefs and nudges quote email-item lines and inbox-derived reminders
    (rendered by code). In the owner's Daily threads (the current one and
    older ones, #189), each code-written line that shows one is replaced
    whole by the marker (its bullet kept); nothing else in a message is
    touched. Tasks that used inbox facts are handled whole by
    :func:`_redact_inbox_tasks`. Returns how many messages changed. Must
    run before the items and suggestions are deleted."""
    lines = [
        email_item_line(item, email)
        for item, email in db.execute(
            select(EmailItem, EmailMessage)
            .join(EmailMessage, EmailMessage.id == EmailItem.email_id)
            .where(EmailItem.owner_id == owner_id)
        )
    ]
    lines += [c.what for c in _inbox_commitments(db, owner_id) if c.what]
    needles = sorted(
        {n.strip() for n in lines if len(n.strip()) >= MIN_REDACT_CHARS},
        key=len,
        reverse=True,
    )
    tasks = _daily_tasks(db, owner_id)
    if not needles or not tasks:
        return 0
    changed = 0
    # Bodies are sealed at rest, so the match runs here, not in SQL. Only
    # code-written messages: the owner's own words are left as they are.
    for message in db.scalars(
        select(Message).where(
            Message.owner_id == owner_id,
            Message.task_id.in_(tasks),
            Message.role.in_(("assistant", "system")),
        )
    ):
        out = []
        for line in message.body.split("\n"):
            m = _BRIEF_LINE.match(line)
            prefix = m.group(0) if m else ""
            if _is_item_line(line[len(prefix) :].strip(), needles):
                bullet = (m.group("bullet") or "") if m else ""
                line = bullet + REMOVED_LINE
            out.append(line)
        body = "\n".join(out)
        if body != message.body:
            message.body = body
            changed += 1
    return changed


def _delete_inbox_commitments(db: Session, owner_id: uuid.UUID) -> int:
    rows = _inbox_commitments(db, owner_id)
    for row in rows:
        db.delete(row)
    db.flush()
    return len(rows)


def _delete_all(
    db: Session,
    row: GoogleConnection,
    *,
    owner_id: uuid.UUID,
    actor: str,
    revocation: str,
    now: datetime,
) -> DeletionReceipt:
    connection_id = row.id
    at = now
    tasks = _inbox_tasks(db, owner_id)
    counts = {
        "brief_messages_redacted": _redact_briefs(db, owner_id),
        "inbox_suggestions": _delete_inbox_commitments(db, owner_id),
        "inbox_task_messages_redacted": _redact_inbox_tasks(db, owner_id, tasks),
        "held_items": _count_delete(
            db,
            HeldItem,
            HeldItem.owner_id == owner_id,
            HeldItem.task_id.in_(tasks),
        ),
        "checklist_items": _count_delete(
            db,
            ChecklistItem,
            ChecklistItem.owner_id == owner_id,
            ChecklistItem.ref.like("email_item:%"),
        ),
        "email_items": _count_delete(db, EmailItem, EmailItem.owner_id == owner_id),
        "email_messages": _count_delete(
            db, EmailMessage, EmailMessage.owner_id == owner_id
        ),
        "oauth_states": _count_delete(db, OAuthState, OAuthState.owner_id == owner_id),
        "jobs": _count_delete(
            db,
            Job,
            Job.owner_id == owner_id,
            Job.kind.in_(GOOGLE_JOB_KINDS),
            Job.status.in_(("queued", "running")),
        ),
        "tokens": 1,
    }
    db.delete(row)
    db.flush()
    entry = audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="google.disconnect",
        target=Ref.of("google_connection", connection_id),
        details={"deleted": counts, "revocation": revocation},
        now=at,
    )
    receipt = DeletionReceipt(
        owner_id=owner_id,
        service="google",
        counts=counts,
        revocation=revocation,
        audit_seq=entry.seq,
        audit_hash=entry.hash,
    )
    db.add(receipt)
    db.flush()
    return receipt
