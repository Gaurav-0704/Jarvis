"""Wake the job worker at once when a job is added (#385).

The worker polls every ``JOB_POLL_SECONDS``, so an approved action could
wait that long to run. :func:`wake` cuts the wait:

* **In this process**: once the caller's transaction commits, a
  ``threading.Event`` is set, and the worker loop runs due jobs at once.
* **In other processes**: ``NOTIFY jarvis_jobs`` in the same transaction.
  Postgres delivers it only on commit (never for a rolled-back job). Each
  process with jobs on holds one ``LISTEN`` connection (:class:`Listener`)
  that sets its own event.

Polling stays as the fallback: a notification lost while the listener
reconnects (or the in-process event missed) is picked up by the next poll.
The payload is empty; the worker reads the queue, as when it polls.

With jobs off in this process (:func:`enable` not called), :func:`wake`
does nothing.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import psycopg
from sqlalchemy import event, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

CHANNEL = "jarvis_jobs"
_PENDING = "jarvis_wake"  # Session.info flag: set the event on commit
RETRY_SECONDS = 5.0

signal = threading.Event()
_enabled = False


def enable() -> None:
    """Jobs run in this process: :func:`wake` notifies from now on."""
    global _enabled
    _enabled = True


def disable() -> None:
    global _enabled
    _enabled = False


def wake(db: Session) -> None:
    """Wake the worker once ``db``'s transaction commits. A no-op with
    jobs off in this process."""
    if not _enabled:
        return
    db.execute(text("SELECT pg_notify(:channel, '')"), {"channel": CHANNEL})
    db.info[_PENDING] = True


@event.listens_for(Session, "after_commit")
def _after_commit(db: Session) -> None:
    if db.info.pop(_PENDING, False):
        signal.set()


@event.listens_for(Session, "after_rollback")
def _after_rollback(db: Session) -> None:
    db.info.pop(_PENDING, None)


def listen_url(url: URL) -> str:
    """The engine's URL for a plain psycopg connection (no SQLAlchemy
    driver suffix). Holds the password: never log it."""
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


class Listener:
    """One ``LISTEN`` connection for this process, on a daemon thread. It
    reconnects after an error; on (re)connect it sets the event once, since
    a notification sent while it was away is lost. Never raises."""

    def __init__(
        self,
        url: str,
        on_wake: Callable[[], object] = signal.set,
        retry: float = RETRY_SECONDS,
    ) -> None:
        self._url = url
        self._on_wake = on_wake
        self._retry = retry
        self._stop = threading.Event()
        self.connected = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="job-listen", daemon=True
        )

    def start(self) -> Listener:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                with psycopg.connect(self._url, autocommit=True) as conn:
                    conn.execute("LISTEN jarvis_jobs")  # CHANNEL
                    self.connected.set()
                    self._on_wake()  # anything sent while not listening
                    while not self._stop.is_set():
                        for _ in conn.notifies(timeout=1.0):
                            self._on_wake()
            except Exception as exc:
                logger.warning(
                    "job listener disconnected", extra={"error": type(exc).__name__}
                )
            self.connected.clear()
            self._stop.wait(self._retry)
