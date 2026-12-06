"""#117: sessions from before session binding are marked revoked, audited."""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from softauthn import issue_session
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import app as app_module
from jarvis_core.auth.unbound import ACTION, revoke_unbound_sessions
from jarvis_core.db.models import AuditLogEntry, AuthSession, Device, User
from jarvis_core.settings import Settings


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """An owner with two bound sessions, the first then unbound."""
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="O"))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        for _ in range(2):
            issue_session(db, settings, device)
        ids = list(
            db.scalars(
                select(AuthSession.id)
                .where(AuthSession.owner_id == uid)
                .order_by(AuthSession.created_at, AuthSession.id)
            )
        )
        db.execute(update(AuthSession).where(AuthSession.id == ids[0]).values(jkt=None))
    return uid, ids


def _state(engine: Engine, uid: uuid.UUID) -> tuple[dict[uuid.UUID, bool], list[Any]]:
    with Session(engine) as db:
        revoked = {
            s.id: s.revoked_at is not None
            for s in db.scalars(select(AuthSession).where(AuthSession.owner_id == uid))
        }
        entries = [
            (e.action, e.actor, e.target, e.details)
            for e in db.scalars(
                select(AuditLogEntry).where(
                    AuditLogEntry.owner_id == uid, AuditLogEntry.action == ACTION
                )
            )
        ]
    return revoked, entries


def test_unbound_sessions_are_revoked_once_with_counts_only(
    migrated_engine: Engine, app_settings: Settings, clean_accounts: None
) -> None:
    a, a_ids = _owner(migrated_engine, app_settings)
    b, b_ids = _owner(migrated_engine, app_settings)
    factory = sessionmaker(bind=migrated_engine)

    assert revoke_unbound_sessions(factory) == {a: 1, b: 1}
    for uid, (unbound, bound) in ((a, a_ids), (b, b_ids)):
        revoked, entries = _state(migrated_engine, uid)
        assert revoked == {unbound: True, bound: False}
        assert entries == [
            (
                ACTION,
                "system",
                f"owner:{uid}",
                {
                    "count": 1,
                    "reason": "no key bound (made before session binding)",
                    "push_stopped": 0,
                },
            )
        ]

    # Twice changes nothing: no revocation, no second entry.
    assert revoke_unbound_sessions(factory) == {}
    for uid in (a, b):
        assert len(_state(migrated_engine, uid)[1]) == 1


def test_one_failing_sweep_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#242: each sweep has its own try."""
    ran: list[str] = []

    def boom(_: Any) -> None:
        ran.append("boom")
        raise RuntimeError("x")

    sweeps = (("first", boom), ("second", lambda _: ran.append("second")))
    monkeypatch.setattr(app_module, "_sweeps", lambda: sweeps)
    app_module._sweep_once(object())
    assert ran == ["boom", "second"]


def test_the_unbound_sweep_runs_with_the_periodic_sweep() -> None:
    assert ("unbound_sessions", revoke_unbound_sessions) in app_module._sweeps()
