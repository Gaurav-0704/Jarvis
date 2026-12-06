"""Filing Engineering items as GitHub issues (Phase 7 slice 2, #213, #214,
ADR 0040).

* :func:`propose` makes the ``github.issue.create`` approval for one draft
  item. Code builds the payload: the repository from config (never a
  model), the title and issue body from the item, labels from a fixed set.
  The ready-to-run prompt is never filed. Only the instance operator may
  file (owner decision D1); the card is signed with a passkey and the
  executor files it.
* :func:`mark_filed` sets the item to ``filed`` once its approval has run
  (called by the execute job, and by a sweep on every scheduler pass so a
  crash between the two is recovered).
* :func:`issue_of` finds an item's filed issue number through its approval
  (``source_ref = engineering_item:<id>``), so no column is needed.
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from jarvis_core import approvals, audit
from jarvis_core.db.models import Approval, EngineeringItem
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

FILING_KIND = "github.issue.create"
OPEN_STATES = ("pending", "approved")


class FilingError(Exception):
    """Why an item can't be proposed for filing (a short code)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def source_ref(item_id: uuid.UUID) -> str:
    """The approval's source ref for an item."""
    return f"engineering_item:{item_id}"


def can_file(settings: Settings, owner_id: uuid.UUID) -> bool:
    """Filing is configured and ``owner_id`` is the instance operator."""
    return settings.github_configured() and settings.engineering_operator_id == owner_id


def labels_for(item: EngineeringItem) -> list[str]:
    """Fixed-set labels, by code: the kind, ``from-assistant``, and
    ``owner-only-review`` for an owner-only item."""
    labels = [item.kind, "from-assistant"]
    if item.owner_only:
        labels.append("owner-only-review")
    return labels


def propose(
    db: Session,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    actor: str,
    item_id: uuid.UUID,
) -> Approval:
    """The pending ``github.issue.create`` card for a draft item (in the
    caller's transaction). :class:`FilingError` on any refusal."""
    if not settings.github_configured() or settings.engineering_repo is None:
        raise FilingError("github_not_configured")
    if settings.engineering_operator_id != owner_id:
        raise FilingError("not_operator")
    item = db.scalar(
        select(EngineeringItem)
        .where(EngineeringItem.id == item_id, EngineeringItem.owner_id == owner_id)
        .with_for_update()
    )
    if item is None:
        raise FilingError("not_found")
    if item.status != "draft":
        raise FilingError(f"not_allowed_when_{item.status}")
    open_card = db.scalar(
        select(Approval.id).where(
            Approval.owner_id == owner_id,
            Approval.action == FILING_KIND,
            Approval.source_ref == source_ref(item.id),
            Approval.status.in_(OPEN_STATES),
            Approval.exec_status.in_(("none", "executing")),
        )
    )
    if open_card is not None:
        raise FilingError("already_proposed")
    dropped = db.scalar(
        select(Approval.id).where(
            Approval.owner_id == owner_id,
            Approval.action == FILING_KIND,
            Approval.source_ref == source_ref(item.id),
            Approval.exec_error == "github_label_dropped",
        )
    )
    if dropped is not None:
        # GitHub created the issue without its label, so the marker lookup
        # can't find it: a new card would file a second one (review of #305).
        raise FilingError("filed_without_label")
    try:
        return approvals.propose(
            db,
            owner_id=owner_id,
            actor=actor,
            action=FILING_KIND,
            payload={
                "repo": settings.engineering_repo,
                "item_id": str(item.id),
                "title": item.title,
                "body": item.issue_body,
                "labels": labels_for(item),
            },
            summary="File this Engineering item as a GitHub issue",
            target=settings.engineering_repo,
            source_ref=source_ref(item.id),
            task_id=item.task_id,
        )
    except approvals.ApprovalError as exc:
        raise FilingError(exc.code) from None


def _item_of(approval: Approval) -> uuid.UUID | None:
    prefix = "engineering_item:"
    ref = approval.source_ref or ""
    if not ref.startswith(prefix):
        return None
    try:
        return uuid.UUID(ref[len(prefix) :])
    except ValueError:
        return None


def mark_filed(db: Session, approval_id: uuid.UUID) -> bool:
    """Set the item of an executed filing approval to ``filed`` (in the
    caller's transaction). False when there is nothing to do."""
    approval = db.get(Approval, approval_id)
    if (
        approval is None
        or approval.action != FILING_KIND
        or approval.exec_status != "executed"
    ):
        return False
    item_id = _item_of(approval)
    if item_id is None:
        return False
    item = db.get(EngineeringItem, item_id, with_for_update=True)
    if item is None or item.owner_id != approval.owner_id or item.status != "draft":
        return False
    item.status = "filed"
    audit.append(
        db,
        owner_id=item.owner_id,
        actor="system",
        action="engineering.item_filed",
        target=Ref.of("engineering_item", item.id),
        details={"approval": Ref.of("approval", approval.id)},
    )
    return True


def sweep(db: Session) -> int:
    """Mark filed every draft item whose filing approval has run (only
    items still in draft are looked at)."""
    drafts = select(
        func.concat("engineering_item:", cast(EngineeringItem.id, String))
    ).where(EngineeringItem.status == "draft")
    rows = db.scalars(
        select(Approval.id).where(
            Approval.action == FILING_KIND,
            Approval.exec_status == "executed",
            Approval.source_ref.in_(drafts),
        )
    ).all()
    return sum(int(mark_filed(db, approval_id)) for approval_id in rows)


def issue_of(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID
) -> tuple[int, str] | None:
    """The filed issue (number, URL) for an item, if its approval ran."""
    row = db.scalar(
        select(Approval)
        .where(
            Approval.owner_id == owner_id,
            Approval.action == FILING_KIND,
            Approval.source_ref == source_ref(item_id),
            Approval.exec_status == "executed",
        )
        .order_by(Approval.executed_at.desc())
        .limit(1)
    )
    if row is None or not (row.exec_ref or "").isdigit() or row.payload is None:
        return None
    repo = json.loads(row.payload)["repo"]
    number = int(row.exec_ref or "0")
    return number, f"https://github.com/{repo}/issues/{number}"
