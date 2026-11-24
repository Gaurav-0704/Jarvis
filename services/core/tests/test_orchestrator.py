"""Chat with the router (#50): replies, hand-offs, kill switch, budget, errors."""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider
from jarvis_agents.gateway import Gateway, ProviderError
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import orchestrator
from jarvis_core.auth.service import _issue_session
from jarvis_core.db.models import (
    AuditLogEntry,
    Device,
    LlmUsage,
    Message,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

CARD = "4111" + " 1111" * 3  # Luhn-valid test card, built at runtime


def _owner(
    engine: Engine,
    settings: Settings,
    *,
    kill_switch: bool = False,
    name: str = "Friday",
) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, assistant_name=name, kill_switch=kill_switch))
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = _issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _decision(**kw: str) -> str:
    base = {
        "route": "reply",
        "reply": "Hello! How can I help?",
        "task_title": "",
        "scope": "",
    }
    base.update(kw)
    return json.dumps(base)


class NoPush:
    def __call__(self, *args: Any) -> None:
        return None


def _install(
    client: TestClient, provider: FakeProvider, daily: str = "5"
) -> FakeProvider:
    app: Any = client.app
    with app.state.engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    guard = DbSpendGuard(
        app.state.session_factory,
        Limits(daily_usd=Decimal(daily), monthly_usd=Decimal(20)),
        NoPush(),
    )
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def _post(
    client: TestClient, headers: dict[str, str], body: str, task: str = ""
) -> Any:
    path = f"/tasks/{task}/messages" if task else "/chat/messages"
    r = client.post(path, headers=headers, json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()["messages"]


def _audit(engine: Engine, owner: uuid.UUID, action: str) -> list[AuditLogEntry]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(AuditLogEntry).where(
                    AuditLogEntry.owner_id == owner, AuditLogEntry.action == action
                )
            ).all()
        )


def test_reply_route(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    provider = _install(client, FakeProvider(script=[_decision()]))
    owner, h = _owner(migrated_engine, app_settings)
    mine, reply = _post(client, h, "hi there")
    assert (mine["role"], reply["role"]) == ("user", "assistant")
    assert reply["body"] == "Hello! How can I help?"
    assert "Friday" in provider.calls[0].system
    (entry,) = _audit(migrated_engine, owner, "agent.route")
    assert entry.actor == "agent:router"
    assert entry.details["route"] == "reply"
    assert "hi there" not in json.dumps(entry.details)
    with Session(migrated_engine) as db:
        (row,) = db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner)).all()
    assert row.status == "settled" and row.role == "router"


def test_handoff_starts_a_scoped_task(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo",
                    reply="I've started on that.",
                    task_title="Maya's gift",
                    scope="Remind me to buy Maya's gift before Friday.",
                )
            ]
        ),
    )
    owner, h = _owner(migrated_engine, app_settings)
    mine, reply = _post(client, h, "remind me to get Maya's gift before friday")
    assert reply["role"] == "assistant" and reply["task_id"] is None
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
        notes = db.scalars(select(Message).where(Message.task_id == task.id)).all()
    assert task.title == "Maya's gift"
    assert task.scope == "Remind me to buy Maya's gift before Friday."
    assert str(task.origin_message_id) == mine["id"]
    assert [n.role for n in notes] == ["system"]
    (entry,) = _audit(migrated_engine, owner, "agent.route")
    assert entry.details["task"] == f"task:{task.id}"


def test_handoff_inside_a_task_keeps_its_scope(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo",
                    reply="Noted.",
                    task_title="Something else",
                    scope="Also book a flight.",
                )
            ]
        ),
    )
    owner, h = _owner(migrated_engine, app_settings)
    task_id = client.post("/tasks", headers=h, json={"title": "Gift"}).json()["id"]
    _, reply = _post(client, h, "and book a flight", task=task_id)
    assert reply["task_id"] == task_id
    with Session(migrated_engine) as db:
        tasks = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    assert [t.title for t in tasks] == ["Gift"]
    assert tasks[0].scope is None  # not widened by the router


def test_kill_switch_means_no_model_call(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    provider = _install(client, FakeProvider(script=[_decision()]))
    _, h = _owner(migrated_engine, app_settings, kill_switch=True)
    _, note = _post(client, h, "hello")
    assert note == {**note, "role": "system", "body": orchestrator.PAUSED}
    assert provider.calls == []


def test_budget_reached_means_no_model_call(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    provider = _install(client, FakeProvider(script=[_decision()]), daily="0")
    _, h = _owner(migrated_engine, app_settings)
    _, note = _post(client, h, "hello")
    assert (note["role"], note["body"]) == ("system", orchestrator.BUDGET_REACHED)
    assert provider.calls == []


def test_provider_failure_keeps_the_message(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _install(client, FakeProvider(error=ProviderError("HTTP 529", may_be_billed=False)))
    owner, h = _owner(migrated_engine, app_settings)
    mine, note = _post(client, h, "hello")
    assert note["body"] == orchestrator.MODEL_UNAVAILABLE
    listed = client.get("/chat/messages", headers=h).json()["items"]
    assert {m["id"] for m in listed} >= {mine["id"], note["id"]}
    assert _audit(migrated_engine, owner, "agent.route") == []


@pytest.mark.parametrize(
    "output", ["not json", _decision(route="execute"), _decision(reply="")]
)
def test_bad_router_output_is_not_used(
    client: TestClient, migrated_engine: Engine, app_settings: Settings, output: str
) -> None:
    _install(client, FakeProvider(script=[output]))
    owner, h = _owner(migrated_engine, app_settings)
    _, note = _post(client, h, "hello")
    assert (note["role"], note["body"]) == ("system", orchestrator.NOT_UNDERSTOOD)
    with Session(migrated_engine) as db:
        assert db.scalars(select(Task).where(Task.owner_id == owner)).all() == []


def test_model_sees_redacted_text_and_only_own_thread(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    provider = _install(client, FakeProvider(script=[_decision(), _decision()]))
    _, other = _owner(migrated_engine, app_settings)
    _post(client, other, "owner B secret plan")
    _, h = _owner(migrated_engine, app_settings)
    _post(client, h, f"my card is {CARD}")
    sent = "".join(m.content for m in provider.calls[-1].messages)
    assert "4111" not in sent
    assert "owner B" not in sent


def test_no_message_text_in_logs(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _install(client, FakeProvider(script=["not json"]))
    _, h = _owner(migrated_engine, app_settings)
    with caplog.at_level(logging.DEBUG):
        _post(client, h, "dentist appointment on friday")
    for rec in caplog.records:
        assert "dentist" not in rec.getMessage() + repr(vars(rec))


def test_not_connected_without_a_gateway(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    app: Any = client.app
    app.state.gateway = None
    _, h = _owner(migrated_engine, app_settings)
    _, note = _post(client, h, "hello")
    assert note["body"] == orchestrator.NOT_CONNECTED


def test_app_builds_no_gateway_without_a_key(app_settings: Settings) -> None:
    from jarvis_core.app import create_app

    app = create_app(app_settings)
    assert app.state.gateway is None
    app.state.engine.dispose()


def test_timestamps_order_the_turn(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo", reply="On it.", task_title="T", scope="S"
                )
            ]
        ),
    )
    _, h = _owner(migrated_engine, app_settings)
    rows = _post(client, h, "do the thing")
    stamps = [datetime.fromisoformat(m["created_at"]) for m in rows]
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)
    assert all(s.tzinfo is not None and s <= datetime.now(UTC) for s in stamps)
