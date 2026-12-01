"""Signed checkpoints of the audit log, kept outside Postgres (#18, ADR 0015).

Every ``audit_checkpoint_minutes`` one process (an advisory lock picks it):

1. **Verifies** each owner's chain (keyed hashes included), then compares it
   with the newest checkpoint for that owner in the external file: the entry
   at the checkpoint's ``seq`` must still exist (else the tail was cut) and
   still have the checkpoint's hash (else it was edited). The
   ``audit_checkpoints`` table records every checkpoint written, so a file
   that lost lines, was swapped for an older copy or deleted is caught too.
2. On any problem: an ``audit.verify.failed`` entry with problem codes and
   the fixed-text push, at most once a day per owner. No new checkpoint is
   written over a failed chain.
3. Otherwise, if the head moved, **appends** a signed checkpoint line to the
   file (fsync), then records it in ``audit_checkpoints``.

Lines hold ids and hashes only: ``{"v", "owner_id", "seq", "head", "ts",
"kid", "sig"}``; ``sig`` is an HMAC with the checkpoint key derived from
``JARVIS_AUDIT_KEYS`` (a different key from the chain's).

Without ``JARVIS_AUDIT_CHECKPOINT_PATH`` (before the owner adds the volume)
step 1 still verifies the chains and alerts; there is just no anchor.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db.models import AuditCheckpoint, AuditLogEntry
from jarvis_guardian.audit import AuditKeys
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)

ACTOR = "system:audit_verify"
FAILED = "audit.verify.failed"
ALERT_EVERY = timedelta(hours=24)
_LOCK = 0x4A43  # advisory lock: one verifier at a time across processes
_VERSION = 1
_FIELDS = ("v", "owner_id", "seq", "head", "ts", "kid")

# Problem codes (stored in the audit entry; no text).
CHAIN_BROKEN = "chain_broken"
TRUNCATED = "truncated"
EDITED = "edited"
CHECKPOINT_MISSING = "checkpoint_missing"
CHECKPOINT_STALE = "checkpoint_stale"
CHECKPOINT_BAD_SIGNATURE = "checkpoint_bad_signature"
CHECKPOINT_UNREADABLE = "checkpoint_unreadable"


@dataclass(frozen=True)
class Checkpoint:
    """One signed line of the checkpoint file."""

    owner_id: str
    seq: int
    head: str
    ts: str
    kid: str
    sig: str = ""

    def body(self) -> dict[str, Any]:
        return {
            "v": _VERSION,
            "owner_id": self.owner_id,
            "seq": self.seq,
            "head": self.head,
            "ts": self.ts,
            "kid": self.kid,
        }


def _signature(keys: AuditKeys, kid: str, body: Mapping[str, Any]) -> str:
    data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(keys.checkpoint[kid], data, hashlib.sha256).hexdigest()


def sign(
    keys: AuditKeys, owner_id: str, seq: int, head: str, now: datetime
) -> Checkpoint:
    """A checkpoint of ``owner_id``'s head, signed with the primary key."""
    cp = Checkpoint(
        owner_id=owner_id,
        seq=seq,
        head=head,
        ts=now.astimezone(UTC).isoformat(timespec="seconds"),
        kid=keys.primary,
    )
    return Checkpoint(**{**cp.__dict__, "sig": _signature(keys, cp.kid, cp.body())})


@dataclass
class FileState:
    """The newest valid checkpoint per owner, plus owners with a bad line."""

    latest: dict[str, Checkpoint] = field(default_factory=dict)
    bad_signature: set[str] = field(default_factory=set)
    unreadable: bool = False


def read_file(path: Path, keys: AuditKeys) -> FileState:
    """Parse the checkpoint file. A line whose signature fails marks its
    owner (or, unparseable, the whole file) as suspect."""
    state = FileState()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return state
    except OSError:
        state.unreadable = True
        return state
    for line in lines:
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            body = {k: raw[k] for k in _FIELDS}
            cp = Checkpoint(
                owner_id=str(raw["owner_id"]),
                seq=int(raw["seq"]),
                head=str(raw["head"]),
                ts=str(raw["ts"]),
                kid=str(raw["kid"]),
                sig=str(raw["sig"]),
            )
        except (ValueError, KeyError, TypeError):
            state.unreadable = True
            continue
        if cp.kid not in keys.checkpoint or not hmac.compare_digest(
            _signature(keys, cp.kid, body), cp.sig
        ):
            state.bad_signature.add(cp.owner_id)
            continue
        current = state.latest.get(cp.owner_id)
        if current is None or cp.seq > current.seq:
            state.latest[cp.owner_id] = cp
    return state


def append_line(path: Path, cp: Checkpoint) -> None:
    """Append one checkpoint and fsync it (the file is only ever appended)."""
    line = json.dumps({**cp.body(), "sig": cp.sig}, sort_keys=True) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class OwnerResult:
    """What one verification found for one owner."""

    owner_id: uuid.UUID
    problems: tuple[str, ...]
    first_bad_seq: int | None = None
    checkpointed: int | None = None


Alert = Callable[[Session, uuid.UUID], None]


def check_owner(
    db: Session,
    owner_id: uuid.UUID,
    file: FileState | None,
    keys: AuditKeys | None,
) -> tuple[list[str], int | None, tuple[int, str] | None]:
    """Problem codes, the first bad seq, and the current head ``(seq, hash)``."""
    problems: list[str] = []
    result = audit.verify(db, owner_id)
    first_bad = None
    if not result.ok:
        problems.append(CHAIN_BROKEN)
        first_bad = result.first_bad_seq
    head = db.execute(
        select(AuditLogEntry.seq, AuditLogEntry.hash)
        .where(AuditLogEntry.owner_id == owner_id)
        .order_by(AuditLogEntry.seq.desc())
        .limit(1)
    ).first()
    if file is None or keys is None:
        return problems, first_bad, None if head is None else (head[0], head[1])
    key = str(owner_id)
    recorded = db.scalar(
        select(func.max(AuditCheckpoint.seq)).where(
            AuditCheckpoint.owner_id == owner_id
        )
    )
    cp = file.latest.get(key)
    if file.unreadable:
        problems.append(CHECKPOINT_UNREADABLE)
    if key in file.bad_signature:
        problems.append(CHECKPOINT_BAD_SIGNATURE)
    if recorded is not None and cp is None:
        problems.append(CHECKPOINT_MISSING)
    elif recorded is not None and cp is not None and cp.seq < recorded:
        problems.append(CHECKPOINT_STALE)
    if cp is not None:
        at = db.scalar(
            select(AuditLogEntry.hash).where(
                AuditLogEntry.owner_id == owner_id, AuditLogEntry.seq == cp.seq
            )
        )
        if at is None:
            problems.append(TRUNCATED)
            first_bad = first_bad or cp.seq
        elif not hmac.compare_digest(at, cp.head):
            problems.append(EDITED)
            first_bad = first_bad or cp.seq
    return problems, first_bad, None if head is None else (head[0], head[1])


def _recently_alerted(db: Session, owner_id: uuid.UUID, now: datetime) -> bool:
    return bool(
        db.scalar(
            select(func.count())
            .select_from(AuditLogEntry)
            .where(
                AuditLogEntry.owner_id == owner_id,
                AuditLogEntry.action == FAILED,
                AuditLogEntry.ts > now - ALERT_EVERY,
            )
        )
    )


def run(
    factory: sessionmaker[Session],
    *,
    path: Path | None,
    alert: Alert,
    now: datetime | None = None,
) -> list[OwnerResult]:
    """Verify every owner's chain against the checkpoints; alert or extend."""
    at = now or datetime.now(UTC)
    keys = audit.keys()
    file = read_file(path, keys) if path is not None and keys is not None else None
    results: list[OwnerResult] = []
    with factory() as db:
        owners = list(db.scalars(select(AuditLogEntry.owner_id).distinct()))
    for owner_id in owners:
        try:
            results.append(_one(factory, owner_id, file, keys, path, at, alert))
        except Exception as exc:
            # One owner's failure must not stop the others being checked.
            logger.error(
                "audit verification error",
                extra={"owner": Ref.of("user", owner_id), "error": type(exc).__name__},
            )
    return results


def _one(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    file: FileState | None,
    keys: AuditKeys | None,
    path: Path | None,
    at: datetime,
    alert: Alert,
) -> OwnerResult:
    with factory() as db, db.begin():
        problems, first_bad, head = check_owner(db, owner_id, file, keys)
    if problems:
        _alert(factory, owner_id, problems, first_bad, at, alert)
        return OwnerResult(owner_id, tuple(problems), first_bad)
    written = None
    if file is not None and keys is not None and path is not None and head:
        latest = file.latest.get(str(owner_id))
        if latest is None or head[0] > latest.seq:
            cp = sign(keys, str(owner_id), head[0], head[1], at)
            append_line(path, cp)
            with factory() as db, db.begin():
                db.execute(
                    pg_insert(AuditCheckpoint)
                    .values(owner_id=owner_id, seq=cp.seq, head=cp.head)
                    .on_conflict_do_nothing(constraint="uq_audit_checkpoints_owner_seq")
                )
            written = cp.seq
    return OwnerResult(owner_id, (), checkpointed=written)


def _alert(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    problems: list[str],
    first_bad: int | None,
    now: datetime,
    alert: Alert,
) -> None:
    logger.error(
        "audit verification failed",
        extra={"owner": Ref.of("user", owner_id), "problems": problems},
    )
    with factory() as db, db.begin():
        if _recently_alerted(db, owner_id, now):
            return
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action=FAILED,
            target=Ref.of("user", owner_id),
            details={"problems": sorted(problems), "first_bad_seq": first_bad},
            now=now,
        )
        alert(db, owner_id)


class Scheduler:
    """Runs :func:`run` every ``minutes`` in one process at a time."""

    def __init__(self, minutes: int) -> None:
        self._every = timedelta(minutes=minutes)
        self._last: datetime | None = None

    def due(self, now: datetime) -> bool:
        return self._last is None or now - self._last >= self._every

    def tick(
        self,
        factory: sessionmaker[Session],
        *,
        path: Path | None,
        alert: Alert,
        now: datetime | None = None,
    ) -> list[OwnerResult] | None:
        """Run if due and no other process holds the lock; None if skipped."""
        at = now or datetime.now(UTC)
        if not self.due(at):
            return None
        self._last = at
        with factory() as db:
            if not db.scalar(select(func.pg_try_advisory_lock(_LOCK))):
                return None
            try:
                return run(factory, path=path, alert=alert, now=at)
            finally:
                db.execute(select(func.pg_advisory_unlock(_LOCK)))
                db.commit()
