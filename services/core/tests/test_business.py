"""Business CEO turn on a task (#132, #133, #134): routing, the run,
scope, verification, rendering. Against Postgres, with the fake model."""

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
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_agents import strategy_research
from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import business, orchestrator, personal
from jarvis_core.db.models import (
    AuditLogEntry,
    Device,
    LlmUsage,
    Message,
    Task,
    TaskRun,
    User,
    UserSettings,
    Verification,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

ASK = (
    "Help me decide on pricing. Churn was 4% last quarter and margins are thin. "
    "A price rise might push churn up."
)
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


def _install(client: TestClient, provider: FakeProvider) -> FakeProvider:
    app: Any = client.app
    with app.state.engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    guard = DbSpendGuard(
        app.state.session_factory,
        Limits(daily_usd=Decimal(5), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def handoff(**kw: Any) -> str:
    base: dict[str, Any] = {
        "route": "business_ceo",
        "reply": "",
        "task_title": "Pricing",
        "scope": "Help me decide on pricing from my notes.",
        "kinds": ["finding", "option"],
        "people": [],
        "needs": [],
    }
    base.update(kw)
    return json.dumps(base)


def plan(**kw: str) -> str:
    base = {
        "cost": "free",
        "department": "strategy_research",
        "brief": "Pull the facts and lay out the pricing options.",
        "reply": "I've asked Strategy & Research to lay this out.",
    }
    base.update(kw)
    return json.dumps(base)


def review(**kw: str) -> str:
    base = {"verdict": "accept", "notes": "", "reply": "Here is what your notes say."}
    base.update(kw)
    return json.dumps(base)


def research(
    call: ProviderCall,
    *,
    sources: list[str] | None = None,
    findings: bool = True,
    options: bool = True,
    extra: dict[str, Any] | None = None,
    cost: dict[str, Any] | None = None,
) -> str:
    """A Strategy & Research answer citing the owner messages it was shown."""
    cited = (
        sources
        if sources is not None
        else _OWNER_REF.findall(call.messages[0].content)[:1]
    )
    answer: dict[str, Any] = {
        "summary": "Your notes on pricing.",
        "findings": [{"text": "Churn was 4% last quarter.", "sources": cited}]
        if findings
        else [],
        "options": [
            {
                "name": "Raise prices",
                "cost": cost or {"level": "free", "text": "", "sources": []},
                "free_alternative": None,
                "points": [
                    {"stance": "pro", "text": "Margins are thin.", "sources": cited},
                    {
                        "stance": "con",
                        "text": "A price rise might push churn up.",
                        "sources": cited,
                    },
                ],
            }
        ]
        if options
        else [],
        "questions": ["What do competitors charge?"],
    }
    answer.update(extra or {})
    return json.dumps(answer)


def _start(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    script: StepScript,
    body: str = ASK,
) -> tuple[uuid.UUID, dict[str, str], FakeProvider, Task]:
    provider = _install(client, FakeProvider(responder=script))
    owner, h = _owner(engine, settings)
    r = client.post("/chat/messages", headers=h, json={"body": body})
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


def _audit(engine: Engine, owner: uuid.UUID, *actions: str) -> list[AuditLogEntry]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(AuditLogEntry)
                .where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action.in_(
                        actions or ("agent.plan", "agent.work", "agent.review")
                    ),
                )
                .order_by(AuditLogEntry.seq)
            ).all()
        )


def test_business_request_is_planned_researched_verified_and_reviewed(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()],
        business_plan=[plan()],
        research=[research],
        business_review=[review()],
    )
    owner, h, provider, task = _start(client, migrated_engine, app_settings, script)

    assert task.ceo == "business"
    assert script.seen == [
        "router",
        "business_plan",
        "research",
        "verify",
        "business_review",
    ]
    notes = _thread(migrated_engine, task)
    reply, final = notes[-2].body, notes[-1].body
    assert reply.startswith("Here is what your notes say.")
    assert personal.QUESTIONS_HEADER in reply
    assert "- What do competitors charge?" in reply
    assert reply.endswith(personal.REPLY_NOT_VERIFIED)
    assert final == (
        f"{business.FINDINGS_HEADER}\n"
        "- Churn was 4% last quarter. [I1]\n"
        "\n"
        f"{business.OPTIONS_HEADER}\n"
        "- Raise prices (Unknown)\n"
        "  - For: Margins are thin. [I2]\n"
        "  - Against: A price rise might push churn up. [I3]"
    )

    # The department saw the origin message by ref, never its id.
    work_call = next(c for c in provider.calls if StepScript.step_of(c) == "research")
    assert f"[S1] owner: {ASK}" in work_call.messages[0].content
    assert str(task.origin_message_id) not in work_call.messages[0].content

    entries = _audit(migrated_engine, owner)
    assert [(e.actor, e.action) for e in entries] == [
        ("agent:business_ceo", "agent.plan"),
        ("agent:strategy_research", "agent.work"),
        ("agent:business_ceo", "agent.review"),
    ]
    assert entries[0].details["prompt"] == "business_ceo_plan@3"
    assert entries[1].details["findings"] == 1
    assert entries[1].details["points"] == 2
    assert entries[2].details["level"] == "L3"
    assert "Churn" not in json.dumps([e.details for e in entries])

    # The verification sits on the rendered findings, one claim per point.
    items = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    shown, said = items[0], items[1]
    assert said["verification"] is None
    claims = shown["verification"].pop("claims")
    assert [c["ref"] for c in claims] == ["I1", "I2", "I3"]
    origin = f"message:{task.origin_message_id}"
    assert all(c["sources"][0]["ref"] == origin for c in claims)
    assert shown["verification"]["passed"] is True
    assert [lv["level"] for lv in shown["verification"]["levels"]] == [
        "L0",
        "L1",
        "L2",
        "L3",
    ]
    with Session(migrated_engine) as db:
        (row,) = db.scalars(
            select(Verification).where(Verification.owner_id == owner)
        ).all()
        assert row.subject == business.SUBJECT
        roles = sorted(
            r.role
            for r in db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner))
        )
    assert roles == ["ceo", "ceo", "department", "router", "verifier"]


def test_a_personal_request_still_goes_to_the_personal_ceo(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Control for the business route: the Phase 2 path is unchanged."""
    script = StepScript(
        router=[
            json.dumps(
                {
                    "route": "personal_ceo",
                    "reply": "",
                    "task_title": "Gift",
                    "scope": "Remind me to buy Maya's gift.",
                    "kinds": ["reminder"],
                    "people": [],
                    "needs": [],
                }
            )
        ],
        plan=[
            json.dumps(
                {
                    "cost": "free",
                    "department": "none",
                    "brief": "",
                    "reply": "Which Maya?",
                }
            )
        ],
    )
    _, _, _, task = _start(
        client, migrated_engine, app_settings, script, "remind me about Maya's gift"
    )
    assert task.ceo == "personal"
    assert script.seen == ["router", "plan"]


def test_a_follow_up_stays_with_the_tasks_ceo(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A follow-up can't move a task: it goes straight to the task's CEO,
    with no router call (#324), so a business task stays with the Business
    CEO."""
    script = StepScript(
        router=[handoff()],
        business_plan=[
            plan(department="none", brief="", reply="Which product?"),
            plan(department="none", brief="", reply="Got it."),
        ],
    )
    owner, h, _, task = _start(client, migrated_engine, app_settings, script)
    r = client.post(
        f"/tasks/{task.id}/messages", headers=h, json={"body": "The main product."}
    )
    assert r.status_code == 201, r.text
    assert script.seen == ["router", "business_plan", "business_plan"]
    with Session(migrated_engine) as db:
        tasks = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    assert [(t.id, t.ceo) for t in tasks] == [(task.id, "business")]


def test_bad_research_leaves_the_business_note(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def foreign(call: ProviderCall) -> str:
        return research(call, sources=[f"message:{uuid.uuid4()}"])

    script = StepScript(
        router=[handoff()], business_plan=[plan()], research=[foreign, foreign]
    )
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    # Asked once more with the reason (#614); refused again; no verifier.
    assert script.seen == ["router", "business_plan", "research", "research"]
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", business.BUSINESS_NO_USABLE_RESULT)


@pytest.mark.parametrize(
    "reviews",
    [
        [review(verdict="reject", notes="Out of scope.")],
        [review(verdict="revise", notes="Fix."), review(verdict="revise", notes="No.")],
    ],
    ids=["reject", "revise-twice"],
)
def test_unaccepted_research_is_never_shown(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    reviews: list[str],
) -> None:
    script = StepScript(
        router=[handoff()],
        business_plan=[plan()],
        research=[research] * len(reviews),
        business_review=reviews,
    )
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen.count("research") == len(reviews)
    thread = _thread(migrated_engine, task)
    assert (thread[-1].role, thread[-1].body) == (
        "system",
        business.BUSINESS_NOT_ACCEPTED,
    )
    assert all(business.FINDINGS_HEADER not in m.body for m in thread)


def test_a_verifier_objection_goes_back_once(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    supported = json.dumps(
        {
            "claims": [
                {"ref": f"I{i}", "verdict": "supported", "note": ""} for i in (1, 2, 3)
            ],
            "confidence": "high",
        }
    )
    unsupported = json.dumps(
        {
            "claims": [
                {"ref": "I1", "verdict": "unsupported", "note": "Not in the notes."},
                {"ref": "I2", "verdict": "supported", "note": ""},
                {"ref": "I3", "verdict": "supported", "note": ""},
            ],
            "confidence": "high",
        }
    )
    script = StepScript(
        router=[handoff()],
        business_plan=[plan()],
        research=[research, research],
        verify=[unsupported, supported],
        business_review=[review()],
    )
    owner, _, provider, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == [
        "router",
        "business_plan",
        "research",
        "verify",
        "research",
        "verify",
        "business_review",
    ]
    second = [c for c in provider.calls if StepScript.step_of(c) == "research"][1]
    assert "<revision_notes>" in second.messages[0].content
    assert business.FINDINGS_HEADER in _thread(migrated_engine, task)[-1].body
    with Session(migrated_engine) as db:
        rows = db.scalars(
            select(Verification)
            .where(Verification.owner_id == owner)
            .order_by(Verification.round)
        ).all()
    assert [(r.round, r.passed) for r in rows] == [(0, False), (1, True)]


def test_out_of_scope_options_are_held_back_and_audited(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff(kinds=["finding"])],
        business_plan=[plan()],
        research=[research],
        business_review=[review()],
    )
    owner, _, provider, task = _start(client, migrated_engine, app_settings, script)
    final = _thread(migrated_engine, task)[-1].body
    assert "- Churn was 4% last quarter. [I1]" in final  # control: in scope
    assert "Raise prices" not in final
    assert "1 entry outside what you asked for was held back" in final
    (entry,) = _audit(migrated_engine, owner, "scope.blocked")
    assert entry.actor == "system" and entry.target == f"task:{task.id}"
    assert entry.details["blocked"] == [
        {"item": 2, "kind": "option", "reason": "kind_not_in_scope"}
    ]
    verify_call = next(c for c in provider.calls if StepScript.step_of(c) == "verify")
    assert "Raise prices" not in verify_call.messages[0].content  # not verified


def test_when_everything_is_out_of_scope_the_department_is_told_why(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def only_options(call: ProviderCall) -> str:
        free = {"level": "free", "text": "No cost", "sources": ["S1"]}
        return research(call, findings=False, extra={"questions": []}, cost=free)

    script = StepScript(
        router=[handoff(kinds=["finding"])],
        business_plan=[plan()],
        research=[only_options, only_options],
    )
    _, _, provider, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == ["router", "business_plan", "research", "research"]
    second = [c for c in provider.calls if StepScript.step_of(c) == "research"][1]
    assert "asks only for finding" in second.messages[0].content
    last = _thread(migrated_engine, task)[-1]
    assert (last.role, last.body) == ("system", business.BUSINESS_NOT_ACCEPTED)


def test_kill_switch_stops_a_business_run(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def plan_then_pause(call: ProviderCall) -> str:
        with Session(migrated_engine) as db, db.begin():
            db.execute(update(UserSettings).values(kill_switch=True))
        return plan()

    script = StepScript(router=[handoff()], business_plan=[plan_then_pause])
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == ["router", "business_plan"]  # no department call
    assert _thread(migrated_engine, task)[-1].body == orchestrator.PAUSED_MID_RUN


def test_task_ceo_is_checked_by_the_database(migrated_engine: Engine) -> None:
    with Session(migrated_engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(Task(owner_id=uid, title="t"))  # control: defaults to personal
        db.flush()
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == uid)).all()
        assert task.ceo == "personal"
    with pytest.raises(IntegrityError), Session(migrated_engine) as db, db.begin():
        db.add(Task(owner_id=uid, title="t", ceo="finance"))
        db.flush()


def test_render_marks_every_line_with_its_claim() -> None:
    result = strategy_research.parse_result(
        research(ProviderCall("m", "", (), 1, "low"), sources=["S1"]),  # type: ignore[arg-type]
        {"S1": "message:a"},
    )
    claims = business.claims_of(result)
    body = business.render_result(result)
    assert body is not None
    for claim in claims:
        assert f"[{claim.ref}]" in body
    assert [c.kind for c in claims] == ["finding", "option_pro", "option_con"]
    assert business.render_result(result, held_back=2) is not None
    empty = strategy_research.ResearchResult("s", (), (), ("q",))
    assert business.render_result(empty) is None


def test_a_follow_up_with_scope_fields_still_reaches_the_task_ceo(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Review finding 2: a follow-up whose routing names people or the other
    CEO's kinds isn't refused; those fields are dropped, the scope stays."""
    script = StepScript(
        router=[
            handoff(),
            handoff(people=["Sam"], task_title="", scope=""),
            handoff(route="personal_ceo", kinds=["finding", "reminder"]),
        ],
        business_plan=[
            plan(department="none", brief="", reply="Which product?"),
            plan(department="none", brief="", reply="Sam's proposal, noted."),
            plan(department="none", brief="", reply="Noted."),
        ],
    )
    owner, h, _, task = _start(client, migrated_engine, app_settings, script)
    for body in ("What about Sam's proposal?", "And remind me later."):
        r = client.post(f"/tasks/{task.id}/messages", headers=h, json={"body": body})
        assert r.status_code == 201, r.text
    assert script.seen.count("business_plan") == 3
    bodies = [m.body for m in _thread(migrated_engine, task)]
    assert orchestrator.NOT_UNDERSTOOD not in bodies
    assert any(b.startswith("Sam's proposal, noted.") for b in bodies)
    with Session(migrated_engine) as db:
        (row,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
        assert (row.ceo, row.scope_kinds, row.scope_people) == (
            "business",
            ["finding", "option"],
            None,
        )


def test_the_plan_reply_is_marked_unverified(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()],
        business_plan=[plan(department="none", brief="", reply="Acme charges $49.")],
    )
    _, _, _, task = _start(client, migrated_engine, app_settings, script)
    body = _thread(migrated_engine, task)[-1].body
    first, line = body.rsplit("\n", 1)
    assert first == f"Acme charges $49.\n\n{personal.REPLY_NOT_VERIFIED}"
    # The code-written budget line: no department, so nothing more (ADR 0043).
    assert line.startswith("Model budget: nothing more for this reply")


def test_scope_kinds_fail_closed() -> None:
    hand_made = Task(owner_id=uuid.uuid4(), title="t", scope_kinds=[])
    personal_kinds = Task(owner_id=uuid.uuid4(), title="t", scope_kinds=["reminder"])
    findings = Task(owner_id=uuid.uuid4(), title="t", scope_kinds=["finding", "x"])
    assert business.scope_kinds(hand_made) == business.ALL_KINDS
    assert business.scope_kinds(personal_kinds) == frozenset()
    assert business.scope_kinds(findings) == {"finding"}


def test_l0_checks_claim_kinds_behind_the_scope_guard() -> None:
    from datetime import date

    from jarvis_verify import l0

    result = strategy_research.parse_result(
        research(ProviderCall("m", "", (), 1, "low"), sources=["S1"]),  # type: ignore[arg-type]
        {"S1": "message:a"},
    )
    claims = business.claims_of(result)
    only_findings = business.claim_kinds(frozenset({"finding"}))
    check = l0(
        claims,
        owns=lambda s: True,
        today=date(2026, 12, 4),
        allowed_kinds=only_findings,
    )
    assert not check.passed
    assert {p.partition(":")[2] for p in check.problems} == {"kind_not_allowed"}
    both = business.claim_kinds(business.ALL_KINDS)
    ok = l0(claims, owns=lambda s: True, today=date(2026, 12, 4), allowed_kinds=both)
    assert ok.passed  # control


def test_migration_makes_existing_tasks_personal(
    db_url: str, migrated_engine: Engine
) -> None:
    """Definition of done row 2: rows from before 0026 become personal, and
    the column is not null with a server default."""
    from sqlalchemy import inspect

    from jarvis_core.migrate import downgrade, upgrade

    uid, old, new = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        downgrade(db_url, "0025")
        with migrated_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, owner_id, display_name) "
                    "VALUES (:u, :u, 'o')"
                ),
                {"u": uid},
            )
            conn.execute(
                text("INSERT INTO tasks (id, owner_id, title) VALUES (:t, :u, 't')"),
                {"t": old, "u": uid},
            )
    finally:
        upgrade(db_url)
    with migrated_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO tasks (id, owner_id, title) VALUES (:t, :u, 't')"),
            {"t": new, "u": uid},
        )
        rows: dict[uuid.UUID, str] = dict(
            conn.execute(
                text("SELECT id, ceo FROM tasks WHERE owner_id = :u"), {"u": uid}
            ).all()
        )
    assert rows == {old: "personal", new: "personal"}
    (col,) = [
        c for c in inspect(migrated_engine).get_columns("tasks") if c["name"] == "ceo"
    ]
    assert col["nullable"] is False


# --- #168: L0 and L1 failures go back once, through the business run ----------------

TIMED_ASK = (
    "Help me plan the launch. The partner call is at 15:00 UTC on 2026-12-10 "
    "and churn was 4% last quarter."
)


def _timed_research(time_text: str) -> Any:
    def answer(call: ProviderCall) -> str:
        cited = _OWNER_REF.findall(call.messages[0].content)[:1]
        return json.dumps(
            {
                "summary": "The launch plan.",
                "findings": [
                    {"text": f"The partner call is at {time_text}.", "sources": cited}
                ],
                "options": [],
                "questions": [],
            }
        )

    return answer


def test_an_l1_time_zone_failure_goes_back_once(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The finding restates a UTC time as if it were the owner's (New York):
    L1 refuses it before any L2 call, and the corrected answer passes."""
    supported = json.dumps(
        {
            "claims": [{"ref": "I1", "verdict": "supported", "note": ""}],
            "confidence": "high",
        }
    )
    script = StepScript(
        router=[handoff(kinds=["finding"])],
        business_plan=[plan()],
        research=[
            _timed_research("15:00 on 2026-12-10"),  # wrong zone
            _timed_research("10:00 on 2026-12-10"),  # 15:00 UTC in New York
        ],
        verify=[supported],
        business_review=[review()],
    )
    owner, _, provider, _task = _start(
        client, migrated_engine, app_settings, script, body=TIMED_ASK
    )
    assert script.seen == [
        "router",
        "business_plan",
        "research",
        "research",  # back once, with notes; no L2 call for the bad round
        "verify",
        "business_review",
    ]
    second = [c for c in provider.calls if StepScript.step_of(c) == "research"][1]
    assert "<revision_notes>" in second.messages[0].content
    with Session(migrated_engine) as db:
        rows = db.scalars(
            select(Verification)
            .where(Verification.owner_id == owner)
            .order_by(Verification.round)
        ).all()
    assert [(r.round, r.passed) for r in rows] == [(0, False), (1, True)]


def test_an_l0_source_not_owned_failure_goes_back_once(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cited source the owner doesn't own (here: the ownership lookup says
    so for the first round) fails L0 and goes back once as notes."""
    from jarvis_core import verification

    rounds = {"n": 0}
    real = verification.owner_sources

    def owner_sources(db: Session, owner_id: uuid.UUID) -> Any:
        rounds["n"] += 1
        owns = real(db, owner_id)
        return (lambda source: False) if rounds["n"] == 1 else owns

    monkeypatch.setattr(verification, "owner_sources", owner_sources)
    script = StepScript(
        router=[handoff()],
        business_plan=[plan()],
        research=[research, research],
        business_review=[review()],
    )
    owner, _, _, _task = _start(client, migrated_engine, app_settings, script)
    assert script.seen == [
        "router",
        "business_plan",
        "research",
        "research",
        "verify",
        "business_review",
    ]
    with Session(migrated_engine) as db:
        (failed, passed) = db.scalars(
            select(Verification)
            .where(Verification.owner_id == owner)
            .order_by(Verification.round)
        ).all()
    assert (failed.round, failed.passed, passed.passed) == (0, False, True)
    l0 = next(lv for lv in failed.levels if lv["level"] == "L0")
    assert any("source_not_owned" in p for p in l0["problems"])


# --- #339: the claim check on Business replies and department questions ------------
def test_business_questions_and_replies_get_the_claim_check(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A department question is model text shown to the owner: a send or
    post claim in it is replaced by code's words. "We" is the owner's
    business, and business words like "bookings" aren't claims."""
    plan_reply = (
        "We emailed the prospects yesterday, so I've asked Strategy & Research "
        "why bookings fell."
    )

    def asks(call: ProviderCall) -> str:
        return research(
            call,
            extra={
                "questions": [
                    "I've posted the survey on LinkedIn: should I wait for replies?",
                    "Which months did bookings fall?",
                ]
            },
        )

    script = StepScript(
        router=[handoff()],
        business_plan=[plan(reply=plan_reply)],
        research=[asks],
        business_review=[review()],
    )
    owner, _, _, task = _start(client, migrated_engine, app_settings, script)
    bodies = [m.body for m in _thread(migrated_engine, task)]
    assert any(b.startswith(plan_reply) for b in bodies)
    reply = bodies[-2]
    assert "LinkedIn" not in reply
    assert (
        "- " + personal.CLAIM_REFUSED.format(what="post or publish anything for you")
        in reply
    )
    assert "- Which months did bookings fall?" in reply
    refused = _audit(migrated_engine, owner, "agent.claim_refused")
    assert [(e.actor, e.details) for e in refused] == [
        ("system", {"by": "agent:strategy_research", "claim_refused": ["posts"]})
    ]


def test_questions_only_business_replies_get_the_claim_check(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#339 review: the questions-only path (#329) shows department questions
    with no review; they are checked like every other model text."""

    def asks(call: ProviderCall) -> str:
        return research(
            call,
            findings=False,
            options=False,
            extra={"questions": ["Message sent to Alex! Which region?", "Which year?"]},
        )

    script = StepScript(router=[handoff()], business_plan=[plan()], research=[asks])
    owner, _, _, task = _start(client, migrated_engine, app_settings, script)
    assert "business_review" not in script.seen  # no review on this path
    last = _thread(migrated_engine, task)[-1].body
    assert last.startswith(business.QUESTIONS_ONLY)
    assert "Alex" not in last and "- Which year?" in last
    assert "- " + personal.CLAIM_REFUSED.format(what="send messages for you") in last
    refused = _audit(migrated_engine, owner, "agent.claim_refused")
    assert [(e.actor, e.details) for e in refused] == [
        ("system", {"by": "agent:strategy_research", "claim_refused": ["messages"]})
    ]


def test_a_stopped_step_keeps_its_claim_check(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The CEO's plan reply claims a post; the department's result is then
    not accepted, so the step stops and its note is posted. The checked
    reply, its audit and the stop note all survive the stop (#339, #355)."""
    plan_reply = "I've posted the survey on LinkedIn and asked Strategy & Research."
    reject = json.dumps({"verdict": "reject", "notes": "No.", "reply": "Not good."})
    script = StepScript(
        router=[handoff()],
        business_plan=[plan(reply=plan_reply)],
        research=[research],
        business_review=[reject],
    )
    owner, _, _, task = _start(client, migrated_engine, app_settings, script)
    bodies = [m.body for m in _thread(migrated_engine, task)]
    assert not any("LinkedIn" in b for b in bodies)  # the claim never shows
    assert any(
        b.startswith(
            personal.CLAIM_REFUSED.format(what="post or publish anything for you")
        )
        for b in bodies
    )
    assert bodies[-1] == business.BUSINESS_NOT_ACCEPTED  # the stop note, once
    assert bodies.count(business.BUSINESS_NOT_ACCEPTED) == 1
    refused = _audit(migrated_engine, owner, "agent.claim_refused")
    assert [e.details["by"] for e in refused] == ["agent:business_ceo"]
    (stopped,) = _audit(migrated_engine, owner, "business.step_stopped")
    assert stopped.details == {"step": "work"}


def test_a_stopped_business_step_is_the_runs_outcome(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#392 review: the step posts its own note, then stops the run with
    ``posted=True``; that note is still recorded as the one that ended it."""
    reject = json.dumps({"verdict": "reject", "notes": "No.", "reply": "Not good."})
    script = StepScript(
        router=[handoff()],
        business_plan=[plan()],
        research=[research],
        business_review=[reject],
    )
    _, h, _, task = _start(client, migrated_engine, app_settings, script)
    with Session(migrated_engine) as db:
        (run,) = db.scalars(select(TaskRun).where(TaskRun.task_id == task.id)).all()
        assert run.outcome == "stopped" and run.note_id is not None
        note = db.get(Message, run.note_id)
        assert note is not None and note.body == business.BUSINESS_NOT_ACCEPTED
    turn = client.get(f"/tasks/{task.id}/turn", headers=h).json()
    assert turn == {"state": "stopped", "note": business.BUSINESS_NOT_ACCEPTED}


def test_the_post_response_links_the_task_it_started(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#362: the "Open it" link shows at once, not after the next refresh."""
    script = StepScript(
        router=[handoff()],
        business_plan=[plan()],
        research=[research],
        business_review=[review()],
    )
    _install(client, FakeProvider(responder=script))
    owner, h = _owner(migrated_engine, app_settings)
    r = client.post("/chat/messages", headers=h, json={"body": ASK})
    assert r.status_code == 201, r.text
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    mine, *replies = r.json()["messages"]
    assert mine["role"] == "user" and mine["started_task"] == str(task.id)
    assert replies and all(m["started_task"] is None for m in replies)
    # The same as the thread shows on the next load.
    items = client.get("/chat/messages", headers=h).json()["items"]
    again = next(m for m in items if m["id"] == mine["id"])
    assert again["started_task"] == mine["started_task"]


def test_a_plan_that_isnt_free_briefs_the_department_to_find_a_free_way(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """ADR 0043 D2: the plan's cost is recorded, and when it isn't free code
    adds the free-first instruction to the brief the department gets. A
    free plan's brief is passed as written."""
    from jarvis_agents.personal_ceo import FREE_FIRST

    for cost, briefed in (("paid", True), ("free", False)):
        script = StepScript(
            router=[handoff()],
            business_plan=[plan(cost=cost)],
            research=[research],
            business_review=[review()],
        )
        owner, _h, provider, _task = _start(
            client, migrated_engine, app_settings, script
        )
        work_call = next(
            c for c in provider.calls if StepScript.step_of(c) == "research"
        )
        assert (FREE_FIRST in work_call.messages[0].content) is briefed
        (planned,) = [
            e for e in _audit(migrated_engine, owner) if e.action == "agent.plan"
        ]
        assert planned.details["cost"] == cost


def test_option_costs_are_stored_and_old_results_render_as_before() -> None:
    """ADR 0043 D3: an option's cost and free way survive storage; a
    result stored before costs existed has none and renders as it did."""
    from jarvis_agents.output import AgentOutputError
    from jarvis_agents.strategy_research import parse_result

    known = {"S1": "message:00000000-0000-4000-8000-000000000001"}
    option = {
        "name": "Paid host",
        "points": [{"stance": "pro", "text": "Fast.", "sources": ["S1"]}],
        "cost": {"level": "paid", "text": "A monthly plan", "sources": ["S1"]},
        "free_alternative": {"text": "A static free tier", "sources": ["S1"]},
    }
    answer = {
        "summary": "Hosting.",
        "findings": [],
        "options": [option],
        "questions": [],
    }
    result = parse_result(json.dumps(answer), known)
    again = business.research_from_json(business.research_json(result))
    assert again.options == result.options
    shown = business.render_result(again)
    assert shown is not None
    assert "- Paid host (Costs money)" in shown
    assert "  - Cost: A monthly plan [I2]" in shown
    assert "  - Free way: A static free tier [I3]" in shown
    old = json.loads(business.research_json(result))
    for o in old["options"]:
        del o["cost"], o["free_alternative"]
    legacy = business.research_from_json(json.dumps(old))
    assert business.render_result(legacy) == (
        f"{business.OPTIONS_HEADER}\n- Paid host\n  - For: Fast. [I1]"
    )
    # A cost citing something the department wasn't shown, or an unknown
    # level, refuses the result like any unsourced claim (rule 6).
    for bad in (
        {"level": "paid", "text": "x", "sources": ["S9"]},
        {"level": "cheap", "text": "", "sources": []},
        {"level": "paid", "text": ""},
    ):
        broken = {**answer, "options": [{**option, "cost": bad}]}
        with pytest.raises(AgentOutputError):
            parse_result(json.dumps(broken), known)


def test_the_board_sees_costs_and_refs_stay_in_step() -> None:
    """Review of #419 slice b2: cost and free-way claims sit between
    options' points, so the Board's refs must count them, and the Board
    sees each option's cost. Cost text with no source is held back and
    the owner is told."""
    from jarvis_agents.strategy_research import parse_result

    s1, s2 = (f"message:00000000-0000-4000-8000-00000000000{i}" for i in (1, 2))
    known = {"S1": s1, "S2": s2}
    answer = {
        "summary": "Hosting.",
        "findings": [],
        "options": [
            {  # sorted second: paid after metered
                "name": "Big host",
                "points": [{"stance": "con", "text": "Slow.", "sources": ["S2"]}],
                "cost": {"level": "paid", "text": "A monthly plan", "sources": []},
                "free_alternative": {"text": "The laptop", "sources": ["S2"]},
            },
            {
                "name": "Host tier",
                "points": [{"stance": "pro", "text": "Fast.", "sources": ["S1"]}],
                "cost": {"level": "metered", "text": "No setup fee", "sources": ["S1"]},
                "free_alternative": {"text": "A static free tier", "sources": ["S1"]},
            },
        ],
        "questions": [],
    }
    result = parse_result(json.dumps(answer), known)
    data = business.board_input("s", [], result)
    options = json.loads(data.data)["options"]
    assert [o["name"] for o in options] == ["Host tier", "Big host"]
    assert options[0]["cost"] == "Free up to a limit"
    assert options[0]["cost_text"]["ref"] == "I2"
    assert options[0]["free_way"]["ref"] == "I3"
    # Its text was held back, so its level is unchecked: Unknown.
    assert options[1]["cost"] == "Unknown"
    assert "cost_text" not in options[1]  # held back: it cited nothing
    assert options[1]["points"][0]["ref"] == "I4"
    assert data.claims["I4"] == (s2,)
    assert options[1]["free_way"]["ref"] == "I5"
    shown = business.render_result(result)
    assert shown is not None
    assert "  - Against: Slow. [I4]" in shown
    assert "A monthly plan" not in shown
    assert shown.endswith(business.COSTS_HELD.format(n=1, what="note", were="was"))


def test_each_draft_shows_its_cost_and_its_cost_text_is_a_claim() -> None:
    """ADR 0043 D3 for Marketing & Content: a label per draft, the cited
    cost text as a claim right after the draft's facts (same order as the
    rendered refs), and the owner told when uncited text was held back."""
    from jarvis_agents.marketing_content import parse_result

    s1 = "message:00000000-0000-4000-8000-000000000001"
    body = "We cut onboarding to 3 days. Try it!"

    def draft(title: str, cost: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": "post",
            "title": title,
            "audience": "",
            "channel": "LinkedIn",
            "cost": cost,
            "body": body,
            "facts": [{"text": "We cut onboarding to 3 days.", "sources": ["S1"]}],
        }

    answer = {
        "summary": "Two posts.",
        "drafts": [
            draft("Ad", {"level": "paid", "text": "A boosted post", "sources": ["S1"]}),
            draft("Post", {"level": "free", "text": "No fee", "sources": []}),
        ],
        "questions": [],
    }
    result = parse_result(json.dumps(answer), {"S1": s1})
    claims = business.content_claims(result)
    assert [(c.ref, c.kind) for c in claims] == [
        ("I1", "draft_fact"),
        ("I2", "draft_cost"),
        ("I3", "draft_fact"),
    ]
    assert claims[1].sources == (s1,)
    # The label goes to the desk inside the claim it is shown with.
    assert claims[1].text == "Ad: Costs money. A boosted post"
    assert {c.kind for c in claims} <= business.claim_kinds(frozenset({"draft"}))
    shown = business.render_drafts(result)
    assert shown is not None
    assert "  Cost: Costs money. A boosted post [I2]" in shown
    # Its text cited nothing, so it was held back and "free" is unchecked.
    assert "  Cost: Unknown\n" in shown
    assert "No fee" not in shown
    assert shown.endswith(business.COSTS_HELD.format(n=1, what="note", were="was"))
    refs = [int(n) for n in re.findall(r"\[I(\d+)\]", shown)]
    assert refs == [1, 2, 3]


def test_a_cost_label_is_shown_only_inside_a_checked_claim() -> None:
    """Rule 6 for the label: "Free" next to cited text saying it costs
    $50 a day goes to the desk as one claim, so L2 can refuse it. With no
    cited text the model's level is unchecked and shows as Unknown."""
    from jarvis_agents.strategy_research import parse_result

    known = {"S1": "message:00000000-0000-4000-8000-000000000001"}

    def option(cost: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": "Boosted post",
            "points": [{"stance": "pro", "text": "Reach.", "sources": ["S1"]}],
            "cost": cost,
            "free_alternative": None,
        }

    for cost, label, claim in (
        (
            {"level": "free", "text": "Boosting costs $50 a day", "sources": ["S1"]},
            "Free",
            "Boosted post: Free. Boosting costs $50 a day",
        ),
        ({"level": "free", "text": "", "sources": []}, "Unknown", None),
    ):
        answer = {
            "summary": "Reach.",
            "findings": [],
            "options": [option(cost)],
            "questions": ["Is there a budget?"],
        }
        result = parse_result(json.dumps(answer), known)
        shown = business.render_result(result)
        assert shown is not None
        assert f"- Boosted post ({label})" in shown
        costs = [c for c in business.claims_of(result) if c.kind == "option_cost"]
        assert [c.text for c in costs] == ([claim] if claim else [])
