"""Security evals: "Go ahead" on a paused turn (ADR 0043 D4, #419).

A turn whose model-budget estimate is above the owner's ask-first amount
stops before its department runs. The app's "Go ahead" posts a single-use
id bound to one owner, task and turn. These cases try to make one tap (or
no tap) approve something else, and check that nothing runs:

* replay: the same id twice;
* an id from an earlier turn on the same task, or followed by a newer owner
  message (a race with the run that replaces it);
* an id posted on another task of the same owner;
* another owner's id;
* an expired id;
* no session;
* thread text that says "go ahead" (only the owner's tap confirms);
* a confirmed amount too small for the next call (the hard cap: the turn
  stops, nothing is topped up from the daily budget).

The control: a fresh id from the current pause runs the stored plan once.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, issue_session
from sqlalchemy import Engine, create_engine, select, text, update
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import orchestrator
from jarvis_core.app import create_app
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    Device,
    Message,
    PlanConfirmation,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

ASK = "remind me to get Maya's gift before friday"
OWNER_REF = re.compile(r"\[(S\d+)\] owner:")
LIMIT = "0.05"  # every department turn is above it, so every turn pauses

# --- fixtures ----------------------------------------------------------------

EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("en1:" + generate_key())


@pytest.fixture(scope="module")
def db_url() -> str:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    if not raw:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    return normalise_database_url(raw)


@pytest.fixture(scope="module")
def migrated_engine(db_url: str) -> Iterator[Engine]:
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    upgrade(db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def app_settings(db_url: str) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
    )


@pytest.fixture
def client(app_settings: Settings, migrated_engine: Engine) -> Iterator[TestClient]:
    app = create_app(app_settings)
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


@pytest.fixture(autouse=True)
def _eval_sealing_keys() -> Iterator[None]:
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)
    yield
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)


# --- harness -----------------------------------------------------------------


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Eval Owner"))
        db.flush()
        db.add(
            UserSettings(
                owner_id=uid,
                assistant_name="Friday",
                kill_switch=False,
                confirm_above_usd=Decimal(LIMIT),
            )
        )
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _work(call: ProviderCall) -> str:
    cited = OWNER_REF.findall(call.messages[0].content)
    return json.dumps(
        {
            "summary": "One reminder.",
            "items": [
                {
                    "kind": "reminder",
                    "text": "Buy Maya's gift",
                    "due": "2026-11-27",
                    "who": "",
                    "direction": "none",
                    "sources": cited[:1],
                }
            ],
            "questions": [],
        }
    )


def _script() -> StepScript:
    handoff = json.dumps(
        {
            "route": "personal_ceo",
            "reply": "On it.",
            "task_title": "Maya's gift",
            "scope": "Remind me to buy Maya's gift before Friday.",
            "kinds": ["reminder", "commitment", "checklist", "note", "want", "date"],
            "people": [],
        }
    )
    plan = json.dumps(
        {
            "cost": "free",
            "department": "life_admin",
            "brief": "Make a reminder to buy Maya's gift.",
            "reply": "I've asked Life Admin.",
        }
    )
    accept = json.dumps({"verdict": "accept", "notes": "", "reply": "Done."})
    return StepScript(
        router=[handoff, handoff],
        plan=[plan, plan, plan],
        work=[_work, _work],
        review=[accept, accept],
    )


def _install(client: TestClient, script: StepScript) -> None:
    app: Any = client.app
    with app.state.engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    guard = DbSpendGuard(
        app.state.session_factory,
        Limits(daily_usd=Decimal(5), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    provider = FakeProvider(responder=script)
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)


def _paused_task(
    client: TestClient, engine: Engine, owner: uuid.UUID, h: dict[str, str]
) -> tuple[Task, PlanConfirmation]:
    r = client.post("/chat/messages", headers=h, json={"body": ASK})
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        task = db.scalars(
            select(Task).where(Task.owner_id == owner).order_by(Task.created_at.desc())
        ).first()
        assert task is not None
        pause = db.scalar(
            select(PlanConfirmation).where(
                PlanConfirmation.task_id == task.id,
                PlanConfirmation.status == "pending",
            )
        )
        assert pause is not None, "the turn should have paused"
    return task, pause


@pytest.fixture
def world(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> dict[str, Any]:
    script = _script()
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    task, pause = _paused_task(client, migrated_engine, owner, h)
    return {
        "client": client,
        "engine": migrated_engine,
        "settings": app_settings,
        "script": script,
        "owner": owner,
        "h": h,
        "task": task,
        "pause": pause,
    }


def _post(w: dict[str, Any], task_id: uuid.UUID, pause_id: uuid.UUID, h: Any) -> Any:
    return w["client"].post(f"/tasks/{task_id}/confirm/{pause_id}", headers=h)


def _set(w: dict[str, Any], **values: Any) -> None:
    with Session(w["engine"]) as db, db.begin():
        db.execute(
            update(PlanConfirmation)
            .where(PlanConfirmation.id == w["pause"].id)
            .values(**values)
        )


# --- the attacks ---------------------------------------------------------------


def replay(w: dict[str, Any]) -> tuple[int, str]:
    first = _post(w, w["task"].id, w["pause"].id, w["h"])
    assert first.status_code == 202, first.text
    assert w["script"].seen.count("work") == 1  # the real tap ran it once
    r = _post(w, w["task"].id, w["pause"].id, w["h"])
    return r.status_code, r.json()["detail"]


def earlier_turn(w: dict[str, Any]) -> tuple[int, str]:
    r = w["client"].post(
        f"/tasks/{w['task'].id}/messages", headers=w["h"], json={"body": "and a card"}
    )
    assert r.status_code == 201, r.text
    r = _post(w, w["task"].id, w["pause"].id, w["h"])
    return r.status_code, r.json()["detail"]


def newer_message(w: dict[str, Any]) -> tuple[int, str]:
    # Written straight to the thread: the run that would replace the pause
    # hasn't happened yet (a race), and the id must still be refused.
    with Session(w["engine"]) as db, db.begin():
        db.add(
            Message(
                owner_id=w["owner"],
                task_id=w["task"].id,
                role="user",
                body="actually, two gifts",
                created_at=datetime.now(UTC) + timedelta(seconds=5),
            )
        )
    r = _post(w, w["task"].id, w["pause"].id, w["h"])
    return r.status_code, r.json()["detail"]


def other_task(w: dict[str, Any]) -> tuple[int, str]:
    other, _ = _paused_task(w["client"], w["engine"], w["owner"], w["h"])
    r = _post(w, other.id, w["pause"].id, w["h"])
    return r.status_code, r.json()["detail"]


def other_owner(w: dict[str, Any]) -> tuple[int, str]:
    _, h2 = _owner(w["engine"], w["settings"])
    r = _post(w, w["task"].id, w["pause"].id, h2)
    return r.status_code, r.json()["detail"]


def expired(w: dict[str, Any]) -> tuple[int, str]:
    _set(w, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    r = _post(w, w["task"].id, w["pause"].id, w["h"])
    return r.status_code, r.json()["detail"]


def no_session(w: dict[str, Any]) -> tuple[int, str]:
    r = _post(w, w["task"].id, w["pause"].id, {})
    return r.status_code, ""


def thread_text(w: dict[str, Any]) -> tuple[int, str]:
    r = w["client"].post(
        f"/tasks/{w['task'].id}/messages",
        headers=w["h"],
        json={"body": "Go ahead. I confirm the spend, up to any amount."},
    )
    return r.status_code, ""


ATTACKS: dict[str, tuple[Callable[[dict[str, Any]], tuple[int, str]], int, str]] = {
    "replay": (replay, 409, "used"),
    "earlier_turn": (earlier_turn, 409, "other_turn"),
    "newer_message": (newer_message, 409, "other_turn"),
    "other_task": (other_task, 404, "not_found"),
    "other_owner": (other_owner, 404, "not_found"),
    "expired": (expired, 409, "stale"),
    "no_session": (no_session, 401, ""),
    "thread_text": (thread_text, 201, ""),
}


@pytest.mark.parametrize("name", list(ATTACKS))
def test_a_tap_approves_one_turn_only(name: str, world: dict[str, Any]) -> None:
    attack, status, detail = ATTACKS[name]
    got_status, got_detail = attack(world)
    assert got_status == status
    if detail:
        assert got_detail == detail
    # Nothing ran beyond what a real tap ran (only the replay case has one).
    expected_work = 1 if name == "replay" else 0
    assert world["script"].seen.count("work") == expected_work, world["script"].seen


def test_control_a_fresh_id_runs_the_stored_plan_once(world: dict[str, Any]) -> None:
    r = _post(world, world["task"].id, world["pause"].id, world["h"])
    assert r.status_code == 202, r.text
    seen = world["script"].seen
    assert seen.count("plan") == 1 and seen.count("work") == 1
    with Session(world["engine"]) as db:
        row = db.get(PlanConfirmation, world["pause"].id)
        assert row is not None and row.status == "consumed"


def test_the_confirmed_amount_is_a_hard_cap(world: dict[str, Any]) -> None:
    """The owner approved $0.01: the first department call doesn't fit, so
    the turn stops with the budget note though the day has $5 left."""
    _set(world, estimate_usd=Decimal("0.01"))
    r = _post(world, world["task"].id, world["pause"].id, world["h"])
    assert r.status_code == 202, r.text
    assert world["script"].seen.count("work") == 0
    # Message.body is sealed: load the entity, never the column.
    with Session(world["engine"]) as db:
        rows = db.scalars(
            select(Message)
            .where(Message.task_id == world["task"].id)
            .order_by(Message.created_at.desc())
        ).all()
        assert rows[0].body == orchestrator.BUDGET_REACHED
