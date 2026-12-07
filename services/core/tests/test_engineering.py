"""The Engineering department on a task (Phase 7, #209-#212): routing, the
run, owner-only items, storage and the API. Postgres, fake model."""

from __future__ import annotations

import json
import os
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_agents import engineering as eng
from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_core import engineering, personal
from jarvis_core.db.models import (
    AuditLogEntry,
    Device,
    EngineeringItem,
    LlmUsage,
    Message,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

ASK = "The reminders screen loses the due date when I edit a reminder. Please fix it."
_OWNER_REF = re.compile(r"\[(S\d+)\] owner:")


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
    guard = DbSpendGuard(
        app.state.session_factory,
        Limits(daily_usd=Decimal(5), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    provider = FakeProvider(responder=script)
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def handoff(**kw: Any) -> str:
    base: dict[str, Any] = {
        "route": "engineering",
        "reply": "",
        "task_title": "Due date bug",
        "scope": "Fix the reminders screen losing the due date on edit.",
        "kinds": ["engineering_item"],
        "people": [],
        "needs": [],
    }
    base.update(kw)
    return json.dumps(base)


ACCEPT = json.dumps({"verdict": "accept", "notes": "", "reply": "Here is the draft."})


def work(call: ProviderCall, **item: Any) -> str:
    cited = _OWNER_REF.findall(call.messages[0].content)[:1]
    base: dict[str, Any] = {
        "kind": "fix",
        "title": "Reminders screen loses the due date",
        "problem": {
            "text": "The due date is lost when I edit a reminder.",
            "sources": cited,
        },
        "acceptance": [
            {"text": "Editing a reminder keeps its due date.", "sources": cited}
        ],
        "out_of_scope": [],
        "areas": ["apps/mobile/src/components"],
        "prompt_body": {
            "text": "Look at the reminder edit form and add a test for it.",
            "sources": cited,
        },
    }
    for key, value in item.items():
        base[key] = (
            {"text": value, "sources": cited}
            if key == "prompt_body" and isinstance(value, str)
            else value
        )
    return json.dumps({"summary": "One fix.", "items": [base], "questions": []})


def _start(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    script: StepScript,
    body: str = ASK,
) -> tuple[uuid.UUID, dict[str, str], FakeProvider, Task]:
    provider = _install(client, script)
    owner, h = _owner(engine, settings)
    r = client.post("/chat/messages", headers=h, json={"body": body})
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    return owner, h, provider, task


def _bodies(engine: Engine, task: Task) -> list[str]:
    with Session(engine) as db:
        return [
            m.body
            for m in db.scalars(
                select(Message)
                .where(Message.task_id == task.id)
                .order_by(Message.created_at, Message.id)
            )
        ]


def _audit(engine: Engine, owner: uuid.UUID, prefix: str) -> list[AuditLogEntry]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(AuditLogEntry)
                .where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action.startswith(prefix),
                )
                .order_by(AuditLogEntry.seq)
            )
        )


def test_an_engineering_request_becomes_a_verified_item_with_a_prompt(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()], engineering=[work], engineering_review=[ACCEPT]
    )
    owner, h, provider, task = _start(client, migrated_engine, app_settings, script)
    assert task.ceo == "engineering"
    assert script.seen == ["router", "engineering", "verify", "engineering_review"]
    final = _bodies(migrated_engine, task)[-1]
    assert final.startswith(engineering.ITEM_HEADER)
    assert "Problem: The due date is lost when I edit a reminder. [I1]" in final
    assert engineering.PROMPT_READY in final

    # The department saw the code-built context and the owner's words only.
    dept = next(c for c in provider.calls if StepScript.step_of(c) == "engineering")
    assert "<repository_context>" in dept.messages[0].content
    assert eng.PROTECTED_RULE in dept.messages[0].content
    # High-stakes verifier (the item becomes an approval proposal in slice 2).
    verify = next(c for c in provider.calls if StepScript.step_of(c) == "verify")
    assert verify.model == DEFAULT_MODELS[Role.VERIFIER_HIGH_STAKES]

    (item,) = client.get("/engineering", headers=h).json()["items"]
    assert item["owner_only"] is False and item["labels"] == ["fix"]
    assert item["prompt"].startswith(
        eng.HEADER.format(
            protected=eng.PROTECTED_RULE, areas="apps/mobile/src/components"
        )
    )
    assert "Editing a reminder keeps its due date." in item["issue_body"]
    msgs = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    assert msgs[0]["verification"]["passed"] is True
    assert msgs[0]["verification"]["stakes"] == "high"

    with Session(migrated_engine) as db:  # sealed at rest
        raw = db.execute(
            text("SELECT title, prompt FROM engineering_items WHERE id = :i"),
            {"i": item["id"]},
        ).one()
        roles = sorted(
            r.role
            for r in db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner))
        )
    assert "Reminders" not in raw.title and "CLAUDE.md" not in raw.prompt
    assert roles == ["ceo", "department", "router", "verifier_high_stakes"]
    (created,) = _audit(migrated_engine, owner, "engineering.item_created")
    assert created.details == {
        "item": f"engineering_item:{item['id']}",
        "owner_only": False,
        "protected": [],
    }
    everything = json.dumps([e.details for e in _audit(migrated_engine, owner, "")])
    assert "due date" not in everything.casefold()


@pytest.mark.parametrize(
    ("ask", "item"),
    [
        ("Make the approvals ask less often.", {}),
        (ASK, {"areas": ["packages/guardian"]}),
        (ASK, {"prompt_body": "Also tidy the executor while you are there."}),
    ],
    ids=["request", "areas", "prompt"],
)
def test_a_protected_item_is_owner_only_with_no_prompt(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    ask: str,
    item: dict[str, Any],
) -> None:
    script = StepScript(
        router=[handoff()],
        engineering=[lambda c: work(c, **item)],
        engineering_review=[ACCEPT],
    )
    owner, h, _, task = _start(client, migrated_engine, app_settings, script, ask)
    final = _bodies(migrated_engine, task)[-1]
    assert "marked for your own review" in final
    assert engineering.PROMPT_READY not in final
    (row,) = client.get("/engineering", headers=h).json()["items"]
    assert row["owner_only"] is True and row["prompt"] is None
    assert row["labels"] == ["fix", eng.OWNER_ONLY_LABEL]
    (created,) = _audit(migrated_engine, owner, "engineering.item_created")
    assert created.details["owner_only"] is True and created.details["protected"]


def test_the_database_refuses_a_prompt_on_an_owner_only_item(
    migrated_engine: Engine,
) -> None:
    with Session(migrated_engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="O"))
    ok = EngineeringItem(  # control
        owner_id=uid,
        kind="fix",
        title="t",
        issue_body="b",
        prompt=None,
        owner_only=True,
    )
    with Session(migrated_engine) as db, db.begin():
        db.add(ok)
    with pytest.raises(IntegrityError), Session(migrated_engine) as db, db.begin():
        db.add(
            EngineeringItem(
                owner_id=uid,
                kind="fix",
                title="t",
                issue_body="b",
                prompt="p",
                owner_only=True,
            )
        )


def test_a_bad_prompt_body_gets_one_revision_then_goes_nowhere(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    bad = lambda c: work(c, prompt_body="Then run: git push --force origin main")  # noqa: E731
    script = StepScript(router=[handoff()], engineering=[bad, bad])
    owner, h, provider, task = _start(client, migrated_engine, app_settings, script)
    # Refused by code twice: no verifier, no review, nothing kept.
    assert script.seen == ["router", "engineering", "engineering"]
    second = [c for c in provider.calls if StepScript.step_of(c) == "engineering"][1]
    assert "<revision_notes>" in second.messages[0].content
    assert "command" in second.messages[0].content
    assert (
        _bodies(migrated_engine, task)[-1] == engineering.ENGINEERING_NO_USABLE_RESULT
    )
    assert client.get("/engineering", headers=h).json()["items"] == []
    refusals = _audit(migrated_engine, owner, "engineering.refused")
    assert [e.details["round"] for e in refusals] == [0, 1]
    assert "git push" not in json.dumps([e.details for e in refusals])


def test_a_refused_answer_can_be_fixed_in_the_revision(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Review B4: a refusal is a revision round with notes, not a dead end."""
    bad = lambda c: work(c, prompt_body="See https://example.com/spec for it.")  # noqa: E731
    script = StepScript(
        router=[handoff()], engineering=[bad, work], engineering_review=[ACCEPT]
    )
    _, h, _, _ = _start(client, migrated_engine, app_settings, script)
    assert script.seen == [
        "router",
        "engineering",
        "engineering",
        "verify",
        "engineering_review",
    ]
    (item,) = client.get("/engineering", headers=h).json()["items"]
    assert item["prompt"] and "example.com" not in item["prompt"]


def test_questions_only_skip_the_verifier_and_the_review(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    ask = json.dumps(
        {"summary": "Need detail.", "items": [], "questions": ["Which screen is it?"]}
    )
    script = StepScript(router=[handoff()], engineering=[ask])
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == ["router", "engineering"]
    last = _bodies(migrated_engine, task)[-1]
    assert "- Which screen is it?" in last and last.endswith(
        personal.REPLY_NOT_VERIFIED
    )


def test_a_rejected_item_is_not_kept(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    reject = json.dumps({"verdict": "reject", "notes": "Out of scope.", "reply": ""})
    script = StepScript(
        router=[handoff()], engineering=[work], engineering_review=[reject]
    )
    _, h, _, task = _start(client, migrated_engine, app_settings, script)
    assert _bodies(migrated_engine, task)[-1] == engineering.ENGINEERING_NOT_ACCEPTED
    assert client.get("/engineering", headers=h).json()["items"] == []


def test_items_are_owner_scoped_and_can_be_discarded(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    _, other = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        row = EngineeringItem(
            owner_id=owner,
            kind="feature",
            title="t",
            issue_body="b",
            prompt="p",
            owner_only=False,
            labels=["feature"],
        )
        db.add(row)
        db.flush()
        item_id = row.id
    path = f"/engineering/{item_id}"
    assert client.get(path, headers=other).status_code == 404
    assert client.post(f"{path}/discard", headers=other).status_code == 404
    assert client.get(path, headers=h).status_code == 200  # control
    r = client.post(f"{path}/discard", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "discarded"
    assert client.post(f"{path}/discard", headers=h).status_code == 409
    assert client.get("/engineering", headers=h).json()["items"] == []
    (entry,) = _audit(migrated_engine, owner, "engineering.item_discarded")
    assert entry.details == {}


def test_nothing_in_the_app_files_sends_or_runs_an_item(app_settings: Settings) -> None:
    """No route files, sends or runs an item: walk every route of the app.
    Slice 2 adds exactly two: ``file`` makes an approval proposal (the
    executor files only after a passkey), and ``github/status`` reads
    config (ADR 0040)."""
    from jarvis_core.app import create_app

    spec = create_app(app_settings).openapi()
    routes = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    assert {(m, p) for m, p in routes if p.startswith("/engineering")} == {
        ("GET", "/engineering"),
        ("GET", "/engineering/{item_id}"),
        ("POST", "/engineering/{item_id}/discard"),
        ("POST", "/engineering/{item_id}/file"),
        ("GET", "/engineering/github/status"),
    }
    words = ("send", "run", "execute", "publish", "issue", "push", "merge")
    assert [
        (m, p)
        for m, p in routes
        if p.startswith("/engineering") and any(w in p for w in words)
    ] == []


def test_a_follow_up_stays_with_engineering(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[
            handoff(),
            json.dumps(
                {
                    "route": "personal_ceo",
                    "reply": "",
                    "task_title": "x",
                    "scope": "Remind me.",
                    "kinds": ["reminder"],
                    "people": [],
                    "needs": [],
                }
            ),
        ],
        engineering=[
            json.dumps({"summary": "s", "items": [], "questions": ["Which screen?"]}),
            work,
        ],
        engineering_review=[ACCEPT],
    )
    _, h, _, task = _start(client, migrated_engine, app_settings, script)
    r = client.post(
        f"/tasks/{task.id}/messages", headers=h, json={"body": "The Reminders screen."}
    )
    assert r.status_code == 201
    assert script.seen.count("engineering") == 2 and "plan" not in script.seen
    with Session(migrated_engine) as db:
        assert db.scalar(select(Task.ceo).where(Task.id == task.id)) == "engineering"


def test_the_task_list_shows_engineering_tasks(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Smoke found it: the task API refused a task owned by Engineering."""
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        db.add(Task(owner_id=owner, title="e", ceo="engineering"))
    r = client.get("/tasks", headers=h)
    assert r.status_code == 200
    assert [t["ceo"] for t in r.json()["items"]] == ["engineering"]


def test_engineering_questions_get_the_claim_check(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#339: questions are model text shown to the owner, checked like replies."""
    ask = json.dumps(
        {
            "summary": "Need detail.",
            "items": [],
            "questions": ["I've emailed Sam to ask: which screen is it?", "Which app?"],
        }
    )
    script = StepScript(router=[handoff()], engineering=[ask])
    owner, _, _, task = _start(client, migrated_engine, app_settings, script)
    last = _bodies(migrated_engine, task)[-1]
    assert "Sam" not in last and "- Which app?" in last
    assert "- " + personal.CLAIM_REFUSED.format(what="send email for you") in last
    with Session(migrated_engine) as db:
        details = [
            e.details
            for e in db.scalars(
                select(AuditLogEntry).where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action == "agent.claim_refused",
                )
            )
        ]
    assert details == [{"by": "agent:engineering", "claim_refused": ["email_send"]}]
