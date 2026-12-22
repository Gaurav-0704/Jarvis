"""Memory extraction: the debounced job, its checks and its budget
(Phase 13.2a, #662). The model is the fake provider only."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import anyio
import anyio.to_thread
import pytest
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import memory_extractor as mx
from jarvis_agents.fake import FakeProvider
from jarvis_agents.gateway import Gateway, ProviderCall, ProviderError
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import audit, jobs
from jarvis_core.db.models import (
    MEMORY_KINDS,
    MEMORY_SENSITIVITY,
    MEMORY_TOPICS,
    AuditLogEntry,
    Job,
    LlmUsage,
    MemoryCursor,
    MemoryItem,
    MemorySettings,
    Message,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.memory import extract, store
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
ON = NOW - timedelta(days=1)


_MADE: list[uuid.UUID] = []


@pytest.fixture
def factory(migrated_engine: Engine) -> Iterator[sessionmaker[Session]]:
    with migrated_engine.begin() as conn:
        for table in ("jobs", "llm_budget_alerts", "llm_usage"):
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    yield sessionmaker(bind=migrated_engine, expire_on_commit=False)
    # Owners with memory on and live memories would show up in other tests'
    # memory jobs (the vector job counts every such owner): remove them.
    with migrated_engine.begin() as conn:
        for uid in _MADE:
            conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": uid})
    _MADE.clear()


@pytest.fixture
def budget(app_settings: Settings) -> Settings:
    return app_settings.model_copy(update={"memory_monthly_budget_usd": Decimal(40)})


def _owner(
    factory: sessionmaker[Session],
    *,
    enabled: bool = True,
    topics_off: list[str] | None = None,
) -> uuid.UUID:
    with factory() as db, db.begin():
        uid = uuid.uuid4()
        _MADE.append(uid)
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, time_zone="Asia/Kolkata"))
        db.add(
            MemorySettings(
                owner_id=uid,
                enabled=enabled,
                enabled_at=ON if enabled else None,
                topics_off=topics_off or [],
            )
        )
    return uid


def _say(
    factory: sessionmaker[Session],
    owner: uuid.UUID,
    body: str,
    at: datetime,
    *,
    role: str = "user",
    task: uuid.UUID | None = None,
    pasted: bool = False,
) -> uuid.UUID:
    with factory() as db, db.begin():
        row = Message(
            owner_id=owner,
            task_id=task,
            role=role,
            body=body,
            created_at=at,
            pasted=pasted,
        )
        db.add(row)
        db.flush()
        return row.id


def _gateway(factory: sessionmaker[Session], provider: FakeProvider) -> Gateway[Any]:
    guard = DbSpendGuard(
        factory, Limits(daily_usd=Decimal(5), monthly_usd=Decimal(40)), lambda *a: None
    )
    return Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)


def op(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "op": "add",
        "kind": "preference",
        "text": "Prefers calls after 4 pm",
        "why": None,
        "valid_from": None,
        "valid_to": None,
        "importance": 3,
        "sensitivity": "normal",
        "topic": "work",
        "sources": ["S1"],
        "replaces": None,
    }
    return base | overrides


def answer(*ops: dict[str, Any]) -> str:
    return json.dumps({"ops": list(ops)})


def _run(
    factory: sessionmaker[Session],
    owner: uuid.UUID,
    provider: FakeProvider,
    settings: Settings | None,
    *,
    thread: str = extract.MAIN,
    gateway: Gateway[Any] | str | None = "make",
) -> Job:
    key = f"{thread}:{uuid.uuid4()}"
    with factory() as db, db.begin():
        jobs.enqueue(db, owner_id=owner, kind=extract.KIND, key=key)
    gw = _gateway(factory, provider) if gateway == "make" else gateway
    handlers = extract.handlers(gw, settings)  # type: ignore[arg-type]
    anyio.run(anyio.to_thread.run_sync, lambda: jobs.run_due(factory, handlers))
    with factory() as db:
        return db.scalars(
            select(Job).where(Job.owner_id == owner, Job.key == key)
        ).one()


def _memories(factory: sessionmaker[Session], owner: uuid.UUID) -> list[MemoryItem]:
    with factory() as db:
        return list(
            db.scalars(
                select(MemoryItem)
                .where(MemoryItem.owner_id == owner)
                .order_by(MemoryItem.recorded_at)
            )
        )


def _cursor(factory: sessionmaker[Session], owner: uuid.UUID) -> MemoryCursor | None:
    with factory() as db:
        return db.get(MemoryCursor, (owner, extract.MAIN))


# --- the closed lists ------------------------------------------------------------


def test_the_agent_and_the_database_share_the_closed_lists() -> None:
    assert mx.KINDS == MEMORY_KINDS
    assert mx.SENSITIVITY == MEMORY_SENSITIVITY
    assert mx.TOPICS == MEMORY_TOPICS


# --- scheduling ------------------------------------------------------------------


def _due(
    factory: sessionmaker[Session],
    settings: Settings | None,
    now: datetime,
    owner: uuid.UUID,
) -> int:
    """How many extraction jobs this owner has after one scheduling pass."""
    with factory() as db, db.begin():
        extract.schedule_due(db, now, settings)
    with factory() as db:
        return len(
            db.scalars(
                select(Job).where(Job.owner_id == owner, Job.kind == extract.KIND)
            ).all()
        )


def test_a_thread_is_queued_after_ten_quiet_minutes(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    assert _due(factory, budget, NOW + timedelta(minutes=9), owner) == 0
    assert _due(factory, budget, NOW + timedelta(minutes=10), owner) == 1
    assert _due(factory, budget, NOW + timedelta(minutes=20), owner) == 1  # queued once


def test_fifteen_waiting_messages_queue_it_at_once(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    for n in range(extract.BURST):
        _say(factory, owner, f"note number {n}", NOW + timedelta(seconds=n))
    assert _due(factory, budget, NOW + timedelta(seconds=20), owner) == 1


@pytest.mark.parametrize(
    "case", ["no budget", "memory off", "off the record", "before on"]
)
def test_nothing_is_queued_when_extraction_may_not_run(
    factory: sessionmaker[Session], budget: Settings, app_settings: Settings, case: str
) -> None:
    owner = _owner(factory, enabled=case != "memory off")
    task = None
    if case == "off the record":
        with factory() as db, db.begin():
            row = Task(owner_id=owner, title="Private", off_the_record=True)
            db.add(row)
            db.flush()
            task = row.id
    at = ON - timedelta(hours=1) if case == "before on" else NOW
    _say(factory, owner, "I prefer calls after 4 pm", at, task=task)
    settings = app_settings if case == "no budget" else budget
    assert app_settings.memory_monthly_budget_usd is None  # the default: off
    assert _due(factory, settings, NOW + timedelta(hours=1), owner) == 0


def test_remember_that_queues_the_thread_at_once(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    for words, queued in [
        ("Remember that my passport renewal is in March", True),
        ("yaad rakhna, Niha's birthday is on 4 May", True),
        ("గుర్తు పెట్టుకో: I take the 8 am train", True),
        ("I like tea", False),
        ("I don't remember her name", False),
        ("do you remember what I said?", False),
        ("Remember when we went to Goa?", False),
        ("please don't forget the 3 pm call", True),
    ]:
        with factory() as db, db.begin():
            row = Message(owner_id=owner, role="user", body=words, created_at=NOW)
            db.add(row)
            db.flush()
            assert extract.on_owner_message(db, row, budget) is queued, words


# --- one run ---------------------------------------------------------------------


def test_the_owners_words_become_an_active_memory(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    said = _say(factory, owner, "Which time works for calls?", NOW)
    _say(
        factory,
        owner,
        "Mornings or after 4 pm.",
        NOW + timedelta(seconds=1),
        role="assistant",
    )
    second = _say(
        factory,
        owner,
        "After 4 pm please, mornings are for deep work",
        NOW + timedelta(seconds=2),
    )
    provider = FakeProvider(
        script=[answer(op(sources=["S1", "S2"], why="Mornings are for deep work"))]
    )
    job = _run(factory, owner, provider, budget)
    assert (job.status, job.outcome) == (
        "done",
        "add1 sug0 sup0 held0 drop0",
    )
    (item,) = _memories(factory, owner)
    assert (item.status, item.trust) == ("active", "owner_said")
    assert item.source_refs == [f"message:{said}", f"message:{second}"]
    sent = provider.calls[0].messages[0].content
    assert "S1 (2026-12-16) owner: Which time works for calls?" in sent
    assert "C1 assistant (context only): Mornings or after 4 pm." in sent
    assert provider.calls[0].model == "claude-haiku-5-5"
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == second
    assert cursor.busy_until is None
    with factory() as db:
        usage = db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner)).one()
        assert usage.role == "memory"
        entry = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner,
                AuditLogEntry.action == "memory.created",
            )
        ).one()
        assert entry.actor == extract.ACTOR
        assert "4 pm" not in json.dumps(entry.details)  # ids and codes only
    # Nothing new: the next run reads nothing and calls no model.
    again = _run(factory, owner, FakeProvider(script=[]), budget)
    assert again.outcome == "nothing"
    assert said != second


def test_words_from_the_assistant_are_only_a_suggestion(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(
        factory,
        owner,
        "Option 1 is monthly; option 2 is yearly at 90 dollars",
        NOW,
        role="assistant",
    )
    _say(factory, owner, "Go with option 2", NOW + timedelta(seconds=1))
    provider = FakeProvider(
        script=[answer(op(text="Chose the yearly plan at 90 dollars", sources=["S1"]))]
    )
    job = _run(factory, owner, provider, budget)
    assert (job.outcome or "").startswith("add0 sug1")
    (item,) = _memories(factory, owner)
    assert (item.status, item.trust) == ("suggested", "derived")


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        (op(text="Prefers calls with Priya after 4 pm"), "unknown_name"),
        (op(valid_from="2027-01-01"), "valid_from_future"),
        (op(sources=["C1"]), "context_source"),
        (op(topic="health", text="Prefers calls after 4 pm for health"), "topic_off"),
    ],
)
def test_checks_drop_a_bad_op_and_keep_the_rest(
    factory: sessionmaker[Session], budget: Settings, bad: dict[str, Any], code: str
) -> None:
    owner = _owner(factory, topics_off=["health"])
    _say(factory, owner, "Ok noted", NOW - timedelta(seconds=1), role="assistant")
    _say(factory, owner, "I prefer calls after 4 pm and I run on Sundays", NOW)
    good = op(
        kind="routine", text="Runs on Sundays", topic="health" if False else "general"
    )
    job = _run(factory, owner, FakeProvider(script=[answer(bad, good)]), budget)
    assert job.outcome == "add1 sug0 sup0 held0 drop1", code
    assert [m.text for m in _memories(factory, owner)] == ["Runs on Sundays"]


def test_a_change_of_mind_supersedes_the_memory_shown(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    first = FakeProvider(script=[answer(op(text="Prefers calls in the morning"))])
    _say(factory, owner, "I prefer calls in the morning", NOW - timedelta(hours=2))
    _run(factory, owner, first, budget)
    _say(factory, owner, "Actually I now prefer calls after 4 pm", NOW)

    def second(call: ProviderCall) -> str:
        shown = call.messages[0].content
        ref = re.search(
            r"(M\d+) \[preference, active\] Prefers calls in the morning", shown
        )
        assert ref is not None
        return answer(op(op="supersede", replaces=ref.group(1)))

    job = _run(factory, owner, FakeProvider(responder=second), budget)
    assert job.outcome == "add1 sug0 sup1 held0 drop0"
    old, new = _memories(factory, owner)
    assert (old.status, new.status) == ("superseded", "active")
    assert new.supersedes_id == old.id


def test_a_conflict_is_held_not_written(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I hate early meetings", NOW - timedelta(hours=2))
    _run(
        factory,
        owner,
        FakeProvider(script=[answer(op(text="Hates early meetings"))]),
        budget,
    )
    _say(factory, owner, "An early meeting is fine tomorrow", NOW)
    held = answer(op(op="conflict", replaces="M1", text="An early meeting is fine"))
    job = _run(factory, owner, FakeProvider(script=[held]), budget)
    assert "held1" in (job.outcome or "")
    assert len(_memories(factory, owner)) == 1


def test_remember_that_makes_it_important(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "Remember that I take the 8 am train", NOW)
    script = [answer(op(kind="routine", text="Takes the 8 am train", importance=2))]
    _run(factory, owner, FakeProvider(script=script), budget)
    (item,) = _memories(factory, owner)
    assert item.importance == 5


def test_a_pasted_message_is_only_a_suggestion(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW, pasted=True)
    _run(factory, owner, FakeProvider(script=[answer(op())]), budget)
    (item,) = _memories(factory, owner)
    assert (item.status, item.trust) == ("suggested", "derived")


def test_acknowledgements_alone_cost_nothing(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    last = _say(factory, owner, "ok thanks!", NOW)
    _say(factory, owner, "👍", NOW + timedelta(seconds=1))
    last = _say(factory, owner, "haan", NOW + timedelta(seconds=2))
    job = _run(factory, owner, FakeProvider(script=[]), budget)  # a call would fail
    assert job.outcome == "nothing"
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == last


@pytest.mark.parametrize("case", ["unset", "spent", "no gateway"])
def test_no_budget_no_model_call(
    factory: sessionmaker[Session], budget: Settings, app_settings: Settings, case: str
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    settings = app_settings if case == "unset" else budget
    if case == "spent":
        settings = budget.model_copy(
            update={"memory_monthly_budget_usd": Decimal("0.0001")}
        )
    job = _run(
        factory,
        owner,
        FakeProvider(script=[]),
        settings,
        gateway=None if case == "no gateway" else "make",
    )
    assert (
        job.outcome
        == {"unset": "no_budget", "spent": "budget", "no gateway": "no_model"}[case]
    )
    assert _memories(factory, owner) == []
    cursor = _cursor(factory, owner)
    assert cursor is None or cursor.last_message_id is None  # waits, not skipped


def test_the_cap_counts_only_this_months_memory_spend(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    with factory() as db, db.begin():
        for role, cost in (("memory", "39.99"), ("ceo", "5")):
            db.add(
                LlmUsage(
                    owner_id=owner,
                    role=role,
                    model="claude-haiku-5-5",
                    status="settled",
                    reserved_usd=Decimal(cost),
                    cost_usd=Decimal(cost),
                )
            )
        assert extract.memory_spend(db, owner, datetime.now(UTC)) == Decimal("39.99")
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    job = _run(factory, owner, FakeProvider(script=[]), budget)
    assert job.outcome == "budget"


def test_a_refused_answer_costs_once(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    said = _say(factory, owner, "I prefer calls after 4 pm", NOW)
    job = _run(factory, owner, FakeProvider(script=['{"ops": [], "x": 1}']), budget)
    assert job.outcome == "refused"
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == said


def test_a_held_thread_is_retried_later(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    with factory() as db, db.begin():
        db.add(
            MemoryCursor(
                owner_id=owner,
                thread=extract.MAIN,
                last_at=ON,
                busy_until=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    job = _run(factory, owner, FakeProvider(script=[]), budget)
    assert job.status == "queued" and job.attempts == 1  # retried later


def test_memory_off_or_off_the_record_stops_a_queued_job(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    with factory() as db, db.begin():
        row = Task(owner_id=owner, title="Private", off_the_record=True)
        db.add(row)
        db.flush()
        task = row.id
    _say(factory, owner, "My salary is private", NOW, task=task)
    job = _run(factory, owner, FakeProvider(script=[]), budget, thread=str(task))
    assert job.outcome == "off_the_record"
    with factory() as db, db.begin():
        db.get(MemorySettings, owner).enabled = False  # type: ignore[union-attr]
    job = _run(factory, owner, FakeProvider(script=[]), budget)
    assert job.outcome == "memory_off"


@pytest.mark.parametrize(
    ("words", "ack"),
    [
        ("ok thanks!", True),
        ("Haan, theek hai", True),
        ("👍🙏", True),
        ("ok, I prefer tea", False),
        ("No meetings on Fridays", False),
    ],
)
def test_only_acknowledgements_are_skipped(words: str, ack: bool) -> None:
    assert extract.only_ack(words) is ack


def test_the_migration_switches_memory_on_only_for_the_bootstrap_owner(
    migrated_engine: Engine,
) -> None:
    """Migration 0056 (D14) on an existing install, run in a transaction
    that is rolled back: the bootstrap owner gets memory on; an owner who
    already chose keeps their choice; any other account stays off."""
    import importlib

    migration = importlib.import_module(
        "jarvis_core.migrations.versions.0056_memory_extraction"
    )
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            with Session(bind=conn) as db:
                ids = [uuid.uuid4() for _ in range(3)]
                for uid in ids:
                    db.add(User(id=uid, owner_id=uid, display_name="Owner"))
                db.flush()
                chose, owner, other = ids
                db.add(MemorySettings(owner_id=chose, enabled=False))
                for uid in (chose, owner):
                    audit.append(
                        db,
                        owner_id=uid,
                        actor=f"user:{uid}",
                        action="auth.owner.bootstrap",
                        target=Ref.of("device", uuid.uuid4()),
                    )
                db.flush()
                conn.execute(text(migration.SWITCH_ON_OWNER))
                got = dict(
                    conn.execute(
                        select(MemorySettings.owner_id, MemorySettings.enabled).where(
                            MemorySettings.owner_id.in_(ids)
                        )
                    ).all()
                )
            assert got == {chose: False, owner: True}  # `other` has no row: off
            assert other not in got
        finally:
            tx.rollback()


# --- review fixes (#663) -----------------------------------------------------------


def _prep(said: str, at: datetime = NOW, context: str = "") -> extract.Prepared:
    message = Message(
        id=uuid.uuid4(), owner_id=uuid.uuid4(), role="user", body=said, created_at=at
    )
    zone = ZoneInfo("Asia/Kolkata")
    return extract.Prepared(
        batch=mx.Batch(today=at.astimezone(zone).date(), zone=str(zone), turns=[]),
        messages={"S1": message},
        known={},
        context_text=context,
        remember=frozenset(),
        last=(at, message.id),
        name="Jarvis",
        zone=zone,
        forgot=0,
        enabled_at=ON,
    )


def _op(text: str, **overrides: Any) -> mx.Op:
    base: dict[str, Any] = {
        "op": "add",
        "kind": "person",
        "text": text,
        "why": None,
        "valid_from": None,
        "valid_to": None,
        "importance": 3,
        "sensitivity": "normal",
        "topic": "work",
        "sources": ("S1",),
        "replaces": None,
    }
    return mx.Op(**(base | overrides))


@pytest.mark.parametrize(
    ("said", "text", "result"),
    [
        # A name in first position is checked like any other.
        ("my manager is being difficult", "Rahul is the owner's manager", "drop"),
        ("my manager Rahul is being difficult", "Rahul is the owner's manager", "ok"),
        # A lowercase lead doesn't skip the name.
        ("I like calls in the evening", "prefers calls with Priya", "drop"),
        # Whole words only: "Ram" is not in "program".
        ("the program starts at 9", "Ram runs the program at 9", "drop"),
        # A sentence-opening verb whose stem the owner used is fine.
        ("I run on Sundays", "Runs on Sundays", "ok"),
        ("we meet on Mondays", "Meets the team on Mondays", "ok"),
        # A capitalised opener that isn't a common word or the owner's own
        # is checked like any name.
        ("I prefer the yearly plan", "Kiran prefers the yearly plan", "drop"),
        # Devanagari and Telugu have no capitals: a word the owner didn't
        # write makes the memory a suggestion.
        ("मेरे मैनेजर मुश्किल हैं", "राहुल मालिक के मैनेजर हैं", "derived"),
        ("రాహుల్ నా మేనేజర్", "రాహుల్ నా మేనేజర్", "ok"),
        ("నా మేనేజర్ కష్టం", "రాహుల్ నా మేనేజర్", "derived"),
        # Capitals in any script, first in the sentence or not.
        (
            "my new boss manages the whole design team at work",
            "Émile manages the owner's design team at work",
            "drop",
        ),
        ("I met my new boss today", "Met ÉMILE, the new boss", "drop"),
        ("I met my new boss today", "Met the new boss Łukasz", "drop"),
        ("I met my new boss today", "Met the new boss Жанна", "drop"),
        ("I met Émile, my new boss", "Met Émile, the new boss", "ok"),
        # The whole word, apostrophe and all: "I'd" is not "D'Souza".
        ("I'd like calls after 4pm", "D'Souza prefers calls after 4 PM", "drop"),
        ("calls with Priya's team", "Prefers calls with Priya", "ok"),
        # A modal verb is no common opener; a stem must be the owner's own.
        ("I can call after 4", "Will calls after 4", "drop"),
        ("the gate calls after 4 changed", "Gates calls after 4", "ok"),
    ],
)
def test_names_are_checked_in_every_position_and_script(
    said: str, text: str, result: str
) -> None:
    derived, drop = extract._check(_op(text), _prep(said))
    found = "drop" if drop == "unknown_name" else "derived" if derived else "ok"
    assert found == result


def test_an_openers_stem_must_be_the_owners_own_word() -> None:
    text = "Gates prefers calls after 4 pm"
    said = "I prefer calls after 4 pm"
    drop = extract._check(_op(text), _prep(said, context="the gate is shut"))[1]
    assert drop == "unknown_name"
    assert extract._check(_op(text), _prep(f"{said} at the gate"))[1] is None


def test_one_shared_word_is_not_the_owners_words() -> None:
    said = "Can you summarise the email from the bank?"
    context = "The email says the loan offer ends Friday at 12 percent"
    text = "Loan offer from the email ends Friday at 12 percent"
    derived, drop = extract._check(_op(text, kind="fact"), _prep(said, context=context))
    assert (derived, drop) == (True, None)


def test_valid_from_is_the_owners_day_not_utc() -> None:
    # 23:00 UTC on the 16th is 04:30 on the 17th in India: "starting today".
    late = datetime(2026, 12, 16, 23, 0, tzinfo=UTC)
    prep = _prep("starting today I take the 8 am train", at=late)
    text = "Takes the 8 am train"
    today = date(2026, 12, 17)
    assert extract._check(_op(text, valid_from=today), prep)[1] is None
    tomorrow = date(2026, 12, 18)
    assert extract._check(_op(text, valid_from=tomorrow), prep)[1] == (
        "valid_from_future"
    )


def test_a_skipped_batch_is_queued_again_the_next_day(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    later = NOW + timedelta(minutes=20)
    assert _due(factory, budget, later, owner) == 1
    with factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE jobs SET status = 'done', outcome = 'budget'"
                " WHERE owner_id = :o"
            ),
            {"o": owner},
        )
    assert _due(factory, budget, later + timedelta(hours=1), owner) == 1  # not today
    assert _due(factory, budget, later + timedelta(days=1), owner) == 2  # tomorrow


def test_threads_held_back_cant_starve_new_ones(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    tasks = []
    with factory() as db, db.begin():
        for n in range(extract.SCHEDULE_LIMIT + 1):
            row = Task(owner_id=owner, title=f"t{n}")
            db.add(row)
            db.flush()
            tasks.append(row.id)
    for n, task in enumerate(tasks[:-1]):
        _say(factory, owner, f"note {n}", NOW + timedelta(seconds=n), task=task)
    later = NOW + timedelta(hours=1)
    assert _due(factory, budget, later, owner) == extract.SCHEDULE_LIMIT
    # All of those are held back (spent keys); a new thread still gets in.
    _say(factory, owner, "a new note", later, task=tasks[-1])
    assert _due(factory, budget, later + timedelta(minutes=11), owner) == (
        extract.SCHEDULE_LIMIT + 1
    )


def test_remember_queues_nothing_without_a_budget(
    factory: sessionmaker[Session], app_settings: Settings
) -> None:
    owner = _owner(factory)
    with factory() as db, db.begin():
        row = Message(
            owner_id=owner, role="user", body="Remember my gate code", created_at=NOW
        )
        db.add(row)
        db.flush()
        assert extract.on_owner_message(db, row, app_settings) is False


def test_a_pasted_remember_is_not_importance_five(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "Remember: I prefer calls after 4 pm", NOW, pasted=True)
    _run(factory, owner, FakeProvider(script=[answer(op(importance=2))]), budget)
    (item,) = _memories(factory, owner)
    assert (item.importance, item.status) == (2, "suggested")


def _kill(factory: sessionmaker[Session], owner: uuid.UUID, on: bool) -> None:
    with factory() as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == owner)
            .values(kill_switch=on)
        )


def test_the_kill_switch_stops_extraction_before_the_call(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    _kill(factory, owner, True)
    job = _run(factory, owner, FakeProvider(script=[]), budget)  # a call would fail
    assert job.outcome == "paused"  # the job runner's own check
    assert _cursor(factory, owner) is None  # nothing read, tried again later
    with factory() as db:  # and the run's own policy check says no
        assert extract._allowed(db, owner, extract.MAIN) is False


def test_the_kill_switch_during_the_call_writes_nothing(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)

    def respond(call: ProviderCall) -> str:
        _kill(factory, owner, True)
        return answer(op())

    job = _run(factory, owner, FakeProvider(responder=respond), budget)
    assert job.outcome == "denied"
    assert _memories(factory, owner) == []
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id is None
    assert cursor.busy_until is None


def test_a_forget_during_the_call_writes_nothing(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    said = _say(factory, owner, "I prefer calls after 4 pm", NOW)

    def respond(call: ProviderCall) -> str:
        with factory() as db, db.begin():
            store.forget_all(db, owner, who="user:owner")
        return answer(op())

    job = _run(factory, owner, FakeProvider(responder=respond), budget)
    assert job.outcome == "forgotten"
    assert _memories(factory, owner) == []
    cursor = _cursor(factory, owner)  # passed over: what was forgotten stays so
    assert cursor is not None and cursor.last_message_id == said


def test_a_single_forget_during_the_call_skips_the_batch(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls in the morning", NOW - timedelta(hours=1))
    _run(
        factory,
        owner,
        FakeProvider(script=[answer(op(text="Prefers calls in the morning"))]),
        budget,
    )
    (kept,) = _memories(factory, owner)
    said = _say(factory, owner, "I prefer calls after 4 pm", NOW)

    def respond(call: ProviderCall) -> str:
        with factory() as db, db.begin():
            store.forget(db, owner, kept.id, who="user:owner")
        return answer(op())

    job = _run(factory, owner, FakeProvider(responder=respond), budget)
    assert job.outcome == "forgotten"
    assert _memories(factory, owner) == []
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == said


def test_memory_switched_off_and_on_during_the_call_writes_nothing(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "I prefer calls after 4 pm", NOW)

    def respond(call: ProviderCall) -> str:
        with factory() as db, db.begin():
            row = db.get(MemorySettings, owner)
            assert row is not None
            row.enabled_at = datetime.now(UTC)  # off, then on again
        return answer(op())

    job = _run(factory, owner, FakeProvider(responder=respond), budget)
    assert job.outcome == "memory_off"
    assert _memories(factory, owner) == []


def test_no_reply_from_before_switch_on_is_sent(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    _say(factory, owner, "Old reply", ON - timedelta(hours=1), role="assistant")
    _say(factory, owner, "I prefer calls after 4 pm", NOW)
    provider = FakeProvider(script=[answer()])
    _run(factory, owner, provider, budget)
    assert "Old reply" not in provider.calls[0].messages[0].content


def test_a_provider_error_is_retried_and_then_runs(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    said = _say(factory, owner, "I prefer calls after 4 pm", NOW)
    failing = True

    def respond(call: ProviderCall) -> str:
        if failing:
            raise ProviderError("provider down", may_be_billed=False)
        return answer(op())

    provider = FakeProvider(responder=respond)
    job = _run(factory, owner, provider, budget)
    assert (job.status, job.attempts) == ("queued", 1)
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.busy_until is None  # freed for the retry
    assert cursor.last_message_id is None
    failing = False
    with factory() as db, db.begin():
        db.execute(text("UPDATE jobs SET run_at = now() WHERE id = :j"), {"j": job.id})
    handlers = extract.handlers(_gateway(factory, provider), budget)
    anyio.run(anyio.to_thread.run_sync, lambda: jobs.run_due(factory, handlers))
    with factory() as db:
        done = db.get(Job, job.id)
        assert done is not None
        assert (done.status, done.outcome) == ("done", "add1 sug0 sup0 held0 drop0")
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == said


def test_more_than_a_batch_is_read_over_two_runs(
    factory: sessionmaker[Session], budget: Settings
) -> None:
    owner = _owner(factory)
    ids = [
        _say(factory, owner, f"note number {n}", NOW + timedelta(seconds=n))
        for n in range(extract.MAX_BATCH + 5)
    ]
    provider = FakeProvider(script=[answer(), answer()])
    _run(factory, owner, provider, budget)
    first = provider.calls[0].messages[0].content
    assert "note number 29" in first and "note number 30" not in first
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == ids[extract.MAX_BATCH - 1]
    _run(factory, owner, provider, budget)
    second = provider.calls[1].messages[0].content
    assert "note number 30" in second and "note number 29\n" not in second
    cursor = _cursor(factory, owner)
    assert cursor is not None and cursor.last_message_id == ids[-1]
