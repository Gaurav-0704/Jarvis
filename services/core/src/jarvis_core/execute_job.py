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
    from jarvis_executor import (
        sweep_answers,
        sweep_applies,
        sweep_calls,
        sweep_holds,
        sweep_interrupted,
    )

    at = now or datetime.now(UTC)
    return (
        sweep_interrupted(factory, older_than=STALE_AFTER, now=at)
        + sweep_calls(factory, older_than=STALE_AFTER, now=at)
        + sweep_answers(factory, older_than=STALE_AFTER, now=at)
        + sweep_holds(factory, older_than=STALE_AFTER, now=at)
        + sweep_applies(factory, older_than=STALE_AFTER, now=at)
    )


def handlers(settings: Settings | None) -> dict[str, Handler]:
    """The ``execute`` handler, bound to this process's settings."""

    def execute(factory: sessionmaker[Session], job: Claimed) -> str | None:
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute as run

        outcome = run(factory, settings, uuid.UUID(job.key))
        if outcome == "executed":
            # A web.fetch card's pages go to the quarantined reader next
            # (Phase 5 slice 3b, ADR 0029); other kinds are untouched.
            from jarvis_core import engineering_filing, web_research

            with factory() as db, db.begin():
                web_research.queue_read(db, job.owner_id, uuid.UUID(job.key))
                # A filed Engineering issue marks its item (ADR 0040).
                engineering_filing.mark_filed(db, uuid.UUID(job.key))
        return outcome[:32]

    def emergency_call(factory: sessionmaker[Session], job: Claimed) -> str | None:
        """Phase 8 (ADR 0038): one queued call to the owner."""
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute_alarm

        return execute_alarm(factory, settings, uuid.UUID(job.key))[:32]

    def freebusy_answer(factory: sessionmaker[Session], job: Claimed) -> str | None:
        """Phase 10 slice 4c: answer one peer's free/busy query, only under
        the owner's standing approval for that peer."""
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute_freebusy

        return execute_freebusy(factory, settings, uuid.UUID(job.key))[:32]

    def meeting_hold(factory: sessionmaker[Session], job: Claimed) -> str | None:
        """Phase 10 slice 4d: the hold on the asking owner's calendar after
        the peer accepted, under the owner's signed request."""
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute_hold

        return execute_hold(factory, settings, uuid.UUID(job.key))[:32]

    return {
        "execute": execute,
        "emergency_call": emergency_call,
        "freebusy_answer": freebusy_answer,
        "meeting_hold": meeting_hold,
    }
