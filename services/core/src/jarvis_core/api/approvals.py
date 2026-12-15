"""Approvals (Phase 1 #28; signed approvals from Phase 3 slice 4, ADR 0022).
Protected path (rule 11).

Approving is a passkey assertion over the exact proposal (two calls, like
step-up); rejecting needs a session only. There is deliberately **no**
execute endpoint: approving queues the ``execute`` job, and the executor is
the only component that runs the action, after verifying the signature
again (rule 1).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select

from jarvis_core import approvals
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.api.sources import links
from jarvis_core.api.tasks import VerificationOut, verification_out
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import Approval, Verification

router = APIRouter(
    prefix="/approvals", tags=["approvals"], dependencies=[Depends(require_principal)]
)

ApprovalStatus = Literal["pending", "approved", "rejected", "expired"]
_FIELDS = (
    "id",
    "task_id",
    "action",
    "target",
    "summary",
    "risk",
    "status",
    "created_at",
    "expires_at",
    "decided_at",
    "source_ref",
    "mode",
    "exec_status",
    "exec_error",
)
_ERRORS = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "not_pending": status.HTTP_409_CONFLICT,
    "expired": status.HTTP_409_CONFLICT,
    "not_executable": status.HTTP_409_CONFLICT,
    "not_reproposable": status.HTTP_409_CONFLICT,
}


class ApprovalOut(BaseModel):
    """What would happen, to what, and how risky it is. ``payload`` is the
    exact request the executor would send (the diff the owner approves)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    payload: dict[str, Any] | None = None
    source_ref: str | None = None
    # "standing" approvals (ADR 0038) never go to the executor.
    mode: Literal["once", "standing"] = "once"
    exec_status: str = "none"
    exec_error: str | None = None
    executable: bool = False
    task_id: uuid.UUID | None
    action: str
    target: str
    summary: str
    risk: Literal["low", "medium", "high"]
    status: ApprovalStatus
    created_at: datetime
    expires_at: datetime | None
    decided_at: datetime | None
    # The verifier result for the proposal that made this approval (Phase 12
    # D4), read-only; null when it wasn't verified. Shown on the card, never
    # part of what the passkey signs.
    verification: VerificationOut | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_row(cls, value: Any) -> Any:
        if isinstance(value, Approval):
            data = {k: getattr(value, k) for k in _FIELDS}
            data["payload"] = json.loads(value.payload) if value.payload else None
            data["executable"] = value.payload is not None and value.nonce is not None
            return data
        return value


@router.get("")
def list_approvals(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[ApprovalOut]:
    """The caller's approvals, newest first. Pending approvals shown here
    count as opened: they're marked seen, which stops push reminders (#32)."""
    stmt = select(Approval).where(Approval.owner_id == principal.user_id)
    if status_filter:
        stmt = stmt.where(Approval.status == status_filter)
    rows = list(
        db.scalars(keyset_desc(stmt, Approval.created_at, Approval.id, cursor, limit))
    )
    shown = rows[:limit]
    now = datetime.now(UTC)
    for row in shown:
        if row.status == "pending" and row.seen_at is None:
            row.seen_at = now
    db.flush()
    page = Page[ApprovalOut].model_validate(page_of(rows, limit, ApprovalOut))
    return _with_verifications(db, principal.user_id, shown, page)


@router.get("/{approval_id}")
def get_approval(
    approval_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ApprovalOut:
    """One approval. Opening it marks it seen, which stops push reminders
    (#32); that is the only thing a read changes."""
    row = db.scalar(
        select(Approval).where(
            Approval.id == approval_id, Approval.owner_id == principal.user_id
        )
    )
    if row is None:
        raise not_found()
    if row.seen_at is None:
        row.seen_at = datetime.now(UTC)
        db.flush()
    return _one(db, principal.user_id, row)


def _with_verifications(
    db: DbSession, owner_id: uuid.UUID, rows: list[Approval], page: Page[ApprovalOut]
) -> Page[ApprovalOut]:
    """Fill in each approval's verification (Phase 12 D4): one query, and
    only the caller's own verifications (the key is the same owner's too)."""
    wanted = {r.id: r.verification_id for r in rows if r.verification_id is not None}
    if not wanted:
        return page
    found = {
        v.id: v
        for v in db.scalars(
            select(Verification).where(
                Verification.owner_id == owner_id,
                Verification.id.in_(set(wanted.values())),
            )
        )
    }
    cited = links(
        db,
        owner_id,
        (s for v in found.values() for c in v.claims for s in c["sources"]),
    )
    for item in page.items:
        vid = wanted.get(item.id)
        v = found.get(vid) if vid is not None else None
        if v is not None:
            item.verification = verification_out(v, cited)
    return page


def _one(db: DbSession, owner_id: uuid.UUID, row: Approval) -> ApprovalOut:
    page = Page[ApprovalOut](items=[ApprovalOut.model_validate(row)], next_cursor=None)
    return _with_verifications(db, owner_id, [row], page).items[0]


def _fail(exc: approvals.ApprovalError) -> HTTPException:
    return HTTPException(_ERRORS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.code)


class ApproveOptionsOut(BaseModel):
    """A passkey challenge over this exact proposal."""

    challenge_id: uuid.UUID
    options: dict[str, Any]
    # What the challenge covers: the app checks it is what it showed the
    # owner before asking for the passkey.
    payload: dict[str, Any]


@router.post("/{approval_id}/approve/options")
def approve_options(
    approval_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApproveOptionsOut:
    """Start approving: the challenge is a hash of the proposal (ADR 0022)."""
    try:
        cid, options = approvals.approve_options(db, settings, principal, approval_id)
    except approvals.ApprovalError as exc:
        db.commit()  # an expiry found here is kept
        raise _fail(exc) from None
    row = db.get(Approval, approval_id)
    payload = json.loads(row.payload) if row is not None and row.payload else {}
    return ApproveOptionsOut(
        challenge_id=cid, options=json.loads(options), payload=payload
    )


class ApproveIn(BaseModel):
    """The passkey assertion."""

    challenge_id: uuid.UUID
    credential: dict[str, Any]


@router.post("/{approval_id}/approve/verify")
def approve_verify(
    approval_id: uuid.UUID,
    body: ApproveIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Finish approving. The executor runs it next, after checking the
    signature again."""
    try:
        row = approvals.approve_verify(
            db,
            settings,
            principal,
            approval_id=approval_id,
            challenge_id=body.challenge_id,
            credential=body.credential,
        )
    except approvals.ApprovalError as exc:
        # Keep what happened before the refusal: the spent challenge (no
        # second try with it), the failed-assertion audit entry, an expiry.
        db.commit()
        raise _fail(exc) from None
    return _one(db, principal.user_id, row)


@router.post("/{approval_id}/reject")
def reject_approval(
    approval_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ApprovalOut:
    """Say no. No passkey needed."""
    try:
        row = approvals.reject(db, principal, approval_id)
    except approvals.ApprovalError as exc:
        db.commit()  # an expiry found here is kept
        raise _fail(exc) from None
    return _one(db, principal.user_id, row)


@router.post("/{approval_id}/propose-again")
def propose_again(
    approval_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ApprovalOut:
    """A new proposal for an action "Stop all outbound" or the kill switch
    refused (#370). It needs its own passkey approval; the refused one stays
    refused and is never retried."""
    try:
        row = approvals.propose_again(db, principal, approval_id)
    except approvals.ApprovalError as exc:
        raise _fail(exc) from None
    return _one(db, principal.user_id, row)
