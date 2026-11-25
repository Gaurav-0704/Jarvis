"""Fail if a migration that is already on ``main`` was changed or removed.

A migration on ``main`` has been (or will be) applied to staging and
production, so editing it in place would leave those databases out of step
with the code. Fix forward with a new migration instead. New migrations
and migrations that exist only on a branch may still change.

Compares blob hashes in git, so it needs the base ref locally (CI checks
out with ``fetch-depth: 0``)::

    python infra/scripts/check_migrations.py [base-ref]   # default origin/main
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping

MIGRATIONS = "services/core/src/jarvis_core/migrations/versions/"


def tree(ref: str, path: str = MIGRATIONS) -> dict[str, str]:
    """File name -> blob hash for the ``.py`` files under ``path`` at ``ref``."""
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "ls-tree", ref, path],  # noqa: S607 - git from PATH, as in CI
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    files: dict[str, str] = {}
    for line in out.splitlines():
        meta, _, name = line.partition("\t")
        if name.endswith(".py"):
            files[name] = meta.split()[2]
    return files


def changed(base: Mapping[str, str], head: Mapping[str, str]) -> list[str]:
    """Migrations on ``base`` that ``head`` modified or removed."""
    problems = []
    for name, blob in sorted(base.items()):
        if name not in head:
            problems.append(f"removed: {name}")
        elif head[name] != blob:
            problems.append(f"modified: {name}")
    return problems


def main(argv: list[str]) -> int:
    """Exit status 1 when a migration on the base ref was changed."""
    base_ref = argv[0] if argv else "origin/main"
    base = tree(base_ref)
    if not base:
        print(f"no migrations found at {base_ref}; is the ref fetched?")
        return 1
    problems = changed(base, tree("HEAD"))
    for problem in problems:
        print(f"migration already on {base_ref} was {problem}")
    if problems:
        print("Fix forward: add a new migration instead.")
        return 1
    print(f"ok: {len(base)} migrations on {base_ref} unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
