"""Per-owner advisory locks with a bounded wait.

Keys are 64-bit: ``hashtextextended(owner_id, namespace)``, so two owners
share a lock only on a 64-bit hash collision (and even then they merely
wait for each other; correctness never depends on the key being unique).
Each user of a lock picks its own ``namespace`` seed.

The wait is bounded with ``SET LOCAL lock_timeout`` for the lock statement
only; the previous value is restored right after, so the rest of the
caller's transaction is unchanged. A timeout raises :class:`LockTimeoutError`
and the caller's transaction is aborted, so whatever it was doing fails
with it. A hang (for example a second session waiting on a lock its own
request already holds, which Postgres can't detect as a deadlock) becomes
a clear error instead.
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

DEFAULT_TIMEOUT = "5s"
_TIMEOUT = re.compile(r"[1-9][0-9]{0,5}(ms|s)")
LOCK_NOT_AVAILABLE = "55P03"


class LockTimeoutError(RuntimeError):
    """An advisory lock wasn't granted within the timeout."""


def lock_owner(
    session: Session,
    namespace: int,
    owner_id: uuid.UUID,
    *,
    timeout: str = DEFAULT_TIMEOUT,
) -> None:
    """Take ``owner_id``'s transaction-scoped lock in ``namespace``."""
    if not _TIMEOUT.fullmatch(timeout):  # it's put into SQL text below
        msg = "timeout must look like 5s or 200ms"
        raise ValueError(msg)
    previous = session.scalar(text("SELECT current_setting('lock_timeout')"))
    session.execute(text(f"SET LOCAL lock_timeout = '{timeout}'"))
    try:
        session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(str(owner_id), namespace)
                )
            )
        )
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE:
            msg = f"owner lock not granted within {timeout}"
            raise LockTimeoutError(msg) from None
        raise
    session.execute(select(func.set_config("lock_timeout", previous, True)))
