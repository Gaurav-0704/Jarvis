"""Commitments (#52): extraction as suggestions, the API, owner isolation."""

from __future__ import annotations

import json
import os
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import people
from jarvis_core.auth.service import _issue_session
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
        token = _issue_session(db, settings, device).token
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
    {"department": "life_admin", "brief": "List both promises.", "reply": "Asked."}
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
    assert [(r.what, r.who, r.direction, r.status) for r in rows] == [
        ("Return the drill", "Sam", "by_me", "suggested"),
        ("Send the notes", "Priya", "to_me", "suggested"),
    ]
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    assert all(r.task_id == task.id for r in rows)
    assert all(r.source_ref == f"message:{task.origin_message_id}" for r in rows)
    assert rows[0].due is not None and rows[0].due.isoformat() == "2026-11-28"

    entries = _audit(migrated_engine, owner, "commitment.")
    assert [(e.actor, e.action) for e in entries] == [
        ("agent:life_admin", "commitment.suggest")
    ] * 2
    assert "drill" not in json.dumps([e.details for e in entries]).lower()

    listed = client.get("/commitments?status=suggested", headers=h).json()["items"]
    assert len(listed) == 2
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
    assert len(_rows(migrated_engine, owner)) == 2
    thread = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    assert (
        "Return the drill (you to Sam) (by 2026-11-28) (already suggested)"
        in (thread[0]["body"])
    )
    identical = _audit(migrated_engine, owner, "commitment.suggest.identical")
    assert len(identical) == 2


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
