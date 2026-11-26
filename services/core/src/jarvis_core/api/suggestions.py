"""A task's stored suggestions (#74): what the thread offers to accept.

The thread's suggestion message is text rendered by code. The records
behind it (commitments, reminders and facts the task suggested) are listed
here, so the app can show Accept and Dismiss next to the thread. Accepting
and dismissing go through the commitments and facts routes, which audit
each move. Owner-scoped: another owner's task is a 404.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_core.api.commitments import CommitmentOut
from jarvis_core.api.people import FactOut
from jarvis_core.api.sources import links
from jarvis_core.api.tasks import owned_task
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import Commitment, Person, PersonFact

router = APIRouter(tags=["suggestions"], dependencies=[Depends(require_principal)])


class TaskFactOut(FactOut):
    """A suggested fact with the name on its card."""

    person_name: str


class TaskSuggestionsOut(BaseModel):
    """Every record this task suggested, oldest first, in any status."""

    commitments: list[CommitmentOut]
    facts: list[TaskFactOut]


@router.get("/tasks/{task_id}/suggestions")
def task_suggestions(
    task_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> TaskSuggestionsOut:
    """The commitments, reminders and facts this task suggested."""
    owned_task(db, principal, task_id)
    owner = principal.user_id
    rows = list(
        db.scalars(
            select(Commitment)
            .where(Commitment.owner_id == owner, Commitment.task_id == task_id)
            .order_by(Commitment.created_at, Commitment.id)
        )
    )
    facts = list(
        db.execute(
            # Whole rows: names are sealed and only decrypted on the entity.
            select(PersonFact, Person)
            .join(Person, Person.id == PersonFact.person_id)
            .where(
                PersonFact.owner_id == owner,
                Person.owner_id == owner,
                PersonFact.task_id == task_id,
            )
            .order_by(PersonFact.created_at, PersonFact.id)
        )
    )
    found = links(
        db, owner, [r.source_ref for r in rows] + [f.source_ref for f, _ in facts]
    )
    commitments = []
    for row in rows:
        out = CommitmentOut.model_validate(row)
        out.source = found[row.source_ref]
        commitments.append(out)
    fact_items = []
    for fact, person in facts:
        base = FactOut.model_validate(fact)
        base.source = found[fact.source_ref]
        fact_items.append(TaskFactOut(**base.model_dump(), person_name=person.name))
    return TaskSuggestionsOut(commitments=commitments, facts=fact_items)
