"""Read-only audit check after a restore (#148).

    python -m jarvis_core.audit_verify [CHECKPOINT_FILE]

Verifies every owner's audit chain (ADR 0015) against the recorded
checkpoints and, when given, a checkpoint file (the copy carried in the
backup). Unlike the hourly job it **writes nothing**: no new checkpoint, no
alert entry, no push. Prints one line per owner, ids and problem codes
only, and exits 1 if any owner has a problem (0 when there is no owner yet).

Reads the database URL and ``JARVIS_AUDIT_KEYS`` from the settings (or
their ``_FILE`` twins).
"""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from jarvis_core import audit, audit_checkpoint
from jarvis_core.settings import Settings


def verify(factory: sessionmaker, path: Path | None) -> list[tuple[str, list[str]]]:  # type: ignore[type-arg]
    """``(owner_id, problems)`` for every owner the log is about."""
    keys = audit.keys()
    file = None
    if path is not None:
        if keys is None:
            return [("-", ["no_audit_keys_for_checkpoint_file"])]
        file = audit_checkpoint.read_file(path, keys)
    out: list[tuple[str, list[str]]] = []
    if file is not None:
        # The file as a whole: unreadable or holding a forged line fails
        # even when no owner is left to check it against (re-review, #196).
        whole = []
        if file.unreadable:
            whole.append(audit_checkpoint.CHECKPOINT_UNREADABLE)
        if file.bad_signature:
            whole.append(audit_checkpoint.CHECKPOINT_BAD_SIGNATURE)
        if whole:
            out.append(("file", whole))
        if file.skipped:
            # Torn or junk lines are skipped by the live job too (a crash
            # mid-write leaves one); worth a look, not a failure.
            print(
                f"note: {file.skipped} non-checkpoint line(s) skipped", file=sys.stderr
            )
    with factory() as db:
        for owner_id in audit_checkpoint.owners_to_check(db, file):
            state = audit_checkpoint.check_owner(db, owner_id, file, keys)
            out.append((str(owner_id), list(state.problems)))
    return out


def main(argv: list[str]) -> int:
    """CLI entry point; returns the exit code."""
    if len(argv) > 1:
        print(__doc__, file=sys.stderr)
        return 2
    settings = Settings()
    audit.configure(settings.audit_keyring())
    path = Path(argv[0]) if argv else None
    engine = create_engine(settings.sqlalchemy_url())
    try:
        results = verify(sessionmaker(bind=engine), path)
    finally:
        engine.dispose()
    for owner, problems in results:
        print(f"{owner} {'ok' if not problems else ','.join(problems)}")
    if not results:
        # No entries, records, file lines or accounts: a backup taken before
        # the first registration. Nothing to verify is not a failure.
        print("no owners: nothing to verify")
        return 0
    return 1 if any(problems for _, problems in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
