"""What happens when the egress allowlist refuses a request (#69, ADR 0020).

:mod:`jarvis_guardian.egress` already logged it (purpose, host and reason;
never a path, query or body). For a request made on an owner's behalf this
handler also:

* appends an ``egress.blocked`` entry to that owner's audit log (code-written,
  hash-chained), naming the host and the reason;
* tells the owner once per host per day with a fixed push (no host in the
  push: it crosses a third-party push service).

It runs in its own transaction and never raises; the push goes out after
that commits, holding no audit lock (#175): a failed report must never
turn a refusal into an allowed request (the egress module raises regardless).
"""

from __future__ import annotations

import contextvars
import hashlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db.models import EgressBlock
from jarvis_core.push import service as push
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)
ACTOR = "system:egress"

# Set while a report is being written: a push sent by the report that is
# itself refused is only logged, not reported again (no recursion).
_reporting: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "egress_reporting", default=False
)

Notify = Callable[[Session, uuid.UUID, push.Kind, datetime], None]


def host_digest(host: str) -> str:
    """SHA-256 (hex) of the lower-cased host."""
    return hashlib.sha256(host.lower().encode()).hexdigest()


def make_handler(
    factory: sessionmaker[Session],
    notify: Notify | None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> egress.BlockHandler:
    """The handler the app installs with :func:`egress.set_block_handler`."""

    def handle(block: egress.Block) -> None:
        if block.owner_id is None or _reporting.get():
            return  # logged by the egress module
        when = now()
        token = _reporting.set(True)
        try:
            with factory() as db, db.begin():
                first = (
                    db.scalar(
                        pg_insert(EgressBlock)
                        .values(
                            owner_id=block.owner_id,
                            day=when.date(),
                            host_digest=host_digest(block.host),
                        )
                        .on_conflict_do_nothing(
                            constraint="uq_egress_blocks_owner_day_host"
                        )
                        .returning(EgressBlock.id)
                    )
                    is not None
                )
                audit.append(
                    db,
                    owner_id=block.owner_id,
                    actor=ACTOR,
                    action="egress.blocked",
                    target=Ref.of("egress", block.purpose.value),
                    details={
                        "host": block.host,
                        "reason": block.reason,
                        "first_today": first,
                    },
                    now=when,
                )
            if first and notify is not None:
                with factory() as db, db.begin():
                    notify(db, block.owner_id, push.Kind.EGRESS_BLOCKED, when)
        except Exception as exc:
            logger.error(
                "egress block not recorded", extra={"error": type(exc).__name__}
            )
        finally:
            _reporting.reset(token)

    return handle
