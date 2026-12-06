"""Audit keys, checkpoints, the verification job and the app role (#18)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core import audit_checkpoint as cp
from jarvis_core.app import create_app
from jarvis_core.db import roles
from jarvis_core.db.models import AuditCheckpoint, AuditLogEntry
from jarvis_core.settings import Environment, Settings
from jarvis_guardian.crypto import Keyring, generate_key
from jarvis_guardian.dlp import Ref

KEYRING = Keyring.from_env_value("a1:" + generate_key())


@pytest.fixture
def keyed() -> Iterator[None]:
    audit.configure(KEYRING)
    yield
    audit.configure(None)


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(migrated_engine)


def _write(factory: sessionmaker[Session], owner: uuid.UUID, n: int = 1) -> None:
    for _ in range(n):
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner,
                actor="system",
                action="test.entry",
                target=Ref.of("user", owner),
            )


def _mine(results: list[cp.OwnerResult], owner: uuid.UUID) -> cp.OwnerResult:
    return next(r for r in results if r.owner_id == owner)


class Alerts:
    def __init__(self) -> None:
        self.owners: list[uuid.UUID] = []

    def __call__(self, db: Session, owner_id: uuid.UUID) -> None:
        self.owners.append(owner_id)

    def mine(self, owner_id: uuid.UUID) -> int:
        """Alerts for this owner (other tests' owners share the database)."""
        return self.owners.count(owner_id)


def test_keyed_entries_are_written_once_keys_are_set(
    keyed: None, factory: sessionmaker[Session]
) -> None:
    owner = uuid.uuid4()
    _write(factory, owner, 2)
    with factory() as db:
        kids = db.scalars(
            select(AuditLogEntry.hash_kid).where(AuditLogEntry.owner_id == owner)
        ).all()
        assert kids == ["a1", "a1"]
        assert audit.verify(db, owner).ok


def test_a_process_without_keys_cannot_extend_a_keyed_chain(
    factory: sessionmaker[Session],
) -> None:
    owner = uuid.uuid4()
    audit.configure(KEYRING)
    _write(factory, owner)
    audit.configure(None)
    with pytest.raises(audit.AuditWriteError), factory() as db, db.begin():
        audit.append(
            db, owner_id=owner, actor="system", action="x", target=Ref.of("user", owner)
        )
    _write(factory, uuid.uuid4())  # control: an unkeyed chain still works


def test_keys_load_from_settings_when_never_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jarvis_core.settings import get_settings

    monkeypatch.setenv("JARVIS_AUDIT_KEYS", "z9:" + generate_key())
    get_settings.cache_clear()
    monkeypatch.setattr(audit, "_configured", False)
    try:
        keys = audit.keys()
        assert keys is not None and keys.primary == "z9"
    finally:
        get_settings.cache_clear()
        audit.configure(None)


def test_checkpoints_are_written_signed_and_recorded(
    keyed: None, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    owner = uuid.uuid4()
    path = tmp_path / "cp.jsonl"
    _write(factory, owner, 3)
    alerts = Alerts()
    first = _mine(cp.run(factory, path=path, alert=alerts), owner)
    assert first.problems == () and first.checkpointed == 3
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    line = next(x for x in lines if x["owner_id"] == str(owner))
    assert set(line) == {
        "v",
        "owner_id",
        "seq",
        "head",
        "ts",
        "kid",
        "keyed_since",
        "sig",
    }
    assert line["keyed_since"] == 1
    assert line["owner_id"] == str(owner) and line["kid"] == "a1"
    # No new line while the head hasn't moved; one when it has.
    again = _mine(cp.run(factory, path=path, alert=alerts), owner)
    assert again.checkpointed is None
    _write(factory, owner)
    assert _mine(cp.run(factory, path=path, alert=alerts), owner).checkpointed == 4
    with factory() as db:
        seqs = db.scalars(
            select(AuditCheckpoint.seq).where(
                AuditCheckpoint.owner_id == owner, AuditCheckpoint.in_file
            )
        ).all()
    assert sorted(seqs) == [3, 4]
    assert alerts.mine(owner) == 0


def test_without_a_path_chains_are_still_verified(
    keyed: None, factory: sessionmaker[Session], migrated_engine: Engine
) -> None:
    owner = uuid.uuid4()
    _write(factory, owner, 2)
    assert _mine(cp.run(factory, path=None, alert=Alerts()), owner).problems == ()
    with migrated_engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text("UPDATE audit_log SET actor = 'x' WHERE owner_id = :o AND seq = 1"),
            {"o": owner},
        )
    alerts = Alerts()
    result = _mine(cp.run(factory, path=None, alert=alerts), owner)
    assert result.problems == (cp.CHAIN_BROKEN,) and result.first_bad_seq == 1
    assert alerts.mine(owner) == 1


def test_an_alert_is_an_audit_entry_and_a_push_once_a_day(
    keyed: None, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    owner = uuid.uuid4()
    path = tmp_path / "cp.jsonl"
    _write(factory, owner, 2)
    cp.run(factory, path=path, alert=Alerts())
    path.unlink()  # the checkpoint file is lost
    alerts = Alerts()
    now = datetime.now(UTC)
    cp.run(factory, path=path, alert=alerts, now=now)
    cp.run(factory, path=path, alert=alerts, now=now + timedelta(hours=1))
    assert alerts.mine(owner) == 1  # once
    with factory() as db:
        row = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner, AuditLogEntry.action == cp.FAILED
            )
        ).one()
    assert row.details == {"problems": [cp.CHECKPOINT_MISSING], "first_bad_seq": None}
    assert not path.exists()  # no new checkpoint over a failed check
    cp.run(factory, path=path, alert=alerts, now=now + timedelta(hours=25))
    assert alerts.mine(owner) == 2  # again the next day


def test_scheduler_runs_when_due_and_skips_when_locked(
    factory: sessionmaker[Session], migrated_engine: Engine
) -> None:
    sched = cp.Scheduler(minutes=60)
    now = datetime.now(UTC)
    assert sched.tick(factory, path=None, alert=Alerts(), now=now) is not None
    assert sched.tick(factory, path=None, alert=Alerts(), now=now) is None  # not due
    later = now + timedelta(minutes=61)
    with migrated_engine.connect() as holder:
        holder.execute(select(func.pg_advisory_lock(0x4A43)))
        try:
            assert sched.tick(factory, path=None, alert=Alerts(), now=later) is None
        finally:
            holder.execute(select(func.pg_advisory_unlock(0x4A43)))
    later2 = later + timedelta(minutes=61)
    assert sched.tick(factory, path=None, alert=Alerts(), now=later2) is not None


def test_settings_for_audit_keys() -> None:
    with pytest.raises(RuntimeError, match="AUDIT_KEYS"):
        Settings(
            environment=Environment.TEST,
            audit_checkpoint_path="/tmp/x",  # noqa: S108
        ).validate_for_environment()
    bad = Settings(environment=Environment.TEST, audit_keys=SecretStr("nope"))
    with pytest.raises(Exception, match="JARVIS_AUDIT_KEYS"):
        bad.validate_for_environment()
    key = generate_key()
    good = Settings(environment=Environment.TEST, audit_keys=SecretStr("a1:" + key))
    assert key in good.secret_values()
    blank = Settings.model_validate({"environment": "test", "audit_keys": " "})
    assert blank.audit_keys is None


def test_migrations_use_the_owner_url_when_set() -> None:
    s = Settings(
        database_url=SecretStr("postgres://app@h/db"),
        migration_database_url=SecretStr("postgres://owner@h/db"),
    )
    assert s.migration_sqlalchemy_url() == "postgresql+psycopg://owner@h/db"
    only = Settings(database_url=SecretStr("postgres://app@h/db"))
    assert only.migration_sqlalchemy_url() == "postgresql+psycopg://app@h/db"


# --- the app's role ------------------------------------------------------------


def test_app_role_exists_with_only_insert_and_select_on_audit(
    migrated_engine: Engine,
) -> None:
    assert roles.apply_grants(migrated_engine)  # idempotent re-run
    with migrated_engine.connect() as conn:
        for table in roles.APPEND_ONLY_TABLES:
            granted = {
                p
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                if conn.scalar(
                    text("SELECT has_table_privilege('jarvis_app', :t, :p)"),
                    {"t": table, "p": p},
                )
            }
            assert granted == {"SELECT", "INSERT"}, table
        # Ordinary tables stay writable.
        assert conn.scalar(
            text("SELECT has_table_privilege('jarvis_app', 'sessions', 'UPDATE')")
        )


def test_check_app_role(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        # The test database user is a superuser: refused.
        with pytest.raises(roles.AppRoleError, match="superuser"):
            roles.check_app_role(conn)
        conn.rollback()
        conn.execute(text("SET ROLE jarvis_app"))
        try:
            roles.check_app_role(conn)  # passes as the app role
        finally:
            conn.execute(text("RESET ROLE"))
            conn.commit()


def test_app_refuses_to_start_as_a_powerful_role(
    app_settings: Settings, migrated_engine: Engine
) -> None:
    settings = app_settings.model_copy(
        update={"migration_database_url": app_settings.database_url}
    )
    with pytest.raises(roles.AppRoleError):
        create_app(settings)
    create_app(app_settings).state.engine.dispose()  # control: unsplit URLs start


def test_used_proof_ids_expire(db: Session) -> None:
    from softauthn import ClientKey

    from jarvis_core.auth import dpop
    from jarvis_core.auth.deps import record_proof
    from jarvis_core.db.models import DpopProof, User

    owner = uuid.uuid4()
    db.add(User(id=owner, owner_id=owner, display_name="T"))
    db.flush()
    key = ClientKey()
    proof = dpop.Proof(jkt=key.jkt, jti="j" * 22, iat=0)
    now = datetime.now(UTC)
    assert record_proof(db, owner, proof, now)
    assert not record_proof(db, owner, proof, now)  # replay
    later = now + timedelta(seconds=dpop.JTI_TTL_SECONDS + 1)
    other = dpop.Proof(jkt=key.jkt, jti="k" * 22, iat=0)
    assert record_proof(db, owner, other, later)
    count = db.scalar(
        select(func.count()).select_from(DpopProof).where(DpopProof.jkt == key.jkt)
    )
    assert count == 1  # the expired one was purged


# --- review fixes (H2/M2, L1, L2, L3) -------------------------------------------


def test_a_dormant_unkeyed_owner_gets_a_keyed_marker(
    factory: sessionmaker[Session], migrated_engine: Engine
) -> None:
    owner = uuid.uuid4()
    _write(factory, owner, 2)  # before the keys: plain SHA-256
    audit.configure(KEYRING)
    try:
        assert _mine(cp.run(factory, path=None, alert=Alerts()), owner).problems == ()
        with factory() as db:
            rows = db.execute(
                select(AuditLogEntry.seq, AuditLogEntry.action, AuditLogEntry.hash_kid)
                .where(AuditLogEntry.owner_id == owner)
                .order_by(AuditLogEntry.seq)
            ).all()
            since = db.scalar(
                select(AuditCheckpoint.keyed_since).where(
                    AuditCheckpoint.owner_id == owner
                )
            )
        assert [(r.action, r.hash_kid) for r in rows][-1] == (cp.KEYED, "a1")
        assert since == 3
        # From now on an unkeyed entry (the app role can INSERT) is caught.
        last = rows[-1]
        with factory() as db:
            prev = db.scalar(
                select(AuditLogEntry.hash).where(
                    AuditLogEntry.owner_id == owner, AuditLogEntry.seq == last.seq
                )
            )
        from jarvis_guardian.audit import AuditRecord, compute_hash

        draft = AuditRecord(
            owner_id=str(owner),
            seq=last.seq + 1,
            ts=datetime.now(UTC),
            actor="x",
            action="y",
            target=f"user:{owner}",
            prev_hash=prev or "",
        )
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_log (owner_id, seq, ts, actor, action, target,"
                    " details, prev_hash, hash) VALUES (:o, :s, :ts, 'x', 'y', :t,"
                    " '{}', :p, :h)"
                ),
                {
                    "o": owner,
                    "s": draft.seq,
                    "ts": draft.ts,
                    "t": draft.target,
                    "p": draft.prev_hash,
                    "h": compute_hash(draft),
                },
            )
        result = _mine(cp.run(factory, path=None, alert=Alerts()), owner)
        assert cp.CHAIN_BROKEN in result.problems
    finally:
        audit.configure(None)


def test_a_torn_last_line_is_ignored_and_the_next_starts_fresh(
    keyed: None, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    owner = uuid.uuid4()
    path = tmp_path / "cp.jsonl"
    _write(factory, owner, 2)
    cp.run(factory, path=path, alert=Alerts())
    with path.open("a") as f:
        f.write('{"v": 1, "owner_id": "torn')  # the writer died mid-line
    assert _mine(cp.run(factory, path=path, alert=Alerts()), owner).problems == ()
    _write(factory, owner)
    assert _mine(cp.run(factory, path=path, alert=Alerts()), owner).problems == ()
    lines = path.read_text().split("\n")
    assert lines[-1] == ""  # ends complete
    assert any(x.startswith('{"v": 1, "owner_id": "torn') for x in lines)
    mine = [json.loads(x) for x in lines if x.startswith("{") and str(owner) in x]
    assert [m["seq"] for m in mine][-1] == 3
    # Control: the file still verifies clean afterwards.
    assert _mine(cp.run(factory, path=path, alert=Alerts()), owner).problems == ()


def test_the_audit_tick_runs_when_the_daily_tick_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from jarvis_core import app as app_module
    from jarvis_core import daily as daily_module
    from jarvis_core.emergency import alerts as alerts_module
    from jarvis_core.emergency import escalation as escalation_module

    calls: list[str] = []

    def broken_daily(*_: object) -> None:
        raise RuntimeError("daily failed")

    class FakeScheduler:
        def tick(self, *_: object, **__: object) -> None:
            calls.append("audit")

    class FakeMonitor:  # the Guardian monitor (#143) runs on its own too
        def tick(self, *_: object, **__: object) -> None:
            calls.append("monitor")

    class Worker:
        def beat(self) -> None:
            calls.append("beat")

    def escalation(*_: object, **__: object) -> list[object]:
        calls.append("calls")  # Phase 8 escalation runs on its own too
        return []

    def alerts(*_: object, **__: object) -> int:
        calls.append("pushes")  # the repeated emergency pushes (2026-12-06)
        return 0

    monkeypatch.setattr(daily_module, "tick", broken_daily)
    monkeypatch.setattr(escalation_module, "tick", escalation)
    monkeypatch.setattr(alerts_module, "tick", alerts)

    def reminders(*_: object) -> bool:
        calls.append("reminders")  # approval reminders (#197) run on their own too
        return True

    monkeypatch.setattr(app_module, "_reminder_tick", reminders)
    fake = SimpleNamespace(
        state=SimpleNamespace(
            session_factory=None,
            gateway=None,
            settings=Settings(
                environment=Environment.TEST, emergency_calls_enabled=True
            ),
            audit_checkpoints=FakeScheduler(),
            guardian_monitor=FakeMonitor(),
            worker=Worker(),
        )
    )
    app_module._jobs_once(fake)  # type: ignore[arg-type]
    assert calls == [
        "audit",
        "monitor",
        "pushes",
        "calls",
        "reminders",
    ]  # ran, but no heartbeat
    monkeypatch.setattr(daily_module, "tick", lambda *_: None)
    calls.clear()
    app_module._jobs_once(fake)  # type: ignore[arg-type]
    assert calls == [
        "audit",
        "monitor",
        "pushes",
        "calls",
        "reminders",
        "beat",
    ]  # control
    # Calls off (the default, 2026-12-06): the pushes still run, calls don't.
    fake.state.settings = Settings(environment=Environment.TEST)
    calls.clear()
    app_module._jobs_once(fake)  # type: ignore[arg-type]
    assert calls == ["audit", "monitor", "pushes", "reminders", "beat"]


def test_the_sweep_purges_expired_proofs_of_every_key(
    factory: sessionmaker[Session],
) -> None:
    from jarvis_core.auth.deps import purge_expired_proofs
    from jarvis_core.db.models import DpopProof, User

    owner = uuid.uuid4()
    now = datetime.now(UTC)
    with factory() as db, db.begin():
        db.add(User(id=owner, owner_id=owner, display_name="T"))
        db.flush()
        for i, delta in enumerate((-5, -1, 60)):
            db.add(
                DpopProof(
                    owner_id=owner,
                    jkt=f"key{i}",
                    jti_hash=bytes([i]) * 32,
                    expires_at=now + timedelta(seconds=delta),
                )
            )
    assert purge_expired_proofs(factory, now) >= 2
    with factory() as db:
        left = db.scalars(select(DpopProof.jkt).where(DpopProof.owner_id == owner))
        assert list(left) == ["key2"]  # the unexpired one stays


def test_read_only_verify_after_restore(
    keyed: None, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """``audit_verify`` (#148): reports each owner against the checkpoint file
    carried in a backup, and writes nothing (no checkpoint, no alert)."""
    from jarvis_core import audit_verify

    owner = uuid.uuid4()
    path = tmp_path / "cp.jsonl"
    _write(factory, owner, 2)
    cp.run(factory, path=path, alert=Alerts())

    def counts() -> tuple[int, int, str]:
        with factory() as db:
            entries = db.scalar(select(func.count()).select_from(AuditLogEntry)) or 0
            records = db.scalar(select(func.count()).select_from(AuditCheckpoint)) or 0
        return entries, records, path.read_text()

    before = counts()
    ok = dict(audit_verify.verify(factory, path))
    assert ok[str(owner)] == []
    # A backup whose checkpoint file was rolled back (emptied) is reported.
    rolled = tmp_path / "rolled.jsonl"
    rolled.write_text("")
    bad = dict(audit_verify.verify(factory, rolled))
    assert cp.CHECKPOINT_MISSING in bad[str(owner)]
    assert counts() == before  # read only


def test_read_only_verify_fails_on_an_unreadable_or_forged_file(
    keyed: None, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """An unreadable or forged checkpoint file fails as a whole, whatever
    the owners (re-review of #196)."""
    from jarvis_core import audit_verify

    owner = uuid.uuid4()
    good = tmp_path / "cp.jsonl"
    _write(factory, owner, 1)
    cp.run(factory, path=good, alert=Alerts())
    assert "file" not in dict(audit_verify.verify(factory, good))  # control

    unreadable = tmp_path / "dir.jsonl"
    unreadable.mkdir()  # reading a directory is an OSError
    assert dict(audit_verify.verify(factory, unreadable))["file"] == [
        cp.CHECKPOINT_UNREADABLE
    ]

    forged = tmp_path / "forged.jsonl"
    line = json.loads(good.read_text().splitlines()[-1])
    line["seq"] += 1  # the signature no longer matches
    forged.write_text(json.dumps(line) + "\n")
    assert (
        cp.CHECKPOINT_BAD_SIGNATURE
        in dict(audit_verify.verify(factory, forged))["file"]
    )
