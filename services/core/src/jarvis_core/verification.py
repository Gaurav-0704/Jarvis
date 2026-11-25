"""The verification desk in the service (#56): sources, records, API shape.

``packages/verify`` holds the checks; this module gives them what only the
service knows (which sources exist and belong to the owner, and their text)
and stores the outcome next to the message the owner sees.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from jarvis_verify import Claim, Level, Report
from jarvis_verify.desk import reason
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
    report: Report,
    subject: str,
    message_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    round_no: int = 0,
    actor: str = "system",
) -> Verification:
    """Record one desk run and audit it. ``message_id`` is the message the
    owner saw, when this run produced one."""
    l1 = report.check(Level.L1)
    row = Verification(
        owner_id=owner_id,
        message_id=message_id,
        task_id=task_id,
        stakes=report.stakes.value,
        passed=report.passed,
        confidence=report.confidence.value,
        levels=report.as_record(),
        subject=subject,
        round=round_no,
        l1_ran=l1 is not None,
        l1_reasons=sorted({reason(p) for p in l1.problems}) if l1 else [],
        l1_flags=sorted({reason(f) for f in l1.flags}) if l1 else [],
    )
    db.add(row)
    db.flush()
    if message_id is not None:
        target = Ref.of("message", message_id)
    elif task_id is not None:
        target = Ref.of("task", task_id)
    else:
        target = Ref.of("verification", row.id)
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="verify.result",
        target=target,
        details={
            "verification": Ref.of("verification", row.id),
            "subject": subject,
            "round": round_no,
            "stakes": report.stakes.value,
            "passed": report.passed,
            "confidence": report.confidence.value,
            "levels": [c["level"] for c in report.as_record()],
        },
    )
    return row


@dataclass(frozen=True)
class RejectRates:
    """L1 outcomes over desk runs where L1 ran."""

    runs: int
    rejects: dict[str, int]
    flags: dict[str, int]

    def rate(self, counts: dict[str, int]) -> dict[str, float]:
        """Counts as fractions of ``runs`` (0 when nothing ran)."""
        return {k: (v / self.runs if self.runs else 0.0) for k, v in counts.items()}


def l1_reject_rates(
    db: Session,
    owner_id: uuid.UUID,
    *,
    since: datetime | None = None,
    subject: str | None = None,
) -> RejectRates:
    """How often L1 rejected (by reason) or flagged, per desk run."""
    where = [Verification.owner_id == owner_id, Verification.l1_ran.is_(True)]
    if since is not None:
        where.append(Verification.created_at >= since)
    if subject is not None:
        where.append(Verification.subject == subject)
    rows = db.execute(
        select(Verification.l1_reasons, Verification.l1_flags).where(*where)
    ).all()
    rejects: Counter[str] = Counter()
    flags: Counter[str] = Counter()
    for reasons, flagged in rows:
        rejects.update(reasons)
        flags.update(flagged)
    return RejectRates(runs=len(rows), rejects=dict(rejects), flags=dict(flags))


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
    return {r.message_id: r for r in rows if r.message_id is not None}
