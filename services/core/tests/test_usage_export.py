"""Ledger reconciliation (#63): request ids on settled calls, daily export."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.fake import FakeProvider
from jarvis_agents.gateway import Gateway, Message, ModelRequest, ProviderError
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_core.auth.service import _issue_session
from jarvis_core.db.models import Device, LlmUsage, User, UserSettings
from jarvis_core.llm.routes import MAX_EXPORT_DAYS
from jarvis_core.llm.spend import DbSpendGuard, Limits, clean_request_id
from jarvis_core.settings import Settings

D = Decimal


@pytest.fixture
def factory(migrated_engine: Engine) -> Iterator[sessionmaker[Session]]:
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    yield sessionmaker(bind=migrated_engine, expire_on_commit=False)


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
        token = _issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _guard(factory: sessionmaker[Session]) -> DbSpendGuard:
    limits = Limits(daily_usd=D(5), monthly_usd=D(20))
    return DbSpendGuard(factory, limits, lambda *a: None)


def _request(owner: uuid.UUID) -> ModelRequest:
    return ModelRequest(
        owner_id=owner,
        role=Role.ROUTER,
        system="s",
        messages=[Message(role="user", content="plan my day")],
        max_tokens=200,
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- request ids -------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_settled_call_keeps_the_provider_request_id(
    factory: sessionmaker[Session], migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), FakeProvider(), _guard(factory))
    await gw.complete(_request(owner))
    with factory() as db:
        (row,) = db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner))
    assert (row.status, row.provider_request_id) == ("settled", "fake-1")


@pytest.mark.anyio
async def test_a_call_charged_at_its_hold_has_no_request_id(
    factory: sessionmaker[Session], migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    timeout = ProviderError("timed out", may_be_billed=True)
    gw = Gateway(
        RoleModels(models=DEFAULT_MODELS),
        FakeProvider(error=timeout),
        _guard(factory),
    )
    with pytest.raises(ProviderError):
        await gw.complete(_request(owner))
    with factory() as db:
        (row,) = db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner))
    assert row.status == "settled" and row.provider_request_id is None
    assert row.cost_usd == row.reserved_usd and row.output_tokens == 0


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        ("req_011CSHoEeqs5C35K2UUqR7Fy", True),
        ("fake-1", True),
        (None, False),
        ("", False),
        ("req 1", False),
        ("req_<script>", False),
        ("r" * 129, False),
        ("req_\n1", False),
    ],
)
def test_only_well_formed_request_ids_are_stored(value: str | None, kept: bool) -> None:
    assert clean_request_id(value) == (value if kept else None)


# --- daily export ------------------------------------------------------------------


def _row(
    db: Session,
    owner: uuid.UUID,
    at: datetime,
    *,
    model: str = "claude-sonnet-5-5",
    status: str = "settled",
    cost: str = "0.010000",
    tokens: tuple[int, int, int, int, int] = (100, 10, 0, 50, 20),
) -> None:
    inp, w5, w1, read, out = tokens
    db.add(
        LlmUsage(
            owner_id=owner,
            created_at=at,
            role="router",
            model=model,
            status=status,
            reserved_usd=D("0.05"),
            cost_usd=D(cost) if status == "settled" else None,
            input_tokens=inp,
            cache_write_5m_tokens=w5,
            cache_write_1h_tokens=w1,
            cache_read_tokens=read,
            output_tokens=out,
            provider_request_id="req_x" if status == "settled" else None,
        )
    )


def _export(
    client: TestClient, h: dict[str, str], start: str, end: str
) -> dict[str, Any]:
    r = client.get("/llm/usage/daily", headers=h, params={"from": start, "to": end})
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def test_export_totals_per_utc_day_and_model(
    client: TestClient,
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    a, h_a = _owner(migrated_engine, app_settings)
    b, h_b = _owner(migrated_engine, app_settings)
    with factory() as db, db.begin():
        _row(db, a, datetime(2026, 11, 24, 9, 0, tzinfo=UTC))
        _row(db, a, datetime(2026, 11, 24, 21, 0, tzinfo=UTC), cost="0.020000")
        _row(db, a, datetime(2026, 11, 24, 10, 0, tzinfo=UTC), model="claude-opus-5-5")
        # 23:30 in New York on the 24th is the 25th in UTC, as the Console counts
        _row(db, a, datetime(2026, 11, 25, 4, 30, tzinfo=UTC))
        # a timeout charged at its hold: no tokens
        _row(
            db,
            a,
            datetime(2026, 11, 25, 5, 0, tzinfo=UTC),
            cost="0.050000",
            tokens=(0, 0, 0, 0, 0),
        )
        _row(db, a, datetime(2026, 11, 25, 6, 0, tzinfo=UTC), status="released")
        _row(db, a, datetime(2026, 11, 25, 7, 0, tzinfo=UTC), status="reserved")
        _row(db, a, datetime(2026, 11, 26, 1, 0, tzinfo=UTC))  # outside the range
        _row(db, b, datetime(2026, 11, 24, 9, 0, tzinfo=UTC), cost="9.000000")

    body = _export(client, h_a, "2026-11-24", "2026-11-25")
    assert body["zone"] == "UTC"
    days = {(d["day"], d["model"]): d for d in body["days"]}
    assert list(days) == [
        ("2026-11-24", "claude-opus-5-5"),
        ("2026-11-24", "claude-sonnet-5-5"),
        ("2026-11-25", "claude-sonnet-5-5"),
    ]
    sonnet_24 = days[("2026-11-24", "claude-sonnet-5-5")]
    assert sonnet_24 == {
        "day": "2026-11-24",
        "model": "claude-sonnet-5-5",
        "calls": 2,
        "charged_at_hold": 0,
        "input_tokens": 200,
        "cache_write_5m_tokens": 20,
        "cache_write_1h_tokens": 0,
        "cache_read_tokens": 100,
        "output_tokens": 40,
        "cost_usd": "0.030000",
    }
    sonnet_25 = days[("2026-11-25", "claude-sonnet-5-5")]
    assert (sonnet_25["calls"], sonnet_25["charged_at_hold"]) == (2, 1)
    assert sonnet_25["cost_usd"] == "0.060000"  # released and reserved left out

    # Owner B sees only their own row; A's are never in it.
    other = _export(client, h_b, "2026-11-24", "2026-11-25")
    assert [(d["day"], d["cost_usd"]) for d in other["days"]] == [
        ("2026-11-24", "9.000000")
    ]
    assert _export(client, h_a, "2026-10-01", "2026-10-02")["days"] == []


def test_export_range_is_checked_and_capped(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _, h = _owner(migrated_engine, app_settings)
    first = date(2026, 1, 1)
    last_ok = date.fromordinal(first.toordinal() + MAX_EXPORT_DAYS - 1)
    too_far = date.fromordinal(first.toordinal() + MAX_EXPORT_DAYS)
    assert MAX_EXPORT_DAYS == 92
    _export(client, h, first.isoformat(), last_ok.isoformat())

    def status(**params: str) -> int:
        return client.get("/llm/usage/daily", headers=h, params=params).status_code

    assert status(**{"from": first.isoformat(), "to": too_far.isoformat()}) == 422
    assert status(**{"from": "2026-11-25", "to": "2026-11-24"}) == 422
    assert status(**{"from": "2026-11-25"}) == 422
    assert status(**{"from": "yesterday", "to": "2026-11-24"}) == 422


def test_export_needs_a_session(client: TestClient) -> None:
    r = client.get(
        "/llm/usage/daily", params={"from": "2026-11-24", "to": "2026-11-25"}
    )
    assert r.status_code == 401
