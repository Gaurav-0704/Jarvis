"""Memory vectors (Phase 13 slice 13.1b, ADR 0046, D2 option (a)).

Vectors are sealed at rest like memory text (``memory_vectors.vector``):
nothing readable, and nothing that inverts back to the text, sits in the
database. To search, each process keeps one owner's vectors decrypted in
memory (a ``numpy`` matrix, brute-force cosine), and checks the owner's
``memory_settings.generation`` before every query: every memory or vector
write bumps it (:func:`bump`), so after a forget or supersede no process
answers from a stale matrix. The cache holds a few owners at most.

The embedding model sits behind :class:`Embedder`. CI and tests use
:class:`HashEmbedder` (deterministic, no model); the real model runs in its
own sidecar (slice 13.1b part 2). Memories not yet embedded, or any failure
to embed the question, fall back to keyword search over the blind index, so
recall never stops because the model is down.
"""

from __future__ import annotations

import base64
import hashlib
import threading
import uuid
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from jarvis_core.db import sealed
from jarvis_core.db.models import MemoryItem, MemorySettings, MemoryVector
from jarvis_core.memory import terms

Matrix = NDArray[np.float32]
LIVE = ("active", "suggested")
MAX_OWNERS = 4  # decrypted matrices kept per process
EMBED_BATCH = 32


class EmbedderError(RuntimeError):
    """The embedder could not produce vectors (down, refused, malformed)."""


class Embedder(Protocol):
    """Turns texts into unit-length float32 vectors of ``dims`` values.
    ``model`` names the model and its weights (it is stored per vector)."""

    model: str
    dims: int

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


def bump(db: Session, owner_id: uuid.UUID) -> int:
    """Count one change to this owner's memories; returns the new
    generation. Creates the settings row (memory still off) if missing."""
    stmt = (
        pg_insert(MemorySettings)
        .values(owner_id=owner_id, generation=1)
        .on_conflict_do_update(
            index_elements=[MemorySettings.owner_id],
            set_={"generation": MemorySettings.generation + 1},
        )
        .returning(MemorySettings.generation)
    )
    return int(db.execute(stmt).scalar_one())


def generation(db: Session, owner_id: uuid.UUID) -> int:
    """The owner's current generation (0 before any change)."""
    value = db.scalar(
        select(MemorySettings.generation).where(MemorySettings.owner_id == owner_id)
    )
    return int(value or 0)


# --- the pending queue ------------------------------------------------------------


def pending(
    db: Session, owner_id: uuid.UUID, model: str, limit: int = EMBED_BATCH
) -> list[MemoryItem]:
    """Live memories with no vector under ``model`` yet, oldest first."""
    has = (
        select(MemoryVector.id)
        .where(MemoryVector.item_id == MemoryItem.id, MemoryVector.model == model)
        .exists()
    )
    return list(
        db.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.owner_id == owner_id,
                MemoryItem.status.in_(LIVE),
                ~has,
            )
            .order_by(MemoryItem.recorded_at, MemoryItem.id)
            .limit(limit)
        )
    )


def embed_pending(
    db: Session, owner_id: uuid.UUID, embedder: Embedder, limit: int = EMBED_BATCH
) -> int:
    """Embed up to ``limit`` pending memories (text and reason) and store
    their sealed vectors. Returns how many. Raises :class:`EmbedderError`
    (nothing is written) when the embedder fails or answers wrongly."""
    items = pending(db, owner_id, embedder.model, limit)
    if not items:
        return 0
    try:
        vectors = embedder.embed([f"{i.text} {i.why or ''}".strip() for i in items])
    except EmbedderError:
        raise
    except Exception as exc:  # a broken embedder must not break the job
        raise EmbedderError("embed_failed") from exc
    if vectors.shape != (len(items), embedder.dims) or not np.isfinite(vectors).all():
        raise EmbedderError("embed_shape")
    for item, vector in zip(items, normalise(vectors), strict=True):
        db.add(
            MemoryVector(
                owner_id=owner_id,
                item_id=item.id,
                model=embedder.model,
                dims=embedder.dims,
                vector=encode(vector),
            )
        )
    db.flush()
    bump(db, owner_id)
    return len(items)


# --- the per-process cache ----------------------------------------------------------


@dataclass(frozen=True)
class _Loaded:
    generation: int
    ids: list[uuid.UUID]
    statuses: NDArray[np.str_]
    matrix: Matrix


class VectorCache:
    """Decrypted vector matrices for a few owners, per process. Every query
    first reads the owner's generation; on any difference the matrix is
    reloaded (and decrypted) before answering."""

    def __init__(self, max_owners: int = MAX_OWNERS) -> None:
        self._max = max_owners
        self._lock = threading.Lock()
        self._owners: OrderedDict[tuple[uuid.UUID, str], _Loaded] = OrderedDict()
        self.loads = 0

    def _load(self, db: Session, owner_id: uuid.UUID, model: str, gen: int) -> _Loaded:
        status = {
            item_id: state
            for item_id, state in db.execute(
                select(MemoryItem.id, MemoryItem.status).where(
                    MemoryItem.owner_id == owner_id
                )
            )
        }
        rows = sealed.open_column(
            db,
            MemoryVector,
            "vector",
            MemoryVector.owner_id == owner_id,
            MemoryVector.model == model,
            extra=("item_id", "dims"),
        )
        # Filled in place (no second copy at its peak); grown if rows arrive
        # between the count and the read.
        expected = db.scalar(
            select(func.count())
            .select_from(MemoryVector)
            .where(MemoryVector.owner_id == owner_id, MemoryVector.model == model)
        )
        matrix: Matrix | None = None
        ids: list[uuid.UUID] = []
        statuses: list[str] = []
        for _, item_id, dims, plain in rows:
            if item_id not in status:
                continue  # its memory went after the status read: skip it
            if matrix is None:
                matrix = np.empty((max(int(expected or 0), 1), dims), dtype=np.float32)
            elif dims != matrix.shape[1]:
                raise ValueError("vector_dims")  # one model, one size
            if len(ids) == len(matrix):
                matrix = np.resize(matrix, (2 * len(matrix), dims))
            matrix[len(ids)] = decode(plain, dims)
            ids.append(item_id)
            statuses.append(status[item_id])
        self.loads += 1
        final = (
            matrix[: len(ids)].copy()
            if matrix is not None and len(ids) < len(matrix)
            else matrix
            if matrix is not None
            else np.empty((0, 1), dtype=np.float32)
        )
        return _Loaded(gen, ids, np.array(statuses, dtype=np.str_), final)

    def loaded(
        self, db: Session, owner_id: uuid.UUID, model: str
    ) -> tuple[list[uuid.UUID], NDArray[np.str_], Matrix]:
        """The owner's current ids, statuses and matrix (reloaded if stale).
        The generation is read before the rows: a write committed in between
        leaves rows newer than the generation (the next query reloads again),
        never older."""
        gen = generation(db, owner_id)
        key = (owner_id, model)
        with self._lock:
            hit = self._owners.get(key)
            if hit is not None and hit.generation == gen:
                self._owners.move_to_end(key)
                return hit.ids, hit.statuses, hit.matrix
        fresh = self._load(db, owner_id, model, gen)
        with self._lock:
            self._owners[key] = fresh
            self._owners.move_to_end(key)
            while len(self._owners) > self._max:
                self._owners.popitem(last=False)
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
        """Forget an owner's matrices in this process."""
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
    With no embedder, or if embedding the question fails, keyword only."""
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
        found = [
            item_id
            for item_id, _ in cache.nearest(
                db, owner_id, embedder.model, normalise(vector)[0], k, statuses
            )
        ]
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
