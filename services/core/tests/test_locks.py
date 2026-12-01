"""Bounded per-owner locks: audit writes fail instead of hanging."""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.db.locks import DEFAULT_TIMEOUT, LockTimeoutError, lock_owner
from jarvis_core.db.models import AuditLogEntry, Device, Message, User
from jarvis_core.settings import Settings


@pytest.fixture
def short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit, "LOCK_TIMEOUT", "200ms")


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


def _hold(engine: Engine, owner: uuid.UUID) -> Session:
    """A session holding ``owner``'s audit lock until it's closed."""
    holder = Session(engine)
    holder.begin()
    audit._lock_owner(holder, owner)
    return holder


def test_audit_lock_timeout_is_five_seconds() -> None:
    assert audit.LOCK_TIMEOUT == DEFAULT_TIMEOUT == "5s"


def test_busy_audit_lock_fails_the_write_fast(
    migrated_engine: Engine, short_timeout: None
) -> None:
    owner = uuid.uuid4()
    holder = _hold(migrated_engine, owner)
    try:
        with Session(migrated_engine) as db:
            started = time.monotonic()
            with pytest.raises(audit.AuditWriteError):
                audit.append(db, owner_id=owner, actor="system", action="x", target="t")
            assert time.monotonic() - started < 3
            db.rollback()
    finally:
        holder.close()
    with Session(migrated_engine) as db:
        rows = db.scalars(select(AuditLogEntry).where(AuditLogEntry.owner_id == owner))
        assert rows.all() == []


def test_other_owners_are_not_blocked(
    migrated_engine: Engine, short_timeout: None
) -> None:
    holder = _hold(migrated_engine, uuid.uuid4())
    try:
        with Session(migrated_engine) as db, db.begin():
            audit.append(
                db, owner_id=uuid.uuid4(), actor="system", action="x", target="t"
            )
    finally:
        holder.close()


def test_the_timeout_applies_to_the_lock_only(migrated_engine: Engine) -> None:
    with Session(migrated_engine) as db, db.begin():
        before = db.scalar(text("SHOW lock_timeout"))
        audit.append(db, owner_id=uuid.uuid4(), actor="system", action="x", target="t")
        assert db.scalar(text("SHOW lock_timeout")) == before


def test_lock_keys_are_64_bit(migrated_engine: Engine) -> None:
    owner = uuid.uuid4()
    with Session(migrated_engine) as db, db.begin():
        lock_owner(db, 0x4A41, owner)
        row = db.execute(
            text(
                "SELECT classid, objid, objsubid FROM pg_locks "
                "WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
            )
        ).one()
        key = db.scalar(
            text("SELECT hashtextextended(:o, :seed)"),
            {"o": str(owner), "seed": 0x4A41},
        )
    # A one-bigint advisory key is stored as two 32-bit halves, objsubid 1.
    assert row.objsubid == 1
    assert ((row.classid << 32) | row.objid) == key % (1 << 64)


@pytest.mark.parametrize("bad", ["5", "5 s", "1'; DROP TABLE x; --", "0s", "10m"])
def test_timeout_text_is_checked(migrated_engine: Engine, bad: str) -> None:
    with Session(migrated_engine) as db, pytest.raises(ValueError):
        lock_owner(db, 1, uuid.uuid4(), timeout=bad)


def test_chat_message_is_not_saved_when_its_audit_write_fails(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    short_timeout: None,
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    app: Any = client.app
    app.state.gateway = None
    holder = _hold(migrated_engine, owner)
    try:
        with pytest.raises(audit.AuditWriteError):
            client.post("/chat/messages", headers=h, json={"body": "hello"})
    finally:
        holder.close()
    with Session(migrated_engine) as db:
        assert db.scalars(select(Message).where(Message.owner_id == owner)).all() == []


def test_lock_timeout_error_is_specific(migrated_engine: Engine) -> None:
    owner = uuid.uuid4()
    holder = Session(migrated_engine)
    holder.begin()
    lock_owner(holder, 7, owner)
    try:
        with Session(migrated_engine) as db, pytest.raises(LockTimeoutError):
            lock_owner(db, 7, owner, timeout="100ms")
    finally:
        holder.close()
