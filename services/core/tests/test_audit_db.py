"""Audit log against Postgres (issue #8)."""

from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from jarvis_core import audit


def test_append_and_verify(db: Session) -> None:
    owner = uuid.uuid4()
    for i in range(5):
        audit.append(
            db,
            owner_id=owner,
            actor="system",
            action="test.event",
            target=f"t:{i}",
            details={"i": i, "nested": {"ok": True}, "text": "naïve"},
        )
    result = audit.verify(db, owner)
    assert result.ok, result
    assert result.checked == 5


def test_chains_are_per_owner(db: Session) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    audit.append(db, owner_id=a, actor="system", action="x", target="1")
    row_b = audit.append(db, owner_id=b, actor="system", action="x", target="1")
    audit.append(db, owner_id=a, actor="system", action="x", target="2")
    assert row_b.seq == 1
    assert audit.verify(db, a).checked == 2
    assert audit.verify(db, b).ok


def test_db_tampering_detected(db: Session) -> None:
    """Simulate an attacker with superuser access who disables the trigger."""
    owner = uuid.uuid4()
    for i in range(3):
        audit.append(db, owner_id=owner, actor="system", action="x", target=str(i))
    db.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update_delete"))
    db.execute(
        text("UPDATE audit_log SET action = 'forged' WHERE owner_id = :o AND seq = 2"),
        {"o": owner},
    )
    db.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_update_delete"))
    db.expire_all()
    result = audit.verify(db, owner)
    assert not result.ok
    assert result.first_bad_seq == 2


def test_update_blocked_by_trigger(db: Session) -> None:
    owner = uuid.uuid4()
    audit.append(db, owner_id=owner, actor="system", action="x", target="t")
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE audit_log SET action = 'forged'"))


def test_concurrent_appends_keep_chain_linear(migrated_engine: Engine) -> None:
    owner = uuid.uuid4()
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(10):
                with Session(migrated_engine) as s, s.begin():
                    audit.append(
                        s, owner_id=owner, actor="system", action="c", target=f"{n}:{i}"
                    )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    with Session(migrated_engine) as s:
        result = audit.verify(s, owner)
    assert result.ok, result
    assert result.checked == 40


def test_audit_entries_pass_through_dlp(db: Session) -> None:
    owner = uuid.uuid4()
    row = audit.append(
        db,
        owner_id=owner,
        actor="system",
        action="note.create",
        target="card 4111111111111111",
        details={"text": "your verification code is 482913", "n": 1},
    )
    stored = repr((row.target, row.details))
    assert "4111111111111111" not in stored
    assert "482913" not in stored
    assert row.details["n"] == 1
    assert audit.verify(db, owner).ok
