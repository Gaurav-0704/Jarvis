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

import base64
import hashlib
import hmac
import secrets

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


# --- Laptop host: the app role's login (#136) ---------------------------------

SCRAM_ITERATIONS = 4096
_PRINTABLE_ASCII = frozenset(chr(c) for c in range(0x21, 0x7F))


def scram_sha256_verifier(
    password: str, salt: bytes | None = None, iterations: int = SCRAM_ITERATIONS
) -> str:
    """A Postgres SCRAM-SHA-256 verifier (RFC 5802/7677) for ``password``.

    Postgres stores exactly this string, so sending it in ``ALTER ROLE ...
    PASSWORD`` means the plain password never reaches the server, its logs
    or ``pg_stat_activity``. Only printable ASCII passwords are accepted:
    Postgres applies SASLprep, which is the identity on them, so the
    verifier matches what the client computes at login.
    """
    if not password or not set(password) <= _PRINTABLE_ASCII:
        msg = "the app role password must be non-empty printable ASCII"
        raise AppRoleError(msg)
    salt = salt if salt is not None else secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    b64 = base64.b64encode
    return (
        f"SCRAM-SHA-256${iterations}:{b64(salt).decode()}"
        f"${b64(stored_key).decode()}:{b64(server_key).decode()}"
    )


_VERIFIER_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=$:-"
)


def set_app_role_login(engine: Engine, password: str, role: str = APP_ROLE) -> None:
    """Let ``role`` log in with ``password`` (as a SCRAM verifier).

    The role must already exist (migration 0025 creates it). ALTER ROLE takes
    no bind parameters, so the verifier is checked to hold only base64 and
    separator characters before it is put in the statement.
    """
    verifier = scram_sha256_verifier(password)
    if not set(verifier) <= _VERIFIER_CHARS:  # pragma: no cover - by construction
        msg = "unexpected characters in the SCRAM verifier"
        raise AppRoleError(msg)
    with engine.begin() as conn:
        if not role_exists(conn, role):
            msg = f"role {role} doesn't exist; run the migrations as the owner first"
            raise AppRoleError(msg)
        # Not text(): it would read ":<base64>" in the verifier as a bind
        # parameter. The verifier has no quote, colon-name or percent issue
        # for the driver (checked above).
        conn.exec_driver_sql(f"ALTER ROLE \"{role}\" WITH LOGIN PASSWORD '{verifier}'")
