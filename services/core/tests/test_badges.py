"""Tab badges (#390): the pending-approval count is owner-scoped, skips
expired and decided approvals, and, unlike ``GET /approvals``, never marks
anything seen (that would stop push reminders, #32)."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from jarvis_core.db.models import Approval, Device, User
from jarvis_core.settings import Settings


def _owner(
    engine: Engine, settings: Settings, name: str = "Owner"
) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name=name))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _approval(engine: Engine, owner: uuid.UUID, **values: object) -> uuid.UUID:
    with Session(engine) as db, db.begin():
        a = Approval(
            owner_id=owner,
            action="email.draft.create",
            target="to:x",
            summary="s",
            risk="low",
            **values,
        )
        db.add(a)
        db.flush()
        return a.id


def test_counts_only_waiting_approvals_of_the_owner(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    a, auth_a = _owner(migrated_engine, app_settings, "A")
    b, auth_b = _owner(migrated_engine, app_settings, "B")
    now = datetime.now(UTC)
    _approval(migrated_engine, a)
    _approval(migrated_engine, a, expires_at=now + timedelta(hours=1))
    _approval(migrated_engine, a, expires_at=now - timedelta(minutes=1))  # expired
    _approval(migrated_engine, a, status="rejected")
    _approval(migrated_engine, b)
    assert client.get("/badges", headers=auth_a).json() == {"approvals_waiting": 2}
    assert client.get("/badges", headers=auth_b).json() == {"approvals_waiting": 1}


def test_counting_marks_nothing_seen(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    a, auth = _owner(migrated_engine, app_settings)
    approval_id = _approval(migrated_engine, a)
    assert client.get("/badges", headers=auth).json() == {"approvals_waiting": 1}
    with Session(migrated_engine) as db:
        seen = db.scalar(select(Approval.seen_at).where(Approval.id == approval_id))
    assert seen is None


def test_needs_a_session(client: TestClient) -> None:
    assert client.get("/badges").status_code == 401
