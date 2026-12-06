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

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jarvis_agents.router import TASK_REPLY
from jarvis_core.db.models import Commitment, Message, PersonFact, Verification

# Commitment statuses as the owner sees them: "open" and "done" were
# accepted (a suggestion becomes "open" when the owner accepts it).
_ACCEPTED = ("open", "done")
# The verification subjects of a task's own result (personal.SUBJECT,
# business.SUBJECT, engineering.SUBJECT; a test keeps them in step). Not
# the Board's review, which isn't the task's result.
RESULT_SUBJECTS = ("department_result", "business_result", "engineering_item")
# The reply to a short acknowledgement: no run starts.
ACK_REPLY = "Noted."
# The note a task's thread opens with; any other system note is a run that
# stopped (paused, budget, model unavailable, no usable result, failed).
_OPENING = "Task started."
# How far back to look past code's own acknowledgements.
_LOOK_BACK = 50
# A short acknowledgement gets the status line and no CEO run (#328 review):
# a "thanks" shouldn't start a model run. Matched by code, whole message.
_ACK = re.compile(
    r"(?:(?:thanks|thank you|thank u|thx|ty|cheers|ok|okay|k|kk|got it|cool|great"
    r"|nice|perfect|noted|sounds good|all good|will do|awesome|yes|yep|sure"
    r"|\U0001f44d|\U0001f64f|\U0001f44c|✅)[\s!.,]*)+",
    re.IGNORECASE,
)


def is_ack(body: str) -> bool:
    """True for a message that is only a short acknowledgement."""
    text = " ".join(body.split())
    return 0 < len(text) <= 40 and _ACK.fullmatch(text) is not None


def _stopped_last(db: Session, owner_id: uuid.UUID, task_id: uuid.UUID) -> bool:
    """The thread's latest word from a run is a note that it stopped.
    Code's own follow-up acknowledgements aren't a run's word. Bodies are
    sealed at rest, so they are compared here, not in SQL."""
    recent = db.scalars(
        select(Message)
        .where(
            Message.owner_id == owner_id,
            Message.task_id == task_id,
            Message.role != "user",
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(_LOOK_BACK)
    )
    for m in recent:
        if m.role == "assistant" and m.body.startswith((TASK_REPLY, ACK_REPLY)):
            continue
        return m.role == "system" and not m.body.startswith(_OPENING)
    return False


def thread_status(db: Session, owner_id: uuid.UUID, task_id: uuid.UUID) -> str | None:
    """One line on the task's verified results and suggestion states, or
    None when the task has produced neither yet."""
    last = db.scalars(
        select(Verification)
        .where(
            Verification.owner_id == owner_id,
            Verification.task_id == task_id,
            Verification.subject.in_(RESULT_SUBJECTS),
        )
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
    if _stopped_last(db, owner_id, task_id):
        # Don't describe an earlier run's result as if it were the latest.
        parts.append("the latest run stopped before its result was verified")
    elif last is not None:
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
