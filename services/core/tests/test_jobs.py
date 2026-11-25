"""Job queue (#55): idempotent enqueue, SKIP LOCKED claims, leases,
retries, fencing, kill switch."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import jobs
from jarvis_core.db.models import AuditLogEntry, Job, User, UserSettings
from jarvis_core.jobs import Claimed


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM jobs"))
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


def _owner(factory: sessionmaker[Session], *, kill: bool = False) -> uuid.UUID:
    with factory() as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, kill_switch=kill))
    return uid


def _job(factory: sessionmaker[Session], job_id: uuid.UUID) -> Job:
    with factory() as db:
        row = db.get(Job, job_id)
        assert row is not None
        return row


def _add(factory: sessionmaker[Session], owner: uuid.UUID, key: str = "k") -> uuid.UUID:
    with factory() as db, db.begin():
        assert jobs.enqueue(db, owner_id=owner, kind="nudge", key=key)
        return db.scalars(
            select(Job.id).where(Job.owner_id == owner, Job.key == key)
        ).one()


class Recorder:
    def __init__(self, error: BaseException | None = None) -> None:
        self.ran: list[Claimed] = []
        self.error = error

    def __call__(self, factory: Any, job: Claimed) -> str | None:
        self.ran.append(job)
        if self.error is not None:
            raise self.error
        return "ok"


def test_enqueue_is_idempotent(factory: sessionmaker[Session]) -> None:
    owner = _owner(factory)
    _add(factory, owner)
    with factory() as db, db.begin():
        assert not jobs.enqueue(db, owner_id=owner, kind="nudge", key="k")
        assert jobs.enqueue(db, owner_id=owner, kind="nudge", key="other")
    with factory() as db:
        assert len(db.scalars(select(Job).where(Job.owner_id == owner)).all()) == 2


def test_a_job_runs_once_and_is_audited(factory: sessionmaker[Session]) -> None:
    owner = _owner(factory)
    job_id = _add(factory, owner)
    handler = Recorder()
    assert jobs.run_due(factory, {"nudge": handler}) == 1
    assert jobs.run_due(factory, {"nudge": handler}) == 0
    assert [j.id for j in handler.ran] == [job_id]
    row = _job(factory, job_id)
    assert (row.status, row.outcome, row.attempts) == ("done", "ok", 1)
    with factory() as db:
        (entry,) = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner, AuditLogEntry.action == "job.nudge"
            )
        ).all()
    assert (entry.actor, entry.target) == ("system", f"job:{job_id}")


def test_future_jobs_wait(factory: sessionmaker[Session]) -> None:
    owner = _owner(factory)
    job_id = _add(factory, owner)
    with factory() as db, db.begin():
        db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(run_at=text("now() + interval '1 hour'"))
        )
    handler = Recorder()
    assert jobs.run_due(factory, {"nudge": handler}) == 0
    assert handler.ran == []


def test_concurrent_claims_never_share_a_job(factory: sessionmaker[Session]) -> None:
    """SKIP LOCKED: while one worker holds a job's row lock, another worker
    takes the next job (or nothing), never the same one."""
    owner = _owner(factory)
    first, second = _add(factory, owner, "a"), _add(factory, owner, "b")
    holder = factory()
    holder.begin()
    try:
        held = jobs.claim(holder)  # row locked until holder commits
        assert held is not None
        with factory() as db, db.begin():
            other = jobs.claim(db)
            assert other is not None and other.id != held.id
        with factory() as db, db.begin():
            assert jobs.claim(db) is None  # both taken
    finally:
        holder.rollback()
        holder.close()
    assert {held.id, other.id} == {first, second}


def test_failures_retry_with_backoff_then_die(
    factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    owner = _owner(factory)
    job_id = _add(factory, owner)
    handler = Recorder(error=RuntimeError("Maya's secret plans"))
    with caplog.at_level(logging.DEBUG):
        assert jobs.run_one(factory, {"nudge": handler})
    row = _job(factory, job_id)
    assert (row.status, row.attempts, row.last_error) == ("queued", 1, "RuntimeError")
    with factory() as db:
        assert db.scalar(
            text("SELECT run_at > now() FROM jobs WHERE id = :i"), {"i": job_id}
        )
    for _ in range(2):  # skip the backoff waits
        with factory() as db, db.begin():
            db.execute(update(Job).where(Job.id == job_id).values(run_at=text("now()")))
        jobs.run_one(factory, {"nudge": handler})
    row = _job(factory, job_id)
    assert (row.status, row.attempts) == ("dead", 3)
    assert len(handler.ran) == 3
    assert any(r.getMessage() == "job failed" for r in caplog.records)  # control
    assert "Maya" not in caplog.text
    with factory() as db:
        (entry,) = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner, AuditLogEntry.action == "job.nudge"
            )
        ).all()
    assert entry.details == {"status": "dead", "error": "RuntimeError", "attempt": 3}


def test_a_lapsed_lease_is_reclaimed_and_the_old_worker_is_fenced(
    factory: sessionmaker[Session],
) -> None:
    owner = _owner(factory)
    job_id = _add(factory, owner)
    with factory() as db, db.begin():
        stale = jobs.claim(db)
    assert stale is not None and stale.attempt == 1
    with factory() as db, db.begin():
        db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(lease_until=text("now() - interval '1 second'"))
        )
        fresh = jobs.claim(db)
    assert fresh is not None and (fresh.id, fresh.attempt) == (job_id, 2)
    with factory() as db, db.begin():
        assert not jobs.mark_done(db, stale, "late")  # fenced out
        assert jobs.mark_done(db, fresh, "ok")
    assert _job(factory, job_id).outcome == "ok"


def test_a_lapsed_lease_with_no_attempts_left_is_dead(
    factory: sessionmaker[Session],
) -> None:
    owner = _owner(factory)
    job_id = _add(factory, owner)
    with factory() as db, db.begin():
        db.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(
                status="running",
                attempts=3,
                lease_until=text("now() - interval '1 second'"),
            )
        )
    handler = Recorder()
    assert jobs.run_due(factory, {"nudge": handler}) == 0
    assert handler.ran == []
    assert (_job(factory, job_id).status, _job(factory, job_id).last_error) == (
        "dead",
        "LeaseExpired",
    )


def test_kill_switch_skips_without_running(factory: sessionmaker[Session]) -> None:
    paused = _owner(factory, kill=True)
    live = _owner(factory)
    paused_job, live_job = _add(factory, paused), _add(factory, live)
    handler = Recorder()
    jobs.run_due(factory, {"nudge": handler})
    assert [j.id for j in handler.ran] == [live_job]  # control: live one ran
    row = _job(factory, paused_job)
    assert (row.status, row.outcome) == ("skipped", "paused")


def test_the_lease_outlives_the_run_deadline() -> None:
    from jarvis_core import personal

    assert jobs.LEASE == timedelta(minutes=12) > personal.RUN_DEADLINE
    assert timedelta(seconds=900) < jobs.JOB_DEADLINE  # the provider timeout


def _lease_left(factory: sessionmaker[Session], job_id: uuid.UUID) -> float:
    with factory() as db:
        return float(
            db.scalar(
                text(
                    "SELECT extract(epoch FROM lease_until - now())"
                    " FROM jobs WHERE id = :i"
                ),
                {"i": job_id},
            )
        )


def test_a_slow_job_keeps_its_lease_and_is_not_taken_over(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lease is renewed while the handler runs: another worker that
    checks mid-run finds nothing to claim, even after the original lease
    would have lapsed."""
    monkeypatch.setattr(jobs, "LEASE", timedelta(seconds=1))
    monkeypatch.setattr(jobs, "RENEW_SECONDS", 0.2)
    owner = _owner(factory)
    job_id = _add(factory, owner)
    seen: list[Claimed | None] = []

    def slow(f: Any, job: Claimed) -> str:
        time.sleep(1.6)  # longer than the 1 s lease
        with factory() as db, db.begin():
            seen.append(jobs.claim(db))  # another worker tries mid-run
        return "ok"

    original = jobs.LeaseKeeper.__init__

    def keeper(self: Any, f: Any, job: Claimed, every: float = 0.2, **kw: Any) -> None:
        original(self, f, job, every=every, **kw)

    monkeypatch.setattr(jobs.LeaseKeeper, "__init__", keeper)
    assert jobs.run_one(factory, {"nudge": slow})
    assert seen == [None]
    row = _job(factory, job_id)
    assert (row.status, row.attempts) == ("done", 1)


def test_renewal_stops_at_the_deadline_and_when_fenced_out(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "LEASE", timedelta(seconds=30))
    owner = _owner(factory)
    job_id = _add(factory, owner)
    with factory() as db, db.begin():
        job = jobs.claim(db)
    assert job is not None
    with factory() as db, db.begin():  # shorten, then let the keeper renew
        db.execute(
            update(Job).where(Job.id == job_id).values(lease_until=text("now()"))
        )
    with jobs.LeaseKeeper(factory, job, every=0.1, deadline=timedelta(seconds=10)):
        time.sleep(0.4)
    assert _lease_left(factory, job_id) > 20  # renewed (control)

    with factory() as db, db.begin():
        db.execute(
            update(Job).where(Job.id == job_id).values(lease_until=text("now()"))
        )
    with jobs.LeaseKeeper(factory, job, every=0.1, deadline=timedelta(seconds=0.05)):
        time.sleep(0.4)
    assert _lease_left(factory, job_id) <= 0.5  # past its deadline: not renewed

    with factory() as db, db.begin():  # another worker holds attempt 2 now
        db.execute(update(Job).where(Job.id == job_id).values(attempts=2))
        assert not jobs.renew(db, job)
