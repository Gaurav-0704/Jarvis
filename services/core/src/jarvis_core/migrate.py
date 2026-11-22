"""Run database migrations.

    python -m jarvis_core.migrate              # upgrade to head
    python -m jarvis_core.migrate downgrade base
    python -m jarvis_core.migrate revision -m "add x"   # dev only

Reads ``JARVIS_DATABASE_URL``. Migrations ship inside the package.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from jarvis_core.settings import Environment, Settings

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
DEPLOYED = frozenset({Environment.STAGING, Environment.PRODUCTION})


def alembic_config(url: str) -> Config:
    """Build an Alembic config pointing at the packaged migrations."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    # ConfigParser interpolation: escape % in passwords.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade(url: str, revision: str = "head") -> None:
    """Upgrade the database at ``url`` to ``revision``."""
    command.upgrade(alembic_config(url), revision)


def downgrade(url: str, revision: str) -> None:
    """Downgrade the database at ``url`` to ``revision``."""
    command.downgrade(alembic_config(url), revision)


def main(argv: list[str]) -> None:
    """CLI entry point. Downgrades are refused in staging and production: the
    0001 downgrade drops the audit log and its append-only triggers."""
    settings = Settings()
    if argv[:1] == ["downgrade"] and settings.environment in DEPLOYED:
        sys.exit(f"refusing to downgrade in {settings.environment.value}")
    url = settings.sqlalchemy_url()
    match argv:
        case [] | ["upgrade"]:
            upgrade(url)
        case ["upgrade", rev]:
            upgrade(url, rev)
        case ["downgrade", rev]:
            downgrade(url, rev)
        case ["revision", "-m", message]:
            command.revision(alembic_config(url), message=message)
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
