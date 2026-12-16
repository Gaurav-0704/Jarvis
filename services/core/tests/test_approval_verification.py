"""The verifier result on an approval (Phase 12 D4).

``ApprovalOut.verification`` is the desk run of the proposal that made the
approval: read-only, the caller's own, and never part of what is signed.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_core import approvals
from jarvis_core.db.models import Approval, Device, User, Verification
from jarvis_core.settings import Settings

LEVELS = [
    {"level": "L1", "passed": True, "problems": [], "flags": []},
    {"level": "L3", "passed": True, "problems": [], "flags": []},
]


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def owners(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> tuple[tuple[uuid.UUID, dict[str, str]], tuple[uuid.UUID, dict[str, str]]]:
    return _owner(migrated_engine, app_settings), _owner(migrated_engine, app_settings)


def _verification(
    db: Session,
    owner: uuid.UUID,
    *,
    passed: bool = True,
    sources: tuple[str, ...] = (),
) -> Verification:
    row = Verification(
        owner_id=owner,
        stakes="routine",
        passed=passed,
        confidence="high" if passed else "low",
        levels=LEVELS,
        subject="business",
        l1_ran=True,
        l1_reasons=[],
        l1_flags=[],
        claims=[{"ref": "F1", "sources": list(sources)}] if sources else [],
    )
    db.add(row)
    db.flush()
    return row


def _propose(
    db: Session, owner: uuid.UUID, verification_id: uuid.UUID | None
) -> Approval:
    return approvals.propose(
        db,
        owner_id=owner,
        actor="agent:strategy_research",
        action="web.fetch",
        payload={"urls": ["https://vendor.example/pricing"]},
        summary="Read 1 web page",
        target="vendor.example",
        source_ref=None,
        verification_id=verification_id,
    )


def test_the_card_shows_the_verification_of_its_proposal(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (a_id, a), _ = owners
    with Session(migrated_engine) as db, db.begin():
        checked = _verification(db, a_id, sources=("task:unknown",))
        card = _propose(db, a_id, checked.id).id
    one = client.get(f"/approvals/{card}", headers=a).json()
    assert one["verification"]["passed"] is True
    assert one["verification"]["confidence"] == "high"
    assert [v["level"] for v in one["verification"]["levels"]] == ["L1", "L3"]
    # Sources one tap away: each claim's refs come back as links.
    assert one["verification"]["claims"][0]["sources"][0]["ref"] == "task:unknown"
    listed = client.get("/approvals", headers=a).json()["items"]
    assert [i["verification"]["passed"] for i in listed if i["id"] == str(card)] == [
        True
    ]


def test_an_unverified_proposal_says_so(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (a_id, a), _ = owners
    with Session(migrated_engine) as db, db.begin():
        card = _propose(db, a_id, None).id
    assert client.get(f"/approvals/{card}", headers=a).json()["verification"] is None
    listed = client.get("/approvals", headers=a).json()["items"]
    assert all(i["verification"] is None for i in listed)


def test_a_failed_verification_is_shown_as_failed(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (a_id, a), _ = owners
    with Session(migrated_engine) as db, db.begin():
        card = _propose(db, a_id, _verification(db, a_id, passed=False).id).id
    out = client.get(f"/approvals/{card}", headers=a).json()["verification"]
    assert out["passed"] is False and out["confidence"] == "low"


def test_another_owners_verification_can_never_be_linked(
    owners: Any, migrated_engine: Engine
) -> None:
    """The key is (owner_id, verification_id): an approval can only name its
    own owner's verification, so B's card can't show A's run."""
    (a_id, _a), (b_id, _b) = owners
    with Session(migrated_engine) as db, db.begin():
        theirs = _verification(db, a_id).id
    with (
        Session(migrated_engine) as db,
        pytest.raises(IntegrityError),
        db.begin(),
    ):
        _propose(db, b_id, theirs)


def test_another_owner_sees_neither_the_card_nor_its_verification(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (a_id, a), (_b_id, b) = owners
    with Session(migrated_engine) as db, db.begin():
        card = _propose(db, a_id, _verification(db, a_id).id).id
    assert client.get(f"/approvals/{card}", headers=b).status_code == 404
    assert client.get("/approvals", headers=b).json()["items"] == []
    # Control: the owner does see it.
    assert client.get(f"/approvals/{card}", headers=a).json()["verification"]


def test_the_verification_is_not_part_of_what_is_signed(
    owners: Any, migrated_engine: Engine
) -> None:
    """The passkey signs the payload; the verifier result is shown next to
    it, never inside it, so it can't change what is approved."""
    (a_id, _a), _ = owners
    with Session(migrated_engine) as db, db.begin():
        plain = _propose(db, a_id, None)
        checked = _propose(db, a_id, _verification(db, a_id).id)
        assert plain.payload == checked.payload
        assert "verification" not in (checked.payload or "")


def test_proposing_again_keeps_the_verification(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    """A refused card proposed again is the same proposal: it keeps its run."""
    (a_id, a), _ = owners
    with Session(migrated_engine) as db, db.begin():
        run = _verification(db, a_id).id
        card = _propose(db, a_id, run)
        card.status = "approved"
        card.exec_status = "refused"
        card.exec_error = "outbound_stopped"
        card_id = card.id
    r = client.post(f"/approvals/{card_id}/propose-again", headers=a)
    assert r.status_code == 200, r.text
    assert r.json()["id"] != str(card_id)
    assert r.json()["verification"]["passed"] is True


def test_a_deleted_verification_leaves_the_card_unverified(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    """Deleting a desk run clears only the link: the card stays the owner's
    and says "Not verified"; nothing blocks the delete."""
    (a_id, a), _ = owners
    with Session(migrated_engine) as db, db.begin():
        run = _verification(db, a_id)
        card = _propose(db, a_id, run.id).id
    with Session(migrated_engine) as db, db.begin():
        db.execute(delete(Verification).where(Verification.owner_id == a_id))
    with Session(migrated_engine) as db:
        row = db.get(Approval, card)
        assert row is not None and row.owner_id == a_id
        assert row.verification_id is None
    assert client.get(f"/approvals/{card}", headers=a).json()["verification"] is None
