"""Cost-aware planning, slice (a): the budget line, ask first above the
owner's amount, a single-use "Go ahead", and the confirmed amount as a hard
cap (ADR 0043 D4, #419). Replay and cross-owner cases are in
evals/security/test_plan_confirm_evals.py."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from jarvis_agents.departments import Ceo, Department
from jarvis_agents.fake import FakeProvider, FakeSpendGuard, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_agents.thread import ThreadMessage
from jarvis_core import orchestrator, plan_cost
from jarvis_core.db.models import (
    AuditLogEntry,
    AuthSession,
    Device,
    LlmUsage,
    Message,
    PlanConfirmation,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

ASK = "remind me to get Maya's gift before friday"
BIZ_ASK = "Help me decide on pricing. Churn was 4% last quarter and margins are thin."
_OWNER_REF = re.compile(r"\[(S\d+)\] owner:")
LINE = re.compile(r"Model budget: up to \$(\d+\.\d\d) of \$(\d+\.\d\d) left today\.$")


def _owner(
    engine: Engine, settings: Settings, limit: str | None = None
) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(
            UserSettings(
                owner_id=uid,
                assistant_name="Friday",
                kill_switch=False,
                confirm_above_usd=None if limit is None else Decimal(limit),
            )
        )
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


def handoff() -> str:
    return json.dumps(
        {
            "route": "personal_ceo",
            "reply": "I've started on that.",
            "task_title": "Maya's gift",
            "scope": "Remind me to buy Maya's gift before Friday.",
            "kinds": ["reminder", "commitment", "checklist", "note", "want", "date"],
            "people": [],
        }
    )


def plan() -> str:
    return json.dumps(
        {
            "department": "life_admin",
            "brief": "Make a reminder to buy Maya's gift, due before Friday.",
            "reply": "I've asked Life Admin for a reminder.",
        }
    )


def review(verdict: str = "accept") -> str:
    return json.dumps({"verdict": verdict, "notes": "Add a date.", "reply": "Done."})


def work(call: ProviderCall) -> str:
    cited = _OWNER_REF.findall(call.messages[0].content)
    return json.dumps(
        {
            "summary": "One reminder for Maya's gift.",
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
    return StepScript(
        router=[handoff()], plan=[plan()], work=[work, work], review=[review()]
    )


def _start(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    script: StepScript,
    limit: str | None = None,
    body: str = ASK,
) -> tuple[uuid.UUID, dict[str, str], Task]:
    _install(client, script)
    owner, h = _owner(engine, settings, limit)
    r = client.post("/chat/messages", headers=h, json={"body": body})
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    return owner, h, task


def _bodies(engine: Engine, task: Task) -> list[str]:
    with Session(engine) as db:
        rows = db.scalars(
            select(Message)
            .where(Message.task_id == task.id)
            .order_by(Message.created_at, Message.id)
        ).all()
        return [m.body for m in rows]


def _pauses(engine: Engine, task: Task) -> list[PlanConfirmation]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(PlanConfirmation)
                .where(PlanConfirmation.task_id == task.id)
                .order_by(PlanConfirmation.created_at)
            )
        )


def _actions(engine: Engine, owner: uuid.UUID, prefix: str) -> list[AuditLogEntry]:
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


def test_every_plan_message_ends_with_its_budget_line(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Under the owner's amount the turn runs as before, and the plan
    message says, in code's words, the most the rest of the turn may spend."""
    script = _script()
    _owner_id, _, task = _start(client, migrated_engine, app_settings, script, "100")
    assert script.seen == ["router", "plan", "work", "verify", "review"]
    plan_message = next(b for b in _bodies(migrated_engine, task) if "Life Admin" in b)
    reply, line = plan_message.split("\n\n")
    assert reply == "I've asked Life Admin for a reminder."
    found = LINE.fullmatch(line)
    assert found is not None, line
    estimate, left = (Decimal(g) for g in found.groups())
    assert Decimal(0) < estimate < Decimal(5)
    assert left <= Decimal(5)  # rounded down, never shown as more
    assert _pauses(migrated_engine, task) == []


def test_a_turn_above_the_limit_waits_before_its_department(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = _script()
    owner, h, task = _start(client, migrated_engine, app_settings, script, "0.05")
    assert script.seen == ["router", "plan"]  # the department never ran
    (pause,) = _pauses(migrated_engine, task)
    assert pause.status == "pending" and pause.owner_id == owner
    assert json.loads(pause.plan) == {
        "department": "life_admin",
        "brief": "Make a reminder to buy Maya's gift, due before Friday.",
    }
    estimate = plan_cost.dollars(pause.estimate_usd)
    assert _bodies(migrated_engine, task)[-1] == plan_cost.PAUSED.format(
        estimate=estimate, limit="0.05"
    )
    # The plan message carries the same estimate.
    assert any(f"up to ${estimate} of" in b for b in _bodies(migrated_engine, task))
    r = client.get(f"/tasks/{task.id}/confirmation", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == str(pause.id)
    assert (r.json()["estimate_usd"], r.json()["limit_usd"]) == (estimate, "0.05")
    (paused,) = _actions(migrated_engine, owner, "plan.paused")
    assert paused.details == {
        "confirmation": f"plan_confirmation:{pause.id}",
        "estimate_usd": estimate,
        "limit_usd": "0.05",
    }


def test_go_ahead_runs_the_stored_plan_once_within_its_amount(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = _script()
    owner, h, task = _start(client, migrated_engine, app_settings, script, "0.05")
    (pause,) = _pauses(migrated_engine, task)
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert (r.status_code, r.json()) == (202, {"status": "confirmed"})
    # The stored plan ran: no second plan call, and the result is shown.
    assert script.seen == ["router", "plan", "work", "verify", "review"]
    assert "Buy Maya's gift" in "\n".join(_bodies(migrated_engine, task))
    (row,) = _pauses(migrated_engine, task)
    assert row.status == "consumed"
    assert [e.action for e in _actions(migrated_engine, owner, "plan.")] == [
        "plan.paused",
        "plan.confirmed",
        "plan.resumed",
    ]
    # The envelope was released: no open hold is left behind.
    with Session(migrated_engine) as db:
        open_holds = db.scalars(
            select(LlmUsage).where(
                LlmUsage.owner_id == owner, LlmUsage.status == "reserved"
            )
        ).all()
    assert all(h.reserved_usd == 0 for h in open_holds)
    # The same tap again does nothing.
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert (r.status_code, r.json()["detail"]) == (409, "used")
    assert script.seen == ["router", "plan", "work", "verify", "review"]
    assert client.get(f"/tasks/{task.id}/confirmation", headers=h).json() is None


def test_a_confirmed_amount_is_never_topped_up(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """If what is left of the confirmed amount can't cover the next call,
    the turn stops with the budget note, though the day has plenty left."""
    script = _script()
    _owner_id, h, task = _start(client, migrated_engine, app_settings, script, "0.05")
    (pause,) = _pauses(migrated_engine, task)
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(PlanConfirmation)
            .where(PlanConfirmation.id == pause.id)
            .values(estimate_usd=Decimal("0.01"))
        )
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert r.status_code == 202, r.text
    assert script.seen == ["router", "plan"]  # not one department call
    assert _bodies(migrated_engine, task)[-1] == orchestrator.BUDGET_REACHED


def test_a_new_message_replaces_the_pause(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(router=[handoff()], plan=[plan(), plan()])
    owner, h, task = _start(client, migrated_engine, app_settings, script, "0.05")
    (old,) = _pauses(migrated_engine, task)
    r = client.post(
        f"/tasks/{task.id}/messages", headers=h, json={"body": "and a card too"}
    )
    assert r.status_code == 201, r.text
    first, second = _pauses(migrated_engine, task)
    assert (first.id, first.status, second.status) == (old.id, "superseded", "pending")
    r = client.post(f"/tasks/{task.id}/confirm/{old.id}", headers=h)
    assert (r.status_code, r.json()["detail"]) == (409, "other_turn")
    assert script.seen == ["router", "plan", "plan"]
    (refused,) = _actions(migrated_engine, owner, "plan.confirm_refused")
    assert refused.details == {"reason": "other_turn", "task": f"task:{task.id}"}


# --- Business turns ---------------------------------------------------------------


def biz_script() -> StepScript:
    def research(call: ProviderCall) -> str:
        cited = _OWNER_REF.findall(call.messages[0].content)[:1]
        return json.dumps(
            {
                "summary": "Churn and margins.",
                "findings": [{"text": "Churn was 4% last quarter.", "sources": cited}],
                "options": [],
                "questions": [],
            }
        )

    return StepScript(
        router=[
            json.dumps(
                {
                    "route": "business_ceo",
                    "reply": "",
                    "task_title": "Pricing",
                    "scope": "Help me decide on pricing from my notes.",
                    "kinds": ["finding", "option"],
                    "people": [],
                    "needs": [],
                }
            )
        ],
        business_plan=[
            json.dumps(
                {
                    "department": "strategy_research",
                    "brief": "Pull the facts out of the notes.",
                    "reply": "I've asked Strategy & Research.",
                }
            )
        ],
        research=[research],
        business_review=[
            json.dumps({"verdict": "accept", "notes": "", "reply": "Here it is."})
        ],
    )


def test_a_business_turn_waits_and_then_runs_its_research(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The Business CEO records its plan before pausing, so the confirmed
    run must still run the department (not treat the question as answered)."""
    script = biz_script()
    _owner_id, h, task = _start(
        client, migrated_engine, app_settings, script, "0.05", BIZ_ASK
    )
    assert script.seen == ["router", "business_plan"]
    (pause,) = _pauses(migrated_engine, task)
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert r.status_code == 202, r.text
    assert script.seen == [
        "router",
        "business_plan",
        "research",
        "verify",
        "business_review",
    ]
    assert "Churn was 4% last quarter." in "\n".join(_bodies(migrated_engine, task))
    # A later pass with nothing new runs nothing again.
    assert _pauses(migrated_engine, task)[0].status == "consumed"


# --- the estimate ----------------------------------------------------------------


def test_the_estimate_covers_every_round_and_grows_with_the_thread() -> None:
    gateway = Gateway(
        RoleModels(models=DEFAULT_MODELS), FakeProvider(), FakeSpendGuard()
    )

    def estimate(rounds: int, thread: list[ThreadMessage]) -> Decimal:
        return plan_cost.turn_estimate_usd(
            gateway,
            ceo=Ceo.PERSONAL,
            department=Department.LIFE_ADMIN,
            scope="s",
            brief="b",
            thread=thread,
            rounds=rounds,
        )

    short = [ThreadMessage(role="user", text="hi", source_id="message:1")]
    long = [ThreadMessage(role="user", text="x" * 20_000, source_id="message:1")]
    assert estimate(2, short) == 2 * estimate(1, short)
    assert estimate(2, long) > estimate(2, short)
    # Facts or read pages passed in make it bigger too.
    assert plan_cost.turn_estimate_usd(
        gateway,
        ceo=Ceo.BUSINESS,
        department=Department.STRATEGY_RESEARCH,
        scope="s",
        brief="b",
        thread=short,
        rounds=2,
        extra="page " * 5_000,
    ) > estimate(2, short)


def test_the_budget_line_rounds_the_cap_up_and_what_is_left_down() -> None:
    assert plan_cost.budget_line(Decimal("0.123"), Decimal("4.999")) == (
        "Model budget: up to $0.13 of $4.99 left today."
    )
    assert plan_cost.budget_line(None, Decimal("4.999")) == (
        "Model budget: nothing more for this reply ($4.99 left today)."
    )
    assert plan_cost.budget_line(Decimal("0.5"), None) == "Model budget: up to $0.50."


# --- Settings ----------------------------------------------------------------------


def test_the_ask_first_amount_setting(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    default = plan_cost.dollars(plan_cost.DEFAULT_CONFIRM_ABOVE_USD)
    r = client.get("/settings/spending", headers=h)
    assert r.json() == {
        "confirm_above_usd": default,
        "default_usd": default,
        "is_default": True,
    }
    # Lowering never needs a recent passkey.
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(AuthSession)
            .where(AuthSession.owner_id == owner)
            .values(authenticated_at=datetime.now(UTC) - timedelta(hours=1))
        )
    r = client.put("/settings/spending", headers=h, json={"confirm_above_usd": "0.10"})
    assert r.status_code == 200, r.text
    assert r.json()["confirm_above_usd"] == "0.10"
    # Raising does: a stolen session can't let turns spend more unasked.
    r = client.put("/settings/spending", headers=h, json={"confirm_above_usd": "5"})
    assert (r.status_code, r.json()["detail"]) == (403, "step_up_required")
    for bad in ("-1", "101", "0.001"):
        r = client.put("/settings/spending", headers=h, json={"confirm_above_usd": bad})
        assert r.status_code == 422, bad
    (changed,) = _actions(migrated_engine, owner, "settings.confirm_above_usd")
    assert changed.details == {"from": default, "to": "0.10"}
    assert client.get("/settings/spending").status_code == 401
