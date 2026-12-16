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
from jarvis_core import orchestrator, personal, plan_cost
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
            "cost": "free",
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
    reply, marked = plan_message.split("\n\n")
    assert reply == "I've asked Life Admin for a reminder."
    marker, line = marked.split("\n")  # #621: the CEO's words, marked
    assert marker == personal.REPLY_NOT_VERIFIED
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
                    "cost": "free",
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


# --- the estimate holds for the largest turn ------------------------------------

WIDE = "\U0001f600"  # 4 bytes in UTF-8: the estimate counts bytes
DEPT_BYTES = 4096 * plan_cost.BYTES_PER_OUTPUT_TOKEN  # the department's output cap


class _Recording(DbSpendGuard):
    """Records every hold drawn from an envelope (a confirmed turn's calls)."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.drawn: list[Decimal] = []

    async def reserve(
        self,
        owner_id: uuid.UUID,
        role: Any,
        model: str,
        amount_usd: Decimal,
        within: Any = None,
    ) -> Any:
        if within is not None:
            self.drawn.append(amount_usd)
        return await super().reserve(owner_id, role, model, amount_usd, within)


def _install_recording(client: TestClient, script: StepScript) -> _Recording:
    app: Any = client.app
    with app.state.engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    guard = _Recording(
        app.state.session_factory,
        Limits(daily_usd=Decimal(20), monthly_usd=Decimal(50)),
        lambda *a: None,
    )
    app.state.gateway = Gateway(
        RoleModels(models=DEFAULT_MODELS), FakeProvider(responder=script), guard
    )
    return guard


def _fill(make: Any, budget: int, most: int) -> list[Any]:
    """As many of ``make(i)`` as fit in ``budget`` bytes of JSON, up to ``most``:
    a department can't write more than its output cap."""
    out: list[Any] = []
    while len(out) < most and _size([*out, make(len(out))]) < budget:
        out.append(make(len(out)))
    return out


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def _widest(limit: int, i: int) -> str:
    return f"{i} " + WIDE * (limit - len(str(i)) - 1)


def _max_turn(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    script: StepScript,
    body: str,
) -> tuple[_Recording, PlanConfirmation, Task]:
    """Pause the turn (owner limit $0.05), then confirm it and record what
    the confirmed turn drew."""
    owner, h = _owner(engine, settings, "0.05")
    guard = _install_recording(client, script)
    r = client.post("/chat/messages", headers=h, json={"body": body})
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    (pause,) = _pauses(engine, task)
    assert guard.drawn == []
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert r.status_code == 202, r.text
    return guard, pause, task


def test_the_estimate_covers_the_largest_two_round_personal_turn(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The longest owner message, the longest plan reply, a department
    result at its output cap, the longest review notes and a second round:
    what the confirmed turn actually holds never exceeds the estimate."""
    from jarvis_agents import life_admin, personal_ceo

    def big_plan(call: ProviderCall) -> str:
        return json.dumps(
            {
                "cost": "free",
                "department": "life_admin",
                "brief": "Make a reminder for Maya's gift.",
                "reply": WIDE * personal_ceo.MAX_REPLY_CHARS,
            }
        )

    def big_work(call: ProviderCall) -> str:
        cited = _OWNER_REF.findall(call.messages[0].content)[:1]

        def item(i: int) -> dict[str, Any]:
            return {
                "kind": "note",
                "text": _widest(life_admin.MAX_ITEM_CHARS, i),
                "due": "",
                "who": "",
                "direction": "none",
                "sources": cited,
            }

        summary = WIDE * life_admin.MAX_SUMMARY_CHARS
        room = DEPT_BYTES - len(summary.encode()) - 200
        items = _fill(item, room, life_admin.MAX_ITEMS)
        return json.dumps(
            {"summary": summary, "items": items, "questions": []}, ensure_ascii=False
        )

    notes = WIDE * personal_ceo.MAX_NOTES_CHARS
    revise = json.dumps({"verdict": "revise", "notes": notes, "reply": "Again."})
    script = StepScript(
        router=[handoff()],
        plan=[big_plan],
        work=[big_work, big_work],
        review=[revise, review()],
    )
    body = ASK + " " + WIDE * (8000 - len(ASK) - 1)
    guard, pause, task = _max_turn(client, migrated_engine, app_settings, script, body)
    assert script.seen == [
        "router",
        "plan",
        "work",
        "verify",
        "review",
        "work",
        "verify",
        "review",
    ]
    assert _bodies(migrated_engine, task)[-1] != orchestrator.BUDGET_REACHED
    assert len(guard.drawn) == 6
    # The turn really was large (not a trivially small one under the cap).
    assert pause.estimate_usd * Decimal("0.6") < sum(guard.drawn) <= pause.estimate_usd


def test_the_estimate_covers_the_largest_two_round_business_turn(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    from jarvis_agents import personal_ceo, strategy_research

    def big_plan(call: ProviderCall) -> str:
        return json.dumps(
            {
                "cost": "free",
                "department": "strategy_research",
                "brief": "Pull the facts out of the notes.",
                "reply": WIDE * personal_ceo.MAX_REPLY_CHARS,
            }
        )

    def big_research(call: ProviderCall) -> str:
        cited = _OWNER_REF.findall(call.messages[0].content)[:1]

        def finding(i: int) -> dict[str, Any]:
            return {
                "text": _widest(strategy_research.MAX_TEXT_CHARS, i),
                "sources": cited,
            }

        summary = WIDE * strategy_research.MAX_SUMMARY_CHARS
        room = DEPT_BYTES - len(summary.encode()) - 200
        findings = _fill(finding, room, strategy_research.MAX_FINDINGS)
        return json.dumps(
            {"summary": summary, "findings": findings, "options": [], "questions": []},
            ensure_ascii=False,
        )

    base = biz_script()
    notes = WIDE * personal_ceo.MAX_NOTES_CHARS
    script = StepScript(
        router=[base._steps["router"][0]],
        business_plan=[big_plan],
        research=[big_research, big_research],
        business_review=[
            json.dumps({"verdict": "revise", "notes": notes, "reply": "Again."}),
            json.dumps({"verdict": "accept", "notes": "", "reply": "Here it is."}),
        ],
    )
    body = BIZ_ASK + " " + WIDE * (8000 - len(BIZ_ASK) - 1)
    guard, pause, task = _max_turn(client, migrated_engine, app_settings, script, body)
    assert script.seen == [
        "router",
        "business_plan",
        "research",
        "verify",
        "business_review",
        "research",
        "verify",
        "business_review",
    ]
    assert _bodies(migrated_engine, task)[-1] != orchestrator.BUDGET_REACHED
    assert len(guard.drawn) == 6
    # The turn really was large (not a trivially small one under the cap).
    assert pause.estimate_usd * Decimal("0.6") < sum(guard.drawn) <= pause.estimate_usd


# --- the Board's envelope (ADR 0043 D4) ----------------------------------------


def _set_limit(engine: Engine, owner: uuid.UUID, limit: str) -> None:
    with Session(engine) as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == owner)
            .values(confirm_above_usd=Decimal(limit))
        )


def _one_pass(
    client: TestClient, owner: uuid.UUID, task: Task, bodies: list[str]
) -> None:
    """Owner messages land before a pass reads the thread (#192): written
    directly, then one run takes one pass."""
    import anyio
    import anyio.to_thread

    from jarvis_core import personal

    app: Any = client.app
    base = datetime.now(UTC) + timedelta(seconds=5)
    with Session(app.state.engine) as db, db.begin():
        for i, body in enumerate(bodies):
            db.add(
                Message(
                    owner_id=owner,
                    task_id=task.id,
                    role="user",
                    body=body,
                    created_at=base + timedelta(seconds=i),
                )
            )
    with Session(app.state.engine) as db, db.begin():
        run_id = personal.claim_run(db, owner_id=owner, task_id=task.id)
    assert run_id is not None

    def one_run() -> None:
        personal.run_task(
            app.state.session_factory,
            app.state.gateway,
            owner_id=owner,
            task_id=task.id,
            run_id=run_id,
        )

    anyio.run(lambda: anyio.to_thread.run_sync(one_run))


def test_a_board_asked_after_the_question_is_in_the_estimate(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A question then "Ask the board" in one pass: the estimate adds the
    Board's envelope, the Board waits with the paused work, and after "Go
    ahead" it runs within its share of the confirmed amount."""

    def research(call: ProviderCall) -> str:
        cited = _OWNER_REF.findall(call.messages[0].content)[:1]
        return json.dumps(
            {
                "summary": "Pricing.",
                "findings": [{"text": "Churn was 4% last quarter.", "sources": cited}],
                "options": [
                    {
                        "name": n,
                        "cost": {
                            "level": "free",
                            "text": "No cost to try",
                            "sources": cited,
                        },
                        "free_alternative": None,
                        "points": [
                            {"stance": "pro", "text": "Margins.", "sources": cited}
                        ],
                    }
                    for n in ("Raise prices", "Keep prices")
                ],
                "questions": [],
            }
        )

    view = json.dumps(
        {
            "pick": "Raise prices",
            "points": [
                {
                    "option": "Raise prices",
                    "stance": "for",
                    "text": "Churn was 4% last quarter.",
                    "sources": ["I1"],
                }
            ],
        }
    )
    accept = json.dumps({"verdict": "accept", "notes": "", "reply": "Here it is."})
    sr_plan = json.dumps(
        {
            "cost": "free",
            "department": "strategy_research",
            "brief": "From the notes.",
            "reply": "On it.",
        }
    )
    base = biz_script()
    script = StepScript(
        router=[base._steps["router"][0]],
        business_plan=[sr_plan, sr_plan],
        research=[research, research],
        business_review=[accept, accept, accept],
        board=[view] * 6,
    )
    owner, h, task = _start(
        client, migrated_engine, app_settings, script, "100", BIZ_ASK
    )
    _set_limit(migrated_engine, owner, "0.05")
    script.seen.clear()
    _one_pass(client, owner, task, ["What about a mid tier?", "Ask the board"])
    assert script.seen == ["business_plan"]  # paused; the Board waited
    (pause,) = _pauses(migrated_engine, task)
    assert Decimal(0) < pause.board_usd < pause.estimate_usd
    (waiting,) = _actions(migrated_engine, owner, "business.step_waiting")
    assert waiting.details == {"step": "board"}
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert r.status_code == 202, r.text
    assert script.seen.count("research") == 1
    assert script.seen.count("board") == 6  # the Board ran in its share
    assert not _actions(migrated_engine, owner, "board.refused")


def test_a_board_needing_more_than_its_share_is_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The Board's share is never raised: a Board whose envelope doesn't fit
    in it is refused (the work still ran)."""
    from jarvis_core import business

    sr_plan = json.dumps(
        {
            "cost": "free",
            "department": "strategy_research",
            "brief": "From the notes.",
            "reply": "On it.",
        }
    )
    accept = json.dumps({"verdict": "accept", "notes": "", "reply": "Here it is."})

    def research(call: ProviderCall) -> str:
        cited = _OWNER_REF.findall(call.messages[0].content)[:1]
        point = {"stance": "pro", "text": "Margins.", "sources": cited}
        no_cost = {"level": "free", "text": "No cost to try", "sources": cited}
        return json.dumps(
            {
                "summary": "Pricing.",
                "findings": [],
                "options": [
                    {
                        "name": n,
                        "points": [point],
                        "cost": no_cost,
                        "free_alternative": None,
                    }
                    for n in ("Raise", "Keep")
                ],
                "questions": [],
            }
        )

    base = biz_script()
    script = StepScript(
        router=[base._steps["router"][0]],
        business_plan=[sr_plan, sr_plan],
        research=[research, research],
        business_review=[accept, accept],
    )
    owner, h, task = _start(
        client, migrated_engine, app_settings, script, "100", BIZ_ASK
    )
    _set_limit(migrated_engine, owner, "0.05")
    _one_pass(client, owner, task, ["What about a mid tier?", "Ask the board"])
    (pause,) = _pauses(migrated_engine, task)
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(PlanConfirmation)
            .where(PlanConfirmation.id == pause.id)
            .values(board_usd=Decimal("0.01"))
        )
    script.seen.clear()
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert r.status_code == 202, r.text
    assert "board" not in script.seen and "research" in script.seen
    (refused,) = _actions(migrated_engine, owner, "board.refused")
    assert refused.details["reason"] == "budget"
    assert business.BOARD_NO_BUDGET in _bodies(migrated_engine, task)


# --- turn binding and edge cases ------------------------------------------------


def test_a_message_posted_while_planning_makes_the_pause_other_turn(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """M1 is planned; M2 lands while the plan call runs (before its own pass).
    The pause is bound to M1, the newest message the plan saw, so its
    "Go ahead" is refused: it would run a plan that never saw M2."""
    owner, h = _owner(migrated_engine, app_settings, "0.05")
    m2: dict[str, uuid.UUID] = {}

    def plan_while_m2_lands(call: ProviderCall) -> str:
        with Session(migrated_engine) as db, db.begin():
            (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
            row = Message(
                owner_id=owner, task_id=task.id, role="user", body="make it two gifts"
            )
            db.add(row)
            db.flush()
            m2["id"] = row.id
        return plan()

    script = StepScript(router=[handoff()], plan=[plan_while_m2_lands])
    _install(client, script)
    r = client.post("/chat/messages", headers=h, json={"body": ASK})
    assert r.status_code == 201, r.text
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    (pause,) = _pauses(migrated_engine, task)
    assert pause.seen_message_id == task.origin_message_id != m2["id"]
    assert client.get(f"/tasks/{task.id}/confirmation", headers=h).json() is None
    r = client.post(f"/tasks/{task.id}/confirm/{pause.id}", headers=h)
    assert (r.status_code, r.json()["detail"]) == (409, "other_turn")
    assert script.seen == ["router", "plan"]


def test_a_board_only_pass_neither_takes_nor_replaces_the_pause(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: Any,
) -> None:
    """A pass with no work step (only "Ask the board") doesn't consume a
    confirmation, and isn't a new turn, so the pause isn't superseded."""
    from jarvis_core import business, personal

    taken: list[bool] = []

    def spy(run: Any) -> Any:
        taken.append(True)
        return personal.take_resumed(run)

    monkeypatch.setattr(business, "take_resumed", spy)
    script = biz_script()
    owner, _h, task = _start(
        client, migrated_engine, app_settings, script, "0.05", BIZ_ASK
    )
    (pause,) = _pauses(migrated_engine, task)
    taken.clear()
    script.seen.clear()
    _one_pass(client, owner, task, ["Ask the board"])
    assert script.seen == []  # no research yet: the Board is refused in code
    assert taken == []
    (row,) = _pauses(migrated_engine, task)
    assert (row.id, row.status) == (pause.id, "pending")


def test_the_ask_first_amount_refuses_nan_and_infinity(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _owner_id, h = _owner(migrated_engine, app_settings)
    for bad in ("NaN", "nan", "sNaN", "Infinity", "-Infinity", "1e999"):
        r = client.put("/settings/spending", headers=h, json={"confirm_above_usd": bad})
        assert r.status_code == 422, (bad, r.text)
    r = client.put("/settings/spending", headers=h, json={"confirm_above_usd": None})
    assert r.status_code == 200, r.text


def test_two_concurrent_go_aheads_run_the_turn_once(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Two taps race on separate connections: the row lock lets one win
    (202), the other sees it used (409), and the department runs once."""
    import threading
    import time

    script = _script()
    _owner_id, h, task = _start(client, migrated_engine, app_settings, script, "0.05")
    (pause,) = _pauses(migrated_engine, task)
    url = f"/tasks/{task.id}/confirm/{pause.id}"
    codes: list[int] = []

    def tap() -> None:
        codes.append(client.post(url, headers=h).status_code)

    taps = [threading.Thread(target=tap) for _ in range(2)]
    with Session(migrated_engine) as blocker:
        # Hold the row so both requests reach its lock before either decides.
        blocker.execute(
            select(PlanConfirmation)
            .where(PlanConfirmation.id == pause.id)
            .with_for_update()
        )
        for t in taps:
            t.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with migrated_engine.connect() as conn:
                waiting = conn.scalar(
                    text("SELECT count(*) FROM pg_locks WHERE NOT granted")
                )
            if waiting is not None and waiting >= 2:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the two taps never both waited on the row")
        blocker.rollback()
    for t in taps:
        t.join(timeout=30)
    assert sorted(codes) == [202, 409]
    assert script.seen.count("work") == 1
    (row,) = _pauses(migrated_engine, task)
    assert row.status == "consumed"
