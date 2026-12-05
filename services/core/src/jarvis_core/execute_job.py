"""The ``execute`` job: the one place the core hands an approved action to
the executor (ADR 0022 D1). A repo test keeps every other module from
importing ``jarvis_executor``."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.jobs import Claimed, Handler
from jarvis_core.settings import Settings


def handlers(settings: Settings | None) -> dict[str, Handler]:
    """The ``execute`` handler, bound to this process's settings."""

    def execute(factory: sessionmaker[Session], job: Claimed) -> str | None:
        if settings is None:
            return "not_configured"
        from jarvis_executor import execute as run

        return run(factory, settings, uuid.UUID(job.key))[:32]

    return {"execute": execute}
