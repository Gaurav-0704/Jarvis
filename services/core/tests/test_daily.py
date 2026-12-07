"""Daily checklist and briefs (#55)."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import anyio
import anyio.to_thread
import pytest
from sqlalchemy import Engine, inspect, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.fake import FakeProvider, StepScript
from jarvis_agents.gateway import Gateway, ProviderCall
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_core import daily, jobs, people, sources
from jarvis_core.db.models import (
    ChecklistItem,
    Commitment,
    Job,
    Message,
    PersonFact,
    Task,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits
from jarvis_core.push import service as push
from jarvis_core.settings import Settings

DAY = date(2026, 11, 25)
_REFS = re.compile(r"\[(C\d+)\]")


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    with migrated_engine.begin() as conn:
        for table in ("jobs", "llm_budget_alerts", "llm_usage"):
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    return sessionmaker(bind=migrated_engine, expire_on_commit=False)


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[uuid.UUID, push.Kind]]:
    sent: list[tuple[uuid.UUID, push.Kind]] = []

    def fake_send(
        db: Any, settings: Any, *, owner_id: Any, kind: Any, now: Any
    ) -> None:
        sent.append((owner_id, kind))

    monkeypatch.setattr(push, "send", fake_send)
    return sent


def _owner(
    factory: sessionmaker[Session],
    *,
    zone: str = "America/New_York",
    kill: bool = False,
) -> uuid.UUID:
    with factory() as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, time_zone=zone, kill_switch=kill))
    return uid


def _commitment(
    factory: sessionmaker[Session],
    owner: uuid.UUID,
    what: str,
    due: date | None,
    status: str = "open",
) -> uuid.UUID:
    with factory() as db, db.begin():
        person = people.person_for(db, owner, "Sam")
        row = Commitment(
            owner_id=owner,
            who="Sam",
            what=what,
            due=due,
            direction="by_me",
            status=status,
            source_ref="message:x",
            person_id=person.id,
        )
        db.add(row)
        db.flush()
        return row.id


def _birthday(
    factory: sessionmaker[Session], owner: uuid.UUID, month: int, day: int, status: str
) -> uuid.UUID:
    with factory() as db, db.begin():
        person = people.person_for(db, owner, "Maya")
        fact = PersonFact(
            owner_id=owner,
            person_id=person.id,
            kind="date",
            text="Birthday",
            month=month,
            day=day,
            status=status,
            source_ref="message:x",
        )
        db.add(fact)
        db.flush()
        return fact.id


def _gateway(
    factory: sessionmaker[Session], provider: FakeProvider, daily_usd: str = "5"
) -> Gateway[Any]:
    guard = DbSpendGuard(
        factory,
        Limits(daily_usd=Decimal(daily_usd), monthly_usd=Decimal(20)),
        lambda *a: None,
    )
    return Gateway(RoleModels(models=DEFAULT_MODELS), provider, guard)


def _run(
    factory: sessionmaker[Session],
    owner: uuid.UUID,
    kind: str,
    gateway: Gateway[Any] | None,
    settings: Settings | None,
    key: str = DAY.isoformat(),
) -> Job:
    """Enqueue one job and run the worker in a thread, as the app does."""
    with factory() as db, db.begin():
        jobs.enqueue(db, owner_id=owner, kind=kind, key=key)
    handlers = daily.handlers(gateway, settings)
    anyio.run(anyio.to_thread.run_sync, lambda: jobs.run_due(factory, handlers))
    with factory() as db:
        return db.scalars(
            select(Job).where(Job.owner_id == owner, Job.kind == kind, Job.key == key)
        ).one()


def _daily_messages(factory: sessionmaker[Session], owner: uuid.UUID) -> list[str]:
    with factory() as db:
        task_id = db.scalar(
            select(UserSettings.daily_task_id).where(UserSettings.owner_id == owner)
        )
        if task_id is None:
            return []
        return [
            m.body
            for m in db.scalars(
                select(Message)
                .where(Message.task_id == task_id)
                .order_by(Message.created_at, Message.id)
            )
        ]


def _brief(cite: Callable[[list[str]], list[str]] = lambda refs: refs[:1]) -> Any:
    """A constrained brief answer: the first cited ref, labelled "first"; a
    cite that returns no ref gives an empty (refused) brief."""

    def answer(call: ProviderCall) -> str:
        refs = _REFS.findall(call.messages[0].content)
        return json.dumps(
            {
                "lines": [{"ref": r, "label": "first"} for r in cite(refs)],
            }
        )

    return answer


# --- schedule -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        ("00:10", ["checklist"]),
        ("05:59", ["checklist"]),
        # Catch-up windows for a laptop that slept (#145): the checklist all
        # day, the morning brief until 12:00, the wrap-up until midnight.
        ("07:45", ["checklist", "morning_brief"]),
        ("10:15", ["checklist", "morning_brief", "nudge"]),
        ("11:00", ["checklist", "morning_brief"]),
        ("11:59", ["checklist", "morning_brief"]),
        ("12:00", ["checklist"]),  # the brief's window has closed
        ("12:40", ["checklist", "nudge"]),
        ("12:30", ["checklist", "nudge"]),
        ("13:15", ["checklist"]),  # a missed nudge is dropped after 45 min
        ("20:30", ["checklist", "evening_wrap_up"]),
        ("23:59", ["checklist", "evening_wrap_up"]),
    ],
)
def test_due_slots(local: str, expected: list[str]) -> None:
    hh, mm = map(int, local.split(":"))
    at = datetime(2026, 11, 25, hh, mm, tzinfo=ZoneInfo("America/New_York"))
    got = [slot.kind for slot, _ in daily.due_slots(at)]
    assert got == expected


def test_schedule_uses_each_owner_time_zone_and_is_idempotent(
    factory: sessionmaker[Session],
) -> None:
    ny = _owner(factory, zone="America/New_York")
    tokyo = _owner(factory, zone="Asia/Tokyo")
    paused = _owner(factory, zone="America/New_York", kill=True)
    now = datetime(2026, 11, 25, 12, 45, tzinfo=UTC)  # 07:45 NY, 21:45 Tokyo
    with factory() as db, db.begin():
        daily.schedule_due(db, now)
        assert daily.schedule_due(db, now) == 0  # idempotent
    with factory() as db:
        rows = db.execute(select(Job.owner_id, Job.kind, Job.key)).all()
    assert (ny, "morning_brief", "2026-11-25") in rows
    assert (tokyo, "evening_wrap_up", "2026-11-25") in rows
    assert not [r for r in rows if r[0] == paused]


# --- checklist ---------------------------------------------------------------------


def test_checklist_is_built_in_code_from_accepted_records(
    factory: sessionmaker[Session], app_settings: Settings
) -> None:
    owner = _owner(factory)
    other = _owner(factory)
    overdue = _commitment(factory, owner, "Return the drill", DAY - timedelta(days=2))
    today = _commitment(factory, owner, "Call the plumber", DAY)
    soon = _commitment(factory, owner, "Book the vet", DAY + timedelta(days=2))
    undated = _commitment(factory, owner, "Fix the gate", None)
    _commitment(factory, owner, "Suggested only", DAY, status="suggested")
    _commitment(factory, owner, "Already done", DAY, status="done")
    _commitment(factory, other, "Someone else's", DAY)
    birthday = _birthday(factory, owner, 11, 28, "accepted")
    _birthday(factory, owner, 11, 27, "suggested")
    _birthday(factory, owner, 3, 3, "accepted")  # too far off

    job = _run(factory, owner, "checklist", None, app_settings)
    assert (job.status, job.outcome) == ("done", "items:5")
    with factory() as db:
        items = db.scalars(
            select(ChecklistItem)
            .where(ChecklistItem.owner_id == owner, ChecklistItem.day == DAY)
            .order_by(ChecklistItem.position)
        ).all()
    assert [(i.ref, i.section) for i in items] == [
        (f"commitment:{overdue}", "overdue"),
        (f"commitment:{today}", "today"),
        (f"fact:{birthday}", "date"),
        (f"commitment:{soon}", "soon"),
        (f"commitment:{undated}", "open"),
    ]
    with factory() as db:
        lines = [line for _, line in daily.checklist_lines(db, owner, DAY)]
    assert lines == [
        "Return the drill (you to Sam), overdue since 2026-11-23",
        "Call the plumber (you to Sam), due today",
        "Birthday (Maya) on 11-28",
        "Book the vet (you to Sam), due 2026-11-27",
        "Fix the gate (you to Sam)",
    ]
    assert _daily_messages(factory, owner) == []  # midnight build posts nothing


def test_checklist_rows_hold_no_text(migrated_engine: Engine) -> None:
    columns = {
        c["name"] for c in inspect(migrated_engine).get_columns("checklist_items")
    }
    assert columns == {
        "id",
        "owner_id",
        "day",
        "ref",
        "section",
        "position",
        "created_at",
    }


# --- briefs ------------------------------------------------------------------------


def test_morning_brief_is_cited_posted_and_pushed(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    _commitment(factory, owner, "Return the drill", DAY)
    provider = FakeProvider(responder=StepScript(brief=[_brief()]))
    job = _run(
        factory, owner, "morning_brief", _gateway(factory, provider), app_settings
    )
    assert (job.status, job.outcome) == ("done", "model")
    (body,) = _daily_messages(factory, owner)
    assert body.startswith("Morning brief")
    # rendered by code from the record, with the model's fixed label
    assert "- Do first: Return the drill (you to Sam), due today" in body
    assert pushes == [(owner, push.Kind.MORNING_BRIEF)]
    sent = provider.calls[0].messages[0].content
    assert "[C1] Return the drill (you to Sam), due today" in sent
    assert "commitment:" not in sent  # models never see record ids


@pytest.mark.parametrize(
    "case", ["uncited", "made-up ref", "over budget", "no gateway"]
)
def test_brief_falls_back_to_the_code_rendered_list(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
    case: str,
) -> None:
    owner = _owner(factory)
    _commitment(factory, owner, "Return the drill", DAY)
    cite = {"uncited": lambda r: [], "made-up ref": lambda r: ["C9"]}.get(
        case, lambda r: r[:1]
    )
    provider = FakeProvider(responder=StepScript(brief=[_brief(cite)]))
    gateway = (
        None
        if case == "no gateway"
        else _gateway(
            factory, provider, daily_usd="0" if case == "over budget" else "5"
        )
    )
    job = _run(factory, owner, "evening_wrap_up", gateway, app_settings)
    assert (job.status, job.outcome) == ("done", "code")
    (body,) = _daily_messages(factory, owner)
    assert (
        body
        == "Evening wrap-up\n\nStill open:\n- Return the drill (you to Sam), due today"
    )
    assert pushes == [(owner, push.Kind.EVENING_WRAP_UP)]
    if case in ("over budget", "no gateway"):
        assert provider.calls == []


def test_brief_builds_a_missed_checklist_and_says_when_nothing_is_on_it(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    provider = FakeProvider(responder=StepScript())
    job = _run(
        factory, owner, "morning_brief", _gateway(factory, provider), app_settings
    )
    assert job.outcome == "empty"
    assert _daily_messages(factory, owner) == [daily.NOTHING_TODAY]
    assert pushes == [] and provider.calls == []


# --- nudges ----------------------------------------------------------------------


def test_nudges_make_no_model_call(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    for i in range(7):
        _commitment(factory, owner, f"Item {chr(65 + i)}", DAY)
    provider = FakeProvider(responder=StepScript())  # any call would raise
    job = _run(
        factory,
        owner,
        "nudge",
        _gateway(factory, provider),
        app_settings,
        key="2026-11-25T10:00",
    )
    assert (job.status, job.outcome) == ("done", "items:7")
    (body,) = _daily_messages(factory, owner)
    assert body.startswith("Still on your list:") and body.endswith("(and 2 more)")
    assert provider.calls == []
    assert pushes == [(owner, push.Kind.NUDGE)]


def test_nothing_open_means_no_nudge(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    done = _commitment(factory, owner, "Return the drill", DAY)
    _run(factory, owner, "checklist", None, app_settings)
    with factory() as db, db.begin():
        db.execute(
            update(Commitment).where(Commitment.id == done).values(status="done")
        )
    job = _run(factory, owner, "nudge", None, app_settings, key="2026-11-25T12:30")
    assert job.outcome == "nothing_open"
    assert _daily_messages(factory, owner) == [] and pushes == []


# --- safety ----------------------------------------------------------------------


def test_kill_switch_stops_every_daily_job(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory, kill=True)
    _commitment(factory, owner, "Return the drill", DAY)
    provider = FakeProvider(responder=StepScript())
    for kind in ("checklist", "morning_brief", "nudge", "evening_wrap_up"):
        job = _run(factory, owner, kind, _gateway(factory, provider), app_settings)
        assert (job.status, job.outcome) == ("skipped", "paused")
    assert _daily_messages(factory, owner) == [] and pushes == []
    assert provider.calls == []


def test_a_fenced_out_worker_posts_nothing(
    factory: sessionmaker[Session], app_settings: Settings
) -> None:
    owner = _owner(factory)
    _commitment(factory, owner, "Return the drill", DAY)
    with factory() as db, db.begin():
        jobs.enqueue(db, owner_id=owner, kind="nudge", key="2026-11-25T10:00")
        stale = jobs.claim(db)
    assert stale is not None
    with factory() as db, db.begin():  # another worker took it over
        db.execute(update(Job).where(Job.id == stale.id).values(attempts=2))
    handler = daily.handlers(None, app_settings)["nudge"]
    handler(factory, stale)
    assert _daily_messages(factory, owner) == []


def test_jobs_run_in_deployed_apps_but_not_in_tests(app_settings: Settings) -> None:
    assert not app_settings.jobs_on()
    assert app_settings.model_copy(update={"run_jobs": True}).jobs_on()


# --- verification (#56) -------------------------------------------------------------


def _verification(factory: sessionmaker[Session], owner: uuid.UUID) -> Any:
    from jarvis_core.db.models import Verification

    with factory() as db:  # the run that produced the message the owner saw
        return db.scalars(
            select(Verification).where(
                Verification.owner_id == owner, Verification.message_id.is_not(None)
            )
        ).one()


def test_a_model_brief_is_verified_l0_to_l2(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    _commitment(factory, owner, "Return the drill", DAY)
    provider = FakeProvider(responder=StepScript(brief=[_brief()]))
    job = _run(
        factory, owner, "morning_brief", _gateway(factory, provider), app_settings
    )
    assert job.outcome == "model"
    row = _verification(factory, owner)
    assert (row.stakes, row.passed, row.confidence) == ("routine", True, "high")
    assert [lvl["level"] for lvl in row.levels] == ["L0", "L1", "L2"]
    assert [StepScript.step_of(c) for c in provider.calls] == ["brief", "verify"]


def test_a_brief_the_verifier_rejects_falls_back_to_code(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    _commitment(factory, owner, "Return the drill", DAY)
    rejected = json.dumps(
        {
            "claims": [{"ref": "I1", "verdict": "unsupported", "note": "not today"}],
            "confidence": "medium",
        }
    )
    provider = FakeProvider(responder=StepScript(brief=[_brief()], verify=[rejected]))
    job = _run(
        factory, owner, "morning_brief", _gateway(factory, provider), app_settings
    )
    assert job.outcome == "code"
    (body,) = _daily_messages(factory, owner)
    assert "Do first:" not in body  # the model's choice isn't used
    row = _verification(factory, owner)
    assert (row.stakes, row.passed, row.confidence) == ("low", True, "medium")
    assert [lvl["level"] for lvl in row.levels] == ["L0"]
    from jarvis_core.db.models import Verification

    with factory() as db:  # the rejected model brief is recorded too
        (rejected_run,) = db.scalars(
            select(Verification).where(
                Verification.owner_id == owner, Verification.message_id.is_(None)
            )
        ).all()
    assert (rejected_run.subject, rejected_run.passed) == ("daily_brief", False)
    assert rejected_run.levels[-1]["problems"] == ["I1:unsupported"]


def test_code_rendered_lines_link_to_their_records(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    owner = _owner(factory)
    first = _commitment(factory, owner, "Return the drill", DAY)
    second = _commitment(factory, owner, "Call the plumber", DAY)
    _run(factory, owner, "nudge", None, app_settings, key="2026-11-25T10:00")
    row = _verification(factory, owner)
    assert row.claims == [
        {"ref": "I1", "sources": [f"commitment:{first}"]},
        {"ref": "I2", "sources": [f"commitment:{second}"]},
    ]
    with factory() as db:
        found = sources.resolve_many(db, owner, [f"commitment:{first}"])
    assert found[f"commitment:{first}"].link == f"/commitments/{first}"


def test_wake_after_sleep_catches_up_once_and_drops_late_nudges(
    factory: sessionmaker[Session],
) -> None:
    """The laptop sleeps from 22:30 to 11:10 (#145): on wake the day's
    checklist and morning brief run once, the 10:00 nudge is dropped, and
    the next ticks add nothing (no job runs twice)."""
    owner = _owner(factory, zone="America/New_York")
    zone = ZoneInfo("America/New_York")
    before = datetime(2026, 11, 24, 22, 30, tzinfo=zone)  # last tick before sleep
    wake = datetime(2026, 11, 25, 11, 10, tzinfo=zone)  # first tick after it

    def today() -> list[tuple[str, str]]:
        with factory() as db:
            rows = db.execute(
                select(Job.kind, Job.key).where(
                    Job.owner_id == owner, Job.key.like("2026-11-25%")
                )
            ).all()
        return sorted((kind, key) for kind, key in rows)

    for at in (before, wake, wake + timedelta(seconds=30), wake + timedelta(minutes=5)):
        with factory() as db, db.begin():
            daily.schedule_due(db, at)
    assert today() == [("checklist", "2026-11-25"), ("morning_brief", "2026-11-25")]
    # Control: awake at 10:05 the nudge would have been scheduled.
    with factory() as db, db.begin():
        daily.schedule_due(db, datetime(2026, 11, 25, 10, 5, tzinfo=zone))
    assert ("nudge", "2026-11-25T10:00") in today()


def test_a_daily_thread_marked_done_is_reopened_when_it_gets_a_post(
    factory: sessionmaker[Session],
    app_settings: Settings,
    pushes: list[tuple[uuid.UUID, push.Kind]],
) -> None:
    """#344: briefs kept posting to a Daily thread the owner had marked
    done, and Tasks (open by default) hid it."""
    owner = _owner(factory)
    _run(factory, owner, "morning_brief", None, app_settings)
    with factory() as db, db.begin():
        task_id = db.scalar(
            select(UserSettings.daily_task_id).where(UserSettings.owner_id == owner)
        )
        db.execute(update(Task).where(Task.id == task_id).values(status="done"))
    _run(factory, owner, "evening_wrap_up", None, app_settings)
    with factory() as db:
        task = db.get(Task, task_id)
        assert task is not None and task.status == "open"
        assert task.updated_at > task.created_at
    assert _daily_messages(factory, owner) == [daily.NOTHING_TODAY] * 2
