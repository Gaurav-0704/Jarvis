"""App shell APIs (issue #28): owner isolation, paging, validation, audit."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from jarvis_core.auth.service import _issue_session
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    CalendarEvent,
    Decision,
    Device,
    Message,
    User,
)
from jarvis_core.settings import Settings


def _owner(
    engine: Engine, settings: Settings, name: str = "Owner"
) -> tuple[uuid.UUID, dict[str, str]]:
    """Create an owner with one device and a session; return (id, auth header)."""
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name=name))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = _issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def owners(
    client: TestClient, migrated_engine: Engine, app_settings: Settings
) -> tuple[tuple[uuid.UUID, dict[str, str]], tuple[uuid.UUID, dict[str, str]]]:
    return _owner(migrated_engine, app_settings, "A"), _owner(
        migrated_engine, app_settings, "B"
    )


def _seed(engine: Engine, owner: uuid.UUID) -> dict[str, uuid.UUID]:
    """One approval, decision, event and main-thread message for ``owner``."""
    now = datetime.now(UTC)
    with Session(engine) as db, db.begin():
        a = Approval(
            owner_id=owner, action="email.draft", target="to:x", summary="s", risk="low"
        )
        d = Decision(owner_id=owner, title="t", reasoning="r", source_ref="msg:1")
        e = CalendarEvent(
            owner_id=owner, title="e", starts_at=now, ends_at=now + timedelta(hours=1)
        )
        m = Message(owner_id=owner, role="user", body="hi")
        db.add_all([a, d, e, m])
        db.flush()
        return {"approval": a.id, "decision": d.id, "event": e.id}


# --- tasks ---------------------------------------------------------------------


def test_create_list_get_and_update_task(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (uid, h), _ = owners
    r = client.post("/tasks", json={"title": "  Buy a gift  "}, headers=h)
    assert r.status_code == 201, r.text
    task = r.json()
    assert task["title"] == "Buy a gift" and task["status"] == "open"

    assert client.get(f"/tasks/{task['id']}", headers=h).json()["id"] == task["id"]
    items = client.get("/tasks", headers=h).json()["items"]
    assert [t["id"] for t in items] == [task["id"]]

    r = client.patch(f"/tasks/{task['id']}", json={"status": "done"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert client.get("/tasks?status=open", headers=h).json()["items"] == []
    assert len(client.get("/tasks?status=done", headers=h).json()["items"]) == 1

    with Session(migrated_engine) as db:
        actions = db.scalars(
            select(AuditLogEntry.action)
            .where(AuditLogEntry.owner_id == uid)
            .order_by(AuditLogEntry.seq)
        ).all()
    assert actions[-2:] == ["task.create", "task.update"]


@pytest.mark.parametrize(
    "title", ["", "x" * 201, "line\nbreak", "tab\there", "bell\x07", "del\x7f"]
)
def test_task_title_validated(client: TestClient, owners: Any, title: str) -> None:
    (_, h), _ = owners
    assert client.post("/tasks", json={"title": title}, headers=h).status_code == 422


def test_task_status_validated(client: TestClient, owners: Any) -> None:
    (_, h), _ = owners
    tid = client.post("/tasks", json={"title": "t"}, headers=h).json()["id"]
    assert (
        client.patch(
            f"/tasks/{tid}", json={"status": "executed"}, headers=h
        ).status_code
        == 422
    )


def test_paging_is_stable_and_complete(client: TestClient, owners: Any) -> None:
    (_, h), _ = owners
    made = [
        client.post("/tasks", json={"title": f"t{i}"}, headers=h).json()["id"]
        for i in range(5)
    ]
    seen: list[str] = []
    cursor = None
    while True:
        url = "/tasks?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=h).json()
        seen += [t["id"] for t in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == list(reversed(made))


@pytest.mark.parametrize("cursor", ["garbage", "e30", "W10"])
def test_bad_cursor_is_400(client: TestClient, owners: Any, cursor: str) -> None:
    (_, h), _ = owners
    r = client.get(f"/tasks?cursor={cursor}", headers=h)
    assert r.status_code == 400 and r.json()["detail"] == "invalid_cursor"


@pytest.mark.parametrize("limit", [0, 101])
def test_limit_bounds(client: TestClient, owners: Any, limit: int) -> None:
    (_, h), _ = owners
    assert client.get(f"/tasks?limit={limit}", headers=h).status_code == 422


# --- owner isolation (rule 10) -------------------------------------------------


def test_owner_b_cannot_see_or_change_owner_a_data(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (a_id, a), (_, b) = owners
    tid = client.post("/tasks", json={"title": "private"}, headers=a).json()["id"]
    ids = _seed(migrated_engine, a_id)

    # Lists are empty for B.
    for path in ("/tasks", "/approvals", "/decisions"):
        assert client.get(path, headers=b).json()["items"] == [], path
    now = datetime.now(UTC)
    window = {
        "start": (now - timedelta(days=1)).isoformat(),
        "end": (now + timedelta(days=1)).isoformat(),
    }
    assert client.get("/calendar/events", params=window, headers=b).json() == []
    assert all(
        e["target"] != f"task:{tid}"
        for e in client.get("/activity", headers=b).json()["items"]
    )

    # Direct reads and writes are 404 for B (no existence oracle).
    for path in (
        f"/tasks/{tid}",
        f"/tasks/{tid}/messages",
        f"/approvals/{ids['approval']}",
        f"/decisions/{ids['decision']}",
    ):
        r = client.get(path, headers=b)
        assert r.status_code == 404 and r.json()["detail"] == "not_found", path
    assert (
        client.patch(f"/tasks/{tid}", json={"status": "done"}, headers=b).status_code
        == 404
    )

    # A sees its own data.
    assert len(client.get("/approvals", headers=a).json()["items"]) == 1
    assert client.get("/calendar/events", params=window, headers=a).json()[0][
        "id"
    ] == str(ids["event"])


# --- approvals, decisions, calendar, activity -----------------------------------


def test_approvals_are_read_only(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    """Rule 1: no approve/execute route exists until the executor (Phase 3)."""
    (a_id, a), _ = owners
    ids = _seed(migrated_engine, a_id)
    body = client.get(f"/approvals/{ids['approval']}", headers=a).json()
    assert body["status"] == "pending" and body["risk"] == "low"
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        r = client.request(method, f"/approvals/{ids['approval']}", headers=a, json={})
        assert r.status_code == 405, method
    routes = {getattr(r, "path", "") for r in client.app.routes}  # type: ignore[attr-defined]
    assert not [p for p in routes if p.startswith("/approvals") and p.count("/") > 2]


def test_decision_carries_provenance(
    client: TestClient, owners: Any, migrated_engine: Engine
) -> None:
    (a_id, a), _ = owners
    _seed(migrated_engine, a_id)
    item = client.get("/decisions", headers=a).json()["items"][0]
    assert item["source_ref"] == "msg:1"


@pytest.mark.parametrize(
    "params",
    [
        {"start": "2026-01-01T00:00:00", "end": "2026-01-02T00:00:00"},
        {"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
        {"start": "2026-01-01T00:00:00Z", "end": "2026-06-01T00:00:00Z"},
    ],
)
def test_calendar_range_validated(
    client: TestClient, owners: Any, params: dict[str, str]
) -> None:
    (_, a), _ = owners
    assert client.get("/calendar/events", params=params, headers=a).status_code == 400


def test_activity_is_newest_first_and_pages(client: TestClient, owners: Any) -> None:
    (_, a), _ = owners
    for i in range(3):
        client.post("/tasks", json={"title": f"t{i}"}, headers=a)
    page = client.get("/activity?limit=2", headers=a).json()
    seqs = [e["seq"] for e in page["items"]]
    assert seqs == sorted(seqs, reverse=True) and page["next_cursor"] == seqs[-1]
    rest = client.get(f"/activity?before_seq={page['next_cursor']}", headers=a).json()[
        "items"
    ]
    assert all(e["seq"] < seqs[-1] for e in rest)
    assert {"seq", "ts", "actor", "action", "target", "details"} <= set(
        page["items"][0]
    )
