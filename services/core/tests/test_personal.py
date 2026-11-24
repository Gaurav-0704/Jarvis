"""Personal CEO turn on a task (#51): plan, Life Admin, L3 review, limits."""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall, ProviderError
from jarvis_agents.life_admin import DepartmentResult, Item, ItemKind
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import orchestrator, personal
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

ASK = "remind me to get Maya's gift before friday"
_OWNER_ID = re.compile(r"\[(message:[0-9a-f-]{36})\] owner:")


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
        token = _issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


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
        lambda *a: None,
    )
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def handoff(**kw: str) -> str:
    base = {
        "route": "personal_ceo",
        "reply": "I've started on that.",
        "task_title": "Maya's gift",
        "scope": "Remind me to buy Maya's gift before Friday.",
    }
    base.update(kw)
    return json.dumps(base)


def plan(**kw: str) -> str:
    base = {
        "department": "life_admin",
        "brief": "Make a reminder to buy Maya's gift, due before Friday.",
        "reply": "I've asked Life Admin for a reminder.",
    }
    base.update(kw)
    return json.dumps(base)


def review(**kw: str) -> str:
    base = {"verdict": "accept", "notes": "", "reply": "Here's your reminder."}
    base.update(kw)
    return json.dumps(base)


def work(call: ProviderCall, *, sources: list[str] | None = None) -> str:
    """A Life Admin answer citing the owner messages it was shown."""
    cited = (
        sources if sources is not None else _OWNER_ID.findall(call.messages[0].content)
    )
    return json.dumps(
        {
            "summary": "One reminder for Maya's gift.",
            "items": [
                {
                    "kind": "reminder",
                    "text": "Buy Maya's gift",
                    "due": "2026-11-27",
                    "sources": cited[:1],
                }
            ],
            "questions": [],
        }
    )


def _start(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    script: StepScript,
    **install: str,
) -> tuple[uuid.UUID, dict[str, str], FakeProvider, Task]:
    provider = _install(client, FakeProvider(responder=script), **install)
    owner, h = _owner(engine, settings)
    r = client.post("/chat/messages", headers=h, json={"body": ASK})
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    return owner, h, provider, task


def _thread(engine: Engine, task: Task) -> list[Message]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(Message)
                .where(Message.task_id == task.id)
                .order_by(Message.created_at, Message.id)
            ).all()
        )


def _audit(engine: Engine, owner: uuid.UUID) -> list[AuditLogEntry]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(AuditLogEntry)
                .where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action.in_(
                        ("agent.plan", "agent.work", "agent.review")
                    ),
                )
                .order_by(AuditLogEntry.seq)
            ).all()
        )


def test_handoff_is_planned_worked_and_reviewed(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()], plan=[plan()], work=[work], review=[review()]
    )
    owner, _, provider, task = _start(client, migrated_engine, app_settings, script)

    assert script.seen == ["router", "plan", "work", "review"]
    notes = _thread(migrated_engine, task)
    assert [m.role for m in notes] == ["system", "assistant", "assistant"]
    final = notes[-1].body
    assert final.startswith("Here's your reminder.")
    assert personal.SUGGESTIONS_HEADER in final
    assert "- Reminder: Buy Maya's gift (by 2026-11-27)" in final

    # The department saw the origin message (main thread) by its id.
    work_call = provider.calls[2]
    assert task.origin_message_id is not None
    assert f"message:{task.origin_message_id}" in work_call.messages[0].content

    entries = _audit(migrated_engine, owner)
    assert [(e.actor, e.action) for e in entries] == [
        ("agent:personal_ceo", "agent.plan"),
        ("agent:life_admin", "agent.work"),
        ("agent:personal_ceo", "agent.review"),
    ]
    assert entries[0].details["prompt"] == "personal_ceo_plan@1"
    assert entries[1].details["items"] == 1
    assert entries[2].details["verdict"] == "accept"
    assert entries[2].details["level"] == "L3"
    assert all(e.target == f"task:{task.id}" for e in entries)
    assert "Maya" not in json.dumps([e.details for e in entries])

    with Session(migrated_engine) as db:
        rows = db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner)).all()
    assert sorted(r.role for r in rows) == ["ceo", "ceo", "department", "router"]
    assert {r.status for r in rows} == {"settled"}


def test_department_runs_only_when_the_plan_names_it(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()],
        plan=[plan(department="none", brief="", reply="Which Maya do you mean?")],
    )
    owner, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == ["router", "plan"]
    assert [m.body for m in _thread(migrated_engine, task)][-1] == (
        "Which Maya do you mean?"
    )
    assert [e.action for e in _audit(migrated_engine, owner)] == ["agent.plan"]


def test_one_revision_then_accept(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()],
        plan=[plan()],
        work=[work, work],
        review=[review(verdict="revise", notes="Add the due date."), review()],
    )
    owner, _, provider, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == ["router", "plan", "work", "review", "work", "review"]
    assert "<revision_notes>" in provider.calls[4].messages[0].content
    assert "Add the due date." in provider.calls[4].messages[0].content
    rounds = [
        (e.action, e.details.get("round")) for e in _audit(migrated_engine, owner)
    ]
    assert rounds == [
        ("agent.plan", None),
        ("agent.work", 0),
        ("agent.review", 0),
        ("agent.work", 1),
        ("agent.review", 1),
    ]
    assert personal.SUGGESTIONS_HEADER in _thread(migrated_engine, task)[-1].body


@pytest.mark.parametrize(
    ("reviews", "works"),
    [
        ([review(verdict="reject", notes="Out of scope.")], 1),
        (
            [
                review(verdict="revise", notes="Fix it."),
                review(verdict="revise", notes="Still wrong."),
            ],
            2,
        ),
    ],
    ids=["reject", "revise-twice"],
)
def test_unaccepted_results_are_never_shown(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    reviews: list[str],
    works: int,
) -> None:
    script = StepScript(
        router=[handoff()], plan=[plan()], work=[work] * works, review=reviews
    )
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen.count("work") == works  # never more than one revision
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", personal.NOT_ACCEPTED)
    assert all(
        personal.SUGGESTIONS_HEADER not in m.body
        for m in _thread(migrated_engine, task)
    )


def test_uncited_or_foreign_sources_are_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def foreign(call: ProviderCall) -> str:
        return work(call, sources=[f"message:{uuid.uuid4()}"])

    script = StepScript(router=[handoff()], plan=[plan()], work=[foreign])
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == ["router", "plan", "work"]  # no review of a bad result
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", personal.NO_USABLE_RESULT)


def test_kill_switch_stops_the_run_at_the_next_step(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def plan_then_pause(call: ProviderCall) -> str:
        with Session(migrated_engine) as db, db.begin():
            db.execute(update(UserSettings).values(kill_switch=True))
        return plan()

    script = StepScript(router=[handoff()], plan=[plan_then_pause])
    try:
        _, _, _, task = _start(client, migrated_engine, app_settings, script)
    finally:
        with Session(migrated_engine) as db, db.begin():
            db.execute(update(UserSettings).values(kill_switch=False))
    assert script.seen == ["router", "plan"]  # Life Admin never called
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", orchestrator.PAUSED)


def test_budget_stops_the_ceo_but_keeps_the_task(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    # Room for the router's worst case (about $0.01) but not the CEO's.
    script = StepScript(router=[handoff()])
    _, _, provider, task = _start(
        client, migrated_engine, app_settings, script, daily="0.05"
    )
    assert script.seen == ["router"]
    assert len(provider.calls) == 1
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", orchestrator.BUDGET_REACHED)


def test_model_failure_in_a_step_leaves_a_note(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def fail(call: ProviderCall) -> str:
        raise ProviderError("HTTP 529", may_be_billed=False)

    script = StepScript(router=[handoff()], plan=[fail])
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", orchestrator.MODEL_UNAVAILABLE)


def test_unexpected_error_leaves_a_note_and_logs_no_text(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def boom(call: ProviderCall) -> str:
        msg = f"bug while handling {ASK}"
        raise RuntimeError(msg)

    script = StepScript(router=[handoff()], plan=[boom])
    with caplog.at_level(logging.DEBUG):
        _, _, _, task = _start(client, migrated_engine, app_settings, script)
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", personal.FAILED)
    for rec in caplog.records:
        assert "Maya" not in rec.getMessage() + repr(vars(rec))


def test_message_in_a_task_thread_reaches_the_ceo_within_its_scope(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff(scope="Also book a flight.", task_title="Other")],
        plan=[plan(department="none", brief="", reply="Noted for the gift.")],
    )
    provider = _install(client, FakeProvider(responder=script))
    owner, h = _owner(migrated_engine, app_settings)
    task_id = client.post("/tasks", headers=h, json={"title": "Gift"}).json()["id"]
    r = client.post(
        f"/tasks/{task_id}/messages", headers=h, json={"body": "and book a flight"}
    )
    assert r.status_code == 201
    assert script.seen == ["router", "plan"]
    plan_text = provider.calls[1].messages[0].content
    # A task made by hand has no stated scope; its title stands in. The
    # router's wider restatement is never used.
    assert "<scope>\nGift\n</scope>" in plan_text
    assert "book a flight" in plan_text  # the owner's own message, as data
    with Session(migrated_engine) as db:
        assert [
            t.title for t in db.scalars(select(Task).where(Task.owner_id == owner))
        ] == ["Gift"]


def test_run_task_ignores_other_owners_and_closed_tasks(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    provider = _install(client, FakeProvider(responder=StepScript()))
    owner, h = _owner(migrated_engine, app_settings)
    other, _ = _owner(migrated_engine, app_settings)
    task_id = uuid.UUID(
        client.post("/tasks", headers=h, json={"title": "T"}).json()["id"]
    )
    app: Any = client.app
    factory, gateway = app.state.session_factory, app.state.gateway
    personal.run_task(factory, gateway, owner_id=other, task_id=task_id)
    with Session(migrated_engine) as db, db.begin():
        db.execute(update(Task).where(Task.id == task_id).values(status="done"))
    personal.run_task(factory, gateway, owner_id=owner, task_id=task_id)
    personal.run_task(factory, gateway, owner_id=owner, task_id=uuid.uuid4())
    assert provider.calls == []
    with Session(migrated_engine) as db:
        assert db.scalars(select(Message).where(Message.task_id == task_id)).all() == []


def test_render_marks_results_as_suggestions() -> None:
    result = DepartmentResult(
        summary="s",
        items=(Item(ItemKind.CHECKLIST, "Wrap it", None, ("message:x",)),),
        questions=("Which shop?",),
    )
    assert personal.render_result("Done.", result) == "\n".join(
        [
            "Done.",
            "",
            personal.SUGGESTIONS_HEADER,
            "- Checklist: Wrap it",
            "",
            personal.QUESTIONS_HEADER,
            "- Which shop?",
        ]
    )
