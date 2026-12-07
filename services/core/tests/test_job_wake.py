"""Waking the job worker at once when a job is added (#385): an in-process
event, LISTEN/NOTIFY for other processes, and polling as the fallback."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from signing_client import SigningTestClient as TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import app as app_module
from jarvis_core import daily, execute_job, jobs, wakeup
from jarvis_core.app import create_app
from jarvis_core.db.models import User, UserSettings
from jarvis_core.settings import Settings


@pytest.fixture(autouse=True)
def _fresh_wakeup() -> Iterator[None]:
    wakeup.disable()
    wakeup.signal.clear()
    yield
    wakeup.disable()
    wakeup.signal.clear()


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM jobs"))
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


def _owner(factory: sessionmaker[Session]) -> uuid.UUID:
    uid = uuid.uuid4()
    with factory() as db, db.begin():
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid))
    return uid


class Inbox:
    """A LISTEN connection of the test's own: what other processes see."""

    def __init__(self, engine: Engine) -> None:
        self.conn = psycopg.connect(wakeup.listen_url(engine.url), autocommit=True)
        self.conn.execute("LISTEN jarvis_jobs")

    def received(self, wait: float = 0.5) -> int:
        return sum(1 for _ in self.conn.notifies(timeout=wait))

    def close(self) -> None:
        self.conn.close()


@pytest.fixture
def inbox(migrated_engine: Engine) -> Iterator[Inbox]:
    box = Inbox(migrated_engine)
    yield box
    box.close()


def _enqueue(
    factory: sessionmaker[Session], owner: uuid.UUID, *, commit: bool = True, **kw: Any
) -> bool:
    db = factory()
    try:
        db.begin()
        added = jobs.enqueue(
            db, owner_id=owner, kind="execute", key=str(uuid.uuid4()), **kw
        )
        if commit:
            db.commit()
        else:
            db.rollback()
        return added
    finally:
        db.close()


# --- wake() ------------------------------------------------------------------


def test_with_jobs_off_a_new_job_wakes_nothing(
    factory: sessionmaker[Session], inbox: Inbox
) -> None:
    assert _enqueue(factory, _owner(factory))
    assert not wakeup.signal.is_set()
    assert inbox.received() == 0


def test_a_committed_job_wakes_this_process_and_others(
    factory: sessionmaker[Session], inbox: Inbox
) -> None:
    owner = _owner(factory)
    wakeup.enable()
    assert _enqueue(factory, owner)
    assert wakeup.signal.is_set()
    assert inbox.received() == 1


def test_a_rolled_back_job_wakes_nothing(
    factory: sessionmaker[Session], inbox: Inbox
) -> None:
    owner = _owner(factory)
    wakeup.enable()
    _enqueue(factory, owner, commit=False)
    assert not wakeup.signal.is_set()
    assert inbox.received() == 0
    # The flag doesn't leak into the session's next commit either.
    db = factory()
    with db.begin():
        db.execute(text("SELECT 1"))
    db.close()
    assert not wakeup.signal.is_set()


def test_no_wake_for_a_duplicate_or_a_later_job(
    factory: sessionmaker[Session], inbox: Inbox
) -> None:
    owner = _owner(factory)
    wakeup.enable()
    with factory() as db, db.begin():
        assert jobs.enqueue(db, owner_id=owner, kind="execute", key="same")
    wakeup.signal.clear()
    assert inbox.received() == 1
    with factory() as db, db.begin():
        assert not jobs.enqueue(db, owner_id=owner, kind="execute", key="same")
    later = datetime.now(UTC) + timedelta(hours=1)
    assert _enqueue(factory, owner, run_at=later)
    assert not wakeup.signal.is_set()
    assert inbox.received() == 0


# --- the listener -------------------------------------------------------------


def _wait(predicate: Callable[[], bool], seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_the_listener_hears_another_process_and_reconnects(
    migrated_engine: Engine,
) -> None:
    calls: list[float] = []
    listener = wakeup.Listener(
        wakeup.listen_url(migrated_engine.url),
        on_wake=lambda: calls.append(time.monotonic()),
        retry=0.1,
    ).start()
    try:
        assert listener.connected.wait(5)
        assert _wait(lambda: len(calls) == 1)  # once on connect
        with migrated_engine.begin() as conn:
            conn.execute(text("NOTIFY jarvis_jobs"))
        assert _wait(lambda: len(calls) == 2)
        # The connection drops (a restart, a network blip): it reconnects,
        # and wakes once more for what it may have missed meanwhile.
        with migrated_engine.begin() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(:pid)"),
                {"pid": listener.backend_pid},
            )
        assert _wait(lambda: len(calls) >= 3)
        assert _wait(listener.connected.is_set)
        before = len(calls)
        with migrated_engine.begin() as conn:
            conn.execute(text("NOTIFY jarvis_jobs"))
        assert _wait(lambda: len(calls) == before + 1)
    finally:
        listener.stop()


def test_the_listener_url_names_no_driver(migrated_engine: Engine) -> None:
    assert wakeup.listen_url(migrated_engine.url).startswith("postgresql://")


# --- the worker loop ------------------------------------------------------------


class Ran:
    def __init__(self) -> None:
        self.keys: dict[str, float] = {}
        self.lock = threading.Lock()

    def __call__(self, factory: Any, job: jobs.Claimed) -> str:
        with self.lock:
            self.keys[job.key] = time.monotonic()
        return "ok"


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> Ran:
    recorder = Ran()
    monkeypatch.setattr(execute_job, "handlers", lambda settings: {"execute": recorder})
    return recorder


@pytest.fixture
def jobs_app(app_settings: Settings, migrated_engine: Engine) -> Iterator[Any]:
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM jobs"))
    app = create_app(app_settings.model_copy(update={"run_jobs": True}))
    yield app
    app.state.engine.dispose()


LISTENING = text(
    "SELECT count(*) > 0 FROM pg_stat_activity WHERE query = 'LISTEN jarvis_jobs'"
)


def _started(app: Any) -> None:
    """Wait for the first tick and the LISTEN connection."""
    assert _wait(lambda: app.state.worker.status() == "ok")

    def listening() -> bool:
        with app.state.session_factory() as db:
            return bool(db.scalar(LISTENING))

    assert _wait(listening)


def test_an_approved_action_runs_at_once_not_at_the_next_poll(
    jobs_app: Any, ran: Ran, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "JOB_POLL_SECONDS", 30.0)
    owner = _owner(jobs_app.state.session_factory)
    with TestClient(jobs_app):
        _started(jobs_app)
        for _ in range(3):  # and again: each wake re-arms
            key = str(uuid.uuid4())
            with jobs_app.state.session_factory() as db, db.begin():
                jobs.enqueue(db, owner_id=owner, kind="execute", key=key)
            added = time.monotonic()
            assert _wait(lambda: key in ran.keys, seconds=5)  # noqa: B023
            assert ran.keys[key] - added < 2


def test_a_notification_from_another_process_wakes_the_worker(
    jobs_app: Any, ran: Ran, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "JOB_POLL_SECONDS", 30.0)
    factory = jobs_app.state.session_factory
    owner = _owner(factory)
    with TestClient(jobs_app):
        _started(jobs_app)
        # Another instance adds the job: only its NOTIFY reaches this one.
        monkeypatch.setattr(wakeup, "_enabled", False)
        key = str(uuid.uuid4())
        with factory() as db, db.begin():
            jobs.enqueue(db, owner_id=owner, kind="execute", key=key)
            db.execute(text("NOTIFY jarvis_jobs"))
        assert _wait(lambda: key in ran.keys, seconds=5)


def test_a_lost_notification_is_picked_up_by_the_poll(
    jobs_app: Any, ran: Ran, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "JOB_POLL_SECONDS", 2.0)
    ticks: list[float] = []
    real_tick = app_module._jobs_once

    def counted(app: Any) -> None:
        real_tick(app)
        ticks.append(time.monotonic())

    monkeypatch.setattr(app_module, "_jobs_once", counted)
    factory = jobs_app.state.session_factory
    owner = _owner(factory)
    with TestClient(jobs_app):
        _started(jobs_app)
        # No wake at all: neither the event nor a NOTIFY.
        monkeypatch.setattr(wakeup, "wake", lambda db: None)
        # Right after a tick, so the next poll is ~2 s away, not inside the
        # check below.
        seen = len(ticks)
        assert _wait(lambda: len(ticks) > seen, seconds=5)
        key = str(uuid.uuid4())
        with factory() as db, db.begin():
            jobs.enqueue(db, owner_id=owner, kind="execute", key=key)
        added = time.monotonic()
        time.sleep(0.5)
        assert key not in ran.keys  # not woken
        assert _wait(lambda: key in ran.keys, seconds=5)
        assert ran.keys[key] - added >= 0.5


def test_a_failing_woken_run_does_not_stop_the_worker(
    jobs_app: Any, ran: Ran, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "JOB_POLL_SECONDS", 30.0)
    real = daily.run_jobs
    calls = {"n": 0}

    def flaky(*args: Any) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database blip")
        return int(real(*args))

    factory = jobs_app.state.session_factory
    owner = _owner(factory)
    with TestClient(jobs_app):
        _started(jobs_app)  # the first full tick has run: the next is in 30 s
        monkeypatch.setattr(daily, "run_jobs", flaky)
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        with factory() as db, db.begin():
            jobs.enqueue(db, owner_id=owner, kind="execute", key=first)
        assert _wait(lambda: calls["n"] >= 1)
        with factory() as db, db.begin():
            jobs.enqueue(db, owner_id=owner, kind="execute", key=second)
        # The next wake runs both.
        assert _wait(lambda: first in ran.keys and second in ran.keys, seconds=5)
