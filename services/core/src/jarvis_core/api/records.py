"""Decision log, calendar and activity: read-only views (issue #28)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import AuditLogEntry, CalendarEvent, Decision

router = APIRouter(dependencies=[Depends(require_principal)])

MAX_CALENDAR_RANGE = timedelta(days=92)


class DecisionOut(BaseModel):
    """A decision with its reasoning and source (rule 6)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    reasoning: str
    source_ref: str | None
    approval_id: uuid.UUID | None
    created_at: datetime


class EventOut(BaseModel):
    """A calendar event."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    starts_at: datetime
    ends_at: datetime
    location: str | None
    status: Literal["proposed", "confirmed", "cancelled"]
    source_ref: str | None


class ActivityOut(BaseModel):
    """One audit-log entry. Written by code, already DLP-redacted (rules 5, 9)."""

    model_config = ConfigDict(from_attributes=True)

    seq: int
    ts: datetime
    actor: str
    action: str
    target: str
    details: dict[str, Any]


class ActivityPage(BaseModel):
    """Activity, newest first. ``next_cursor`` is the next ``before_seq``."""

    items: list[ActivityOut]
    next_cursor: int | None = None


@router.get("/decisions", tags=["decisions"])
def list_decisions(
    principal: CurrentPrincipal,
    db: DbSession,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[DecisionOut]:
    """The caller's decision log, newest first."""
    stmt = select(Decision).where(Decision.owner_id == principal.user_id)
    rows = list(
        db.scalars(keyset_desc(stmt, Decision.created_at, Decision.id, cursor, limit))
    )
    return Page[DecisionOut].model_validate(page_of(rows, limit, DecisionOut))


@router.get("/decisions/{decision_id}", tags=["decisions"])
def get_decision(
    decision_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> DecisionOut:
    """One decision."""
    row = db.scalar(
        select(Decision).where(
            Decision.id == decision_id, Decision.owner_id == principal.user_id
        )
    )
    if row is None:
        raise not_found()
    return DecisionOut.model_validate(row)


@router.get("/calendar/events", tags=["calendar"])
def list_events(
    principal: CurrentPrincipal,
    db: DbSession,
    start: datetime,
    end: datetime,
    limit: Limit = 100,
) -> list[EventOut]:
    """Events overlapping [start, end), soonest first. Range at most 92 days."""
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "timezone_required")
    if end <= start or end - start > MAX_CALENDAR_RANGE:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_range")
    rows = db.scalars(
        select(CalendarEvent)
        .where(
            CalendarEvent.owner_id == principal.user_id,
            CalendarEvent.starts_at < end,
            CalendarEvent.ends_at > start,
        )
        .order_by(CalendarEvent.starts_at, CalendarEvent.id)
        .limit(limit)
    )
    return [EventOut.model_validate(r) for r in rows]


@router.get("/activity", tags=["activity"])
def list_activity(
    principal: CurrentPrincipal,
    db: DbSession,
    before_seq: int | None = Query(default=None, ge=1),
    limit: Limit = 50,
) -> ActivityPage:
    """The caller's audit log, newest first. Read-only: there is no API to
    write, change or delete entries (the table rejects it too)."""
    stmt = select(AuditLogEntry).where(AuditLogEntry.owner_id == principal.user_id)
    if before_seq is not None:
        stmt = stmt.where(AuditLogEntry.seq < before_seq)
    rows = list(db.scalars(stmt.order_by(AuditLogEntry.seq.desc()).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return ActivityPage(
        items=[ActivityOut.model_validate(r) for r in rows],
        next_cursor=rows[-1].seq if more and rows else None,
    )
