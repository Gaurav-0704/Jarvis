"""Memory vectors (Phase 13 slice 13.1b, ADR 0046, #644): sealed at rest,
searched from a per-process cache that a generation number keeps fresh,
keyword fallback when the embedder is missing or fails, and the D2
benchmark's pass/fail logic."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import numpy as np
import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.db.models import MemoryItem, MemorySettings, MemoryVector, User
from jarvis_core.memory import benchmark, gate, store, vectors


def _user(db: Session) -> uuid.UUID:
    uid = uuid.uuid4()
    db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    db.flush()
    db.add(MemorySettings(owner_id=uid, enabled=True))
    db.flush()
    return uid


def _say(db: Session, owner: uuid.UUID, words: str) -> MemoryItem:
    return store.add(
        db, owner, gate.Proposed(kind="preference", text=words), "owner", who="user"
    )


class _Broken:
    model = "broken/8"
    dims = 8

    def embed(self, texts: Sequence[str], *, query: bool = False) -> vectors.Matrix:
        raise ConnectionError("sidecar down")


class _WrongShape:
    model = "wrong/8"
    dims = 8

    def embed(self, texts: Sequence[str], *, query: bool = False) -> vectors.Matrix:
        return np.ones((len(texts), 4), dtype=np.float32)


# --- encoding and the fake embedder ------------------------------------------------


def test_encode_round_trips_and_refuses_a_wrong_size() -> None:
    v = vectors.normalise(np.arange(1, 9, dtype=np.float32).reshape(1, 8))[0]
    assert np.array_equal(vectors.decode(vectors.encode(v), 8), v)
    with pytest.raises(ValueError, match="vector_size"):
        vectors.decode(vectors.encode(v), 16)


def test_hash_embedder_is_deterministic_and_puts_shared_words_close() -> None:
    e = vectors.HashEmbedder(64)
    a, b, c = e.embed(
        ["calls after 4 pm", "no calls after 4 pm please", "pricing for Acme"]
    )
    assert np.array_equal(e.embed(["calls after 4 pm"])[0], a)
    assert np.isclose(np.linalg.norm(a), 1.0)
    assert float(a @ b) > float(a @ c)
    assert not e.embed([""]).any()  # no words: a zero vector, no crash


# --- sealed at rest ----------------------------------------------------------------


def test_vectors_are_sealed_at_rest_and_tied_to_their_memory(db: Session) -> None:
    owner = _user(db)
    item = _say(db, owner, "I prefer calls after 4 pm")
    e = vectors.HashEmbedder(16)
    assert vectors.embed_pending(db, owner, e) == 1
    raw = db.execute(
        text("SELECT vector FROM memory_vectors WHERE item_id = :i"), {"i": item.id}
    ).scalar_one()
    plain = vectors.encode(e.embed([item.text])[0])
    assert raw != plain and plain not in raw  # ciphertext, not the base64 vector
    row = db.scalar(select(MemoryVector).where(MemoryVector.item_id == item.id))
    assert row is not None and row.vector == plain  # the ORM opens it
    # Another owner's memory can't be the target (same-owner key).
    other = _user(db)
    with pytest.raises(IntegrityError), db.begin_nested():
        db.add(
            MemoryVector(
                owner_id=other, item_id=item.id, model="x", dims=16, vector=plain
            )
        )
        db.flush()


def test_pending_skips_embedded_and_retired_memories(db: Session) -> None:
    owner = _user(db)
    e = vectors.HashEmbedder(16)
    first = _say(db, owner, "I like tea")
    assert [i.id for i in vectors.pending(db, owner, e.model)] == [first.id]
    vectors.embed_pending(db, owner, e)
    assert vectors.pending(db, owner, e.model) == []
    newer = store.supersede(
        db,
        owner,
        first.id,
        gate.Proposed(kind="preference", text="I like coffee"),
        "owner",
        who="user",
    )
    assert [i.id for i in vectors.pending(db, owner, e.model)] == [newer.id]
    # Another model has its own queue.
    assert len(vectors.pending(db, owner, "other/16")) == 1


def test_a_failing_embedder_writes_nothing(db: Session) -> None:
    owner = _user(db)
    _say(db, owner, "I like tea")
    for bad in (_Broken(), _WrongShape()):
        with pytest.raises(vectors.EmbedderError):
            vectors.embed_pending(db, owner, bad)
    assert db.scalar(select(MemoryVector).where(MemoryVector.owner_id == owner)) is None


# --- generation and the cache ------------------------------------------------------


def test_every_memory_write_bumps_the_generation(db: Session) -> None:
    owner = _user(db)
    seen = [vectors.generation(db, owner)]
    item = _say(db, owner, "I like tea")
    seen.append(vectors.generation(db, owner))
    vectors.embed_pending(db, owner, vectors.HashEmbedder(16))
    seen.append(vectors.generation(db, owner))
    new = store.supersede(
        db,
        owner,
        item.id,
        gate.Proposed(kind="preference", text="I like coffee"),
        "owner",
        who="user",
    )
    seen.append(vectors.generation(db, owner))
    store.forget(db, owner, new.id, who="user")
    seen.append(vectors.generation(db, owner))
    assert seen == sorted(set(seen)) and len(seen) == 5  # strictly increasing


def test_bump_creates_the_settings_row_with_memory_off(db: Session) -> None:
    uid = uuid.uuid4()
    db.add(User(id=uid, owner_id=uid, display_name="New"))
    db.flush()
    assert vectors.bump(db, uid) == 1 and vectors.bump(db, uid) == 2
    settings = db.get(MemorySettings, uid)
    assert settings is not None and settings.enabled is False


def test_cache_reloads_only_when_the_generation_moves(db: Session) -> None:
    owner = _user(db)
    e = vectors.HashEmbedder(32)
    tea = _say(db, owner, "I like green tea in the morning")
    _say(db, owner, "Pricing for Acme is per seat")
    vectors.embed_pending(db, owner, e)
    cache = vectors.VectorCache()
    q = e.embed(["green tea"], query=True)[0]
    assert cache.nearest(db, owner, e.model, q, 1)[0][0] == tea.id
    cache.nearest(db, owner, e.model, q, 1)
    assert cache.loads == 1  # warm
    store.forget(db, owner, tea.id, who="user")
    assert tea.id not in [i for i, _ in cache.nearest(db, owner, e.model, q, 5)]
    assert cache.loads == 2


def test_supersede_hides_the_old_version_from_every_cache(db: Session) -> None:
    owner = _user(db)
    e = vectors.HashEmbedder(32)
    old = _say(db, owner, "I prefer morning meetings")
    vectors.embed_pending(db, owner, e)
    workers = [vectors.VectorCache(), vectors.VectorCache()]
    q = e.embed(["morning meetings"], query=True)[0]
    for w in workers:
        assert w.nearest(db, owner, e.model, q, 1)[0][0] == old.id
    store.supersede(
        db,
        owner,
        old.id,
        gate.Proposed(kind="preference", text="I prefer evening meetings now"),
        "owner",
        who="user",
    )
    for w in workers:
        assert old.id not in [i for i, _ in w.nearest(db, owner, e.model, q, 5)]
    # History search can still ask for it on purpose.
    got = workers[0].nearest(db, owner, e.model, q, 5, statuses=("superseded",))
    assert [i for i, _ in got] == [old.id]


def test_owners_never_see_each_others_vectors(db: Session) -> None:
    a, b = _user(db), _user(db)
    e = vectors.HashEmbedder(32)
    _say(db, a, "My bank is Example Bank")
    vectors.embed_pending(db, a, e)
    cache = vectors.VectorCache()
    q = e.embed(["bank"], query=True)[0]
    assert cache.nearest(db, b, e.model, q, 5) == []
    assert len(cache.nearest(db, a, e.model, q, 5)) == 1


def test_cache_keeps_a_few_owners_only(db: Session) -> None:
    e = vectors.HashEmbedder(16)
    cache = vectors.VectorCache(max_owners=2)
    owners = [_user(db) for _ in range(3)]
    for o in owners:
        _say(db, o, "I like tea")
        vectors.embed_pending(db, o, e)
        cache.loaded(db, o, e.model)
    assert cache.loads == 3
    cache.loaded(db, owners[0], e.model)  # evicted, so loaded again
    assert cache.loads == 4
    cache.drop(owners[0])
    cache.loaded(db, owners[0], e.model)
    assert cache.loads == 5


# --- search ------------------------------------------------------------------------


def test_search_by_meaning_then_keywords_for_what_isnt_embedded(db: Session) -> None:
    owner = _user(db)
    e = vectors.HashEmbedder(64)
    tea = _say(db, owner, "I drink green tea every morning")
    vectors.embed_pending(db, owner, e)
    late = _say(db, owner, "green tea gives me headaches at night")  # not embedded
    got = vectors.search(db, owner, "green tea", e, k=5, cache=vectors.VectorCache())
    assert [i.id for i in got][:2] == [tea.id, late.id]


@pytest.mark.parametrize("embedder", [None, _Broken(), _WrongShape()])
def test_search_falls_back_to_keywords(
    db: Session, embedder: vectors.Embedder | None
) -> None:
    owner = _user(db)
    tea = _say(db, owner, "I drink green tea every morning")
    got = vectors.search(
        db, owner, "green tea", embedder, k=5, cache=vectors.VectorCache()
    )
    assert [i.id for i in got] == [tea.id]


def test_forget_receipt_counts_vectors(db: Session) -> None:
    owner = _user(db)
    item = _say(db, owner, "I like tea")
    vectors.embed_pending(db, owner, vectors.HashEmbedder(16))
    vectors.embed_pending(db, owner, vectors.HashEmbedder(32))
    receipt = store.forget(db, owner, item.id, who="user")
    assert receipt.counts["vectors"] == 2
    assert db.scalar(select(MemoryVector).where(MemoryVector.owner_id == owner)) is None


# --- the D2 benchmark --------------------------------------------------------------


def test_benchmark_runs_small_and_leaves_nothing_behind(
    migrated_engine: Engine,
) -> None:
    factory = sessionmaker(migrated_engine)
    with factory() as db:
        users = db.scalar(text("SELECT count(*) FROM users"))
    result = benchmark.run(factory, n=300, dims=32, queries=20, changes=10)
    assert result.vectors == 300 and result.invalidation_checks == 20
    assert result.invalidation_failures == 0
    assert result.passed
    with factory() as db:
        assert db.scalar(text("SELECT count(*) FROM users")) == users


def test_benchmark_fails_on_any_limit() -> None:
    ok = benchmark.Result(
        vectors=50_000,
        dims=384,
        cold_load_s=1.0,
        warm_p50_ms=5.0,
        warm_p95_ms=10.0,
        matrix_mb=73.2,
        rss_delta_mb=80.0,
        invalidation_checks=100,
        invalidation_failures=0,
        ram_limit_mb=100.0,
    )
    assert ok.passed
    from dataclasses import replace

    assert not replace(ok, cold_load_s=2.5).passed
    assert not replace(ok, warm_p95_ms=51.0).passed
    assert not replace(ok, rss_delta_mb=120.0).passed
    assert not replace(ok, invalidation_failures=1).passed


def test_open_column_streams_only_sealed_columns(db: Session) -> None:
    from jarvis_core.db import sealed
    from jarvis_guardian.crypto import CryptoError

    owner = _user(db)
    item = _say(db, owner, "I like tea")
    e = vectors.HashEmbedder(16)
    vectors.embed_pending(db, owner, e)
    got = list(
        sealed.open_column(
            db,
            MemoryVector,
            "vector",
            MemoryVector.owner_id == owner,
            extra=("item_id",),
        )
    )
    assert len(got) == 1 and got[0][1] == item.id
    assert np.allclose(vectors.decode(got[0][2], 16), e.embed([item.text])[0])
    with pytest.raises(ValueError, match="not sealed"):
        list(sealed.open_column(db, MemoryVector, "model"))
    # A token moved to another row doesn't open (the row id is bound in).
    other = _say(db, owner, "I like coffee")
    vectors.embed_pending(db, owner, e)
    db.execute(
        text(
            "UPDATE memory_vectors SET vector = (SELECT vector FROM memory_vectors "
            "WHERE item_id = :a) WHERE item_id = :b"
        ),
        {"a": item.id, "b": other.id},
    )
    with pytest.raises(CryptoError):
        list(
            sealed.open_column(
                db, MemoryVector, "vector", MemoryVector.owner_id == owner
            )
        )
