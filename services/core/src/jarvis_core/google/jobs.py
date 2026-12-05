"""Scheduling and job handlers for Gmail sync and the inbox reader.

* ``gmail_sync``: one per owner per ``gmail_sync_minutes`` slot, for owners
  with an active connection and the kill switch off (the job runner skips a
  job whose owner turned the kill switch on in between).
* ``email_read``: after a sync that stored mail, and once an hour while
  emails wait (the daily cap or the budget may have stopped an earlier run).

Enqueueing is idempotent per slot key, like the daily jobs.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.gateway import Gateway
from jarvis_core import jobs
from jarvis_core.db.models import EmailMessage, GoogleConnection, UserSettings
from jarvis_core.google import reader
from jarvis_core.google.client import GoogleAuthError, GoogleClient
from jarvis_core.google.connection import NotConnectedError
from jarvis_core.google.sync import sync
from jarvis_core.jobs import Claimed, Handler
from jarvis_core.settings import Settings

logger = logging.getLogger(__name__)


def _slot(now: datetime, minutes: int) -> str:
    at = now.astimezone(UTC)
    floored = (at.hour * 60 + at.minute) // minutes * minutes
    return f"{at.date().isoformat()}T{floored // 60:02d}:{floored % 60:02d}"


def schedule_due(db: Session, now: datetime, settings: Settings | None) -> int:
    """Enqueue due Gmail jobs. Returns how many were added."""
    if settings is None or not settings.google_configured():
        return 0
    owners = db.scalars(
        select(GoogleConnection.owner_id)
        .join(UserSettings, UserSettings.owner_id == GoogleConnection.owner_id)
        .where(
            GoogleConnection.status == "active",
            UserSettings.kill_switch.is_(False),
        )
    ).all()
    added = 0
    sync_key = _slot(now, settings.gmail_sync_minutes)
    read_key = "hourly-" + _slot(now, 60)
    for owner_id in owners:
        added += jobs.enqueue(db, owner_id=owner_id, kind="gmail_sync", key=sync_key)
        waiting = db.scalar(
            select(EmailMessage.id)
            .where(
                EmailMessage.owner_id == owner_id,
                EmailMessage.read_status == "pending",
            )
            .limit(1)
        )
        if waiting is not None:
            added += jobs.enqueue(
                db, owner_id=owner_id, kind="email_read", key=read_key
            )
    return added


def handlers(
    gateway: Gateway[Any] | None,
    settings: Settings | None,
    client: GoogleClient | None = None,
) -> dict[str, Handler]:
    """The Gmail job handlers, bound to this process's gateway and settings."""
    google = client or GoogleClient()

    def gmail_sync(factory: sessionmaker[Session], job: Claimed) -> str | None:
        if settings is None or not settings.google_configured():
            return "not_configured"
        from jarvis_core.llm.spend import push_notifier

        try:
            result = sync(
                factory, settings, job.owner_id, google, notify=push_notifier(settings)
            )
        except NotConnectedError:
            return "not_connected"
        except GoogleAuthError:
            return "needs_reconnect"
        return f"{result.outcome}:{result.stored}"

    def email_read(factory: sessionmaker[Session], job: Claimed) -> str | None:
        if settings is None:
            return "not_configured"
        return reader.run(factory, gateway, settings, job.owner_id)

    return {"gmail_sync": gmail_sync, "email_read": email_read}
