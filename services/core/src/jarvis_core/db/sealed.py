"""Field-level encryption for personal text (ADR 0009, issue #65).

Encrypted ("sealed") columns hold ``v1:`` envelope tokens
(:mod:`jarvis_guardian.crypto`) bound to table, column, owner and row.
SQLAlchemy mapper events seal values on insert and update and open them
on load and refresh, so service code works with plain strings. Core-level
SQL on these columns bypasses the events and is not allowed (a repo test
enforces it).

Names also get a keyed hash (:func:`name_hash`) for the one-card-per-
person lookup: HMAC-SHA256 over the owner id and the normalised name, with
its own keyring, so the same name in two accounts never matches.

Fails closed: without :func:`configure`, any sealed read or write raises.

CLI (rotation, see docs/security/encryption.md)::

    python -m jarvis_core.db.sealed rewrap        # after adding an encryption key
    python -m jarvis_core.db.sealed rehash-names  # after adding a name-hash key
"""

from __future__ import annotations

import hashlib
import hmac
import sys
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, event, select
from sqlalchemy.orm import Session, attributes, sessionmaker

from jarvis_guardian import crypto
from jarvis_guardian.crypto import Keyring

HASH_PREFIX = "h1"
_HASH_DOMAIN = b"jarvis/name-hash/v1\x00"
_AAD_PREFIX = "jarvis/sealed/v1"


class SealingNotConfiguredError(RuntimeError):
    """Sealed data was read or written before keys were configured."""


@dataclass
class _Keys:
    data: Keyring | None = None
    names: Keyring | None = None


_KEYS = _Keys()


def configure(data: Keyring, names: Keyring) -> None:
    """Set the keyrings for this process (at startup)."""
    _KEYS.data = data
    _KEYS.names = names


def configured() -> bool:
    """Whether both keyrings are set."""
    return _KEYS.data is not None and _KEYS.names is not None


def _data() -> Keyring:
    if _KEYS.data is None:
        msg = "JARVIS_ENCRYPTION_KEYS is not configured; refusing sealed data"
        raise SealingNotConfiguredError(msg)
    return _KEYS.data


def _names() -> Keyring:
    if _KEYS.names is None:
        msg = "JARVIS_NAME_HASH_KEYS is not configured; refusing name hashes"
        raise SealingNotConfiguredError(msg)
    return _KEYS.names


# --- values -----------------------------------------------------------------------


def aad(table: str, column: str, owner_id: uuid.UUID, row_id: uuid.UUID) -> bytes:
    """Associated data binding a ciphertext to its exact place."""
    return f"{_AAD_PREFIX}:{table}:{column}:{owner_id}:{row_id}".encode()


def seal(
    value: str, *, table: str, column: str, owner_id: uuid.UUID, row_id: uuid.UUID
) -> str:
    """Encrypt ``value`` for one column of one row."""
    return crypto.encrypt(value.encode(), _data(), aad(table, column, owner_id, row_id))


def unseal(
    token: str, *, table: str, column: str, owner_id: uuid.UUID, row_id: uuid.UUID
) -> str:
    """Decrypt a value sealed by :func:`seal`. Raises ``CryptoError``."""
    return crypto.decrypt(token, _data(), aad(table, column, owner_id, row_id)).decode()


# --- name hashes ---------------------------------------------------------------------


def normalise_name(name: str) -> str:
    """Single-spaced and case-folded: the form a name is matched in."""
    return " ".join(name.split()).casefold()


def _hash_with(kid: str, key: bytes, owner_id: uuid.UUID, name: str) -> str:
    message = _HASH_DOMAIN + owner_id.bytes + b"\x00" + normalise_name(name).encode()
    digest = hmac.new(key, message, hashlib.sha256).hexdigest()
    return f"{HASH_PREFIX}:{kid}:{digest}"


def name_hash(owner_id: uuid.UUID, name: str) -> str:
    """The name's hash under the primary name-hash key."""
    ring = _names()
    return _hash_with(ring.primary, ring.keys[ring.primary], owner_id, name)


def name_hashes(owner_id: uuid.UUID, name: str) -> list[str]:
    """The name's hash under every name-hash key, primary first: lookups
    try them all, so cards are still found while a key is being rotated."""
    ring = _names()
    order = [ring.primary, *sorted(k for k in ring.keys if k != ring.primary)]
    return [_hash_with(k, ring.keys[k], owner_id, name) for k in order]


def primary_hash_key_id() -> str:
    """The id of the name-hash key new name and term hashes use."""
    return _names().primary


def hash_key_id(value: str) -> str:
    """The key id inside a stored name hash."""
    prefix, kid, _ = value.split(":", 2)
    if prefix != HASH_PREFIX:
        msg = "not a name hash"
        raise ValueError(msg)
    return kid


# --- term hashes (the memory keyword index, ADR 0046) --------------------------

TERM_PREFIX = "t1"
_TERM_KEY_DOMAIN = b"jarvis/term-key/v1"
_TERM_DOMAIN = b"jarvis/term-hash/v1\x00"


def _term_key(key: bytes) -> bytes:
    """A key for word hashes, derived from a name-hash key. A different
    domain, so a word hash never equals a name hash, and no new secret to
    manage: rotating the name-hash key rotates these too."""
    return hmac.new(key, _TERM_KEY_DOMAIN, hashlib.sha256).digest()


def _term_with(kid: str, key: bytes, owner_id: uuid.UUID, term: str) -> str:
    message = _TERM_DOMAIN + owner_id.bytes + b"\x00" + term.encode()
    digest = hmac.new(_term_key(key), message, hashlib.sha256).hexdigest()
    return f"{TERM_PREFIX}:{kid}:{digest}"


def term_hash(owner_id: uuid.UUID, term: str) -> str:
    """One already-normalised word's hash under the primary key."""
    ring = _names()
    return _term_with(ring.primary, ring.keys[ring.primary], owner_id, term)


def term_hashes(owner_id: uuid.UUID, term: str) -> list[str]:
    """The word's hash under every key, primary first (search during a
    key rotation)."""
    ring = _names()
    order = [ring.primary, *sorted(k for k in ring.keys if k != ring.primary)]
    return [_term_with(k, ring.keys[k], owner_id, term) for k in order]


def term_key_id(value: str) -> str:
    """The key id inside a stored term hash."""
    prefix, kid, _ = value.split(":", 2)
    if prefix != TERM_PREFIX:
        msg = "not a term hash"
        raise ValueError(msg)
    return kid


# --- ORM wiring ---------------------------------------------------------------

# Model class -> sealed column names. Filled by :func:`register`.
SEALED: dict[type[Any], tuple[str, ...]] = {}
_PLAIN = "_sealed_plain"


def _ctx(target: Any, column: str) -> dict[str, Any]:
    return {
        "table": target.__tablename__,
        "column": column,
        "owner_id": target.owner_id,
        "row_id": target.id,
    }


def _before_write(mapper: Any, connection: Any, target: Any) -> None:
    if target.id is None:
        target.id = uuid.uuid4()  # the row id is part of the binding
    plain: dict[str, str] = {}
    for column in SEALED[type(target)]:
        history = attributes.get_history(target, column)
        if not history.has_changes():
            continue  # unchanged: the stored ciphertext stays
        value = getattr(target, column)
        if value is None:
            continue
        plain[column] = value
        target.__dict__[column] = seal(value, **_ctx(target, column))
    target.__dict__[_PLAIN] = plain


def _after_write(mapper: Any, connection: Any, target: Any) -> None:
    # Put the plain values back without marking them changed.
    for column, value in target.__dict__.pop(_PLAIN, {}).items():
        attributes.set_committed_value(target, column, value)


def _open(target: Any, columns: Iterable[str]) -> None:
    for column in columns:
        token = target.__dict__.get(column)
        if isinstance(token, str):
            attributes.set_committed_value(
                target, column, unseal(token, **_ctx(target, column))
            )


def _on_load(target: Any, context: Any) -> None:
    _open(target, SEALED[type(target)])


def _on_refresh(target: Any, context: Any, attrs: Iterable[str] | None) -> None:
    columns = SEALED[type(target)]
    _open(target, columns if attrs is None else [c for c in columns if c in attrs])


def register(model: type[Any], *columns: str) -> None:
    """Seal ``columns`` of ``model`` (once, at import)."""
    if model in SEALED:
        return
    SEALED[model] = columns
    event.listen(model, "before_insert", _before_write)
    event.listen(model, "before_update", _before_write)
    event.listen(model, "after_insert", _after_write)
    event.listen(model, "after_update", _after_write)
    event.listen(model, "load", _on_load)
    event.listen(model, "refresh", _on_refresh)


def open_column(
    db: Session,
    model: type[Any],
    column: str,
    *where: ColumnElement[bool],
    extra: Iterable[str] = (),
    batch: int = 1000,
    on_error: Callable[[Any], None] | None = None,
) -> Iterator[tuple[Any, ...]]:
    """Stream one sealed column of many rows, opened, without building ORM
    objects: ``(id, *extra columns, plain value)`` per row, fetched in
    batches. For bulk readers (the memory vector cache) where 50,000 ORM
    objects would cost seconds and hundreds of MB. Same envelope check as
    the mapper events; a bad token raises ``CryptoError``, or, with
    ``on_error``, is passed by row id to it and skipped."""
    if column not in SEALED.get(model, ()):
        raise ValueError(f"{model.__name__}.{column} is not sealed")
    table = model.__table__
    names = list(extra)
    cols = [table.c.id, table.c.owner_id, *(table.c[n] for n in names), table.c[column]]
    result = db.execute(select(*cols).where(*where).execution_options(yield_per=batch))
    for row in result:
        try:
            plain = unseal(
                row[-1],
                table=table.name,
                column=column,
                owner_id=row[1],
                row_id=row[0],
            )
        except crypto.CryptoError:
            if on_error is None:
                raise
            on_error(row[0])
            continue
        yield (row[0], *row[2:-1], plain)


# --- rotation jobs ------------------------------------------------------------


def rewrap_all(factory: sessionmaker[Session]) -> tuple[int, int]:
    """Re-encrypt every sealed value not under the primary encryption key.
    Returns (rewritten, failed). A value that won't decrypt is counted and
    left as is, so one bad row doesn't stop the rotation of the rest; keep
    the old key until ``failed`` is 0 (docs/security/encryption.md)."""
    ring = _data()
    changed = failed = 0
    for model, columns in SEALED.items():
        table = model.__table__
        with factory() as db, db.begin():
            rows = db.execute(
                select(table.c.id, table.c.owner_id, *(table.c[c] for c in columns))
            ).all()
            for row in rows:
                values: dict[str, str] = {}
                for column in columns:
                    token = getattr(row, column)
                    if token is None or crypto.key_id(token) == ring.primary:
                        continue
                    try:
                        values[column] = crypto.rewrap(
                            token,
                            ring,
                            aad(model.__tablename__, column, row.owner_id, row.id),
                        )
                    except crypto.CryptoError:
                        failed += 1
                if values:
                    db.execute(
                        table.update().where(table.c.id == row.id).values(**values)
                    )
                    changed += len(values)
    return changed, failed


def rehash_names(factory: sessionmaker[Session]) -> tuple[int, int]:
    """Recompute every name hash not under the primary name-hash key, from
    the decrypted name. Returns (rehashed, conflicts); a conflict (another
    card already has the new hash) is left as is and reported."""
    from jarvis_core.db.models import Person

    primary = _names().primary
    rehashed = conflicts = 0
    with factory() as db:
        ids = list(db.scalars(select(Person.id)))
    for person_id in ids:
        with factory() as db, db.begin():
            person = db.get(Person, person_id, with_for_update=True)
            if person is None or hash_key_id(person.name_hash) == primary:
                continue
            new = name_hash(person.owner_id, person.name)
            clash = db.scalar(
                select(Person.id).where(
                    Person.owner_id == person.owner_id, Person.name_hash == new
                )
            )
            if clash is not None:
                conflicts += 1
                continue
            person.name_hash = new
            rehashed += 1
    return rehashed, conflicts


def main(argv: list[str]) -> None:
    """Rotation CLI. Reads keys and the database URL from the environment."""
    from jarvis_core.db.engine import (
        make_engine,
        make_session_factory,
    )
    from jarvis_core.settings import get_settings

    if argv not in (["rewrap"], ["rehash-names"]):
        sys.exit("usage: python -m jarvis_core.db.sealed rewrap|rehash-names")
    settings = get_settings()
    configure(settings.keyring(), settings.name_hash_keyring())
    engine = make_engine(settings.sqlalchemy_url())
    factory = make_session_factory(engine)
    try:
        if argv == ["rewrap"]:
            done, bad = rewrap_all(factory)
            print(f"rewrapped {done} values, {bad} failed to decrypt")
            if bad:
                sys.exit(1)
        else:
            done, clashes = rehash_names(factory)
            print(f"rehashed {done} names, {clashes} conflicts")
            # Memory keyword and entity hashes use the same keyring (ADR 0046).
            from jarvis_core.memory import store

            items, entities = store.rehash(factory)
            print(f"reindexed {items} memories, rehashed {entities} memory entities")
    finally:
        engine.dispose()


if __name__ == "__main__":
    import jarvis_core.db.models  # noqa: F401  (registers the sealed models)

    main(sys.argv[1:])
