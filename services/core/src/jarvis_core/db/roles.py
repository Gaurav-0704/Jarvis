"""The app's least-privilege database role (#18, ADR 0015).

Migrations run as the database owner (``JARVIS_MIGRATION_DATABASE_URL``, or
``JARVIS_DATABASE_URL`` until the owner sets it). The app itself connects as
``jarvis_app``: it can read and write the ordinary tables, but on the
append-only tables (``audit_log``, ``audit_checkpoints``) it may only INSERT
and SELECT. It owns nothing, so it can't disable their triggers, alter or
drop them.

:func:`apply_grants` runs after every upgrade, so new tables get the same
privileges. :func:`check_app_role` is the startup check once the owner has
split the two URLs.
"""

from __future__ import annotations

from sqlalchemy import Connection, Engine, text

APP_ROLE = "jarvis_app"
APPEND_ONLY_TABLES = ("audit_log", "audit_checkpoints")
_READ_ONLY_TABLES = ("alembic_version",)


class AppRoleError(RuntimeError):
    """The app's database role has more power than it should."""


def role_exists(conn: Connection, role: str = APP_ROLE) -> bool:
    """Whether ``role`` exists."""
    return bool(
        conn.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role})
    )


def apply_grants(engine: Engine, role: str = APP_ROLE) -> bool:
    """Give ``role`` exactly the app's privileges. False if it doesn't exist
    (the migration couldn't create it and the owner hasn't yet)."""
    with engine.begin() as conn:
        if not role_exists(conn, role):
            return False
        q = f'"{role}"'
        statements = [
            f"GRANT USAGE ON SCHEMA public TO {q}",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public "
            f"TO {q}",
            f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {q}",
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {q}",
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            f"GRANT USAGE, SELECT ON SEQUENCES TO {q}",
        ]
        statements += [
            f"REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON {t} FROM {q}"
            for t in APPEND_ONLY_TABLES
        ]
        statements += [
            f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {t} FROM {q}"
            for t in _READ_ONLY_TABLES
        ]
        for statement in statements:
            conn.execute(text(statement))
    return True


def check_app_role(conn: Connection) -> None:
    """Refuse to run as a role that could rewrite the audit log: a superuser,
    the owner of an append-only table, or a role allowed to UPDATE, DELETE or
    TRUNCATE it. Raises :class:`AppRoleError` (no secrets in the message)."""
    if conn.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")):
        msg = "the app's database role is a superuser"
        raise AppRoleError(msg)
    for table in APPEND_ONLY_TABLES:
        owner = conn.scalar(
            text(
                "SELECT pg_has_role(current_user, tableowner, 'MEMBER') "
                "FROM pg_tables WHERE schemaname = 'public' AND tablename = :t"
            ),
            {"t": table},
        )
        if owner:
            msg = f"the app's database role owns {table}"
            raise AppRoleError(msg)
        for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
            if conn.scalar(
                text("SELECT has_table_privilege(current_user, :t, :p)"),
                {"t": f"public.{table}", "p": privilege},
            ):
                msg = f"the app's database role may {privilege} {table}"
                raise AppRoleError(msg)
