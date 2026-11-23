"""Shared paging, validation and lookup helpers for the app APIs."""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Generic, TypeVar

from fastapi import HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import Select, and_, or_
from sqlalchemy.orm import InstrumentedAttribute

T = TypeVar("T")

Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=200)]

# Single-line text (titles): no control characters at all.
Title = Annotated[
    str, Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
]
# Multi-line text (message bodies): newlines and tabs allowed, other controls not.
Body = Annotated[
    str,
    Field(
        min_length=1, max_length=8000, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+$"
    ),
]


class Page(BaseModel, Generic[T]):  # noqa: UP046 (pydantic generic)
    """One page of results, newest first, with an opaque cursor for the next."""

    items: list[T]
    next_cursor: str | None = None


def encode_cursor(ts: datetime, row_id: uuid.UUID) -> str:
    """Opaque keyset cursor for (timestamp, id)."""
    raw = json.dumps([ts.isoformat(), str(row_id)]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Parse a cursor from :func:`encode_cursor`; 400 if it's malformed."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        ts, row_id = json.loads(raw)
        return datetime.fromisoformat(ts), uuid.UUID(row_id)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_cursor") from exc


def keyset_desc(
    stmt: Select[Any],
    ts_col: InstrumentedAttribute[datetime],
    id_col: InstrumentedAttribute[uuid.UUID],
    cursor: str | None,
    limit: int,
) -> Select[Any]:
    """Order newest first and continue after ``cursor``; fetch one extra row."""
    if cursor:
        ts, row_id = decode_cursor(cursor)
        stmt = stmt.where(or_(ts_col < ts, and_(ts_col == ts, id_col < row_id)))
    return stmt.order_by(ts_col.desc(), id_col.desc()).limit(limit + 1)


def page_of(rows: list[Any], limit: int, out: type[BaseModel]) -> dict[str, Any]:
    """Build a page from ``limit + 1`` fetched rows (``created_at``, ``id``)."""
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = encode_cursor(rows[-1].created_at, rows[-1].id) if more and rows else None
    return {"items": [out.model_validate(r) for r in rows], "next_cursor": nxt}


def not_found() -> HTTPException:
    """404 for rows that don't exist *or* belong to another owner (no oracle)."""
    return HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
