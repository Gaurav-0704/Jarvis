"""Quick capture (#54): source records, same extraction path, isolation."""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import orchestrator, personal
from jarvis_core.api.captures import CAPTURE_KINDS, CAPTURE_SCOPE, capture_title
from jarvis_core.db.models import (
    AuditLogEntry,
    Capture,
    Commitment,
    Device,
    Message,
    Task,
    TaskRun,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

NOTE = "told Sam I'd return his drill by Saturday"
CARD = "4111" + " 1111" * 3  # Luhn-valid test card, built at runtime
_IDS = re.compile(r"\[(S\d+)\] owner:")

PLAN = json.dumps(
    {
        "cost": "free",
        "department": "life_admin",
        "brief": "File the promise.",
        "reply": "Filing.",
    }
)
REVIEW = json.dumps({"verdict": "accept", "notes": "", "reply": "Filed."})


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, assistant_name="Friday", kill_switch=False))
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _install(client: TestClient, script: StepScript) -> FakeProvider:
    app: Any = client.app
    with app.state.engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    provider = FakeProvider(responder=script)
    guard = DbSpendGuard(
        app.state.session_factory,
        Limits(daily_usd=Decimal(5), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def _work(call: ProviderCall, *, cite: str = "") -> str:
    src = [cite] if cite else _IDS.findall(call.messages[0].content)[:1]
    return json.dumps(
        {
            "summary": "One promise.",
            "items": [
                {
                    "kind": "commitment",
                    "text": "Return the drill",
                    "due": "2026-11-28",
                    "who": "Sam",
                    "direction": "by_me",
                    "sources": src,
                }
            ],
            "questions": [],
        }
    )


def _capture(client: TestClient, h: dict[str, str], body: str = NOTE) -> Any:
    r = client.post("/captures", headers=h, json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


def _thread(engine: Engine, task_id: str) -> list[Message]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(Message)
                .where(Message.task_id == uuid.UUID(task_id))
                .order_by(Message.created_at, Message.id)
            )
        )


def test_a_capture_is_filed_and_cited_as_the_source(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(plan=[PLAN], work=[_work], review=[REVIEW])
    provider = _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)

    assert script.seen == ["plan", "work", "verify", "review"]  # no router call
    with Session(migrated_engine) as db:
        row = db.get(Capture, uuid.UUID(cap["id"]))
        assert row is not None and row.body == NOTE
        task = db.get(Task, uuid.UUID(cap["task_id"]))
        assert task is not None
        assert (task.scope, task.origin_message_id) == (CAPTURE_SCOPE, row.message_id)
        # the kinds the scope names, enforced by the scope guard
        assert task.scope_kinds == CAPTURE_KINDS
        assert CAPTURE_KINDS == ["reminder", "commitment", "want", "date"]
        (commitment,) = db.scalars(
            select(Commitment).where(Commitment.owner_id == owner)
        ).all()
    assert commitment.source_ref == f"capture:{cap['id']}"
    # The department saw the capture by its own id, once.
    work_text = provider.calls[1].messages[0].content
    assert work_text.count(f"[S1] owner: {NOTE}") == 1  # shown once
    assert cap["id"] not in work_text and cap["message_id"] not in work_text

    first, *_, last = _thread(migrated_engine, cap["task_id"])
    assert (first.role, first.body, str(first.id)) == ("user", NOTE, cap["message_id"])
    assert last.role == "assistant" and "Return the drill (you to Sam)" in last.body

    with Session(migrated_engine) as db:
        (entry,) = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner,
                AuditLogEntry.action == "capture.create",
            )
        ).all()
    assert entry.target == f"capture:{cap['id']}"
    assert "drill" not in json.dumps(entry.details)


def test_citing_the_message_instead_of_the_capture_is_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Only ids the department was shown count; for a capture that's the
    capture id."""
    holder: dict[str, str] = {}

    def wrong(call: ProviderCall) -> str:
        return _work(call, cite=f"message:{holder['message']}")

    script = StepScript(plan=[PLAN], work=[wrong])
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)

    # The message id is only known after posting, so peek at it during plan.
    real_plan = PLAN

    def plan_and_peek(call: ProviderCall) -> str:
        with Session(migrated_engine) as db:
            cap = db.scalars(select(Capture).where(Capture.owner_id == owner)).one()
            holder["message"] = str(cap.message_id)
        return real_plan

    script = StepScript(plan=[plan_and_peek], work=[wrong, wrong])
    _install(client, script)
    cap = _capture(client, h)
    assert script.seen == ["plan", "work", "work"]  # asked once more (#614)
    last = _thread(migrated_engine, cap["task_id"])[-1]
    assert (last.role, last.body) == ("system", personal.NO_USABLE_RESULT)


def test_capture_text_is_redacted_before_any_model_call(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        plan=[
            json.dumps(
                {"cost": "free", "department": "none", "brief": "", "reply": "Noted."}
            )
        ]
    )
    provider = _install(client, script)
    _, h = _owner(migrated_engine, app_settings)
    _capture(client, h, f"my card is {CARD} for the gym")
    sent = "".join(m.content for c in provider.calls for m in c.messages)
    assert "my card is" in sent  # positive control: the capture was sent
    assert "4111" not in sent


def test_without_a_model_the_capture_is_kept(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    app: Any = client.app
    app.state.gateway = None
    owner, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    bodies = [(m.role, m.body) for m in _thread(migrated_engine, cap["task_id"])]
    assert bodies == [("user", NOTE), ("system", orchestrator.NOT_CONNECTED)]
    with Session(migrated_engine) as db:
        assert db.scalars(select(Capture).where(Capture.owner_id == owner)).one()


def test_capture_text_is_not_logged(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app: Any = client.app
    app.state.gateway = None
    _, h = _owner(migrated_engine, app_settings)
    with caplog.at_level(logging.DEBUG):
        _capture(client, h, "plum-orchard reminder")
    assert any("POST" in r.getMessage() for r in caplog.records)  # control
    assert "plum-orchard" not in caplog.text


@pytest.mark.parametrize("body", ["", "x" * 8001, "bell\x07"])
def test_bad_captures_are_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings, body: str
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    r = client.post("/captures", headers=h, json={"body": body})
    assert r.status_code == 422
    with Session(migrated_engine) as db:
        assert db.scalars(select(Capture).where(Capture.owner_id == owner)).all() == []


def test_list_and_get_are_per_owner(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    app: Any = client.app
    app.state.gateway = None
    _, h_a = _owner(migrated_engine, app_settings)
    _, h_b = _owner(migrated_engine, app_settings)
    cap = _capture(client, h_a)
    mine = client.get("/captures", headers=h_a).json()["items"]
    assert [c["id"] for c in mine] == [cap["id"]]
    assert client.get(f"/captures/{cap['id']}", headers=h_a).status_code == 200
    assert client.get("/captures", headers=h_b).json()["items"] == []
    assert client.get(f"/captures/{cap['id']}", headers=h_b).status_code == 404


def test_every_route_needs_a_session(client: TestClient) -> None:
    for method, path in [
        ("GET", "/captures"),
        ("POST", "/captures"),
        ("GET", f"/captures/{uuid.uuid4()}"),
    ]:
        r = client.request(method, path, json={"body": "x"})
        assert r.status_code == 401, (method, path)


@pytest.mark.parametrize(
    ("body", "title"),
    [
        ("  buy   milk ", "buy milk"),
        ("x" * 61, "x" * 59 + "…"),
    ],
)
def test_capture_title(body: str, title: str) -> None:
    assert capture_title(body) == title


def _turn(client: TestClient, h: dict[str, str], task_id: str) -> Any:
    r = client.get(f"/tasks/{task_id}/turn", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_turn_is_done_once_the_run_ends_with_its_answer(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#361: the app asks the run, not the message order, whether filing is
    over."""
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    _, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    assert _turn(client, h, cap["task_id"]) == {"state": "done", "note": None}


def test_the_turn_is_working_while_the_run_is(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """An assistant line ("Asking Life Admin.") does not end the turn."""
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    owner, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    task_id = uuid.UUID(cap["task_id"])
    with Session(migrated_engine) as db, db.begin():
        db.add(TaskRun(owner_id=owner, task_id=task_id, status="running"))
    assert _turn(client, h, cap["task_id"]) == {"state": "working", "note": None}


def test_the_turn_is_working_as_soon_as_the_post_returns(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run is recorded in the request (``claim_run``), before the
    background work starts: a client asking right after posting sees
    ``working``, never the previous turn's outcome (Phase 12 slice 4)."""
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    monkeypatch.setattr(personal, "run_task", lambda *a, **k: None)
    _, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    assert _turn(client, h, cap["task_id"]) == {"state": "working", "note": None}


def test_a_refused_turn_says_why(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def cite_nothing(call: ProviderCall) -> str:
        return _work(call, cite="S99")

    _install(client, StepScript(plan=[PLAN], work=[cite_nothing] * 2))
    _, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    assert _turn(client, h, cap["task_id"]) == {
        "state": "stopped",
        "note": personal.NO_USABLE_RESULT,
    }


def test_without_a_model_the_turn_stops_with_the_note(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    app: Any = client.app
    app.state.gateway = None
    _, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    assert _turn(client, h, cap["task_id"]) == {
        "state": "stopped",
        "note": orchestrator.NOT_CONNECTED,
    }


def test_a_failed_turn_is_failed(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    owner, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    task_id = uuid.UUID(cap["task_id"])
    with Session(migrated_engine) as db, db.begin():
        note = Message(
            owner_id=owner, task_id=task_id, role="system", body=personal.FAILED
        )
        db.add(note)
        db.flush()
        db.execute(
            text(
                "UPDATE task_runs SET status = 'failed', outcome = 'failed',"
                " note_id = :n WHERE task_id = :t"
            ),
            {"t": task_id, "n": note.id},
        )
    assert _turn(client, h, cap["task_id"]) == {
        "state": "failed",
        "note": personal.FAILED,
    }


def test_a_later_system_note_does_not_change_a_finished_turn(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#392: a note written after the run (a released held item, say, which
    carries item text) is not the run's outcome."""
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    owner, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    task_id = uuid.UUID(cap["task_id"])
    with Session(migrated_engine) as db, db.begin():
        db.add(
            Message(owner_id=owner, task_id=task_id, role="system", body="Released: x")
        )
    assert _turn(client, h, cap["task_id"]) == {"state": "done", "note": None}


def test_a_run_closed_before_outcomes_reads_by_status(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Runs closed before migration 0043 have no outcome: done is done."""
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    _, h = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            text("UPDATE task_runs SET outcome = NULL WHERE task_id = :t"),
            {"t": uuid.UUID(cap["task_id"])},
        )
    assert _turn(client, h, cap["task_id"]) == {"state": "done", "note": None}


def test_the_turn_is_per_owner(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _install(client, StepScript(plan=[PLAN], work=[_work], review=[REVIEW]))
    _, h = _owner(migrated_engine, app_settings)
    _, other = _owner(migrated_engine, app_settings)
    cap = _capture(client, h)
    r = client.get(f"/tasks/{cap['task_id']}/turn", headers=other)
    assert r.status_code == 404
