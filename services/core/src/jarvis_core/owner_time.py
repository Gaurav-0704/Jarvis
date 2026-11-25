"""The owner's time zone (a setting), for anything that counts days.

Dates the owner says, the daily schedule (#55) and spend-guard days and
months (#49) all use it. A missing or unreadable setting means the default
zone, never UTC by accident.
"""

from __future__ import annotations

import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core.db.models import DEFAULT_TIME_ZONE, UserSettings


def zone_named(name: str | None) -> ZoneInfo:
    """The zone for ``name``, or the default when it's missing or unknown."""
    try:
        return ZoneInfo(name or DEFAULT_TIME_ZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIME_ZONE)


def owner_zone(db: Session, owner_id: uuid.UUID) -> ZoneInfo:
    """The owner's time zone."""
    return zone_named(
        db.scalar(
            select(UserSettings.time_zone).where(UserSettings.owner_id == owner_id)
        )
    )
