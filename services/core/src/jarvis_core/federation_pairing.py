"""Pairing (Phase 10 slice 3, ADR 0034 decision 4; D3, D5, D10, D12).

Inviter (A):
* ``POST /federation/invites`` (step-up): a one-time invite. Creating it is
  A's passkey-backed consent to give A's *public* keys to whoever holds the
  code (rule 1); nothing else of A's leaves at this step.
* ``POST /federation/pair`` (public, on the federation host only): the one
  pre-pairing route, authenticated by the invite code (lookup plus an HMAC of
  the exact body, ``X-Pair-MAC``). Two steps: **commit** (the redeemer's
  keys, handle, origin, chosen name and ``H(nB)``; the answer is A's keys,
  handle and ``nA``) and **reveal** (``nB``, checked against ``H(nB)``).
  **Every refusal is the same 400 body and takes at least
  :data:`REFUSAL_FLOOR` seconds**, and an unknown lookup still does the HMAC
  work (unless the global cap below refuses it first, which only saves a few
  microseconds under the floor), so neither the answer nor its timing tells
  whether an invite exists, is used, or was guessed nearly right.
* Limits (#354): each caller has its own rate limit. The route's global cap
  counts only requests whose lookup names no live invite, so a flood can't
  block a real pairing; over it, the refusal is the same 400. Wrong MACs end
  an invite only at :data:`MAX_ATTEMPTS`, more than one caller can send in
  an invite's life, so a stranger can't end it either.
* ``POST /federation/pairings/{id}/confirm``: A's owner types the number B's
  owner read to them (3 wrong tries end the pairing). A right number makes a
  ``federation.accept`` proposal; its passkey approval sends ``pair_accept``.

Redeemer (B): ``POST /federation/pairings`` makes a ``federation.pair``
proposal from an invite string; its passkey approval runs the exchange in
the executor, and B's app then shows the number.

Both: ``GET /federation/pairings``, ``GET /federation/peers``, level changes
(raising needs step-up), unpairing (a session is enough: saying no must be
easy), and key rotation.
"""

from __future__ import annotations

import base64
import hmac
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from jarvis_core import approvals, audit
from jarvis_core.actions import FEDERATION_LEVELS, peer_name
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.ratelimit import FEDERATION_PAIR, RateLimiter, rate_limited
from jarvis_core.auth.service import require_recent_auth
from jarvis_core.db.models import FederationInvite, FederationPeer
from jarvis_core.federation import ensure_identity, identity_for, on_federation_host
from jarvis_core.settings import Settings
from jarvis_federation.card import check_origin
from jarvis_federation.envelope import new_handle
from jarvis_federation.keys import IdentityError, PublicIdentity
from jarvis_federation.pairing import (
    Invite,
    InviteError,
    commitment,
    compact_fingerprint,
    invite_key,
    lookup_hash,
    mac_matches,
    new_code,
    new_nonce,
    parse_invite,
    shown_fingerprint,
    verification_number,
)

INVITE_TTL = timedelta(minutes=10)
PENDING_TTL = timedelta(minutes=10)
# Wrong MACs per invite (#354). One caller can send at most 10 requests in
# the 10 minutes an invite lives (the per-caller limit), so ending it takes
# at least ten callers. The secret is 8 letters of 30 (~6.6e11 codes): 100
# guesses succeed about once in 6.6 billion invites.
MAX_ATTEMPTS = 100
MAX_NUMBER_ATTEMPTS = 3  # wrong numbers per pending pairing
REFUSAL_FLOOR = 0.25  # seconds: every refusal of the pairing route takes this long
MAX_PAIR_BODY = 4096
PAIR_PATH = "/federation/pair"
REFUSED = {"error": "refused"}
TAILNET_SUFFIX = ".ts.net"
# Open approvals that name a peer and end when it is unpaired: the standing
# free/busy answer (slice 4c) and the meeting proposals (slice 4d).
PEER_ACTIONS = (
    "federation.freebusy_answer",
    "federation.meeting_request",
    "federation.meeting_accept",
    "federation.meeting_decline",
    "federation.list_change",
    "federation.list_apply",
)
LIST_ACTIONS = ("federation.list_change", "federation.list_apply")

public_router = APIRouter()
router = APIRouter(dependencies=[Depends(require_principal)])


# --- origins -------------------------------------------------------------------


def peer_origin_problem(origin: str, own_origin: str | None) -> str | None:
    """Why a peer origin is refused, or None. ``https`` on 443 only, and
    never this instance or a name on its own tailnet (the sidecar's proxy
    would reach the owner's own devices)."""
    try:
        normal = check_origin(origin)
    except ValueError:
        return "bad_origin"
    host = urlsplit(normal).hostname or ""
    own = (urlsplit(own_origin).hostname or "") if own_origin else ""
    if own and host == own:
        return "own_instance"
    if own.endswith(TAILNET_SUFFIX) and own.count(".") >= 2:
        domain = own.split(".", 1)[1]
        if host == domain or host.endswith("." + domain):
            return "own_tailnet"
    return None


# --- the inviter ---------------------------------------------------------------


def create_invite(
    db: Session, settings: Settings, owner_id: uuid.UUID, now: datetime
) -> str:
    """A new invite string. The caller has checked the step-up."""
    if settings.federation_origin is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "federation_off")
    identity = ensure_identity(db, owner_id)
    lookup, secret = new_code()
    invite = FederationInvite(
        owner_id=owner_id,
        lookup_hash=lookup_hash(lookup),
        key=base64.b64encode(invite_key(secret)).decode(),
        status="open",
        attempts=0,
        expires_at=now + INVITE_TTL,
    )
    db.add(invite)
    db.flush()
    audit.append(
        db,
        owner_id=owner_id,
        actor=f"user:{owner_id}",
        action="federation.invite.created",
        target=f"federation_invite:{invite.id}",
        details={},
    )
    host = urlsplit(settings.federation_origin).hostname or ""
    fp = compact_fingerprint(identity.public.fingerprint)
    return Invite(host, fp, lookup, secret).to_string()


class _Refuse(Exception):  # noqa: N818
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _unb64(value: object, size: int) -> bytes:
    if not isinstance(value, str):
        raise _Refuse("malformed")
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise _Refuse("malformed") from None
    if len(raw) != size:
        raise _Refuse("malformed")
    return raw


def _invite_for(db: Session, lookup: object) -> FederationInvite | None:
    if not isinstance(lookup, str) or len(lookup) != 4:
        return None
    return db.scalar(
        select(FederationInvite)
        .where(FederationInvite.lookup_hash == lookup_hash(lookup.upper()))
        # A row locked by a redeem in progress is treated as missing: no
        # waiting on the lock, so the timing doesn't say it exists.
        .with_for_update(skip_locked=True)
    )


def _live_lookup(db: Session, lookup: object) -> bool:
    """Whether ``lookup`` names an invite that has not ended (so its key is
    still set), without taking its lock: a row another request holds is
    still live, so it must not fall under the global cap (#354 review)."""
    if not isinstance(lookup, str) or len(lookup) != 4:
        return False
    found = db.scalar(
        select(FederationInvite.id).where(
            FederationInvite.lookup_hash == lookup_hash(lookup.upper()),
            # Not the sealed key column (ADR 0009): end() clears the key
            # and sets "ended" together, so this is the same test.
            FederationInvite.status != "ended",
        )
    )
    return found is not None


def _check_mac(
    db: Session, invite: FederationInvite | None, raw: bytes, mac: str, now: datetime
) -> bytes:
    """The invite's key if ``mac`` is right. A missing invite still does the
    HMAC work (on a throwaway key), so timing doesn't say it was missing. A
    wrong MAC counts against the invite; the :data:`MAX_ATTEMPTS`-th ends it."""
    sealed = invite.key if invite is not None else None
    key = base64.b64decode(sealed) if sealed is not None else new_nonce()
    ok = mac_matches(key, raw, mac)
    if invite is None or sealed is None:  # missing, or ended (key cleared)
        raise _Refuse("no_invite")
    if not ok:
        invite.attempts += 1
        if invite.attempts >= MAX_ATTEMPTS:
            invite.end()
        db.commit()
        raise _Refuse("bad_mac")
    if invite.expires_at <= now:
        raise _Refuse("expired")
    return key


def _no_cap() -> bool:
    return False


def pair_step(
    db: Session,
    settings: Settings,
    raw: bytes,
    mac: str,
    now: datetime,
    over_global: Callable[[], bool] = _no_cap,
) -> dict[str, Any]:
    """One step of the pairing exchange; :class:`_Refuse` on anything.
    ``over_global`` is asked only for a lookup with no live invite (#354)."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    lookup = body.get("lookup") if isinstance(body, dict) else None
    invite = _invite_for(db, lookup)
    if (invite is None or invite.key is None) and (
        not _live_lookup(db, lookup) and over_global()
    ):
        raise _Refuse("busy")  # the flood's own bucket, not the invite's
    _check_mac(db, invite, raw, mac, now)  # before anything else is looked at
    if invite is None:  # pragma: no cover - _check_mac refused already
        raise _Refuse("no_invite")
    if not isinstance(body, dict):
        raise _Refuse("malformed")
    step = body.get("step")
    if step == "commit":
        return _commit(db, settings, invite, body, now)
    if step == "reveal":
        return _reveal(db, invite, body)
    raise _Refuse("malformed")


def _commit(
    db: Session,
    settings: Settings,
    invite: FederationInvite,
    body: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    if invite.status != "open" or set(body) != {
        "step",
        "lookup",
        "handle",
        "origin",
        "name",
        "signing",
        "encryption",
        "commit",
    }:
        raise _Refuse("malformed")
    handle = body["handle"]
    if not isinstance(handle, str) or len(handle) != 26 or not handle.isalnum():
        raise _Refuse("malformed")
    origin = body["origin"]
    if not isinstance(origin, str) or peer_origin_problem(
        origin, settings.federation_origin
    ):
        raise _Refuse("bad_origin")
    try:
        name = peer_name(body["name"])
        theirs = PublicIdentity(
            _unb64(body["signing"], 32), _unb64(body["encryption"], 32)
        )
    except (ValueError, IdentityError):
        raise _Refuse("malformed") from None
    commit = _unb64(body["commit"], 32)
    me = identity_for(db, invite.owner_id)
    if me is None:
        raise _Refuse("no_identity")
    n_a = new_nonce()
    peer = FederationPeer(
        owner_id=invite.owner_id,
        my_handle=new_handle(),
        their_handle=handle,
        origin=check_origin(origin),
        display_name=name,
        signing_public=theirs.signing,
        encryption_public=theirs.encryption,
        fingerprint=theirs.fingerprint,
        level="friend",
        status="pending",
        role="inviter",
        invite_id=invite.id,
        n_a=n_a,
        b_commit=commit,
        expires_at=now + PENDING_TTL,
    )
    db.add(peer)
    invite.status = "used"  # once only
    db.flush()
    public = me.public
    return {
        "signing": _b64(public.signing),
        "encryption": _b64(public.encryption),
        "handle": peer.my_handle,
        "n_a": _b64(n_a),
    }


def _reveal(
    db: Session, invite: FederationInvite, body: dict[str, Any]
) -> dict[str, Any]:
    if invite.status != "used" or set(body) != {"step", "lookup", "handle", "n_b"}:
        raise _Refuse("malformed")
    peer = db.scalar(
        select(FederationPeer)
        .where(
            FederationPeer.invite_id == invite.id,
            FederationPeer.their_handle == body["handle"],
            FederationPeer.status == "pending",
        )
        .with_for_update()
    )
    if peer is None or peer.n_b is not None or peer.b_commit is None:
        raise _Refuse("no_pairing")
    n_b = _unb64(body["n_b"], 32)
    if not hmac.compare_digest(commitment(n_b), peer.b_commit):
        raise _Refuse("commit_mismatch")
    peer.n_b = n_b
    return {"ok": True}


@public_router.post(
    PAIR_PATH, dependencies=[Depends(rate_limited(FEDERATION_PAIR, use_global=False))]
)
async def pair_route(request: Request) -> JSONResponse:
    """The one pre-pairing route. Every refusal: the same body, status, and
    at least :data:`REFUSAL_FLOOR` seconds."""
    started = time.monotonic()
    settings: Settings = request.app.state.settings
    code = "not_federation_host"
    answer: dict[str, Any] | None = None
    declared = request.headers.get("content-length", "")
    if not declared.isdigit() or int(declared) > MAX_PAIR_BODY:
        code = "too_large"  # refused before the body is read (review)
    elif settings.federation_origin is not None and on_federation_host(
        request, settings.federation_origin
    ):
        raw = await request.body()
        mac = request.headers.get("x-pair-mac", "")
        if len(raw) > MAX_PAIR_BODY:
            code = "too_large"
        else:
            from anyio import to_thread

            try:
                answer = await to_thread.run_sync(
                    _run_step, request, settings, raw, mac, datetime.now(UTC)
                )
            except _Refuse as refused:
                code = refused.code
            except Exception as exc:  # any failure looks the same
                code = type(exc).__name__
    if answer is not None:
        return JSONResponse(answer)
    import logging

    logging.getLogger(__name__).info(
        "federation pairing refused", extra={"code": code[:32]}
    )
    from anyio import sleep

    remaining = REFUSAL_FLOOR - (time.monotonic() - started)
    if remaining > 0:
        await sleep(remaining)
    return JSONResponse(REFUSED, status_code=400)


def _run_step(
    request: Request, settings: Settings, raw: bytes, mac: str, now: datetime
) -> dict[str, Any]:
    with request.app.state.session_factory() as db:
        try:
            limiter: RateLimiter = request.app.state.rate_limiter
            answer = pair_step(
                db,
                settings,
                raw,
                mac,
                now,
                over_global=lambda: limiter.over_global(FEDERATION_PAIR),
            )
        except _Refuse:
            db.rollback()  # a counted wrong MAC was committed already
            raise
        db.commit()
        return answer


# --- the owner's routes --------------------------------------------------------


class InviteOut(BaseModel):
    invite: str
    expires_in_seconds: int


class RedeemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invite: str = Field(max_length=400)
    level: str = "friend"
    name: str | None = None


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    number: str = Field(pattern=r"^[0-9]{6}$")
    level: str = "friend"
    name: str | None = None


class LevelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: str


class ApprovalOut(BaseModel):
    approval_id: uuid.UUID


@router.post("/federation/invites", response_model=InviteOut)
def invite_route(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> InviteOut:
    """A one-time invite (step-up: it hands out the owner's public keys)."""
    require_recent_auth(settings, principal)
    text = create_invite(db, settings, principal.user_id, datetime.now(UTC))
    return InviteOut(invite=text, expires_in_seconds=int(INVITE_TTL.total_seconds()))


@router.post("/federation/pairings", response_model=ApprovalOut)
def redeem_route(
    body: RedeemIn, principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ApprovalOut:
    """Redeem an invite: a ``federation.pair`` proposal for the owner to
    approve with a passkey. The invite's host is checked first."""
    try:
        invite = parse_invite(body.invite)
    except InviteError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_invite"
        ) from None
    if settings.federation_origin is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "federation_off")
    problem = peer_origin_problem(f"https://{invite.host}", settings.federation_origin)
    if problem is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)
    return ApprovalOut(
        approval_id=propose(
            db,
            principal.user_id,
            "federation.pair",
            {"invite": invite.to_string(), "level": body.level, "name": body.name},
            # Review of #352: who the owner is pairing with, as the invite
            # names it, so they don't approve a send to an origin unseen.
            f"Pair with the assistant at {invite.host}, "
            f"key {shown_fingerprint(invite.fingerprint)}",
        )
    )


def propose(
    db: Session, owner_id: uuid.UUID, action: str, payload: dict[str, Any], summary: str
) -> uuid.UUID:
    try:
        card = approvals.propose(
            db,
            owner_id=owner_id,
            actor=f"user:{owner_id}",
            action=action,
            payload=payload,
            summary=summary,
            target=f"user:{owner_id}",
            source_ref=None,
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return card.id


def own_peer(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID) -> FederationPeer:
    peer = db.scalar(
        select(FederationPeer)
        .where(FederationPeer.id == peer_id, FederationPeer.owner_id == owner_id)
        .with_for_update()
    )
    if peer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    return peer


@router.post("/federation/pairings/{peer_id}/confirm", response_model=ApprovalOut)
def confirm_route(
    peer_id: uuid.UUID, body: ConfirmIn, principal: CurrentPrincipal, db: DbSession
) -> ApprovalOut:
    """The inviter's owner types the number. Right: a ``federation.accept``
    proposal. Wrong: counted; the third ends the pairing."""
    peer = own_peer(db, principal.user_id, peer_id)
    now = datetime.now(UTC)
    if (
        peer.status != "pending"
        or peer.role != "inviter"
        or peer.invite_id is None
        or peer.n_a is None
        or peer.n_b is None
        or (peer.expires_at is not None and peer.expires_at <= now)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "not_waiting")
    invite = db.get(FederationInvite, peer.invite_id)
    me = identity_for(db, principal.user_id)
    if invite is None or invite.key is None or me is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "not_waiting")
    expected = verification_number(
        base64.b64decode(invite.key),
        compact_fingerprint(me.public.fingerprint),
        compact_fingerprint(peer.fingerprint),
        peer.n_a,
        peer.n_b,
    )
    if not hmac.compare_digest(expected, body.number):
        peer.number_attempts += 1
        if peer.number_attempts >= MAX_NUMBER_ATTEMPTS:
            invite.end()  # its key goes too (review of #352)
            db.delete(peer)
            db.commit()
            raise HTTPException(status.HTTP_409_CONFLICT, "pairing_ended")
        db.commit()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "wrong_number")
    if body.level not in FEDERATION_LEVELS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_level")
    return ApprovalOut(
        approval_id=propose(
            db,
            principal.user_id,
            "federation.accept",
            {"peer_id": str(peer.id), "level": body.level, "name": body.name},
            f"Accept a pairing with the assistant at "
            f"{urlsplit(peer.origin).hostname}, key {peer.fingerprint}",
        )
    )


@router.get("/federation/pairings")
def pairings_route(principal: CurrentPrincipal, db: DbSession) -> list[dict[str, Any]]:
    """Pending pairings. The other side's chosen name is untrusted text:
    the app shows it only inside quotes."""
    rows = db.scalars(
        select(FederationPeer).where(
            FederationPeer.owner_id == principal.user_id,
            FederationPeer.status == "pending",
        )
    ).all()
    return [
        {
            "id": str(r.id),
            "fingerprint": r.fingerprint,
            "name": r.display_name,
            "role": r.role,
            # The redeemer's owner reads this to the inviter's owner.
            "number": r.verification_number,
            "ready_to_confirm": r.role == "inviter" and r.n_b is not None,
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
        }
        for r in rows
    ]


@router.get("/federation/peers")
def peers_route(principal: CurrentPrincipal, db: DbSession) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(FederationPeer).where(
            FederationPeer.owner_id == principal.user_id,
            FederationPeer.status == "active",
        )
    ).all()
    return [
        {
            "id": str(r.id),
            "fingerprint": r.fingerprint,
            "name": r.display_name,
            "level": r.level,
        }
        for r in rows
    ]


@router.patch("/federation/peers/{peer_id}")
def level_route(
    peer_id: uuid.UUID,
    body: LevelIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> dict[str, str]:
    """Change a peer's level. Raising it (friend to partner) needs step-up;
    lowering it needs only the session."""
    if body.level not in FEDERATION_LEVELS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_level")
    peer = own_peer(db, principal.user_id, peer_id)
    if peer.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_active")
    if body.level == "partner" and peer.level != "partner":
        require_recent_auth(settings, principal)
    if body.level != "partner" and peer.level == "partner":
        # Slice 4e: open list proposals end with the level (the executor
        # also refuses them for a peer that isn't Partner).
        now = datetime.now(UTC)
        for action in LIST_ACTIONS:
            approvals.withdraw_open(
                db, principal.user_id, principal.actor, action, now, peer_id=peer.id
            )
    peer.level = body.level
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=f"user:{principal.user_id}",
        action="federation.level",
        target=f"federation_peer:{peer.id}",
        details={"level": body.level},
    )
    return {"level": peer.level}


@router.delete("/federation/peers/{peer_id}", status_code=204)
def unpair_route(
    peer_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> None:
    """Unpair (or end a pending pairing) at once: the peer's keys, messages
    and pairing state go (D10). A session is enough. Telling the peer is a
    separate, approved send (``POST /federation/peers/{id}/notice``)."""
    peer = own_peer(db, principal.user_id, peer_id)
    # Its standing free/busy approval (slice 4c) and any open meeting
    # proposals (slice 4d) end with it; its meetings go with the row (D10).
    now = datetime.now(UTC)
    for action in PEER_ACTIONS:
        approvals.withdraw_open(
            db, principal.user_id, principal.actor, action, now, peer_id=peer.id
        )
    db.execute(delete(FederationPeer).where(FederationPeer.id == peer.id))
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=f"user:{principal.user_id}",
        action="federation.unpaired",
        target=f"federation_peer:{peer_id}",
        details={},
    )


@router.post("/federation/peers/{peer_id}/notice", response_model=ApprovalOut)
def unpair_notice_route(
    peer_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ApprovalOut:
    """Tell the peer, then unpair: a ``federation.unpair_notice`` proposal."""
    own_peer(db, principal.user_id, peer_id)
    return ApprovalOut(
        approval_id=propose(
            db,
            principal.user_id,
            "federation.unpair_notice",
            {"peer_id": str(peer_id)},
            "Tell a paired assistant you unpaired",
        )
    )


@router.post("/federation/identity/rotate", response_model=ApprovalOut)
def rotate_route(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ApprovalOut:
    """Rotate the owner's federation keys (D3): a proposal; the approved run
    tells every active peer, then swaps the keys."""
    require_recent_auth(settings, principal)
    if identity_for(db, principal.user_id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no_identity")
    if pending_pairings(db, principal.user_id):
        # A pairing in progress holds the old keys on both sides (review).
        raise HTTPException(status.HTTP_409_CONFLICT, "pairings_pending")
    return ApprovalOut(
        approval_id=propose(
            db,
            principal.user_id,
            "federation.key_rotation",
            {"rotate": True},
            "Rotate your federation keys and tell your paired assistants",
        )
    )


def pending_pairings(db: Session, owner_id: uuid.UUID) -> int:
    """How many pairings of this owner are in progress."""
    return len(
        db.scalars(
            select(FederationPeer.id).where(
                FederationPeer.owner_id == owner_id,
                FederationPeer.status == "pending",
            )
        ).all()
    )


def purge_expired_pairings(factory: Any) -> int:
    """The sweep: pending pairings and invites past their time end."""
    now = datetime.now(UTC)
    with factory() as db, db.begin():
        gone = db.execute(
            delete(FederationPeer).where(
                FederationPeer.status == "pending", FederationPeer.expires_at <= now
            )
        )
        db.execute(
            delete(FederationInvite).where(
                FederationInvite.expires_at <= now - INVITE_TTL
            )
        )
        return int(getattr(gone, "rowcount", 0) or 0)
