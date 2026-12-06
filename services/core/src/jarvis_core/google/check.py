"""Check email when the app opens (#349, owner decision 2026-12-06).

When the app comes to the foreground it asks for a check. Code queues a
Gmail sync (and a reader run when mail is waiting) for that owner now,
instead of at the next 15-minute background sync, which stays: briefs,
nudges and bills that arrive while the app is closed depend on it.

Limits, all decided by code:
- at most one check per owner every ``CHECK_EVERY`` (a database timestamp
  on the owner's settings row, updated only if the last check is older);
- no new job while a sync or read is already queued or running for that
  owner; a queued one waiting out a retry backoff is brought forward to
  now instead (``_has_job``), since the owner asked for a check now. The
  2-minute debounce bounds how often that can skip a backoff;
- nothing while the kill switch is on, Google isn't set up on the server,
  or the owner's connection isn't active.

The jobs are the ordinary ones, so the reader's daily limit, the spend
guard, quarantine and approval-first all apply unchanged; no new scopes.
Each accepted request is audited as ``email.check.requested``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from jarvis_core import audit, jobs
from jarvis_core.db.models import EmailMessage, GoogleConnection, Job, UserSettings
from jarvis_core.settings import Settings

CHECK_EVERY = timedelta(minutes=2)
CheckResult = Literal["checking", "recently_checked", "stopped", "not_connected"]
KINDS = ("gmail_sync", "email_read")
# The reader run for mail already waiting goes after the sync, which queues
# its own reader run for what it stores.
READ_AFTER = timedelta(seconds=30)
SOON = timedelta(minutes=1)


def checking(db: Session, owner_id: uuid.UUID) -> bool:
    """Whether a sync or read is running, or queued to run within
    ``SOON``, for ``owner_id``. A retry waiting out its backoff isn't a
    check in progress, so the app's "Checking email…" doesn't hang on it."""
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.owner_id == owner_id,
                Job.kind.in_(KINDS),
                or_(
                    Job.status == "running",
                    and_(Job.status == "queued", Job.run_at <= func.now() + SOON),
                ),
            )
            .limit(1)
        )
        is not None
    )


def request_check(
    db: Session,
    settings: Settings,
    owner_id: uuid.UUID,
    *,
    actor: str,
    now: datetime,
) -> CheckResult:
    """Queue an email check for ``owner_id`` if allowed. Returns what
    happened: ``checking`` (queued, or one already running),
    ``recently_checked``, ``stopped`` (kill switch), ``not_connected``."""
    if not settings.google_configured():
        return "not_connected"
    conn = db.scalar(
        select(GoogleConnection.status).where(GoogleConnection.owner_id == owner_id)
    )
    if conn != "active":
        return "not_connected"
    stopped = db.scalar(
        select(UserSettings.kill_switch).where(UserSettings.owner_id == owner_id)
    )
    if stopped is None or stopped:  # a missing row reads as the switch on
        return "stopped"
    # The debounce: one row update, so two quick calls can't both pass.
    claimed = db.scalar(
        update(UserSettings)
        .where(
            UserSettings.owner_id == owner_id,
            or_(
                UserSettings.email_checked_at.is_(None),
                UserSettings.email_checked_at <= func.now() - CHECK_EVERY,
            ),
        )
        .values(email_checked_at=func.now())
        .returning(UserSettings.id)
    )
    if claimed is None:
        return "recently_checked"
    queued: list[str] = []
    if not _has_job(db, owner_id, "gmail_sync", now) and jobs.enqueue(
        db, owner_id=owner_id, kind="gmail_sync", key=f"open-{uuid.uuid4()}"
    ):
        queued.append("gmail_sync")
    waiting = db.scalar(
        select(EmailMessage.id)
        .where(
            EmailMessage.owner_id == owner_id,
            EmailMessage.read_status == "pending",
            EmailMessage.categories_checked.is_(True),
        )
        .limit(1)
    )
    if (
        waiting is not None
        and not _has_job(db, owner_id, "email_read", now)
        and jobs.enqueue(
            db,
            owner_id=owner_id,
            kind="email_read",
            key=f"open-{uuid.uuid4()}",
            run_at=now + READ_AFTER,
        )
    ):
        queued.append("email_read")
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="email.check.requested",
        target="settings:email_check",
        details={"queued": queued},
        now=now,
    )
    return "checking"


def _has_job(db: Session, owner_id: uuid.UUID, kind: str, now: datetime) -> bool:
    """Whether a ``kind`` job is running or queued for ``owner_id``. A
    queued one waiting out a retry backoff is brought forward to ``now``
    (the owner asked for a check now), so it still counts: no duplicate."""
    db.execute(
        update(Job)
        .where(
            Job.owner_id == owner_id,
            Job.kind == kind,
            Job.status == "queued",
            Job.run_at > now,
        )
        .values(run_at=now)
    )
    active = select(Job.id).where(
        Job.owner_id == owner_id,
        Job.kind == kind,
        Job.status.in_(("queued", "running")),
    )
    return db.scalar(active.limit(1)) is not None
