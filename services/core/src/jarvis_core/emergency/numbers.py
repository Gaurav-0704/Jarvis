"""The owner's emergency number and its verification (Phase 8, ADR 0038).

The number is the owner's own (decision D1), stored sealed, never logged;
audit entries name it by id only. A new number must be verified: a call
(under a one-off passkey approval, run by the executor) speaks a six-digit
code, and the owner types it into the app. The code is an OTP (rule 9): only
its keyed hash is kept, it works once, for ten minutes, five tries.
"""

from __future__ import annotations

import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.db import sealed
from jarvis_core.db.models import EmergencyCode, EmergencyNumber
from jarvis_guardian.dlp import Ref

E164 = re.compile(r"\+[1-9][0-9]{6,14}")
CODE_TTL = timedelta(minutes=10)
CODE_TRIES = 5


class EmergencyError(ValueError):
    """The request can't go on. ``code`` is a stable error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def number_hash(owner_id: uuid.UUID, number: str) -> str:
    """The keyed hash the standing approval names the number by."""
    return sealed.name_hash(owner_id, number)


def _code_hash(owner_id: uuid.UUID, number_id: uuid.UUID, code: str) -> str:
    return sealed.name_hash(owner_id, f"code:{number_id}:{code}")


def active_number(db: Session, owner_id: uuid.UUID) -> EmergencyNumber | None:
    """The owner's current (unrevoked) number, verified or not."""
    return db.scalar(
        select(EmergencyNumber)
        .where(
            EmergencyNumber.owner_id == owner_id, EmergencyNumber.revoked_at.is_(None)
        )
        .order_by(EmergencyNumber.created_at.desc())
        .limit(1)
    )


def add_number(
    db: Session, owner_id: uuid.UUID, actor: str, number: str, now: datetime
) -> EmergencyNumber:
    """Replace the owner's number with ``number`` (unverified). The caller
    checks step-up and withdraws standing approvals for the old number."""
    number = number.strip()
    if not E164.fullmatch(number):
        raise EmergencyError("bad_number")
    for old in db.scalars(
        select(EmergencyNumber)
        .where(
            EmergencyNumber.owner_id == owner_id, EmergencyNumber.revoked_at.is_(None)
        )
        .with_for_update()
    ):
        old.revoked_at = now
    row = EmergencyNumber(
        owner_id=owner_id, number=number, number_hash=number_hash(owner_id, number)
    )
    db.add(row)
    db.flush()
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="emergency.number.set",
        target=Ref.of("user", owner_id),
        details={"number": Ref.of("emergency_number", row.id)},
        now=now,
    )
    return row


def new_code(db: Session, number: EmergencyNumber, now: datetime) -> str:
    """Make a verification code for ``number`` and keep only its hash.
    Earlier unused codes for it stop working. Returns the code (to speak)."""
    for old in db.scalars(
        select(EmergencyCode)
        .where(EmergencyCode.number_id == number.id, EmergencyCode.used_at.is_(None))
        .with_for_update()
    ):
        old.used_at = now
    code = f"{secrets.randbelow(10**6):06d}"
    db.add(
        EmergencyCode(
            owner_id=number.owner_id,
            number_id=number.id,
            code_hash=_code_hash(number.owner_id, number.id, code),
            expires_at=now + CODE_TTL,
        )
    )
    db.flush()
    return code


def spoken_code(code: str) -> str:
    """The words a verification call says (digits apart, said twice by the
    script)."""
    return (
        "This is your personal assistant. Your verification code is "
        + ", ".join(code)
        + "."
    )


def verify_code(
    db: Session, owner_id: uuid.UUID, actor: str, code: str, now: datetime
) -> EmergencyNumber:
    """Mark the owner's current number verified if ``code`` matches its
    newest live code. Every try is counted and audited (no code in it)."""
    number = active_number(db, owner_id)
    if number is None:
        raise EmergencyError("no_number")
    row = db.scalar(
        select(EmergencyCode)
        .where(
            EmergencyCode.number_id == number.id,
            EmergencyCode.used_at.is_(None),
            EmergencyCode.expires_at > now,
        )
        .order_by(EmergencyCode.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if row is None or row.tries >= CODE_TRIES:
        raise EmergencyError("no_code")
    row.tries += 1
    good = bool(re.fullmatch(r"[0-9]{6}", code.strip())) and hmac.compare_digest(
        row.code_hash, _code_hash(owner_id, number.id, code.strip())
    )
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="emergency.number.verified"
        if good
        else "emergency.number.verify_failed",
        target=Ref.of("user", owner_id),
        details={"number": Ref.of("emergency_number", number.id)},
        now=now,
    )
    if not good:
        raise EmergencyError("wrong_code")
    row.used_at = now
    number.verified_at = now
    return number
