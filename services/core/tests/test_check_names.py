"""CHECK constraints in the database carry the names the models give them (#503).

Alembic's ``compare_metadata`` doesn't compare CHECK constraints, so
``test_migrations_match_models`` can't catch a migration that names one
``ck_<table>_ck_<table>_...`` (the naming convention's prefix added twice).
These tests compare ``pg_constraint`` with ``Base.metadata`` directly.
"""

from __future__ import annotations

import re
from types import ModuleType

from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Connection, Engine, text

from jarvis_core.db.models import Base
from jarvis_core.migrate import alembic_config, downgrade, upgrade

Diff = dict[str, tuple[list[str], list[str]]]


def _model_checks() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for table in Base.metadata.sorted_tables:
        for ck in table.constraints:
            if isinstance(ck, CheckConstraint):
                out.setdefault(table.name, set()).add(str(ck.name))
    return out


def _db_checks(conn: Connection) -> dict[str, set[str]]:
    rows = conn.execute(
        text(
            "SELECT t.relname, c.conname FROM pg_constraint c"
            " JOIN pg_class t ON t.oid = c.conrelid"
            " JOIN pg_namespace n ON n.oid = t.relnamespace"
            " WHERE n.nspname = 'public' AND c.contype = 'c'"
        )
    ).all()
    out: dict[str, set[str]] = {}
    for table, name in rows:
        out.setdefault(table, set()).add(name)
    return out


def _check_name_diff(conn: Connection) -> Diff:
    """Per table: (names only in the database, names only in the models)."""
    db, model = _db_checks(conn), _model_checks()
    diff: Diff = {}
    for table in sorted(db.keys() | model.keys()):
        extra = sorted(db.get(table, set()) - model.get(table, set()))
        missing = sorted(model.get(table, set()) - db.get(table, set()))
        if extra or missing:
            diff[table] = (extra, missing)
    return diff


def _migration_0049(db_url: str = "postgresql://unused/none") -> ModuleType:
    script = ScriptDirectory.from_config(alembic_config(db_url))
    revision = script.get_revision("0049")
    assert revision is not None
    module = revision.module
    assert isinstance(module, ModuleType)
    return module


def test_every_check_has_its_models_name(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        assert _check_name_diff(conn) == {}


def test_a_doubled_name_is_caught(migrated_engine: Engine) -> None:
    """Positive control: rename one check to the doubled form (rolled back)."""
    doubled = "ck_approvals_ck_approvals_status_valid"
    with migrated_engine.connect() as conn, conn.begin() as tx:
        conn.execute(
            text(
                "ALTER TABLE approvals RENAME CONSTRAINT"
                f" ck_approvals_status_valid TO {doubled}"
            )
        )
        assert _check_name_diff(conn) == {
            "approvals": ([doubled], ["ck_approvals_status_valid"])
        }
        tx.rollback()


def test_the_renames_end_on_model_names() -> None:
    """Every target in 0049's list is a check the model declares on that
    table, and every old name is the doubled (or truncated) form of one."""
    model = _model_checks()
    renames = _migration_0049().RENAMES
    assert len({(t, new) for t, _, new in renames}) == len(renames)
    for table, old, new in renames:
        assert new in model.get(table, set()), (table, new)
        doubled = f"ck_{table}_{new}"
        # A name past Postgres's 63 characters was cut by SQLAlchemy, which
        # adds "_" and 4 hex digits of a hash.
        cut = (
            len(doubled) > 63
            and re.fullmatch(r"_[0-9a-f]{4}", old[-5:]) is not None
            and doubled.startswith(old[:-5])
        )
        assert old == doubled or cut, (table, old)


def test_0049_downgrade_restores_the_old_names(
    db_url: str, migrated_engine: Engine
) -> None:
    """The older migrations' downgrades drop the old names, so 0049's
    downgrade must bring every one back. If the upgrade here fails, the
    shared test database is left at 0048: look at this test's error first."""
    renames = _migration_0049(db_url).RENAMES
    downgrade(db_url, "0048")
    try:
        with migrated_engine.connect() as conn:
            db = _db_checks(conn)
        assert all(old in db.get(table, set()) for table, old, _ in renames)
        assert not any(new in db.get(table, set()) for table, _, new in renames)
    finally:
        upgrade(db_url)
    with migrated_engine.connect() as conn:
        assert _check_name_diff(conn) == {}
