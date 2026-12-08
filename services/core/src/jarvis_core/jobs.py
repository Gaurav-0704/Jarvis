"""Postgres-backed job queue (#55).

* **Enqueue** is idempotent: ``(owner_id, kind, key)`` is unique, so asking
  twice for the same job (say, the morning brief for 2026-11-25) adds it once.
* **Claim** takes the oldest due job with ``FOR UPDATE SKIP LOCKED``, so
  workers in several processes never take the same job, and gives it a
  lease. A worker that dies lets the lease lapse; the job is then claimed
  again (counted as another attempt).
* **Finish** is fenced on the attempt number: if a lease lapsed and another
  worker took the job over, the first worker's late finish changes nothing.
  Handlers finish the job in the same transaction as their final write
  (:func:`mark_done`), so a delivery happens once even across retries.
* **Failures** retry with backoff, then the job is ``dead``. Only the
  exception's type name is stored; messages can carry user data.
* **Kill switch**: a job whose owner has the kill switch on is ``skipped``
  without running.

Times are the database clock, so workers on different hosts agree.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit, gate, wakeup
from jarvis_core.audit import ref
from jarvis_core.db.models import Job
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)

# The lease outlives the 10-minute Personal CEO run deadline and is renewed
# every RENEW_SECONDS while the worker runs the job, so a slow job (one
# model call can take up to the provider's 5-minute timeout; the verifier
# eval stops itself at 15 minutes) isn't taken over while it finishes.
# Renewal stops at JOB_DEADLINE: a hung worker lets the lease lapse and the
# job is retried.
LEASE = timedelta(minutes=12)
RENEW_SECONDS = 60.0
JOB_DEADLINE = timedelta(minutes=20)
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
SYSTEM_ACTOR = "system"
# Kinds whose handler checks the kill switch itself: the executor (ADR 0022
# D3) and the owner's emergency call, which the kill switch must not stop
# (ADR 0038 D8; stop-all does, checked in the executor).
SELF_GATED_KINDS = frozenset({"execute", "emergency_call"})


@dataclass(frozen=True)
class Claimed:
    """A job a worker holds. ``attempt`` fences every later write."""

    id: uuid.UUID
    owner_id: uuid.UUID
    kind: str
    key: str
    attempt: int
    max_attempts: int


Handler = Callable[[sessionmaker[Session], Claimed], str | None]


def enqueue(
    db: Session,
    *,
    owner_id: uuid.UUID,
    kind: str,
    key: str,
    run_at: datetime | None = None,
) -> bool:
    """Add a job unless it already exists. True if it was added; the worker
    is then woken once the caller commits (#385)."""
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "owner_id": owner_id,
        "kind": kind,
        "key": key,
    }
    if run_at is not None:
        values["run_at"] = run_at
    added = db.scalar(
        pg_insert(Job)
        .values(**values)
        .on_conflict_do_nothing(constraint="uq_jobs_owner_kind_key")
        .returning(Job.id)
    )
    if added is None:
        return False
    if run_at is None:  # due now: a later one waits for the poll anyway
        wakeup.wake(db)
    return True


def _bury_expired(db: Session) -> None:
    """Running jobs whose lease lapsed with no attempts left are dead."""
    db.execute(
        update(Job)
        .where(
            Job.status == "running",
            Job.lease_until < func.now(),
            Job.attempts >= Job.max_attempts,
        )
        .values(status="dead", finished_at=func.now(), last_error="LeaseExpired")
    )


def claim(db: Session) -> Claimed | None:
    """Take the oldest due job (queued, or running with a lapsed lease)."""
    _bury_expired(db)
    due = (
        select(Job.id)
        .where(
            or_(
                and_(Job.status == "queued", Job.run_at <= func.now()),
                and_(
                    Job.status == "running",
                    Job.lease_until < func.now(),
                    Job.attempts < Job.max_attempts,
                ),
            )
        )
        .order_by(Job.run_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    row = db.execute(
        update(Job)
        .where(Job.id == due)
        .values(
            status="running",
            attempts=Job.attempts + 1,
            lease_until=func.now() + LEASE,
        )
        .returning(
            Job.id, Job.owner_id, Job.kind, Job.key, Job.attempts, Job.max_attempts
        )
    ).first()
    if row is None:
        return None
    return Claimed(*row)


def _fenced(job: Claimed) -> ColumnElement[bool]:
    return and_(Job.id == job.id, Job.status == "running", Job.attempts == job.attempt)


def mark_done(db: Session, job: Claimed, outcome: str, *, status: str = "done") -> bool:
    """Finish ``job`` in the caller's transaction. False (and nothing
    written) if this worker no longer holds it."""
    finished = db.scalar(
        update(Job)
        .where(_fenced(job))
        .values(status=status, outcome=outcome, finished_at=func.now())
        .returning(Job.id)
    )
    if finished is None:
        return False
    audit.append(
        db,
        owner_id=job.owner_id,
        actor=SYSTEM_ACTOR,
        action=f"job.{job.kind}",
        target=Ref.of("job", job.id),
        details={"outcome": outcome, "status": status, "attempt": job.attempt},
    )
    return True


def _fail(db: Session, job: Claimed, exc: BaseException) -> None:
    error = type(exc).__name__[:80]
    if job.attempt < job.max_attempts:
        delay = BACKOFF[min(job.attempt, len(BACKOFF)) - 1]
        db.execute(
            update(Job)
            .where(_fenced(job))
            .values(
                status="queued",
                run_at=func.now() + delay,
                lease_until=None,
                last_error=error,
            )
        )
        return
    if db.scalar(
        update(Job)
        .where(_fenced(job))
        .values(status="dead", last_error=error, finished_at=func.now())
        .returning(Job.id)
    ):
        audit.append(
            db,
            owner_id=job.owner_id,
            actor=SYSTEM_ACTOR,
            action=f"job.{job.kind}",
            target=Ref.of("job", job.id),
            details={"status": "dead", "error": error, "attempt": job.attempt},
        )


def renew(db: Session, job: Claimed) -> bool:
    """Extend the lease (fenced). False if this worker no longer holds it."""
    return (
        db.scalar(
            update(Job)
            .where(_fenced(job))
            .values(lease_until=func.now() + LEASE)
            .returning(Job.id)
        )
        is not None
    )


class LeaseKeeper:
    """Renews a job's lease from a daemon thread while the job runs, up to
    ``deadline`` after it started. Never raises."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        job: Claimed,
        every: float = RENEW_SECONDS,
        deadline: timedelta = JOB_DEADLINE,
    ) -> None:
        self._factory = factory
        self._job = job
        self._every = every
        self._deadline = deadline.total_seconds()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="job-lease", daemon=True
        )

    def _loop(self) -> None:
        started = time.monotonic()
        while not self._stop.wait(self._every):
            if time.monotonic() - started >= self._deadline:
                return  # let the lease lapse: the job will be retried
            try:
                with self._factory() as db, db.begin():
                    if not renew(db, self._job):
                        return  # taken over or finished
            except Exception as exc:
                logger.warning(
                    "job lease renewal failed", extra={"error": type(exc).__name__}
                )

    def __enter__(self) -> LeaseKeeper:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def run_one(factory: sessionmaker[Session], handlers: dict[str, Handler]) -> bool:
    """Claim and run one job. False when nothing was due."""
    with factory() as db, db.begin():
        job = claim(db)
    if job is None:
        return False
    try:
        with factory() as db, db.begin():
            # The executor checks the kill switch itself and records the
            # refusal on the approval (ADR 0022 D3; owner-alarm kinds pass).
            if job.kind not in SELF_GATED_KINDS and gate.kill_switch_on(
                db, job.owner_id
            ):
                mark_done(db, job, "paused", status="skipped")
                return True
        with LeaseKeeper(factory, job):
            outcome = handlers[job.kind](factory, job)
        if outcome is not None:  # the handler didn't finish it itself
            with factory() as db, db.begin():
                mark_done(db, job, outcome)
    except Exception as exc:
        logger.warning(
            "job failed",
            extra={"job": ref(job.id), "kind": job.kind, "error": type(exc).__name__},
        )
        with factory() as db, db.begin():
            _fail(db, job, exc)
    return True


def run_due(
    factory: sessionmaker[Session], handlers: dict[str, Handler], limit: int = 50
) -> int:
    """Run due jobs until none are left (or ``limit``). Returns how many."""
    done = 0
    while done < limit and run_one(factory, handlers):
        done += 1
    return done
