"""People cards (#53): extraction as suggestions, the card, isolation."""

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
from sqlalchemy.orm import Session

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    AuditLogEntry,
    Commitment,
    Device,
    Person,
    PersonFact,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.migrate import downgrade, upgrade
from jarvis_core.settings import Settings

ASK = "Maya wants a new e-reader, her birthday is March 3, and I owe Sam his drill"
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
    app.state.gateway = Gateway(
        RoleModels(models=DEFAULT_MODELS), FakeProvider(responder=script), guard
    )


ROUTER = json.dumps(
    {
        "route": "personal_ceo",
        "reply": "On it.",
        "task_title": "Maya and Sam",
        "scope": "Note Maya's wish and birthday, and the drill I owe Sam.",
        "kinds": ["reminder", "commitment", "checklist", "note", "want", "date"],
        "people": [],
    }
)
PLAN = json.dumps(
    {
        "cost": "free",
        "department": "life_admin",
        "brief": "Note them.",
        "reply": "Asked.",
    }
)
REVIEW = json.dumps({"verdict": "accept", "notes": "", "reply": "Noted."})


def _item(
    kind: str,
    text_: str,
    who: str,
    due: str = "",
    direction: str = "none",
    src: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "text": text_,
        "due": due,
        "who": who,
        "direction": direction,
        "sources": src or [],
    }


def _work(call: ProviderCall) -> str:
    src = _OWNER_ID.findall(call.messages[0].content)[:1]
    return json.dumps(
        {
            "summary": "Two facts about Maya, one promise to Sam.",
            "items": [
                _item("want", "A new e-reader", "Maya", src=src),
                _item("date", "Birthday", "maya", due="03-03", src=src),
                _item(
                    "commitment", "Return the drill", "Sam", direction="by_me", src=src
                ),
            ],
            "questions": [],
        }
    )


def _chat(
    client: TestClient, engine: Engine, settings: Settings
) -> tuple[uuid.UUID, dict[str, str]]:
    _install(
        client, StepScript(router=[ROUTER], plan=[PLAN], work=[_work], review=[REVIEW])
    )
    owner, h = _owner(engine, settings)
    r = client.post("/chat/messages", headers=h, json={"body": ASK})
    assert r.status_code == 201
    return owner, h


def _people(engine: Engine, owner: uuid.UUID) -> dict[str, Person]:
    with Session(engine) as db:
        rows = db.scalars(select(Person).where(Person.owner_id == owner))
        return {sealed.normalise_name(p.name): p for p in rows}


def _facts(engine: Engine, owner: uuid.UUID) -> list[PersonFact]:
    with Session(engine) as db:
        return list(
            db.scalars(
                select(PersonFact)
                .where(PersonFact.owner_id == owner)
                .order_by(PersonFact.kind)
            )
        )


def _card(engine: Engine, owner: uuid.UUID, settings: Settings) -> Any:
    """A person and fact seeded directly: (person id, fact id)."""
    with Session(engine) as db, db.begin():
        person = Person(
            owner_id=owner, name="Maya", name_hash=sealed.name_hash(owner, "Maya")
        )
        db.add(person)
        db.flush()
        fact = PersonFact(
            owner_id=owner,
            person_id=person.id,
            kind="date",
            text="Birthday",
            month=3,
            day=3,
            source_ref="message:x",
        )
        db.add(fact)
        db.flush()
        return person.id, fact.id


# --- extraction ------------------------------------------------------------------


def test_reviewed_facts_land_on_suggested_cards(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    cards = _people(migrated_engine, owner)
    assert set(cards) == {"maya", "sam"}  # "Maya" and "maya" are one card
    assert {p.status for p in cards.values()} == {"suggested"}

    want, birthday = _facts(migrated_engine, owner)[::-1]  # kinds: want, date
    assert (want.kind, want.text, want.status) == (
        "want",
        "A new e-reader",
        "suggested",
    )
    assert (birthday.month, birthday.day, birthday.year) == (3, 3, None)
    assert want.person_id == birthday.person_id == cards["maya"].id
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
        (commitment,) = db.scalars(
            select(Commitment).where(Commitment.owner_id == owner)
        ).all()
    assert want.source_ref == f"message:{task.origin_message_id}"
    assert commitment.person_id == cards["sam"].id

    thread = client.get(f"/tasks/{task.id}/messages", headers=h).json()["items"]
    body = thread[0]["body"]
    assert "- Want: A new e-reader (Maya)" in body
    assert "- Date: Birthday (maya) (on 03-03)" in body

    with Session(migrated_engine) as db:
        details = [
            e.details
            for e in db.scalars(
                select(AuditLogEntry).where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action == "person.fact.suggest",
                )
            )
        ]
    assert len(details) == 2
    assert "reader" not in json.dumps(details) and "Maya" not in json.dumps(details)


def test_a_rerun_does_not_store_facts_twice(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
    _install(
        client, StepScript(router=[ROUTER], plan=[PLAN], work=[_work], review=[REVIEW])
    )
    client.post(f"/tasks/{task.id}/messages", headers=h, json={"body": "again"})
    assert len(_facts(migrated_engine, owner)) == 2


def test_a_similar_fact_is_flagged_not_dropped(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    _, earlier = _card(migrated_engine, owner, app_settings)  # Maya's birthday 03-03
    _install(
        client, StepScript(router=[ROUTER], plan=[PLAN], work=[_work], review=[REVIEW])
    )
    client.post("/chat/messages", headers=h, json={"body": ASK})
    dates = [f for f in _facts(migrated_engine, owner) if f.kind == "date"]
    assert len(dates) == 2
    new = next(f for f in dates if f.id != earlier)
    assert new.possible_duplicate_of == earlier


# --- the card ----------------------------------------------------------------------


def test_card_shows_facts_and_live_commitments(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    sam = _people(migrated_engine, owner)["sam"]
    with Session(migrated_engine) as db, db.begin():
        db.add(
            Commitment(
                owner_id=owner,
                who="Sam",
                what="Old promise",
                direction="to_me",
                status="done",
                source_ref="message:x",
                person_id=sam.id,
            )
        )
    card = client.get(f"/people/{sam.id}", headers=h).json()
    assert card["person"]["name"] == "Sam"
    assert [c["what"] for c in card["commitments"]] == ["Return the drill"]
    maya = _people(migrated_engine, owner)["maya"]
    card = client.get(f"/people/{maya.id}", headers=h).json()
    assert sorted(f["kind"] for f in card["facts"]) == ["date", "want"]


def test_accepting_makes_the_person_known(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    want = next(f for f in _facts(migrated_engine, owner) if f.kind == "want")
    r = client.post(f"/facts/{want.id}/accept", headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "accepted")
    assert _people(migrated_engine, owner)["maya"].status == "known"
    assert _people(migrated_engine, owner)["sam"].status == "suggested"
    with Session(migrated_engine) as db:
        (c,) = db.scalars(select(Commitment).where(Commitment.owner_id == owner)).all()
    client.post(f"/commitments/{c.id}/accept", headers=h)
    assert _people(migrated_engine, owner)["sam"].status == "known"
    assert client.get("/people?status=known", headers=h).json()["items"]


def test_dismissed_facts_leave_the_card(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    person, fact = _card(migrated_engine, owner, app_settings)
    assert client.post(f"/facts/{fact}/dismiss", headers=h).status_code == 200
    assert client.get(f"/people/{person}", headers=h).json()["facts"] == []
    assert client.post(f"/facts/{fact}/accept", headers=h).status_code == 409


def test_add_person_reuses_the_card(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    person, _ = _card(migrated_engine, owner, app_settings)
    r = client.post("/people", headers=h, json={"name": "  MAYA "})
    assert r.status_code == 201
    assert (r.json()["id"], r.json()["status"]) == (str(person), "known")
    assert len(_people(migrated_engine, owner)) == 1


def test_rename_and_conflict(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    person, _ = _card(migrated_engine, owner, app_settings)
    client.post("/people", headers=h, json={"name": "Sam"})
    r = client.patch(f"/people/{person}", headers=h, json={"name": "Maya Rao"})
    assert (r.status_code, r.json()["name"]) == (200, "Maya Rao")
    r = client.patch(f"/people/{person}", headers=h, json={"name": "sam"})
    assert r.status_code == 409
    assert _people(migrated_engine, owner)["maya rao"].id == person


def test_delete_removes_the_card_and_its_facts(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    sam = _people(migrated_engine, owner)["sam"]
    maya = _people(migrated_engine, owner)["maya"]
    assert client.delete(f"/people/{maya.id}", headers=h).status_code == 204
    assert client.delete(f"/people/{sam.id}", headers=h).status_code == 204
    assert _people(migrated_engine, owner) == {}
    assert _facts(migrated_engine, owner) == []
    with Session(migrated_engine) as db:
        (c,) = db.scalars(select(Commitment).where(Commitment.owner_id == owner)).all()
    assert (c.what, c.person_id) == ("Return the drill", None)  # kept, unlinked
    assert client.get(f"/people/{sam.id}", headers=h).status_code == 404


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"month": 2, "day": 30}, 422),
        ({"day": 29, "month": 2}, 200),
        ({"month": 13}, 422),
        ({"text": ""}, 422),
        ({"text": None}, 422),
        ({}, 422),
        ({"text": "Birthday party", "year": 2027}, 200),
    ],
)
def test_edit_fact(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    body: Any,
    code: int,
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    _, fact = _card(migrated_engine, owner, app_settings)
    assert client.patch(f"/facts/{fact}", headers=h, json=body).status_code == code


def test_a_want_has_no_date(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    want = next(f for f in _facts(migrated_engine, owner) if f.kind == "want")
    r = client.patch(f"/facts/{want.id}", headers=h, json={"month": 3, "day": 3})
    assert r.status_code == 422


# --- isolation, auth, no export ----------------------------------------------------


def test_owners_cannot_see_or_change_each_others_cards(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner_a, _ = _owner(migrated_engine, app_settings)
    _, h_b = _owner(migrated_engine, app_settings)
    person, fact = _card(migrated_engine, owner_a, app_settings)
    assert client.get("/people", headers=h_b).json()["items"] == []
    assert client.get(f"/people/{person}", headers=h_b).status_code == 404
    r = client.patch(f"/people/{person}", headers=h_b, json={"name": "x"})
    assert r.status_code == 404
    assert client.delete(f"/people/{person}", headers=h_b).status_code == 404
    r = client.patch(f"/facts/{fact}", headers=h_b, json={"text": "x"})
    assert r.status_code == 404
    for action in ("accept", "dismiss"):
        assert client.post(f"/facts/{fact}/{action}", headers=h_b).status_code == 404
    # B adding "Maya" gets B's own card, not A's.
    r = client.post("/people", headers=h_b, json={"name": "Maya"})
    assert r.json()["id"] != str(person)
    (fact_row,) = _facts(migrated_engine, owner_a)
    assert (fact_row.text, fact_row.status) == ("Birthday", "suggested")


def test_every_route_needs_a_session(client: TestClient) -> None:
    pid = uuid.uuid4()
    calls = [
        ("GET", "/people"),
        ("POST", "/people"),
        ("GET", f"/people/{pid}"),
        ("PATCH", f"/people/{pid}"),
        ("DELETE", f"/people/{pid}"),
        ("PATCH", f"/facts/{pid}"),
        ("POST", f"/facts/{pid}/accept"),
        ("POST", f"/facts/{pid}/dismiss"),
    ]
    for method, path in calls:
        r = client.request(method, path, json={"name": "x"})
        assert r.status_code == 401, (method, path)


def test_there_is_no_export_route(client: TestClient, route_paths: Any) -> None:
    paths = route_paths(client.app)
    # The owner's own memories (Phase 13, ADR 0046) are the one export: it
    # holds memory text and link ids, never people cards or their facts.
    allowed = {"/memory/export"}
    exports = {p for p in paths if "export" in p or "download" in p}
    assert exports == allowed
    people_paths = {p for p in paths if p.startswith(("/people", "/facts"))}
    assert people_paths == {
        "/people",
        "/people/{person_id}",
        "/facts/{fact_id}",
        "/facts/{fact_id}/accept",
        "/facts/{fact_id}/dismiss",
        "/people/{person_id}/forget",
    }


# --- migration ---------------------------------------------------------------------


def test_migration_links_existing_commitments(
    db_url: str, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    try:
        downgrade(db_url, "0010")
        with migrated_engine.begin() as conn:
            for who, status in [
                ("Sam", "suggested"),
                (" sam ", "open"),
                ("Priya", "suggested"),
            ]:
                conn.execute(
                    text(
                        "INSERT INTO commitments (id, owner_id, who, what, direction,"
                        " status, source_ref) VALUES (gen_random_uuid(), :o, :w, 'x',"
                        " 'by_me', :s, 'message:x')"
                    ),
                    {"o": owner, "w": who, "s": status},
                )
    finally:
        upgrade(db_url)
    cards = _people(migrated_engine, owner)
    assert {k: p.status for k, p in cards.items()} == {
        "sam": "known",  # one of Sam's commitments was already accepted
        "priya": "suggested",
    }
    with Session(migrated_engine) as db:
        rows = db.scalars(select(Commitment).where(Commitment.owner_id == owner)).all()
    assert {r.person_id for r in rows} == {cards["sam"].id, cards["priya"].id}


# --- forget this person ------------------------------------------------------------


def _stale_auth(engine: Engine, owner: uuid.UUID) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET authenticated_at = now() - interval '1 hour'"
                " WHERE owner_id = :o"
            ),
            {"o": owner},
        )


def test_forget_deletes_the_card_and_blanks_the_name(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _chat(client, migrated_engine, app_settings)
    sam = _people(migrated_engine, owner)["sam"]
    maya = _people(migrated_engine, owner)["maya"]
    r = client.post(f"/people/{sam.id}/forget", headers=h)
    assert r.status_code == 200, r.text
    # The task's title and scope named both: each forget scrubs its name.
    assert r.json() == {
        "facts_deleted": 0,
        "commitments_blanked": 1,
        "held_dismissed": 0,
        "scopes_updated": 1,
    }
    r = client.post(f"/people/{maya.id}/forget", headers=h)
    assert r.json() == {
        "facts_deleted": 2,
        "commitments_blanked": 0,
        "held_dismissed": 0,
        "scopes_updated": 1,
    }
    with Session(migrated_engine) as db:
        (task,) = db.scalars(select(Task).where(Task.owner_id == owner)).all()
        assert (task.title, task.scope) == (
            "someone and someone",
            "Note someone's wish and birthday, and the drill I owe someone.",
        )

    assert _people(migrated_engine, owner) == {}
    assert _facts(migrated_engine, owner) == []
    with Session(migrated_engine) as db:
        (c,) = db.scalars(select(Commitment).where(Commitment.owner_id == owner)).all()
        entries = list(
            db.scalars(
                select(AuditLogEntry).where(
                    AuditLogEntry.owner_id == owner,
                    AuditLogEntry.action == "person.forget",
                )
            )
        )
    assert (c.who, c.person_id, c.what) == ("", None, "Return the drill")
    assert [e.target for e in entries] == [f"person:{sam.id}", f"person:{maya.id}"]
    assert entries[0].details["commitments"] == [f"commitment:{c.id}"]
    assert len(entries[1].details["facts"]) == 2
    logged = json.dumps([e.details for e in entries]) + "".join(
        e.target for e in entries
    )
    assert "Sam" not in logged and "Maya" not in logged and "reader" not in logged


def test_forget_needs_a_recent_passkey(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    person, fact = _card(migrated_engine, owner, app_settings)
    _stale_auth(migrated_engine, owner)
    r = client.post(f"/people/{person}/forget", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "step_up_required")
    assert _people(migrated_engine, owner)["maya"].id == person
    assert [f.id for f in _facts(migrated_engine, owner)] == [fact]


def test_forget_is_per_owner(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner_a, h_a = _owner(migrated_engine, app_settings)
    _, h_b = _owner(migrated_engine, app_settings)
    person, _ = _card(migrated_engine, owner_a, app_settings)
    assert client.post(f"/people/{person}/forget", headers=h_b).status_code == 404
    assert client.post(f"/people/{person}/forget").status_code == 401
    assert _people(migrated_engine, owner_a)  # still there
    assert client.post(f"/people/{person}/forget", headers=h_a).status_code == 200
