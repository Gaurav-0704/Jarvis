"""One-time recovery codes for when every passkey is lost (#16, ADR 0013).

* **Issue** (signed in, step-up): ten new codes replace any earlier set. They
  are returned once and never stored: each row keeps a SHA-256 of the code's
  public lookup part and a salted scrypt hash of its secret part.
* **Redeem** (public, rate limited): a valid unused code is consumed at once,
  even if the passkey registration that follows fails, and yields a
  registration challenge for its owner.
* **Recover**: the new passkey is verified, every existing session of the
  owner is revoked, and a session on the new device is issued.

Each step is written to the audit log by this code, with ids and counts
only. Code values never reach a log, the audit log or the database.

A code is ``LLLLLL`` (lookup, about 29 bits) + ``SSSSSSSSSSSSSS`` (secret,
about 69 bits) from a 30-letter alphabet without look-alike characters,
shown as five groups of four. The lookup only finds candidate rows; the
secret is what is checked.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.auth.service import (
    AuthError,
    IssuedSession,
    Principal,
    _add_device,
    _consume_challenge,
    _issue_session,
    _now,
    _registration_options,
    _store_challenge,
    _verify_registration,
    require_recent_auth,
)
from jarvis_core.db.models import (
    AuthChallenge,
    AuthSession,
    Device,
    RecoveryCode,
    User,
)
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

PURPOSE_RECOVERY = "register.recovery"
CODE_COUNT = 10
ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"  # no 0/O, 1/I/L, U
LOOKUP_LEN = 6
SECRET_LEN = 14
CODE_LEN = LOOKUP_LEN + SECRET_LEN
# scrypt cost: about 30 ms and 16 MiB per check on a small instance.
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}
_SALT_LEN = 16
# Burned on malformed or unknown codes so every refusal costs the same work.
_DUMMY = b"\x00" * _SALT_LEN + b"\x00" * 32


@dataclass(frozen=True)
class CodeStatus:
    """How many unused codes the owner has, and when the set was made."""

    remaining: int
    created_at: datetime | None


def normalise(code: str) -> str | None:
    """Upper-case, drop spaces and dashes; ``None`` unless it is code-shaped."""
    raw = "".join(ch for ch in code.upper() if ch not in " -\t")
    if len(raw) != CODE_LEN or any(ch not in ALPHABET for ch in raw):
        return None
    return raw


def format_code(raw: str) -> str:
    """``ABCD-EFGH-JKMN-PQRS-TVWX``."""
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def _lookup_hash(raw: str) -> bytes:
    return hashlib.sha256(raw[:LOOKUP_LEN].encode()).digest()


def _secret_hash(secret: str, salt: bytes) -> bytes:
    return salt + hashlib.scrypt(secret.encode(), salt=salt, **_SCRYPT)


def _secret_matches(raw: str, stored: bytes) -> bool:
    salt = stored[:_SALT_LEN]
    return hmac.compare_digest(_secret_hash(raw[LOOKUP_LEN:], salt), stored)


def _new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))


def code_status(db: Session, owner_id: uuid.UUID) -> CodeStatus:
    """Unused codes left for ``owner_id``."""
    remaining, created = db.execute(
        select(
            func.count().filter(RecoveryCode.used_at.is_(None)),
            func.max(RecoveryCode.created_at),
        ).where(RecoveryCode.owner_id == owner_id)
    ).one()
    return CodeStatus(remaining=int(remaining), created_at=created)


def issue_codes(db: Session, settings: Settings, principal: Principal) -> list[str]:
    """Replace the owner's codes with a new set (step-up). Returned once."""
    require_recent_auth(settings, principal)
    # Open recovery challenges die with the set they came from, so a code
    # redeemed before the owner replaced the set can't still finish.
    db.execute(
        delete(AuthChallenge).where(
            AuthChallenge.owner_id == principal.user_id,
            AuthChallenge.purpose == PURPOSE_RECOVERY,
        )
    )
    replaced = len(
        db.execute(
            delete(RecoveryCode)
            .where(RecoveryCode.owner_id == principal.user_id)
            .returning(RecoveryCode.id)
        ).all()
    )
    codes = [_new_code() for _ in range(CODE_COUNT)]
    for raw in codes:
        db.add(
            RecoveryCode(
                owner_id=principal.user_id,
                lookup_hash=_lookup_hash(raw),
                code_hash=_secret_hash(raw[LOOKUP_LEN:], secrets.token_bytes(16)),
            )
        )
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="auth.recovery_codes.issue",
        target=Ref.of("user", principal.user_id),
        details={"count": CODE_COUNT, "replaced": replaced},
    )
    return [format_code(raw) for raw in codes]


def redeem_options(
    db: Session, settings: Settings, *, code: str, device_name: str
) -> tuple[uuid.UUID, str]:
    """Consume a recovery code; return a passkey registration challenge.

    Raises :class:`AuthError` (one uniform refusal) for a malformed, unknown,
    used or replaced code. The code is spent before the challenge exists, so
    a failed or abandoned registration doesn't give it back.
    """
    raw = normalise(code)
    if raw is None:
        _secret_matches("A" * CODE_LEN, _DUMMY)
        raise AuthError("recovery code malformed")
    candidates = list(
        db.scalars(
            select(RecoveryCode).where(
                RecoveryCode.lookup_hash == _lookup_hash(raw),
                RecoveryCode.used_at.is_(None),
            )
        )
    )
    if not candidates:
        _secret_matches(raw, _DUMMY)
    match = next((c for c in candidates if _secret_matches(raw, c.code_hash)), None)
    if match is None:
        for owner_id in {c.owner_id for c in candidates}:
            audit.append(
                db,
                owner_id=owner_id,
                actor="system",
                action="auth.recovery.failed",
                target=Ref.of("user", owner_id),
                details={"reason": "secret mismatch"},
            )
        raise AuthError("recovery code invalid")
    spent = db.execute(
        update(RecoveryCode)
        .where(RecoveryCode.id == match.id, RecoveryCode.used_at.is_(None))
        .values(used_at=_now())
        .returning(RecoveryCode.id)
    ).scalar_one_or_none()
    if spent is None:  # a concurrent redeem won
        raise AuthError("recovery code already used")
    user = db.get(User, match.owner_id)
    if user is None:  # pragma: no cover - FK cascade removes codes with users
        raise AuthError("unknown user")
    # No AuthError past this point: the spent code must be committed.
    existing = list(
        db.scalars(
            select(Device.credential_id).where(
                Device.owner_id == user.id, Device.revoked_at.is_(None)
            )
        )
    )
    challenge, options = _registration_options(
        settings, user_id=user.id, user_name=user.display_name, exclude=existing
    )
    cid = _store_challenge(
        db,
        settings,
        purpose=PURPOSE_RECOVERY,
        challenge=challenge,
        owner_id=user.id,
        data={"device_name": device_name, "code_id": str(match.id)},
    )
    audit.append(
        db,
        owner_id=user.id,
        actor="system",
        action="auth.recovery.redeem",
        target=Ref.of("recovery_code", match.id),
        details={"remaining": code_status(db, user.id).remaining},
    )
    return cid, options


def recover_verify(
    db: Session,
    settings: Settings,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    jkt: str,
) -> IssuedSession:
    """Register the new passkey, revoke every old session, sign in (the new
    session bound to client key ``jkt``, #17)."""
    row = _consume_challenge(db, challenge_id, PURPOSE_RECOVERY)
    if row.owner_id is None:  # pragma: no cover - always set for recovery
        raise AuthError("recovery challenge has no owner")
    code = db.get(RecoveryCode, uuid.UUID(row.data["code_id"]))
    if code is None or code.owner_id != row.owner_id:
        raise AuthError("recovery code was replaced")  # belt and braces
    verified = _verify_registration(settings, credential, row.challenge)
    device = _add_device(db, row.owner_id, row.data["device_name"], verified)
    # No AuthError past this point.
    revoked = len(
        db.execute(
            update(AuthSession)
            .where(
                AuthSession.owner_id == row.owner_id, AuthSession.revoked_at.is_(None)
            )
            .values(revoked_at=_now())
            .returning(AuthSession.id)
        ).all()
    )
    session = _issue_session(db, settings, device, jkt=jkt)
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=f"user:{row.owner_id}",
        action="auth.recovery.complete",
        target=Ref.of("device", device.id),
        details={
            "code": Ref.of("recovery_code", row.data["code_id"]),
            "sessions_revoked": revoked,
        },
    )
    return session
