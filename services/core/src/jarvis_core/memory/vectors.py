"""Memory vectors (Phase 13 slice 13.1b, ADR 0046, D2 option (a)).

Vectors are sealed at rest like memory text (``memory_vectors.vector``):
nothing readable, and nothing that inverts back to the text, sits in the
database. To search, each process keeps one owner's vectors decrypted in
memory (a ``numpy`` matrix, brute-force cosine), and checks the owner's
``memory_settings`` generation and token before every query: every memory
or vector write bumps both (:func:`bump`), so after a forget or supersede
no process answers from a stale matrix. The token is random, so a rolled
back change can't make a later one look the same (no ABA), and a session
with its own uncommitted memory writes never fills the shared cache. The
cache holds a few owners, within a byte cap per owner and per process, and
loads each owner once however many queries wait for it.

The embedding model sits behind :class:`Embedder`. CI and tests use
:class:`HashEmbedder` (deterministic, no model); the real model runs in its
own sidecar (``services/embedder``, reached through
:mod:`jarvis_core.memory.embedder_client`). Memories not yet embedded, or any failure
to embed the question, fall back to keyword search over the blind index, so
recall never stops because the model is down.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import ColumnElement, event, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, SessionTransaction

from jarvis_core.db import sealed
from jarvis_core.db.models import MemoryItem, MemorySettings, MemoryVector
from jarvis_core.memory import terms

Matrix = NDArray[np.float32]
LIVE = ("active", "suggested")
MAX_OWNERS = 4  # decrypted matrices kept per process
EMBED_BATCH = 32
# The pending-vector job's whole run, so it never holds up the job tick
# (reminders, escalation and the heartbeat run on the same thread).
DUE_SECONDS = 20.0
MB = 2**20
# Byte caps (Settings: memory_vector_owner_mb, memory_vector_process_mb).
# 160 MB holds 50,000 vectors at 768 dims; two such owners per process.
OWNER_BYTES = 160 * MB
PROCESS_BYTES = 320 * MB
_DIRTY = "jarvis_memory_dirty_owners"  # Session.info: owners written, uncommitted
_DROP = "jarvis_memory_drop_owners"  # Session.info: drop from the cache at the end

logger = logging.getLogger(__name__)


class EmbedderError(RuntimeError):
    """The embedder could not produce vectors (down, refused, malformed), or
    they could not be stored (a concurrent writer got there first)."""


class EmbedderUnavailableError(EmbedderError):
    """The embedder can't be reached right now (down, busy, timed out): try
    later, every memory alike."""


class CacheLimitError(RuntimeError):
    """One owner's vectors don't fit the per-owner byte cap: search falls
    back to keywords for that owner."""


class Embedder(Protocol):
    """Turns texts into unit-length float32 vectors of ``dims`` values.
    ``model`` names the model and its weights (it is stored per vector)."""

    @property
    def model(self) -> str: ...

    @property
    def dims(self) -> int: ...

    def embed(self, texts: Sequence[str], *, query: bool = False) -> Matrix: ...


class HashEmbedder:
    """Deterministic stand-in for CI: each word (the keyword index's rule)
    adds +-1 to a dimension chosen by its hash, then the vector is
    normalised. Texts sharing words are close; no model, no network."""

    def __init__(self, dims: int = 384) -> None:
        self.dims = dims
        self.model = f"hash-v1/{dims}"

    def embed(self, texts: Sequence[str], *, query: bool = False) -> Matrix:
        """One unit vector per text (a zero vector for a text with no words)."""
        out = np.zeros((len(texts), self.dims), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in terms.words(text):
                digest = hashlib.sha256(word.encode()).digest()
                slot = int.from_bytes(digest[:4], "little") % self.dims
                out[row, slot] += 1.0 if digest[4] & 1 else -1.0
        return normalise(out)


def normalise(matrix: Matrix) -> Matrix:
    """Rows scaled to unit length (zero rows stay zero)."""
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32)


def encode(vector: Matrix) -> str:
    """A 1-d float32 vector as base64 of its little-endian bytes."""
    return base64.b64encode(np.asarray(vector, dtype="<f4").tobytes()).decode()


def decode(value: str, dims: int) -> Matrix:
    """The inverse of :func:`encode`; raises ``ValueError`` on a bad size."""
    raw = base64.b64decode(value, validate=True)
    if len(raw) != 4 * dims:
        raise ValueError("vector_size")
    return np.frombuffer(raw, dtype="<f4").astype(np.float32)


State = tuple[int, uuid.UUID | None]


def bump(db: Session, owner_id: uuid.UUID) -> int:
    """Count one change to this owner's memories: the generation goes up
    and the token is replaced by a random one. Returns the new generation.
    Creates the settings row (memory still off) if missing. Marks the
    session as holding uncommitted writes for this owner until it commits
    or rolls back, so its reads never fill the shared cache."""
    stmt = (
        pg_insert(MemorySettings)
        .values(owner_id=owner_id, generation=1, vector_token=func.gen_random_uuid())
        .on_conflict_do_update(
            index_elements=[MemorySettings.owner_id],
            set_={
                "generation": MemorySettings.generation + 1,
                "vector_token": func.gen_random_uuid(),
            },
        )
        .returning(MemorySettings.generation)
    )
    db.info.setdefault(_DIRTY, set()).add(owner_id)
    return int(db.execute(stmt).scalar_one())


def state(db: Session, owner_id: uuid.UUID) -> State:
    """The owner's current (generation, token); (0, None) before any change
    or once the account is gone."""
    row = db.execute(
        select(MemorySettings.generation, MemorySettings.vector_token).where(
            MemorySettings.owner_id == owner_id
        )
    ).first()
    return (0, None) if row is None else (int(row[0]), row[1])


def generation(db: Session, owner_id: uuid.UUID) -> int:
    """The owner's current generation (0 before any change)."""
    return state(db, owner_id)[0]


def lock_owner(db: Session, owner_id: uuid.UUID) -> None:
    """Take the owner's memory lock: their ``memory_settings`` row, FOR
    UPDATE, created (memory still off) if missing. Every memory writer
    (add, supersede, accept, forget, forget-all, embedding) takes it FIRST,
    before any memory row, so writers on one owner queue in one order and
    can't deadlock over a version chain. Held until the transaction ends."""
    db.execute(
        pg_insert(MemorySettings)
        .values(owner_id=owner_id)
        .on_conflict_do_nothing(index_elements=[MemorySettings.owner_id])
    )
    db.execute(
        select(MemorySettings.owner_id)
        .where(MemorySettings.owner_id == owner_id)
        .with_for_update()
    )


def drop_after(db: Session, owner_id: uuid.UUID) -> None:
    """Drop the owner's matrices in this process once the session's
    transaction has ended (forget-all): never before the commit, so no
    reader refills the cache from rows about to go. After a rollback the
    drop is harmless (the next query reloads)."""
    db.info.setdefault(_DROP, set()).add(owner_id)


def _ended(session: Session, transaction: SessionTransaction) -> None:
    # Savepoints (begin_nested) end inside the transaction: only the
    # outermost one clears the marks and runs the drops.
    if transaction.parent is not None:
        return
    session.info.pop(_DIRTY, None)
    for owner_id in session.info.pop(_DROP, ()):
        CACHE.drop(owner_id)


event.listen(Session, "after_transaction_end", _ended)


def _dirty(db: Session, owner_id: uuid.UUID) -> bool:
    return owner_id in db.info.get(_DIRTY, ())


# --- the pending queue ------------------------------------------------------------


def pending(
    db: Session,
    owner_id: uuid.UUID,
    model: str,
    limit: int = EMBED_BATCH,
) -> list[MemoryItem]:
    """Live memories with no vector under ``model`` yet, oldest first."""
    has = (
        select(MemoryVector.id)
        .where(MemoryVector.item_id == MemoryItem.id, MemoryVector.model == model)
        .exists()
    )
    query = (
        select(MemoryItem)
        .where(
            MemoryItem.owner_id == owner_id,
            MemoryItem.status.in_(LIVE),
            ~has,
        )
        .order_by(MemoryItem.recorded_at, MemoryItem.id)
        .limit(limit)
    )
    return list(db.scalars(query))


def embed_pending(
    db: Session,
    owner_id: uuid.UUID,
    embedder: Embedder,
    limit: int = EMBED_BATCH,
    *,
    deadline: float | None = None,
) -> int:
    """Embed up to ``limit`` pending memories (text and reason) and store
    their sealed vectors. Returns how many were stored.

    The embedder is called **before** any lock is taken, so a slow or hung
    sidecar never holds up the owner's other memory writes. Then the
    owner's lock (:func:`lock_owner`, like every memory writer) is taken and
    only memories still live and still without a vector are stored: one
    forgotten, superseded or embedded by another worker meanwhile is
    skipped. A memory the embedder can't handle is skipped on its own (by
    id in the log), so one bad memory doesn't hold up the rest.

    Raises :class:`EmbedderUnavailableError` when the embedder can't be reached,
    and :class:`EmbedderError` when it produced no usable vector at all;
    nothing is written then and the caller's session stays usable.
    ``deadline`` (a :func:`time.monotonic` value) stops one-by-one retries."""
    items = pending(db, owner_id, embedder.model, limit)
    if not items:
        return 0
    texts = {item.id: f"{item.text} {item.why or ''}".strip() for item in items}
    found = _embed_each(embedder, texts, deadline)
    model, dims = embedder.model, embedder.dims  # the model that answered
    lock_owner(db, owner_id)
    has = (
        select(MemoryVector.id)
        .where(MemoryVector.item_id == MemoryItem.id, MemoryVector.model == model)
        .exists()
    )
    still = set(
        db.scalars(
            select(MemoryItem.id).where(
                MemoryItem.owner_id == owner_id,
                MemoryItem.id.in_(list(found)),
                MemoryItem.status.in_(LIVE),
                ~has,
            )
        )
    )
    rows = [
        MemoryVector(
            owner_id=owner_id,
            item_id=item_id,
            model=model,
            dims=dims,
            vector=encode(vector),
        )
        for item_id, vector in found.items()
        if item_id in still
    ]
    if not rows:
        return 0
    try:
        with db.begin_nested():
            db.add_all(rows)
            db.flush()
    except IntegrityError:
        # Only a writer that skipped the owner's lock could get here first.
        logger.warning("memory vectors already stored, skipped")
        return 0
    bump(db, owner_id)
    return len(rows)


def _embed_each(
    embedder: Embedder, texts: dict[uuid.UUID, str], deadline: float | None
) -> dict[uuid.UUID, Matrix]:
    """Unit vectors by memory id. One call for the batch; if it fails for a
    reason other than the embedder being unreachable, each memory alone, so
    a bad one is skipped rather than blocking the rest."""
    ids = list(texts)
    try:
        return dict(zip(ids, _embed(embedder, [texts[i] for i in ids]), strict=True))
    except EmbedderUnavailableError:
        raise
    except EmbedderError as exc:
        if len(ids) == 1:
            _skipped(ids[0])
            raise
        last = exc
    found: dict[uuid.UUID, Matrix] = {}
    for item_id in ids:
        if deadline is not None and time.monotonic() > deadline:
            break
        try:
            found[item_id] = _embed(embedder, [texts[item_id]])[0]
        except EmbedderUnavailableError:
            raise
        except EmbedderError as exc:
            _skipped(item_id)
            last = exc
    if not found:
        raise last
    return found


def _embed(embedder: Embedder, texts: list[str]) -> Matrix:
    """The embedder's answer, checked: one finite vector per text."""
    try:
        out = embedder.embed(texts)
    except EmbedderError:
        raise
    except OSError as exc:  # connection refused, reset, timed out
        raise EmbedderUnavailableError("embed_unreachable") from exc
    except Exception as exc:  # a broken embedder must not break the job
        raise EmbedderError("embed_failed") from exc
    if out.shape != (len(texts), embedder.dims) or not np.isfinite(out).all():
        raise EmbedderError("embed_shape")
    return normalise(out)


def _skipped(item_id: uuid.UUID) -> None:
    logger.warning("memory not embedded, skipped: %s", item_id)


def owners_pending(db: Session, model: str, limit: int = 20) -> list[uuid.UUID]:
    """Owners with memory on and live memories not yet embedded under
    ``model`` (at most ``limit``)."""
    has = (
        select(MemoryVector.id)
        .where(MemoryVector.item_id == MemoryItem.id, MemoryVector.model == model)
        .exists()
    )
    query = (
        select(MemoryItem.owner_id)
        .join(MemorySettings, MemorySettings.owner_id == MemoryItem.owner_id)
        .where(MemorySettings.enabled.is_(True), MemoryItem.status.in_(LIVE), ~has)
        .group_by(MemoryItem.owner_id)
        .order_by(func.min(MemoryItem.recorded_at))
        .limit(limit)
    )
    return list(db.scalars(query))


def embed_due(
    factory: Callable[[], Session],
    embedder: Embedder,
    *,
    batches: int = 4,
    seconds: float = DUE_SECONDS,
) -> int:
    """The pending-vector job: up to ``batches`` batches, one owner's oldest
    pending memories per batch, each in its own transaction, within
    ``seconds`` overall. Returns how many memories were embedded.

    It asks the embedder which model it runs first, so a model switch
    starts a re-embed. An embedder that can't be reached stops the run
    quietly (memories wait; search uses keywords). Any other failure skips
    that owner, so one owner's bad memory never holds up the others."""
    deadline = time.monotonic() + seconds
    done = 0
    budget = batches
    try:
        refresh = getattr(embedder, "refresh", None)
        if callable(refresh):
            refresh()
        with factory() as db:
            owners = owners_pending(db, embedder.model)
        for owner_id in owners:
            while budget > 0 and time.monotonic() < deadline:
                budget -= 1
                try:
                    with factory() as db, db.begin():
                        n = embed_pending(db, owner_id, embedder, deadline=deadline)
                except EmbedderUnavailableError:
                    raise
                except EmbedderError as exc:
                    logger.warning(
                        "memory embedding skipped an owner", extra={"error": str(exc)}
                    )
                    break
                done += n
                if n < EMBED_BATCH:
                    break  # this owner is done
    except EmbedderUnavailableError as exc:
        logger.warning("memory embedding paused", extra={"error": str(exc)})
    return done


# --- the per-process cache ----------------------------------------------------------


@dataclass(frozen=True)
class _Loaded:
    state: State | None  # None: newer rows were seen, reload on the next query
    ids: list[uuid.UUID]
    statuses: NDArray[np.str_]
    matrix: Matrix
    nbytes: int


def _bad_row(vector_id: object) -> None:
    logger.warning("memory vector unreadable, skipped: %s", vector_id)


class VectorCache:
    """Decrypted vector matrices for a few owners, per process.

    - Every query first reads the owner's (generation, token); on any
      difference the matrix is reloaded before answering.
    - A session with uncommitted memory writes for the owner loads for
      itself and never fills the shared cache.
    - One load per (owner, model) at a time: queries arriving meanwhile wait
      for it and use its result (single flight).
    - Byte caps: an owner whose matrix would pass ``owner_bytes`` is refused
      (:class:`CacheLimitError`, search uses keywords); past
      ``process_bytes`` the least recently used owners are dropped.
    - The stale matrix is dropped before a reload, so a reload never holds
      two copies.
    - A vector that doesn't open or decode is skipped and logged by id.
    """

    def __init__(
        self,
        max_owners: int = MAX_OWNERS,
        owner_bytes: int = OWNER_BYTES,
        process_bytes: int = PROCESS_BYTES,
    ) -> None:
        self._max = max_owners
        self._lock = threading.Lock()
        self._owners: OrderedDict[tuple[uuid.UUID, str], _Loaded] = OrderedDict()
        # One lock per (owner, model) ever loaded here: never removed, so a
        # waiting query and a new one can't end up on different locks.
        self._flights: dict[tuple[uuid.UUID, str], threading.Lock] = {}
        self._reserved = 0  # bytes of loads in progress (private ones too)
        self.loads = 0
        self.configure(owner_bytes, process_bytes)

    def configure(self, owner_bytes: int, process_bytes: int) -> None:
        """Set the byte caps (the owner cap can't pass the process cap)."""
        if not 0 < owner_bytes <= process_bytes:
            raise ValueError("need 0 < owner_bytes <= process_bytes")
        self.owner_bytes = owner_bytes
        self.process_bytes = process_bytes

    @property
    def nbytes(self) -> int:
        """Bytes of decrypted matrices held now."""
        with self._lock:
            return sum(e.nbytes for e in self._owners.values())

    def _load(self, db: Session, owner_id: uuid.UUID, model: str, st: State) -> _Loaded:
        mine = (MemoryVector.owner_id == owner_id, MemoryVector.model == model)
        count, dims = db.execute(
            select(func.count(), func.max(MemoryVector.dims)).where(*mine)
        ).one()
        count = int(count or 0)
        self.loads += 1
        if not count:
            empty = np.empty((0, 1), dtype=np.float32)
            return _Loaded(st, [], np.array([], dtype=np.str_), empty, 0)
        need = count * int(dims) * 4
        self._reserve(need)  # before allocating; released by the caller
        try:
            return self._fill(db, owner_id, mine, st, count, int(dims), need)
        except BaseException:
            self._release(need)
            raise

    def _reserve(self, need: int) -> None:
        """Book ``need`` bytes of the process budget before allocating,
        dropping least recently used owners to make room. Raises
        :class:`CacheLimitError` if it can't fit."""
        with self._lock:
            if need > self.owner_bytes:
                raise CacheLimitError("owner_bytes")
            total = sum(e.nbytes for e in self._owners.values()) + self._reserved
            while total + need > self.process_bytes and self._owners:
                _, gone = self._owners.popitem(last=False)
                total -= gone.nbytes
            if total + need > self.process_bytes:
                raise CacheLimitError("process_bytes")
            self._reserved += need

    def _release(self, need: int) -> None:
        with self._lock:
            self._reserved -= need

    def _fill(
        self,
        db: Session,
        owner_id: uuid.UUID,
        mine: tuple[ColumnElement[bool], ...],
        st: State,
        count: int,
        dims: int,
        need: int,
    ) -> _Loaded:
        status = {
            item_id: s
            for item_id, s in db.execute(
                select(MemoryItem.id, MemoryItem.status).where(
                    MemoryItem.owner_id == owner_id
                )
            )
        }
        # Preallocated from the count and filled in place: one copy at most.
        matrix: Matrix = np.empty((count, dims), dtype=np.float32)
        ids: list[uuid.UUID] = []
        statuses: list[str] = []
        complete = True
        rows = sealed.open_column(
            db,
            MemoryVector,
            "vector",
            *mine,
            extra=("item_id", "dims"),
            on_error=_bad_row,
        )
        for vector_id, item_id, row_dims, plain in rows:
            if item_id not in status:
                continue  # its memory went after the status read
            if len(ids) == count:
                complete = False  # rows newer than the count: reload next time
                continue
            if row_dims != dims:
                _bad_row(vector_id)
                continue
            try:
                matrix[len(ids)] = decode(plain, row_dims)
            except ValueError:
                _bad_row(vector_id)
                continue
            ids.append(item_id)
            statuses.append(status[item_id])
        return _Loaded(
            st if complete else None,
            ids,
            np.array(statuses, dtype=np.str_),
            matrix[: len(ids)],
            need,
        )

    def _store(self, key: tuple[uuid.UUID, str], entry: _Loaded) -> None:
        """Keep a finished load; its reservation becomes the entry."""
        with self._lock:
            self._reserved -= entry.nbytes
            self._owners[key] = entry
            self._owners.move_to_end(key)
            total = sum(e.nbytes for e in self._owners.values())
            while len(self._owners) > 1 and (
                len(self._owners) > self._max or total > self.process_bytes
            ):
                _, gone = self._owners.popitem(last=False)
                total -= gone.nbytes

    def loaded(
        self, db: Session, owner_id: uuid.UUID, model: str
    ) -> tuple[list[uuid.UUID], NDArray[np.str_], Matrix]:
        """The owner's current ids, statuses and matrix (reloaded if stale).
        The state is read before the rows: a write committed in between
        leaves rows newer than the state (the next query reloads again),
        never older."""
        st = state(db, owner_id)
        if _dirty(db, owner_id):
            own = self._load(db, owner_id, model, st)  # uncommitted: not shared
            self._release(own.nbytes)  # the caller holds it for one query
            return own.ids, own.statuses, own.matrix
        key = (owner_id, model)
        with self._lock:
            hit = self._owners.get(key)
            if hit is not None and hit.state == st:
                self._owners.move_to_end(key)
                return hit.ids, hit.statuses, hit.matrix
            flight = self._flights.setdefault(key, threading.Lock())
        with flight:
            with self._lock:
                hit = self._owners.get(key)
                if hit is not None and hit.state == st:
                    self._owners.move_to_end(key)
                    return hit.ids, hit.statuses, hit.matrix
                self._owners.pop(key, None)  # never two copies during a reload
            hit = None  # nor a local reference to the stale one
            fresh = self._load(db, owner_id, model, st)
            if st[1] is not None:  # no change recorded yet: nothing to keep
                self._store(key, fresh)
            else:
                self._release(fresh.nbytes)
        return fresh.ids, fresh.statuses, fresh.matrix

    def nearest(
        self,
        db: Session,
        owner_id: uuid.UUID,
        model: str,
        query: Matrix,
        k: int,
        statuses: Sequence[str] = ("active",),
    ) -> list[tuple[uuid.UUID, float]]:
        """The ``k`` closest memories (cosine), restricted to ``statuses``."""
        ids, status, matrix = self.loaded(db, owner_id, model)
        if not ids:
            return []
        scores = matrix @ np.asarray(query, dtype=np.float32)
        scores = np.where(np.isin(status, list(statuses)), scores, -np.inf)
        k = min(k, len(ids))
        top = np.argpartition(-scores, k - 1)[:k]
        top = top[np.argsort(-scores[top])]
        return [(ids[i], float(scores[i])) for i in top if np.isfinite(scores[i])]

    def drop(self, owner_id: uuid.UUID) -> None:
        """Forget an owner's matrices in this process (forget-all, account
        removal). Other processes reload on their next query: the change
        moved the owner's state. Loads in flight keep their locks."""
        with self._lock:
            for key in [k for k in self._owners if k[0] == owner_id]:
                del self._owners[key]


CACHE = VectorCache()


def search(
    db: Session,
    owner_id: uuid.UUID,
    query: str,
    embedder: Embedder | None,
    *,
    k: int = 10,
    statuses: Sequence[str] = ("active",),
    cache: VectorCache = CACHE,
) -> list[MemoryItem]:
    """Memories for a question: nearest by meaning first, then keyword
    matches not already found (which covers memories not embedded yet).
    With no embedder, if embedding the question fails, or if the owner's
    vectors pass the byte cap, keyword only."""
    from jarvis_core.memory import store  # store imports this module

    found: list[uuid.UUID] = []
    vector: Matrix | None = None
    if embedder is not None:
        try:
            vector = embedder.embed([query], query=True)
        except Exception:  # any embedder failure means keyword only
            vector = None
        if vector is not None and (
            vector.shape != (1, embedder.dims) or not np.isfinite(vector).all()
        ):
            vector = None
    if embedder is not None and vector is not None:
        try:
            nearest = cache.nearest(
                db, owner_id, embedder.model, normalise(vector)[0], k, statuses
            )
        except CacheLimitError:
            logger.warning("memory vectors over the owner cap: keyword search only")
            nearest = []
        found = [item_id for item_id, _ in nearest]
    by_id = {
        i.id: i
        for i in db.scalars(
            select(MemoryItem).where(
                MemoryItem.owner_id == owner_id, MemoryItem.id.in_(found)
            )
        )
    }
    out = [by_id[i] for i in found if i in by_id]
    for item in store.search(db, owner_id, query, statuses=statuses, limit=k):
        if len(out) >= k:
            break
        if item.id not in by_id:
            out.append(item)
    return out[:k]
