"""Database schema tests (issue #5)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.db.models import (
    DEFAULT_ASSISTANT_NAME,
    AuditLogEntry,
    Base,
    FederationInvite,
    User,
    UserSettings,
)
from jarvis_core.migrate import (
    SchemaNotAtHeadError,
    alembic_config,
    current_revisions,
    downgrade,
    head_revisions,
    require_schema_at_head,
    upgrade,
)
from jarvis_core.migrate import main as migrate_main
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import generate_key

BASE_TABLES = {"users", "devices", "settings", "audit_log"}


def _user(db: Session) -> User:
    uid = uuid.uuid4()
    user = User(id=uid, owner_id=uid, display_name="Owner")
    db.add(user)
    db.flush()
    return user


# --- no database needed -------------------------------------------------


def test_every_model_table_has_owner_id() -> None:
    missing = [t.name for t in Base.metadata.sorted_tables if "owner_id" not in t.c]
    assert not missing, f"tables without owner_id: {missing}"


def test_base_tables_defined() -> None:
    assert set(Base.metadata.tables) >= BASE_TABLES


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgres://u:p@h:5432/d", "postgresql+psycopg://u:p@h:5432/d"),
        ("postgresql://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
        ("postgresql+psycopg://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
    ],
)
def test_database_url_normalised(raw: str, expected: str) -> None:
    assert normalise_database_url(raw) == expected


def test_database_url_is_secret() -> None:
    settings = Settings(database_url="postgresql://u:topsecretpw@h/d")  # type: ignore[arg-type]
    assert "topsecretpw" not in repr(settings)
    assert "postgresql://u:topsecretpw@h/d" in settings.secret_values()


# --- database ------------------------------------------------------------


def test_every_db_table_has_owner_id(migrated_engine: Engine) -> None:
    insp = inspect(migrated_engine)
    tables = set(insp.get_table_names()) - {"alembic_version"}
    assert tables >= BASE_TABLES
    missing = [
        t for t in tables if "owner_id" not in {c["name"] for c in insp.get_columns(t)}
    ]
    assert not missing, f"tables without owner_id: {missing}"


def test_migrations_match_models(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], f"models and migrations differ: {diff}"


def test_pgvector_installed(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        ext = conn.execute(
            text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
        ).scalar()
    assert ext == "vector"


def test_settings_defaults(db: Session) -> None:
    user = _user(db)
    db.add(UserSettings(owner_id=user.id))
    db.flush()
    row = db.query(UserSettings).filter_by(owner_id=user.id).one()
    assert row.assistant_name == DEFAULT_ASSISTANT_NAME == "Jarvis"
    assert row.kill_switch is False


def test_settings_db_server_default(db: Session) -> None:
    user = _user(db)
    db.execute(
        text("INSERT INTO settings (id, owner_id) VALUES (:id, :o)"),
        {"id": uuid.uuid4(), "o": user.id},
    )
    name, kill = db.execute(
        text("SELECT assistant_name, kill_switch FROM settings WHERE owner_id = :o"),
        {"o": user.id},
    ).one()
    assert (name, kill) == ("Jarvis", False)


def test_one_settings_row_per_owner(db: Session) -> None:
    user = _user(db)
    db.add(UserSettings(owner_id=user.id))
    db.flush()
    db.add(UserSettings(owner_id=user.id))
    with pytest.raises(IntegrityError):
        db.flush()


def test_user_owner_must_be_self(db: Session) -> None:
    db.add(User(id=uuid.uuid4(), owner_id=uuid.uuid4(), display_name="x"))
    with pytest.raises(IntegrityError):
        db.flush()


def _audit_row(owner: uuid.UUID) -> AuditLogEntry:
    return AuditLogEntry(
        owner_id=owner,
        seq=1,
        ts=datetime.now(UTC),
        actor="system",
        action="test",
        target="t",
        details={},
        prev_hash="0" * 64,
        hash="a" * 64,
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET action = 'tampered'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ],
)
def test_audit_log_is_append_only(db: Session, statement: str) -> None:
    db.add(_audit_row(uuid.uuid4()))
    db.flush()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text(statement))


def test_migration_down_and_up(db_url: str, migrated_engine: Engine) -> None:
    downgrade(db_url, "base")
    names = set(inspect(create_engine(db_url)).get_table_names())
    assert not (names & BASE_TABLES)
    upgrade(db_url)
    names = set(inspect(create_engine(db_url)).get_table_names())
    assert names >= BASE_TABLES


@pytest.mark.parametrize("env", ["staging", "production"])
def test_cli_refuses_downgrade_when_deployed(
    env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JARVIS_ENVIRONMENT", env)
    monkeypatch.setenv("JARVIS_DATABASE_URL", "postgresql://u:p@nowhere.invalid/d")
    with pytest.raises(SystemExit, match="refusing to downgrade"):
        migrate_main(["downgrade", "base"])


def test_cli_refuses_downgrade_on_railway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_ENVIRONMENT", raising=False)
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "p")
    monkeypatch.setenv("JARVIS_DATABASE_URL", "postgresql://u:p@nowhere.invalid/d")
    with pytest.raises(SystemExit, match="refusing to downgrade"):
        migrate_main(["downgrade", "base"])


def test_schema_guard_passes_at_head(migrated_engine: Engine) -> None:
    require_schema_at_head(migrated_engine)
    assert current_revisions(migrated_engine) == head_revisions()


def _one_behind_head(db_url: str) -> str:
    """A revision one step behind the single head (its first parent)."""
    script = ScriptDirectory.from_config(alembic_config(db_url))
    (head,) = script.get_heads()
    parent = script.get_revision(head).down_revision
    assert parent is not None
    return parent if isinstance(parent, str) else parent[0]


def test_schema_guard_rejects_behind_and_empty(
    db_url: str, migrated_engine: Engine
) -> None:
    """Issue #22: a skipped pre-deploy migration must fail startup."""
    try:
        # One step behind head, named: "-1" is ambiguous when the head is a
        # merge revision (0042 joins 0040 and 0041, #359).
        downgrade(db_url, _one_behind_head(db_url))
        with pytest.raises(SchemaNotAtHeadError, match=r"jarvis_core\.migrate"):
            require_schema_at_head(migrated_engine)
        downgrade(db_url, "base")
        with pytest.raises(SchemaNotAtHeadError, match="unmigrated"):
            require_schema_at_head(migrated_engine)
    finally:
        upgrade(db_url)
    require_schema_at_head(migrated_engine)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_deployed_app_refuses_unmigrated_db(
    env: str, db_url: str, migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployed = Settings(
        environment=Environment(env),
        database_url=SecretStr(db_url),
        encryption_keys=SecretStr(_keyring_env()),
        name_hash_keys=SecretStr(_keyring_env()),
        rp_id="jarvis.test",
        allowed_origins=["https://jarvis.test"],
        # Deployed off Railway must name its client-IP source (#136).
        client_ip_source="x-real-ip",
    )
    try:
        downgrade(db_url, "base")
        with pytest.raises(SchemaNotAtHeadError):
            create_app(deployed)
        # Not deployed: no check (tests and local dev migrate on their own).
        create_app(deployed.model_copy(update={"environment": Environment.TEST}))
    finally:
        upgrade(db_url)
    create_app(deployed)  # at head: starts


def _keyring_env() -> str:
    return "k1:" + generate_key()


def test_step_up_backfill_uses_created_at(migrated_engine: Engine) -> None:
    """Round-2 review B7: migration 0003 must not mark old sessions as fresh."""
    text_0003 = (
        Path(__file__).resolve().parents[1]
        / "src/jarvis_core/migrations/versions/0003_session_step_up.py"
    ).read_text(encoding="utf-8")
    assert "SET authenticated_at = created_at" in text_0003


# --- federation invites: an ended invite has no key (#498) -------------------


def _invite_row(owner: uuid.UUID, status: str, key: str | None) -> FederationInvite:
    return FederationInvite(
        owner_id=owner,
        lookup_hash=uuid.uuid4().bytes,
        key=key,
        status=status,
        attempts=0,
        expires_at=datetime.now(UTC),
    )


def _owner(db: Session) -> uuid.UUID:
    uid = uuid.uuid4()
    db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    db.flush()
    return uid


@pytest.mark.parametrize(
    ("status", "key"),
    [("ended", "a2V5"), ("open", None), ("used", None)],
)
def test_an_invite_key_must_match_its_status(
    db: Session, status: str, key: str | None
) -> None:
    owner = _owner(db)
    db.add(_invite_row(owner, status, key))
    with pytest.raises(IntegrityError, match="key_matches_status"):
        db.flush()


@pytest.mark.parametrize(
    "change", [{"key": None}, {"status": "ended"}, {"status": "used", "key": None}]
)
def test_an_update_that_splits_key_and_status_is_refused(
    db: Session, change: dict[str, str | None]
) -> None:
    owner = _owner(db)
    live = _invite_row(owner, "open", "a2V5")
    db.add(live)
    db.flush()
    for name, value in change.items():
        setattr(live, name, value)
    with pytest.raises(IntegrityError, match="key_matches_status"):
        db.flush()


def test_the_invite_key_check_has_the_models_name(migrated_engine: Engine) -> None:
    """The migration's constraint is named as the model names it, so a later
    migration can drop it by that name (#498 review)."""
    with migrated_engine.connect() as conn:
        names = set(
            conn.execute(
                text(
                    "SELECT conname FROM pg_constraint"
                    " WHERE conrelid = 'federation_invites'::regclass AND contype = 'c'"
                )
            ).scalars()
        )
    assert "ck_federation_invites_key_matches_status" in names


def test_ending_an_invite_passes_the_key_check(db: Session) -> None:
    """Control: live invites keep their key, and end() clears it with the status."""
    owner = _owner(db)
    live = _invite_row(owner, "open", "a2V5")
    used = _invite_row(owner, "used", "a2V5")
    db.add_all([live, used])
    db.flush()
    live.end()
    db.flush()
    db.refresh(live)
    assert (live.status, live.key, used.key is not None) == ("ended", None, True)


def test_the_invite_key_migration_ends_broken_rows(
    db_url: str, migrated_engine: Engine
) -> None:
    """Rows that break the check before 0048 are ended (their key cleared).
    If the upgrade here fails, the shared test database is left at 0047 and
    later tests fail too: look at this test's error first."""
    owner: uuid.UUID | None = None
    downgrade(db_url, "0047")
    try:
        with Session(migrated_engine) as db, db.begin():
            owner = _owner(db)
            rows = {
                "keyless_open": _invite_row(owner, "open", None),
                "keyed_ended": _invite_row(owner, "ended", "a2V5"),
                "fine_open": _invite_row(owner, "open", "a2V5"),
                "fine_ended": _invite_row(owner, "ended", None),
            }
            db.add_all(rows.values())
            db.flush()
            ids = {name: row.id for name, row in rows.items()}
        upgrade(db_url)
        with migrated_engine.connect() as conn:
            got = {
                name: tuple(
                    conn.execute(
                        text(
                            "SELECT status, key IS NULL FROM federation_invites"
                            " WHERE id = :i"
                        ),
                        {"i": row_id},
                    ).one()
                )
                for name, row_id in ids.items()
            }
        assert got == {
            "keyless_open": ("ended", True),
            "keyed_ended": ("ended", True),
            "fine_open": ("open", False),  # control: left alone
            "fine_ended": ("ended", True),
        }
    finally:
        upgrade(db_url)
        if owner is not None:
            with migrated_engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM federation_invites WHERE owner_id = :o"),
                    {"o": owner},
                )
                conn.execute(text("DELETE FROM users WHERE id = :o"), {"o": owner})
