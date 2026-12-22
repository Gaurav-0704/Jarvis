"""Memory API (Phase 13, ADR 0046): see, search, add, edit, forget and
export what Jarvis remembers.

Every route needs a session and sees only the caller's rows; another
owner's memory is a 404. Writes go through the store and its write gate
(:mod:`jarvis_core.memory`). Audit entries hold ids and codes only.

Forgetting and export need a recent passkey check: a stolen session token
alone must not be able to erase or download everything Jarvis knows.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from jarvis_core import audit
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.api.sources import SourceOut, links
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import Principal, require_recent_auth
from jarvis_core.db.models import MEMORY_TOPICS, MemoryEvent, MemoryItem, MemorySettings
from jarvis_core.memory import gate, store
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/memory", tags=["memory"], dependencies=[Depends(require_principal)]
)

Kind = Literal[
    "fact",
    "preference",
    "goal",
    "idea",
    "decision",
    "thinking",
    "routine",
    "skill",
    "constraint",
    "profile_note",
]
Status = Literal["active", "suggested", "superseded"]
Topic = Literal["general", "work", "health", "relationships", "finances"]
Sensitivity = Literal["normal", "personal", "sensitive"]
Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]
Why = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class ItemOut(BaseModel):
    """One memory, with links to where it came from (rule 6)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: Kind
    text: str
    why: str | None
    status: Status
    trust: str
    importance: int
    sensitivity: Sensitivity
    topic: Topic
    valid_from: date | None
    valid_to: date | None
    recorded_at: datetime
    retired_at: datetime | None
    supersedes_id: uuid.UUID | None
    source_refs: list[str]
    sources: list[SourceOut] = []


class EventOut(BaseModel):
    """One step in a memory's history."""

    model_config = ConfigDict(from_attributes=True)

    item_id: uuid.UUID
    event: str
    actor: str
    created_at: datetime


class HistoryOut(BaseModel):
    """Every version of a memory, oldest first, and what happened to it."""

    versions: list[ItemOut]
    events: list[EventOut]


class ItemIn(BaseModel):
    """A memory the owner types in, or the new version of one."""

    kind: Kind
    text: Text
    why: Why | None = None
    importance: Annotated[int, Field(ge=1, le=5)] = 3
    sensitivity: Sensitivity = "normal"
    topic: Topic = "general"
    valid_from: date | None = None
    valid_to: date | None = None


class ForgetIn(BaseModel):
    """Also delete the chat messages the memory came from."""

    also_messages: bool = False


class ReceiptOut(BaseModel):
    """What a forget deleted, and the audit entry that records it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    counts: dict[str, int]
    audit_seq: int
    created_at: datetime


class SettingsOut(BaseModel):
    """The memory switches. Off until the owner switches memory on."""

    model_config = ConfigDict(from_attributes=True)

    enabled: bool
    auto_save: bool
    topics_off: list[Topic]
    digest: Literal["evening", "off"]


class SettingsPatch(BaseModel):
    """Change one or more memory switches."""

    enabled: bool | None = None
    auto_save: bool | None = None
    topics_off: Annotated[list[Topic], Field(max_length=len(MEMORY_TOPICS))] | None = (
        None
    )
    digest: Literal["evening", "off"] | None = None


def _out(db: DbSession, item: MemoryItem) -> ItemOut:
    out = ItemOut.model_validate(item)
    found = links(db, item.owner_id, item.source_refs)
    out.sources = [found[r] for r in item.source_refs]
    return out


def _proposed(body: ItemIn) -> gate.Proposed:
    return gate.Proposed(
        kind=body.kind,
        text=body.text,
        why=body.why or None,
        importance=body.importance,
        sensitivity=body.sensitivity,
        topic=body.topic,
        valid_from=body.valid_from,
        valid_to=body.valid_to,
    )


def _refused(exc: gate.Refused) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code)


def _state(exc: store.StateError) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, exc.code)


# --- memories -------------------------------------------------------------------


@router.get("/items")
def list_items(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[Status | None, Query(alias="status")] = None,
    kind: Kind | None = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[ItemOut]:
    """The caller's memories, newest first. Without a status filter, only
    live ones (active and suggested); older versions are in each memory's
    history."""
    query = select(MemoryItem).where(MemoryItem.owner_id == principal.user_id)
    if status_filter:
        query = query.where(MemoryItem.status == status_filter)
    else:
        query = query.where(MemoryItem.status.in_(store.LIVE))
    if kind:
        query = query.where(MemoryItem.kind == kind)
    rows = list(
        db.scalars(
            keyset_desc(query, MemoryItem.created_at, MemoryItem.id, cursor, limit)
        )
    )
    page = page_of(rows, limit, ItemOut)
    page["items"] = [_out(db, r) for r in rows[:limit]]
    return Page[ItemOut].model_validate(page)


@router.get("/search")
def search(
    principal: CurrentPrincipal,
    db: DbSession,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    include_suggested: bool = False,
    limit: Annotated[int, Query(ge=1, le=store.SEARCH_LIMIT)] = 20,
) -> list[ItemOut]:
    """Keyword search over the caller's memories (the blind index: matched
    by keyed word hashes, never plain text). Most matching words first."""
    statuses = store.LIVE if include_suggested else ("active",)
    rows = store.search(db, principal.user_id, q, statuses=statuses, limit=limit)
    return [_out(db, r) for r in rows]


@router.get("/items/{item_id}")
def get_item(item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession) -> ItemOut:
    """One memory."""
    item = db.scalar(
        select(MemoryItem).where(
            MemoryItem.id == item_id, MemoryItem.owner_id == principal.user_id
        )
    )
    if item is None:
        raise not_found()
    return _out(db, item)


@router.get("/items/{item_id}/history")
def history(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> HistoryOut:
    """Every version of a memory, oldest first, with its events."""
    try:
        versions = store.chain(db, principal.user_id, item_id)
    except store.NotFoundError:
        raise not_found() from None
    events = db.scalars(
        select(MemoryEvent)
        .where(
            MemoryEvent.owner_id == principal.user_id,
            MemoryEvent.item_id.in_([v.id for v in versions]),
        )
        .order_by(MemoryEvent.created_at, MemoryEvent.id)
    )
    return HistoryOut(
        versions=[_out(db, v) for v in versions],
        events=[EventOut.model_validate(e) for e in events],
    )


@router.post("/items", status_code=status.HTTP_201_CREATED)
def add_item(body: ItemIn, principal: CurrentPrincipal, db: DbSession) -> ItemOut:
    """The owner adds a memory in their own words: active at once."""
    try:
        item = store.add(
            db, principal.user_id, _proposed(body), "owner", who=principal.actor
        )
    except gate.Refused as exc:
        raise _refused(exc) from None
    return _out(db, item)


@router.put("/items/{item_id}")
def edit_item(
    item_id: uuid.UUID, body: ItemIn, principal: CurrentPrincipal, db: DbSession
) -> ItemOut:
    """Edit a memory: a new owner-edited version replaces it; the old one
    stays in its history."""
    try:
        item = store.supersede(
            db,
            principal.user_id,
            item_id,
            _proposed(body),
            "owner",
            who=principal.actor,
        )
    except store.NotFoundError:
        raise not_found() from None
    except store.StateError as exc:
        raise _state(exc) from None
    except gate.Refused as exc:
        raise _refused(exc) from None
    return _out(db, item)


@router.post("/items/{item_id}/accept")
def accept_item(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ItemOut:
    """Accept a suggested memory."""
    try:
        item = store.accept(db, principal.user_id, item_id, who=principal.actor)
    except store.NotFoundError:
        raise not_found() from None
    except store.StateError as exc:
        raise _state(exc) from None
    return _out(db, item)


def _forget(
    db: DbSession, principal: Principal, item_id: uuid.UUID, also_messages: bool
) -> ReceiptOut:
    try:
        receipt = store.forget(
            db,
            principal.user_id,
            item_id,
            who=principal.actor,
            delete_messages=also_messages,
        )
    except store.NotFoundError:
        raise not_found() from None
    return ReceiptOut.model_validate(receipt)


@router.post("/items/{item_id}/dismiss")
def dismiss_item(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ReceiptOut:
    """Dismiss a suggested memory: it is deleted, nothing else is. No
    passkey check: a suggestion was never part of what Jarvis knows."""
    item = db.scalar(
        select(MemoryItem).where(
            MemoryItem.id == item_id, MemoryItem.owner_id == principal.user_id
        )
    )
    if item is None:
        raise not_found()
    if item.status != "suggested" or item.supersedes_id is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{item.status}")
    return _forget(db, principal, item_id, False)


@router.post("/items/{item_id}/forget")
def forget_item(
    item_id: uuid.UUID,
    body: ForgetIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ReceiptOut:
    """Forget a memory and every version of it (and, if asked, the chat
    messages it came from). Irreversible: needs a recent passkey."""
    require_recent_auth(settings, principal)
    return _forget(db, principal, item_id, body.also_messages)


@router.post("/forget-all")
def forget_everything(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ReceiptOut:
    """Forget everything Jarvis remembers. Chat messages stay. Needs a
    recent passkey."""
    require_recent_auth(settings, principal)
    receipt = store.forget_all(db, principal.user_id, who=principal.actor)
    return ReceiptOut.model_validate(receipt)


@router.get("/export")
def export(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> Response:
    """Every memory as Markdown files in a zip. Needs a recent passkey."""
    require_recent_auth(settings, principal)
    data = store.export_zip(db, principal.user_id)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="memory.exported",
        target=Ref.of("user", principal.user_id),
        details={"bytes": len(data)},
    )
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="memory.zip"',
            "Cache-Control": "no-store",
        },
    )


# --- settings --------------------------------------------------------------------


@router.get("/settings")
def get_settings(principal: CurrentPrincipal, db: DbSession) -> SettingsOut:
    """The caller's memory switches."""
    return SettingsOut.model_validate(gate.settings_for(db, principal.user_id))


@router.patch("/settings")
def patch_settings(
    body: SettingsPatch, principal: CurrentPrincipal, db: DbSession
) -> SettingsOut:
    """Change memory switches. Audited (field names and the on/off value)."""
    row = db.get(MemorySettings, principal.user_id, with_for_update=True)
    if row is None:
        row = MemorySettings(owner_id=principal.user_id)
        db.add(row)
        db.flush()
        db.refresh(row)
    changed: dict[str, object] = {}
    for name in sorted(body.model_fields_set):
        value = getattr(body, name)
        if value is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{name}_null")
        if name == "topics_off":
            value = sorted(set(value))
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed[name] = value
            if name == "enabled" and value:
                # Only what is said from now on is extracted (#662).
                row.enabled_at = datetime.now(UTC)
    if changed:
        db.flush()
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="memory.settings",
            target=Ref.of("user", principal.user_id),
            details={"fields": sorted(changed), "enabled": row.enabled},
        )
        db.refresh(row)
    return SettingsOut.model_validate(row)
