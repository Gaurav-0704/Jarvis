"""Chat with the router (#50): replies, hand-offs, kill switch, budget, errors."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import anyio
import anyio.to_thread
import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider
from jarvis_agents.gateway import Gateway, ProviderCall, ProviderError, ProviderResult
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import audit, orchestrator
from jarvis_core.auth.service import Principal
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
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _decision(**kw: Any) -> str:
    base: dict[str, Any] = {
        "route": "reply",
        "reply": "Hello! How can I help?",
        "task_title": "",
        "scope": "",
        "kinds": [],
        "people": [],
    }
    base.update(kw)
    if base["route"] == "personal_ceo" and "kinds" not in kw:
        base["kinds"] = ["reminder", "commitment", "checklist", "note", "want", "date"]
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
        notes = db.scalars(
            select(Message)
            .where(Message.task_id == task.id)
            .order_by(Message.created_at, Message.id)
        ).all()
    assert task.title == "Maya's gift"
    assert task.scope == "Remind me to buy Maya's gift before Friday."
    assert str(task.origin_message_id) == mine["id"]
    # The router's part: the note that opens the task's thread. The Personal
    # CEO's turn after it is covered in test_personal.py.
    assert (notes[0].role, notes[0].body) == (
        "system",
        "Task started. Scope: Remind me to buy Maya's gift before Friday.",
    )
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
    assert "my card is" in sent  # positive control: the owner's turn was sent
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
    # Positive control: the app's own records reach caplog in this test.
    assert any(r.getMessage() == "router output refused" for r in caplog.records)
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


# --- cancellation and concurrency -------------------------------------------------


class SlowProvider(FakeProvider):
    """Answers after ``delay`` seconds; ``delay=None`` never answers."""

    def __init__(self, delay: float | None, **kw: Any) -> None:
        super().__init__(**kw)
        self.delay = delay

    async def complete(self, call: ProviderCall) -> ProviderResult:
        if self.delay is None:
            self.calls.append(call)
            await anyio.sleep_forever()
            raise AssertionError  # pragma: no cover
        await anyio.sleep(self.delay)
        return await super().complete(call)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_cancelled_turn_settles_the_hold_at_worst_case(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The chat turn is cancelled mid model call (client gone, shutdown):
    the ledger row is settled at the reserved worst case, not left open,
    and the owner's message stays saved."""
    provider = _install(client, SlowProvider(None))
    app: Any = client.app
    gateway = app.state.gateway
    owner, _ = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db:
        mine = Message(owner_id=owner, role="user", body="plan my week")
        db.add(mine)
        db.commit()
        mine_id = mine.id
        principal = Principal(
            user_id=owner,
            device_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            authenticated_at=datetime.now(UTC),
        )

        def turn() -> None:
            orchestrator.respond(
                db,
                principal,
                task_id=None,
                user_message=mine,
                gateway=gateway,
                now=datetime.now(UTC),
            )

        # The route runs in a worker thread and calls the model on the event
        # loop, as the sync chat endpoint does.
        with anyio.move_on_after(0.5) as scope:
            await anyio.to_thread.run_sync(turn)
        assert scope.cancelled_caught
        db.rollback()
    assert provider.calls  # the call was in flight when it was cancelled
    with Session(migrated_engine) as db:
        (row,) = db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner)).all()
        assert row.status == "settled"
        assert row.cost_usd == row.reserved_usd > 0
        assert db.get(Message, mine_id) is not None
    assert _audit(migrated_engine, owner, "agent.route") == []


def _post_many(
    client: TestClient, posts: list[tuple[dict[str, str], str]]
) -> tuple[list[Any], float]:
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(posts)) as pool:
        futures = [
            pool.submit(
                client.post,
                "/chat/messages",
                headers=h,
                json={"body": body},
            )
            for h, body in posts
        ]
        results = [f.result(timeout=30) for f in futures]
    return results, time.monotonic() - started


@pytest.mark.parametrize("same_owner", [True, False], ids=["one-owner", "5-owners"])
def test_five_concurrent_chats_neither_deadlock_nor_serialise(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    same_owner: bool,
) -> None:
    """Five chat requests at once, each with a 1 s model call. None hangs,
    every hold settles, every audit chain verifies, and the model calls run
    in parallel (no lock is held across a model call)."""
    delay = 1.0
    provider = _install(
        client, SlowProvider(delay, script=[_decision() for _ in range(5)])
    )
    if same_owner:
        owner, h = _owner(migrated_engine, app_settings)
        owners, posts = [owner], [(h, f"message {i}") for i in range(5)]
    else:
        made = [_owner(migrated_engine, app_settings) for _ in range(5)]
        owners = [o for o, _ in made]
        posts = [(h, f"message {i}") for i, (_, h) in enumerate(made)]

    results, elapsed = _post_many(client, posts)

    assert [r.status_code for r in results] == [201] * 5
    assert all(r.json()["messages"][1]["role"] == "assistant" for r in results)
    assert len(provider.calls) == 5
    assert elapsed < 5 * delay * 0.8, f"calls ran one after another ({elapsed:.1f}s)"
    with Session(migrated_engine) as db:
        rows = db.scalars(select(LlmUsage).where(LlmUsage.owner_id.in_(owners))).all()
        assert [r.status for r in rows] == ["settled"] * 5
        for o in owners:
            assert audit.verify(db, o).ok


# --- no pretend abilities (#81) ----------------------------------------------------


def test_a_calendar_question_starts_a_task_that_says_what_it_cant_see(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The click-through: "What is my week schedule?" said it was pulling up
    the schedule. Since #618 the Personal CEO answers from the app's own data,
    so a task starts; the model's claim is never shown (code writes the
    hand-off), and it says the owner's Google Calendar isn't connected."""
    from jarvis_agents.router import CALENDAR_NOTE, HANDOFF_REPLY

    claim = "I'm pulling up your schedule for this week."
    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo",
                    reply=claim,
                    task_title="Week schedule",
                    scope="Show the owner's schedule for this week.",
                    needs=["calendar"],
                )
            ]
        ),
    )
    owner, h = _owner(migrated_engine, app_settings)
    _, reply = _post(client, h, "What is my week schedule?")
    assert reply["body"] == HANDOFF_REPLY.format(title="Week schedule") + CALENDAR_NOTE
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
        bodies = [
            m.body for m in db.scalars(select(Message).where(Message.owner_id == owner))
        ]
    assert task.ceo == "personal"
    assert not any(claim in b for b in bodies)
    (entry,) = _audit(migrated_engine, owner, "agent.route")
    assert entry.details["route"] == "personal_ceo" and "needs" not in entry.details


def test_a_general_question_is_answered_and_labelled(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#616: answered in the thread, labelled general knowledge, no task;
    the router is given the clock in the owner's zone."""
    from jarvis_agents.router import GENERAL_NOTE

    provider = _install(
        client,
        FakeProvider(script=[_decision(route="answer", reply="Canberra.")]),
    )
    owner, h = _owner(migrated_engine, app_settings)
    _, reply = _post(client, h, "What is the capital of Australia?")
    assert reply["body"] == f"Canberra.\n\n{GENERAL_NOTE}"
    assert "It is now" in provider.calls[0].system
    with Session(migrated_engine) as db:
        assert db.scalars(select(Task).where(Task.owner_id == owner)).all() == []
    (entry,) = _audit(migrated_engine, owner, "agent.route")
    assert (entry.details["route"], entry.details["general"]) == ("reply", True)


def test_a_general_answer_about_someone_on_the_owners_cards_is_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#639: code looks the owner's People names up by hash in the question
    (lowercase too) and won't let a general answer about one of them stand.
    Another owner's same-named card doesn't count (rule 10)."""
    from jarvis_agents.router import GENERAL_NOTE
    from jarvis_core import orchestrator, people

    _install(
        client,
        FakeProvider(
            script=[_decision(route="answer", reply="Yes, she loves coffee.")] * 2
        ),
    )
    owner, h = _owner(migrated_engine, app_settings)
    other, _ = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        people.person_for(db, owner, "Niha", known=True)
        people.person_for(db, other, "Zara", known=True)
        assert orchestrator.people_named(db, owner, "does niha like coffee") == ["Niha"]
        assert orchestrator.people_named(db, owner, "does zara like coffee") == []
    _, reply = _post(client, h, "does niha like coffee")
    assert GENERAL_NOTE not in reply["body"]
    assert "Yes, she loves coffee" not in reply["body"]


def test_hand_off_replies_are_written_by_code(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    from jarvis_agents.router import HANDOFF_REPLY

    claim = "Checking your calendar now."
    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo",
                    reply=claim,
                    task_title="Dentist",
                    scope="Remind the owner about the dentist.",
                )
            ]
        ),
    )
    _, h = _owner(migrated_engine, app_settings)
    _, reply = _post(client, h, "remind me about the dentist")
    assert reply["body"] == HANDOFF_REPLY.format(title="Dentist")


def test_a_reply_inside_a_task_is_written_by_code(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    from jarvis_agents.router import TASK_REPLY

    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo",
                    reply="Pulling up your inbox.",
                    task_title="x",
                    scope="x",
                )
            ]
        ),
    )
    _, h = _owner(migrated_engine, app_settings)
    task_id = client.post("/tasks", headers=h, json={"title": "Gift"}).json()["id"]
    _, reply = _post(client, h, "on Friday", task=task_id)
    assert reply["body"] == TASK_REPLY


def test_a_hand_off_with_an_empty_model_reply_starts_its_task(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Staging after #82: the model left the hand-off reply empty, as the
    prompt allows, and the router refused it; no task ever started (#92)."""
    from jarvis_agents.router import HANDOFF_REPLY

    _install(
        client,
        FakeProvider(
            script=[
                _decision(
                    route="personal_ceo",
                    reply="",
                    task_title="Call Priya",
                    scope="Remind the owner to call Priya on Monday about the report.",
                    kinds=["reminder"],
                    people=["Priya"],
                )
            ]
        ),
    )
    owner, h = _owner(migrated_engine, app_settings)
    _, reply = _post(client, h, "Remind me to call Priya on Monday about the report")
    assert reply["role"] == "assistant"
    assert reply["body"] == HANDOFF_REPLY.format(title="Call Priya")
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    assert (task.title, task.scope_kinds) == ("Call Priya", ["reminder"])
