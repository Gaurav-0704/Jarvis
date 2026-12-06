"""The migrations form one chain: exactly one Alembic head (#346).

Two PRs that both build on the same parent leave two heads, and every
database test then fails on ``upgrade head`` with Alembic's "multiple heads"
error. This test says so directly, by name, with no database.
"""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "services/core/src/jarvis_core/migrations"


def _script() -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    return ScriptDirectory.from_config(config)


def test_there_is_exactly_one_migration_head() -> None:
    heads = _script().get_heads()
    assert len(heads) == 1, f"migration heads: {sorted(heads)} (re-parent one)"


def test_the_scan_sees_the_chain() -> None:
    """Positive control: the chain is found and walks back to the first."""
    revisions = list(_script().walk_revisions())
    assert len(revisions) > 30
    assert revisions[-1].down_revision is None
