"""Provenance (#57): source refs resolve to app links, owner-scoped."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from jarvis_verify import Claim, l0
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from jarvis_core import people, sources, verification
from jarvis_core.db.models import (
    CalendarEvent,
    Capture,
    Commitment,
    Device,
    Message,
    PersonFact,
    Task,
    User,
    UserSettings,
)
from jarvis_core.settings import Settings


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, kill_switch=False))
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _seed(engine: Engine, owner: uuid.UUID) -> dict[str, Any]:
    """One of each source kind for ``owner``."""
    with Session(engine) as db, db.begin():
        task = Task(owner_id=owner, title="T")
        db.add(task)
        db.flush()
        main = Message(owner_id=owner, role="user", body="main thread")
        in_task = Message(owner_id=owner, task_id=task.id, role="user", body="in task")
        db.add_all([main, in_task])
        db.flush()
        cap = Capture(owner_id=owner, body="capture", task_id=task.id)
        person = people.person_for(db, owner, "Maya")
        fact = PersonFact(
            owner_id=owner,
            person_id=person.id,
            kind="date",
            text="Birthday",
            month=3,
            day=3,
            source_ref=f"message:{main.id}",
        )
        com = Commitment(
            owner_id=owner,
            who="Maya",
            what="Return the book",
            direction="by_me",
            source_ref=f"message:{main.id}",
            person_id=person.id,
        )
        start = datetime(2026, 12, 16, 15, tzinfo=UTC)
        event = CalendarEvent(
            owner_id=owner,
            title="Dentist",
            starts_at=start,
            ends_at=start + timedelta(hours=1),
            status="confirmed",
        )
        db.add_all([cap, fact, com, event])
        db.flush()
        return {
            "event": event.id,
            "task": task.id,
            "main": main.id,
            "in_task": in_task.id,
            "capture": cap.id,
            "fact": fact.id,
            "person": person.id,
            "commitment": com.id,
        }


def test_each_kind_resolves_to_its_app_link(
    migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    ids = _seed(migrated_engine, owner)
    refs = {
        f"message:{ids['main']}": f"/chat#message-{ids['main']}",
        f"message:{ids['in_task']}": f"/task/{ids['task']}#message-{ids['in_task']}",
        f"capture:{ids['capture']}": f"/task/{ids['task']}",
        f"commitment:{ids['commitment']}": f"/commitments/{ids['commitment']}",
        f"fact:{ids['fact']}": f"/people/{ids['person']}#fact-{ids['fact']}",
        # The owner's own records as facts (#619, #618).
        f"person:{ids['person']}": f"/people/{ids['person']}",
        f"task:{ids['task']}": f"/task/{ids['task']}",
        f"event:{ids['event']}": f"/calendar#event-{ids['event']}",
    }
    with Session(migrated_engine) as db:
        found = sources.resolve_many(db, owner, refs)
    assert {r: link.link for r, link in found.items()} == refs


@pytest.mark.parametrize(
    "ref",
    [
        "message:not-a-uuid",
        "secret:" + str(uuid.uuid4()),
        "message",
        f"message:{uuid.uuid4()}",
    ],
)
def test_bad_or_unknown_refs_resolve_to_nothing(
    migrated_engine: Engine, app_settings: Settings, ref: str
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db:
        assert sources.resolve(db, owner, ref) is None


def test_another_owners_sources_never_resolve(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """Rule 10: B can't resolve, link to or cite A's sources."""
    owner_a, h_a = _owner(migrated_engine, app_settings)
    owner_b, h_b = _owner(migrated_engine, app_settings)
    ids = _seed(migrated_engine, owner_a)
    refs = [
        f"message:{ids['main']}",
        f"capture:{ids['capture']}",
        f"commitment:{ids['commitment']}",
        f"fact:{ids['fact']}",
        f"person:{ids['person']}",
        f"task:{ids['task']}",
        f"event:{ids['event']}",
    ]
    mine = client.get("/sources", headers=h_a, params={"ref": refs}).json()
    assert all(s["link"] for s in mine)  # control: A sees them
    theirs = client.get("/sources", headers=h_b, params={"ref": refs}).json()
    assert theirs == [
        {"ref": r, "kind": None, "link": None, "created_at": None} for r in refs
    ]
    # L0 refuses a claim citing another owner's source.
    with Session(migrated_engine) as db:
        owns_b = verification.owner_sources(db, owner_b)
        claim = Claim(
            ref="I1", kind="reminder", text="Return the book", sources=(refs[0],)
        )
        check = l0([claim], owns=owns_b, today=date(2026, 11, 25))
        assert check.problems == ("I1:source_not_owned",)
        assert l0(
            [claim],
            owns=verification.owner_sources(db, owner_a),
            today=date(2026, 11, 25),
        ).passed


def test_sources_api_limits_and_auth(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    _, h = _owner(migrated_engine, app_settings)
    assert client.get("/sources", params={"ref": ["message:x"]}).status_code == 401
    too_many = [f"message:{uuid.uuid4()}" for _ in range(51)]
    assert (
        client.get("/sources", headers=h, params={"ref": too_many}).status_code == 422
    )
    assert client.get("/sources", headers=h).status_code == 422


def test_commitments_and_facts_carry_their_source_link(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    ids = _seed(migrated_engine, owner)
    link = f"/chat#message-{ids['main']}"
    (listed,) = client.get("/commitments", headers=h).json()["items"]
    assert listed["source"]["link"] == link
    one = client.get(f"/commitments/{ids['commitment']}", headers=h).json()
    assert one["source"]["link"] == link
    card = client.get(f"/people/{ids['person']}", headers=h).json()
    assert card["facts"][0]["source"]["link"] == link
    assert card["commitments"][0]["source"]["link"] == link


def test_a_deleted_source_shows_as_unavailable(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    ids = _seed(migrated_engine, owner)
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(Commitment)
            .where(Commitment.id == ids["commitment"])
            .values(source_ref=f"message:{uuid.uuid4()}")
        )
    (listed,) = client.get("/commitments", headers=h).json()["items"]
    assert listed["source"]["link"] is None and listed["source_ref"].startswith(
        "message:"
    )
