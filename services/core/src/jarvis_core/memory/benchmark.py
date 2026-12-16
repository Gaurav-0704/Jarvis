"""The D2 vector benchmark (Phase 13 slice 13.1b, ``phase-13.md``, ADR 0046).

Pass/fail for D2 option (a), sealed vectors searched in process memory, on
synthetic data for one throwaway owner::

    python -m jarvis_core.memory.benchmark --vectors 50000 --dims 384

Limits (from the phase plan):

- cold load (read and decrypt every vector of one owner): <= 2 s;
- warm query p95: <= 50 ms;
- resident memory for the owner's matrix: <= 100 MB at 384 dims, <= 200 MB
  at 768;
- after a forget or a supersede, the next query in every worker never
  returns the old memory: 100%.

Needs the core's database settings and sealing keys (as ``migrate``). It
writes one synthetic owner (random vectors, made-up text), measures, and
deletes the owner again. Nothing real is read. Exit
code 0 on pass, 1 on fail.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import partial

import numpy as np
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.db import sealed
from jarvis_core.db.models import MemoryItem, MemoryVector, User
from jarvis_core.memory import gate, store, vectors
from jarvis_core.settings import Settings

COLD_LIMIT_S = 2.0
WARM_P95_LIMIT_MS = 50.0
INSERT_BATCH = 1000


@dataclass(frozen=True)
class Result:
    vectors: int
    dims: int
    cold_load_s: float
    warm_p50_ms: float
    warm_p95_ms: float
    matrix_mb: float
    rss_delta_mb: float | None
    invalidation_checks: int
    invalidation_failures: int
    ram_limit_mb: float

    @property
    def passed(self) -> bool:
        ram = self.rss_delta_mb if self.rss_delta_mb is not None else self.matrix_mb
        return (
            self.cold_load_s <= COLD_LIMIT_S
            and self.warm_p95_ms <= WARM_P95_LIMIT_MS
            and ram <= self.ram_limit_mb
            and self.invalidation_failures == 0
        )


def _rss_mb() -> float | None:
    """This process's resident memory from /proc (Linux), else None."""
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        return None
    return None


def _populate(
    factory: sessionmaker[Session], owner: uuid.UUID, n: int, dims: int, model: str
) -> np.ndarray:
    """``n`` synthetic memories with sealed random unit vectors."""
    rng = np.random.default_rng(13)
    matrix = vectors.normalise(rng.standard_normal((n, dims)).astype(np.float32))
    with factory() as db, db.begin():
        db.add(User(id=owner, owner_id=owner, display_name="Benchmark"))
    for start in range(0, n, INSERT_BATCH):
        with factory() as db, db.begin():
            for row in range(start, min(n, start + INSERT_BATCH)):
                item = MemoryItem(
                    id=uuid.uuid4(),
                    owner_id=owner,
                    kind="fact",
                    text=f"synthetic benchmark memory {row}",
                    status="active",
                    trust="owner_said",
                    source_refs=[f"user:{owner}"],
                )
                db.add(item)
                db.add(
                    MemoryVector(
                        owner_id=owner,
                        item_id=item.id,
                        model=model,
                        dims=dims,
                        vector=vectors.encode(matrix[row]),
                    )
                )
            vectors.bump(db, owner)
    return matrix


def _timed(fn: Callable[[], object]) -> float:
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


def run(
    factory: sessionmaker[Session],
    *,
    n: int,
    dims: int,
    queries: int = 200,
    changes: int = 50,
) -> Result:
    """Run the benchmark for one throwaway owner and delete it afterwards."""
    owner = uuid.uuid4()
    model = f"benchmark/{dims}"
    try:
        matrix = _populate(factory, owner, n, dims, model)
        ids: list[uuid.UUID]
        with factory() as db:
            first = vectors.VectorCache()
            before = _rss_mb()
            cold = _timed(lambda: first.loaded(db, owner, model))
            after = _rss_mb()
            ids, _, loaded = first.loaded(db, owner, model)
            rng = np.random.default_rng(7)
            timings: list[float] = []
            for _ in range(queries):
                q = vectors.normalise(rng.standard_normal((1, dims)).astype(np.float32))
                # Each query reads the generation first, as a real one does.
                timings.append(
                    _timed(partial(first.nearest, db, owner, model, q[0], 10))
                )
        warm = sorted(t * 1000 for t in timings)
        # Invalidation: two "workers" hold the matrix; forget or supersede
        # memories, then each must never return the old one.
        second = vectors.VectorCache()
        with factory() as db:
            second.loaded(db, owner, model)
        checks = failures = 0
        by_id = dict(zip(ids, range(len(ids)), strict=True))
        for step in range(changes):
            target = ids[(step * 7919) % len(ids)]
            with factory() as db, db.begin():
                if step % 2:
                    store.forget(db, owner, target, who="system:benchmark")
                else:
                    store.supersede(
                        db,
                        owner,
                        target,
                        gate.Proposed(kind="fact", text=f"replaced {step}"),
                        "owner",
                        who="system:benchmark",
                    )
            probe = matrix[by_id[target]]
            for cache in (first, second):
                with factory() as db:
                    got = [i for i, _ in cache.nearest(db, owner, model, probe, 10)]
                checks += 1
                failures += int(target in got)
        return Result(
            vectors=n,
            dims=dims,
            cold_load_s=round(cold, 3),
            warm_p50_ms=round(statistics.median(warm), 2),
            warm_p95_ms=round(warm[int(0.95 * (len(warm) - 1))], 2),
            matrix_mb=round(loaded.nbytes / 2**20, 1),
            rss_delta_mb=(
                round(after - before, 1) if before is not None and after else None
            ),
            invalidation_checks=checks,
            invalidation_failures=failures,
            ram_limit_mb=100.0 if dims <= 384 else 200.0,
        )
    finally:
        with factory() as db, db.begin():
            db.execute(delete(User).where(User.id == owner))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--vectors", type=int, default=50_000)
    parser.add_argument("--dims", type=int, default=384)
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--changes", type=int, default=50)
    args = parser.parse_args(argv)
    settings = Settings()
    if settings.encryption_keys is None or settings.name_hash_keys is None:
        parser.error("the sealing keys are not configured")
    sealed.configure(settings.keyring(), settings.name_hash_keyring())
    engine = create_engine(settings.migration_sqlalchemy_url())
    try:
        result = run(
            sessionmaker(engine),
            n=args.vectors,
            dims=args.dims,
            queries=args.queries,
            changes=args.changes,
        )
    finally:
        engine.dispose()
    print(json.dumps(asdict(result) | {"passed": result.passed}, indent=2))
    return 0 if result.passed else 1


if __name__ == "__main__":
    sys.exit(main())
