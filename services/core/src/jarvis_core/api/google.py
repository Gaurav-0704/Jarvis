"""Gmail connection endpoints (#161, #164) and the owner's view of one email.

All behind a session (rule 13). Google's redirect never reaches these
routes: it lands on the app's static callback page, which posts the code
and state here with the owner's session and proof.

Routes that call Google end the request's own transaction first (the
principal lookup opened it), so no transaction is open during the call.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from email.utils import getaddresses
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import approvals, audit
from jarvis_core.actions import parse_payload
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import require_recent_auth
from jarvis_core.daily import short_domain
from jarvis_core.db.models import (
    Approval,
    DeletionReceipt,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    UserSettings,
)
from jarvis_core.google import check as email_check
from jarvis_core.google import oauth
from jarvis_core.google.client import GoogleClient
from jarvis_core.google.connection import (
    CALENDAR_APP,
    GMAIL_COMPOSE,
    NotConnectedError,
    mark_needs_reconnect,
    requested_scope,
)
from jarvis_core.google.disconnect import DisconnectBusyError, disconnect
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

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
    drafts_enabled: bool = False
    calendar_enabled: bool = False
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
        drafts_enabled=GMAIL_COMPOSE in row.scope.split(),
        calendar_enabled=CALENDAR_APP in row.scope.split(),
        receipts=receipts,
    )


class ConnectOut(BaseModel):
    """Where to send the browser."""

    authorization_url: str


class ConnectIn(BaseModel):
    """What the owner allows besides reading (slice 4, ADR 0022 D6)."""

    drafts: bool = False
    calendar: bool = False


@router.post("/connect")
def google_connect(
    request: Request,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
    body: ConnectIn | None = None,
) -> ConnectOut:
    """Start connecting (or changing what's allowed). Needs a recent passkey
    proof: a stolen session token alone can't hand the inbox to another
    account. Asking for *less* than the current grant first revokes it, so
    the wider grant can't live on (Google's revocation ends the whole grant;
    the connection then waits for the new consent)."""
    require_recent_auth(settings, principal)
    choice = body or ConnectIn()
    wanted = requested_scope(drafts=choice.drafts, calendar=choice.calendar)
    current = db.scalar(
        select(GoogleConnection).where(GoogleConnection.owner_id == principal.user_id)
    )
    narrowing = current is not None and bool(
        set(current.scope.split()) - set(wanted.split())
    )
    if current is not None and narrowing:
        refresh, connection_id = current.refresh_token, current.id
        db.commit()  # no transaction open during the revocation
        with egress.acting_for(principal.user_id):
            revoked = _client(request).revoke(refresh)
        if not revoked:
            # Never pretend a wider grant is gone (S4-3): nothing changes.
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "revoke_failed")
        mark_needs_reconnect(
            _factory(request),
            principal.user_id,
            connection_id,
            reason="narrowed",
            notify=None,
            now=datetime.now(UTC),
        )
    try:
        url = oauth.start(
            db,
            settings,
            owner_id=principal.user_id,
            session_id=principal.session_id,
            actor=principal.actor,
            scope=wanted,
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
    except DisconnectBusyError:
        # Reconnects kept racing in; nothing was deleted (#189).
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "disconnect_busy",
            headers={"Retry-After": "5"},
        ) from None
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


# --- proposals from the email view (slice 4, ADR 0022 D7) ---------------------------


def _connection_scopes(db: Session, owner_id: uuid.UUID) -> set[str]:
    row = db.scalar(
        select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
    )
    return (
        set(row.scope.split()) if row is not None and row.status == "active" else set()
    )


def _held_connection_scopes(db: Session, owner_id: uuid.UUID) -> set[str]:
    """``_connection_scopes``, with the connection row share-locked until the
    transaction ends, so a disconnect can't run in between (#507)."""
    row = db.scalar(
        select(GoogleConnection)
        .where(GoogleConnection.owner_id == owner_id)
        .with_for_update(read=True)
    )
    return (
        set(row.scope.split()) if row is not None and row.status == "active" else set()
    )


CALENDAR_KIND = "calendar.event.create"
_HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


class ProposalOut(BaseModel):
    """The pending approval the owner now signs or rejects."""

    approval_id: uuid.UUID


class ReplyDraftIn(BaseModel):
    """The reply, in the owner's own words (no model writes it)."""

    body: Annotated[str, StringConstraints(min_length=1, max_length=10_000)]


@email_router.post("/{email_id}/reply-draft")
def propose_reply_draft(
    email_id: uuid.UUID, body: ReplyDraftIn, principal: CurrentPrincipal, db: DbSession
) -> ProposalOut:
    """Propose a Gmail draft replying to this email. The text is the
    owner's; addressing and subject come from the stored email, by code.
    Nothing is created until the owner approves with a passkey."""
    row = db.get(EmailMessage, email_id)
    if row is None or row.owner_id != principal.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if GMAIL_COMPOSE not in _connection_scopes(db, principal.user_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "drafts_not_enabled")
    address = getaddresses([row.sender])[0][1] if row.sender else ""
    subject = row.subject or ""
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}".strip()
    try:
        proposal = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="email.draft.create",
            payload={
                "to": address,
                "subject": subject[:200] or "Re:",
                "body": body.body,
                "thread_id": row.thread_id,
                "in_reply_to": row.message_id,
            },
            summary="Create a Gmail draft reply (not sent)",
            target=f"Draft to {address}",
            source_ref=f"email:{row.id}",
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.code) from None
    return ProposalOut(approval_id=proposal.id)


class EventIn(BaseModel):
    """How long the event lasts."""

    duration_minutes: int = Field(default=60, ge=5, le=720)


@email_router.post("/items/{item_id}/propose-event")
def propose_event(
    item_id: uuid.UUID, body: EventIn, principal: CurrentPrincipal, db: DbSession
) -> ProposalOut:
    """Propose an event on the assistant's own calendar from a meeting the
    inbox reader found. The title is written by code from typed fields only
    (ADR 0014); no attendees.

    One waiting proposal per item (#373). Every check runs and the payload
    is built first; a waiting proposal with the same canonical payload is
    returned as it is. A waiting one that differs (another duration, zone,
    re-read time) is superseded: marked expired, audited, never runnable.
    The item row is locked, so two quick taps can't both pass.

    The Google connection is held first (a share lock, the order every
    path takes): a disconnect in progress makes this wait, then finds the
    item gone; one that starts later waits for this proposal (#507)."""
    scopes = _held_connection_scopes(db, principal.user_id)
    item = db.get(EmailItem, item_id, with_for_update=True)
    if item is None or item.owner_id != principal.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if item.status != "open":  # closed by the owner (#160): nothing to propose
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{item.status}")
    if item.kind != "meeting" or item.on_date is None or item.at_time is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "needs_meeting_time")
    if CALENDAR_APP not in scopes:
        raise HTTPException(status.HTTP_409_CONFLICT, "calendar_not_enabled")
    email = db.get(EmailMessage, item.email_id)
    zone_name = (
        db.scalar(
            select(UserSettings.time_zone).where(
                UserSettings.owner_id == principal.user_id
            )
        )
        or "UTC"
    )
    if not _HHMM.fullmatch(item.at_time):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_time")
    hours, minutes = (int(p) for p in item.at_time.split(":"))
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError):
        # Refuse rather than quietly propose the event in UTC (#242): the
        # owner fixes the zone in settings and proposes again.
        raise HTTPException(status.HTTP_409_CONFLICT, "unknown_time_zone") from None
    start = datetime.combine(item.on_date, time(hours, minutes), zone)
    source = short_domain(email.sender_domain) if email is not None else "email"
    title = f"Meeting ({source})"
    payload = {
        "title": title,
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=body.duration_minutes)).isoformat(),
        "time_zone": zone_name,
    }
    source_ref = f"email_item:{item.id}"
    try:
        wanted = approvals.payload_hash(
            approvals.canonical_payload(
                parse_payload(CALENDAR_KIND, payload).model_dump(mode="json")
            )
        )
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid_payload") from None
    waiting = db.scalars(
        select(Approval)
        .where(
            Approval.owner_id == principal.user_id,
            Approval.action == CALENDAR_KIND,
            Approval.source_ref == source_ref,
            Approval.status == "pending",
            or_(Approval.expires_at.is_(None), Approval.expires_at > func.now()),
        )
        .order_by(Approval.created_at.desc())
        .with_for_update()
    ).all()
    same = next((a for a in waiting if a.payload_hash == wanted), None)
    if same is not None:
        return ProposalOut(approval_id=same.id)
    try:
        proposal = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="calendar.event.create",
            payload=payload,
            summary=f"Add to your assistant's calendar: {title}",
            target="Assistant calendar",
            source_ref=source_ref,
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.code) from None
    now = datetime.now(UTC)
    for old in waiting:
        old.status = "expired"
        old.decided_at = now
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="approval.superseded",
            target=Ref.of("approval", old.id),
            details={"by": Ref.of("approval", proposal.id)},
        )
    return ProposalOut(approval_id=proposal.id)


# --- the owner closes an email item (#160) -----------------------------------------

_ITEM_MOVES: dict[str, str] = {"done": "done", "dismiss": "dismissed"}


def _close_item(
    action: Literal["done", "dismiss"],
    item_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
) -> EmailItemOut:
    """Move an open email item to done or dismissed and record it, by code
    (rule 5). Only open items move; another owner's id is a 404 (rule 10).
    The same move again (a lost response, another device) returns the item
    as it is and records nothing; the other move on a closed item is a 409.

    The checklist, brief and nudges read only open items, so it drops out
    of the next one; a checklist already built reads the live status.
    Proposals still waiting for this item (an event on the assistant's
    calendar) are superseded: marked expired, audited, never runnable."""
    item = db.get(EmailItem, item_id, with_for_update=True)
    if item is None or item.owner_id != principal.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    target = _ITEM_MOVES[action]
    if item.status != "open" and item.status != target:
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{item.status}")
    if item.status == "open":
        item.status = target
        db.flush()
        item_ref = Ref.of("email_item", item.id)
        # Lock order (#588): the waiting Approval rows first, then the
        # owner's audit lock, as approve and reject do. Superseding takes the
        # rows before any audit entry here; the other order can deadlock.
        _supersede_waiting(db, principal, f"email_item:{item.id}", item_ref)
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=f"email_item.{action}",
            target=item_ref,
            details={"from": "open", "to": item.status, "kind": item.kind},
        )
    return EmailItemOut(
        id=item.id,
        kind=item.kind,
        on_date=item.on_date.isoformat() if item.on_date else None,
        at_time=item.at_time,
        amount=item.amount,
        currency=item.currency,
        status=item.status,
    )


def _supersede_waiting(
    db: Session, principal: CurrentPrincipal, source_ref: str, by: Ref
) -> None:
    """Expire the owner's proposals still waiting on ``source_ref``, each
    audited as ``approval.superseded`` (as in ``propose_event``)."""
    waiting = db.scalars(
        select(Approval)
        .where(
            Approval.owner_id == principal.user_id,
            Approval.source_ref == source_ref,
            Approval.status == "pending",
        )
        .with_for_update()
    ).all()
    now = datetime.now(UTC)
    for old in waiting:
        old.status = "expired"
        old.decided_at = now
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="approval.superseded",
            target=Ref.of("approval", old.id),
            details={"by": by},
        )


@email_router.post("/items/{item_id}/done")
def mark_item_done(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> EmailItemOut:
    """The owner handled this item (paid the bill, met the deadline)."""
    return _close_item("done", item_id, principal, db)


@email_router.post("/items/{item_id}/dismiss")
def dismiss_item(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> EmailItemOut:
    """The owner doesn't want this item on the checklist."""
    return _close_item("dismiss", item_id, principal, db)


class EmailCheckOut(BaseModel):
    """What an email check on app open did (#349)."""

    result: email_check.CheckResult | Literal["idle"]
    checking: bool


@router.post("/check")
def google_check(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> EmailCheckOut:
    """The app came to the foreground: check this owner's email now (#349).
    At most once every 2 minutes; never a second sync or read while one is
    queued or running. Audited as ``email.check.requested``."""
    result = email_check.request_check(
        db,
        settings,
        principal.user_id,
        actor=principal.actor,
        now=datetime.now(UTC),
    )
    return EmailCheckOut(
        result=result,
        checking=email_check.checking(db, principal.user_id),
    )


@router.get("/check")
def google_check_status(principal: CurrentPrincipal, db: DbSession) -> EmailCheckOut:
    """Whether a check is still running, for the app's "Checking email…"."""
    busy = email_check.checking(db, principal.user_id)
    return EmailCheckOut(result="checking" if busy else "idle", checking=busy)
