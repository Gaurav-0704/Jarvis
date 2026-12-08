"""Marketing & Content drafts and the Board on business tasks (#138, #141),
and the #174 follow-ups. Against Postgres, with the fake model."""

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
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_core import business, orchestrator, personal
from jarvis_core.db.models import (
    AuditLogEntry,
    BusinessResult,
    ContentDraft,
    Device,
    LlmUsage,
    Message,
    Task,
    User,
    UserSettings,
    Verification,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

_OWNER_REF = re.compile(r"\[(S\d+)\] owner:")
NOTES = (
    "My notes: churn was 4% last quarter, margins are thin, and we cut "
    "onboarding to 3 days."
)
BODY = "We cut onboarding to 3 days. Try it this week!"


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        # A high ask-first amount: a question with "Ask the board" carries the
        # Board's envelope (ADR 0043 D4); pausing is tested in test_plan_cost.
        db.add(
            UserSettings(
                owner_id=uid,
                assistant_name="Friday",
                kill_switch=False,
                confirm_above_usd=Decimal(100),
            )
        )
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _install(client: TestClient, script: StepScript, daily: str = "5") -> FakeProvider:
    app: Any = client.app
    with app.state.engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    guard = DbSpendGuard(
        app.state.session_factory,
        Limits(daily_usd=Decimal(daily), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    provider = FakeProvider(responder=script)
    app.state.gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    return provider


def handoff(kinds: list[str] | None = None) -> str:
    return json.dumps(
        {
            "route": "business_ceo",
            "reply": "",
            "task_title": "Launch",
            "scope": "Work on my launch from my notes.",
            "kinds": kinds or ["finding", "option", "draft"],
            "people": [],
            "needs": [],
        }
    )


def plan(department: str) -> str:
    return json.dumps(
        {
            "cost": "free",
            "department": department,
            "brief": "From the notes.",
            "reply": "On it.",
        }
    )


ACCEPT = json.dumps({"verdict": "accept", "notes": "", "reply": "Here it is."})


def _cite(call: ProviderCall) -> list[str]:
    return _OWNER_REF.findall(call.messages[0].content)[:1]


def drafts(call: ProviderCall, **draft: Any) -> str:
    d: dict[str, Any] = {
        "kind": "post",
        "title": "Faster onboarding",
        "audience": "founders",
        "channel": "LinkedIn",
        "cost": {"level": "free", "text": "", "sources": []},
        "body": BODY,
        "facts": [{"text": "We cut onboarding to 3 days.", "sources": _cite(call)}],
    }
    d.update(draft)
    return json.dumps({"summary": "One post.", "drafts": [d], "questions": []})


def research(call: ProviderCall, options: int = 2) -> str:
    cited = _cite(call)
    names = ["Raise prices", "Keep prices", "Cut prices"][:options]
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
                        {"stance": "pro", "text": "Margins are thin.", "sources": cited}
                    ],
                }
                for n in names
            ],
            "questions": [],
        }
    )


def member(pick: str, option: str = "Raise prices", ref: str = "I1") -> str:
    return json.dumps(
        {
            "pick": pick,
            "points": [
                {
                    "option": option,
                    "stance": "for",
                    "text": "Churn was 4% last quarter.",
                    "sources": [ref],
                }
            ],
        }
    )


def _chat(
    client: TestClient, engine: Engine, owner: uuid.UUID, h: dict[str, str], body: str
) -> Task:
    r = client.post("/chat/messages", headers=h, json={"body": body})
    assert r.status_code == 201, r.text
    with Session(engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    return task


def _bodies(engine: Engine, task_id: uuid.UUID) -> list[str]:
    with Session(engine) as db:
        return [
            m.body
            for m in db.scalars(
                select(Message)
                .where(Message.task_id == task_id)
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


# --- Marketing & Content ------------------------------------------------------


def test_drafts_are_verified_rendered_and_kept_as_drafts(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()],
        business_plan=[plan("marketing_content")],
        content=[drafts],
        business_review=[ACCEPT],
    )
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, h, NOTES)
    assert script.seen == [
        "router",
        "business_plan",
        "content",
        "verify",
        "business_review",
    ]
    final = _bodies(migrated_engine, task.id)[-1]
    assert final.startswith(business.DRAFTS_HEADER)
    assert "Post: Faster onboarding (founders · LinkedIn)" in final
    assert "  We cut onboarding to 3 days. Try it this week!" in final
    assert "  - We cut onboarding to 3 days. [I1]" in final

    items = client.get("/drafts", headers=h).json()["items"]
    (d,) = items
    assert (d["kind"], d["title"], d["body"], d["status"], d["edited"]) == (
        "post",
        "Faster onboarding",
        BODY,
        "draft",
        False,
    )
    assert d["task_id"] == str(task.id)
    msgs = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    shown = next(m for m in msgs if m["id"] == d["message_id"])
    assert shown["verification"]["passed"] is True
    (created,) = _audit(migrated_engine, owner, "draft.created")
    assert created.details == {"drafts": [f"draft:{d['id']}"]}
    with Session(migrated_engine) as db:  # sealed at rest
        raw = db.execute(
            text("SELECT body, title FROM content_drafts WHERE id = :i"), {"i": d["id"]}
        ).one()
    assert "onboarding" not in raw.body and "onboarding" not in raw.title


def test_a_draft_can_be_edited_and_discarded_by_its_owner_only(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    _, other = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        row = ContentDraft(
            owner_id=owner,
            kind="email",
            title="Hello",
            audience="",
            channel="",
            body="Dear all, secret launch copy.",
        )
        db.add(row)
        db.flush()
        draft_id = row.id
    path = f"/drafts/{draft_id}"
    for method, url, body in (
        ("GET", path, None),
        ("PATCH", path, {"body": "x"}),
        ("POST", f"{path}/discard", None),
    ):
        r = client.request(method, url, headers=other, json=body)
        assert r.status_code == 404, (method, r.status_code)
    assert client.get(path, headers=h).status_code == 200  # control

    r = client.patch(path, headers=h, json={"body": "Dear all, new copy."})
    assert r.status_code == 200 and r.json()["edited"] is True
    assert r.json()["body"] == "Dear all, new copy."
    assert client.patch(path, headers=h, json={}).status_code == 422
    r = client.post(f"{path}/discard", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "discarded"
    assert client.patch(path, headers=h, json={"title": "x"}).status_code == 409
    assert client.get("/drafts", headers=h).json()["items"] == []
    gone = client.get("/drafts", headers=h, params={"status": "discarded"}).json()
    assert [i["id"] for i in gone["items"]] == [str(draft_id)]
    entries = _audit(migrated_engine, owner, "draft.")
    assert [(e.action, e.details) for e in entries] == [
        ("draft.edited", {"fields": ["body"]}),
        ("draft.discarded", {}),
    ]
    assert "copy" not in json.dumps([e.details for e in entries])


def test_no_route_in_the_app_sends_posts_publishes_or_schedules(
    app_settings: Settings,
) -> None:
    """Walks every route of the whole app, not only the drafts router
    (coordinator review): nothing sends, posts, publishes, schedules or
    shares, and the drafts routes are exactly read, edit and discard."""
    from jarvis_core.app import create_app

    routes = _all_routes(create_app(app_settings))
    assert ("GET", "/health") in routes  # control: the router walk sees routes
    assert len(routes) > 40  # control: the whole app was walked
    words = ("send", "post", "publish", "schedule", "share", "tweet")
    outbound = [
        (m, p)
        for m, p in routes
        if any(w in seg for seg in p.lower().split("/") for w in words)
    ]
    assert outbound == []
    assert {(m, p) for m, p in routes if p.startswith("/drafts")} == {
        ("GET", "/drafts"),
        ("GET", "/drafts/{draft_id}"),
        ("PATCH", "/drafts/{draft_id}"),
        ("POST", "/drafts/{draft_id}/discard"),
    }


def test_a_draft_patch_with_an_unknown_field_is_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        row = ContentDraft(
            owner_id=owner, kind="post", title="t", audience="", channel="", body="b"
        )
        db.add(row)
        db.flush()
        draft_id = row.id
    r = client.patch(f"/drafts/{draft_id}", headers=h, json={"status": "published"})
    assert r.status_code == 422
    r = client.patch(
        f"/drafts/{draft_id}", headers=h, json={"body": "b2", "publish": True}
    )
    assert r.status_code == 422
    ok = client.patch(f"/drafts/{draft_id}", headers=h, json={"body": "b2"})  # control
    assert ok.status_code == 200


def test_drafts_outside_the_scope_are_held_back_and_not_stored(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    def with_question(call: ProviderCall) -> str:
        data = json.loads(drafts(call))
        data["questions"] = ["Which channel do you want?"]
        return json.dumps(data)

    script = StepScript(
        router=[handoff(["finding"])],
        business_plan=[plan("marketing_content")],
        content=[with_question],
    )
    provider = _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, h, NOTES)
    # Only a question is left: no verifier and no CEO review (#174).
    assert script.seen == ["router", "business_plan", "content"]
    last = _bodies(migrated_engine, task.id)[-1]
    assert business.QUESTIONS_ONLY in last
    assert "- Which channel do you want?" in last
    assert "1 entry outside what you asked for was held back" in last
    assert last.endswith(personal.REPLY_NOT_VERIFIED)
    assert BODY not in last
    assert client.get("/drafts", headers=h).json()["items"] == []
    (blocked,) = _audit(migrated_engine, owner, "scope.blocked")
    assert blocked.details["blocked"] == [
        {"item": 1, "kind": "draft", "reason": "kind_not_in_scope"}
    ]
    assert len(provider.calls) == 3


# --- the Board -----------------------------------------------------------------


def _research_task(
    client: TestClient,
    engine: Engine,
    settings: Settings,
    board_script: dict[str, Any],
    options: int = 2,
) -> tuple[uuid.UUID, dict[str, str], StepScript, FakeProvider, Task]:
    script = StepScript(
        router=[handoff()],
        business_plan=[plan("strategy_research")],
        research=[lambda c: research(c, options)],
        business_review=[ACCEPT, *board_script.pop("business_review", [])],
        **board_script,
    )
    provider = _install(client, script)
    owner, h = _owner(engine, settings)
    task = _chat(client, engine, owner, h, NOTES)
    return owner, h, script, provider, task


def _ask(client: TestClient, h: dict[str, str], task: Task) -> None:
    r = client.post(
        f"/tasks/{task.id}/messages", headers=h, json={"body": "Ask the board"}
    )
    assert r.status_code == 201, r.text


def test_the_board_weighs_the_options_and_code_picks(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    views = [
        member("Raise prices"),
        member("Keep prices", "Keep prices", "I3"),
        member("Raise prices", ref="S1"),
        member("Raise prices"),
        member("Keep prices", "Keep prices", "I3"),
        member("Raise prices", ref="S1"),
    ]
    owner, h, script, provider, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {"board": views, "business_review": [ACCEPT]},
    )
    with Session(migrated_engine) as db:
        (kept,) = db.scalars(
            select(BusinessResult).where(BusinessResult.owner_id == owner)
        )
        assert (
            "Raise prices"
            not in db.execute(
                text("SELECT body FROM business_results WHERE id = :i"), {"i": kept.id}
            ).scalar_one()
        )  # sealed
    script.seen.clear()
    _ask(client, h, task)

    # No router call: code recognised the request.
    assert script.seen == ["board"] * 6 + ["verify", "business_review"]
    board_calls = [c for c in provider.calls if StepScript.step_of(c) == "board"]
    assert all("<other_views>" not in c.messages[0].content for c in board_calls[:3])
    assert all("<other_views>" in c.messages[0].content for c in board_calls[3:])
    seats = [c.system.split("You are the ")[1].split(".")[0] for c in board_calls]
    assert seats == ["Advocate", "Skeptic", "Owner's lens"] * 2

    bodies = _bodies(migrated_engine, task.id)
    assert orchestrator.BOARD_REPLY in bodies
    final = bodies[-1]
    assert final.startswith(business.BOARD_HEADER)
    assert "Board's pick: Raise prices (2 of 3)" in final
    assert "Skeptic picked Keep prices (dissent)" in final
    assert "Advocate picked Raise prices\n" in final
    msgs = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    ver = msgs[0]["verification"]
    assert ver["passed"] is True and len(ver["claims"]) == 3
    with Session(migrated_engine) as db:
        rows = db.scalars(
            select(LlmUsage.role).where(
                LlmUsage.owner_id == owner,
                LlmUsage.role == "board",
                LlmUsage.status == "settled",  # the six calls, not the envelope
            )
        ).all()
    assert len(rows) == 6

    outcome = _audit(migrated_engine, owner, "board.outcome")[0].details
    assert outcome == {"pick": "1", "votes": {"1": 2, "2": 1}, "dissents": ["skeptic"]}
    views_audit = _audit(migrated_engine, owner, "board.view")
    assert [(e.details["member"], e.details["round"]) for e in views_audit] == [
        ("advocate", 1),
        ("skeptic", 1),
        ("owners_lens", 1),
        ("advocate", 2),
        ("skeptic", 2),
        ("owners_lens", 2),
    ]
    everything = json.dumps([e.details for e in _audit(migrated_engine, owner, "")])
    assert "Raise prices" not in everything and "Churn" not in everything


def test_a_split_board_has_no_pick(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    views = [
        member("Raise prices"),
        member("Keep prices", "Keep prices", "I3"),
        member("none"),
    ]
    _, h, _, _, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {"board": views * 2, "business_review": [ACCEPT]},
    )
    _ask(client, h, task)
    final = _bodies(migrated_engine, task.id)[-1]
    assert "No pick: the board is split." in final
    assert "(dissent)" not in final
    assert "Owner's lens picked none of them" in final


@pytest.mark.parametrize(
    ("options", "daily", "note", "reason"),
    [
        (1, "5", business.BOARD_TOO_FEW_OPTIONS, "too_few_options"),
        (2, "0.05", business.BOARD_NO_BUDGET, "budget"),
    ],
)
def test_the_board_refuses_to_start(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    options: int,
    daily: str,
    note: str,
    reason: str,
) -> None:
    owner, h, script, _, task = _research_task(
        client, migrated_engine, app_settings, {}, options=options
    )
    # The budget left for the Board (the research turn itself had room).
    _install(client, script, daily)
    script.seen.clear()
    _ask(client, h, task)
    assert script.seen == []  # not one board call
    assert _bodies(migrated_engine, task.id)[-1] == note
    (refused,) = _audit(migrated_engine, owner, "board.refused")
    assert refused.details["reason"] == reason
    assert refused.details["request"].startswith("message:")


def test_the_board_needs_research_first(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    script = StepScript(
        router=[handoff()],
        business_plan=[
            json.dumps(
                {"cost": "free", "department": "none", "brief": "", "reply": "Which?"}
            )
        ],
    )
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, h, NOTES)
    _ask(client, h, task)
    assert _bodies(migrated_engine, task.id)[-1] == business.BOARD_NO_RESEARCH
    assert "board" not in script.seen


def test_a_forged_board_source_stops_the_board(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    forged = member("Raise prices", ref=f"message:{uuid.uuid4()}")
    _, h, script, _, task = _research_task(
        client, migrated_engine, app_settings, {"board": [forged]}
    )
    script.seen.clear()
    _ask(client, h, task)
    assert script.seen == ["board"]  # refused at the first view
    assert _bodies(migrated_engine, task.id)[-1] == business.BUSINESS_NO_USABLE_RESULT


def test_an_unverified_board_is_not_shown(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    views = [member("Raise prices")] * 6
    objection = json.dumps(
        {
            "claims": [
                {"ref": f"I{i}", "verdict": "unsupported", "note": "no"}
                for i in (1, 2, 3)
            ],
            "confidence": "high",
        }
    )
    owner, h, _, _, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {"board": views, "verify": [_all_ok(5), objection]},  # costs are claims too
    )
    _ask(client, h, task)
    bodies = _bodies(migrated_engine, task.id)
    assert bodies[-1] == business.BOARD_NOT_VERIFIED
    assert not any(b.startswith(business.BOARD_HEADER) for b in bodies)
    with Session(migrated_engine) as db:
        subjects = db.scalars(
            select(Verification.subject).where(Verification.owner_id == owner)
        ).all()
    assert sorted(subjects) == [business.BOARD_SUBJECT, business.SUBJECT]


def _all_ok(n: int = 3) -> str:
    return json.dumps(
        {
            "claims": [
                {"ref": f"I{i}", "verdict": "supported", "note": ""}
                for i in range(1, n + 1)
            ],
            "confidence": "high",
        }
    )


def test_ask_the_board_in_a_personal_task_goes_to_its_ceo(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Only a business task has a Board; in a personal task the words are a
    follow-up for the Personal CEO (#324), never the Board."""
    script = StepScript(
        plan=[
            json.dumps(
                {"cost": "free", "department": "none", "brief": "", "reply": "Noted."}
            )
        ]
    )
    _install(client, script)
    _, h = _owner(migrated_engine, app_settings)
    task_id = client.post("/tasks", headers=h, json={"title": "T"}).json()["id"]
    r = client.post(
        f"/tasks/{task_id}/messages", headers=h, json={"body": "Ask the board"}
    )
    assert r.status_code == 201
    assert script.seen == ["plan"]


def test_tasks_say_which_ceo_works_them(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        db.add(Task(owner_id=owner, title="b", ceo="business"))
    client.post("/tasks", headers=h, json={"title": "p"})
    items = client.get("/tasks", headers=h).json()["items"]
    assert sorted((t["title"], t["ceo"]) for t in items) == [
        ("b", "business"),
        ("p", "personal"),
    ]


def test_a_draft_of_pure_copy_still_goes_through_l3_and_is_kept(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Review B1: a draft with no facts has no claims, but it is still
    reviewed (L3) before it is shown and stored."""
    script = StepScript(
        router=[handoff()],
        business_plan=[plan("marketing_content")],
        content=[lambda c: drafts(c, body="Join our demo day!", facts=[])],
        business_review=[ACCEPT],
    )
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, h, NOTES)
    assert script.seen == ["router", "business_plan", "content", "business_review"]
    final = _bodies(migrated_engine, task.id)[-1]
    assert final.startswith(business.DRAFTS_HEADER) and "Join our demo day!" in final
    (d,) = client.get("/drafts", headers=h).json()["items"]
    assert d["body"] == "Join our demo day!"


def test_a_rejected_draft_is_not_kept(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    reject = json.dumps({"verdict": "reject", "notes": "Off brief.", "reply": ""})
    script = StepScript(
        router=[handoff()],
        business_plan=[plan("marketing_content")],
        content=[drafts],
        business_review=[reject],
    )
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, h, NOTES)
    assert _bodies(migrated_engine, task.id)[-1] == business.BUSINESS_NOT_ACCEPTED
    assert client.get("/drafts", headers=h).json()["items"] == []


def test_ask_the_board_on_a_closed_task_goes_to_the_router(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Review M2: no "Asking the board" promise on a task that won't run."""
    script = StepScript(
        router=[
            json.dumps(
                {
                    "route": "reply",
                    "reply": "It's closed.",
                    "task_title": "",
                    "scope": "",
                    "kinds": [],
                    "people": [],
                    "needs": [],
                }
            )
        ]
    )
    _install(client, script)
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        task = Task(owner_id=owner, title="b", ceo="business", status="done")
        db.add(task)
        db.flush()
        task_id = task.id
    r = client.post(
        f"/tasks/{task_id}/messages", headers=h, json={"body": "Ask the board"}
    )
    assert r.status_code == 201
    assert script.seen == ["router"]
    assert orchestrator.BOARD_REPLY not in _bodies(migrated_engine, task_id)


def _open_holds(engine: Engine, owner: uuid.UUID) -> list[LlmUsage]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(LlmUsage).where(
                    LlmUsage.owner_id == owner, LlmUsage.status == "reserved"
                )
            )
        )


def test_the_board_holds_its_budget_so_another_task_cant_take_it(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Coordinator review: the Board's worst case is held before round 1.
    During round 1 another task takes *everything* the owner has left, and
    keeps it. That hold succeeds (the envelope is already counted as spent),
    and the Board still finishes, because its calls draw from the envelope.
    Without the envelope the other task would take the Board's money and a
    later Board call would be refused (switch-it-off: PR #198)."""
    app: Any = client.app
    other: dict[str, Any] = {}

    def first_member(call: ProviderCall) -> str:
        guard = app.state.gateway._guard
        left = min(p.remaining_usd for p in guard.summary(other["owner"]))
        assert left > 0  # control: there is money to take
        # Held until the end of the test: the Board must live without it.
        other["hold"] = guard.reserve_sync(
            other["owner"], Role.CEO, "claude-opus-5-5", left
        )
        return member("Raise prices")

    owner, h, _, _, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {
            "board": [first_member] + [member("Raise prices")] * 5,
            "business_review": [ACCEPT],
        },
    )
    other["owner"] = owner
    _ask(client, h, task)
    assert other["hold"] is not None  # the other task's hold succeeded
    assert _bodies(migrated_engine, task.id)[-1].startswith(business.BOARD_HEADER)
    with Session(migrated_engine) as db:
        settled = db.scalars(
            select(LlmUsage).where(
                LlmUsage.owner_id == owner,
                LlmUsage.role == "board",
                LlmUsage.status == "settled",
            )
        ).all()
        envelope = db.scalars(
            select(LlmUsage).where(
                LlmUsage.owner_id == owner,
                LlmUsage.role == "board",
                LlmUsage.status == "released",
            )
        ).all()
    assert len(settled) == 6 and len(envelope) == 1
    # Only the other task's hold is still open; the envelope was released.
    assert [r.id for r in _open_holds(migrated_engine, owner)] == [other["hold"].id]
    app.state.gateway._guard.release_sync(other["hold"])


def test_the_envelope_is_released_when_the_board_stops_early(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    forged = member("Raise prices", ref=f"message:{uuid.uuid4()}")
    owner, h, _, _, task = _research_task(
        client, migrated_engine, app_settings, {"board": [forged]}
    )
    _ask(client, h, task)
    assert _bodies(migrated_engine, task.id)[-1] == business.BUSINESS_NO_USABLE_RESULT
    assert _open_holds(migrated_engine, owner) == []


def test_one_request_runs_at_most_one_board(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A later pass (or another run) that sees the same "Ask the board"
    message as the newest one doesn't start a second Board."""
    owner, h, script, _, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {"board": [member("Raise prices")] * 6, "business_review": [ACCEPT]},
    )
    _ask(client, h, task)
    assert script.seen.count("board") == 6
    # Run the task again with nothing new from the owner.
    app: Any = client.app
    with Session(migrated_engine) as db, db.begin():
        run_id = personal.claim_run(db, owner_id=owner, task_id=task.id)
    assert run_id is not None
    personal.run_task(
        app.state.session_factory,
        app.state.gateway,
        owner_id=owner,
        task_id=task.id,
        run_id=run_id,
    )
    assert script.seen.count("board") == 6  # no second Board
    starts = _audit(migrated_engine, owner, "board.start")
    assert len(starts) == 1 and starts[0].details["request"].startswith("message:")


def test_the_envelope_covers_the_largest_follow_up_inputs() -> None:
    """Coordinator review: the verifier and CEO estimates are sized from the
    largest outcome (three seats, six points each) plus the thread, not from
    the Board's own input."""
    from jarvis_agents import board as board_mod
    from jarvis_agents.strategy_research import MAX_TEXT_CHARS
    from jarvis_agents.thread import ThreadMessage

    seat = business.board_input(
        "s",
        [ThreadMessage("message:a", "user", "notes " * 200)],
        business.research_from_json(
            json.dumps(
                {
                    "findings": [],
                    "options": [
                        {
                            "name": n,
                            "cost": {"level": "free", "text": "", "sources": []},
                            "free_alternative": None,
                            "points": [
                                {"stance": "pro", "text": "t", "sources": ["message:a"]}
                            ],
                        }
                        for n in ("A", "B")
                    ],
                }
            )
        ),
    )
    point = board_mod.BoardPoint(
        option="A" * 80,
        stance=board_mod.Stance.FOR,
        text="x" * MAX_TEXT_CHARS,
        sources=tuple(f"message:{uuid.uuid4()}" for _ in range(5)),
    )
    views = [
        board_mod.View(
            member=m, round=2, pick=None, points=(point,) * board_mod.MAX_POINTS
        )
        for m in board_mod.Member
    ]
    biggest = board_mod.tally(("A", "B"), views).as_data()
    _, review = business._followup_texts("Friday", seat, seat.thread)
    assert len(review) > len(biggest) + len("notes " * 200)


def _messages_then_one_pass(
    client: TestClient, engine: Engine, owner: uuid.UUID, task: Task, bodies: list[str]
) -> None:
    """Both messages land before a pass reads the thread (#192): they are
    written directly, then one run takes one pass."""
    from datetime import UTC, datetime, timedelta

    app: Any = client.app
    base = datetime.now(UTC) + timedelta(seconds=5)
    with Session(engine) as db, db.begin():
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
    with Session(engine) as db, db.begin():
        run_id = personal.claim_run(db, owner_id=owner, task_id=task.id)
    assert run_id is not None
    import anyio
    import anyio.to_thread

    def one_run() -> None:
        personal.run_task(
            app.state.session_factory,
            app.state.gateway,
            owner_id=owner,
            task_id=task.id,
            run_id=run_id,
        )

    anyio.run(lambda: anyio.to_thread.run_sync(one_run))


@pytest.mark.parametrize(
    ("bodies", "order"),
    [
        (["What about a mid tier?", "Ask the board"], ["work", "board"]),
        (["Ask the board", "What about a mid tier?"], ["board", "work"]),
    ],
)
def test_review_192_a_pass_answers_both_requests_in_order(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    bodies: list[str],
    order: list[str],
) -> None:
    views = [member("Raise prices")] * 6
    owner, _h, script, _, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {
            "board": views,
            "business_review": [ACCEPT, ACCEPT],
        },
    )
    script._steps["business_plan"].append(plan("none"))  # the question's turn
    script.seen.clear()
    _messages_then_one_pass(client, migrated_engine, owner, task, bodies)
    steps = [
        "work" if s == "business_plan" else "board"
        for s in script.seen
        if s in ("business_plan", "board")
    ]
    first_board = steps.index("board")
    assert steps[: first_board + 1].count("work") == (1 if order[0] == "work" else 0)
    assert steps.count("work") == 1  # the question is answered once
    assert steps.count("board") == 6  # one Board, not two
    # A later pass answers nothing twice.
    script.seen.clear()
    _messages_then_one_pass(client, migrated_engine, owner, task, [])
    assert script.seen == []


def test_review_329_a_board_that_cant_start_doesnt_swallow_the_question(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """ "Ask the board" (no research yet: refused) then a question: the
    refusal note is kept and the question is still answered in this pass."""
    script = StepScript(
        router=[handoff()],
        business_plan=[plan("none"), plan("none")],
    )
    _install(client, script)
    owner, _h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, _h, NOTES)
    script.seen.clear()
    _messages_then_one_pass(
        client,
        migrated_engine,
        owner,
        task,
        ["Ask the board", "What about a mid tier?"],
    )
    assert script.seen == ["business_plan"]  # the question's turn ran
    bodies = _bodies(migrated_engine, task.id)
    assert bodies.count(business.BOARD_NO_RESEARCH) == 1  # the note, once
    # The turn is still recorded as stopped (review of #329).
    (stopped,) = _audit(migrated_engine, owner, "business.step_stopped")
    assert stopped.details == {"step": "board"}
    (refused,) = _audit(migrated_engine, owner, "board.refused")
    assert refused.details["reason"] == "no_research"


def test_review_329_a_failed_question_still_runs_the_board_now_not_later(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A question whose research isn't accepted, then "Ask the board": the
    Board runs in this pass, and a later unrelated message doesn't start it."""
    reject = json.dumps({"verdict": "reject", "notes": "No.", "reply": "Not good."})
    owner, _h, script, _, task = _research_task(
        client,
        migrated_engine,
        app_settings,
        {
            "board": [member("Raise prices")] * 6,
            "business_review": [reject, ACCEPT],
        },
    )
    script._steps["business_plan"].extend([plan("strategy_research"), plan("none")])
    script._steps["research"].append(lambda c: research(c, 2))
    script.seen.clear()
    _messages_then_one_pass(
        client,
        migrated_engine,
        owner,
        task,
        ["Compare a mid tier too.", "Ask the board"],
    )
    assert script.seen.count("board") == 6  # ran now, after the failed question
    bodies = _bodies(migrated_engine, task.id)
    # The question's note comes first, then the Board's answer (review of #355).
    note = bodies.index(business.BUSINESS_NOT_ACCEPTED)
    board_at = next(
        i for i, b in enumerate(bodies) if b.startswith(business.BOARD_HEADER)
    )
    assert note < board_at
    script.seen.clear()
    _messages_then_one_pass(client, migrated_engine, owner, task, ["Thanks."])
    assert "board" not in script.seen  # never fires on an unrelated message


def test_the_board_does_not_start_without_time_left_in_the_run(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A research pass and a Board pass share a run's deadline (#193): a
    Board that couldn't finish doesn't start, and holds nothing."""
    from datetime import timedelta

    owner, h, script, _, task = _research_task(
        client, migrated_engine, app_settings, {}
    )
    monkeypatch.setattr(personal._Run, "time_left", lambda self: timedelta(minutes=2))
    script.seen.clear()
    _ask(client, h, task)
    assert script.seen == []  # not one board call
    assert _bodies(migrated_engine, task.id)[-1] == business.BOARD_NO_TIME
    (refused,) = _audit(migrated_engine, owner, "board.refused")
    assert refused.details["reason"] == "no_time"


def test_review_208_the_envelope_covers_the_verifier_after_the_board() -> None:
    """The verifier's input after a Board, with every final point at its
    worst, fits inside the size the envelope was held for (#208)."""
    from dataclasses import replace

    from jarvis_verify.verifier import render

    from jarvis_agents import board, prompts
    from jarvis_agents.pricing import estimate_input_tokens
    from jarvis_agents.thread import ThreadMessage

    thread = [ThreadMessage("message:a", "user", "Churn is 4%; margins thin.")]
    seat = board.BoardInput(
        scope="Pick a pricing option.",
        thread=thread,
        options=("Raise prices", "Keep prices"),
        claims={"I1": ("message:a",)},
        data="{}",
    )
    views = []
    for member in board.Member:
        worst = board.worst_view(seat, member)
        points = tuple(replace(p, sources=("message:a",) * 5) for p in worst.points)
        views.append(replace(worst, round=2, points=points))
    outcome = board.tally(seat.options, views)
    shown, _ = render(business.board_claims(outcome), {"message:a": thread[0].text})
    actual = estimate_input_tokens(prompts.load("verifier").text + shown)
    verifier_text, _ = business._followup_texts("Friday", seat, thread)
    assert actual <= estimate_input_tokens(verifier_text)


def _all_routes(app: Any) -> set[tuple[str, str]]:
    """Every route the app serves, from its router, not its OpenAPI schema:
    API routes, routes hidden from the schema, WebSockets and mounts, with
    included routers walked (review of #198, #208)."""
    from starlette.routing import Mount, WebSocketRoute

    found: set[tuple[str, str]] = set()

    def walk(routes: Any, prefix: str) -> None:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:  # a lazily included router
                context = getattr(route, "include_context", None)
                walk(inner.routes, prefix + str(getattr(context, "prefix", "")))
                continue
            path = prefix + getattr(route, "path", "")
            if isinstance(route, WebSocketRoute):
                found.add(("WS", path))
            elif isinstance(route, Mount):
                found.add(("MOUNT", path))
            else:
                methods = getattr(route, "methods", None) or set()
                found.update((m, path) for m in methods if m != "HEAD")

    walk(app.routes, "")
    return found


def test_review_355_both_steps_stopped_leave_both_notes_in_order(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A question whose research isn't accepted, then "Ask the board" with
    no research to weigh: both stop, and both notes are posted, in order."""
    reject = json.dumps({"verdict": "reject", "notes": "No.", "reply": "Not good."})
    script = StepScript(
        router=[handoff()],
        business_plan=[plan("none"), plan("strategy_research")],
        research=[lambda c: research(c, 2)],
        business_review=[reject],
    )
    _install(client, script)
    owner, _h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, _h, NOTES)
    _messages_then_one_pass(
        client, migrated_engine, owner, task, ["Compare a mid tier.", "Ask the board"]
    )
    bodies = _bodies(migrated_engine, task.id)
    first = bodies.index(business.BUSINESS_NOT_ACCEPTED)
    second = bodies.index(business.BOARD_NO_RESEARCH)
    assert first < second  # in the order the requests arrived
    steps = [
        e.details["step"]
        for e in _audit(migrated_engine, owner, "business.step_stopped")
    ]
    assert steps == ["work", "board"]


def _pause(engine: Engine, owner: uuid.UUID) -> None:
    with Session(engine) as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == owner)
            .values(kill_switch=True)
        )


def test_review_340_a_paused_question_skips_the_board(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The kill switch is turned on during the question's turn: the
    question stops at the next gate, the Board after it doesn't start (no
    budget held, no board.start), and the pause note is left once."""
    owner, _h, script, _, task = _research_task(
        client, migrated_engine, app_settings, {"board": [member("Raise prices")] * 6}
    )

    def plan_then_pause(call: ProviderCall) -> str:
        _pause(migrated_engine, owner)
        return plan("strategy_research")

    script._steps["business_plan"].append(plan_then_pause)
    script.seen.clear()
    _messages_then_one_pass(
        client,
        migrated_engine,
        owner,
        task,
        ["Compare a mid tier too.", "Ask the board"],
    )
    assert script.seen == ["business_plan"]  # no research, no Board member
    bodies = _bodies(migrated_engine, task.id)
    assert bodies.count(orchestrator.PAUSED_MID_RUN) == 1
    assert _audit(migrated_engine, owner, "board.") == []
    steps = [
        e.details["step"]
        for e in _audit(migrated_engine, owner, "business.step_stopped")
    ]
    assert steps == ["work"]


def test_review_340_a_paused_board_records_no_start_and_skips_the_question(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The kill switch is on before "Ask the board" and a question: the
    Board checks the gate before holding budget or recording a start, and
    the question after it doesn't run. One pause note."""
    owner, _h, script, _, task = _research_task(
        client, migrated_engine, app_settings, {"board": [member("Raise prices")] * 6}
    )
    _pause(migrated_engine, owner)
    script.seen.clear()
    _messages_then_one_pass(
        client,
        migrated_engine,
        owner,
        task,
        ["Ask the board", "What about a mid tier?"],
    )
    assert script.seen == []
    bodies = _bodies(migrated_engine, task.id)
    assert bodies.count(orchestrator.PAUSED_MID_RUN) == 1
    assert _audit(migrated_engine, owner, "board.") == []
    steps = [
        e.details["step"]
        for e in _audit(migrated_engine, owner, "business.step_stopped")
    ]
    assert steps == ["board"]


def test_review_340_turn_stops_are_the_kill_switch_and_the_budget() -> None:
    """Only stops that hold for the whole turn skip the later steps; a
    refused or rejected step still lets the other request run (#329)."""
    assert {
        orchestrator.PAUSED_MID_RUN,
        orchestrator.BUDGET_REACHED,
    } == business.TURN_STOPS
    # The raw notes the steps raise (not their display text) don't end it.
    for raw in (
        personal.NOT_ACCEPTED,
        personal.NO_USABLE_RESULT,
        business.BOARD_NO_RESEARCH,
        business.BOARD_TOO_FEW_OPTIONS,
        business.BOARD_NO_TIME,
        business.BOARD_NO_BUDGET,
    ):
        assert raw not in business.TURN_STOPS


def test_review_340_a_paused_board_with_no_research_leaves_no_trace(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The gate comes before the Board's own refusals: with the kill switch
    on and no research yet, the owner gets the pause note only, and there
    is no board.refused (or any board.*) audit."""
    script = StepScript(router=[handoff()], business_plan=[plan("none")])
    _install(client, script)
    owner, _h = _owner(migrated_engine, app_settings)
    task = _chat(client, migrated_engine, owner, _h, NOTES)
    _pause(migrated_engine, owner)
    script.seen.clear()
    _messages_then_one_pass(client, migrated_engine, owner, task, ["Ask the board"])
    assert script.seen == []
    bodies = _bodies(migrated_engine, task.id)
    assert bodies.count(orchestrator.PAUSED_MID_RUN) == 1
    assert business.BOARD_NO_RESEARCH not in bodies
    assert _audit(migrated_engine, owner, "board.") == []


def test_review_340_an_empty_budget_leaves_one_budget_note(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """ "Ask the board" then a question, with almost no budget left: the
    Board can't hold its envelope and the question can't make its first
    call. Both steps stop, but the owner gets one budget note, not two."""
    owner, _h, script, _, task = _research_task(
        client, migrated_engine, app_settings, {}
    )
    _install(client, script, "0.0001")
    script.seen.clear()
    _messages_then_one_pass(
        client,
        migrated_engine,
        owner,
        task,
        ["Ask the board", "Compare a mid tier too."],
    )
    assert script.seen == []
    bodies = _bodies(migrated_engine, task.id)
    assert bodies.count(business.BOARD_NO_BUDGET) == 1
    assert orchestrator.BUDGET_REACHED not in bodies
    steps = [
        e.details["step"]
        for e in _audit(migrated_engine, owner, "business.step_stopped")
    ]
    assert steps == ["board", "work"]
