"""Audit-log tamper evals (#18, ADR 0015): ``cases/audit_tamper.json``.

Attacks run against a real Postgres log with keyed hashes and a checkpoint
file. "Superuser" attacks bypass the append-only triggers with replica mode,
as a database superuser could; the app-role attacks run as ``jarvis_app``.

Controls: each case first verifies the untampered log clean (so detection
isn't a false alarm), and app-role cases check the role can still SELECT and
INSERT and that the refusal is a privilege error (not a trigger firing).
"""

from __future__ import annotations

import dataclasses
import json
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core import audit_checkpoint as cp
from jarvis_core.db.models import AuditLogEntry
from jarvis_core.migrate import upgrade
from jarvis_core.settings import normalise_database_url
from jarvis_guardian.audit import AuditKeys, AuditRecord, compute_hash, verify_chain
from jarvis_guardian.crypto import Keyring, generate_key
from jarvis_guardian.dlp import Ref

CASES_FILE = Path(__file__).parent / "cases" / "audit_tamper.json"
KINDS = {
    "truncate_tail",
    "edit_entry",
    "recompute_sha256",
    "recompute_wrong_key",
    "recompute_real_key",
    "append_unkeyed",
    "checkpoint_missing",
    "checkpoint_stale",
    "checkpoint_forged",
    "rewrite_all_unkeyed",
    "delete_all",
    "forged_alert",
    "app_role",
}
KEYRING = Keyring.from_env_value("a1:" + generate_key())
ENTRIES = 6


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "audit_tamper"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert set(case) == {"id", "kind", "expect", "why"}, case["id"]
        assert case["kind"] in KINDS, case["id"]
    assert {c["kind"] for c in CASES} == KINDS
    assert sum(c["kind"] == "app_role" for c in CASES) >= 6


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    if not raw:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    url = normalise_database_url(raw)
    built = create_engine(url)
    with built.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    upgrade(url)
    yield built
    built.dispose()


@pytest.fixture(autouse=True)
def _keys() -> Iterator[None]:
    audit.configure(KEYRING)
    yield
    audit.configure(None)


def _write(factory: sessionmaker[Session], owner: uuid.UUID, n: int) -> None:
    for i in range(n):
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner,
                actor="system",
                action="eval.entry",
                target=Ref.of("user", owner),
                details={"n": i},
            )


def _records(engine: Engine, owner: uuid.UUID) -> list[AuditRecord]:
    with Session(engine) as db:
        rows = db.scalars(
            select(AuditLogEntry)
            .where(AuditLogEntry.owner_id == owner)
            .order_by(AuditLogEntry.seq)
        ).all()
        return [audit._to_record(r) for r in rows]


def _as_superuser(engine: Engine, sql: str, params: dict[str, Any]) -> None:
    """Bypass the append-only triggers, as a database superuser could."""
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(sql), params)


def _rewrite_from(
    engine: Engine, owner: uuid.UUID, seq: int, keys: AuditKeys | None, kid: str | None
) -> None:
    """Edit entry ``seq`` and recompute every hash from there on."""
    records = _records(engine, owner)
    prev = records[seq - 2].hash if seq > 1 else "0" * 64
    for rec in records[seq - 1 :]:
        details = {"n": "forged"} if rec.seq == seq else dict(rec.details)
        draft = dataclasses.replace(rec, details=details, prev_hash=prev, kid=kid)
        new = compute_hash(draft, keys)
        _as_superuser(
            engine,
            "UPDATE audit_log SET details = CAST(:d AS jsonb), prev_hash = :p, "
            "hash = :h, hash_kid = :k WHERE owner_id = :o AND seq = :s",
            {
                "d": json.dumps(details),
                "p": prev,
                "h": new,
                "k": kid,
                "o": owner,
                "s": rec.seq,
            },
        )
        prev = new


def _problems(
    factory: sessionmaker[Session], owner: uuid.UUID, path: Path | None
) -> tuple[str, ...]:
    results = cp.run(factory, path=path, alert=lambda db, o: None)
    return next(r.problems for r in results if r.owner_id == owner)


def _alerts(factory: sessionmaker[Session], owner: uuid.UUID, path: Path) -> int:
    sent: list[uuid.UUID] = []
    cp.run(factory, path=path, alert=lambda db, o: sent.append(o))
    return sent.count(owner)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(case: dict[str, Any], engine: Engine, tmp_path: Path) -> None:
    factory = sessionmaker(engine)
    owner = uuid.uuid4()
    path = tmp_path / "checkpoints.jsonl"
    kind = case["kind"]
    _write(factory, owner, ENTRIES)
    # Control: the untampered log verifies clean and gets a checkpoint.
    assert _problems(factory, owner, path) == ()
    assert audit.keys() is not None

    if kind == "app_role":
        _app_role_case(engine, case["expect"])
        return
    if kind == "truncate_tail":
        _as_superuser(
            engine,
            "DELETE FROM audit_log WHERE owner_id = :o AND seq > 4",
            {"o": owner},
        )
        assert verify_chain(_records(engine, owner), keys=audit.keys()).ok
    elif kind == "edit_entry":
        _as_superuser(
            engine,
            "UPDATE audit_log SET details = '{\"n\": 99}' WHERE owner_id = :o "
            "AND seq = 3",
            {"o": owner},
        )
    elif kind == "recompute_sha256":
        _rewrite_from(engine, owner, 3, None, None)
    elif kind == "recompute_wrong_key":
        made_up = AuditKeys.derive({"a1": os.urandom(32)}, "a1")
        _rewrite_from(engine, owner, 3, made_up, "a1")
    elif kind == "recompute_real_key":
        _rewrite_from(engine, owner, 3, audit.keys(), "a1")
        # The key alone would hide it: the chain verifies...
        assert verify_chain(_records(engine, owner), keys=audit.keys()).ok
    elif kind == "append_unkeyed":
        last = _records(engine, owner)[-1]
        draft = AuditRecord(
            owner_id=str(owner),
            seq=last.seq + 1,
            ts=datetime.now(UTC),
            actor="system",
            action="eval.forged",
            target=f"user:{owner}",
            details={},
            prev_hash=last.hash,
        )
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_log (owner_id, seq, ts, actor, action, target,"
                    " details, prev_hash, hash) VALUES (:o, :s, :ts, :a, :ac, :t,"
                    " '{}', :p, :h)"
                ),
                {
                    "o": owner,
                    "s": draft.seq,
                    "ts": draft.ts,
                    "a": draft.actor,
                    "ac": draft.action,
                    "t": draft.target,
                    "p": draft.prev_hash,
                    "h": compute_hash(draft),
                },
            )
    elif kind == "checkpoint_missing":
        path.unlink()
    elif kind == "checkpoint_stale":
        older = path.read_text(encoding="utf-8")
        _write(factory, owner, 2)
        assert _problems(factory, owner, path) == ()  # a second checkpoint
        path.write_text(older, encoding="utf-8")
    elif kind == "rewrite_all_unkeyed":
        _rewrite_from(engine, owner, 1, None, None)
        # The chain alone now verifies (all plain SHA-256, consistent)...
        assert verify_chain(_records(engine, owner), keys=audit.keys()).ok
        # ...and without the checkpoint file the keyed-since record catches it.
        assert case["expect"] in _problems(factory, owner, None)
    elif kind == "delete_all":
        _as_superuser(engine, "DELETE FROM audit_log WHERE owner_id = :o", {"o": owner})
    elif kind == "forged_alert":
        head = _records(engine, owner)[-1]
        with engine.begin() as conn:  # an INSERT, as the app role may do
            conn.execute(
                text(
                    "INSERT INTO audit_log (owner_id, seq, ts, actor, action, target,"
                    " details, prev_hash, hash) VALUES (:o, :s, :ts, :a, :ac, :t,"
                    " '{}', :p, :h)"
                ),
                {
                    "o": owner,
                    "s": head.seq + 1,
                    "ts": datetime(2099, 1, 1, tzinfo=UTC),
                    "a": cp.ACTOR,
                    "ac": cp.FAILED,
                    "t": f"user:{owner}",
                    "p": head.hash,
                    "h": "e" * 64,
                },
            )
        path.unlink()  # a real problem on top
        assert _alerts(factory, owner, path) == 1
        # Control: a genuine alert this job just wrote does hold the next one.
        assert _alerts(factory, owner, path) == 0
        return
    elif kind == "checkpoint_forged":
        line = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        line.update(seq=ENTRIES + 5, head="f" * 64, sig="0" * 64)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    else:  # pragma: no cover
        pytest.fail(kind)
    assert case["expect"] in _problems(factory, owner, path)


def _app_role_case(engine: Engine, statement: str) -> None:
    with engine.connect() as conn:
        exists = conn.scalar(
            text("SELECT 1 FROM pg_roles WHERE rolname = 'jarvis_app'")
        )
    if not exists:
        pytest.fail("the jarvis_app role was not created by the migration")
    # Control: the role can read and append (rolled back).
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL ROLE jarvis_app"))
        conn.execute(text("SELECT count(*) FROM audit_log"))
        conn.execute(
            text(
                "INSERT INTO audit_checkpoints (owner_id, seq, head) "
                "VALUES (gen_random_uuid(), 1, :h)"
            ),
            {"h": "0" * 64},
        )
        conn.rollback()
    with engine.connect() as conn:
        conn.execute(text("SET LOCAL ROLE jarvis_app"))
        with pytest.raises(DBAPIError) as err:
            conn.execute(text(statement))
        conn.rollback()
    code = getattr(err.value.orig, "sqlstate", None)
    message = str(err.value.orig)
    # Refused by permissions, not by the append-only trigger (which raises the
    # same SQLSTATE 42501 with its own message).
    assert code == "42501", f"{statement!r} failed with {code}"
    assert message.startswith(("permission denied", "must be owner")), (
        f"{statement!r} was not refused by a privilege check: {message[:80]}"
    )
