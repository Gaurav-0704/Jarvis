"""Database checks (#140): schema, the app's role, the append-only triggers,
the audit chains and lockout risk.

Everything runs in one **read-only** transaction that is rolled back, so the
self-audit can't write an audit entry, a checkpoint or a keyed marker even by
mistake (Postgres refuses any write). Results hold counts and fixed codes,
never an owner id.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Connection, Engine, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core import audit_checkpoint as cp
from jarvis_core.db.models import Device, RecoveryCode, User
from jarvis_core.db.roles import APPEND_ONLY_TABLES, AppRoleError, check_app_role
from jarvis_core.migrate import head_revisions
from jarvis_core.selfaudit.results import Result, fail, passed, skip, warn
from jarvis_core.settings import Settings
from jarvis_guardian.crypto import CryptoError

# Each append-only table needs both triggers, enabled (migrations 0001, 0025).
_TRIGGERS = {
    table: (f"{table}_no_update_delete", f"{table}_no_truncate")
    for table in APPEND_ONLY_TABLES
}
# The function migration 0001 creates, as Postgres stores its body (prosrc).
# A test keeps this equal to the migration.
APPEND_ONLY_FUNCTION = "audit_log_append_only"
APPEND_ONLY_BODY = """
BEGIN
  RAISE EXCEPTION 'audit_log is append-only (% blocked)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END;
"""
# pg_trigger.tgtype bits: ROW 1, BEFORE 2, DELETE 8, UPDATE 16, TRUNCATE 32.
# A trigger re-created for other events, or AFTER, would let edits through.
_UPDATE_DELETE = 1 | 2 | 8 | 16  # BEFORE UPDATE OR DELETE, FOR EACH ROW
_TRUNCATE = 2 | 32  # BEFORE TRUNCATE, FOR EACH STATEMENT
_TRIGGER_TYPES = {
    f"{table}_{suffix}": bits
    for table in APPEND_ONLY_TABLES
    for suffix, bits in (
        ("no_update_delete", _UPDATE_DELETE),
        ("no_truncate", _TRUNCATE),
    )
}
DB_CHECKS = (
    "database.schema",
    "database.app_role",
    "database.append_only",
    "database.audit_chains",
    "database.bootstrap_token",
    "database.account_recovery",
)


def check_schema(conn: Connection, settings: Settings) -> Result:
    """The schema is at the packaged Alembic head."""
    name = "database.schema"
    if current_revisions_on(conn) != head_revisions():
        return fail(
            name,
            "The database schema is not at the expected migration.",
            "Run `python -m jarvis_core.migrate` (the pre-deploy command).",
        )
    return passed(name, "The schema is at the latest migration.")


def current_revisions_on(conn: Connection) -> set[str]:
    """Revisions recorded in ``alembic_version`` (empty if unmigrated)."""
    try:
        with conn.begin_nested():
            rows = conn.execute(text("SELECT version_num FROM alembic_version"))
            return {r[0] for r in rows}
    except SQLAlchemyError:
        return set()


def check_app_role_result(conn: Connection, settings: Settings) -> Result:
    """The app's role can't rewrite the audit log (ADR 0015)."""
    name = "database.app_role"
    try:
        with conn.begin_nested():
            check_app_role(conn)
    except AppRoleError:
        reason = (
            "The app's database role could rewrite the activity log "
            "(superuser, table owner, or UPDATE/DELETE/TRUNCATE on it)."
        )
        fix = "Connect the app as jarvis_app (docs/OWNER_ACTIONS.md #11)."
        if settings.migration_database_url is None:
            return warn(name, reason, fix)
        return fail(name, reason, fix)
    return passed(name, "The app's role may only read and add activity-log entries.")


def normalise_sql(body: str) -> str:
    """A function body with whitespace collapsed, for comparison."""
    return " ".join(body.split())


def check_append_only(conn: Connection, settings: Settings) -> Result:
    """Both append-only triggers exist, are enabled, and call the append-only
    function, whose body is still the one migration 0001 created (#171): a
    body replaced with ``RETURN NEW`` would keep every trigger "on" while
    letting edits through."""
    name = "database.append_only"
    rows = conn.execute(
        text(
            "SELECT c.relname, t.tgname, t.tgenabled, p.proname, p.prosrc, "
            "t.tgtype, t.tgqual IS NULL, t.tgattr::text = '' "
            "FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_proc p ON p.oid = t.tgfoid "
            "WHERE n.nspname = 'public' AND NOT t.tgisinternal"
        )
    ).all()
    # "O" (origin) and "A" (always) fire in normal sessions; "D" (disabled)
    # and "R" (replica only) don't.
    enabled = {
        (r[0], r[1])
        for r in rows
        if r[2] in ("O", "A")
        and r[5] == _TRIGGER_TYPES.get(r[1])
        and r[6]  # no WHEN condition: it fires every time
        and r[7]  # no column list: UPDATE OF <column> would skip other columns
        and r[3] == APPEND_ONLY_FUNCTION
        and normalise_sql(r[4]) == normalise_sql(APPEND_ONLY_BODY)
    }
    missing = sum(
        1
        for table, names in _TRIGGERS.items()
        for trigger in names
        if (table, trigger) not in enabled
    )
    if missing:
        return fail(
            name,
            f"{missing} append-only trigger(s) on the audit tables are missing, "
            "disabled, conditional, limited to some columns, for other events, or "
            "call a changed function.",
            "Re-create them (migrations 0001 and 0025) and find out who removed them.",
        )
    return passed(name, "Append-only triggers are on for both audit tables.")


def check_audit_chains(conn: Connection, settings: Settings) -> Result:
    """Every owner's chain verifies against the checkpoints. The same check
    as the hourly job, but it never writes and never alerts."""
    name = "database.audit_chains"
    keys = audit.keys()
    path = settings.audit_checkpoint_path
    file = cp.read_file(Path(path), keys) if path and keys is not None else None
    db = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        owners = cp.owners_to_check(db, file)
        broken = 0
        codes: set[str] = set()
        for owner_id in owners:
            state = cp.check_owner(db, owner_id, file, keys)
            if state.problems:
                broken += 1
                codes.update(state.problems)
    finally:
        db.close()
    if broken:
        return fail(
            name,
            f"{broken} of {len(owners)} activity log(s) failed verification "
            f"({', '.join(sorted(codes))}).",
            "Don't trust the activity log until this is explained; see ADR 0015.",
        )
    return passed(name, f"{len(owners)} activity log(s) verify.")


def check_bootstrap_token(conn: Connection, settings: Settings) -> Result:
    """The first-owner token is gone once an owner exists."""
    name = "database.bootstrap_token"
    if settings.bootstrap_token is None:
        return passed(name, "JARVIS_BOOTSTRAP_TOKEN is not set.")
    users = conn.scalar(select(func.count()).select_from(User)) or 0
    if users:
        return warn(
            name,
            "JARVIS_BOOTSTRAP_TOKEN is still set after first-owner setup.",
            "Delete JARVIS_BOOTSTRAP_TOKEN.",
        )
    return passed(name, "The bootstrap token is set and no owner exists yet.")


def check_account_recovery(conn: Connection, settings: Settings) -> Result:
    """Owners who'd be locked out by one lost device (counts only)."""
    name = "database.account_recovery"
    devices = dict(
        conn.execute(
            select(User.id, func.count(Device.id))
            .outerjoin(
                Device, (Device.owner_id == User.id) & Device.revoked_at.is_(None)
            )
            .group_by(User.id)
        ).all()
    )
    codes = dict(
        conn.execute(
            select(RecoveryCode.owner_id, func.count())
            .where(RecoveryCode.used_at.is_(None))
            .group_by(RecoveryCode.owner_id)
        ).all()
    )
    one_passkey = sum(1 for n in devices.values() if n <= 1)
    no_codes = sum(1 for owner in devices if not codes.get(owner))
    if one_passkey or no_codes:
        return warn(
            name,
            f"{one_passkey} account(s) have at most one passkey and {no_codes} "
            "have no unused recovery codes.",
            "Add a second passkey and create recovery codes in Settings.",
        )
    return passed(name, f"{len(devices)} account(s) have a second way back in.")


_CHECKS: tuple[Callable[[Connection, Settings], Result], ...] = (
    check_schema,
    check_app_role_result,
    check_append_only,
    check_audit_chains,
    check_bootstrap_token,
    check_account_recovery,
)


def run(engine: Engine | None, settings: Settings) -> list[Result]:
    """Run every database check in one read-only transaction."""
    if engine is None:
        return [skip(n, "JARVIS_DATABASE_URL is not set.") for n in DB_CHECKS]
    try:
        audit.configure(settings.audit_keyring())
        keys_ok = True
    except (CryptoError, RuntimeError, ValueError):
        audit.configure(None)  # config.audit_keys reports it
        keys_ok = False
    try:
        conn = engine.connect()
    except SQLAlchemyError:
        return [skip(n, "Could not connect to the database.") for n in DB_CHECKS]
    results: list[Result] = []
    with conn:
        trans = conn.begin()
        try:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            for check, name in zip(_CHECKS, DB_CHECKS, strict=True):
                if name == "database.audit_chains" and not keys_ok:
                    results.append(skip(name, "JARVIS_AUDIT_KEYS is malformed."))
                    continue
                try:
                    with conn.begin_nested():
                        results.append(check(conn, settings))
                except SQLAlchemyError:
                    results.append(skip(name, "The database refused the query."))
                except Exception:  # one check must not hide the rest
                    results.append(skip(name, "The check could not run."))
        finally:
            trans.rollback()
    return results
