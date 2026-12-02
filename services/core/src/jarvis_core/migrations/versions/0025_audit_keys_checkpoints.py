"""Keyed audit hashes, checkpoint records, the app's least-privilege role
(#18, ADR 0015).

* ``audit_log.hash_kid``: the key id of an entry's HMAC; null on entries
  written with plain SHA-256 before the audit keys were set.
* ``audit_checkpoints``: append-only record of each signed checkpoint
  written outside Postgres.
* The ``jarvis_app`` role (no login until the owner enables it): the role
  the app connects as once the owner switches ``JARVIS_DATABASE_URL`` to it.
  Its privileges are (re)applied by ``jarvis_core.db.roles`` after every
  upgrade. Creating it needs CREATEROLE; without that the migration goes on
  and the owner creates the role by hand (docs/OWNER_ACTIONS.md).

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CREATE_ROLE = """
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jarvis_app') THEN
    CREATE ROLE jarvis_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
      NOREPLICATION NOBYPASSRLS;
  END IF;
EXCEPTION WHEN insufficient_privilege THEN
  RAISE NOTICE 'jarvis_app not created (no CREATEROLE); see OWNER_ACTIONS';
END
$$;
"""


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("hash_kid", sa.String(32), nullable=True))
    op.create_table(
        "audit_checkpoints",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("head", sa.String(64), nullable=False),
        sa.Column("keyed_since", sa.BigInteger(), nullable=True),
        sa.Column("in_file", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_checkpoints"),
        sa.UniqueConstraint(
            "owner_id", "seq", "in_file", name="uq_audit_checkpoints_owner_seq"
        ),
    )
    # Same append-only triggers as audit_log (function from migration 0001).
    op.execute(
        "CREATE TRIGGER audit_checkpoints_no_update_delete BEFORE UPDATE OR DELETE "
        "ON audit_checkpoints FOR EACH ROW EXECUTE FUNCTION audit_log_append_only()"
    )
    op.execute(
        "CREATE TRIGGER audit_checkpoints_no_truncate BEFORE TRUNCATE "
        "ON audit_checkpoints FOR EACH STATEMENT "
        "EXECUTE FUNCTION audit_log_append_only()"
    )
    op.execute(_CREATE_ROLE)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS audit_checkpoints_no_truncate ON audit_checkpoints"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS audit_checkpoints_no_update_delete ON audit_checkpoints"
    )
    op.drop_table("audit_checkpoints")
    op.drop_column("audit_log", "hash_kid")
    # The role is left in place: it may own grants elsewhere or be in use.
