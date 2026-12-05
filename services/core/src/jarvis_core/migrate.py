"""Run database migrations.

    python -m jarvis_core.migrate              # upgrade to head
    python -m jarvis_core.migrate downgrade base
    python -m jarvis_core.migrate revision -m "add x"   # dev only

Reads ``JARVIS_MIGRATION_DATABASE_URL`` (the database owner), falling back
to ``JARVIS_DATABASE_URL`` until the owner splits them (#18, ADR 0015).
After every upgrade the app role's privileges are re-applied
(:mod:`jarvis_core.db.roles`). Migrations ship inside the package.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine

from jarvis_core.db import roles, sealed
from jarvis_core.settings import Settings

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


class SchemaNotAtHeadError(RuntimeError):
    """The database schema doesn't match the migrations shipped in this build."""


def head_revisions() -> set[str]:
    """Return the head revision id(s) of the packaged migrations."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return set(ScriptDirectory.from_config(cfg).get_heads())


def current_revisions(engine: Engine) -> set[str]:
    """Return the revision id(s) the database is at (empty if unmigrated)."""
    with engine.connect() as conn:
        return set(MigrationContext.configure(conn).get_current_heads())


def require_schema_at_head(engine: Engine) -> None:
    """Raise :class:`SchemaNotAtHeadError` unless the database is at head.

    Called at startup in deployed environments, so a skipped or failed
    pre-deploy migration fails the deploy (the old version keeps serving)
    instead of serving 500s behind a healthy ``/health`` (issue #22).
    """
    current, heads = current_revisions(engine), head_revisions()
    if current != heads:
        found = ", ".join(sorted(current)) or "none (unmigrated)"
        msg = (
            f"database schema is at {found}, expected {', '.join(sorted(heads))}; "
            "run `python -m jarvis_core.migrate` (the pre-deploy command)"
        )
        raise SchemaNotAtHeadError(msg)


def alembic_config(url: str) -> Config:
    """Build an Alembic config pointing at the packaged migrations."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    # ConfigParser interpolation: escape % in passwords.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade(
    url: str, revision: str = "head", app_role_password: SecretStr | None = None
) -> None:
    """Upgrade the database at ``url`` to ``revision``, then re-apply the app
    role's privileges (new tables included). With ``app_role_password``
    (the laptop host, #136) the app role may then log in with it."""
    command.upgrade(alembic_config(url), revision)
    engine = create_engine(url)
    try:
        roles.apply_grants(engine)
        if app_role_password is not None:
            roles.set_app_role_login(engine, app_role_password.get_secret_value())
    finally:
        engine.dispose()


def downgrade(url: str, revision: str) -> None:
    """Downgrade the database at ``url`` to ``revision``."""
    command.downgrade(alembic_config(url), revision)


def main(argv: list[str]) -> None:
    """CLI entry point. Downgrades are refused in staging and production: the
    0001 downgrade drops the audit log and its append-only triggers."""
    settings = Settings()
    if argv[:1] == ["downgrade"] and settings.is_deployed():
        sys.exit(f"refusing to downgrade in {settings.environment.value} (deployed)")
    url = settings.migration_sqlalchemy_url()
    if settings.encryption_keys is not None and settings.name_hash_keys is not None:
        # Migration 0013 seals existing rows (ADR 0009); it refuses to run
        # on a database with rows when no keys are configured.
        sealed.configure(settings.keyring(), settings.name_hash_keyring())
    match argv:
        case [] | ["upgrade"]:
            upgrade(url, app_role_password=settings.app_role_password)
        case ["upgrade", rev]:
            upgrade(url, rev, app_role_password=settings.app_role_password)
        case ["downgrade", rev]:
            downgrade(url, rev)
        case ["revision", "-m", message]:
            command.revision(alembic_config(url), message=message)
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
