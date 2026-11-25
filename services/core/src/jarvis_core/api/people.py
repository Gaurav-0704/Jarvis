"""People cards API (#53): cards, their facts, and linked commitments.

Every route needs a session and sees only the caller's rows; another
owner's card or fact is a 404. There is deliberately no export or bulk
download: these are facts about third parties, kept only in the owner's
database. Lists are paginated and the card view shows one person. Audit
entries hold ids, field names and status moves only, never the text.

Facts move ``suggested`` -> ``accepted`` or ``dismissed``, and an accepted
fact can be dismissed later. Accepting a fact marks its person known.

Two ways to remove someone: ``DELETE /people/{id}`` drops the card and its
facts and unlinks commitments (names in them stay). ``POST
/people/{id}/forget`` also blanks their name in those commitments and
needs a recent passkey check.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from jarvis_core import audit, people, scope_guard
from jarvis_core.api.commitments import CommitmentOut, commitment_out
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.api.sources import SourceOut, links
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import Principal, require_recent_auth
from jarvis_core.db import sealed
from jarvis_core.db.models import Commitment, HeldItem, Person, PersonFact, Task
from jarvis_guardian.dlp import Ref

router = APIRouter(tags=["people"], dependencies=[Depends(require_principal)])

PersonStatus = Literal["suggested", "known"]
FactKind = Literal["want", "date"]
FactStatus = Literal["suggested", "accepted", "dismissed"]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
FactText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]
FACT_MOVES: dict[str, tuple[tuple[str, ...], str]] = {
    "accept": (("suggested",), "accepted"),
    "dismiss": (("suggested", "accepted"), "dismissed"),
}
CARD_COMMITMENTS = ("suggested", "open")


class PersonOut(BaseModel):
    """A person, without their facts."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    status: PersonStatus
    created_at: datetime
    updated_at: datetime


class FactOut(BaseModel):
    """One fact on a card."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    person_id: uuid.UUID
    kind: FactKind
    text: str
    month: int | None
    day: int | None
    year: int | None
    status: FactStatus
    source_ref: str
    task_id: uuid.UUID | None
    possible_duplicate_of: uuid.UUID | None
    source: SourceOut | None = None
    created_at: datetime
    updated_at: datetime


def fact_out(db: DbSession, fact: PersonFact) -> FactOut:
    """A fact with its source link (#57)."""
    out = FactOut.model_validate(fact)
    out.source = links(db, fact.owner_id, [fact.source_ref])[fact.source_ref]
    return out


class CardOut(BaseModel):
    """A person's card: facts that aren't dismissed, and their open or
    suggested commitments."""

    person: PersonOut
    facts: list[FactOut]
    commitments: list[CommitmentOut]


class ForgetOut(BaseModel):
    """What forgetting a person removed."""

    facts_deleted: int
    commitments_blanked: int
    held_dismissed: int
    scopes_updated: int


class PersonIn(BaseModel):
    """Add a person (or confirm a suggested one)."""

    name: Name


class FactPatch(BaseModel):
    """Edit a fact's text or date. A date fact needs month and day."""

    text: FactText | None = None
    month: Annotated[int, Field(ge=1, le=12)] | None = None
    day: Annotated[int, Field(ge=1, le=31)] | None = None
    year: Annotated[int, Field(ge=1900, le=2200)] | None = None

    @model_validator(mode="after")
    def _check(self) -> FactPatch:
        if not self.model_fields_set:
            msg = "nothing to change"
            raise ValueError(msg)
        if "text" in self.model_fields_set and self.text is None:
            msg = "text can't be empty"
            raise ValueError(msg)
        return self


def _person(db: DbSession, principal: Principal, person_id: uuid.UUID) -> Person:
    row = db.scalar(
        select(Person).where(
            Person.id == person_id, Person.owner_id == principal.user_id
        )
    )
    if row is None:
        raise not_found()
    return row


def _fact(db: DbSession, principal: Principal, fact_id: uuid.UUID) -> PersonFact:
    row = db.scalar(
        select(PersonFact)
        .where(PersonFact.id == fact_id, PersonFact.owner_id == principal.user_id)
        .with_for_update()
    )
    if row is None:
        raise not_found()
    return row


def _audit(
    db: DbSession, principal: Principal, action: str, target: str, details: Any
) -> None:
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action=action,
        target=target,
        details=details,
    )


def _valid_day(month: int | None, day: int | None, year: int | None) -> None:
    if month is None or day is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "date_needs_day")
    try:
        date(year or 2000, month, day)  # 2000 is a leap year: 02-29 allowed
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "not_a_real_date"
        ) from None


# --- people ---------------------------------------------------------------------------


@router.get("/people")
def list_people(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[PersonStatus | None, Query(alias="status")] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[PersonOut]:
    """The caller's people, newest first, optionally by status."""
    stmt = select(Person).where(Person.owner_id == principal.user_id)
    if status_filter:
        stmt = stmt.where(Person.status == status_filter)
    rows = list(
        db.scalars(keyset_desc(stmt, Person.created_at, Person.id, cursor, limit))
    )
    return Page[PersonOut].model_validate(page_of(rows, limit, PersonOut))


@router.post("/people", status_code=status.HTTP_201_CREATED)
def add_person(body: PersonIn, principal: CurrentPrincipal, db: DbSession) -> PersonOut:
    """Add a person. An existing card with the same name is returned (and
    marked known) instead of making a second one."""
    person = people.person_for(db, principal.user_id, body.name, known=True)
    _audit(db, principal, "person.add", Ref.of("person", person.id), None)
    return PersonOut.model_validate(person)


@router.get("/people/{person_id}")
def get_card(
    person_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CardOut:
    """One person's card."""
    person = _person(db, principal, person_id)
    facts = db.scalars(
        select(PersonFact)
        .where(
            PersonFact.owner_id == principal.user_id,
            PersonFact.person_id == person.id,
            PersonFact.status != "dismissed",
        )
        .order_by(PersonFact.created_at)
    )
    linked = db.scalars(
        select(Commitment)
        .where(
            Commitment.owner_id == principal.user_id,
            Commitment.person_id == person.id,
            Commitment.status.in_(CARD_COMMITMENTS),
        )
        .order_by(Commitment.due.nulls_last(), Commitment.created_at)
    )
    return CardOut(
        person=PersonOut.model_validate(person),
        facts=[fact_out(db, f) for f in facts],
        commitments=[commitment_out(db, c) for c in linked],
    )


@router.patch("/people/{person_id}")
def rename_person(
    person_id: uuid.UUID, body: PersonIn, principal: CurrentPrincipal, db: DbSession
) -> PersonOut:
    """Rename a card. 409 if another card already has that name."""
    person = _person(db, principal, person_id)
    clean = " ".join(body.name.split())
    if clean != person.name:
        other = people.find_person(db, principal.user_id, clean)  # any key
        if other is not None and other.id != person.id:
            raise HTTPException(status.HTTP_409_CONFLICT, "name_taken")
        person.name = clean
        person.name_hash = sealed.name_hash(principal.user_id, clean)
        try:
            with db.begin_nested():
                db.flush()
        except IntegrityError:
            raise HTTPException(status.HTTP_409_CONFLICT, "name_taken") from None
        _audit(db, principal, "person.rename", Ref.of("person", person.id), None)
        db.refresh(person)
    return PersonOut.model_validate(person)


@router.delete("/people/{person_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_person(
    person_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> Response:
    """Delete a card and its facts (the owner's own data about someone).
    Commitments with them stay, unlinked. Audited by id only. Irreversible,
    so it needs a recent passkey, like forget: a stolen session token alone
    must not erase records."""
    require_recent_auth(settings, principal)
    person = _person(db, principal, person_id)
    db.execute(
        delete(PersonFact).where(
            PersonFact.owner_id == principal.user_id,
            PersonFact.person_id == person.id,
        )
    )
    db.delete(person)
    db.flush()
    _audit(db, principal, "person.delete", Ref.of("person", person_id), None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


FORGOTTEN_NAME = ""


@router.post("/people/{person_id}/forget")
def forget_person(
    person_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ForgetOut:
    """Forget someone: delete their card and every fact on it, and blank
    their name in commitments that mention them (the promise itself stays,
    unlinked, so the owner's own obligations aren't lost). The name is blanked
    in held-back items (those still waiting are dismissed, so releasing one
    can't bring the card back), taken out of task scope people, and replaced
    with "someone" in task titles and scope text. Messages already written
    are not rewritten; the app says so.

    Needs a recent passkey check: it can't be undone, and a stolen session
    token alone must not be able to erase records. Audited with ids and
    counts only; the name is never written to the log.
    """
    require_recent_auth(settings, principal)
    person = _person(db, principal, person_id)
    facts = db.execute(
        delete(PersonFact)
        .where(
            PersonFact.owner_id == principal.user_id,
            PersonFact.person_id == person.id,
        )
        .returning(PersonFact.id)
    ).scalars()
    fact_ids = sorted(str(f) for f in facts)
    # Through the ORM, so the blanked name is sealed like any other value.
    linked = db.scalars(
        select(Commitment).where(
            Commitment.owner_id == principal.user_id,
            Commitment.person_id == person.id,
        )
    ).all()
    for commitment in linked:
        commitment.who = FORGOTTEN_NAME
        commitment.person_id = None
    commitment_ids = sorted(str(c.id) for c in linked)
    held_ids = _forget_in_held_items(db, principal.user_id, person.name)
    scope_ids = _forget_in_scopes(db, principal.user_id, person.name)
    db.delete(person)
    db.flush()
    _audit(
        db,
        principal,
        "person.forget",
        Ref.of("person", person_id),
        {
            "facts": [Ref.of("fact", f) for f in fact_ids],
            "commitments": [Ref.of("commitment", c) for c in commitment_ids],
            "held_items": [Ref.of("held", h) for h in held_ids],
            "tasks": [Ref.of("task", t) for t in scope_ids],
        },
    )
    return ForgetOut(
        facts_deleted=len(fact_ids),
        commitments_blanked=len(commitment_ids),
        held_dismissed=len(held_ids),
        scopes_updated=len(scope_ids),
    )


def _about(who: str, name: str) -> bool:
    """Whether ``who`` names the forgotten person: the scope guard's match
    (the full name, or a first-name card covering fuller names)."""
    return bool(who) and scope_guard.in_scope_person(who, name)


def _forget_in_held_items(db: DbSession, owner_id: uuid.UUID, name: str) -> list[str]:
    """Blank the name in every held item about them, whatever its status
    (through the ORM, so the JSON stays sealed), and dismiss those still
    waiting, so releasing one can't bring the card back."""
    ids = []
    for row in db.scalars(select(HeldItem).where(HeldItem.owner_id == owner_id)):
        item = scope_guard.item_from_json(row.item)
        if _about(item.who, name):
            row.item = scope_guard.item_to_json(replace(item, who=FORGOTTEN_NAME))
            if row.status == "held":
                row.status = "dismissed"
                row.decided_at = datetime.now(UTC)
            ids.append(str(row.id))
    return sorted(ids)


FORGOTTEN_IN_TEXT = "someone"


def _forget_in_scopes(db: DbSession, owner_id: uuid.UUID, name: str) -> list[str]:
    """Take ``name`` out of every task's scope people, and replace it with
    "someone" in task titles and scope text (whole words, any case)."""
    words = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)
    ids = []
    # Filtered in Python: no SQL on sealed columns (tests/repo).
    for task in db.scalars(select(Task).where(Task.owner_id == owner_id)):
        changed = False
        if task.scope_people:
            lines = task.scope_people.splitlines()
            kept = [p for p in lines if not _about(p, name)]
            if len(kept) != len(lines):
                task.scope_people = "\n".join(kept) or None
                changed = True
        for field in ("title", "scope"):
            value = getattr(task, field)
            if value and words.search(value):
                setattr(task, field, words.sub(FORGOTTEN_IN_TEXT, value))
                changed = True
        if changed:
            ids.append(str(task.id))
    return sorted(ids)


# --- facts ----------------------------------------------------------------------------


@router.patch("/facts/{fact_id}")
def edit_fact(
    fact_id: uuid.UUID, body: FactPatch, principal: CurrentPrincipal, db: DbSession
) -> FactOut:
    """Edit a fact's text or date. Audited (field names only)."""
    fact = _fact(db, principal, fact_id)
    if fact.status == "dismissed":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_allowed_when_dismissed")
    changes = {
        name: getattr(body, name)
        for name in body.model_fields_set
        if getattr(fact, name) != getattr(body, name)
    }
    if fact.kind == "want" and {"month", "day", "year"} & set(changes):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "want_has_no_date")
    if fact.kind == "date":
        _valid_day(
            changes.get("month", fact.month),
            changes.get("day", fact.day),
            changes.get("year", fact.year),
        )
    if not changes:
        return fact_out(db, fact)
    for name, value in changes.items():
        setattr(fact, name, value)
    db.flush()
    _audit(
        db,
        principal,
        "person.fact.edit",
        Ref.of("fact", fact.id),
        {"fields": sorted(changes)},
    )
    db.refresh(fact)
    return fact_out(db, fact)


def _move_fact(
    action: str, fact_id: uuid.UUID, principal: Principal, db: DbSession
) -> FactOut:
    allowed, to = FACT_MOVES[action]
    fact = _fact(db, principal, fact_id)
    if fact.status not in allowed:
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{fact.status}")
    previous = fact.status
    fact.status = to
    if to == "accepted":
        people.mark_known(db, fact.person_id)
    db.flush()
    _audit(
        db,
        principal,
        f"person.fact.{action}",
        Ref.of("fact", fact.id),
        {"from": previous, "to": to},
    )
    db.refresh(fact)
    return fact_out(db, fact)


@router.post("/facts/{fact_id}/accept")
def accept_fact(
    fact_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> FactOut:
    """Accept a suggested fact; its person becomes known."""
    return _move_fact("accept", fact_id, principal, db)


@router.post("/facts/{fact_id}/dismiss")
def dismiss_fact(
    fact_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> FactOut:
    """Dismiss a suggested or accepted fact."""
    return _move_fact("dismiss", fact_id, principal, db)
