"""Memory vectors (Phase 13 slice 13.1b, ADR 0046, #644): sealed at rest,
searched from a per-process cache that a generation number keeps fresh,
keyword fallback when the embedder is missing or fails, and the D2
benchmark's pass/fail logic."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Iterator, Sequence

import numpy as np
import pytest
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.db import sealed
from jarvis_core.db.models import (
    MemoryItem,
    MemorySettings,
    MemoryVector,
    Message,
    User,
)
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
        reload_s=1.0,
        warm_p50_ms=5.0,
        warm_p95_ms=10.0,
        matrix_mb=73.2,
        rss_delta_mb=80.0,
        peak_rss_delta_mb=85.0,
        invalidation_checks=100,
        invalidation_failures=0,
        ram_limit_mb=100.0,
    )
    assert ok.passed
    from dataclasses import replace

    assert not replace(ok, cold_load_s=2.5).passed
    assert not replace(ok, warm_p95_ms=51.0).passed
    assert not replace(ok, reload_s=2.1).passed
    assert not replace(ok, peak_rss_delta_mb=120.0).passed  # the peak counts
    assert not replace(ok, peak_rss_delta_mb=None, rss_delta_mb=120.0).passed
    assert not replace(ok, invalidation_failures=1).passed


def test_open_column_streams_only_sealed_columns(db: Session) -> None:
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


# --- committed state (what other workers see) --------------------------------------

Factory = sessionmaker[Session]


@pytest.fixture
def committed(migrated_engine: Engine) -> Iterator[tuple[Factory, list[uuid.UUID]]]:
    """Sessions that really commit, as separate workers do; the owners made
    are deleted afterwards."""
    factory = sessionmaker(migrated_engine)
    owners: list[uuid.UUID] = []
    yield factory, owners
    with factory() as db, db.begin():
        db.execute(delete(User).where(User.id.in_(owners)))


def _owner(
    committed: tuple[Factory, list[uuid.UUID]],
    texts: Sequence[str],
    embedder: vectors.Embedder,
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    factory, owners = committed
    with factory() as db, db.begin():
        owner = _user(db)
        ids = [_say(db, owner, t).id for t in texts]
        vectors.embed_pending(db, owner, embedder)
    owners.append(owner)
    return owner, ids


def test_cache_reloads_only_when_the_state_moves(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, (tea, _) = _owner(
        committed,
        ["I like green tea in the morning", "Pricing for Acme is per seat"],
        e,
    )
    cache = vectors.VectorCache()
    q = e.embed(["green tea"], query=True)[0]
    with factory() as db:
        assert cache.nearest(db, owner, e.model, q, 1)[0][0] == tea
        cache.nearest(db, owner, e.model, q, 1)
    assert cache.loads == 1  # warm
    with factory() as db, db.begin():
        store.forget(db, owner, tea, who="user")
    with factory() as db:
        assert tea not in [i for i, _ in cache.nearest(db, owner, e.model, q, 5)]
    assert cache.loads == 2


def test_uncommitted_writes_never_fill_the_shared_cache(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, _ = _owner(committed, ["I like tea"], e)
    cache = vectors.VectorCache()
    with factory() as db:
        _say(db, owner, "I like coffee")  # uncommitted
        cache.loaded(db, owner, e.model)
        assert cache.nbytes == 0  # loaded for itself, not kept
        db.rollback()
        cache.loaded(db, owner, e.model)  # clean again: now it is kept
        assert cache.nbytes > 0


def test_a_rolled_back_change_cant_alias_a_later_one(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    """ABA: a rolled-back bump and a later committed one reach the same
    generation; the random token still tells them apart."""
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, (old,) = _owner(committed, ["I prefer morning meetings"], e)
    cache = vectors.VectorCache()
    q = e.embed(["morning meetings"], query=True)[0]
    with factory() as db:
        start = vectors.state(db, owner)
        cache.loaded(db, owner, e.model)
    # A worker's change that rolls back: the same generation number again
    # later. Forge the worst case, a cache entry holding exactly that number.
    with factory() as db:
        vectors.bump(db, owner)
        forged = (vectors.state(db, owner)[0], start[1])
        db.rollback()
    with cache._lock:
        key = (owner, e.model)
        cache._owners[key] = vectors._Loaded(
            forged,
            cache._owners[key].ids,
            cache._owners[key].statuses,
            cache._owners[key].matrix,
            cache._owners[key].nbytes,
        )
    with factory() as db, db.begin():
        store.supersede(
            db,
            owner,
            old,
            gate.Proposed(kind="preference", text="evenings now"),
            "owner",
            who="user",
        )
    with factory() as db:
        assert vectors.state(db, owner)[0] == forged[0]  # same number...
        got = [i for i, _ in cache.nearest(db, owner, e.model, q, 5)]
    assert old not in got  # ...but a new token, so it reloaded


def test_rollback_then_supersede_then_search_is_never_stale(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, (old,) = _owner(committed, ["I prefer morning meetings"], e)
    cache = vectors.VectorCache()
    q = e.embed(["morning meetings"], query=True)[0]
    with factory() as db:  # a change that searches, then rolls back
        _say(db, owner, "I like tea")
        assert old in [i for i, _ in cache.nearest(db, owner, e.model, q, 5)]
        db.rollback()
    with factory() as db, db.begin():
        store.supersede(
            db,
            owner,
            old,
            gate.Proposed(kind="preference", text="evenings now"),
            "owner",
            who="user",
        )
    with factory() as db:
        assert old not in [i for i, _ in cache.nearest(db, owner, e.model, q, 5)]
        got = vectors.search(db, owner, "morning meetings", e, k=5, cache=cache)
    assert old not in [i.id for i in got]


def test_concurrent_searches_load_once(
    committed: tuple[Factory, list[uuid.UUID]], monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, _ = _owner(committed, ["I like tea", "I like coffee"], e)
    cache = vectors.VectorCache()
    real = sealed.open_column

    def slow(*a: object, **kw: object) -> Iterator[tuple[object, ...]]:
        time.sleep(0.3)  # every waiting query arrives during the load
        yield from real(*a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(sealed, "open_column", slow)
    q = e.embed(["tea"], query=True)[0]
    results: list[int] = []

    def ask() -> None:
        with factory() as db:
            results.append(len(cache.nearest(db, owner, e.model, q, 5)))

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [2] * 8
    assert cache.loads == 1


def test_a_write_during_a_load_is_seen_by_the_next_query(
    committed: tuple[Factory, list[uuid.UUID]], monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, _ = _owner(committed, ["I like tea"], e)
    cache = vectors.VectorCache()
    real = sealed.open_column
    added: list[uuid.UUID] = []

    def racing(*a: object, **kw: object) -> Iterator[tuple[object, ...]]:
        if not added:  # another worker commits a new memory mid-load
            with factory() as other, other.begin():
                added.append(_say(other, owner, "green tea at night").id)
                vectors.embed_pending(other, owner, e)
        yield from real(*a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(sealed, "open_column", racing)
    q = e.embed(["green tea at night"], query=True)[0]
    with factory() as db:
        cache.nearest(db, owner, e.model, q, 5)  # loaded with the state before
    monkeypatch.setattr(sealed, "open_column", real)
    with factory() as db:
        got = [i for i, _ in cache.nearest(db, owner, e.model, q, 5)]
    assert added[0] in got and cache.loads == 2


def test_byte_caps(committed: tuple[Factory, list[uuid.UUID]]) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)  # 128 bytes a vector
    a, _ = _owner(committed, ["green tea", "black tea", "white tea"], e)
    b, _ = _owner(committed, ["green tea"], e)
    c, _ = _owner(committed, ["green tea"], e)
    small = vectors.VectorCache(owner_bytes=256, process_bytes=256)
    with factory() as db:
        with pytest.raises(vectors.CacheLimitError):
            small.loaded(db, a, e.model)  # 384 bytes > 256
        # Search still answers, by keyword.
        got = vectors.search(db, a, "green tea", e, k=5, cache=small)
        assert len(got) >= 1
        small.loaded(db, b, e.model)
        small.loaded(db, c, e.model)  # 128 + 128 fits; b stays
        assert small.nbytes == 256
    with pytest.raises(ValueError):
        vectors.VectorCache(owner_bytes=512, process_bytes=256)


def test_process_cap_drops_the_least_recently_used(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owners = [_owner(committed, ["green tea"], e)[0] for _ in range(3)]
    cache = vectors.VectorCache(owner_bytes=128, process_bytes=256)
    with factory() as db:
        for o in owners:
            cache.loaded(db, o, e.model)
        assert cache.loads == 3 and cache.nbytes == 256
        cache.loaded(db, owners[0], e.model)  # dropped first, so loaded again
        assert cache.loads == 4
        cache.loaded(db, owners[2], e.model)  # kept
        assert cache.loads == 4


def test_a_corrupt_vector_is_skipped_and_logged_by_id(
    committed: tuple[Factory, list[uuid.UUID]], caplog: pytest.LogCaptureFixture
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, (tea, coffee) = _owner(committed, ["I like tea", "I like coffee"], e)
    with factory() as db, db.begin():
        bad = db.execute(
            text("SELECT id FROM memory_vectors WHERE item_id = :i"), {"i": coffee}
        ).scalar_one()
        db.execute(  # tea's token on coffee's row: the binding refuses it
            text(
                "UPDATE memory_vectors SET vector = (SELECT vector FROM "
                "memory_vectors WHERE item_id = :t) WHERE id = :b"
            ),
            {"t": tea, "b": bad},
        )
    cache = vectors.VectorCache()
    with caplog.at_level(logging.WARNING), factory() as db:
        ids, _, _ = cache.loaded(db, owner, e.model)
        got = vectors.search(db, owner, "coffee", e, k=5, cache=cache)
    assert ids == [tea]
    assert coffee in [i.id for i in got]  # keywords still find it
    logged = [r.getMessage() for r in caplog.records if r.name == vectors.__name__]
    assert logged == [f"memory vector unreadable, skipped: {bad}"]


def test_forget_all_drops_the_matrix_after_the_commit(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, _ = _owner(committed, ["I like tea"], e)
    with factory() as db:
        vectors.CACHE.loaded(db, owner, e.model)

    def held() -> bool:
        return any(k[0] == owner for k in vectors.CACHE._owners)

    with factory() as db, db.begin():
        store.forget_all(db, owner, who="user")
        assert held()  # not before the commit
    assert not held()
    assert (owner, e.model) in vectors.CACHE._flights  # in-flight locks stay


def test_embed_pending_batches_for_one_owner_take_turns(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(16)
    owner, _ = _owner(committed, [], e)
    with factory() as db, db.begin():
        for n in range(4):
            _say(db, owner, f"memory number {n}")
    done: list[int] = []
    with factory() as one:
        assert vectors.embed_pending(one, owner, e, limit=2) == 2

        def second() -> None:
            with factory() as two, two.begin():
                done.append(vectors.embed_pending(two, owner, e, limit=4))

        worker = threading.Thread(target=second)
        worker.start()
        time.sleep(0.3)
        assert done == []  # waits for the first batch
        one.commit()
        worker.join(10)
    assert done == [2]  # took only what the first left
    with factory() as db:
        assert vectors.pending(db, owner, e.model) == []


def test_a_forget_during_a_batch_waits_then_wins(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(16)
    owner, _ = _owner(committed, [], e)
    with factory() as db, db.begin():
        tea = _say(db, owner, "I like tea").id
    errors: list[BaseException] = []
    with factory() as batch:
        assert vectors.embed_pending(batch, owner, e) == 1

        def forget() -> None:
            try:
                with factory() as db, db.begin():
                    store.forget(db, owner, tea, who="user")
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=forget)
        worker.start()
        time.sleep(0.3)
        batch.commit()
        worker.join(10)
    assert errors == [] and not worker.is_alive()
    with factory() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(MemoryVector)
                .where(MemoryVector.owner_id == owner)
            )
            == 0
        )


def test_a_memory_embedded_meanwhile_is_skipped(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _user(db)
    item = _say(db, owner, "I like tea")
    e = vectors.HashEmbedder(16)
    vectors.embed_pending(db, owner, e)
    # A second worker that saw the memory as pending before the first stored.
    monkeypatch.setattr(vectors, "pending", lambda *a, **kw: [item])
    assert vectors.embed_pending(db, owner, e) == 0
    count = select(func.count()).select_from(MemoryVector)
    assert db.scalar(count.where(MemoryVector.owner_id == owner)) == 1


def test_the_embedder_runs_before_the_owner_lock(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    """A slow embedder never holds up the owner's other writes: while it
    works, a forget goes through; the vector for the forgotten memory is
    then not stored."""
    factory = committed[0]
    owner, _ = _owner(committed, [], vectors.HashEmbedder(16))
    with factory() as db, db.begin():
        tea = _say(db, owner, "I like tea").id
    started, release = threading.Event(), threading.Event()

    class Slow(vectors.HashEmbedder):
        def embed(self, texts: Sequence[str], *, query: bool = False) -> vectors.Matrix:
            started.set()
            release.wait(10)
            return super().embed(texts, query=query)

    done: list[int] = []

    def batch() -> None:
        with factory() as db, db.begin():
            done.append(vectors.embed_pending(db, owner, Slow(16)))

    worker = threading.Thread(target=batch)
    worker.start()
    assert started.wait(10)
    begun = time.monotonic()
    with factory() as db, db.begin():
        store.forget(db, owner, tea, who="user")
    assert time.monotonic() - begun < 2  # not blocked by the embedder
    release.set()
    worker.join(10)
    assert done == [0]
    with factory() as db:
        count = select(func.count()).select_from(MemoryVector)
        assert db.scalar(count.where(MemoryVector.owner_id == owner)) == 0


class _Poison(vectors.HashEmbedder):
    """Fails any batch holding the word "poison"."""

    def embed(self, texts: Sequence[str], *, query: bool = False) -> vectors.Matrix:
        if any("poison" in t for t in texts):
            raise vectors.EmbedderError("status 500")
        return super().embed(texts, query=query)


def test_one_bad_memory_is_skipped_and_the_rest_stored(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = _user(db)
    good = _say(db, owner, "I like tea").id
    bad = _say(db, owner, "poison pill").id
    later = _say(db, owner, "calls after 4 pm").id
    e = _Poison(16)
    with caplog.at_level(logging.WARNING):
        assert vectors.embed_pending(db, owner, e) == 2
    assert str(bad) in caplog.text and "poison" not in caplog.text.replace(str(bad), "")
    assert [i.id for i in vectors.pending(db, owner, e.model)] == [bad]
    assert good != later


def test_an_unreachable_embedder_is_not_retried_item_by_item(db: Session) -> None:
    owner = _user(db)
    _say(db, owner, "I like tea")
    _say(db, owner, "calls after 4 pm")
    calls: list[int] = []

    class Down(vectors.HashEmbedder):
        def embed(self, texts: Sequence[str], *, query: bool = False) -> vectors.Matrix:
            calls.append(len(texts))
            raise vectors.EmbedderUnavailableError("ConnectError")

    with pytest.raises(vectors.EmbedderUnavailableError):
        vectors.embed_pending(db, owner, Down(16))
    assert calls == [2]


def test_benchmark_refuses_anything_but_a_local_test_database() -> None:
    def check(host: str, db: str = "jarvis_test", **kw: object) -> str | None:
        url = f"postgresql+psycopg://u@{host}:5432/{db}"
        return benchmark.check_target(url, deployed=False, **kw)  # type: ignore[arg-type]

    for ok in ("localhost", "127.0.0.1", "[::1]", "db.test", "pg.localhost"):
        assert check(ok) is None, ok
    assert check("jarvis-testdb-f")  # a substring "test" is not enough...
    assert check("jarvis-testdb-f", allow_hosts=["jarvis-testdb-f"]) is None  # ...named
    for bad in ("db.railway.internal", "test.example.com", "localhost.evil.com"):
        assert check(bad), bad
    assert check("localhost", db="jarvis")  # not named for tests
    url = "postgresql+psycopg://u@localhost/jarvis_test"
    assert benchmark.check_target(url, deployed=True)


def test_a_reload_never_holds_the_old_matrix(
    committed: tuple[Factory, list[uuid.UUID]], monkeypatch: pytest.MonkeyPatch
) -> None:
    import gc
    import weakref

    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, _ = _owner(committed, ["I like tea"], e)
    cache = vectors.VectorCache()
    with factory() as db:
        old = weakref.ref(cache.loaded(db, owner, e.model)[2].base)
    with factory() as db, db.begin():
        _say(db, owner, "I like coffee")
    alive: list[bool] = []
    real = cache._load

    def check(*a: object, **kw: object) -> object:
        gc.collect()
        alive.append(old() is not None)
        return real(*a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(cache, "_load", check)
    with factory() as db:
        cache.loaded(db, owner, e.model)
    assert alive == [False]


def test_savepoints_dont_clear_the_uncommitted_mark(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)
    owner, _ = _owner(committed, ["I like tea"], e)
    with factory() as db:
        vectors.bump(db, owner)
        with db.begin_nested():
            pass  # a savepoint released
        try:
            with db.begin_nested():
                raise RuntimeError
        except RuntimeError:
            pass  # a savepoint rolled back
        assert vectors._dirty(db, owner)  # still uncommitted
        db.commit()
        assert not vectors._dirty(db, owner)


def test_the_process_budget_is_reserved_before_allocating(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(32)  # 128 bytes a vector
    a, _ = _owner(committed, ["green tea"], e)
    b, _ = _owner(committed, ["green tea"], e)
    cache = vectors.VectorCache(owner_bytes=256, process_bytes=256)
    with factory() as db:
        cache.loaded(db, a, e.model)
        cache._reserve(200)  # a load in flight elsewhere
        assert cache.nbytes == 0  # a was dropped to make room
        with pytest.raises(vectors.CacheLimitError, match="process_bytes"):
            cache.loaded(db, b, e.model)  # 200 + 128 > 256
        _say(db, b, "I like coffee")  # a private load counts too
        with pytest.raises(vectors.CacheLimitError, match="process_bytes"):
            cache.loaded(db, b, e.model)
        db.rollback()
        cache._release(200)
        cache.loaded(db, b, e.model)
        assert cache._reserved == 0 and cache.nbytes == 128


def _race(factory: Factory, *jobs: object) -> list[BaseException]:
    """Run the jobs at once, each in its own committed session."""
    errors: list[BaseException] = []
    start = threading.Barrier(len(jobs))

    def run(job: object) -> None:
        try:
            with factory() as db, db.begin():
                start.wait()
                job(db)  # type: ignore[operator]
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(j,)) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return errors


def test_an_edit_racing_a_forget_on_one_chain_never_deadlocks(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(16)
    owner, _ = _owner(committed, [], e)
    for n in range(8):
        with factory() as db, db.begin():
            v1 = _say(db, owner, f"meetings in the morning {n}").id
            v2 = store.supersede(
                db,
                owner,
                v1,
                gate.Proposed(kind="preference", text=f"noon {n}"),
                "owner",
                who="user",
            ).id

        def edit(db: Session, v2: uuid.UUID = v2, n: int = n) -> None:
            store.supersede(
                db,
                owner,
                v2,
                gate.Proposed(kind="preference", text=f"evening {n}"),
                "owner",
                who="user",
            )

        def forget(db: Session, v1: uuid.UUID = v1) -> None:
            store.forget(db, owner, v1, who="user")

        errors = _race(factory, edit, forget)
        # Either order is fine: the edit and then the forget of the whole
        # chain, or the forget first and the edit finds nothing. Never a
        # deadlock, and never a version left behind.
        assert all(isinstance(x, store.NotFoundError) for x in errors), errors
        with factory() as db:
            left = db.scalar(
                select(func.count())
                .select_from(MemoryItem)
                .where(MemoryItem.owner_id == owner)
            )
        assert left == 0


def test_an_accept_racing_a_forget_on_one_chain_never_deadlocks(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory = committed[0]
    e = vectors.HashEmbedder(16)
    owner, _ = _owner(committed, [], e)
    for n in range(8):
        with factory() as db, db.begin():
            v1 = _say(db, owner, f"I agreed to review the deck {n}").id
            msg = Message(owner_id=owner, role="user", body=f"pasted {n}", pasted=True)
            db.add(msg)
            db.flush()
            new = store.supersede(
                db,
                owner,
                v1,
                gate.Proposed(
                    kind="preference",
                    text=f"review it Friday {n}",
                    sources=(f"message:{msg.id}",),
                ),
                "extractor",
                who="agent:memory",
            )
            assert new.status == "suggested"
            v2 = new.id

        def accept(db: Session, v2: uuid.UUID = v2) -> None:
            store.accept(db, owner, v2, who="user")

        def forget(db: Session, v1: uuid.UUID = v1) -> None:
            store.forget(db, owner, v1, who="user")

        errors = _race(factory, accept, forget)
        assert all(isinstance(x, store.NotFoundError) for x in errors), errors
        with factory() as db:
            left = db.scalar(
                select(func.count())
                .select_from(MemoryItem)
                .where(MemoryItem.owner_id == owner)
            )
        assert left == 0


# --- the pending-vector job (13.1b part 2) ---------------------------------------


class _Unique(vectors.HashEmbedder):
    """A hash embedder under a model name no other test uses, so the job
    only sees this test's owners."""

    def __init__(self, dims: int = 16) -> None:
        super().__init__(dims)
        self.model = f"test-{uuid.uuid4().hex[:8]}/{dims}"
        self.calls = 0

    def embed(self, texts: Sequence[str], *, query: bool = False) -> vectors.Matrix:
        self.calls += 1
        return super().embed(texts, query=query)


def test_the_job_embeds_owners_with_memory_on_within_its_budget(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory, owners = committed
    e = _Unique()
    with factory() as db, db.begin():
        on, off = _user(db), _user(db)
        for n in range(vectors.EMBED_BATCH + 5):
            _say(db, on, f"memory number {n}")
        _say(db, off, "kept, then memory turned off")
        settings = db.get(MemorySettings, off)
        assert settings is not None
        settings.enabled = False
    owners += [on, off]
    assert vectors.embed_due(factory, e, batches=1) == vectors.EMBED_BATCH
    assert vectors.embed_due(factory, e, batches=4) == 5
    assert vectors.embed_due(factory, e) == 0
    with factory() as db:
        assert vectors.pending(db, on, e.model) == []
        assert len(vectors.pending(db, off, e.model)) == 1  # memory off: left alone


def test_the_job_stops_quietly_when_the_embedder_is_down(
    committed: tuple[Factory, list[uuid.UUID]], caplog: pytest.LogCaptureFixture
) -> None:
    factory, owners = committed
    with factory() as db, db.begin():
        owner = _user(db)
        _say(db, owner, "calls after 4 pm")
    owners.append(owner)
    broken = _Broken()
    broken.model = f"broken-{uuid.uuid4().hex[:8]}/8"
    with caplog.at_level(logging.WARNING):
        assert vectors.embed_due(factory, broken) == 0
    assert "memory embedding paused" in caplog.text
    assert "calls after" not in caplog.text  # never the text
    with factory() as db:
        assert len(vectors.pending(db, owner, broken.model)) == 1  # still waiting


def test_the_job_skips_an_owner_whose_memories_all_fail(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory, owners = committed
    e = _Poison(16)
    e.model = f"poison-{uuid.uuid4().hex[:8]}/16"
    with factory() as db, db.begin():
        stuck, fine = _user(db), _user(db)
        _say(db, stuck, "poison pill")
        _say(db, fine, "I like tea")
    owners += [stuck, fine]
    assert vectors.embed_due(factory, e) == 1
    with factory() as db:
        assert vectors.pending(db, fine, e.model) == []
        assert len(vectors.pending(db, stuck, e.model)) == 1


def test_the_job_asks_the_model_first_and_keeps_to_its_deadline(
    committed: tuple[Factory, list[uuid.UUID]],
) -> None:
    factory, owners = committed
    e = _Unique()
    asked: list[bool] = []
    e.refresh = lambda: asked.append(True)  # type: ignore[attr-defined]
    with factory() as db, db.begin():
        owner = _user(db)
        _say(db, owner, "I like tea")
    owners.append(owner)
    assert vectors.embed_due(factory, e, seconds=0) == 0  # out of time at once
    assert asked == [True]
    assert vectors.embed_due(factory, e) == 1
