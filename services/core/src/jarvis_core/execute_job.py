"""The ``execute`` job: the one place the core hands an approved action to
the executor (ADR 0022 D1). A repo test keeps every other module from
importing ``jarvis_executor``."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.jobs import JOB_DEADLINE, Claimed, Handler
from jarvis_core.settings import Settings

# Longer than any execute job can hold its lease (renewal stops at the job
# deadline), so a row still ``executing`` after this is certainly stuck.
STALE_AFTER = JOB_DEADLINE + timedelta(minutes=5)


def sweep(factory: sessionmaker[Session], now: datetime | None = None) -> int:
    """Mark stuck executions failed (ADR 0022 D4). Run by the app's sweeper."""
    from jarvis_executor import sweep_calls, sweep_interrupted

    at = now or datetime.now(UTC)
    return sweep_interrupted(factory, older_than=STALE_AFTER, now=at) + sweep_calls(
        factory, older_than=STALE_AFTER, now=at
    )


def handlers(settings: Settings | None) -> dict[str, Handler]:
    """The ``execute`` handler, bound to this process's settings."""

    def execute(factory: sessionmaker[Session], job: Claimed) -> str | None:
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute as run

        return run(factory, settings, uuid.UUID(job.key))[:32]

    def emergency_call(factory: sessionmaker[Session], job: Claimed) -> str | None:
        """Phase 8 (ADR 0038): one queued call to the owner."""
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute_alarm

        return execute_alarm(factory, settings, uuid.UUID(job.key))[:32]

    return {"execute": execute, "emergency_call": emergency_call}
