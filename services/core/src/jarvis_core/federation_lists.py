"""Shared lists with a Partner peer (Phase 10 slice 4e, D5).

A Partner peer and this owner share lists the owner picks (for example
"groceries"). Each side keeps its own copy under the same list id (24 letters);
nothing changes either copy except a signed approval of that copy's owner:

* **Changing a list (rule 1).** The owner proposes a change (lines to add,
  tick, untick or remove; at most :data:`LIST_OPS_MAX`). Once signed, the
  executor sends it to the peer as a ``list_change`` envelope and applies it
  to this owner's own copy. Outbound DLP runs on the text when proposed and
  again before sending.
* **A change the peer sent (rule 7).** The inbox checks its strict shape,
  stores it sealed and shows it. It changes nothing by itself: the owner
  applies it with a signed approval (``federation.list_apply``, a local
  write by the executor) or declines it (a session is enough; the peer
  isn't told). Lines the peer wrote keep their source, ``peer_message:``.

Only Partner peers may send ``list_change`` (the inbox's level check), and
the executor refuses both kinds unless this owner has the peer at Partner.
No agent reads lists; they are shown to the owner as data.

Routes (session required):

* ``GET /federation/peers/{id}/lists``: the lists and the peer's changes.
* ``POST /federation/peers/{id}/lists``: start a list (local; the peer sees
  it with its first change).
* ``POST /federation/lists/{id}/changes``: propose a change.
* ``POST /federation/list-changes/{id}/apply`` and ``.../decline``.
* ``POST /federation/list-retries/{approval id}/again``: send a failed or
  refused change again (same line ids).
"""

from __future__ import annotations

import contextlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_core import approvals, audit
from jarvis_core.actions import (
    LIST_NAME_MAX,
    LIST_OPS_MAX,
    LIST_TEXT_MAX,
    ListAdd,
    ListApply,
    ListChange,
    ListDone,
    ListRemove,
    list_text,
    new_list_id,
)
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import (
    Approval,
    FederationPeer,
    PeerMessage,
    SharedList,
    SharedListChange,
    SharedListItem,
)
from jarvis_core.federation_pairing import ApprovalOut, own_peer
from jarvis_core.untrusted.invisible import strip_invisible

router = APIRouter(dependencies=[Depends(require_principal)])

CHANGE = "federation.list_change"
APPLY = "federation.list_apply"
KINDS = (CHANGE, APPLY)
# Lists one owner shares with one peer, and lines in one list, at most.
MAX_LISTS = 10
MAX_ITEMS = 200
# A peer's open changes to this owner, at most (as for meetings, #540).
MAX_OPEN = 20
SHOWN = 20
_WIRE_KEYS = {"list", "name", "ops"}
_OP_KEYS = {"add": {"op", "item", "text"}, "done": {"op", "item", "done"}}
_OP_KEYS["remove"] = {"op", "item"}


def parse_change(payload: dict[str, Any]) -> tuple[ListChange, int]:
    """A peer's ``list_change`` payload, checked: exactly ``{list, name,
    ops}``, each op exactly one of the three shapes with JSON types as sent
    (no coercion), hidden characters removed (#440). Returns the change (its
    ``peer_id`` is a placeholder) and how many hidden characters went.
    Raises ``ValueError``."""
    if set(payload) != _WIRE_KEYS:
        raise ValueError("keys")
    list_id, name, ops = payload["list"], payload["name"], payload["ops"]
    if not isinstance(list_id, str) or not isinstance(name, str):
        raise ValueError("types")
    if not isinstance(ops, list) or not ops or len(ops) > LIST_OPS_MAX:
        raise ValueError("ops")
    hidden = 0
    name, removed = strip_invisible(name)
    hidden += removed
    clean: list[dict[str, Any]] = []
    for op in ops:
        if not isinstance(op, dict) or not isinstance(op.get("op"), str):
            raise ValueError("op")
        keys = _OP_KEYS.get(op["op"])
        if keys is None or set(op) != keys or not isinstance(op["item"], str):
            raise ValueError("op")
        if op["op"] == "done" and not isinstance(op["done"], bool):
            raise ValueError("done")
        if op["op"] == "add":
            if not isinstance(op["text"], str):
                raise ValueError("text")
            text, removed = strip_invisible(op["text"])
            hidden += removed
            op = op | {"text": text}
        clean.append(op)
    try:
        change = ListChange.model_validate(
            {
                "peer_id": uuid.UUID(int=0),
                "list_id": list_id,
                "name": name,
                "ops": clean,
            }
        )
    except ValidationError:
        raise ValueError("shape") from None
    return change, hidden


def find_list(
    db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID, list_id: str
) -> SharedList | None:
    return db.scalar(
        select(SharedList)
        .where(
            SharedList.owner_id == owner_id,
            SharedList.peer_id == peer_id,
            SharedList.list_id == list_id,
        )
        .with_for_update()
    )


def list_count(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(SharedList)
            .where(SharedList.owner_id == owner_id, SharedList.peer_id == peer_id)
        )
        or 0
    )


def apply_ops(
    db: Session,
    owner_id: uuid.UUID,
    change: ListChange,
    *,
    origin: Literal["mine", "theirs"],
    source_ref: str,
) -> dict[str, int]:
    """Apply a signed change to this owner's own copy. Called by the
    executor only, in the transaction that records the execution. A line
    already there is not added twice; ticking or removing a line that isn't
    there does nothing; past :data:`MAX_ITEMS` lines, adds are skipped. A
    list this owner doesn't have yet is made with the change's name (later
    names are not applied). Returns counts for the audit log.

    This owner's own change never makes a list: if the list went meanwhile
    (unpaired after the send, review of 4e), nothing is written."""
    counts = {"added": 0, "ticked": 0, "removed": 0, "skipped": 0}
    row = find_list(db, owner_id, change.peer_id, change.list_id)
    if row is None and origin == "mine":
        counts["skipped"] = len(change.ops)
        return counts
    if row is None:
        try:
            with db.begin_nested():  # two applies making one list at once
                row = SharedList(
                    owner_id=owner_id,
                    peer_id=change.peer_id,
                    list_id=change.list_id,
                    name=change.name,
                    origin=origin,
                )
                db.add(row)
                db.flush()
        except IntegrityError:
            row = find_list(db, owner_id, change.peer_id, change.list_id)
            if row is None:
                counts["skipped"] = len(change.ops)
                return counts
    items = {
        item.item_id: item
        for item in db.scalars(
            select(SharedListItem)
            .where(SharedListItem.list_row_id == row.id)
            .with_for_update()
        )
    }
    position = max((i.position for i in items.values()), default=0)
    for op in change.ops:
        item = items.get(op.item)
        if isinstance(op, ListAdd):
            if item is not None or len(items) >= MAX_ITEMS:
                counts["skipped"] += 1
                continue
            items[op.item] = SharedListItem(
                owner_id=owner_id,
                list_row_id=row.id,
                item_id=op.item,
                position=position + 1,
                text=op.text,
                source_ref=source_ref[:80],
            )
            db.add(items[op.item])
            position += 1
            counts["added"] += 1
        elif item is None:
            counts["skipped"] += 1
        elif isinstance(op, ListDone):
            if item.done == op.done:
                # Ticked (or unticked) here already: the copies were not as
                # the sender saw them. Counted, so it shows (review of #548).
                counts["skipped"] += 1
                continue
            item.done = op.done
            counts["ticked"] += 1
        else:
            db.execute(delete(SharedListItem).where(SharedListItem.id == item.id))
            del items[op.item]
            counts["removed"] += 1
    db.flush()
    return counts


def change_of(db: Session, change: SharedListChange) -> ListChange:
    """The change as it arrived (stored sealed with its message), for this
    owner's peer. Raises ``ValueError`` if it no longer parses."""
    message = db.get(PeerMessage, change.message_id)
    if message is None:
        raise ValueError("gone")
    parsed, _ = parse_change(json.loads(message.body))
    return parsed.model_copy(update={"peer_id": change.peer_id})


# --- routes -------------------------------------------------------------------


class ItemOut(BaseModel):
    item_id: str
    text: str
    done: bool
    ref: str


class ListOut(BaseModel):
    id: uuid.UUID
    list_id: str
    name: str
    origin: str
    items: list[ItemOut]


class OpOut(BaseModel):
    op: str
    item: str
    text: str | None = None
    done: bool | None = None
    # For a tick or removal: the line on this owner's copy it affects
    # (None if it is not there), so the owner sees which line.
    line: str | None = None


class ChangeOut(BaseModel):
    id: uuid.UUID
    list_id: str
    name: str
    ops: list[OpOut]
    status: str
    reason: str | None
    # Applied: lines that did not match this owner copy (copies may differ).
    skipped: int | None
    created_at: datetime
    ref: str
    approval_status: str | None
    can_apply: bool


class UnsentOut(BaseModel):
    approval_id: uuid.UUID
    list_id: str
    name: str
    ops: list[OpOut]
    error: str | None
    # The peer answered and refused it (it does not have it), rather than
    # "not delivered" (it may have it).
    refused: bool


class ListsOut(BaseModel):
    lists: list[ListOut]
    changes: list[ChangeOut]
    # This owner's signed changes that failed or that the peer refused.
    unsent: list[UnsentOut]


class NewList(BaseModel):
    name: str = Field(min_length=1, max_length=LIST_NAME_MAX)


class OpIn(BaseModel):
    op: Literal["add", "done", "remove"]
    item: str | None = None
    text: str | None = Field(default=None, max_length=LIST_TEXT_MAX)
    done: bool | None = None


class ChangeIn(BaseModel):
    ops: list[OpIn] = Field(min_length=1, max_length=LIST_OPS_MAX)


def _federation_on(settings: Any) -> None:
    if settings.federation_origin is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "federation_off")


def _partner(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID) -> FederationPeer:
    peer = own_peer(db, owner_id, peer_id)
    if peer.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_active")
    if peer.level != "partner":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_partner")
    return peer


def _list_out(db: Session, row: SharedList) -> ListOut:
    items = db.scalars(
        select(SharedListItem)
        .where(SharedListItem.list_row_id == row.id)
        .order_by(SharedListItem.position)
    ).all()
    return ListOut(
        id=row.id,
        list_id=row.list_id,
        name=row.name,
        origin=row.origin,
        items=[
            ItemOut(item_id=i.item_id, text=i.text, done=i.done, ref=i.source_ref)
            for i in items
        ],
    )


def _change_out(db: Session, change: SharedListChange) -> ChangeOut | None:
    try:
        parsed = change_of(db, change)
    except ValueError:
        return None
    approval = (
        db.get(Approval, change.apply_approval_id) if change.apply_approval_id else None
    )
    mine = db.scalar(
        select(SharedList).where(
            SharedList.owner_id == change.owner_id,
            SharedList.peer_id == change.peer_id,
            SharedList.list_id == change.list_id,
        )
    )
    lines: dict[str, str] = {}
    if mine is not None:
        lines = {
            i.item_id: i.text
            for i in db.scalars(
                select(SharedListItem).where(SharedListItem.list_row_id == mine.id)
            )
        }
    pending = approval is not None and approval.status == "pending"
    return ChangeOut(
        id=change.id,
        list_id=change.list_id,
        name=parsed.name,
        ops=[
            OpOut(
                **op.model_dump(),
                line=None if isinstance(op, ListAdd) else lines.get(op.item),
            )
            for op in parsed.ops
        ],
        status=change.status,
        reason=change.reason,
        skipped=change.skipped,
        created_at=change.created_at,
        ref=f"peer_message:{change.message_id}",
        approval_status=approval.status if approval is not None else None,
        can_apply=change.status == "open" and not pending,
    )


@router.get("/federation/peers/{peer_id}/lists", response_model=ListsOut)
def lists_route(
    peer_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ListsOut:
    """The lists shared with this peer and the latest changes it sent."""
    own_peer(db, principal.user_id, peer_id)
    rows = db.scalars(
        select(SharedList)
        .where(SharedList.owner_id == principal.user_id, SharedList.peer_id == peer_id)
        .order_by(SharedList.created_at, SharedList.id)
    ).all()
    # Every open change (at most MAX_OPEN), then the latest closed ones, so
    # none the owner can still act on drops out of view (review of 4e).
    mine = (
        SharedListChange.owner_id == principal.user_id,
        SharedListChange.peer_id == peer_id,
    )
    newest = (SharedListChange.created_at.desc(), SharedListChange.id.desc())
    changes = [
        *db.scalars(
            select(SharedListChange)
            .where(*mine, SharedListChange.status == "open")
            .order_by(*newest)
        ),
        *db.scalars(
            select(SharedListChange)
            .where(*mine, SharedListChange.status != "open")
            .order_by(*newest)
            .limit(SHOWN)
        ),
    ]
    shown = [_change_out(db, c) for c in changes]
    return ListsOut(
        lists=[_list_out(db, r) for r in rows],
        changes=[c for c in shown if c is not None],
        unsent=[
            UnsentOut(
                approval_id=row.id,
                list_id=change.list_id,
                name=change.name,
                ops=[OpOut(**op.model_dump()) for op in change.ops],
                error=row.exec_error,
                refused=row.exec_error == PEER_REFUSED,
            )
            for row, change in _unsent(
                db, principal.user_id, peer_id, datetime.now(UTC)
            )
        ],
    )


@router.post(
    "/federation/peers/{peer_id}/lists",
    response_model=ListOut,
    status_code=status.HTTP_201_CREATED,
)
def new_list_route(
    peer_id: uuid.UUID,
    body: NewList,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ListOut:
    """Start a list to share with a Partner peer. Nothing is sent: the peer
    sees it with its first change, which the owner signs."""
    _federation_on(settings)
    peer = _partner(db, principal.user_id, peer_id)
    try:
        name = list_text(body.name, "name")
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_name") from None
    if list_count(db, principal.user_id, peer.id) >= MAX_LISTS:
        raise HTTPException(status.HTTP_409_CONFLICT, "too_many_lists")
    row = SharedList(
        owner_id=principal.user_id,
        peer_id=peer.id,
        list_id=new_list_id(),
        name=name,
        origin="mine",
    )
    db.add(row)
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="federation.list_created",
        target=f"shared_list:{row.id}",
        details={"peer": audit.ref(f"federation_peer:{peer.id}")},
    )
    return _list_out(db, row)


def _ops(
    db: Session, row: SharedList, body: ChangeIn
) -> tuple[ListAdd | ListDone | ListRemove, ...]:
    have = set(
        db.scalars(
            select(SharedListItem.item_id).where(SharedListItem.list_row_id == row.id)
        )
    )
    ops: list[ListAdd | ListDone | ListRemove] = []
    try:
        for op in body.ops:
            if op.op == "add":
                ops.append(ListAdd(op="add", item=new_list_id(), text=op.text or ""))
                continue
            if op.item not in have:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_item"
                )
            if op.op == "done":
                ops.append(ListDone(op="done", item=op.item, done=bool(op.done)))
            else:
                ops.append(ListRemove(op="remove", item=op.item))
    except ValidationError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_op") from None
    adds = sum(1 for op in ops if isinstance(op, ListAdd))
    if len(have) + adds > MAX_ITEMS:
        raise HTTPException(status.HTTP_409_CONFLICT, "list_full")
    return tuple(ops)


@router.post("/federation/lists/{list_row_id}/changes", response_model=ApprovalOut)
def change_route(
    list_row_id: uuid.UUID,
    body: ChangeIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Propose a change to a shared list: sent to the peer and applied to
    this owner's copy once signed."""
    _federation_on(settings)
    row = db.scalar(
        select(SharedList).where(
            SharedList.id == list_row_id, SharedList.owner_id == principal.user_id
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    peer = _partner(db, principal.user_id, row.peer_id)
    try:
        change = ListChange(
            peer_id=peer.id, list_id=row.list_id, name=row.name, ops=_ops(db, row, body)
        )
    except ValidationError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_op") from None
    try:
        approval = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=CHANGE,
            payload=change.model_dump(mode="json"),
            summary="Change a list shared with a paired assistant",
            target=f"federation_peer:{peer.id}",
            source_ref=None,
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return ApprovalOut(approval_id=approval.id)


def _received(
    db: Session, owner_id: uuid.UUID, change_id: uuid.UUID
) -> SharedListChange:
    change = db.scalar(
        select(SharedListChange)
        .where(SharedListChange.id == change_id, SharedListChange.owner_id == owner_id)
        .with_for_update()
    )
    if change is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if change.status != "open":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_open")
    return change


@router.post("/federation/list-changes/{change_id}/apply", response_model=ApprovalOut)
def apply_route(
    change_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
) -> ApprovalOut:
    """Propose applying a change the peer sent to this owner's own copy.
    Nothing changes until it is signed; nothing is sent."""
    change = _received(db, principal.user_id, change_id)
    peer = _partner(db, principal.user_id, change.peer_id)
    earlier = (
        db.get(Approval, change.apply_approval_id) if change.apply_approval_id else None
    )
    if earlier is not None and earlier.status == "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "apply_pending")
    try:
        parsed = change_of(db, change)
    except ValueError:
        raise HTTPException(status.HTTP_409_CONFLICT, "not_open") from None
    if (
        find_list(db, principal.user_id, peer.id, change.list_id) is None
        and list_count(db, principal.user_id, peer.id) >= MAX_LISTS
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "too_many_lists")
    apply = ListApply(**parsed.model_dump(), change_id=change.id)
    try:
        approval = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=APPLY,
            payload=apply.model_dump(mode="json"),
            summary="Apply a paired assistant's change to your shared list",
            target=f"federation_peer:{peer.id}",
            source_ref=f"peer_message:{change.message_id}",
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    change.apply_approval_id = approval.id
    return ApprovalOut(approval_id=approval.id)


@router.post(
    "/federation/list-changes/{change_id}/decline",
    status_code=status.HTTP_204_NO_CONTENT,
)
def decline_route(
    change_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> None:
    """Decline a change the peer sent. A session is enough (nothing
    happens); the peer isn't told. An unsigned apply for it ends too."""
    change = _received(db, principal.user_id, change_id)
    now = datetime.now(UTC)
    change.status = "declined"
    change.decided_at = now
    pending = (
        db.get(Approval, change.apply_approval_id) if change.apply_approval_id else None
    )
    if pending is not None and pending.status == "pending":
        with contextlib.suppress(approvals.ApprovalError):  # expired meanwhile
            approvals.reject(db, principal, pending.id)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="federation.list_change_declined",
        target=f"shared_list_change:{change.id}",
        details={},
        now=now,
    )


# --- a change that wasn't recorded --------------------------------------------------
# A signed change can fail after the peer has it (the record step crashed,
# or the run was swept), or be refused by the peer. The owner may send it
# again: the same payload, the same line ids, so the peer's apply adds
# nothing twice (review of #548). It follows "Propose again"
# (:func:`approvals.propose_again`): the new proposal names its parent in
# ``proposed_from``, and only a ``once`` approval is sent again.
UNSENT_WITHIN = timedelta(days=7)
# The peer answered and didn't take it (every inbox refusal is a 4xx).
PEER_REFUSED = "peer_refused"


def _again_of(db: Session, row: Approval, at: datetime) -> tuple[Approval | None, bool]:
    """``(pending, taken)``: the proposal made from ``row`` still waiting,
    and whether one was approved already (then it was sent again). A
    rejected or expired one doesn't count. A send-again made before
    ``proposed_from`` was used here names its parent in ``source_ref``."""
    for child in db.scalars(
        select(Approval)
        .where(
            or_(
                Approval.proposed_from == row.id,
                Approval.source_ref == f"approval:{row.id}",
            ),
            Approval.owner_id == row.owner_id,
        )
        .order_by(Approval.created_at.desc())
    ):
        if (
            child.status == "pending"
            and child.exec_status == "none"
            and (child.expires_at is None or child.expires_at > at)
        ):
            return child, False
        if child.status == "approved":
            return None, True
    return None, False


def _failed(row: Approval) -> bool:
    return (
        row.action == CHANGE
        and row.status == "approved"
        and row.exec_status == "failed"
        and row.mode == "once"
        and row.payload is not None
    )


def _unsent(
    db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID, now: datetime
) -> list[tuple[Approval, ListChange]]:
    rows = db.scalars(
        select(Approval)
        .where(
            Approval.owner_id == owner_id,
            Approval.action == CHANGE,
            Approval.status == "approved",
            Approval.exec_status == "failed",
            Approval.mode == "once",
            Approval.created_at > now - UNSENT_WITHIN,
        )
        .order_by(Approval.created_at.desc())
        .limit(SHOWN)
    ).all()
    out: list[tuple[Approval, ListChange]] = []
    for row in rows:
        if not approvals.names_peer(row, peer_id):
            continue
        pending, taken = _again_of(db, row, now)
        if pending is not None or taken:
            continue
        try:
            out.append((row, ListChange.model_validate_json(row.payload or "")))
        except ValidationError:
            continue
    return out


@router.post("/federation/list-retries/{approval_id}/again", response_model=ApprovalOut)
def send_again_route(
    approval_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Propose sending a failed change again, unchanged (same line ids).
    It needs a new passkey approval. Asking twice returns the proposal
    still waiting; once that one is approved, asking again is refused."""
    _federation_on(settings)
    at = datetime.now(UTC)
    row = db.scalar(
        select(Approval).where(Approval.id == approval_id).with_for_update()
    )
    if row is None or row.owner_id != principal.user_id or row.action != CHANGE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if not _failed(row):
        raise HTTPException(status.HTTP_409_CONFLICT, "not_failed")
    pending, taken = _again_of(db, row, at)
    if pending is not None:
        return ApprovalOut(approval_id=pending.id)
    if taken:
        raise HTTPException(status.HTTP_409_CONFLICT, "already_again")
    change = ListChange.model_validate_json(row.payload or "")
    peer = _partner(db, principal.user_id, change.peer_id)
    if find_list(db, principal.user_id, peer.id, change.list_id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no_list")
    try:
        again = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=CHANGE,
            payload=json.loads(row.payload or ""),
            summary=row.summary,
            target=row.target,
            source_ref=row.source_ref,
            task_id=row.task_id,
            now=at,
            recheck=True,  # the stored payload is already redacted
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    again.proposed_from = row.id
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="approval.proposed_again",
        target=f"approval:{again.id}",
        details={"from": audit.ref(f"approval:{row.id}"), "refusal": row.exec_error},
        now=at,
    )
    return ApprovalOut(approval_id=again.id)
