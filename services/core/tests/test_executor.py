"""Signed approvals and the executor (Phase 3 slice 4, ADR 0022, #70).

Google is a fake below the real egress checks (read and write purposes).
Every refusal has the happy path as its positive control."""

from __future__ import annotations

import base64
import json
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_google import FakeGoogle, gmail_message
from fastapi import FastAPI
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import approvals
from jarvis_core.app import create_app
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    AuthSession,
    CalendarEvent,
    Decision,
    Device,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    Job,
    OutboundEvent,
    UserSettings,
)
from jarvis_core.google import disconnect as disconnect_mod
from jarvis_core.google.client import GMAIL_READONLY
from jarvis_core.google.connection import CALENDAR_APP, GMAIL_COMPOSE
from jarvis_core.google.sync import sync
from jarvis_core.settings import Settings
from jarvis_executor import execute
from jarvis_executor import limits as limits_mod
from jarvis_executor.google_write import WriteError
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

BILL_HTML = "<p>Your bill is due.</p>"


@pytest.fixture
def g_settings(app_settings: Settings) -> Settings:
    return app_settings.model_copy(
        update={
            "google_client_id": "cid.apps.googleusercontent.com",
            "google_client_secret": SecretStr("test-client-secret"),
            "google_redirect_uri": "http://localhost:8081/app/google-callback",
        }
    )


@pytest.fixture
def fake() -> FakeGoogle:
    return FakeGoogle()


@dataclass
class Owner:
    client: TestClient
    app: FastAPI
    auth: dict[str, str]
    owner: uuid.UUID
    passkey: SoftAuthenticator

    @property
    def factory(self) -> sessionmaker[Session]:
        factory: sessionmaker[Session] = self.app.state.session_factory
        return factory


@pytest.fixture
def owner(
    g_settings: Settings, clean_accounts: None, fake: FakeGoogle
) -> Iterator[Owner]:
    app = create_app(g_settings)
    app.state.google_client = fake.client()
    with TestClient(app) as client:
        passkey = SoftAuthenticator()
        headers = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}
        ceremony = client.post(
            "/auth/register/options",
            json={"display_name": "Owner", "device_name": "Laptop"},
            headers=headers,
        ).json()
        body = client.post(
            "/auth/register/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": passkey.register(ceremony["options"]),
            },
            headers=headers,
        ).json()
        auth = {"Authorization": f"Bearer {body['token']}"}
        uid = uuid.UUID(body["user_id"])
        with app.state.session_factory() as db, db.begin():
            row = db.scalar(select(UserSettings).where(UserSettings.owner_id == uid))
            if row is None:
                db.add(UserSettings(owner_id=uid, kill_switch=False))
            else:
                row.kill_switch = False
        yield Owner(client, app, auth, uid, passkey)
    app.state.engine.dispose()


def _connect(o: Owner, fake: FakeGoogle, *, drafts: bool, calendar: bool) -> None:
    r = o.client.post(
        "/google/connect", json={"drafts": drafts, "calendar": calendar}, headers=o.auth
    )
    assert r.status_code == 200, r.text
    query = parse_qs(urlsplit(r.json()["authorization_url"]).query)
    fake.scope = query["scope"][0]
    fake.codes.add("4/good-code-123")
    r = o.client.post(
        "/google/callback",
        json={"code": "4/good-code-123", "state": query["state"][0]},
        headers=o.auth,
    )
    assert r.status_code == 200, r.text


def _email_with_meeting(o: Owner, fake: FakeGoogle) -> tuple[uuid.UUID, uuid.UUID]:
    fake.add(
        gmail_message(
            "e1",
            html=BILL_HTML,
            sender="Power Co <bills@power.example>",
            message_id="<bill-123@mail.power.example>",
        )
    )
    sync(o.factory, o.app.state.settings, o.owner, fake.client())
    with o.factory() as db, db.begin():
        email = db.scalars(select(EmailMessage)).one()
        item = EmailItem(
            owner_id=o.owner,
            email_id=email.id,
            kind="meeting",
            on_date=date(2026, 12, 8),
            at_time="15:30",
        )
        db.add(item)
        db.flush()
        return email.id, item.id


def _approve(o: Owner, approval_id: uuid.UUID, **assert_kwargs: Any) -> Any:
    r = o.client.post(f"/approvals/{approval_id}/approve/options", headers=o.auth)
    assert r.status_code == 200, r.text
    body = r.json()
    credential = o.passkey.assert_(body["options"], **assert_kwargs)
    return o.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={"challenge_id": body["challenge_id"], "credential": credential},
        headers=o.auth,
    )


def _run(o: Owner, fake: FakeGoogle, approval_id: uuid.UUID) -> str:
    return execute(
        o.factory,
        o.app.state.settings,
        approval_id,
        writer=fake.writer(),
        reader=fake.client(),
    )


def _actions(o: Owner) -> list[str]:
    with o.factory() as db:
        return list(
            db.scalars(
                select(AuditLogEntry.action)
                .where(AuditLogEntry.owner_id == o.owner)
                .order_by(AuditLogEntry.seq)
            )
        )


def _draft_proposal(
    o: Owner, fake: FakeGoogle, body: str = "Thanks, I'll pay Friday."
) -> uuid.UUID:
    email_id, _ = _email_with_meeting(o, fake)
    r = o.client.post(
        f"/email/{email_id}/reply-draft", json={"body": body}, headers=o.auth
    )
    assert r.status_code == 200, r.text
    return uuid.UUID(r.json()["approval_id"])


# --- the happy paths (positive controls for everything below) ----------------------


def test_a_draft_reply_runs_once_after_a_passkey_approval(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    shown = owner.client.get(f"/approvals/{approval_id}", headers=owner.auth).json()
    assert shown["payload"]["to"] == "bills@power.example"  # the diff to approve
    assert shown["payload"]["subject"] == "Re: Your bill"
    assert shown["executable"] is True
    r = _approve(owner, approval_id)
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    with owner.factory() as db:
        assert db.scalar(select(Job.key).where(Job.kind == "execute")) == str(
            approval_id
        )
        assert db.scalar(select(Decision.approval_id)) == approval_id
    assert _run(owner, fake, approval_id) == "executed"
    assert _run(owner, fake, approval_id) == "already:executed"
    (draft,) = fake.drafts.values()
    assert draft["mime"]["To"] == "bills@power.example"
    assert draft["mime"]["Subject"] == "Re: Your bill"
    assert "pay Friday" in draft["mime"].get_payload()
    assert draft["thread"] == "fe1"
    assert not [p for _, p in fake.requests if p.endswith("/send")]
    actions = _actions(owner)
    for expected in (
        "approval.proposed",
        "approval.approved",
        "execute.started",
        "execute.done",
    ):
        assert expected in actions
    with owner.factory() as db:
        row = db.get(Approval, approval_id)
        assert (
            row is not None and row.exec_status == "executed" and row.exec_ref == "r1"
        )


def test_a_calendar_event_has_no_attendees_and_survives_a_retry(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event",
        json={"duration_minutes": 45},
        headers=owner.auth,
    )
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    assert _approve(owner, approval_id).status_code == 200
    assert _run(owner, fake, approval_id) == "executed"
    (event,) = fake.events.values()
    assert event["summary"] == "Meeting (power.example)"  # code-written, no email text
    assert "attendees" not in event
    assert event["guestsCanInviteOthers"] is False  # #560
    assert fake.event_params[-1]["sendUpdates"] == "none"
    assert len(fake.calendars) == 1
    # It shows on the Calendar tab (#365), from the approved payload.
    start = datetime.now(UTC) - timedelta(days=30)
    window = {
        "start": start.isoformat(),
        "end": (start + timedelta(days=90)).isoformat(),
    }
    listed = owner.client.get("/calendar/events", params=window, headers=owner.auth)
    assert listed.status_code == 200, listed.text
    (shown,) = listed.json()
    assert shown["title"] == "Meeting (power.example)"
    assert shown["status"] == "confirmed"
    # A run that stopped mid-call is never run again by itself (ADR D4).
    with owner.factory() as db, db.begin():
        db.execute(update(Approval).values(exec_status="executing"))
    assert _run(owner, fake, approval_id) == "failed:interrupted"
    assert len(fake.events) == 1 and len(fake.calendars) == 1
    listed = owner.client.get("/calendar/events", params=window, headers=owner.auth)
    assert len(listed.json()) == 1


# --- refusals (S4-1, S4-6, S4-7, S4-8) ------------------------------------------------


def _approved_draft(o: Owner, fake: FakeGoogle) -> uuid.UUID:
    _connect(o, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(o, fake)
    assert _approve(o, approval_id).status_code == 200
    return approval_id


def _refusal(o: Owner, approval_id: uuid.UUID) -> str | None:
    with o.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None
        return row.exec_error if row.exec_status == "refused" else None


@pytest.mark.parametrize(
    ("tamper", "code"),
    [
        ("payload", "payload_changed"),
        ("signature", "bad_signature"),
        ("no_signature", "no_signature"),
        ("revoked_device", "device_revoked"),
        ("expired", "expired"),
        ("kill_switch", "kill_switch"),
        ("stop_all", "outbound_stopped"),
        ("scope", "scope_missing"),
    ],
)
def test_the_executor_refuses(
    owner: Owner, fake: FakeGoogle, tamper: str, code: str
) -> None:
    approval_id = _approved_draft(owner, fake)
    with owner.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None and row.assertion is not None
        if tamper == "payload":
            data = json.loads(row.payload or "{}")
            data["to"] = "attacker@evil.example"
            row.payload = approvals.canonical_payload(data)
            row.payload_hash = approvals.payload_hash(row.payload)
        elif tamper == "signature":
            sig = row.assertion["signature"]
            flipped = "A" if sig[0] != "A" else "B"
            row.assertion = {**row.assertion, "signature": flipped + sig[1:]}
        elif tamper == "no_signature":
            row.assertion = None
        elif tamper == "revoked_device":
            device = db.get(Device, row.device_id)
            assert device is not None
            device.revoked_at = datetime.now(UTC)
        elif tamper == "expired":
            row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        elif tamper in ("kill_switch", "stop_all"):
            settings = db.scalar(
                select(UserSettings).where(UserSettings.owner_id == owner.owner)
            )
            assert settings is not None
            if tamper == "kill_switch":
                settings.kill_switch = True
            else:
                settings.outbound_stopped = True
        elif tamper == "scope":
            conn = db.scalars(select(GoogleConnection)).one()
            conn.scope = GMAIL_READONLY
    assert _run(owner, fake, approval_id) == f"refused:{code}"
    assert _refusal(owner, approval_id) == code
    assert fake.drafts == {}  # nothing created
    assert "execute.refused" in _actions(owner)
    assert _run(owner, fake, approval_id) == "already:refused"  # never retried


def _set_stop_all(o: Owner, on: bool) -> None:
    with o.factory() as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == o.owner)
            .values(outbound_stopped=on)
        )


def test_a_stop_all_refusal_can_be_proposed_again_with_a_new_approval(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#370: the refusal stays (fail closed, no retry); "Propose again" makes a
    fresh proposal that needs its own passkey approval."""
    old = _approved_draft(owner, fake)
    _set_stop_all(owner, True)
    assert _run(owner, fake, old) == "refused:outbound_stopped"
    _set_stop_all(owner, False)
    assert _run(owner, fake, old) == "already:refused"  # never retried

    r = owner.client.post(f"/approvals/{old}/propose-again", headers=owner.auth)
    assert r.status_code == 200, r.text
    fresh = r.json()
    new = uuid.UUID(fresh["id"])
    assert new != old
    assert fresh["status"] == "pending" and fresh["exec_status"] == "none"
    shown = owner.client.get(f"/approvals/{old}", headers=owner.auth).json()
    assert fresh["payload"] == shown["payload"]
    assert fresh["summary"] == shown["summary"]
    assert shown["exec_error"] == "outbound_stopped"  # the old one stays refused
    # Asking twice returns the proposal still waiting, not another one.
    again = owner.client.post(f"/approvals/{old}/propose-again", headers=owner.auth)
    assert again.status_code == 200 and again.json()["id"] == fresh["id"]
    with owner.factory() as db:
        before, after = db.get(Approval, old), db.get(Approval, new)
        assert before is not None and after is not None
        assert after.nonce != before.nonce
        assert after.assertion is None and after.device_id is None
    assert "approval.proposed_again" in _actions(owner)

    # The old signature can't run it: unapproved, the executor refuses.
    assert _run(owner, fake, new) == "refused:not_approved"
    assert fake.drafts == {}
    new2 = uuid.UUID(
        owner.client.post(f"/approvals/{old}/propose-again", headers=owner.auth).json()[
            "id"
        ]
    )
    assert new2 != new  # the refused one is not reused
    assert _approve(owner, new2).status_code == 200
    assert _run(owner, fake, new2) == "executed"
    assert len(fake.drafts) == 1
    # Once a proposal made from it is approved, the old card can't make a
    # second copy (that would send twice).
    late = owner.client.post(f"/approvals/{old}/propose-again", headers=owner.auth)
    assert late.status_code == 409 and late.json()["detail"] == "not_reproposable"


def _propose_again(o: Owner, approval_id: uuid.UUID) -> Any:
    return o.client.post(f"/approvals/{approval_id}/propose-again", headers=o.auth)


def test_a_rejected_or_expired_proposal_can_be_proposed_again(
    owner: Owner, fake: FakeGoogle
) -> None:
    """A child the owner rejected, or that expired, doesn't block another
    one: the owner asks, and the new one still needs a fresh passkey."""
    old = _approved_draft(owner, fake)
    _set_stop_all(owner, True)
    assert _run(owner, fake, old) == "refused:outbound_stopped"
    _set_stop_all(owner, False)
    first = uuid.UUID(_propose_again(owner, old).json()["id"])
    r = owner.client.post(f"/approvals/{first}/reject", headers=owner.auth)
    assert r.status_code == 200
    second = uuid.UUID(_propose_again(owner, old).json()["id"])
    assert second not in (first, old)
    with owner.factory() as db, db.begin():
        row = db.get(Approval, second)
        assert row is not None
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    third = uuid.UUID(_propose_again(owner, old).json()["id"])
    assert third not in (first, second, old)
    with owner.factory() as db:
        pending = db.scalars(
            select(Approval.id).where(
                Approval.status == "pending",
                Approval.expires_at > datetime.now(UTC),
            )
        ).all()
        assert pending == [third]
        row = db.get(Approval, third)
        assert row is not None and row.assertion is None


def test_two_propose_again_calls_at_once_make_one_proposal(
    owner: Owner, fake: FakeGoogle
) -> None:
    """The lock on the refused row serialises them: one pending child."""
    from jarvis_core.auth.service import Principal

    old = _approved_draft(owner, fake)
    _set_stop_all(owner, True)
    assert _run(owner, fake, old) == "refused:outbound_stopped"
    principal = Principal(
        user_id=owner.owner,
        device_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        authenticated_at=datetime.now(UTC),
    )
    barrier = threading.Barrier(2)
    results: list[uuid.UUID] = []
    errors: list[BaseException] = []

    def attempt() -> None:
        try:
            with owner.factory() as db, db.begin():
                barrier.wait()
                results.append(approvals.propose_again(db, principal, old).id)
        except BaseException as exc:  # surfaced below, not lost in the thread
            errors.append(exc)

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(results) == 2 and results[0] == results[1]
    with owner.factory() as db:
        children = db.scalars(select(Approval.id).where(Approval.id != old)).all()
        assert children == [results[0]]


def test_propose_again_returns_its_own_proposal_not_a_lookalike(
    owner: Owner, fake: FakeGoogle
) -> None:
    """A pending proposal with the same payload that wasn't made from this
    refusal is not returned; the kill switch refusal can be proposed again."""
    old = _approved_draft(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == owner.owner)
            .values(kill_switch=True)
        )
    assert _run(owner, fake, old) == "refused:kill_switch"
    with owner.factory() as db, db.begin():
        row = db.get(Approval, old)
        assert row is not None
        lookalike = approvals.propose(
            db,
            owner_id=owner.owner,
            actor="agent:jarvis",
            action=row.action,
            payload=json.loads(row.payload or "{}"),
            summary="Another task's draft",
            target=row.target,
            source_ref=None,
        ).id
    r = owner.client.post(f"/approvals/{old}/propose-again", headers=owner.auth)
    assert r.status_code == 200, r.text
    assert r.json()["id"] != str(lookalike) and r.json()["id"] != str(old)
    assert r.json()["mode"] == "once"


@pytest.mark.parametrize(
    "state",
    [
        "pending",
        "executed",
        "payload_changed",
        "bad_signature",
        "failed",
        "rejected",
        "expired",
        "standing",
        "other_owner",
    ],
)
def test_propose_again_is_only_for_a_stop_switch_refusal(
    owner: Owner, fake: FakeGoogle, state: str
) -> None:
    """Every other state is refused; the control is the test above."""
    from jarvis_core.db.models import User

    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    if state != "pending":
        assert _approve(owner, approval_id).status_code == 200
    if state == "executed":
        assert _run(owner, fake, approval_id) == "executed"
    elif state == "other_owner":
        other = uuid.uuid4()
        with owner.factory() as db, db.begin():
            db.add(User(id=other, owner_id=other, display_name="Other"))
            db.flush()
            theirs = approvals.propose(
                db,
                owner_id=other,
                actor="user:other",
                action="calendar.event.create",
                payload={
                    "title": "Theirs",
                    "start": "2026-12-08T15:00:00+00:00",
                    "end": "2026-12-08T16:00:00+00:00",
                    "time_zone": "UTC",
                },
                summary="Theirs",
                target="Assistant calendar",
                source_ref=None,
            )
            theirs.status = "approved"
            theirs.exec_status, theirs.exec_error = "refused", "outbound_stopped"
            approval_id = theirs.id
    elif state != "pending":
        # Each a stop-switch refusal but for the one thing the state names.
        with owner.factory() as db, db.begin():
            row = db.get(Approval, approval_id)
            assert row is not None
            row.exec_status = "refused"
            row.exec_error = "outbound_stopped"
            if state in ("payload_changed", "bad_signature"):
                row.exec_error = state
            elif state == "failed":
                row.exec_status, row.exec_error = "failed", "interrupted"
            elif state in ("rejected", "expired"):
                row.status = state
            else:
                row.mode = "standing"
    with owner.factory() as db:
        before = set(db.scalars(select(Approval.id)))
    r = owner.client.post(f"/approvals/{approval_id}/propose-again", headers=owner.auth)
    assert r.status_code == (404 if state == "other_owner" else 409), r.text
    with owner.factory() as db:
        assert set(db.scalars(select(Approval.id))) == before  # none made


def test_a_dlp_finding_is_refused_by_the_executor(
    owner: Owner, fake: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proposal step redacts; if a finding gets past it anyway, the
    executor refuses rather than sending (switch-it-off on the first layer)."""
    _connect(owner, fake, drafts=True, calendar=False)
    monkeypatch.setattr(approvals, "_redact_strings", lambda data, **_: (data, []))
    approval_id = _draft_proposal(owner, fake, body="Card 4111 1111 1111 1111 please")
    assert _approve(owner, approval_id).status_code == 200
    assert _run(owner, fake, approval_id) == "refused:dlp_finding"


@pytest.mark.parametrize(
    "body",
    [
        "Sign in: https://app.example.com/magic/a8Fk" + "29dLq0ZpX7vB3nM2",
        "Reset your password [here](https://x.example/reset/a8Fk" + "29dLq0ZpX7vB3nM2)",
    ],
)
def test_an_approved_draft_with_a_redacted_link_is_sent(
    owner: Owner, fake: FakeGoogle, body: str
) -> None:
    """#458: the executor's recheck of the redacted draft finds nothing new
    (it used to read the rest of the link as a password and refuse)."""
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake, body=body)
    assert _approve(owner, approval_id).status_code == 200
    assert _run(owner, fake, approval_id) == "executed"


def test_strings_at_any_depth_are_redacted_then_rechecked() -> None:
    """#471: the proposal pass redacts every string, in lists and nested
    dicts too, so the executor rechecks every string as that pass's output.
    Exempt id keys skip the filter only at the top level, with a string."""
    from jarvis_executor.run import _dlp_findings

    card = "card 4111 1111 1111 1111"
    typed = "password: https://x.example/sunshine/[REDACTED]"
    link = "Sign in: https://app.example.com/magic/a8Fk" + "29dLq0ZpX7vB3nM2"
    payload = {
        "lines": [card, typed, link],
        "nested": {"deeper": [{"text": card}], "to": card},
        "peer_id": [card],  # an exempt key holding a list is still filtered
        "to": "a7697e6a-eca2-4320-8422-10621b5405fc",
    }
    out, kinds = approvals._redact_strings(payload)
    assert kinds.count("CARD") == 4, kinds
    assert out["lines"][0] == "card [REDACTED:CARD]"
    assert out["lines"][1] == "password: [REDACTED:PASSWORD]"  # hides nothing
    assert out["lines"][2] == (
        "Sign in: https://app.example.com/magic/[REDACTED:URL_TOKEN]"
    )
    assert out["nested"]["deeper"][0]["text"] == "card [REDACTED:CARD]"
    assert out["nested"]["to"] == "card [REDACTED:CARD]"  # exempt at the top only
    assert out["peer_id"] == ["card [REDACTED:CARD]"]
    assert out["to"] == payload["to"]
    assert _dlp_findings(out) == []  # the recheck passes the pass's output


@pytest.mark.parametrize(
    "payload",
    [
        {"lines": ["card 4111 1111 1111 1111"]},
        {"nested": {"deeper": [{"text": "card 4111 1111 1111 1111"}]}},
        {"peer_id": ["card 4111 1111 1111 1111"]},
        {"nested": {"to": "card 4111 1111 1111 1111"}},
        {"body": "card 4111 1111 1111 1111"},
    ],
)
def test_the_executor_refuses_what_skipped_the_proposal_pass(
    payload: dict[str, object],
) -> None:
    """Switch-off for the test above: with the proposal pass bypassed, the
    executor's check finds the card at any depth (the run then refuses)."""
    from jarvis_executor.run import _dlp_findings

    assert _dlp_findings(payload) == ["CARD"]


def test_propose_redacts_a_real_list_payload_and_keeps_it_valid(
    owner: Owner,
) -> None:
    """#483 review: propose() on an action with a list field (GitHub issue
    labels). The body is redacted, the fixed labels survive the recursive
    pass and the re-validation, and the executor's recheck finds nothing."""
    from jarvis_executor.run import _dlp_findings

    payload = {
        "repo": "owner/name",
        "item_id": str(uuid.uuid4()),
        "title": "Fix the export",
        "body": "Repro used card 4111 1111 1111 1111 by mistake.",
        "labels": ["fix", "from-assistant"],
    }
    with owner.factory() as db, db.begin():
        row = approvals.propose(
            db,
            owner_id=owner.owner,
            actor="engineering",
            action="github.issue.create",
            payload=payload,
            summary="File an issue",
            target="github:owner/name",
            source_ref=None,
        )
        assert row.payload is not None
        stored = json.loads(row.payload)
    assert stored["body"] == "Repro used card [REDACTED:CARD] by mistake."
    assert stored["labels"] == ["fix", "from-assistant"]
    assert stored["repo"] == "owner/name"
    assert _dlp_findings(stored) == []


def test_propose_again_keeps_the_redacted_payload_unchanged(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#483 review: proposing again rechecks the stored payload, which is
    already redacted, instead of a first pass that would mangle it
    ("https:/[REDACTED:PASSWORD]")."""
    from jarvis_guardian.dlp import redact

    _connect(owner, fake, drafts=True, calendar=False)
    link = "Sign in: https://app.example.com/magic/a8Fk" + "29dLq0ZpX7vB3nM2"
    old = _draft_proposal(owner, fake, body=link)
    assert _approve(owner, old).status_code == 200
    _set_stop_all(owner, True)
    assert _run(owner, fake, old) == "refused:outbound_stopped"
    _set_stop_all(owner, False)
    before = owner.client.get(f"/approvals/{old}", headers=owner.auth).json()
    body = before["payload"]["body"]
    assert "magic/[REDACTED:URL_TOKEN]" in body
    assert redact(body).text != body  # control: a first pass would mangle it
    r = owner.client.post(f"/approvals/{old}/propose-again", headers=owner.auth)
    assert r.status_code == 200, r.text
    assert r.json()["payload"] == before["payload"]
    new = uuid.UUID(r.json()["id"])
    assert _approve(owner, new).status_code == 200
    assert _run(owner, fake, new) == "executed"


def test_the_proposal_step_redacts_before_the_owner_signs(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake, body="Card 4111 1111 1111 1111 please")
    shown = owner.client.get(f"/approvals/{approval_id}", headers=owner.auth).json()
    assert "4111" not in shown["payload"]["body"]
    assert "[REDACTED:CARD]" in shown["payload"]["body"]
    assert _approve(owner, approval_id).status_code == 200
    assert _run(owner, fake, approval_id) == "executed"


def test_rate_limits_refuse_and_are_recorded(owner: Owner, fake: FakeGoogle) -> None:
    approval_id = _approved_draft(owner, fake)
    digest = limits_mod.recipient_digest(owner.owner, "bills@power.example")
    with owner.factory() as db, db.begin():
        for _ in range(limits_mod.DEFAULT_LIMITS.recipient_hour):
            db.add(
                OutboundEvent(
                    owner_id=owner.owner,
                    kind="email.draft.create",
                    recipient_digest=digest,
                )
            )
    assert _run(owner, fake, approval_id) == "refused:rate_recipient_hour"


def test_limits_are_serialised_per_owner(owner: Owner) -> None:
    """Two executions racing for the last slot: exactly one gets it."""
    tight = limits_mod.Limits(total_hour=1)
    barrier = threading.Barrier(2)
    results: list[str | None] = []

    errors: list[BaseException] = []

    def attempt() -> None:
        try:
            _attempt()
        except BaseException as exc:  # surfaced below, not lost in the thread
            errors.append(exc)

    def _attempt() -> None:
        with owner.factory() as db, db.begin():
            barrier.wait()
            limits_mod.lock_owner(db, owner.owner)
            results.append(
                limits_mod.check_and_record(
                    db,
                    owner_id=owner.owner,
                    kind="calendar.event.create",
                    recipients=[],
                    approval_id=None,
                    now=datetime.now(UTC),
                    limits=tight,
                )
            )

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(results, key=str) == [None, "rate_total_hour"]


# --- approvals API (S4-1, S4-9) -----------------------------------------------


def test_reject_needs_no_passkey_and_logs_a_decision(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    r = owner.client.post(f"/approvals/{approval_id}/reject", headers=owner.auth)
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert _approve_status(owner, approval_id) == 409  # not pending any more
    with owner.factory() as db:
        decision = db.scalars(select(Decision)).one()
        assert decision.reasoning == "Rejected by the owner."
    assert "approval.rejected" in _actions(owner)


def _approve_status(o: Owner, approval_id: uuid.UUID) -> int:
    return o.client.post(
        f"/approvals/{approval_id}/approve/options", headers=o.auth
    ).status_code


def test_an_assertion_over_another_challenge_is_refused(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/options", headers=owner.auth
    )
    body = r.json()
    other = dict(body["options"])
    other["challenge"] = base64.urlsafe_b64encode(b"x" * 32).decode().rstrip("=")
    credential = owner.passkey.assert_(other)
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={"challenge_id": body["challenge_id"], "credential": credential},
        headers=owner.auth,
    )
    assert r.status_code == 400
    shown = owner.client.get(f"/approvals/{approval_id}", headers=owner.auth).json()
    assert shown["status"] == "pending"


def test_another_owners_approval_is_404(owner: Owner, fake: FakeGoogle) -> None:
    from jarvis_core.db.models import User

    other = uuid.uuid4()
    with owner.factory() as db, db.begin():
        db.add(User(id=other, owner_id=other, display_name="Other"))
        db.flush()
        approval_id = approvals.propose(
            db,
            owner_id=other,
            actor="user:other",
            action="calendar.event.create",
            payload={
                "title": "Theirs",
                "start": "2026-12-08T15:00:00+00:00",
                "end": "2026-12-08T16:00:00+00:00",
                "time_zone": "UTC",
            },
            summary="Theirs",
            target="Assistant calendar",
            source_ref=None,
        ).id
    assert _approve_status(owner, approval_id) == 404
    r = owner.client.post(f"/approvals/{approval_id}/reject", headers=owner.auth)
    assert r.status_code == 404


def test_proposals_need_the_feature_switched_on(owner: Owner, fake: FakeGoogle) -> None:
    _connect(owner, fake, drafts=False, calendar=False)
    email_id, item_id = _email_with_meeting(owner, fake)
    r = owner.client.post(
        f"/email/{email_id}/reply-draft", json={"body": "hi"}, headers=owner.auth
    )
    assert r.status_code == 409 and r.json()["detail"] == "drafts_not_enabled"
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    assert r.status_code == 409 and r.json()["detail"] == "calendar_not_enabled"


def test_connect_asks_for_exactly_the_enabled_scopes_and_narrowing_revokes(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=True)
    status = owner.client.get("/google", headers=owner.auth).json()
    assert status["drafts_enabled"] and status["calendar_enabled"]
    with owner.factory() as db:
        conn = db.scalars(select(GoogleConnection)).one()
        assert set(conn.scope.split()) == {GMAIL_READONLY, GMAIL_COMPOSE, CALENDAR_APP}
    r = owner.client.post(
        "/google/connect", json={"drafts": False, "calendar": False}, headers=owner.auth
    )
    query = parse_qs(urlsplit(r.json()["authorization_url"]).query)
    assert query["scope"] == [GMAIL_READONLY]
    assert fake.revoked == ["1//refresh-token-abc"]  # the wider grant is gone first
    with owner.factory() as db:
        assert db.scalars(select(GoogleConnection)).one().status == "needs_reconnect"


def test_a_grant_wider_than_requested_is_refused(
    owner: Owner, fake: FakeGoogle
) -> None:
    r = owner.client.post("/google/connect", json={"drafts": True}, headers=owner.auth)
    query = parse_qs(urlsplit(r.json()["authorization_url"]).query)
    fake.scope = f"{query['scope'][0]} {CALENDAR_APP}"
    r = owner.client.post(
        "/google/callback",
        json={"code": "4/good-code-123", "state": query["state"][0]},
        headers=owner.auth,
    )
    assert r.status_code == 400 and r.json()["detail"] == "scope_refused"


def test_stop_all_is_easy_on_and_needs_a_passkey_off(owner: Owner) -> None:
    r = owner.client.put(
        "/settings/outbound", json={"stopped": True}, headers=owner.auth
    )
    assert r.json() == {"stopped": True}
    with owner.factory() as db, db.begin():
        db.execute(
            update(AuthSession).values(
                authenticated_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
    r = owner.client.put(
        "/settings/outbound", json={"stopped": False}, headers=owner.auth
    )
    assert r.status_code == 403 and r.json()["detail"] == "step_up_required"
    assert "settings.outbound.stop" in _actions(owner)


def test_the_writer_cannot_send_mail(fake: FakeGoogle) -> None:
    """Even with a valid token, a send path is refused by the egress write
    purpose before it leaves (ADR 0022 D6)."""
    blocks: list[egress.Block] = []
    egress.set_block_handler(blocks.append)
    try:
        writer = fake.writer()
        for path in ("drafts/send", "messages/send"):
            with pytest.raises(WriteError, match="unreachable"):
                writer._call(
                    "POST",
                    f"https://gmail.googleapis.com/gmail/v1/users/me/{path}",
                    "ya29.x",
                    json={},
                )
    finally:
        egress.set_block_handler(None)
    assert [b.reason for b in blocks] == ["path_not_allowed", "path_not_allowed"]
    assert not [p for _, p in fake.requests if p.endswith("/send")]


def test_the_job_runner_lets_the_executor_record_a_kill_switch_refusal(
    owner: Owner, fake: FakeGoogle
) -> None:
    """The runner doesn't skip ``execute`` jobs on the kill switch; the
    executor refuses and records it on the approval."""
    import anyio
    import anyio.to_thread

    from jarvis_core import execute_job, jobs

    approval_id = _approved_draft(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(update(UserSettings).values(kill_switch=True))
    handlers = execute_job.handlers(owner.app.state.settings)
    anyio.run(anyio.to_thread.run_sync, lambda: jobs.run_due(owner.factory, handlers))
    assert _refusal(owner, approval_id) == "kill_switch"


def test_no_transaction_is_open_while_the_executor_calls_google(
    owner: Owner, fake: FakeGoogle
) -> None:
    """S4-11 (probe with a positive control, as in slice 3)."""
    from sqlalchemy import text as sql

    approval_id = _approved_draft(owner, fake)
    engine = owner.app.state.engine
    seen: list[int] = []

    def probe(request: Any) -> None:
        with engine.connect() as conn:
            seen.append(
                conn.scalar(
                    sql(
                        "SELECT count(*) FROM pg_stat_activity WHERE "
                        "datname = current_database() AND pid <> pg_backend_pid() "
                        "AND state LIKE 'idle in transaction%'"
                    )
                )
                or 0
            )

    with owner.factory() as db, db.begin():  # positive control
        db.execute(sql("SELECT 1"))
        probe(None)
    assert seen.pop() >= 1
    fake.on_request = probe
    assert _run(owner, fake, approval_id) == "executed"
    assert len(seen) >= 2 and set(seen) == {0}


# --- review round 1 ----------------------------------------------------------------


def test_a_failed_assertion_is_audited_and_its_challenge_is_spent(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/options", headers=owner.auth
    )
    body = r.json()
    bad = owner.passkey.assert_(body["options"], tamper_signature=True)
    verify = f"/approvals/{approval_id}/approve/verify"
    r = owner.client.post(
        verify,
        json={"challenge_id": body["challenge_id"], "credential": bad},
        headers=owner.auth,
    )
    assert r.status_code == 400 and r.json()["detail"] == "assertion_rejected"
    assert "approval.assertion_failed" in _actions(owner)  # kept, not rolled back
    good = owner.passkey.assert_(body["options"])
    r = owner.client.post(
        verify,
        json={"challenge_id": body["challenge_id"], "credential": good},
        headers=owner.auth,
    )
    assert r.status_code == 400 and r.json()["detail"] == "invalid_challenge"
    assert _approve(owner, approval_id).status_code == 200  # a fresh one works


def test_an_assertion_from_another_approval_cannot_be_replayed(
    owner: Owner, fake: FakeGoogle
) -> None:
    """Copying approval A's stored signature onto approval B fails: the
    challenge covers B's id, payload and nonce."""
    first = _approved_draft(owner, fake)
    email_id = _email_id(owner)
    r = owner.client.post(
        f"/email/{email_id}/reply-draft", json={"body": "Another"}, headers=owner.auth
    )
    second = uuid.UUID(r.json()["approval_id"])
    with owner.factory() as db, db.begin():
        a = db.get(Approval, first)
        b = db.get(Approval, second)
        assert a is not None and b is not None
        b.assertion, b.device_id, b.status = a.assertion, a.device_id, "approved"
    assert _run(owner, fake, second) == "refused:payload_changed"
    assert fake.drafts == {}


def _email_id(o: Owner) -> uuid.UUID:
    with o.factory() as db:
        return db.scalars(select(EmailMessage.id)).one()


def test_narrowing_stops_if_google_cannot_revoke(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    fake.revoke_ok = False
    r = owner.client.post("/google/connect", json={"drafts": False}, headers=owner.auth)
    assert r.status_code == 502 and r.json()["detail"] == "revoke_failed"
    with owner.factory() as db:
        assert db.scalars(select(GoogleConnection)).one().status == "active"


def test_the_options_return_what_the_signature_covers(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/options", headers=owner.auth
    )
    assert r.json()["payload"]["to"] == "bills@power.example"


# --- review round 2 ----------------------------------------------------------------


def test_drafts_thread_and_carry_the_marker(owner: Owner, fake: FakeGoogle) -> None:
    approval_id = _approved_draft(owner, fake)
    assert _run(owner, fake, approval_id) == "executed"
    (draft,) = fake.drafts.values()
    mime = draft["mime"]
    assert mime["In-Reply-To"] == "<bill-123@mail.power.example>"
    assert mime["References"] == "<bill-123@mail.power.example>"
    assert mime["X-Jarvis-Approval"] == approval_id.hex
    assert mime["Subject"].startswith("Re: ")


def test_an_assertion_for_an_earlier_challenge_cannot_be_redeemed(
    owner: Owner, fake: FakeGoogle
) -> None:
    """Each approve/options call rotates the nonce: the first prompt's
    assertion is refused once a second prompt was issued."""
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    url = f"/approvals/{approval_id}/approve/options"
    first = owner.client.post(url, headers=owner.auth).json()
    owner.client.post(url, headers=owner.auth)  # a second prompt
    credential = owner.passkey.assert_(first["options"])
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={"challenge_id": first["challenge_id"], "credential": credential},
        headers=owner.auth,
    )
    assert r.status_code == 400 and r.json()["detail"] == "payload_changed"
    assert "approval.refused" in _actions(owner)  # every refusal is audited
    assert _approve(owner, approval_id).status_code == 200  # control


def test_an_unknown_challenge_is_a_refusal_and_audited(
    owner: Owner, fake: FakeGoogle
) -> None:
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={"challenge_id": str(uuid.uuid4()), "credential": {}},
        headers=owner.auth,
    )
    assert r.status_code == 400 and r.json()["detail"] == "invalid_challenge"
    with owner.factory() as db:
        entry = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner.owner,
                AuditLogEntry.action == "approval.refused",
            )
        ).one()
        assert entry.details == {"reason": "invalid_challenge"}


def test_a_refused_approve_options_is_audited(owner: Owner, fake: FakeGoogle) -> None:
    """#242: options refusals are audited like verify refusals."""
    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    assert owner.client.post(
        f"/approvals/{approval_id}/reject", headers=owner.auth
    ).is_success
    r = owner.client.post(
        f"/approvals/{approval_id}/approve/options", headers=owner.auth
    )
    assert r.status_code == 409 and r.json()["detail"] == "not_pending"
    with owner.factory() as db:
        entry = db.scalars(
            select(AuditLogEntry).where(
                AuditLogEntry.owner_id == owner.owner,
                AuditLogEntry.action == "approval.refused",
            )
        ).one()
        assert entry.details == {"reason": "not_pending", "step": "options"}


def test_the_signed_expiry_is_utc_whatever_the_session_zone(
    owner: Owner, fake: FakeGoogle
) -> None:
    from sqlalchemy import text as sql

    _connect(owner, fake, drafts=True, calendar=False)
    approval_id = _draft_proposal(owner, fake)
    with owner.factory() as db:
        utc = approvals.canonical_proposal(db.get(Approval, approval_id))  # type: ignore[arg-type]
    with owner.factory() as db, db.begin():
        db.execute(sql("SET LOCAL TIME ZONE 'Asia/Kolkata'"))
        row = db.get(Approval, approval_id)
        assert row is not None and row.expires_at is not None
        assert row.expires_at.utcoffset() != timedelta(0)  # control: not UTC here
        assert approvals.canonical_proposal(row) == utc


def test_a_stuck_execution_is_swept_to_failed(owner: Owner, fake: FakeGoogle) -> None:
    from jarvis_core import execute_job

    stuck = _approved_draft(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(
            update(Approval)
            .where(Approval.id == stuck)
            .values(
                exec_status="executing",
                exec_started_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )
    assert execute_job.sweep(owner.factory) == 1
    assert execute_job.sweep(owner.factory) == 0
    with owner.factory() as db:
        row = db.get(Approval, stuck)
        assert row is not None
        assert (row.exec_status, row.exec_error) == ("failed", "interrupted")
    assert _run(owner, fake, stuck) == "already:failed"  # never re-run


def test_a_recent_execution_is_not_swept(owner: Owner, fake: FakeGoogle) -> None:
    from jarvis_core import execute_job

    approval_id = _approved_draft(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(
            update(Approval).values(
                exec_status="executing", exec_started_at=datetime.now(UTC)
            )
        )
    assert execute_job.sweep(owner.factory) == 0
    assert approval_id


def test_a_late_success_never_overwrites_a_failure(
    owner: Owner, fake: FakeGoogle
) -> None:
    """The sweep marks the row failed while Google is still answering: the
    result is audited with Google's id, the status stays failed."""
    approval_id = _approved_draft(owner, fake)

    def swept_meanwhile(request: Any) -> None:
        if request.method == "POST" and request.url.path.endswith("/drafts"):
            fake.on_request = None
            with owner.factory() as db, db.begin():
                row = db.get(Approval, approval_id)
                assert row is not None
                row.exec_status, row.exec_error = "failed", "interrupted"

    fake.on_request = swept_meanwhile
    assert _run(owner, fake, approval_id) == "late:failed"
    with owner.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None and row.exec_status == "failed"
    assert "execute.done_late" in _actions(owner)


def _calendar_approval(o: Owner, fake: FakeGoogle) -> uuid.UUID:
    _connect(o, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(o, fake)
    r = o.client.post(f"/email/items/{item_id}/propose-event", json={}, headers=o.auth)
    approval_id = uuid.UUID(r.json()["approval_id"])
    assert _approve(o, approval_id).status_code == 200
    return approval_id


def _events(o: Owner) -> list[CalendarEvent]:
    with o.factory() as db:
        return list(
            db.scalars(select(CalendarEvent).where(CalendarEvent.owner_id == o.owner))
        )


def test_a_late_calendar_success_records_one_event(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#402 review: the sweep marks the approval failed while Google creates
    the event. Google has it, so it shows on the Calendar tab (once), and
    the approval still reads failed."""
    approval_id = _calendar_approval(owner, fake)

    def swept_meanwhile(request: Any) -> None:
        if request.method == "POST" and request.url.path.endswith("/events"):
            fake.on_request = None
            with owner.factory() as db, db.begin():
                row = db.get(Approval, approval_id)
                assert row is not None
                row.exec_status, row.exec_error = "failed", "interrupted"

    fake.on_request = swept_meanwhile
    assert _run(owner, fake, approval_id) == "late:failed"
    events = _events(owner)
    assert [(e.status, e.source_ref) for e in events] == [
        ("confirmed", f"approval:{approval_id}")
    ]
    with owner.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None
        assert (row.exec_status, row.exec_error) == ("failed", "interrupted")
    assert "execute.done_late" in _actions(owner)


def test_an_approval_never_gets_two_calendar_rows(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#402 review: the row is written only if the approval has none yet."""
    approval_id = _calendar_approval(owner, fake)
    start = datetime.now(UTC)
    with owner.factory() as db, db.begin():
        db.add(
            CalendarEvent(
                owner_id=owner.owner,
                title="Meeting (power.example)",
                starts_at=start,
                ends_at=start + timedelta(minutes=30),
                status="confirmed",
                source_ref=f"approval:{approval_id}",
            )
        )
    assert _run(owner, fake, approval_id) == "executed"
    assert len(_events(owner)) == 1


def test_a_cancelled_event_is_not_adopted(owner: Owner, fake: FakeGoogle) -> None:
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    approval_id = uuid.UUID(r.json()["approval_id"])
    assert _approve(owner, approval_id).status_code == 200
    fake.events[approval_id.hex] = {"id": approval_id.hex, "status": "cancelled"}
    assert _run(owner, fake, approval_id) == "failed:event_cancelled"


def test_events_go_only_to_the_stored_calendar(owner: Owner, fake: FakeGoogle) -> None:
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    with owner.factory() as db, db.begin():
        conn = db.scalars(select(GoogleConnection)).one()
        conn.calendar_id = "mine@group.calendar.google.com"
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    approval_id = uuid.UUID(r.json()["approval_id"])
    assert _approve(owner, approval_id).status_code == 200
    assert _run(owner, fake, approval_id) == "executed"
    inserts = [p for m, p in fake.requests if m == "POST" and p.endswith("/events")]
    assert inserts == [
        "www.googleapis.com/calendar/v3/calendars/mine@group.calendar.google.com/events"
    ]
    assert fake.calendars == []  # no new calendar made


def test_a_malformed_nonce_is_a_refusal(owner: Owner, fake: FakeGoogle) -> None:
    approval_id = _approved_draft(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(update(Approval).values(nonce="not-hex"))
    assert _run(owner, fake, approval_id) == "refused:bad_nonce"


def test_a_bad_stored_meeting_time_is_422(owner: Owner, fake: FakeGoogle) -> None:
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(update(EmailItem).values(at_time="99:99"))
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    assert r.status_code == 422 and r.json()["detail"] == "bad_time"


def test_an_unknown_stored_zone_is_refused_not_utc(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#242: no quiet fallback to UTC on a calendar proposal."""
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    with owner.factory() as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == owner.owner)
            .values(time_zone="Mars/Olympus_Mons")
        )
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    assert r.status_code == 409 and r.json()["detail"] == "unknown_time_zone"
    with owner.factory() as db:
        assert (
            db.scalars(select(Approval).where(Approval.owner_id == owner.owner)).all()
            == []
        )


# --- the parent link (#401) ------------------------------------------------------


def _other_owners_approval(o: Owner) -> uuid.UUID:
    from jarvis_core.db.models import User

    other = uuid.uuid4()
    with o.factory() as db, db.begin():
        db.add(User(id=other, owner_id=other, display_name="Other"))
        db.flush()
        return approvals.propose(
            db,
            owner_id=other,
            actor="user:other",
            action="calendar.event.create",
            payload={
                "title": "Theirs",
                "start": "2026-12-08T15:00:00+00:00",
                "end": "2026-12-08T16:00:00+00:00",
                "time_zone": "UTC",
            },
            summary="Theirs",
            target="Assistant calendar",
            source_ref=None,
        ).id


def test_a_proposal_made_again_names_its_parent(owner: Owner, fake: FakeGoogle) -> None:
    old = _approved_draft(owner, fake)
    _set_stop_all(owner, True)
    assert _run(owner, fake, old) == "refused:outbound_stopped"
    new = uuid.UUID(_propose_again(owner, old).json()["id"])
    with owner.factory() as db:
        child, parent = db.get(Approval, new), db.get(Approval, old)
        assert child is not None and parent is not None
        assert child.proposed_from == old
        assert parent.proposed_from is None  # control: the original has none


def test_a_parent_must_be_the_same_owners(owner: Owner, fake: FakeGoogle) -> None:
    """The key is (owner_id, proposed_from): another owner's approval can't
    be named as a parent, whatever the code does."""
    from sqlalchemy.exc import IntegrityError

    mine = _approved_draft(owner, fake)
    theirs = _other_owners_approval(owner)
    with owner.factory() as db, db.begin():
        child = approvals.propose(
            db,
            owner_id=owner.owner,
            actor="user:x",
            action="calendar.event.create",
            payload={
                "title": "Mine",
                "start": "2026-12-08T15:00:00+00:00",
                "end": "2026-12-08T16:00:00+00:00",
                "time_zone": "UTC",
            },
            summary="Mine",
            target="Assistant calendar",
            source_ref=None,
        ).id
    with pytest.raises(IntegrityError), owner.factory() as db, db.begin():
        db.execute(
            update(Approval).where(Approval.id == child).values(proposed_from=theirs)
        )
    with owner.factory() as db, db.begin():  # control: the owner's own works
        db.execute(
            update(Approval).where(Approval.id == child).values(proposed_from=mine)
        )


def _backfill(o: Owner) -> None:
    """Run migration 0045's backfill SQL (the module name isn't importable)."""
    import importlib.util
    from pathlib import Path

    from sqlalchemy import text

    import jarvis_core

    path = (
        Path(jarvis_core.__file__).parent
        / "migrations/versions/0045_approval_proposed_from.py"
    )
    spec = importlib.util.spec_from_file_location("m0045", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with o.factory() as db, db.begin():
        db.execute(text(migration.BACKFILL))


def test_the_migration_fills_in_parents_from_the_audit_log(
    owner: Owner, fake: FakeGoogle
) -> None:
    """Children made before 0045 get their parent from the audit entry."""
    old = _approved_draft(owner, fake)
    _set_stop_all(owner, True)
    assert _run(owner, fake, old) == "refused:outbound_stopped"
    new = uuid.UUID(_propose_again(owner, old).json()["id"])
    with owner.factory() as db, db.begin():  # as it was before the column
        db.execute(update(Approval).values(proposed_from=None))
    _backfill(owner)
    with owner.factory() as db:
        child, parent = db.get(Approval, new), db.get(Approval, old)
        assert child is not None and parent is not None
        assert child.proposed_from == old
        assert parent.proposed_from is None  # control


def _own_approval(o: Owner, title: str) -> uuid.UUID:
    with o.factory() as db, db.begin():
        return approvals.propose(
            db,
            owner_id=o.owner,
            actor="user:x",
            action="calendar.event.create",
            payload={
                "title": title,
                "start": "2026-12-08T15:00:00+00:00",
                "end": "2026-12-08T16:00:00+00:00",
                "time_zone": "UTC",
            },
            summary=title,
            target="Assistant calendar",
            source_ref=None,
        ).id


def _claim_parent(o: Owner, child: uuid.UUID, details: dict[str, Any]) -> None:
    """An audit entry, in the owner's own chain, saying ``child`` was proposed
    again from whatever ``details`` names."""
    from jarvis_core import audit

    with o.factory() as db, db.begin():
        audit.append(
            db,
            owner_id=o.owner,
            actor="user:x",
            action="approval.proposed_again",
            target=Ref.of("approval", child),
            details=details,
        )


def test_the_backfill_never_links_another_owners_approval(
    owner: Owner, fake: FakeGoogle
) -> None:
    """An audit entry in my chain naming someone else's approval leaves my
    approval unlinked (the join is on the same owner, and the key would refuse
    it anyway)."""
    theirs = _other_owners_approval(owner)
    child = _own_approval(owner, "Mine")
    mine = _own_approval(owner, "Mine too")
    _claim_parent(owner, child, {"from": Ref.of("approval", theirs)})
    _backfill(owner)
    with owner.factory() as db:
        row = db.get(Approval, child)
        assert row is not None and row.proposed_from is None
    _claim_parent(owner, child, {"from": Ref.of("approval", mine)})  # control
    _backfill(owner)
    with owner.factory() as db:
        row = db.get(Approval, child)
        assert row is not None and row.proposed_from == mine


@pytest.mark.parametrize(
    "details",
    [{}, {"from": "approval:not-a-uuid"}, {"from": "garbage"}, {"other": "x"}],
    ids=["missing", "bad-uuid", "no-kind", "other-key"],
)
def test_a_malformed_audit_entry_is_skipped_by_the_backfill(
    owner: Owner, fake: FakeGoogle, details: dict[str, Any]
) -> None:
    """No error and no link when ``details.from`` is missing or isn't an
    approval id: the comparison is text to text, so nothing is cast."""
    child = _own_approval(owner, "Mine")
    _claim_parent(owner, child, details)
    _backfill(owner)
    with owner.factory() as db:
        row = db.get(Approval, child)
        assert row is not None and row.proposed_from is None


def _ask(o: Owner, item_id: uuid.UUID, minutes: int | None = None) -> uuid.UUID:
    body = {} if minutes is None else {"duration_minutes": minutes}
    r = o.client.post(
        f"/email/items/{item_id}/propose-event", json=body, headers=o.auth
    )
    assert r.status_code == 200, r.text
    return uuid.UUID(r.json()["approval_id"])


def _calendar_approvals(o: Owner) -> dict[uuid.UUID, str]:
    with o.factory() as db:
        rows = db.scalars(
            select(Approval).where(Approval.action == "calendar.event.create")
        ).all()
        return {a.id: a.status for a in rows}


def test_one_calendar_proposal_per_item_while_it_waits(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#373: asking again with the same event returns the waiting proposal;
    once that one is decided or expired, a new one is made."""
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    first = _ask(owner, item_id)
    assert _ask(owner, item_id) == first
    assert _calendar_approvals(owner) == {first: "pending"}

    with owner.factory() as db, db.begin():
        db.execute(
            update(Approval)
            .where(Approval.id == first)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    second = _ask(owner, item_id)
    assert second != first

    with owner.factory() as db, db.begin():
        db.execute(
            update(Approval).where(Approval.id == second).values(status="rejected")
        )
    third = _ask(owner, item_id)
    assert third not in (first, second)
    assert len(_calendar_approvals(owner)) == 3


def test_a_changed_event_replaces_the_waiting_proposal(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#406 review: another duration or time zone is a new proposal; the
    stale one is superseded (expired, audited), so one stays pending."""
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    hour = _ask(owner, item_id)
    half = _ask(owner, item_id, minutes=30)
    assert half != hour
    assert _calendar_approvals(owner) == {hour: "expired", half: "pending"}
    assert _ask(owner, item_id, minutes=30) == half

    with owner.factory() as db, db.begin():
        db.execute(
            update(UserSettings)
            .where(UserSettings.owner_id == owner.owner)
            .values(time_zone="Europe/London")
        )
    zoned = _ask(owner, item_id, minutes=30)
    assert zoned != half
    assert _calendar_approvals(owner) == {
        hour: "expired",
        half: "expired",
        zoned: "pending",
    }
    assert _actions(owner).count("approval.superseded") == 2
    r = owner.client.post(f"/approvals/{half}/approve/options", headers=owner.auth)
    assert r.status_code == 409  # superseded: can never be approved


def test_a_stale_proposal_is_not_returned_once_calendar_is_off(
    owner: Owner, fake: FakeGoogle
) -> None:
    """#406 review: the checks run before any reuse."""
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    _ask(owner, item_id)
    with owner.factory() as db, db.begin():
        conn = db.scalars(select(GoogleConnection)).one()
        conn.scope = " ".join(p for p in conn.scope.split() if p != CALENDAR_APP)
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    assert r.status_code == 409 and r.json()["detail"] == "calendar_not_enabled"


def test_another_owners_item_is_404_to_propose(owner: Owner, fake: FakeGoogle) -> None:
    from jarvis_core.db.models import User

    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    other = uuid.uuid4()
    with owner.factory() as db, db.begin():
        db.add(User(id=other, owner_id=other, display_name="Other"))
        db.flush()
        db.execute(update(EmailItem).values(owner_id=other))
    r = owner.client.post(
        f"/email/items/{item_id}/propose-event", json={}, headers=owner.auth
    )
    assert r.status_code == 404
    assert _calendar_approvals(owner) == {}


def test_two_concurrent_asks_leave_one_pending(owner: Owner, fake: FakeGoogle) -> None:
    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    barrier = threading.Barrier(2)
    ids: list[uuid.UUID] = []
    errors: list[BaseException] = []

    def ask() -> None:
        try:
            barrier.wait()
            ids.append(_ask(owner, item_id))
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(set(ids)) == 1
    assert list(_calendar_approvals(owner).values()) == ["pending"]


def test_a_calendar_proposal_waits_for_a_disconnect_in_progress(
    owner: Owner, fake: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#507: a disconnect holds the connection row while it deletes. A
    proposal made meanwhile must wait for it and then find the item gone,
    not slip an approval in that names the deleted email."""

    _connect(owner, fake, drafts=False, calendar=True)
    _, item_id = _email_with_meeting(owner, fake)
    inside, release = threading.Event(), threading.Event()
    original = disconnect_mod._redact_briefs

    def paused(db: Session, owner_id: uuid.UUID) -> int:
        inside.set()  # the connection row is locked for the delete
        assert release.wait(30)
        return original(db, owner_id)

    monkeypatch.setattr(disconnect_mod, "_redact_briefs", paused)
    errors: list[BaseException] = []
    answers: list[int] = []

    def run_disconnect() -> None:
        try:
            disconnect_mod.disconnect(
                owner.factory,
                owner.app.state.settings,
                fake.client(),
                owner_id=owner.owner,
                actor="user:t",
            )
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    def propose() -> None:
        r = owner.client.post(
            f"/email/items/{item_id}/propose-event",
            json={"duration_minutes": 30},
            headers=owner.auth,
        )
        answers.append(r.status_code)

    remover = threading.Thread(target=run_disconnect)
    remover.start()
    assert inside.wait(30)
    proposer = threading.Thread(target=propose)
    proposer.start()
    # Either the proposal finishes (the bug) or it waits on the connection
    # row lock. Only a wait on that row counts, so a parallel test's lock
    # wait can't let the disconnect go on early.
    deadline = time.monotonic() + 30
    waiting = 0
    with owner.factory.kw["bind"].connect() as probe:
        while proposer.is_alive() and time.monotonic() < deadline:
            waiting = (
                probe.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE "
                        "datname = current_database() AND wait_event_type = 'Lock' "
                        "AND query ILIKE '%google_connections%'"
                    )
                )
                or 0
            )
            probe.rollback()
            if waiting:
                break
            time.sleep(0.02)
    release.set()
    remover.join(timeout=30)
    proposer.join(timeout=30)
    assert not remover.is_alive() and not proposer.is_alive() and not errors
    assert waiting  # the proposal waited for the disconnect
    assert answers == [404]  # the item went with the disconnect
    with owner.factory() as db:
        left = db.scalars(
            select(Approval).where(Approval.source_ref == f"email_item:{item_id}")
        ).all()
    assert left == []
