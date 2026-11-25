"""The verification desk in the service (#56): sources, records, API shape.

``packages/verify`` holds the checks; this module gives them what only the
service knows (which sources exist and belong to the owner, and their text)
and stores the outcome next to the message the owner sees.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Sequence

from jarvis_verify import Claim, Report
from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_agents.life_admin import Item, ItemKind
from jarvis_agents.thread import ThreadMessage
from jarvis_core import audit
from jarvis_core.db.models import Capture, Message, Verification
from jarvis_guardian.dlp import Ref

PERSON_KINDS = {ItemKind.COMMITMENT, ItemKind.WANT, ItemKind.DATE}


def claims_from_items(items: Sequence[Item]) -> list[Claim]:
    """Life Admin items as claims: ``I1``, ``I2``..."""
    return [
        Claim(
            ref=f"I{i + 1}",
            kind=item.kind.value,
            text=item.text,
            sources=item.sources,
            people=(item.who,) if item.kind in PERSON_KINDS and item.who else (),
            due=item.due,
        )
        for i, item in enumerate(items)
    ]


def source_text(thread: Iterable[ThreadMessage]) -> dict[str, str]:
    """Source id -> text, for the owner's messages in the thread."""
    return {m.source_id: m.text for m in thread if m.role == "user"}


def owner_sources(db: Session, owner_id: uuid.UUID) -> Callable[[str], bool]:
    """``owns(source)``: the source exists and belongs to ``owner_id``."""
    cache: dict[str, bool] = {}

    def owns(source: str) -> bool:
        if source not in cache:
            kind, _, raw = source.partition(":")
            try:
                row_id = uuid.UUID(raw)
            except ValueError:
                cache[source] = False
                return False
            if kind == "message":
                stmt = select(Message.id).where(
                    Message.id == row_id, Message.owner_id == owner_id
                )
            elif kind == "capture":
                stmt = select(Capture.id).where(
                    Capture.id == row_id, Capture.owner_id == owner_id
                )
            else:
                cache[source] = False
                return False
            cache[source] = db.scalar(stmt) is not None
        return cache[source]

    return owns


def store(
    db: Session,
    *,
    owner_id: uuid.UUID,
    message_id: uuid.UUID,
    task_id: uuid.UUID | None,
    report: Report,
    actor: str = "system",
) -> Verification:
    """Record ``report`` for the message the owner sees, and audit it."""
    row = Verification(
        owner_id=owner_id,
        message_id=message_id,
        task_id=task_id,
        stakes=report.stakes.value,
        passed=report.passed,
        confidence=report.confidence.value,
        levels=report.as_record(),
    )
    db.add(row)
    db.flush()
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="verify.result",
        target=Ref.of("message", message_id),
        details={
            "verification": Ref.of("verification", row.id),
            "stakes": report.stakes.value,
            "passed": report.passed,
            "confidence": report.confidence.value,
            "levels": [c["level"] for c in report.as_record()],
        },
    )
    return row


def for_messages(
    db: Session, owner_id: uuid.UUID, message_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Verification]:
    """Verifications for these messages (one query)."""
    ids = list(message_ids)
    if not ids:
        return {}
    rows = db.scalars(
        select(Verification).where(
            Verification.owner_id == owner_id, Verification.message_id.in_(ids)
        )
    )
    return {r.message_id: r for r in rows}
