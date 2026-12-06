"""What a task thread has produced so far, written by code (#324).

A follow-up in a task thread is answered by the task's CEO, not by a plain
router reply, because the router sees only message text: not the
verification badges, not which suggestions the owner accepted or dismissed,
not what is connected. A plain reply once told the owner a verified answer
"was not verified" and that an accepted suggestion wasn't saved.

So the acknowledgement for a follow-up carries this status line, counted
from the stored records. It holds counts and codes only, never record text.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jarvis_core.db.models import Commitment, PersonFact, Verification

# Commitment statuses as the owner sees them: "open" and "done" were
# accepted (a suggestion becomes "open" when the owner accepts it).
_ACCEPTED = ("open", "done")


def thread_status(db: Session, owner_id: uuid.UUID, task_id: uuid.UUID) -> str | None:
    """One line on the task's verified results and suggestion states, or
    None when the task has produced neither yet."""
    last = db.scalars(
        select(Verification)
        .where(Verification.owner_id == owner_id, Verification.task_id == task_id)
        # Rejected rounds have no message, so a run that never passed ends
        # on a failed row. Rows of one run share a transaction's timestamp:
        # the one shown on a message, then the latest round, comes first.
        .order_by(
            Verification.created_at.desc(),
            Verification.message_id.is_(None),
            Verification.round.desc(),
        )
        .limit(1)
    ).first()
    counts: dict[str, int] = {"suggested": 0, "accepted": 0, "dismissed": 0}
    for status, n in db.execute(
        select(Commitment.status, func.count())
        .where(Commitment.owner_id == owner_id, Commitment.task_id == task_id)
        .group_by(Commitment.status)
    ):
        key = "accepted" if status in _ACCEPTED else status
        counts[key] = counts.get(key, 0) + int(n)
    for status, n in db.execute(
        select(PersonFact.status, func.count())
        .where(PersonFact.owner_id == owner_id, PersonFact.task_id == task_id)
        .group_by(PersonFact.status)
    ):
        counts[status] = counts.get(status, 0) + int(n)

    parts: list[str] = []
    if last is not None:
        parts.append(
            f"the last result was verified ({last.confidence} confidence)"
            if last.passed
            else "the last result did not pass verification"
        )
    if any(counts.values()):
        parts.append(
            f"suggestions: {counts['accepted']} accepted, "
            f"{counts['suggested']} waiting for you, {counts['dismissed']} dismissed"
        )
    if not parts:
        return None
    return "So far in this task: " + "; ".join(parts) + "."
