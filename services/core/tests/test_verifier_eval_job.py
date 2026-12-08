"""Verifier eval job and API (#62): staging only, step-up, budget pre-check,
never run twice, report and costs from the ledger."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import anyio
import anyio.to_thread
import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_core import daily, jobs, verifier_eval
from jarvis_core.db.models import (
    AuditLogEntry,
    Device,
    Job,
    LlmUsage,
    User,
    UserSettings,
    VerifierEvalRun,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Environment, Settings


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    with migrated_engine.begin() as conn:
        for table in ("jobs", "llm_budget_alerts", "llm_usage", "verifier_eval_runs"):
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


@pytest.fixture
def allow_here(
    monkeypatch: pytest.MonkeyPatch, app_settings: Settings
) -> Iterator[None]:
    """Let the eval run in the test environment (it is staging-only), with
    developer tools on."""
    monkeypatch.setattr(
        verifier_eval,
        "ALLOWED_ENVIRONMENTS",
        frozenset({Environment.STAGING, Environment.TEST}),
    )
    monkeypatch.setattr(app_settings, "developer_tools", True)
    yield


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, kill_switch=False))
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _install(
    client: TestClient, factory: sessionmaker[Session], daily_usd: str = "5"
) -> FakeProvider:
    provider = FakeProvider(responder=StepScript())  # supports every claim
    guard = DbSpendGuard(
        factory,
        Limits(daily_usd=Decimal(daily_usd), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    app: Any = client.app
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def _work(client: TestClient, factory: sessionmaker[Session]) -> None:
    app: Any = client.app
    handlers = daily.handlers(app.state.gateway, app.state.settings)
    anyio.run(anyio.to_thread.run_sync, lambda: jobs.run_due(factory, handlers))


def test_refused_outside_staging(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    provider = _install(client, factory)
    _, h = _owner(migrated_engine, app_settings)
    r = client.post("/verifications/eval", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "staging_only")
    assert provider.calls == []
    with factory() as db:
        assert db.scalars(select(VerifierEvalRun)).all() == []


def test_needs_a_recent_passkey_and_a_session(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    _install(client, factory)
    owner, h = _owner(migrated_engine, app_settings)
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET authenticated_at = now() - interval '1 hour'"
                " WHERE owner_id = :o"
            ),
            {"o": owner},
        )
    r = client.post("/verifications/eval", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "step_up_required")
    assert client.post("/verifications/eval").status_code == 401
    assert client.get("/verifications/eval/latest").status_code == 401


def test_refused_without_a_model_or_over_budget(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    app: Any = client.app
    app.state.gateway = None
    r = client.post("/verifications/eval", headers=h)
    assert (r.status_code, r.json()["detail"]) == (503, "no_model")
    provider = _install(client, factory)
    with factory() as db, db.begin():  # today's spend: $4.95 of the $5 cap
        db.add(
            LlmUsage(
                owner_id=owner,
                role="ceo",
                model="claude-opus-5-5",
                status="settled",
                reserved_usd=Decimal("4.95"),
                cost_usd=Decimal("4.95"),
            )
        )
    r = client.post("/verifications/eval", headers=h)
    assert (r.status_code, r.json()["detail"]) == (409, "over_budget")
    assert provider.calls == []


def test_a_run_judges_every_fixture_on_both_models_and_reports(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    provider = _install(client, factory)
    owner, h = _owner(migrated_engine, app_settings)
    _, other = _owner(migrated_engine, app_settings)
    r = client.post("/verifications/eval", headers=h)
    assert r.status_code == 202, r.text
    queued = r.json()
    assert queued["status"] == "queued"
    assert Decimal("0") < Decimal(queued["estimate_usd"]) < Decimal("5")
    again = client.post("/verifications/eval", headers=h)
    assert (again.status_code, again.json()["detail"]) == (409, "already_running")

    _work(client, factory)
    assert len(provider.calls) == 60
    assert {c.model for c in provider.calls} == {
        DEFAULT_MODELS[Role.VERIFIER],
        DEFAULT_MODELS[Role.VERIFIER_HIGH_STAKES],
    }
    run = client.get("/verifications/eval/latest", headers=h).json()
    assert run["id"] == queued["id"] and run["status"] == "done", run
    tiers = run["report"]["tiers"]
    assert set(tiers) == {"routine", "high"}
    for tier in tiers.values():
        # The fake verifier supports everything: no catches, no false alarms.
        assert tier["catch"]["n"] == 20 and tier["catch"]["hits"] == 0
        assert tier["catch"]["ci95"] == [0.0, 0.1611]
        assert tier["false_alarm"] == {
            "hits": 0,
            "n": 15,
            "rate": 0.0,
            "ci95": [0.0, 0.2039],
        }
        assert set(tier["catch_by_error"]) == {
            "wrong_date",
            "unsupported",
            "missing_source",
            "wrong_source",
            "scope_creep",
        }
        assert tier["ledger_calls"] == 30 and tier["ledger_matches"] is True
        assert Decimal(tier["cost_usd"]) == Decimal(tier["ledger_cost_usd"]) > 0
        assert tier["results"] == 30 and tier["complete"] is True
    total = sum(Decimal(t["cost_usd"]) for t in tiers.values())
    assert Decimal(run["cost_usd"]) == total
    assert Decimal(run["cost_usd"]) <= Decimal(run["estimate_usd"])
    # Per owner: someone else sees nothing.
    assert client.get("/verifications/eval/latest", headers=other).json() is None
    with factory() as db:
        actions = [
            e.action
            for e in db.scalars(
                select(AuditLogEntry)
                .where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action.like("verifier_eval.%"),
                )
                .order_by(AuditLogEntry.seq)
            )
        ]
    assert actions == ["verifier_eval.start", "verifier_eval.finish"]


def test_a_run_is_never_run_twice(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    provider = _install(client, factory)
    _, h = _owner(migrated_engine, app_settings)
    run_id = client.post("/verifications/eval", headers=h).json()["id"]
    with factory() as db, db.begin():  # as if a crashed worker had started it
        db.execute(
            update(VerifierEvalRun)
            .where(VerifierEvalRun.id == uuid.UUID(run_id))
            .values(status="running")
        )
    _work(client, factory)
    assert provider.calls == []
    run = client.get("/verifications/eval/latest", headers=h).json()
    assert (run["status"], run["failure"]) == ("failed", "interrupted")
    with factory() as db:
        (job,) = db.scalars(select(Job).where(Job.kind == "verifier_eval")).all()
        assert (job.status, job.outcome) == ("done", "skipped")


def test_the_job_itself_refuses_outside_staging(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _install(client, factory)
    _, h = _owner(migrated_engine, app_settings)
    monkeypatch.setattr(
        verifier_eval,
        "ALLOWED_ENVIRONMENTS",
        frozenset({Environment.STAGING, Environment.TEST}),
    )
    monkeypatch.setattr(app_settings, "developer_tools", True)
    assert client.post("/verifications/eval", headers=h).status_code == 202
    monkeypatch.setattr(
        verifier_eval, "ALLOWED_ENVIRONMENTS", frozenset({Environment.STAGING})
    )
    _work(client, factory)
    assert provider.calls == []
    run = client.get("/verifications/eval/latest", headers=h).json()
    assert (run["status"], run["failure"]) == ("failed", "staging_only")


def test_only_staging_is_allowed() -> None:
    assert frozenset({Environment.STAGING}) == verifier_eval.ALLOWED_ENVIRONMENTS


@pytest.mark.parametrize(
    ("environment", "developer", "shown"),
    [
        (Environment.STAGING, True, True),  # control
        (Environment.STAGING, False, False),
        (Environment.PRODUCTION, True, False),
        (Environment.LOCAL, True, False),
    ],
)
def test_the_eval_needs_staging_and_developer_tools(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    environment: Environment,
    developer: bool,
    shown: bool,
) -> None:
    """#378: hidden from the owner, and refused, unless both are set."""
    _install(client, factory)
    _, h = _owner(migrated_engine, app_settings)
    monkeypatch.setattr(app_settings, "environment", environment)
    monkeypatch.setattr(app_settings, "developer_tools", developer)
    r = client.get("/verifications/eval/available", headers=h)
    assert r.status_code == 200 and r.json() == {"available": shown}
    started = client.post("/verifications/eval", headers=h)
    if shown:
        assert started.status_code == 202, started.text
    else:
        code = (
            "developer_only" if environment is Environment.STAGING else "staging_only"
        )
        assert (started.status_code, started.json()["detail"]) == (403, code)


def test_whether_the_eval_shows_needs_a_session(client: TestClient) -> None:
    assert client.get("/verifications/eval/available").status_code == 401


def test_a_budget_refusal_mid_run_is_recorded_as_budget(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    # The pre-check passes on the app's caps; the gateway's guard runs out.
    provider = _install(client, factory, daily_usd="0.03")
    _, h = _owner(migrated_engine, app_settings)
    assert client.post("/verifications/eval", headers=h).status_code == 202
    _work(client, factory)
    run = client.get("/verifications/eval/latest", headers=h).json()
    assert (run["status"], run["failure"]) == ("failed", "budget")
    assert len(provider.calls) < 60


def test_two_starts_at_once_queue_one_run(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    """Both pass the "already running" check before either commits; the
    one-active-run index lets only one through."""
    import threading

    app: Any = client.app
    _install(client, factory)
    owner, _ = _owner(migrated_engine, app_settings)
    first = factory()
    first.begin()
    verifier_eval.start(first, app_settings, app.state.gateway, owner, "owner")
    outcome: dict[str, str] = {}

    def second() -> None:
        with factory() as db, db.begin():
            try:
                verifier_eval.start(db, app_settings, app.state.gateway, owner, "owner")
                outcome["r"] = "queued"
            except verifier_eval.EvalRefusedError as exc:
                outcome["r"] = exc.code

    t = threading.Thread(target=second)
    t.start()
    t.join(1.0)
    assert t.is_alive(), "the second start waits on the first's row"
    first.commit()
    first.close()
    t.join(10)
    assert outcome["r"] == "already_running"
    with factory() as db:
        runs = db.scalars(
            select(VerifierEvalRun).where(VerifierEvalRun.owner_id == owner)
        ).all()
        assert len(runs) == 1
        assert len(db.scalars(select(Job).where(Job.owner_id == owner)).all()) == 1


def test_the_monthly_budget_is_checked_too(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    from datetime import UTC, datetime, timedelta

    provider = _install(client, factory)
    owner, h = _owner(migrated_engine, app_settings)
    now = datetime.now(UTC)
    earlier = now - timedelta(days=1) if now.day > 2 else now  # still this month
    with factory() as db, db.begin():
        db.add(
            LlmUsage(
                owner_id=owner,
                created_at=earlier,
                role="ceo",
                model="claude-opus-5-5",
                status="settled",
                reserved_usd=Decimal("19.5"),
                cost_usd=Decimal("19.5"),
            )
        )
    r = client.post("/verifications/eval", headers=h)
    assert (r.status_code, r.json()["detail"]) == (409, "over_budget")
    assert provider.calls == []


def test_a_stopped_run_is_never_overwritten(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
    allow_here: None,
) -> None:
    provider = _install(client, factory)
    _, h = _owner(migrated_engine, app_settings)
    run_id = client.post("/verifications/eval", headers=h).json()["id"]
    with factory() as db, db.begin():  # marked stale before its job ran
        db.execute(
            update(VerifierEvalRun)
            .where(VerifierEvalRun.id == uuid.UUID(run_id))
            .values(status="failed", failure="stale")
        )
    _work(client, factory)
    assert provider.calls == []
    run = client.get("/verifications/eval/latest", headers=h).json()
    assert (run["status"], run["failure"]) == ("failed", "stale")
