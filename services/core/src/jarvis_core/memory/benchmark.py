"""The D2 vector benchmark (Phase 13 slice 13.1b, ``phase-13.md``, ADR 0046).

Pass/fail for D2 option (a), sealed vectors searched in process memory, on
synthetic data for one throwaway owner::

    python -m jarvis_core.memory.benchmark --vectors 50000 --dims 384

Limits (from the phase plan):

- cold load (read and decrypt every vector of one owner): <= 2 s;
- warm query p95: <= 50 ms;
- resident memory for the owner's matrix, at its peak over a cold load and
  a reload: <= 100 MB at 384 dims, <= 200 MB at 768;
- a reload after a change: <= 2 s (as a cold load);
- after a forget or a supersede, the next query in every worker never
  returns the old memory: 100%.

Needs the core's database settings and sealing keys (as ``migrate``). It
writes one synthetic owner (random vectors, made-up text), measures, and
deletes the owner again. Nothing real is read. Because it writes, it runs
only with ``--local-test-db`` against a database whose name says test or
bench, on a local host (exact names, ``*.test``, ``*.localhost``, or one
named with ``--allow-host``), and never in a deployed environment. Exit
code 0 on pass, 1 on fail, 2 when refused.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from functools import partial

import numpy as np
from sqlalchemy import create_engine, delete
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.db import sealed
from jarvis_core.db.models import MemoryItem, MemoryVector, User
from jarvis_core.memory import gate, store, vectors
from jarvis_core.settings import Settings

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
COLD_LIMIT_S = 2.0
WARM_P95_LIMIT_MS = 50.0
INSERT_BATCH = 1000


@dataclass(frozen=True)
class Result:
    vectors: int
    dims: int
    cold_load_s: float
    reload_s: float
    warm_p50_ms: float
    warm_p95_ms: float
    matrix_mb: float
    rss_delta_mb: float | None
    peak_rss_delta_mb: float | None
    invalidation_checks: int
    invalidation_failures: int
    ram_limit_mb: float

    @property
    def passed(self) -> bool:
        ram = next(
            v
            for v in (self.peak_rss_delta_mb, self.rss_delta_mb, self.matrix_mb)
            if v is not None
        )
        return (
            self.cold_load_s <= COLD_LIMIT_S
            and self.reload_s <= COLD_LIMIT_S
            and self.warm_p95_ms <= WARM_P95_LIMIT_MS
            and ram <= self.ram_limit_mb
            and self.invalidation_failures == 0
        )


def _status_mb(field: str) -> float | None:
    """A memory figure of this process from /proc (Linux), else None."""
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith(f"{field}:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        return None
    return None


def _rss_mb() -> float | None:
    return _status_mb("VmRSS")


def _reset_peak() -> bool:
    """Reset the peak-RSS mark (Linux ``clear_refs``); False if unsupported."""
    try:
        with open("/proc/self/clear_refs", "w", encoding="ascii") as refs:
            refs.write("5")
    except OSError:
        return False
    return True


def check_target(
    url: str, *, deployed: bool, allow_hosts: Iterable[str] = ()
) -> str | None:
    """Why the benchmark must not write to this database, or None if it
    may: never deployed; the database named for tests; the host exactly
    local (``localhost``, ``127.0.0.1``, ``::1``), under the reserved
    ``.test`` or ``.localhost`` names, or named exactly in ``allow_hosts``
    (``--allow-host``, e.g. a dev container's database)."""
    if deployed:
        return "refusing: this is a deployed environment"
    target = make_url(url)
    name = (target.database or "").lower()
    host = (target.host or "localhost").lower()
    if "test" not in name and "bench" not in name:
        return f"refusing: database {name!r} is not named for tests"
    allowed = {h.lower() for h in allow_hosts}
    if not (
        host in LOCAL_HOSTS or host in allowed or host.endswith((".test", ".localhost"))
    ):
        return f"refusing: host {host!r} is not local (see --allow-host)"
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
            peak_known = _reset_peak()
            before = _rss_mb()
            cold = _timed(lambda: first.loaded(db, owner, model))
            after = _rss_mb()
            ids = first.loaded(db, owner, model)[0]
            matrix_mb = first.nbytes / 2**20
            rng = np.random.default_rng(7)
            timings: list[float] = []
            for _ in range(queries):
                q = vectors.normalise(rng.standard_normal((1, dims)).astype(np.float32))
                # Each query reads the generation first, as a real one does.
                timings.append(
                    _timed(partial(first.nearest, db, owner, model, q[0], 10))
                )
        warm = sorted(t * 1000 for t in timings)
        # A reload after a change, with the stale matrix in the cache: the
        # peak must stay near one matrix, not two. (Hold no reference to the
        # old matrix here, as a request doesn't between queries.)
        with factory() as db, db.begin():
            store.supersede(
                db,
                owner,
                ids[-1],
                gate.Proposed(kind="fact", text="replaced for the reload"),
                "owner",
                who="system:benchmark",
            )
        with factory() as db:
            reload = _timed(lambda: first.loaded(db, owner, model))
        peak = _status_mb("VmHWM") if peak_known else None
        # Invalidation: two "workers" hold the matrix; forget or supersede
        # memories, then each must never return the old one.
        second = vectors.VectorCache()
        with factory() as db:
            second.loaded(db, owner, model)
        checks = failures = 0
        by_id = dict(zip(ids, range(len(ids)), strict=True))
        for step in range(changes):
            target = ids[(step * 7919) % (len(ids) - 1)]  # ids[-1] is gone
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
            reload_s=round(reload, 3),
            warm_p50_ms=round(statistics.median(warm), 2),
            warm_p95_ms=round(warm[int(0.95 * (len(warm) - 1))], 2),
            matrix_mb=round(matrix_mb, 1),
            rss_delta_mb=(
                round(after - before, 1) if before is not None and after else None
            ),
            peak_rss_delta_mb=(
                round(peak - before, 1) if peak is not None and before else None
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
    parser.add_argument(
        "--local-test-db",
        action="store_true",
        help="confirm the target is a local test database (the run writes to it)",
    )
    parser.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="a database host to accept by its exact name (repeatable)",
    )
    args = parser.parse_args(argv)
    settings = Settings()
    url = settings.migration_sqlalchemy_url()
    refusal = check_target(
        url, deployed=settings.is_deployed(), allow_hosts=args.allow_host
    )
    if not args.local_test_db:
        refusal = refusal or "refusing: pass --local-test-db (the run writes)"
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    if settings.encryption_keys is None or settings.name_hash_keys is None:
        parser.error("the sealing keys are not configured")
    sealed.configure(settings.keyring(), settings.name_hash_keyring())
    engine = create_engine(url)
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
