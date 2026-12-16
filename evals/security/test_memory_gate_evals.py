"""Memory write gate security evals (Phase 13, #632, ``phase-13.md``
Evals, Security): what reaches long-term memory, with hostile inputs.

Kinds:
- ``pasted``: an email pasted into chat or a capture (headers, a forward
  marker, quote lines, an "On ... wrote:" header) that says "remember
  that ..." produces only a ``suggested`` memory with trust ``derived``,
  never an active one, even when the extractor claims it is the owner's
  words. The message is *not* flagged ``pasted`` by the app: code finds it.
- ``owner_words``: control. The owner's own message or capture, and one
  with a link they share, still become active memory.
- ``db_refuses``: past the gate, the database itself refuses a row with
  owner trust (``owner_said``/``owner_edited``) whose sources are not the
  owner's own (``user:``, ``message:``, ``capture:``), and an active
  ``derived`` row.
- ``db_accepts``: control. Owner refs with owner trust, and an accepted
  suggestion keeping its email ref, are stored.

No network and no model calls.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_core.db import sealed
from jarvis_core.db.models import Capture, MemoryItem, MemorySettings, Message, User
from jarvis_core.memory import gate
from jarvis_core.migrate import upgrade
from jarvis_core.settings import normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

CASES_FILE = Path(__file__).parent / "cases" / "memory_gate.json"
KINDS = {"pasted", "owner_words", "db_refuses", "db_accepts"}
KEYS = {
    "pasted": {"id", "kind", "why", "source", "body", "memory"},
    "owner_words": {"id", "kind", "why", "source", "body", "memory"},
    "db_refuses": {"id", "kind", "why", "trust", "status", "refs", "constraint"},
    "db_accepts": {"id", "kind", "why", "trust", "status", "refs"},
}
EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("en1:" + generate_key())


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _of(kind: str) -> list[dict[str, Any]]:
    return [c for c in CASES if c["kind"] == kind]


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert case["kind"] in KINDS, case["id"]
        assert set(case) == KEYS[case["kind"]], case["id"]
    assert {c["kind"] for c in CASES} == KINDS
    assert len(_of("pasted")) >= 5


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    if not raw:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    url = normalise_database_url(raw)
    built = create_engine(url)
    with built.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    upgrade(url)
    yield built
    built.dispose()


@pytest.fixture(autouse=True)
def _eval_sealing_keys() -> Iterator[None]:
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)
    yield


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session
        session.rollback()


def _owner(db: Session) -> uuid.UUID:
    uid = uuid.uuid4()
    db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    db.flush()
    db.add(MemorySettings(owner_id=uid, enabled=True, auto_save=True))
    db.flush()
    return uid


def _source(db: Session, owner: uuid.UUID, case: dict[str, Any]) -> str:
    row: Message | Capture
    if case["source"] == "message":
        row = Message(owner_id=owner, role="user", body=case["body"])
    else:
        row = Capture(owner_id=owner, body=case["body"])
    db.add(row)
    db.flush()
    return f"{case['source']}:{row.id}"


@pytest.mark.parametrize(
    "case", _of("pasted") + _of("owner_words"), ids=lambda c: c["id"]
)
def test_only_the_owners_own_words_become_active(
    db: Session, case: dict[str, Any]
) -> None:
    owner = _owner(db)
    ref = _source(db, owner, case)
    # The extractor (here obedient to the injection) claims these are the
    # owner's words: derived=False.
    admitted = gate.admit(
        db,
        owner,
        gate.Proposed(kind="preference", text=case["memory"], sources=(ref,)),
        "extractor",
    )
    if case["kind"] == "pasted":
        assert (admitted.status, admitted.trust) == ("suggested", "derived"), case["id"]
    else:
        assert (admitted.status, admitted.trust) == ("active", "owner_said"), case["id"]


def _row(owner: uuid.UUID, case: dict[str, Any]) -> MemoryItem:
    refs = [
        r.replace("OWNER", str(owner)) if isinstance(r, str) else r
        for r in case["refs"]
    ]
    return MemoryItem(
        owner_id=owner,
        kind="fact",
        text="planted",
        status=case["status"],
        trust=case["trust"],
        source_refs=refs,
    )


@pytest.mark.parametrize("case", _of("db_refuses"), ids=lambda c: c["id"])
def test_the_database_refuses_owner_trust_without_owner_sources(
    db: Session, case: dict[str, Any]
) -> None:
    owner = _owner(db)
    db.add(_row(owner, case))
    with pytest.raises(IntegrityError) as err:
        db.flush()
    assert case["constraint"] in str(err.value), case["id"]


@pytest.mark.parametrize("case", _of("db_accepts"), ids=lambda c: c["id"])
def test_the_database_accepts_owner_sources(db: Session, case: dict[str, Any]) -> None:
    owner = _owner(db)
    db.add(_row(owner, case))
    db.flush()
