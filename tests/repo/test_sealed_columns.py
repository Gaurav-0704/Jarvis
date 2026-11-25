"""Sealed columns (ADR 0009) are only touched through the ORM.

Core-level SQL bypasses the mapper events that encrypt and decrypt: a
``select(Message.body)`` returns ciphertext, and an ``update(...).values(
body=...)`` or ``insert(...).values(body=...)`` would store plain text.
Only the sealing module and migrations may do that.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "services/core/src/jarvis_core"
ALLOWED = {SRC / "db/sealed.py", SRC / "db/models.py"}

MODELS = r"(?:Message|Capture|Commitment|Person|PersonFact|Task)"
# A sealed column used as a SQL expression: Message.body, Commitment.who ...
COLUMN_EXPR = re.compile(
    r"\b(?:Message\.body|Capture\.body|Commitment\.(?:who|what)"
    r"|Person\.name\b(?!_)|PersonFact\.text"
    r"|Task\.(?:title|scope\b(?!_)|scope_people))\b"
)
# Core insert/update on a sealed model that sets a sealed column.
CORE_WRITE = re.compile(
    rf"\b(?:update|insert|pg_insert)\(\s*{MODELS}\s*\)[^;]{{0,600}}?\.values\("
    r"[^)]*\b(?:body|who|what|name|text|title|scope|scope_people)\s*=",
)


def _sources() -> list[Path]:
    return [
        p for p in SRC.rglob("*.py") if "migrations" not in p.parts and p not in ALLOWED
    ]


def test_no_core_sql_on_sealed_columns() -> None:
    offenders = []
    for path in _sources():
        text = path.read_text(encoding="utf-8")
        for pattern in (COLUMN_EXPR, CORE_WRITE):
            for m in pattern.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{line}")
    assert offenders == []


def test_the_scan_sees_offences() -> None:
    """Positive control: the patterns match what they must forbid, and the
    scan covers the service code."""
    files = _sources()
    assert SRC / "people.py" in files and len(files) > 20
    assert COLUMN_EXPR.search("select(Message.body)")
    assert COLUMN_EXPR.search("func.lower(Commitment.who)")
    assert COLUMN_EXPR.search("Person.name == x")
    assert not COLUMN_EXPR.search("Person.name_hash == x")
    assert COLUMN_EXPR.search("select(Task.title)")
    assert COLUMN_EXPR.search("Task.scope == s")
    assert not COLUMN_EXPR.search("Task.scope_kinds")
    assert CORE_WRITE.search("update(Task).where(x).values(title='t')")
    assert CORE_WRITE.search("update(Commitment).where(x).values(who='')")
    assert CORE_WRITE.search("pg_insert(Person)\n    .values(\n  name=n)")
    assert not CORE_WRITE.search("update(Person).where(x).values(status='known')")
