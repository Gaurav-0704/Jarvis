"""The Inbox (#391): recent emails, newest first, owner-scoped, with their
items and read status, and no body."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, timedelta

from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from jarvis_core.api.inbox import SUBJECT_MAX
from jarvis_core.db.models import Device, EmailItem, EmailMessage, User
from jarvis_core.google.categories import MAX_LOOKUPS
from jarvis_core.settings import Settings


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _email(
    engine: Engine,
    owner: uuid.UUID,
    n: int,
    *,
    read_status: str = "read",
    domain: str = "mail.power.example",
    hours: int | None = None,
    subject: str | None = None,
    lookups: int = 0,
) -> uuid.UUID:
    with Session(engine) as db, db.begin():
        e = EmailMessage(
            owner_id=owner,
            gmail_id=f"g{n}",
            thread_id=f"t{n}",
            received_at=datetime(2026, 12, 1, tzinfo=UTC)
            + timedelta(hours=n if hours is None else hours),
            sender=f"Billing <b@{domain}>",
            sender_domain=domain,
            subject=subject
            if subject is not None
            else f"Subject {n} <a href='https://x.example'>pay</a>",
            body="secret body text",
            flags=[],
            read_status=read_status,
            category_lookups=lookups,
        )
        db.add(e)
        db.flush()
        return e.id


def test_lists_newest_first_with_items_and_no_body(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, auth = _owner(migrated_engine, app_settings)
    older = _email(migrated_engine, owner, 1, read_status="skipped")
    newer = _email(migrated_engine, owner, 2)
    with Session(migrated_engine) as db, db.begin():
        db.add(
            EmailItem(
                owner_id=owner,
                email_id=newer,
                kind="bill",
                on_date=date(2026, 12, 15),
                amount=84.20,
                currency="USD",
            )
        )
    body = client.get("/email", headers=auth).json()
    assert [e["id"] for e in body["items"]] == [str(newer), str(older)]
    first = body["items"][0]
    assert first["sender_domain"] == "power.example"  # short form, as elsewhere
    assert first["read_status"] == "read"
    assert [(i["kind"], i["on_date"]) for i in first["items"]] == [
        ("bill", "2026-12-15")
    ]
    assert body["items"][1]["read_status"] == "skipped"
    assert "body" not in first and "sender" not in first
    assert body["next_cursor"] is None


def test_pages_and_is_owner_scoped(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, auth = _owner(migrated_engine, app_settings)
    other, other_auth = _owner(migrated_engine, app_settings)
    ids = [_email(migrated_engine, owner, n) for n in range(5)]
    _email(migrated_engine, other, 9)
    page = client.get("/email?limit=3", headers=auth).json()
    rest = client.get(
        f"/email?limit=3&cursor={page['next_cursor']}", headers=auth
    ).json()
    seen = [e["id"] for e in page["items"] + rest["items"]]
    assert seen == [str(i) for i in reversed(ids)]
    assert rest["next_cursor"] is None
    assert len(client.get("/email", headers=other_auth).json()["items"]) == 1


def test_says_why_an_email_was_skipped(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    """A lookup that gave up must not look like a Promotions/Social filter."""
    owner, auth = _owner(migrated_engine, app_settings)
    by_category = _email(migrated_engine, owner, 1, read_status="skipped")
    # Failed a few times, then found Promotions: still a category skip.
    late_category = _email(
        migrated_engine, owner, 2, read_status="skipped", lookups=MAX_LOOKUPS - 1
    )
    gave_up = _email(
        migrated_engine, owner, 3, read_status="skipped", lookups=MAX_LOOKUPS
    )
    read = _email(migrated_engine, owner, 4)
    reasons = {
        e["id"]: e["skip_reason"]
        for e in client.get("/email", headers=auth).json()["items"]
    }
    assert reasons == {
        str(by_category): "category",
        str(late_category): "category",
        str(gave_up): "lookup_failed",
        str(read): None,
    }


def test_equal_times_page_by_id_without_gaps_or_repeats(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, auth = _owner(migrated_engine, app_settings)
    ids = [_email(migrated_engine, owner, n, hours=0) for n in range(5)]
    seen: list[str] = []
    cursor = ""
    for _ in range(3):
        page = client.get(f"/email?limit=2{cursor}", headers=auth).json()
        seen += [e["id"] for e in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = f"&cursor={page['next_cursor']}"
    assert seen == sorted((str(i) for i in ids), reverse=True)


def test_caps_long_subjects(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner, auth = _owner(migrated_engine, app_settings)
    _email(migrated_engine, owner, 1, subject="x" * 5000)
    _email(migrated_engine, owner, 2, subject="y" * SUBJECT_MAX)
    long_one, exact = reversed(client.get("/email", headers=auth).json()["items"])
    assert long_one["subject"] == "x" * (SUBJECT_MAX - 1) + "…"
    assert exact["subject"] == "y" * SUBJECT_MAX


def test_needs_a_session(client: TestClient) -> None:
    assert client.get("/email").status_code == 401
