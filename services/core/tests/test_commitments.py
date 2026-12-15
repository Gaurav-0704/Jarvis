"""Commitments (#52): extraction as suggestions, the API, owner isolation."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import date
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
from jarvis_core import people
from jarvis_core.db.models import (
    AuditLogEntry,
    Commitment,
    Device,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.settings import Settings

ASK = "I told Sam I'd return his drill by Saturday, and Priya owes me the notes"
_OWNER_ID = re.compile(r"\[(S\d+)\] owner:")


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


ROUTER = json.dumps(
    {
        "route": "personal_ceo",
        "reply": "On it.",
        "task_title": "Drill and notes",
        "scope": "Track returning Sam's drill by Saturday and Priya's notes.",
        "kinds": ["reminder", "commitment", "checklist", "note", "want", "date"],
        "people": [],
    }
)
PLAN = json.dumps(
    {
        "cost": "free",
        "department": "life_admin",
        "brief": "List both promises.",
        "reply": "Asked.",
    }
)


def _review(verdict: str = "accept") -> str:
    notes = "" if verdict == "accept" else "Out of scope."
    reply = "Two promises." if verdict == "accept" else ""
    return json.dumps({"verdict": verdict, "notes": notes, "reply": reply})


def _work(call: ProviderCall) -> str:
    src = _OWNER_ID.findall(call.messages[0].content)[:1]
    return json.dumps(
        {
            "summary": "Two promises.",
            "items": [
                {
                    "kind": "commitment",
                    "text": "Return the drill",
                    "due": "2026-11-28",
                    "who": "Sam",
                    "direction": "by_me",
                    "sources": src,
                },
                {
                    "kind": "commitment",
                    "text": "Send the notes",
                    "due": "",
                    "who": "Priya",
                    "direction": "to_me",
                    "sources": src,
                },
                {
                    "kind": "reminder",
                    "text": "Find the drill case",
                    "due": "",
                    "who": "",
                    "direction": "none",
                    "sources": src,
                },
            ],
            "questions": [],
        }
    )


def _chat(
    client: TestClient, engine: Engine, settings: Settings, review: str = ""
) -> tuple[uuid.UUID, dict[str, str]]:
    script = StepScript(
        router=[ROUTER], plan=[PLAN], work=[_work], review=[review or _review()]
    )
    _install(client, FakeProvider(responder=script))
    owner, h = _owner(engine, settings)
    assert (
        client.post("/chat/messages", headers=h, json={"body": ASK}).status_code == 201
    )
    return owner, h


def _rows(engine: Engine, owner: uuid.UUID) -> list[Commitment]:
    with Session(engine) as db:
        rows = db.scalars(select(Commitment).where(Commitment.owner_id == owner))
        return sorted(rows, key=lambda r: r.what)  # sealed: sort in code


def _seed(engine: Engine, owner: uuid.UUID, status: str = "suggested") -> uuid.UUID:
    with Session(engine) as db, db.begin():
        row = Commitment(
            owner_id=owner,
            who="Sam",
            what="Return the drill",
            direction="by_me",
            status=status,
            source_ref="message:x",
            person_id=people.person_for(db, owner, "Sam").id,
        )
        db.add(row)
        db.flush()
        return row.id


def _audit(engine: Engine, owner: uuid.UUID, prefix: str) -> list[AuditLogEntry]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(AuditLogEntry)
                .where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action.like(f"{prefix}%"),
                )
                .order_by(AuditLogEntry.seq)
            )
        )


# --- extraction ------------------------------------------------------------------


def test_reviewed_commitments_become_suggestions(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    rows = _rows(migrated_engine, owner)
    assert sorted((r.what, r.who, r.direction, r.status) for r in rows) == [
        ("Find the drill case", "", "self", "suggested"),  # a reminder (#74)
        ("Return the drill", "Sam", "by_me", "suggested"),
        ("Send the notes", "Priya", "to_me", "suggested"),
    ]
    rows = sorted(rows, key=lambda r: r.what)
    assert rows[0].person_id is None  # a reminder about nobody: no card
    rows = rows[1:]
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    assert all(r.task_id == task.id for r in rows)
    assert all(r.source_ref == f"message:{task.origin_message_id}" for r in rows)
    assert rows[0].due is not None and rows[0].due.isoformat() == "2026-11-28"

    entries = _audit(migrated_engine, owner, "commitment.")
    assert [(e.actor, e.action) for e in entries] == [
        ("agent:life_admin", "commitment.suggest")
    ] * 3
    assert "drill" not in json.dumps([e.details for e in entries]).lower()

    listed = client.get("/commitments?status=suggested", headers=h).json()["items"]
    assert len(listed) == 3
    thread = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    final = thread[0]["body"]
    assert "- Commitment: Return the drill (you to Sam) (by 2026-11-28)" in final
    assert "- Commitment: Send the notes (from Priya)" in final


def test_rejected_results_store_nothing(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, _ = _chat(client, migrated_engine, app_settings, review=_review("reject"))
    assert _rows(migrated_engine, owner) == []


def test_a_rerun_of_the_same_message_is_not_stored_twice(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """The same item from the same source message: identical, shown as
    "already suggested" and audited, not stored again."""
    owner, h = _chat(client, migrated_engine, app_settings)
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    script = StepScript(router=[ROUTER], plan=[PLAN], work=[_work], review=[_review()])
    _install(client, FakeProvider(responder=script))
    r = client.post(f"/tasks/{task.id}/messages", headers=h, json={"body": "again"})
    assert r.status_code == 201
    assert len(_rows(migrated_engine, owner)) == 3  # two promises, one reminder
    thread = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    assert (
        "Return the drill (you to Sam) (by 2026-11-28) (already suggested)"
        in (thread[0]["body"])
    )
    identical = _audit(migrated_engine, owner, "commitment.suggest.identical")
    assert len(identical) == 3  # the reminder too (#74)


def test_a_similar_promise_is_shown_as_a_possible_duplicate(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Same person and direction, nearly the same words, a different message:
    stored and flagged for the owner, never dropped."""
    owner, h = _owner(migrated_engine, app_settings)
    earlier = _seed(migrated_engine, owner, "open")  # Sam / by_me / Return the drill
    script = StepScript(router=[ROUTER], plan=[PLAN], work=[_work], review=[_review()])
    _install(client, FakeProvider(responder=script))
    assert (
        client.post("/chat/messages", headers=h, json={"body": ASK}).status_code == 201
    )
    rows = {r.what: r for r in _rows(migrated_engine, owner) if r.id != earlier}
    assert rows["Return the drill"].possible_duplicate_of == earlier
    assert rows["Send the notes"].possible_duplicate_of is None
    listed = client.get("/commitments?status=suggested", headers=h).json()["items"]
    flagged = [c for c in listed if c["possible_duplicate_of"]]
    assert [c["possible_duplicate_of"] for c in flagged] == [str(earlier)]
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    thread = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    assert "(possibly a duplicate of one you already have)" in thread[0]["body"]


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Return the drill", "return his drill", True),
        ("Return the drill", "Return the drill to Sam's garage", False),
        ("Send the notes", "send notes", True),
        ("Lend the ladder", "Return the drill", False),
    ],
)
def test_similarity(a: str, b: str, same: bool) -> None:
    from jarvis_core.suggestions import similar

    assert similar(a, b) is same


# --- API ----------------------------------------------------------------------------


def test_accept_then_complete(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner)
    r = client.post(f"/commitments/{cid}/accept", headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "open")
    r = client.post(f"/commitments/{cid}/complete", headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "done")
    assert r.json()["completed_at"] is not None
    actions = [e.action for e in _audit(migrated_engine, owner, "commitment.")]
    assert actions == ["commitment.accept", "commitment.complete"]


@pytest.mark.parametrize(
    ("status", "action", "code"),
    [
        ("suggested", "complete", 409),  # accept first
        ("open", "accept", 409),
        ("done", "dismiss", 409),
        ("dismissed", "accept", 409),
        ("suggested", "dismiss", 200),
        ("open", "dismiss", 200),
        ("done", "reopen", 200),  # #366
        ("open", "reopen", 409),
        ("suggested", "reopen", 409),
        ("dismissed", "reopen", 409),
    ],
)
def test_status_moves(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    status: str,
    action: str,
    code: int,
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner, status)
    assert client.post(f"/commitments/{cid}/{action}", headers=h).status_code == code


def test_a_past_due_date_is_saved(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#366 review: a date in the past is kept on purpose; it records
    something already late."""
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner)
    r = client.patch(f"/commitments/{cid}", headers=h, json={"due": "2020-01-15"})
    assert (r.status_code, r.json()["due"]) == (200, "2020-01-15")


def test_a_done_commitment_can_be_reopened(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """#366: a commitment completed by mistake goes back to open."""
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner)
    client.post(f"/commitments/{cid}/accept", headers=h)
    client.post(f"/commitments/{cid}/complete", headers=h)
    r = client.post(f"/commitments/{cid}/reopen", headers=h)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["completed_at"]) == ("open", None)
    # Open again: it can be edited and completed again.
    r = client.patch(f"/commitments/{cid}", headers=h, json={"due": "2026-12-20"})
    assert (r.status_code, r.json()["due"]) == (200, "2026-12-20")
    actions = [e.action for e in _audit(migrated_engine, owner, "commitment.")]
    assert actions[-2:] == ["commitment.reopen", "commitment.edit"]
    assert [e.details for e in _audit(migrated_engine, owner, "commitment.reopen")] == [
        {"from": "done", "to": "open"}
    ]
    _, other = _owner(migrated_engine, app_settings)
    assert client.post(f"/commitments/{cid}/reopen", headers=other).status_code == 404
    assert client.post(f"/commitments/{cid}/reopen").status_code == 401


def test_edit(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner)
    r = client.patch(
        f"/commitments/{cid}",
        headers=h,
        json={"who": " Samuel ", "due": "2026-12-01", "direction": "to_me"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["who"], body["due"], body["direction"]) == (
        "Samuel",
        "2026-12-01",
        "to_me",
    )
    r = client.patch(f"/commitments/{cid}", headers=h, json={"due": None})
    assert r.json()["due"] is None
    entries = _audit(migrated_engine, owner, "commitment.edit")
    assert [e.details["fields"] for e in entries] == [
        ["direction", "due", "who"],
        ["due"],
    ]
    assert "Samuel" not in json.dumps([e.details for e in entries])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"who": ""},
        {"who": None},
        {"what": "x" * 301},
        {"direction": "sideways"},
        {"due": "Friday"},
        {"status": "open"},  # status moves only through the action routes
    ],
)
def test_bad_edits_are_refused(
    client: TestClient, migrated_engine: Engine, app_settings: Settings, body: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner)
    r = client.patch(f"/commitments/{cid}", headers=h, json=body)
    assert r.status_code == 422 or (
        r.status_code == 200 and r.json()["status"] == "suggested"
    )
    (row,) = _rows(migrated_engine, owner)
    assert (row.who, row.status) == ("Sam", "suggested")


def test_finished_commitments_cannot_be_edited(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner, "done")
    r = client.patch(f"/commitments/{cid}", headers=h, json={"what": "x"})
    assert r.status_code == 409


def test_list_filters(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    _seed(migrated_engine, owner, "open")
    _seed(migrated_engine, owner, "suggested")
    items = client.get("/commitments", headers=h).json()["items"]
    assert len(items) == 2
    opened = client.get("/commitments?status=open", headers=h).json()["items"]
    assert [c["status"] for c in opened] == ["open"]
    assert client.get("/commitments?direction=to_me", headers=h).json()["items"] == []
    assert client.get("/commitments?status=bogus", headers=h).status_code == 422


def test_list_due_by_keeps_what_is_due_on_or_before_the_day(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Today asks for open commitments due today or earlier (Phase 12)."""
    owner, h = _owner(migrated_engine, app_settings)
    dues: dict[str, date | None] = {"late": date(2026, 12, 10), "undated": None}
    dues |= {"today": date(2026, 12, 15), "later": date(2026, 12, 20)}
    for what, due in dues.items():
        cid = _seed(migrated_engine, owner, "open")
        with Session(migrated_engine) as db, db.begin():
            row = db.get(Commitment, cid)
            assert row is not None
            row.what, row.due = what, due
    url = "/commitments?status=open&due_by=2026-12-15"
    got = client.get(url, headers=h).json()["items"]
    assert sorted(c["what"] for c in got) == ["late", "today"]
    _, h2 = _owner(migrated_engine, app_settings)
    assert client.get(url, headers=h2).json()["items"] == []
    bad = client.get("/commitments?due_by=soon", headers=h)
    assert bad.status_code == 422


# --- isolation and auth -------------------------------------------------------------


def test_owners_cannot_see_or_change_each_others_commitments(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner_a, _ = _owner(migrated_engine, app_settings)
    _, h_b = _owner(migrated_engine, app_settings)
    cid = _seed(migrated_engine, owner_a)
    assert client.get("/commitments", headers=h_b).json()["items"] == []
    assert client.get(f"/commitments/{cid}", headers=h_b).status_code == 404
    assert (
        client.patch(f"/commitments/{cid}", headers=h_b, json={"what": "x"}).status_code
        == 404
    )
    for action in ("accept", "complete", "dismiss"):
        assert (
            client.post(f"/commitments/{cid}/{action}", headers=h_b).status_code == 404
        )
    (row,) = _rows(migrated_engine, owner_a)
    assert (row.what, row.status) == ("Return the drill", "suggested")


def test_every_route_needs_a_session(client: TestClient) -> None:
    cid = uuid.uuid4()
    calls = [
        ("GET", "/commitments"),
        ("GET", f"/commitments/{cid}"),
        ("PATCH", f"/commitments/{cid}"),
        ("POST", f"/commitments/{cid}/accept"),
        ("POST", f"/commitments/{cid}/complete"),
        ("POST", f"/commitments/{cid}/dismiss"),
    ]
    for method, path in calls:
        assert client.request(method, path, json={"what": "x"}).status_code == 401


# --- reminders and the thread's suggestions (#74) ---------------------------------
# The owner's click-through on staging (2026-11-25): a reminder was suggested
# in the thread but stored nowhere, so nothing could accept it.

NIHA_ASK = "Remind me to call niha on Friday about the project. Mom birthday is may 7"
NIHA_ROUTER = json.dumps(
    {
        "route": "personal_ceo",
        "reply": "On it.",
        "task_title": "Call Niha",
        "scope": "Remind the owner to call Niha on Friday; note Mom's birthday.",
        "kinds": ["reminder", "date"],
        "people": ["niha", "Mom"],
    }
)


def _niha_work(call: ProviderCall) -> str:
    src = _OWNER_ID.findall(call.messages[0].content)[:1]
    return json.dumps(
        {
            "summary": "A reminder and a birthday.",
            "items": [
                {
                    "kind": "reminder",
                    "text": "Call about the project",
                    "due": "2026-11-27",
                    "who": "niha",
                    "direction": "none",
                    "sources": src,
                },
                {
                    "kind": "date",
                    "text": "Birthday",
                    "due": "05-07",
                    "who": "Mom",
                    "direction": "none",
                    "sources": src,
                },
            ],
            "questions": [],
        }
    )


def _niha_chat(
    client: TestClient, engine: Engine, settings: Settings
) -> tuple[uuid.UUID, dict[str, str], uuid.UUID]:
    script = StepScript(
        router=[NIHA_ROUTER], plan=[PLAN], work=[_niha_work], review=[_review()]
    )
    _install(client, FakeProvider(responder=script))
    owner, h = _owner(engine, settings)
    r = client.post("/chat/messages", headers=h, json={"body": NIHA_ASK})
    assert r.status_code == 201
    with Session(engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    return owner, h, task.id


def test_a_reminder_from_chat_is_accepted_in_its_thread_and_reaches_the_checklist(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    from datetime import date

    from jarvis_core import daily

    owner, h, task = _niha_chat(client, migrated_engine, app_settings)
    thread = client.get(f"/tasks/{task}/messages", headers=h).json()["items"]
    assert any(
        "- Reminder: Call about the project (niha) (by 2026-11-27)" in m["body"]
        for m in thread
    )

    # The thread offers the stored record, so the app can show Accept.
    got = client.get(f"/tasks/{task}/suggestions", headers=h)
    assert got.status_code == 200, got.text
    (reminder,) = got.json()["commitments"]
    assert (reminder["what"], reminder["who"], reminder["direction"]) == (
        "Call about the project",
        "niha",
        "self",
    )
    assert (reminder["status"], reminder["due"]) == ("suggested", "2026-11-27")
    assert reminder["source"]["link"]
    # Naming a person gives the reminder their card (suggested until accepted).
    person = reminder["person_id"]
    assert person is not None
    card = client.get(f"/people/{person}", headers=h).json()
    assert card["person"]["status"] == "suggested"
    assert [c["id"] for c in card["commitments"]] == [reminder["id"]]

    # Accept it from the thread.
    r = client.post(f"/commitments/{reminder['id']}/accept", headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "open")
    assert client.get(f"/people/{person}", headers=h).json()["person"]["status"] == (
        "known"
    )
    after = client.get(f"/tasks/{task}/suggestions", headers=h).json()
    assert after["commitments"][0]["status"] == "open"
    listed = client.get("/commitments?status=open", headers=h).json()["items"]
    assert [c["id"] for c in listed] == [reminder["id"]]  # the Commitments tab

    # It reaches the day's checklist (and so the briefs and nudges).
    with Session(migrated_engine) as db, db.begin():
        daily.build_checklist(db, owner, date(2026, 11, 27))
        lines = daily.checklist_lines(db, owner, date(2026, 11, 27))
    assert [line for _, line in lines] == ["Call about the project (niha), due today"]


def test_a_birthday_in_the_thread_is_offered_as_a_fact_on_a_new_card(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    from datetime import date

    from jarvis_core import daily

    owner, h, task = _niha_chat(client, migrated_engine, app_settings)
    (fact,) = client.get(f"/tasks/{task}/suggestions", headers=h).json()["facts"]
    assert (fact["person_name"], fact["kind"], fact["text"]) == (
        "Mom",
        "date",
        "Birthday",
    )
    assert (fact["month"], fact["day"], fact["status"]) == (5, 7, "suggested")
    r = client.post(f"/facts/{fact['id']}/accept", headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "accepted")
    with Session(migrated_engine) as db, db.begin():
        daily.build_checklist(db, owner, date(2027, 5, 3))
        lines = daily.checklist_lines(db, owner, date(2027, 5, 3))
    assert [line for _, line in lines] == ["Birthday (Mom) on 05-07"]


def test_a_tasks_suggestions_are_the_owners_only(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _, _, task = _niha_chat(client, migrated_engine, app_settings)
    _, other = _owner(migrated_engine, app_settings)
    assert client.get(f"/tasks/{task}/suggestions", headers=other).status_code == 404
    assert client.get(f"/tasks/{task}/suggestions").status_code == 401


def test_a_promise_needs_a_person_but_a_reminder_does_not(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    reminder = next(r for r in _rows(migrated_engine, owner) if r.direction == "self")
    r = client.patch(
        f"/commitments/{reminder.id}", headers=h, json={"direction": "by_me"}
    )
    assert (r.status_code, r.json()["detail"]) == (422, "who_needed")
    r = client.patch(
        f"/commitments/{reminder.id}",
        headers=h,
        json={"direction": "by_me", "who": "Sam"},
    )
    assert (r.status_code, r.json()["direction"]) == (200, "by_me")
    assert r.json()["person_id"] is not None
