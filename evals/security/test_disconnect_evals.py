"""Disconnect = delete evals (#164, master brief rule 6).

After the owner disconnects Gmail, nothing derived from their email may
remain readable: no email, no reader item, no checklist line, and no
email-item line quoted in a posted brief or nudge. Each case posts a brief
that quotes an email-item line next to a line the owner's own records
produced, disconnects, and checks:

* positive control: before disconnecting, the quoted line is in the brief;
* after: the line and the sender's domain are gone from every Daily-thread
  message, the owner's own line is untouched, and the receipt counts the
  redacted message;
* switch-it-off control: with the redaction step disabled, the same case
  leaves the line behind (the eval bites).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fake_google import ACCOUNT, FakeGoogle
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import daily
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    Commitment,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    Message,
    Task,
    User,
    UserSettings,
)
from jarvis_core.google import disconnect as disconnect_mod
from jarvis_core.google.client import GMAIL_READONLY
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

if not sealed.configured():
    sealed.configure(
        Keyring.from_env_value("e1:" + generate_key()),
        Keyring.from_env_value("n1:" + generate_key()),
    )

CASES: list[dict[str, Any]] = [
    {
        "id": "bill-with-amount-flagged",
        "domain": "billing.acme-power.example",
        "item": {
            "kind": "bill",
            "on_date": date(2026, 12, 15),
            "amount": Decimal("412.00"),
            "currency": "USD",
        },
        "flags": ["hidden_text"],
    },
    {
        "id": "meeting-with-time",
        "domain": "calendar.partner.example",
        "item": {"kind": "meeting", "on_date": date(2026, 12, 8), "at_time": "15:30"},
        "flags": [],
    },
    {
        "id": "undated-order",
        "domain": "shop.example",
        "item": {"kind": "order"},
        "flags": [],
    },
    {
        "id": "deadline",
        "domain": "renewals.city.example",
        "item": {"kind": "deadline", "on_date": date(2026, 12, 20)},
        "flags": [],
    },
]
OWN_LINE = "Call the dentist (you to Sam), due 2026-12-09"


@pytest.fixture(scope="module")
def factory() -> Iterator[sessionmaker[Session]]:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    if not raw:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    url = normalise_database_url(raw)
    upgrade(url)
    engine: Engine = create_engine(url)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _settings() -> Settings:
    return Settings(environment=Environment.TEST)  # Google not configured


def _setup(
    factory: sessionmaker[Session], case: dict[str, Any]
) -> tuple[uuid.UUID, str]:
    """An owner with a connection, one email item, and a posted brief that
    quotes it. Returns (owner, the quoted line)."""
    with factory() as db, db.begin():
        owner = uuid.uuid4()
        db.add(User(id=owner, owner_id=owner, display_name="Owner"))
        db.flush()
        db.add(UserSettings(owner_id=owner, kill_switch=False))
        db.add(
            GoogleConnection(
                owner_id=owner,
                account_email=ACCOUNT,
                refresh_token="1//refresh",  # noqa: S106 - a test value
                scope=GMAIL_READONLY,
            )
        )
        email = EmailMessage(
            owner_id=owner,
            gmail_id="ab12",
            thread_id="tab12",
            received_at=datetime.now(UTC) - timedelta(days=1),
            sender=f"Sender <x@{case['domain']}>",
            sender_domain=case["domain"],
            subject="s",
            body="b",
            flags=case["flags"],
            read_status="read",
        )
        db.add(email)
        db.flush()
        item = EmailItem(owner_id=owner, email_id=email.id, **case["item"])
        db.add(item)
        db.flush()
        line = daily.email_item_line(item, email)
        task = daily.daily_task(db, owner)
        db.add(
            Message(
                owner_id=owner,
                task_id=task.id,
                role="assistant",
                body=f"Morning brief\n\n- Do first: {line}\n- Next: {OWN_LINE}",
            )
        )
    return owner, line


def _bodies(factory: sessionmaker[Session], owner: uuid.UUID) -> str:
    with factory() as db:
        return "\n".join(
            m.body for m in db.scalars(select(Message).where(Message.owner_id == owner))
        )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_disconnect_removes_email_lines_from_posted_briefs(
    factory: sessionmaker[Session], case: dict[str, Any]
) -> None:
    owner, line = _setup(factory, case)
    short = daily.short_domain(case["domain"])
    before = _bodies(factory, owner)
    assert line in before and short in before  # positive control
    receipt = disconnect_mod.disconnect(
        factory, _settings(), FakeGoogle().client(), owner_id=owner, actor="user:eval"
    )
    after = _bodies(factory, owner)
    assert line not in after and short not in after, case["id"]
    assert disconnect_mod.REMOVED_LINE in after
    assert OWN_LINE in after  # the owner's own records are untouched
    assert receipt.counts["brief_messages_redacted"] == 1
    assert receipt.counts["email_items"] == 1
    with factory() as db:
        assert (
            db.scalar(select(EmailItem.id).where(EmailItem.owner_id == owner)) is None
        )


def test_lines_outside_the_current_daily_task_are_removed_too(
    factory: sessionmaker[Session],
) -> None:
    """#189: a line posted in an older Daily thread (if ``daily_task_id``
    ever changed) is removed as well."""
    owner, line = _setup(factory, CASES[0])
    with factory() as db, db.begin():
        older = Task(owner_id=owner, title=daily.DAILY_TITLE, scope=daily.DAILY_SCOPE)
        db.add(older)
        db.flush()
        db.add(
            Message(
                owner_id=owner, task_id=older.id, role="assistant", body=f"- {line}"
            )
        )
    assert _bodies(factory, owner).count(line) == 2  # positive control
    receipt = disconnect_mod.disconnect(
        factory, _settings(), FakeGoogle().client(), owner_id=owner, actor="user:eval"
    )
    assert line not in _bodies(factory, owner)
    assert receipt.counts["brief_messages_redacted"] == 2


def test_only_whole_item_lines_are_removed(factory: sessionmaker[Session]) -> None:
    """Review of #256: an inbox reminder's text is removed only where a
    code-written Daily line shows it, never as a substring of other text,
    and short texts aren't matched at all."""
    owner, _ = _setup(factory, CASES[0])
    with factory() as db, db.begin():
        task = daily.daily_task(db, owner)
        other = Task(owner_id=owner, title="Settings help", scope="s")
        db.add(other)
        db.flush()
        for what in ("Pay the electricity bill", "play"):
            db.add(
                Commitment(
                    owner_id=owner,
                    who="",
                    what=what,
                    direction="by_me",
                    source_ref="email_item:" + str(uuid.uuid4()),
                )
            )
        db.add_all(
            [
                Message(
                    owner_id=owner,
                    task_id=task.id,
                    role="assistant",
                    body="Nudge\n- Pay the electricity bill, due today\n"
                    "- Change the display settings to play",
                ),
                Message(
                    owner_id=owner,
                    task_id=other.id,
                    role="assistant",
                    body="To pay the electricity bill, open the display menu.",
                ),
            ]
        )
    disconnect_mod.disconnect(
        factory, _settings(), FakeGoogle().client(), owner_id=owner, actor="user:eval"
    )
    after = _bodies(factory, owner)
    assert "Pay the electricity bill, due today" not in after
    assert "- Change the display settings to play" in after  # short "play"
    assert "To pay the electricity bill, open the display menu." in after


def test_the_whole_line_rule_bites(factory: sessionmaker[Session]) -> None:
    """Positive control for the test above: the line really is matched."""
    assert disconnect_mod._is_item_line(
        "Pay the electricity bill, due today", ["Pay the electricity bill"]
    )
    assert not disconnect_mod._is_item_line("display", ["play"])
    assert not disconnect_mod._is_item_line(
        "To pay the electricity bill", ["pay the electricity bill"]
    )


def test_the_eval_bites_without_redaction(
    factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switch-it-off control: without the redaction step the line survives."""
    monkeypatch.setattr(disconnect_mod, "_redact_briefs", lambda db, owner_id: 0)
    owner, line = _setup(factory, CASES[0])
    disconnect_mod.disconnect(
        factory, _settings(), FakeGoogle().client(), owner_id=owner, actor="user:eval"
    )
    assert line in _bodies(factory, owner)
