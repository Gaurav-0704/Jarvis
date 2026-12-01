"""Fixes from the Phase 2 gate's independent review (PR #64).

Each test fails on the code before its fix.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import anyio
import anyio.to_thread
import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import anthropic_provider
from jarvis_agents import daily_brief as daily_brief_module
from jarvis_agents.anthropic_provider import AnthropicProvider
from jarvis_agents.daily_brief import Brief, BriefLine
from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway
from jarvis_agents.life_admin import Direction, Item, ItemKind
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import daily, jobs, people, personal, scope_guard
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    Commitment,
    Device,
    HeldItem,
    Job,
    LlmUsage,
    Message,
    Person,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import (
    ORPHAN_AFTER,
    DbSpendGuard,
    Limits,
    settle_orphaned_holds,
)
from jarvis_guardian.crypto import Keyring, generate_key

DAY = date(2026, 11, 25)


def _owner(engine: Engine, settings: Any) -> tuple[uuid.UUID, dict[str, str]]:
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


def _commitment(engine: Engine, owner: uuid.UUID, who: str, **kw: Any) -> uuid.UUID:
    with Session(engine) as db, db.begin():
        row = Commitment(
            owner_id=owner,
            who=who,
            what=kw.get("what", "Return the drill"),
            direction="by_me",
            status=kw.get("status", "suggested"),
            due=kw.get("due"),
            source_ref="message:x",
            person_id=people.person_for(db, owner, who).id,
        )
        db.add(row)
        db.flush()
        return row.id


# --- 1, 2: one attempt per model call, inside the deadlines ------------------------


def test_the_provider_makes_one_attempt_inside_the_run_and_job_deadlines() -> None:
    provider = AnthropicProvider("sk-ant-api03-x")
    assert provider._client.max_retries == 0
    timeout = anthropic_provider.REQUEST_TIMEOUT_SECONDS
    assert timedelta(seconds=timeout) < personal.RUN_DEADLINE
    assert timedelta(seconds=timeout) < jobs.LEASE
    assert timedelta(seconds=timeout) < ORPHAN_AFTER


# --- 3: editing who moves the commitment to that person's card ---------------------


def test_editing_who_moves_the_commitment_to_the_new_card(
    client: TestClient, migrated_engine: Engine, app_settings: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    cid = _commitment(migrated_engine, owner, "Sam")
    r = client.patch(f"/commitments/{cid}", headers=h, json={"who": "Priya"})
    assert r.status_code == 200, r.text
    with Session(migrated_engine) as db:
        row = db.get(Commitment, cid)
        assert row is not None
        priya = people.find_person(db, owner, "Priya")
        sam = people.find_person(db, owner, "Sam")
        assert priya is not None and sam is not None
        assert row.person_id == priya.id
    sam_card = client.get(f"/people/{sam.id}", headers=h).json()
    assert sam_card["commitments"] == []
    # Forgetting Sam no longer blanks the promise made to Priya.
    r = client.post(f"/people/{sam.id}/forget", headers=h)
    assert r.status_code == 200, r.text
    with Session(migrated_engine) as db:
        kept = db.get(Commitment, cid)
        assert kept is not None and kept.who == "Priya"


# --- 4: deleting a card needs a recent passkey ---------------------------------------


def test_deleting_a_card_needs_a_recent_passkey(
    client: TestClient, migrated_engine: Engine, app_settings: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        pid = people.person_for(db, owner, "Maya").id
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET authenticated_at = now() - interval '1 hour'"
                " WHERE owner_id = :o"
            ),
            {"o": owner},
        )
    r = client.delete(f"/people/{pid}", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "step_up_required")
    with Session(migrated_engine) as db:
        assert db.get(Person, pid) is not None  # nothing deleted


# --- 12: a rename can't collide with a card hashed under an older key --------------


def test_rename_sees_cards_hashed_under_an_older_key(
    client: TestClient, migrated_engine: Engine, app_settings: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    data = sealed._data()  # keep the data keyring; rotate only name hashing
    old = ("n7", Keyring.from_env_value("x:" + generate_key()).keys["x"])
    new = ("n9", Keyring.from_env_value("x:" + generate_key()).keys["x"])
    # (the suite's own keyrings are restored after each test by conftest)
    sealed.configure(data, Keyring(keys=dict([old]), primary="n7"))
    with Session(migrated_engine) as db, db.begin():
        people.person_for(db, owner, "Maya")  # hashed under the old key
    sealed.configure(data, Keyring(keys=dict([new, old]), primary="n9"))
    with Session(migrated_engine) as db, db.begin():
        sam_id = people.person_for(db, owner, "Sam").id  # under the new key
    r = client.patch(f"/people/{sam_id}", headers=h, json={"name": "Maya"})
    assert (r.status_code, r.json()["detail"]) == (409, "name_taken")
    with Session(migrated_engine) as db:
        names = sorted(
            p.name for p in db.scalars(select(Person).where(Person.owner_id == owner))
        )
    assert names == ["Maya", "Sam"]


# --- 7: the checklist follows records changed during the day -------------------------


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    with migrated_engine.begin() as conn:
        for table in ("jobs", "llm_budget_alerts", "llm_usage"):
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


def _run(
    factory: sessionmaker[Session],
    owner: uuid.UUID,
    kind: str,
    gateway: Any,
    key: str = DAY.isoformat(),
) -> Job:
    with factory() as db, db.begin():
        jobs.enqueue(db, owner_id=owner, kind=kind, key=key)
    handlers = daily.handlers(gateway, None)
    anyio.run(anyio.to_thread.run_sync, lambda: jobs.run_due(factory, handlers))
    with factory() as db:
        return db.scalars(
            select(Job).where(Job.owner_id == owner, Job.kind == kind, Job.key == key)
        ).one()


def _daily_bodies(factory: sessionmaker[Session], owner: uuid.UUID) -> list[str]:
    with factory() as db:
        task_id = db.scalar(
            select(UserSettings.daily_task_id).where(UserSettings.owner_id == owner)
        )
        return [
            m.body
            for m in db.scalars(
                select(Message)
                .where(Message.task_id == task_id)
                .order_by(Message.created_at, Message.id)
            )
        ]


def test_a_commitment_accepted_after_midnight_is_in_the_next_brief(
    factory: sessionmaker[Session], migrated_engine: Engine, app_settings: Any
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    _commitment(migrated_engine, owner, "Sam", status="open", due=DAY)
    with factory() as db, db.begin():
        assert daily.build_checklist(db, owner, DAY) == 1  # the midnight build
    later = _commitment(
        migrated_engine, owner, "Priya", what="Send the slides", due=DAY
    )
    with factory() as db, db.begin():  # accepted during the morning
        db.execute(
            update(Commitment).where(Commitment.id == later).values(status="open")
        )
    job = _run(factory, owner, "evening_wrap_up", None)
    assert job.outcome == "code"
    (body,) = _daily_bodies(factory, owner)
    assert "Send the slides (you to Priya), due today" in body
    assert "Return the drill (you to Sam), due today" in body


# --- 10: a brief naming an item not on the checklist falls back --------------------


def test_a_brief_naming_an_unknown_item_falls_back_to_code(
    factory: sessionmaker[Session],
    migrated_engine: Engine,
    app_settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    _commitment(migrated_engine, owner, "Sam", status="open", due=DAY)

    async def stray(*args: Any, **kwargs: Any) -> Brief:
        # As if the parser's ref check regressed: an item nobody was shown.
        return Brief(lines=(BriefLine(f"commitment:{uuid.uuid4()}", "first"),))

    monkeypatch.setattr(daily_brief_module, "write_brief", stray)
    guard = DbSpendGuard(
        factory, Limits(daily_usd=Decimal(5), monthly_usd=Decimal(20)), lambda *a: None
    )
    provider = FakeProvider(responder=StepScript())
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)
    job = _run(factory, owner, "morning_brief", gateway)
    assert (job.status, job.outcome) == ("done", "code")  # no crash, no retry
    (body,) = _daily_bodies(factory, owner)
    assert body.startswith("Morning brief") and "Do first" not in body
    assert provider.calls == []  # and no verifier spend on it


# --- 9: holds left by a killed process ------------------------------------------------


def test_orphaned_holds_are_charged_at_their_hold_and_closed(
    factory: sessionmaker[Session], migrated_engine: Engine, app_settings: Any
) -> None:
    owner, _ = _owner(migrated_engine, app_settings)
    now = datetime.now(UTC)
    with factory() as db, db.begin():
        for minutes, status in [(20, "reserved"), (2, "reserved"), (30, "settled")]:
            db.add(
                LlmUsage(
                    owner_id=owner,
                    created_at=now - timedelta(minutes=minutes),
                    role="ceo",
                    model="claude-opus-5-5",
                    status=status,
                    reserved_usd=Decimal("0.2"),
                    cost_usd=Decimal("0.01") if status == "settled" else None,
                )
            )
    assert settle_orphaned_holds(factory) == 1
    with factory() as db:
        rows = db.scalars(
            select(LlmUsage)
            .where(LlmUsage.owner_id == owner)
            .order_by(LlmUsage.created_at)
        ).all()
    assert [(r.status, r.cost_usd) for r in rows] == [
        ("settled", Decimal("0.01")),  # untouched
        ("settled", Decimal("0.2")),  # the orphan, charged at its hold
        ("reserved", None),  # a live call, left alone
    ]
    assert json.dumps([r.provider_request_id for r in rows]) == "[null, null, null]"


# --- 6: forget also clears held-back items and task scopes --------------------------


def test_forget_clears_the_name_from_held_items_and_task_scopes(
    client: TestClient, migrated_engine: Engine, app_settings: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        maya = people.person_for(db, owner, "Maya").id
        task = Task(owner_id=owner, title="Gifts", scope_people="Maya\nSam")
        db.add(task)
        db.flush()
        task_id = task.id

        def held(who: str) -> uuid.UUID:
            item = Item(
                kind=ItemKind.COMMITMENT,
                text=f"Pay {who} back",
                due=None,
                sources=("message:x",),
                who=who,
                direction=Direction.BY_ME,
            )
            row = HeldItem(
                owner_id=owner,
                task_id=task_id,
                round=1,
                kind="commitment",
                reason="person_not_in_scope",
                item=scope_guard.item_to_json(item),
            )
            db.add(row)
            db.flush()
            return row.id

        about_maya, about_sam = held(" maya "), held("Sam")

    r = client.post(f"/people/{maya}/forget", headers=h)
    assert r.status_code == 200, r.text
    assert (r.json()["held_dismissed"], r.json()["scopes_updated"]) == (1, 1)
    with Session(migrated_engine) as db:
        gone = db.get(HeldItem, about_maya)
        kept = db.get(HeldItem, about_sam)
        assert gone is not None and kept is not None
        assert gone.status == "dismissed" and '"who": ""' in gone.item
        assert kept.status == "held" and "Sam" in kept.item
        scoped = db.get(Task, task_id)
        assert scoped is not None and scoped.scope_people == "Sam"
    with migrated_engine.connect() as conn:  # still sealed, and no name at rest
        raw = conn.execute(
            text(
                "SELECT h.item, t.scope_people FROM held_items h, tasks t"
                " WHERE h.id = :h AND t.id = :t"
            ),
            {"h": about_maya, "t": task_id},
        ).one()
    assert all(v.startswith("v1:") for v in raw)
    # The dismissed item can't be released to bring the card back.
    assert client.post(f"/held/{about_maya}/release", headers=h).status_code == 409
    with Session(migrated_engine) as db:
        assert people.find_person(db, owner, "Maya") is None


# --- 8: changing the time zone (which moves the daily cap) needs a passkey ----------


def test_changing_the_time_zone_needs_a_recent_passkey(
    client: TestClient, migrated_engine: Engine, app_settings: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE sessions SET authenticated_at = now() - interval '1 hour'"
                " WHERE owner_id = :o"
            ),
            {"o": owner},
        )
    r = client.patch("/settings", headers=h, json={"time_zone": "Pacific/Kiritimati"})
    assert (r.status_code, r.json()["detail"]) == (403, "step_up_required")
    assert client.get("/settings", headers=h).json()["time_zone"] == "America/New_York"
    # Renaming the assistant, or "changing" to the same zone, needs no step-up.
    r = client.patch(
        "/settings",
        headers=h,
        json={"assistant_name": "Friday", "time_zone": "America/New_York"},
    )
    assert r.status_code == 200, r.text


def test_forget_scrubs_held_items_in_any_status_and_fuller_names(
    client: TestClient, migrated_engine: Engine, app_settings: Any
) -> None:
    owner, h = _owner(migrated_engine, app_settings)
    with Session(migrated_engine) as db, db.begin():
        maya = people.person_for(db, owner, "Maya").id
        task = Task(owner_id=owner, title="T")
        db.add(task)
        db.flush()
        item = Item(
            kind=ItemKind.COMMITMENT,
            text="Lend the tent",
            due=None,
            sources=("message:x",),
            who="Maya Rao",  # the "Maya" card covers fuller names
            direction=Direction.BY_ME,
        )
        row = HeldItem(
            owner_id=owner,
            task_id=task.id,
            round=1,
            kind="commitment",
            reason="person_not_in_scope",
            item=scope_guard.item_to_json(item),
            status="dismissed",  # already decided: still scrubbed
        )
        db.add(row)
        db.flush()
        held_id = row.id
    assert client.post(f"/people/{maya}/forget", headers=h).status_code == 200
    with Session(migrated_engine) as db:
        kept = db.get(HeldItem, held_id)
        assert kept is not None and kept.status == "dismissed"
        assert "Rao" not in kept.item and '"who": ""' in kept.item
