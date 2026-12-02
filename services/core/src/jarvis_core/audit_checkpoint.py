"""Signed checkpoints of the audit log, kept outside Postgres (#18, ADR 0015).

Every ``audit_checkpoint_minutes`` one process (an advisory lock picks it):

1. **Verifies** each owner's chain (keyed hashes included), then compares it
   with the newest checkpoint for that owner in the external file: the entry
   at the checkpoint's ``seq`` must still exist (else the tail was cut) and
   still have the checkpoint's hash (else it was edited). The
   ``audit_checkpoints`` table records every checkpoint written, so a file
   that lost lines, was swapped for an older copy or deleted is caught too.
2. On any problem: an ``audit.verify.failed`` entry with problem codes and
   the fixed-text push, at most once a day per owner (counting only earlier
   alerts this job wrote, keyed, inside the verified part of the chain, so
   a forged alert row can't silence later ones). No new checkpoint is
   written over a failed chain.
3. **Keyed since** (with audit keys): the first time it sees an owner it
   records where the keyed part of the chain starts (``keyed_since``),
   appending a keyed ``audit.keyed`` marker entry first if the chain has no
   keyed entry yet, so even a dormant owner's chain is keyed from then on.
   Later a chain whose keyed part starts elsewhere, or has none, is
   ``downgraded`` (rewritten without the key).
4. Otherwise, if the head moved, **appends** a signed checkpoint line to the
   file (fsync), then records it in ``audit_checkpoints``.

Lines hold ids and hashes only: ``{"v", "owner_id", "seq", "head", "ts",
"kid", "keyed_since", "sig"}``; ``sig`` is an HMAC with the checkpoint key
derived from ``JARVIS_AUDIT_KEYS`` (a different key from the chain's). A
torn last line (no newline: the process died mid-write) is ignored and the
next append starts on a fresh line; lines that are not checkpoints are
skipped (lost checkpoints are caught by the records, not by the file).

Owners checked: everyone with audit entries, checkpoint records, file
checkpoints or an account, so an owner whose entries were all deleted is
still checked (``truncated``).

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
from jarvis_core.db.models import AuditCheckpoint, AuditLogEntry, User
from jarvis_guardian.audit import AuditKeys
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)

ACTOR = "system:audit_verify"
FAILED = "audit.verify.failed"
KEYED = "audit.keyed"
# When this process last alerted each owner. Outside the database, so no row
# anyone inserts can silence an alert; after a restart the verified audit
# rows (below) still hold repeats to once a day while the chain is intact.
_last_alert: dict[uuid.UUID, datetime] = {}
ALERT_EVERY = timedelta(hours=24)
_LOCK = 0x4A43  # advisory lock: one verifier at a time across processes
_VERSION = 1
_FIELDS = ("v", "owner_id", "seq", "head", "ts", "kid", "keyed_since")

# Problem codes (stored in the audit entry; no text).
CHAIN_BROKEN = "chain_broken"
TRUNCATED = "truncated"
EDITED = "edited"
CHECKPOINT_MISSING = "checkpoint_missing"
CHECKPOINT_STALE = "checkpoint_stale"
CHECKPOINT_BAD_SIGNATURE = "checkpoint_bad_signature"
CHECKPOINT_UNREADABLE = "checkpoint_unreadable"
DOWNGRADED = "downgraded"


@dataclass(frozen=True)
class Checkpoint:
    """One signed line of the checkpoint file."""

    owner_id: str
    seq: int
    head: str
    ts: str
    kid: str
    keyed_since: int | None = None
    sig: str = ""

    def body(self) -> dict[str, Any]:
        return {
            "v": _VERSION,
            "owner_id": self.owner_id,
            "seq": self.seq,
            "head": self.head,
            "ts": self.ts,
            "kid": self.kid,
            "keyed_since": self.keyed_since,
        }


def _signature(keys: AuditKeys, kid: str, body: Mapping[str, Any]) -> str:
    data = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return hmac.new(keys.checkpoint[kid], data, hashlib.sha256).hexdigest()


def sign(
    keys: AuditKeys,
    owner_id: str,
    seq: int,
    head: str,
    now: datetime,
    keyed_since: int | None = None,
) -> Checkpoint:
    """A checkpoint of ``owner_id``'s head, signed with the primary key."""
    cp = Checkpoint(
        owner_id=owner_id,
        seq=seq,
        head=head,
        ts=now.astimezone(UTC).isoformat(timespec="seconds"),
        kid=keys.primary,
        keyed_since=keyed_since,
    )
    return Checkpoint(**{**cp.__dict__, "sig": _signature(keys, cp.kid, cp.body())})


@dataclass
class FileState:
    """The newest valid checkpoint per owner, plus owners with a bad line."""

    latest: dict[str, Checkpoint] = field(default_factory=dict)
    bad_signature: set[str] = field(default_factory=set)
    unreadable: bool = False  # the file exists but can't be read
    skipped: int = 0  # lines that aren't checkpoints


def read_file(path: Path, keys: AuditKeys) -> FileState:
    """Parse the checkpoint file. A line whose signature fails marks its
    owner (or, unparseable, the whole file) as suspect."""
    state = FileState()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return state
    except OSError:
        state.unreadable = True
        return state
    lines = text.split("\n")
    # The last element is "" for a complete file, or a torn line (the writer
    # died mid-line): neither is a checkpoint.
    for line in lines[:-1]:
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
                keyed_since=_opt_int(raw["keyed_since"]),
                sig=str(raw["sig"]),
            )
        except (ValueError, KeyError, TypeError):
            # Not a checkpoint (a line torn by a crash, then followed by a
            # good one; or junk). It can't stand for a checkpoint, and lost
            # checkpoints are caught by the records, so it is skipped.
            state.skipped += 1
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


def _opt_int(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("keyed_since must be an integer or null")
    return value


def _ends_torn(path: Path) -> bool:
    """Whether the file's last byte isn't a newline (a torn last line)."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                return False
            f.seek(-1, os.SEEK_END)
            return f.read(1) != b"\n"
    except FileNotFoundError:
        return False


def append_line(path: Path, cp: Checkpoint) -> None:
    """Append one checkpoint and fsync it (the file is only ever appended).
    After a torn last line, start on a fresh line."""
    line = json.dumps({**cp.body(), "sig": cp.sig}, sort_keys=True) + "\n"
    if _ends_torn(path):
        line = "\n" + line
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


@dataclass(frozen=True)
class OwnerState:
    """One owner's chain as the job sees it."""

    problems: list[str]
    first_bad: int | None
    head: tuple[int, str] | None
    first_keyed: int | None
    keyed_since: int | None  # recorded earlier (table or file), if any


def _head(db: Session, owner_id: uuid.UUID) -> tuple[int, str] | None:
    row = db.execute(
        select(AuditLogEntry.seq, AuditLogEntry.hash)
        .where(AuditLogEntry.owner_id == owner_id)
        .order_by(AuditLogEntry.seq.desc())
        .limit(1)
    ).first()
    return None if row is None else (row[0], row[1])


def check_owner(
    db: Session,
    owner_id: uuid.UUID,
    file: FileState | None,
    keys: AuditKeys | None,
) -> OwnerState:
    """Verify one owner's chain against everything recorded about it."""
    problems: list[str] = []
    result = audit.verify(db, owner_id)
    first_bad = None
    if not result.ok:
        problems.append(CHAIN_BROKEN)
        first_bad = result.first_bad_seq
    head = _head(db, owner_id)
    first_keyed = db.scalar(
        select(func.min(AuditLogEntry.seq)).where(
            AuditLogEntry.owner_id == owner_id, AuditLogEntry.hash_kid.is_not(None)
        )
    )
    key = str(owner_id)
    cp = file.latest.get(key) if file is not None else None
    recorded_since = db.scalar(
        select(func.min(AuditCheckpoint.keyed_since)).where(
            AuditCheckpoint.owner_id == owner_id
        )
    )
    keyed_since = recorded_since
    if cp is not None and cp.keyed_since is not None:
        keyed_since = cp.keyed_since if keyed_since is None else keyed_since
        if recorded_since is not None and cp.keyed_since != recorded_since:
            problems.append(DOWNGRADED)
    if keyed_since is not None and first_keyed != keyed_since:
        # The keyed part used to start at keyed_since: the chain was rewritten
        # without the key (or cut back to before it).
        problems.append(DOWNGRADED)
        first_bad = first_bad or keyed_since
    if file is not None and keys is not None:
        in_file = db.scalar(
            select(func.max(AuditCheckpoint.seq)).where(
                AuditCheckpoint.owner_id == owner_id,
                AuditCheckpoint.in_file.is_(True),
            )
        )
        if file.unreadable:
            problems.append(CHECKPOINT_UNREADABLE)
        if key in file.bad_signature:
            problems.append(CHECKPOINT_BAD_SIGNATURE)
        if in_file is not None and cp is None:
            problems.append(CHECKPOINT_MISSING)
        elif in_file is not None and cp is not None and cp.seq < in_file:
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
    return OwnerState(sorted(set(problems)), first_bad, head, first_keyed, keyed_since)


def _recently_alerted(
    db: Session,
    owner_id: uuid.UUID,
    now: datetime,
    verified_upto: int | None,
    keyed: bool,
) -> bool:
    """An alert this job wrote in the last day. Only rows inside the verified
    part of the chain count, written by this job, not dated in the future,
    and keyed when keys are set: a row someone inserted can't silence an
    alert."""
    if verified_upto is None or verified_upto < 1:
        return False
    query = (
        select(func.count())
        .select_from(AuditLogEntry)
        .where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.action == FAILED,
            AuditLogEntry.actor == ACTOR,
            AuditLogEntry.seq <= verified_upto,
            AuditLogEntry.ts > now - ALERT_EVERY,
            AuditLogEntry.ts <= now,
        )
    )
    if keyed:
        query = query.where(AuditLogEntry.hash_kid.is_not(None))
    return bool(db.scalar(query))


def owners_to_check(db: Session, file: FileState | None) -> list[uuid.UUID]:
    """Everyone the log is about: entries, checkpoint records, file lines,
    accounts. An owner whose entries were all deleted is still checked."""
    owners: set[uuid.UUID] = set(db.scalars(select(AuditLogEntry.owner_id).distinct()))
    owners |= set(db.scalars(select(AuditCheckpoint.owner_id).distinct()))
    owners |= set(db.scalars(select(User.id)))
    if file is not None:
        for raw in file.latest:
            try:
                owners.add(uuid.UUID(raw))
            except ValueError:
                file.unreadable = True
    return sorted(owners)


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
        owners = owners_to_check(db, file)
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


def _record(
    db: Session,
    owner_id: uuid.UUID,
    seq: int,
    head: str,
    keyed_since: int | None,
    *,
    in_file: bool,
) -> None:
    db.execute(
        pg_insert(AuditCheckpoint)
        .values(
            owner_id=owner_id,
            seq=seq,
            head=head,
            keyed_since=keyed_since,
            in_file=in_file,
        )
        .on_conflict_do_nothing(constraint="uq_audit_checkpoints_owner_seq")
    )


def _mark_keyed(
    factory: sessionmaker[Session], owner_id: uuid.UUID, state: OwnerState, at: datetime
) -> OwnerState:
    """Record where the owner's keyed chain starts, appending a keyed marker
    first if it has no keyed entry yet (closes the unkeyed window for owners
    who do nothing). Done once per owner."""
    with factory() as db, db.begin():
        first = state.first_keyed
        if first is None:
            row = audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action=KEYED,
                target=Ref.of("user", owner_id),
                now=at,
            )
            first = row.seq
        head = _head(db, owner_id)
        assert head is not None  # noqa: S101 - an entry was just ensured
        _record(db, owner_id, head[0], head[1], first, in_file=False)
    return OwnerState(state.problems, state.first_bad, head, first, first)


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
        state = check_owner(db, owner_id, file, keys)
    if state.problems:
        _alert(factory, owner_id, state, at, alert, keyed=keys is not None)
        return OwnerResult(owner_id, tuple(state.problems), state.first_bad)
    if keys is not None and state.keyed_since is None:
        state = _mark_keyed(factory, owner_id, state, at)
    written = None
    head = state.head
    if file is not None and keys is not None and path is not None and head:
        latest = file.latest.get(str(owner_id))
        if latest is None or head[0] > latest.seq:
            cp = sign(keys, str(owner_id), head[0], head[1], at, state.keyed_since)
            append_line(path, cp)
            with factory() as db, db.begin():
                _record(db, owner_id, cp.seq, cp.head, cp.keyed_since, in_file=True)
            written = cp.seq
    return OwnerResult(owner_id, (), checkpointed=written)


def _alert(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    state: OwnerState,
    now: datetime,
    alert: Alert,
    *,
    keyed: bool,
) -> None:
    logger.error(
        "audit verification failed",
        extra={"owner": Ref.of("user", owner_id), "problems": state.problems},
    )
    verified_upto = (
        state.first_bad - 1
        if state.first_bad is not None
        else (state.head[0] if state.head else None)
    )
    last = _last_alert.get(owner_id)
    if last is not None and last <= now < last + ALERT_EVERY:
        return
    with factory() as db, db.begin():
        if _recently_alerted(db, owner_id, now, verified_upto, keyed):
            return
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action=FAILED,
            target=Ref.of("user", owner_id),
            details={"problems": state.problems, "first_bad_seq": state.first_bad},
            now=now,
        )
        alert(db, owner_id)
    _last_alert[owner_id] = now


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
