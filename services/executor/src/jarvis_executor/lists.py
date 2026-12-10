"""Shared lists with a Partner peer (Phase 10 slice 4e, D5).

``federation.list_change``: this owner's signed change to a shared list. It
is sent to the peer (``list_change``), then applied to this owner's own copy
in the transaction that records the execution.

``federation.list_apply``: this owner's signed apply of a change the peer
sent. Nothing is sent: the change is written to this owner's own copy, each
line the peer wrote keeping its ``peer_message:`` source (rule 7).

Both need the peer active and at Partner on this owner's side (D5). The
first apply cleared to run takes the change (``applying``), so a second
approved apply of the same change is refused.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.actions import ListApply, ListChange, parse_payload
from jarvis_core.db.models import FederationPeer, SharedListChange
from jarvis_core.federation_lists import (
    MAX_LISTS,
    apply_ops,
    change_of,
    find_list,
    list_count,
)
from jarvis_core.settings import Settings
from jarvis_executor.federation_send import FederationSender
from jarvis_executor.google_write import WriteError
from jarvis_guardian.dlp import Ref, redact

ACTOR = "executor"
KINDS = ("federation.list_change", "federation.list_apply")


def _change(db: Session, change_id: uuid.UUID) -> SharedListChange | None:
    return db.scalar(
        select(SharedListChange)
        .where(SharedListChange.id == change_id)
        .with_for_update()
    )


def _as_proposed(change: ListChange) -> dict[str, Any]:
    """The change as its apply was proposed: every text through the same
    DLP pass (the owner signed the redacted text)."""
    data = change.model_dump(mode="json")
    data["name"] = redact(data["name"]).text
    for op in data["ops"]:
        if "text" in op:
            op["text"] = redact(op["text"]).text
    return data


def check(db: Session, typed: BaseModel, owner_id: uuid.UUID) -> str | None:
    """A refusal code for a list kind that can't run now, or ``None``.
    Called by ``run.prepare`` with the approval row locked."""
    if not isinstance(typed, ListChange):
        return None
    peer = db.get(FederationPeer, typed.peer_id)
    if peer is None or peer.owner_id != owner_id or peer.level != "partner":
        return "not_partner"
    if isinstance(typed, ListApply):
        change = _change(db, typed.change_id)
        if (
            change is None
            or change.owner_id != owner_id
            or change.peer_id != typed.peer_id
        ):
            return "no_change"
        if change.status != "open":
            return "not_open"
        try:
            arrived = change_of(db, change)
        except ValueError:
            return "no_change"
        signed = ListChange(**typed.model_dump(exclude={"change_id"}))
        if _as_proposed(arrived) != signed.model_dump(mode="json"):
            return "invalid_payload"  # not the change that arrived
        mine = find_list(db, owner_id, typed.peer_id, typed.list_id)
        if mine is None and list_count(db, owner_id, typed.peer_id) >= MAX_LISTS:
            return "too_many_lists"
        return None
    mine = find_list(db, owner_id, typed.peer_id, typed.list_id)
    if mine is None:
        return "no_list"
    if redact(mine.name).text != typed.name:  # as proposed (DLP)
        return "invalid_payload"
    return None


def claim(db: Session, typed: BaseModel, approval_id: uuid.UUID, at: datetime) -> None:
    """An apply cleared to run takes the change (``applying``), for this
    approval: only it may then write the change (review of #548)."""
    if isinstance(typed, ListApply):
        change = _change(db, typed.change_id)
        if change is not None:
            change.status = "applying"
            change.apply_approval_id = approval_id
            change.decided_at = at


def perform(
    factory: sessionmaker[Session],
    settings: Settings,
    approval_id: uuid.UUID,
    owner_id: uuid.UUID,
    typed: ListChange,
    *,
    sender: FederationSender | None,
    at: datetime,
) -> str:
    """Step 2. A change is sent to the peer; an apply sends nothing (it is
    written when the execution is recorded)."""
    if isinstance(typed, ListApply):
        return f"shared_list_change:{typed.change_id}"
    with factory() as db:
        peer = db.get(FederationPeer, typed.peer_id)
        if peer is None or peer.owner_id != owner_id or peer.level != "partner":
            raise WriteError("not_partner")  # lowered since step 1 (review of 4e)
    return (sender or FederationSender()).send_kind(
        factory,
        owner_id,
        typed.peer_id,
        kind="list_change",
        payload=typed.wire(),
        msg_id=approval_id.hex,
        now=at,
        own_origin=settings.federation_origin,
    )


def record(
    db: Session,
    action: str,
    payload: dict[str, Any],
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
) -> None:
    """Write a done change or apply to this owner's own copy, in the
    transaction that records the execution."""
    if action not in KINDS:
        return
    typed = parse_payload(action, payload)
    if not isinstance(typed, ListChange):
        return
    if isinstance(typed, ListApply):
        change = _change(db, typed.change_id)
        if change is None or change.owner_id != owner_id:
            return
        if change.status != "applying" or change.apply_approval_id != approval_id:
            # A late run (swept, then declined or applied by another
            # approval meanwhile): it writes nothing (review of #548).
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="federation.list_apply_skipped",
                target=Ref.of("shared_list_change", change.id),
                details={"status": change.status},
            )
            return
        base = ListChange(**typed.model_dump(exclude={"change_id"}))
        counts = apply_ops(
            db,
            owner_id,
            base,
            origin="theirs",
            source_ref=f"peer_message:{change.message_id}",
        )
        change.status = "applied"
        moved = counts["added"] + counts["ticked"] + counts["removed"]
        change.skipped = counts["skipped"]
        # Shown on the change (review of #548): lines that didn't match this
        # owner's copy were not applied, so the two copies may differ.
        if not moved:
            change.reason = "nothing_matched"
        elif counts["skipped"]:
            change.reason = "partly_applied"
        else:
            change.reason = None
        target = Ref.of("shared_list_change", change.id)
    else:
        counts = apply_ops(
            db, owner_id, typed, origin="mine", source_ref=f"approval:{approval_id}"
        )
        target = Ref.of("approval", approval_id)
    audit.append(
        db,
        owner_id=owner_id,
        actor=ACTOR,
        action="federation.list_applied",
        target=target,
        details=counts,
    )


def apply_failed(
    db: Session, action: str, payload: dict[str, Any], owner_id: uuid.UUID
) -> None:
    """An apply that failed in step 2: the change is open again."""
    if action != "federation.list_apply":
        return
    try:
        typed = parse_payload(action, payload)
    except ValueError:
        return
    if not isinstance(typed, ListApply):
        return
    change = _change(db, typed.change_id)
    if (
        change is not None
        and change.owner_id == owner_id
        and change.status == "applying"
    ):
        change.status = "open"
        change.decided_at = None


def sweep_applies(
    factory: sessionmaker[Session], *, older_than: timedelta, now: datetime
) -> int:
    """Applies stopped mid-call: open again (review of 4e). Nothing was
    written (the write and ``applied`` are one transaction), so the owner
    may apply or decline it again; nothing is re-run by itself."""
    with factory() as db, db.begin():
        stuck = db.scalars(
            select(SharedListChange)
            .where(
                SharedListChange.status == "applying",
                SharedListChange.decided_at < now - older_than,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for change in stuck:
            change.status = "open"
            change.decided_at = None
            change.reason = "interrupted"
        return len(stuck)
