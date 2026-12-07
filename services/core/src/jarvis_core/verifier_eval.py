"""The verifier eval job (#62), on staging only.

The owner starts it (``POST /verifications/eval``, with a passkey step-up).
It runs inside the staging service, so the model key never leaves Railway,
and it refuses in every other environment, both when it is started and when
the job runs. Before it starts, the worst-case cost of every call must fit
in what's left of the owner's daily and monthly budgets.

The job runs the shared harness (:mod:`jarvis_verify.eval`) against both
verifier models through the normal gateway (DLP, spend guard, ledger) and
stores a report of counts, rates with Wilson 95% intervals, and costs read
from the ledger. A run is never retried: a job that finds its run already
started (a crash, a lapsed lease) marks it failed instead of paying twice.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import anyio.from_thread
from jarvis_verify import eval as harness
from jarvis_verify.verifier import ROLE_FOR
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.gateway import BudgetExceededError, Gateway
from jarvis_agents.roles import Role
from jarvis_core import audit, jobs
from jarvis_core.db.models import LlmUsage, VerifierEvalRun
from jarvis_core.llm.spend import Limits, current_spend
from jarvis_core.settings import Environment, Settings
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)

JOB_KIND = "verifier_eval"
ACTOR = "system:verifier_eval"
ALLOWED_ENVIRONMENTS = frozenset({Environment.STAGING})


def available(settings: Settings) -> bool:
    """Staging with developer tools on (#378). Anywhere else the eval is
    hidden in the app and refused here."""
    return settings.environment in ALLOWED_ENVIRONMENTS and settings.developer_tools


# A run queued this long never started (kill switch, no worker); a run
# running this long is past the harness's own 15-minute deadline. Either
# way it was stopped, and a new run may start.
STALE_AFTER = timedelta(hours=1)


class EvalRefusedError(Exception):
    """The eval can't start; ``code`` says why (an API error detail)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def _fail_stale(db: Session, owner_id: uuid.UUID) -> None:
    cutoff = func.now() - STALE_AFTER
    db.execute(
        update(VerifierEvalRun)
        .where(
            VerifierEvalRun.owner_id == owner_id,
            or_(
                and_(
                    VerifierEvalRun.status == "queued",
                    VerifierEvalRun.created_at < cutoff,
                ),
                and_(
                    VerifierEvalRun.status == "running",
                    VerifierEvalRun.started_at < cutoff,
                ),
            ),
        )
        .values(status="failed", failure="stale", finished_at=func.now())
    )


def start(
    db: Session,
    settings: Settings,
    gateway: Gateway[Any] | None,
    owner_id: uuid.UUID,
    actor: str,
) -> VerifierEvalRun:
    """Queue a run for ``owner_id`` (caller's transaction), or raise
    :class:`EvalRefusedError`."""
    if settings.environment not in ALLOWED_ENVIRONMENTS:
        raise EvalRefusedError("staging_only")
    if not settings.developer_tools:
        raise EvalRefusedError("developer_only")
    if gateway is None:
        raise EvalRefusedError("no_model")
    _fail_stale(db, owner_id)
    busy = db.scalar(
        select(VerifierEvalRun.id).where(
            VerifierEvalRun.owner_id == owner_id,
            VerifierEvalRun.status.in_(("queued", "running")),
        )
    )
    if busy is not None:
        raise EvalRefusedError("already_running")
    fixtures = harness.load_fixtures()
    estimate = harness.worst_case_usd(settings.role_models(), owner_id, fixtures)
    periods = current_spend(db, owner_id, Limits.from_settings(settings), _now())
    if any(estimate > p.remaining_usd for p in periods):
        raise EvalRefusedError("over_budget")
    run = VerifierEvalRun(
        owner_id=owner_id,
        status="queued",
        fixtures_version=fixtures.version,
        estimate_usd=estimate,
    )
    try:
        with db.begin_nested():
            db.add(run)
            db.flush()  # the one-active-run index refuses a second start
    except IntegrityError:
        raise EvalRefusedError("already_running") from None
    jobs.enqueue(db, owner_id=owner_id, kind=JOB_KIND, key=str(run.id))
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="verifier_eval.start",
        target=Ref.of("verifier_eval", run.id),
        details={"estimate_usd": str(estimate), "fixtures": fixtures.version},
    )
    return run


def _finish(
    factory: sessionmaker[Session],
    run_id: uuid.UUID,
    *,
    status: str,
    failure: str | None = None,
    report: dict[str, Any] | None = None,
    cost: Decimal | None = None,
) -> None:
    with factory() as db, db.begin():
        run = db.get(VerifierEvalRun, run_id, with_for_update=True)
        if run is None or run.status != "running":
            return  # already ended (stale, interrupted): never overwritten
        run.status = status
        run.failure = failure
        run.report = report
        run.cost_usd = cost
        run.finished_at = _now()
        audit.append(
            db,
            owner_id=run.owner_id,
            actor=ACTOR,
            action="verifier_eval.finish",
            target=Ref.of("verifier_eval", run.id),
            details={"status": status, "failure": failure, "cost_usd": str(cost)},
        )


def _ledger_cost(
    db: Session, owner_id: uuid.UUID, since: datetime, role: Role
) -> tuple[Decimal, int]:
    """Settled cost and calls for ``role`` since the run started."""
    total, calls = db.execute(
        select(func.coalesce(func.sum(LlmUsage.cost_usd), 0), func.count()).where(
            LlmUsage.owner_id == owner_id,
            LlmUsage.role == role.value,
            LlmUsage.status == "settled",
            LlmUsage.created_at >= since,
        )
    ).one()
    return Decimal(total or 0), int(calls)


def handler(gateway: Gateway[Any] | None, settings: Settings | None) -> jobs.Handler:
    """The job handler. It never raises, so the job queue never retries a
    run (a retry would pay for the calls again)."""

    def run(factory: sessionmaker[Session], job: jobs.Claimed) -> str | None:
        run_id = uuid.UUID(job.key)
        with factory() as db, db.begin():
            row = db.get(VerifierEvalRun, run_id, with_for_update=True)
            if row is None or row.owner_id != job.owner_id:
                return "missing"
            if row.status != "queued":  # started before: never run twice
                status = row.status
            else:
                status = None
                row.status = "running"
                row.started_at = _now()
            started = row.started_at or _now()
        if status is not None:
            if status == "running":
                _finish(factory, run_id, status="failed", failure="interrupted")
            return "skipped"
        if settings is None or not available(settings):
            _finish(factory, run_id, status="failed", failure="staging_only")
            return "refused"
        if gateway is None:
            _finish(factory, run_id, status="failed", failure="no_model")
            return "refused"
        fixtures = harness.load_fixtures()
        try:
            outcomes = anyio.from_thread.run(
                lambda: harness.run(gateway, job.owner_id, fixtures)
            )
        except BudgetExceededError:
            failure: str | None = "budget"
        except TimeoutError:
            failure = "deadline"
        except Exception as exc:
            logger.warning("verifier eval failed", extra={"error": type(exc).__name__})
            failure = type(exc).__name__[:64]
        else:
            failure = None
        with factory() as db:
            costs = {
                s: _ledger_cost(db, job.owner_id, started, ROLE_FOR[s])
                for s in harness.TIERS
            }
        total = sum((c for c, _ in costs.values()), Decimal(0))
        if failure is not None:
            _finish(factory, run_id, status="failed", failure=failure, cost=total)
            return "failed"
        report: dict[str, Any] = {
            "fixtures_version": fixtures.version,
            "tiers": harness.summarize(outcomes, settings.role_models()),
        }
        eval_cost = Decimal(0)
        for s, (cost, calls) in costs.items():
            tier = report["tiers"][s.value]
            eval_cost += Decimal(tier["cost_usd"])
            # For reconciliation: everything the ledger holds for the role
            # since the run started, including any other desk checks.
            tier["ledger_cost_usd"] = str(cost)
            tier["ledger_calls"] = calls
            tier["ledger_matches"] = calls == tier["results"]
        _finish(factory, run_id, status="done", report=report, cost=eval_cost)
        return "done"

    return run
