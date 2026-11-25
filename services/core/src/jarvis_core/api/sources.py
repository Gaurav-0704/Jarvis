"""Source links for the app (#57): resolve provenance refs, owner-scoped.

``GET /sources?ref=message:<id>&ref=fact:<id>`` returns one entry per ref.
A ref that doesn't exist, is malformed, or belongs to another owner comes
back with ``link: null``: the app shows "source unavailable", and nothing
reveals whether another owner's id exists (rule 10).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from jarvis_core import sources
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal

router = APIRouter(
    prefix="/sources", tags=["sources"], dependencies=[Depends(require_principal)]
)

MAX_REFS = 50


class SourceOut(BaseModel):
    """Where a source ref points. ``link`` is null when it can't be shown."""

    ref: str
    kind: str | None = None
    link: str | None = None
    created_at: datetime | None = None


def links(
    db: Session, owner_id: uuid.UUID, refs: Iterable[str]
) -> dict[str, SourceOut]:
    """Every ref mapped to its link (or an unavailable entry)."""
    wanted = list(dict.fromkeys(refs))
    found = sources.resolve_many(db, owner_id, wanted)
    out = {}
    for ref in wanted:
        hit = found.get(ref)
        out[ref] = (
            SourceOut(ref=ref, kind=hit.kind, link=hit.link, created_at=hit.created_at)
            if hit
            else SourceOut(ref=ref)
        )
    return out


@router.get("")
def resolve_sources(
    principal: CurrentPrincipal,
    db: DbSession,
    ref: Annotated[list[str], Query(max_length=MAX_REFS)],
) -> list[SourceOut]:
    """Links for up to 50 source refs, in the order given."""
    clean = [r[:80] for r in ref]
    found = links(db, principal.user_id, clean)
    return [found[r] for r in dict.fromkeys(clean)]
