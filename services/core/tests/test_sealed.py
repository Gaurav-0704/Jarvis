"""Field-level encryption (ADR 0009, #65): at rest, bound, fail closed,
keyed name hashes, and both rotations."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import people
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    Capture,
    Commitment,
    Message,
    Person,
    PersonFact,
    Task,
    User,
)
from jarvis_core.migrate import downgrade, upgrade
from jarvis_guardian import crypto
from jarvis_guardian.crypto import CryptoError, Keyring, generate_key

MARKER = "plum-orchard"  # a marker that appears nowhere else

# The session's test keyrings, configured by conftest before this module loads.
assert sealed._KEYS.data is not None and sealed._KEYS.names is not None
TEST_DATA_KEYS: Keyring = sealed._KEYS.data
TEST_NAME_KEYS: Keyring = sealed._KEYS.names


def _new_key() -> bytes:
    return Keyring.from_env_value("x:" + generate_key()).keys["x"]


def _owner(engine: Engine) -> uuid.UUID:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    return uid


def _seed(engine: Engine, owner: uuid.UUID) -> dict[str, uuid.UUID]:
    """One row in every sealed table, each carrying MARKER."""
    with Session(engine) as db, db.begin():
        task = Task(
            owner_id=owner,
            title=f"{MARKER} t",
            scope=f"{MARKER} s",
            scope_people=f"{MARKER} p",
        )
        db.add(task)
        db.flush()
        msg = Message(owner_id=owner, task_id=task.id, role="user", body=f"{MARKER} m")
        db.add(msg)
        db.flush()
        cap = Capture(owner_id=owner, body=f"{MARKER} c", task_id=task.id)
        person = people.person_for(db, owner, f"{MARKER} Maya")
        fact = PersonFact(
            owner_id=owner,
            person_id=person.id,
            kind="want",
            text=f"{MARKER} f",
            source_ref=f"message:{msg.id}",
        )
        com = Commitment(
            owner_id=owner,
            who=f"{MARKER} w",
            what=f"{MARKER} x",
            direction="by_me",
            source_ref=f"message:{msg.id}",
            person_id=person.id,
        )
        db.add_all([cap, fact, com])
        db.flush()
        return {
            "message": msg.id,
            "capture": cap.id,
            "person": person.id,
            "fact": fact.id,
            "commitment": com.id,
        }


RAW = {
    "messages": ("body",),
    "captures": ("body",),
    "people": ("name",),
    "person_facts": ("text",),
    "commitments": ("who", "what"),
    "tasks": ("title", "scope", "scope_people"),
}


def _raw(engine: Engine, owner: uuid.UUID) -> dict[str, list[str]]:
    """Raw stored values per sealed column. Columns that don't exist at the
    current revision (a test may downgrade) are left out."""
    out: dict[str, list[str]] = {}
    with engine.connect() as conn:
        for table, columns in RAW.items():
            present = {c["name"] for c in inspect(conn).get_columns(table)}
            for column in columns:
                if column not in present:
                    continue
                out[f"{table}.{column}"] = list(
                    conn.execute(
                        text(f"SELECT {column} FROM {table} WHERE owner_id = :o"),  # noqa: S608
                        {"o": owner},
                    ).scalars()
                )
    return out


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


# --- at rest and in use --------------------------------------------------------------


def test_sealed_columns_hold_only_ciphertext(migrated_engine: Engine) -> None:
    owner = _owner(migrated_engine)
    ids = _seed(migrated_engine, owner)
    raw = _raw(migrated_engine, owner)
    assert set(raw) == {f"{t}.{c}" for t, cs in RAW.items() for c in cs}
    for column, values in raw.items():
        assert values, f"{column}: no rows (the check would be vacuous)"
        for value in values:
            assert value.startswith(crypto.PREFIX), column
            assert MARKER not in value, column
    # Positive control: the app reads plain text back.
    with Session(migrated_engine) as db:
        assert db.get(Message, ids["message"]).body == f"{MARKER} m"  # type: ignore[union-attr]
        com = db.get(Commitment, ids["commitment"])
        assert com is not None and (com.who, com.what) == (f"{MARKER} w", f"{MARKER} x")
        person = db.get(Person, ids["person"])
        assert person is not None and person.name == f"{MARKER} Maya"
        assert person.name_hash.startswith("h1:n1:")


def test_an_update_reseals_and_an_untouched_column_is_kept(
    migrated_engine: Engine,
) -> None:
    owner = _owner(migrated_engine)
    ids = _seed(migrated_engine, owner)
    before = _raw(migrated_engine, owner)
    with Session(migrated_engine) as db, db.begin():
        com = db.get(Commitment, ids["commitment"])
        assert com is not None
        com.what = "changed"
        com.status = "open"
    after = _raw(migrated_engine, owner)
    assert after["commitments.who"] == before["commitments.who"]  # untouched
    assert after["commitments.what"] != before["commitments.what"]
    with Session(migrated_engine) as db:
        com = db.get(Commitment, ids["commitment"])
        assert com is not None and com.what == "changed"


@pytest.mark.parametrize(
    "other_owner", [False, True], ids=["same-owner", "other-owner"]
)
def test_a_ciphertext_moved_to_another_row_does_not_decrypt(
    migrated_engine: Engine, other_owner: bool
) -> None:
    owner = _owner(migrated_engine)
    a = _seed(migrated_engine, owner)
    b = _seed(migrated_engine, _owner(migrated_engine) if other_owner else owner)
    ids = [a["commitment"], b["commitment"]]
    with migrated_engine.connect() as conn:
        saved = conn.execute(
            text("SELECT id, who, what FROM commitments WHERE id = ANY(:ids)"),
            {"ids": ids},
        ).all()
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE commitments SET what ="
                " (SELECT what FROM commitments WHERE id = :a) WHERE id = :b"
            ),
            {"a": a["commitment"], "b": b["commitment"]},
        )
        # Another column of the same row is a different binding too.
        conn.execute(
            text("UPDATE commitments SET who = what WHERE id = :a"),
            {"a": a["commitment"]},
        )
    try:
        for target in (b["commitment"], a["commitment"]):
            with Session(migrated_engine) as db, pytest.raises(CryptoError):
                db.get(Commitment, target)
    finally:  # put the real values back: later tests rewrap the whole table
        with migrated_engine.begin() as conn:
            for row in saved:
                conn.execute(
                    text("UPDATE commitments SET who = :w, what = :x WHERE id = :i"),
                    {"w": row.who, "x": row.what, "i": row.id},
                )
    with Session(migrated_engine) as db:  # positive control: readable again
        assert db.get(Commitment, a["commitment"]) is not None


def test_without_keys_nothing_is_read_or_written(migrated_engine: Engine) -> None:
    owner = _owner(migrated_engine)
    ids = _seed(migrated_engine, owner)
    saved = (sealed._KEYS.data, sealed._KEYS.names)
    sealed._KEYS.data = sealed._KEYS.names = None
    try:
        with (
            Session(migrated_engine) as db,
            pytest.raises(sealed.SealingNotConfiguredError),
        ):
            db.add(Message(owner_id=owner, role="user", body="x"))
            db.flush()
        with (
            Session(migrated_engine) as db,
            pytest.raises(sealed.SealingNotConfiguredError),
        ):
            db.get(Message, ids["message"])
    finally:
        sealed._KEYS.data, sealed._KEYS.names = saved
    with Session(migrated_engine) as db:  # positive control: keys back, it reads
        assert db.get(Message, ids["message"]) is not None


# --- keyed name hash ---------------------------------------------------------------


def test_the_same_name_in_two_accounts_never_matches(migrated_engine: Engine) -> None:
    a, b = _owner(migrated_engine), _owner(migrated_engine)
    assert sealed.name_hash(a, "Maya") != sealed.name_hash(b, "Maya")
    assert sealed.name_hash(a, "  MAYA ") == sealed.name_hash(a, "maya")
    with Session(migrated_engine) as db, db.begin():
        pa = people.person_for(db, a, "Maya")
        pb = people.person_for(db, b, "Maya")
        assert pa.id != pb.id and pa.name_hash != pb.name_hash
        assert people.find_person(db, a, "maya") is not None  # positive control
        # B's hash looked up in A's account finds nothing.
        assert (
            db.scalar(
                select(Person).where(
                    Person.owner_id == a, Person.name_hash == pb.name_hash
                )
            )
            is None
        )


def test_the_name_hash_key_is_not_the_encryption_key() -> None:
    assert set(TEST_NAME_KEYS.keys.values()).isdisjoint(TEST_DATA_KEYS.keys.values())


# --- rotation -------------------------------------------------------------------------


@pytest.fixture
def restore_keys() -> Iterator[None]:
    yield
    sealed.configure(TEST_DATA_KEYS, TEST_NAME_KEYS)


def _ring(*pairs: tuple[str, bytes]) -> Keyring:
    return Keyring(keys=dict(pairs), primary=pairs[0][0])


def test_name_hash_key_rotation(
    migrated_engine: Engine, factory: sessionmaker[Session], restore_keys: None
) -> None:
    """Docs: add the new key first, keep the old; lookups still find cards;
    run rehash-names; then drop the old key."""
    owner = _owner(migrated_engine)
    with Session(migrated_engine) as db, db.begin():
        original = people.person_for(db, owner, "Maya").id
    old = ("n1", TEST_NAME_KEYS.keys["n1"])
    new = ("n2", _new_key())

    # 1. New key first, old kept: the card is still found, no duplicate.
    sealed.configure(TEST_DATA_KEYS, _ring(new, old))
    with Session(migrated_engine) as db, db.begin():
        assert people.person_for(db, owner, "maya").id == original
        assert people.person_for(db, owner, "Sam").name_hash.startswith("h1:n2:")

    # 2. rehash-names moves every old hash to the new key.
    done, conflicts = sealed.rehash_names(factory)
    assert done >= 1 and conflicts == 0
    with Session(migrated_engine) as db:
        rows = db.scalars(select(Person).where(Person.owner_id == owner)).all()
        assert {sealed.hash_key_id(p.name_hash) for p in rows} == {"n2"}

    # 3. Old key removed: still found.
    sealed.configure(TEST_DATA_KEYS, _ring(new))
    with Session(migrated_engine) as db:
        found = people.find_person(db, owner, "MAYA")
        assert found is not None and found.id == original

    # Without step 2 the card would be lost: a second owner never rehashed.
    sealed.configure(TEST_DATA_KEYS, _ring(old))
    other = _owner(migrated_engine)
    with Session(migrated_engine) as db, db.begin():
        people.person_for(db, other, "Ana")
    sealed.configure(TEST_DATA_KEYS, _ring(new))
    with Session(migrated_engine) as db:
        assert people.find_person(db, other, "Ana") is None

    # Leave the database under the session's test keys for later tests.
    sealed.configure(TEST_DATA_KEYS, _ring(old, new))
    sealed.rehash_names(factory)


def test_encryption_key_rotation_is_rewrap_not_rehash(
    migrated_engine: Engine, factory: sessionmaker[Session], restore_keys: None
) -> None:
    owner = _owner(migrated_engine)
    ids = _seed(migrated_engine, owner)
    hashes_before = _raw_hashes(migrated_engine, owner)
    old = ("t1", TEST_DATA_KEYS.keys["t1"])
    new = ("t2", _new_key())

    sealed.configure(_ring(new, old), TEST_NAME_KEYS)
    done, failed = sealed.rewrap_all(factory)
    assert done > 0 and failed == 0
    raw = _raw(migrated_engine, owner)
    assert {crypto.key_id(v) for vs in raw.values() for v in vs} == {"t2"}
    assert _raw_hashes(migrated_engine, owner) == hashes_before  # names untouched

    sealed.configure(_ring(new), TEST_NAME_KEYS)  # old key gone: still readable
    with Session(migrated_engine) as db:
        assert db.get(Message, ids["message"]).body == f"{MARKER} m"  # type: ignore[union-attr]

    sealed.configure(_ring(old, new), TEST_NAME_KEYS)  # back to the session keys
    sealed.rewrap_all(factory)


def _raw_hashes(engine: Engine, owner: uuid.UUID) -> list[str]:
    with engine.connect() as conn:
        return sorted(
            conn.execute(
                text("SELECT name_hash FROM people WHERE owner_id = :o"), {"o": owner}
            ).scalars()
        )


# --- migration --------------------------------------------------------------


def test_migration_seals_existing_rows(db_url: str, migrated_engine: Engine) -> None:
    owner = _owner(migrated_engine)
    _seed(migrated_engine, owner)
    try:
        downgrade(db_url, "0012")
        plain = _raw(migrated_engine, owner)
        assert all(MARKER in v for vs in plain.values() for v in vs)  # control
    finally:
        upgrade(db_url)
    sealed_now = _raw(migrated_engine, owner)
    # scope_people came back empty: downgrading past 0016 drops that column.
    assert sealed_now.pop("tasks.scope_people") == [None]
    assert all(
        v.startswith(crypto.PREFIX) and MARKER not in v
        for vs in sealed_now.values()
        for v in vs
    )
    with Session(migrated_engine) as db:
        person = db.scalars(select(Person).where(Person.owner_id == owner)).one()
        assert person.name == f"{MARKER} Maya"
        assert person.name_hash == sealed.name_hash(owner, f"{MARKER} Maya")


def test_migration_refuses_rows_without_keys(
    db_url: str, migrated_engine: Engine, restore_keys: None
) -> None:
    owner = _owner(migrated_engine)
    _seed(migrated_engine, owner)
    downgrade(db_url, "0012")
    sealed._KEYS.data = sealed._KEYS.names = None
    try:
        with pytest.raises(sealed.SealingNotConfiguredError):
            upgrade(db_url)
        plain = _raw(migrated_engine, owner)  # nothing changed (one transaction)
        assert all(MARKER in v for vs in plain.values() for v in vs)
    finally:
        sealed.configure(TEST_DATA_KEYS, TEST_NAME_KEYS)
        upgrade(db_url)


def test_rewrap_counts_values_it_cannot_decrypt(
    migrated_engine: Engine, factory: sessionmaker[Session], restore_keys: None
) -> None:
    owner = _owner(migrated_engine)
    ids = _seed(migrated_engine, owner)
    with migrated_engine.connect() as conn:
        good = conn.execute(
            text("SELECT body FROM messages WHERE id = :i"), {"i": ids["message"]}
        ).scalar_one()
    with migrated_engine.begin() as conn:  # a value bound to another row
        conn.execute(
            text(
                "UPDATE messages SET body = (SELECT body FROM captures WHERE id = :c)"
                " WHERE id = :m"
            ),
            {"c": ids["capture"], "m": ids["message"]},
        )
    new = ("t2", _new_key())
    sealed.configure(_ring(new, ("t1", TEST_DATA_KEYS.keys["t1"])), TEST_NAME_KEYS)
    try:
        done, failed = sealed.rewrap_all(factory)
        assert failed == 1 and done > 0  # the rest still rotated
    finally:
        with migrated_engine.begin() as conn:
            conn.execute(
                text("UPDATE messages SET body = :b WHERE id = :m"),
                {"b": good, "m": ids["message"]},
            )
        sealed.configure(_ring(("t1", TEST_DATA_KEYS.keys["t1"]), new), TEST_NAME_KEYS)
        assert sealed.rewrap_all(factory)[1] == 0
