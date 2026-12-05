"""Gmail connection endpoints (#161, #164) and the owner's view of one email.

All behind a session (rule 13). Google's redirect never reaches these
routes: it lands on the app's static callback page, which posts the code
and state here with the owner's session and proof.

Routes that call Google end the request's own transaction first (the
principal lookup opened it), so no transaction is open during the call.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import require_recent_auth
from jarvis_core.db.models import (
    DeletionReceipt,
    EmailItem,
    EmailMessage,
    GoogleConnection,
)
from jarvis_core.google import oauth
from jarvis_core.google.client import GoogleClient
from jarvis_core.google.connection import NotConnectedError
from jarvis_core.google.disconnect import disconnect
from jarvis_guardian import egress

router = APIRouter(
    prefix="/google", tags=["google"], dependencies=[Depends(require_principal)]
)
email_router = APIRouter(
    prefix="/email", tags=["email"], dependencies=[Depends(require_principal)]
)

_ERRORS = {
    "google_not_configured": status.HTTP_409_CONFLICT,
    "other_account_connected": status.HTTP_409_CONFLICT,
    "connect_in_progress": status.HTTP_409_CONFLICT,
    "google_unavailable": status.HTTP_502_BAD_GATEWAY,
}


def _factory(request: Request) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    return factory


def _client(request: Request) -> GoogleClient:
    client: GoogleClient = request.app.state.google_client
    return client


class ReceiptOut(BaseModel):
    """A deletion receipt: counts and codes only."""

    id: uuid.UUID
    created_at: datetime
    counts: dict[str, int]
    revocation: str
    audit_seq: int
    audit_hash: str

    @classmethod
    def of(cls, row: DeletionReceipt) -> ReceiptOut:
        """From the stored row."""
        return cls(
            id=row.id,
            created_at=row.created_at,
            counts=dict(row.counts),
            revocation=row.revocation,
            audit_seq=row.audit_seq,
            audit_hash=row.audit_hash,
        )


class GoogleStatusOut(BaseModel):
    """What Settings shows about Google."""

    configured: bool
    connected: bool
    status: str | None = None
    account: str | None = None
    last_sync_at: datetime | None = None
    last_sync_outcome: str | None = None
    emails: int = 0
    open_items: int = 0
    receipts: list[ReceiptOut] = []


@router.get("")
def google_status(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> GoogleStatusOut:
    """Connection status, counts and the latest deletion receipts."""
    owner = principal.user_id
    receipts = [
        ReceiptOut.of(r)
        for r in db.scalars(
            select(DeletionReceipt)
            .where(DeletionReceipt.owner_id == owner)
            .order_by(DeletionReceipt.created_at.desc())
            .limit(5)
        )
    ]
    row = db.scalar(select(GoogleConnection).where(GoogleConnection.owner_id == owner))
    if row is None:
        return GoogleStatusOut(
            configured=settings.google_configured(), connected=False, receipts=receipts
        )

    def count(model: type, *where: Any) -> int:
        return int(
            db.scalar(select(func.count()).select_from(model).where(*where)) or 0
        )

    return GoogleStatusOut(
        configured=settings.google_configured(),
        connected=True,
        status=row.status,
        account=row.account_email,
        last_sync_at=row.last_sync_at,
        last_sync_outcome=row.last_sync_outcome,
        emails=count(EmailMessage, EmailMessage.owner_id == owner),
        open_items=count(
            EmailItem, EmailItem.owner_id == owner, EmailItem.status == "open"
        ),
        receipts=receipts,
    )


class ConnectOut(BaseModel):
    """Where to send the browser."""

    authorization_url: str


@router.post("/connect")
def google_connect(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ConnectOut:
    """Start connecting Gmail read-only. Needs a recent passkey proof:
    a stolen session token alone can't hand the inbox to another account."""
    require_recent_auth(settings, principal)
    try:
        url = oauth.start(
            db,
            settings,
            owner_id=principal.user_id,
            session_id=principal.session_id,
            actor=principal.actor,
        )
    except oauth.ConnectError as exc:
        raise HTTPException(_ERRORS.get(exc.code, 400), exc.code) from None
    return ConnectOut(authorization_url=url)


Code = Annotated[str, StringConstraints(min_length=10, max_length=1024)]
State = Annotated[str, StringConstraints(min_length=43, max_length=43)]


class CallbackIn(BaseModel):
    """What Google put on the app's callback URL."""

    code: Code
    state: State


class ConnectedOut(BaseModel):
    """A finished connection."""

    connected: bool
    account: str
    reconnected: bool


@router.post("/callback")
def google_callback(
    body: CallbackIn,
    request: Request,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ConnectedOut:
    """Finish connecting: a recent passkey proof again (the state is not
    spent if it's missing, so the app can step up and retry), state checked
    against this owner and session, code exchanged, grant checked to be
    exactly gmail.readonly."""
    require_recent_auth(settings, principal)
    db.commit()  # end the principal's transaction before calling Google
    try:
        with egress.acting_for(principal.user_id):
            done = oauth.finish(
                _factory(request),
                settings,
                _client(request),
                owner_id=principal.user_id,
                session_id=principal.session_id,
                actor=principal.actor,
                code=body.code,
                state=body.state,
            )
    except oauth.ConnectError as exc:
        raise HTTPException(_ERRORS.get(exc.code, 400), exc.code) from None
    return ConnectedOut(
        connected=True, account=done.account_email, reconnected=done.reconnected
    )


@router.post("/disconnect")
def google_disconnect(
    request: Request,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ReceiptOut:
    """Disconnect = delete: revoke the grant, delete everything synced from
    Google, and return the receipt. No step-up: stopping access must be easy."""
    db.commit()  # no transaction open during the revocation call
    try:
        receipt = disconnect(
            _factory(request),
            settings,
            _client(request),
            owner_id=principal.user_id,
            actor=principal.actor,
        )
    except NotConnectedError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_connected") from None
    return ReceiptOut.of(receipt)


class EmailItemOut(BaseModel):
    """One typed item the reader found."""

    id: uuid.UUID
    kind: str
    on_date: str | None
    at_time: str | None
    amount: Decimal | None
    currency: str | None
    status: str


class EmailOut(BaseModel):
    """The owner's own view of one synced email: the visible text only."""

    id: uuid.UUID
    received_at: datetime
    sender: str
    subject: str
    body: str
    flags: list[str]
    read_status: str
    items: list[EmailItemOut]


@email_router.get("/{email_id}")
def get_email(
    email_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> EmailOut:
    """One email, as the owner would see it. Another owner's id is a 404."""
    row = db.get(EmailMessage, email_id)
    if row is None or row.owner_id != principal.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    items = db.scalars(
        select(EmailItem)
        .where(EmailItem.owner_id == principal.user_id, EmailItem.email_id == row.id)
        .order_by(EmailItem.created_at)
    ).all()
    return EmailOut(
        id=row.id,
        received_at=row.received_at,
        sender=row.sender,
        subject=row.subject,
        body=row.body,
        flags=list(row.flags),
        read_status=row.read_status,
        items=[
            EmailItemOut(
                id=i.id,
                kind=i.kind,
                on_date=i.on_date.isoformat() if i.on_date else None,
                at_time=i.at_time,
                amount=i.amount,
                currency=i.currency,
                status=i.status,
            )
            for i in items
        ],
    )
