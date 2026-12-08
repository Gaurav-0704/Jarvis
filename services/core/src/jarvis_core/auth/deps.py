"""FastAPI dependencies for authentication."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from jarvis_core.auth import dpop
from jarvis_core.auth.service import AuthError, Principal, authenticate
from jarvis_core.db.engine import get_db
from jarvis_core.db.models import AuthSession, DpopProof
from jarvis_core.settings import Settings

logger = logging.getLogger(__name__)

UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="unauthorized",
    headers={"WWW-Authenticate": 'DPoP algs="ES256"'},
)
# A proof right in every way but its time (#113): the device clock is off.
# The app reads the server's time from this header, corrects its proofs and
# retries once, or tells the owner their clock is wrong. The window itself
# is not widened.
PROOF_CLOCK = "proof_clock"
SERVER_TIME_HEADER = "Server-Time"


def proof_clock_error(now: datetime) -> HTTPException:
    """The 401 for a proof whose only fault is its time."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=PROOF_CLOCK,
        headers={
            "WWW-Authenticate": (
                'DPoP algs="ES256", error="invalid_dpop_proof", '
                'error_description="clock"'
            ),
            SERVER_TIME_HEADER: str(int(now.timestamp())),
        },
    )


# Touch last_seen_at at most this often (idle timeout, #17).
_SEEN_EVERY = timedelta(seconds=60)

# scope="function": the commit after get_db's yield runs before the response is
# sent. With the default ("request") scope FastAPI sends the response first, so
# a client's next request could read before this one's commit landed (#96).
DbSession = Annotated[Session, Depends(get_db, scope="function")]


def get_settings_dep(request: Request) -> Settings:
    """The app's settings."""
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def request_urls(request: Request, settings: Settings) -> tuple[str, ...]:
    """The URLs a proof's ``htu`` may name for this request: the path on
    each allowed app origin (the app behind Railway's edge), or the URL as
    the server saw it (local, tests). The method and path are what tie a
    proof to one endpoint."""
    path = request.url.path
    public = tuple(o.rstrip("/") + path for o in settings.allowed_origins)
    return (*public, str(request.url))


def check_proof(
    request: Request,
    settings: Settings,
    *,
    access_token: str | None,
    now: datetime,
    bound_jkt: str | None = None,
) -> dpop.Proof:
    """Verify this request's ``DPoP`` header or raise 401.

    A proof whose only fault is its time gets the distinct clock 401, and
    with ``bound_jkt`` only if it is signed by that key (the session's);
    every other failure gets the plain 401."""
    try:
        return dpop.verify(
            request.headers.get(dpop.HEADER),
            method=request.method,
            urls=request_urls(request, settings),
            now=now,
            access_token=access_token,
        )
    except dpop.ProofClockError as exc:
        logger.info("dpop proof refused", extra={"reason": "clock"})
        if bound_jkt is None or exc.proof.jkt == bound_jkt:
            raise proof_clock_error(now) from None
        raise UNAUTHORIZED from None
    except dpop.ProofError as exc:
        logger.info("dpop proof refused", extra={"reason": str(exc)})
        raise UNAUTHORIZED from None


def record_proof(
    db: Session, owner_id: uuid.UUID, proof: dpop.Proof, now: datetime
) -> bool:
    """Remember a proof's jti for its key. False if it was already used."""
    db.execute(
        delete(DpopProof).where(DpopProof.jkt == proof.jkt, DpopProof.expires_at < now)
    )
    inserted = db.execute(
        pg_insert(DpopProof)
        .values(
            id=uuid.uuid4(),
            owner_id=owner_id,
            jkt=proof.jkt,
            jti_hash=dpop.jti_hash(proof.jti),
            expires_at=now + timedelta(seconds=dpop.JTI_TTL_SECONDS),
        )
        .on_conflict_do_nothing(constraint="uq_dpop_proofs_jti")
        .returning(DpopProof.id)
    ).scalar_one_or_none()
    return inserted is not None


def purge_expired_proofs(factory: Any, now: datetime | None = None) -> int:
    """Delete every expired proof record (any key). Run by the periodic
    sweep; requests only prune their own key's. Returns how many."""
    at = now or datetime.now(UTC)
    with factory() as db, db.begin():
        result = db.execute(delete(DpopProof).where(DpopProof.expires_at < at))
    return int(getattr(result, "rowcount", 0) or 0)


def require_principal(
    request: Request, db: DbSession, settings: SettingsDep
) -> Principal:
    """Resolve the session token and its proof of possession, or answer 401.

    ``Authorization: DPoP <token>`` (``Bearer`` is accepted as the scheme name
    too; the proof is required either way) plus a ``DPoP`` proof signed by
    the key the session is bound to, for this method and URL, fresh, with a
    jti never seen before and ``ath`` matching the token (#17, ADR 0016).
    """
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() not in ("bearer", "dpop") or not token:
        raise UNAUTHORIZED
    now = datetime.now(UTC)
    try:
        principal = authenticate(
            db,
            token,
            idle_hours=settings.session_idle_hours,
            kept_idle_hours=settings.session_kept_idle_hours,
            now=now,
        )
    except AuthError:
        raise UNAUTHORIZED from None
    proof = check_proof(
        request, settings, access_token=token, now=now, bound_jkt=principal.jkt
    )
    if proof.jkt != principal.jkt:
        logger.info("dpop proof refused", extra={"reason": "key not bound"})
        raise UNAUTHORIZED
    # The replay record and the idle clock are committed before the route
    # runs, so a proof stays spent even if the request then fails and rolls
    # back. Same session and connection: a second connection per request
    # would halve how many requests the pool can serve at once.
    if not record_proof(db, principal.user_id, proof, now):
        db.rollback()
        logger.info("dpop proof refused", extra={"reason": "replayed"})
        raise UNAUTHORIZED
    db.execute(
        update(AuthSession)
        .where(
            AuthSession.id == principal.session_id,
            AuthSession.last_seen_at < now - _SEEN_EVERY,
        )
        .values(last_seen_at=now)
    )
    db.commit()
    return principal


CurrentPrincipal = Annotated[Principal, Depends(require_principal)]


def fail_unauthorized(db: Session) -> HTTPException:
    """Commit what the failed attempt must keep (consumed challenge, failure
    audit entry), then return the 401 to raise."""
    db.commit()
    return UNAUTHORIZED
