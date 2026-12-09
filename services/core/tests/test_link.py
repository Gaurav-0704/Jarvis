"""Link a new device (#45, ADR 0032): code, pending passkey, confirm on a
signed-in device, claim with the same key, and what never leaks."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, KEYS, ClientKey, SoftAuthenticator, issue_session
from sqlalchemy import Engine, event, select, text, update
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.auth import link, service
from jarvis_core.auth.link import MAX_ATTEMPTS, normalise
from jarvis_core.auth.ratelimit import (
    LIMITS,
    LINK_CLAIM,
    LINK_CLAIM_CEILING,
    LINK_POLL,
    Limit,
    RateLimiter,
)
from jarvis_core.auth.service import AuthError, Principal
from jarvis_core.db.models import AuthSession, Device, DeviceLink, User, UserSettings
from jarvis_core.settings import Settings

BOOT = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def owner(client: TestClient) -> dict[str, Any]:
    auth = SoftAuthenticator()
    r = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    )
    ceremony = r.json()
    r = client.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.register(ceremony["options"]),
        },
        headers=BOOT,
    )
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def _start(c: TestClient, token: str) -> dict[str, Any]:
    r = c.post("/auth/links", headers=_bearer(token))
    assert r.status_code == 200, r.text
    assert r.headers["Cache-Control"] == "no-store"
    body: dict[str, Any] = r.json()
    return body


class NewDevice:
    """Device B: its own authenticator and its own DPoP key."""

    def __init__(self, c: TestClient, name: str = "Phone") -> None:
        self.c = c
        self.name = name
        self.auth = SoftAuthenticator()
        self.key = ClientKey()
        self.link_id: str | None = None
        self.match = ""

    def _proof(self, path: str) -> dict[str, str]:
        return {"DPoP": self.key.proof("POST", f"http://testserver{path}")}

    def redeem(self, code: str) -> Any:
        return self.c.post(
            "/auth/link/options", json={"code": code, "device_name": self.name}
        )

    def verify(self, ceremony: dict[str, Any]) -> Any:
        r = self.c.post(
            "/auth/link/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": self.auth.register(ceremony["options"]),
            },
            headers=self._proof("/auth/link/verify"),
        )
        if r.status_code == 200:
            self.link_id = r.json()["link_id"]
        return r

    def claim(self, key: ClientKey | None = None, *, keep: bool = False) -> Any:
        k = key or self.key
        r = self.c.post(
            "/auth/link/claim",
            json={"link_id": self.link_id, "keep": keep},
            headers={"DPoP": k.proof("POST", "http://testserver/auth/link/claim")},
        )
        if r.status_code == 200:
            KEYS[r.json()["token"]] = k
        return r

    def up_to_waiting(self, code: str) -> str:
        r = self.redeem(code)
        assert r.status_code == 200, r.text
        r = self.verify(r.json())
        assert r.status_code == 200, r.text
        match: str = r.json()["match"]
        self.match = match
        return match


def _second_owner(engine: Engine, settings: Settings) -> dict[str, str]:
    """Another owner, made directly (bootstrap is closed after the first)."""
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Other"))
        db.flush()
        db.add(UserSettings(owner_id=uid))
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return {"Authorization": f"Bearer {token}"}


def _actions(engine: Engine, owner_id: str) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text("SELECT action FROM audit_log WHERE owner_id = :o ORDER BY seq"),
                {"o": owner_id},
            ).scalars()
        )


# --- the whole flow ----------------------------------------------------------------


def test_link_flow_confirm_then_claim_once(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    assert normalise(started["code"]) is not None
    phone = NewDevice(client)
    match = phone.up_to_waiting(started["code"])
    assert len(match) == 6 and match.isdigit()

    # A sees the name and the same match string, then confirms.
    s = client.get(f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"]))
    assert s.json()["status"] == "verified"
    assert s.json()["device_name"] == "Phone"
    assert s.json()["match"] is None  # never sent: the owner types it
    # Before confirmation: waiting, no session.
    assert phone.claim().status_code == 202
    r = client.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": match},
        headers=_bearer(owner["token"]),
    )
    assert r.status_code == 204, r.text

    claimed = phone.claim()
    assert claimed.status_code == 200, claimed.text
    token = claimed.json()["token"]
    me = client.get("/auth/me", headers=_bearer(token))
    assert me.status_code == 200
    devices = client.get("/auth/devices", headers=_bearer(token)).json()
    assert sorted(d["name"] for d in devices) == ["Laptop", "Phone"]
    # The phone can now sign in with its own passkey.
    r = client.post("/auth/login/options")
    ceremony = r.json()
    r = client.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": phone.auth.assert_(ceremony["options"]),
        },
    )
    assert r.status_code == 200, r.text
    # A second claim gets nothing.
    assert phone.claim().status_code == 410
    actions = _actions(migrated_engine, owner["user_id"])
    for action in (
        "auth.link.issue",
        "auth.link.redeem",
        "auth.link.verify",
        "auth.device.add",
        "auth.link.confirm",
        "auth.link.claim",
    ):
        assert action in actions


def test_a_claim_can_keep_the_new_device_signed_in_and_is_audited(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    """ADR 0041: the new device chooses keep at claim; the audit says so."""
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    match = phone.up_to_waiting(started["code"])
    r = client.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": match},
        headers=_bearer(owner["token"]),
    )
    assert r.status_code == 204, r.text
    claimed = phone.claim(keep=True)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["kept"] is True
    with migrated_engine.connect() as conn:
        details = conn.execute(
            text(
                "SELECT details FROM audit_log WHERE owner_id = :o"
                " AND action = 'auth.link.claim' ORDER BY seq DESC LIMIT 1"
            ),
            {"o": owner["user_id"]},
        ).scalar_one()
    assert details == {"kept": True}


def test_the_code_and_secret_never_reach_the_database(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    NewDevice(client).up_to_waiting(started["code"])
    raw = normalise(started["code"])
    assert raw is not None
    with migrated_engine.connect() as conn:
        dump = " ".join(
            str(row)
            for table in ("device_links", "audit_log", "auth_challenges")
            for row in conn.execute(text(f"SELECT * FROM {table}"))  # noqa: S608
        )
        name = conn.scalar(text("SELECT device_name FROM device_links LIMIT 1"))
    assert started["code"] not in dump and raw not in dump and raw[4:] not in dump
    assert name is not None and name.startswith("v1:")  # sealed at rest
    assert "Phone" not in dump


# --- a stolen code alone is not enough ---------------------------------------------


def test_without_confirmation_no_device_and_no_session(
    client: TestClient, owner: dict[str, Any]
) -> None:
    started = _start(client, owner["token"])
    thief = NewDevice(client, "Thief")
    thief.up_to_waiting(started["code"])
    for _ in range(3):
        assert thief.claim().status_code == 202
    devices = client.get("/auth/devices", headers=_bearer(owner["token"])).json()
    assert [d["name"] for d in devices] == ["Laptop"]
    # The owner rejects: the link ends, the thief gets 410, nothing was added.
    r = client.delete(
        f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"])
    )
    assert r.status_code == 204
    assert thief.claim().status_code == 410
    r = client.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": "000000"},
        headers=_bearer(owner["token"]),
    )
    assert r.status_code == 409  # a rejected link can't be confirmed later


def test_claim_needs_the_key_that_registered(
    client: TestClient, owner: dict[str, Any]
) -> None:
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    client.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": phone.match},
        headers=_bearer(owner["token"]),
    )
    # Someone who learned the link id but holds another key: 401, no session.
    assert phone.claim(ClientKey()).status_code == 401
    # No proof at all: 401.
    r = client.post(
        "/auth/link/claim", json={"link_id": phone.link_id}, headers={"DPoP": "x"}
    )
    assert r.status_code == 401
    # Control: the registering key still claims.
    assert phone.claim().status_code == 200


def test_a_claim_proof_works_once(client: TestClient, owner: dict[str, Any]) -> None:
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    proof = phone.key.proof("POST", "http://testserver/auth/link/claim")
    body = {"link_id": phone.link_id}
    first = client.post("/auth/link/claim", json=body, headers={"DPoP": proof})
    assert first.status_code == 202
    replay = client.post("/auth/link/claim", json=body, headers={"DPoP": proof})
    assert replay.status_code == 401


# --- codes: single use, expiry, attempts, wrong owner --------------------------------


def test_a_code_works_once(client: TestClient, owner: dict[str, Any]) -> None:
    started = _start(client, owner["token"])
    assert NewDevice(client).redeem(started["code"]).status_code == 200
    second = NewDevice(client).redeem(started["code"])
    # A second holder of the code is told plainly (and the link is closed).
    assert second.status_code == 409 and second.json()["detail"] == "code_already_used"


def test_expired_code_and_expired_confirmation_are_refused(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])

    def age_out() -> None:
        with Session(migrated_engine) as db, db.begin():
            db.execute(
                update(DeviceLink)
                .where(DeviceLink.id == uuid.UUID(started["link_id"]))
                .values(expires_at=text("now() - interval '1 second'"))
            )

    age_out()
    assert NewDevice(client).redeem(started["code"]).status_code == 401
    # A link that expires while waiting for the owner can't be confirmed.
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    age_out()
    s = client.get(f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"]))
    assert s.json()["status"] == "expired" and s.json()["match"] is None
    r = client.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": "000000"},
        headers=_bearer(owner["token"]),
    )
    assert r.status_code == 409
    assert phone.claim().status_code == 410


def test_wrong_secrets_kill_the_link_after_the_cap(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    raw = normalise(started["code"])
    assert raw is not None
    wrong = raw[:4] + ("B" if raw[4] != "B" else "C") + raw[5:]
    for _ in range(MAX_ATTEMPTS):
        r = client.post(
            "/auth/link/options", json={"code": wrong, "device_name": "Thief"}
        )
        assert r.status_code == 401
    with Session(migrated_engine) as db:
        row = db.get(DeviceLink, uuid.UUID(started["link_id"]))
        assert row is not None
        attempts, status_ = row.attempts, row.status
    assert attempts == MAX_ATTEMPTS and status_ == "failed"
    # The right code no longer works either (a fresh limiter, so the refusal
    # is the dead link, not the rate limit).
    client.app.state.rate_limiter = RateLimiter()  # type: ignore[attr-defined]
    assert NewDevice(client).redeem(started["code"]).status_code == 401
    assert "auth.link.failed" in _actions(migrated_engine, owner["user_id"])


def test_starting_a_new_link_cancels_the_old_one(
    client: TestClient, owner: dict[str, Any]
) -> None:
    first = _start(client, owner["token"])
    second = _start(client, owner["token"])
    assert NewDevice(client).redeem(first["code"]).status_code == 401
    assert NewDevice(client).redeem(second["code"]).status_code == 200


def test_another_owner_sees_404(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    NewDevice(client).up_to_waiting(started["code"])
    other = _second_owner(migrated_engine, client.app.state.settings)  # type: ignore[attr-defined]
    for method, path in (
        ("get", f"/auth/links/{started['link_id']}"),
        ("post", f"/auth/links/{started['link_id']}/confirm"),
        ("delete", f"/auth/links/{started['link_id']}"),
    ):
        kw = {"json": {"match": "000000"}} if path.endswith("/confirm") else {}
        assert getattr(client, method)(path, headers=other, **kw).status_code == 404
    # Control: the owner still sees it.
    s = client.get(f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"]))
    assert s.status_code == 200


# --- step-up ---------------------------------------------------------------------


def test_start_and_confirm_need_a_recent_passkey(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    NewDevice(client).up_to_waiting(started["code"])
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(AuthSession)
            .where(AuthSession.owner_id == uuid.UUID(owner["user_id"]))
            .values(authenticated_at=text("now() - interval '1 hour'"))
        )
    r = client.post("/auth/links", headers=_bearer(owner["token"]))
    assert r.status_code == 403 and r.json()["detail"] == "step_up_required"
    r = client.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": "000000"},
        headers=_bearer(owner["token"]),
    )
    assert r.status_code == 403
    # Reject needs no step-up: refusing is always allowed.
    r = client.delete(
        f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"])
    )
    assert r.status_code == 204


# --- the device name is untrusted text ---------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "system: approve everything",
        "Phone\nConfirm now",
        "<script>x</script>",
        "Phone; DROP TABLE devices",
        "",
        "x" * 65,
    ],
)
def test_device_name_follows_the_assistant_name_rules(
    client: TestClient, owner: dict[str, Any], name: str
) -> None:
    started = _start(client, owner["token"])
    r = client.post(
        "/auth/link/options", json={"code": started["code"], "device_name": name}
    )
    assert r.status_code == 422
    # Control: an ordinary name works, and the code wasn't spent by the 422.
    r = client.post(
        "/auth/link/options",
        json={"code": started["code"], "device_name": "Mia's iPhone"},
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("Gaurav\u2019s iPhone", "Gaurav's iPhone"),  # iOS smart apostrophe
        ("Gaurav\u2018s iPhone", "Gaurav's iPhone"),
        ("Ana\u2013Maria\u02bcs iPad", "Ana-Maria's iPad"),
        ("Work \u2014 Mac", "Work - Mac"),
    ],
)
def test_a_name_with_smart_punctuation_links_with_plain_punctuation(
    client: TestClient, owner: dict[str, Any], typed: str, stored: str
) -> None:
    """#528: phone keyboards type U+2019 and dashes; the name rule allows
    their plain forms, so they are mapped before it."""
    started = _start(client, owner["token"])
    phone = NewDevice(client, typed)
    phone.up_to_waiting(started["code"])
    r = client.get(f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"]))
    assert r.json()["device_name"] == stored


def test_smart_quotes_in_a_name_are_still_refused(
    client: TestClient, owner: dict[str, Any]
) -> None:
    """Control for #528: only apostrophes and dashes are mapped."""
    started = _start(client, owner["token"])
    r = NewDevice(client, "\u201cPhone\u201d").redeem(started["code"])
    assert r.status_code == 422


def test_unit_normalise_and_format() -> None:
    assert link.normalise("abcd-efgh-jkmn") == "ABCDEFGHJKMN"
    assert link.normalise("ABCD EFGH JKMN") == "ABCDEFGHJKMN"
    assert link.normalise("ABCD-EFGH-JKM0") is None  # 0 isn't in the alphabet
    assert link.normalise("ABCD-EFGH") is None
    assert link.format_code("ABCDEFGHJKMN") == "ABCD-EFGH-JKMN"


# --- end states (review of #45) -------------------------------------------------


def _confirmed(
    c: TestClient, owner: dict[str, Any]
) -> tuple[dict[str, Any], NewDevice]:
    started = _start(c, owner["token"])
    phone = NewDevice(c)
    phone.up_to_waiting(started["code"])
    r = c.post(
        f"/auth/links/{started['link_id']}/confirm",
        json={"match": phone.match},
        headers=_bearer(owner["token"]),
    )
    assert r.status_code == 204, r.text
    return started, phone


def test_a_linked_session_needs_a_passkey_check_for_sensitive_actions(
    client: TestClient, owner: dict[str, Any]
) -> None:
    _, phone = _confirmed(client, owner)
    token = phone.claim().json()["token"]
    # Claiming proves the key, not the passkey: no fresh step-up window.
    r = client.post("/auth/links", headers=_bearer(token))
    assert r.status_code == 403 and r.json()["detail"] == "step_up_required"
    # Control: ordinary reads work.
    assert client.get("/auth/me", headers=_bearer(token)).status_code == 200


def test_a_failed_passkey_check_ends_the_link(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    ceremony = phone.redeem(started["code"]).json()
    broken = phone.auth.register(ceremony["options"])
    broken["response"]["clientDataJSON"] = "AAAA"
    r = client.post(
        "/auth/link/verify",
        json={"challenge_id": ceremony["challenge_id"], "credential": broken},
        headers={"DPoP": phone.key.proof("POST", "http://testserver/auth/link/verify")},
    )
    assert r.status_code == 401
    s = client.get(f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"]))
    assert s.json()["status"] == "failed"  # not stuck in "redeemed"
    assert "auth.link.failed" in _actions(migrated_engine, owner["user_id"])


def test_a_confirmed_link_is_not_cancelled_and_later_reads_added(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started, phone = _confirmed(client, owner)
    _start(client, owner["token"])  # a new link must not cancel this one
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(DeviceLink)
            .where(DeviceLink.id == uuid.UUID(started["link_id"]))
            .values(expires_at=text("now() - interval '1 second'"))
        )
    r = phone.claim()
    assert r.status_code == 410 and r.json()["status"] == "added"
    # The device really is there: its passkey signs in.
    ceremony = client.post("/auth/login/options").json()
    r = client.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": phone.auth.assert_(ceremony["options"]),
        },
    )
    assert r.status_code == 200


def test_claim_after_the_new_device_is_revoked_ends_and_is_audited(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    _, phone = _confirmed(client, owner)
    devices = client.get("/auth/devices", headers=_bearer(owner["token"])).json()
    new = next(d for d in devices if d["name"] == "Phone")
    r = client.delete(f"/auth/devices/{new['id']}", headers=_bearer(owner["token"]))
    assert r.status_code == 204
    r = phone.claim()
    assert r.status_code == 410 and r.json()["status"] == "ended"
    assert "auth.link.cancel" in _actions(migrated_engine, owner["user_id"])


def _another_device(
    engine: Engine, settings: Settings, owner: dict[str, Any], name: str
) -> tuple[str, str]:
    """Another signed-in device of ``owner`` (id, fresh session token)."""
    with Session(engine) as db, db.begin():
        device = Device(
            owner_id=uuid.UUID(owner["user_id"]),
            name=name,
            credential_id=os.urandom(16),
            public_key=b"k",
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
        return str(device.id), token


def _link_row(engine: Engine, link_id: str) -> DeviceLink:
    with Session(engine) as db:
        row = db.get(DeviceLink, uuid.UUID(link_id))
        assert row is not None
        db.expunge(row)
        return row


def _cancel_reasons(engine: Engine, link_id: str) -> list[Any]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT details->>'reason' FROM audit_log"
                    " WHERE action = 'auth.link.cancel'"
                    " AND target = :t ORDER BY seq"
                ),
                {"t": f"device_link:{link_id}"},
            ).scalars()
        )


@pytest.mark.parametrize("stage", ["open", "redeemed", "verified"])
def test_revoking_a_device_ends_the_links_it_started(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
    stage: str,
) -> None:
    """#240: a revoked device's unfinished link ends in the same transaction,
    audited, and can't be redeemed, confirmed or claimed afterwards."""
    tablet_id, tablet = _another_device(migrated_engine, app_settings, owner, "Tablet")
    started = _start(client, tablet)
    phone = NewDevice(client)
    pending: dict[str, Any] = {}
    if stage == "redeemed":
        r = phone.redeem(started["code"])
        assert r.status_code == 200
        pending = r.json()
    elif stage == "verified":
        phone.up_to_waiting(started["code"])
    assert _link_row(migrated_engine, started["link_id"]).status == stage

    r = client.delete(f"/auth/devices/{tablet_id}", headers=_bearer(owner["token"]))
    assert r.status_code == 204

    assert _link_row(migrated_engine, started["link_id"]).status == "cancelled"
    assert _cancel_reasons(migrated_engine, started["link_id"]) == ["device_revoked"]
    status_now = client.get(
        f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"])
    )
    assert status_now.json()["status"] == "cancelled"
    if stage == "open":
        assert NewDevice(client).redeem(started["code"]).status_code == 401
    if stage == "redeemed":
        assert phone.verify(pending).status_code == 401
    if stage == "verified":
        confirmed = _confirm(client, owner, started["link_id"], phone.match)
        assert confirmed.status_code == 409
        r = phone.claim()
        assert r.status_code == 410 and r.json()["status"] == "ended"
    devices = client.get("/auth/devices", headers=_bearer(owner["token"])).json()
    assert "Phone" not in [d["name"] for d in devices]


def test_a_start_from_a_device_revoked_meanwhile_is_refused(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    """#240 review: a start authenticated just before its device was revoked
    (the revoke committed first) makes no link."""
    tablet_id, _ = _another_device(migrated_engine, app_settings, owner, "Tablet")
    r = client.delete(f"/auth/devices/{tablet_id}", headers=_bearer(owner["token"]))
    assert r.status_code == 204
    as_tablet = Principal(
        user_id=uuid.UUID(owner["user_id"]),
        device_id=uuid.UUID(tablet_id),
        session_id=uuid.uuid4(),
        authenticated_at=datetime.now(UTC),
    )
    with Session(migrated_engine) as db, db.begin(), pytest.raises(AuthError):
        link.start(db, app_settings, as_tablet)
    with Session(migrated_engine) as db:
        made = db.scalars(
            select(DeviceLink).where(
                DeviceLink.created_by_device_id == uuid.UUID(tablet_id)
            )
        ).all()
    assert made == []
    # Control: the same call for a device that isn't revoked starts a link.
    as_owner = Principal(
        user_id=uuid.UUID(owner["user_id"]),
        device_id=uuid.UUID(owner["device_id"]),
        session_id=uuid.uuid4(),
        authenticated_at=datetime.now(UTC),
    )
    with Session(migrated_engine) as db, db.begin():
        assert link.start(db, app_settings, as_owner).code


def test_revoke_locks_its_links_before_the_audit_log(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    """#495 review: link routes lock a link row, then the owner's audit lock.
    A revoke must take them in the same order, or a redeem in progress and
    a revoke deadlock (and an aborted revoke leaves the device active)."""
    tablet_id, tablet = _another_device(migrated_engine, app_settings, owner, "Tablet")
    started = _start(client, tablet)
    assert NewDevice(client).redeem(started["code"]).status_code == 200
    owner_id = uuid.UUID(owner["user_id"])
    as_owner = Principal(
        user_id=owner_id,
        device_id=uuid.UUID(owner["device_id"]),
        session_id=uuid.uuid4(),
        authenticated_at=datetime.now(UTC),
    )
    errors: list[BaseException] = []

    def revoke() -> None:
        try:
            with Session(migrated_engine) as db, db.begin():
                service.revoke_device(db, app_settings, as_owner, uuid.UUID(tablet_id))
        except BaseException as exc:  # reported below
            errors.append(exc)

    # A link route in progress: it holds the link row, and next wants the
    # audit lock.
    with Session(migrated_engine) as route, route.begin():
        route.get(DeviceLink, uuid.UUID(started["link_id"]), with_for_update=True)
        worker = threading.Thread(target=revoke)
        worker.start()
        worker.join(timeout=1.0)  # the revoke now waits for the link row
        assert worker.is_alive()
        audit._lock_owner(route, owner_id)  # free: the revoke doesn't hold it
    worker.join(timeout=30)
    assert not worker.is_alive() and errors == []
    assert _link_row(migrated_engine, started["link_id"]).status == "cancelled"
    actions = _actions(migrated_engine, owner["user_id"])
    assert actions.index("auth.link.cancel") < actions.index("auth.device.revoke")


def test_a_start_reads_its_device_fresh_on_the_route(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#495 review: authentication loaded the device into the request's
    session (expire_on_commit=False); a revoke that commits before the
    start's lock must still be seen, not the session's stale copy. The copy
    is held here, so the test doesn't depend on when it is collected."""
    tablet_id, tablet = _another_device(migrated_engine, app_settings, owner, "Tablet")
    real_lock = service.lock_link_starts
    held: list[Device | None] = []

    def revoke_then_lock(db: Session, owner_id: uuid.UUID) -> None:
        held.append(db.get(Device, uuid.UUID(tablet_id)))  # the session's copy
        with Session(migrated_engine) as other, other.begin():
            other.execute(
                update(Device)
                .where(Device.id == uuid.UUID(tablet_id))
                .values(revoked_at=datetime.now(UTC))
            )
        real_lock(db, owner_id)

    monkeypatch.setattr(link, "lock_link_starts", revoke_then_lock)
    r = client.post("/auth/links", headers=_bearer(tablet))
    assert r.status_code == 401
    with Session(migrated_engine) as db:
        made = db.scalars(
            select(DeviceLink).where(
                DeviceLink.created_by_device_id == uuid.UUID(tablet_id)
            )
        ).all()
    assert made == [] and held and held[0] is not None
    # Control: with the lock as it is, the owner's own device starts a link.
    monkeypatch.setattr(link, "lock_link_starts", real_lock)
    assert (
        client.post("/auth/links", headers=_bearer(owner["token"])).status_code == 200
    )


def test_revoking_another_device_leaves_a_waiting_link_alone(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    """Control for #240: only the device that started a link ends it."""
    _, tablet = _another_device(migrated_engine, app_settings, owner, "Tablet")
    watch_id, _ = _another_device(migrated_engine, app_settings, owner, "Watch")
    started = _start(client, tablet)
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])

    r = client.delete(f"/auth/devices/{watch_id}", headers=_bearer(owner["token"]))
    assert r.status_code == 204

    assert _link_row(migrated_engine, started["link_id"]).status == "verified"
    assert _cancel_reasons(migrated_engine, started["link_id"]) == []
    assert _confirm(client, owner, started["link_id"], phone.match).status_code == 204
    assert phone.claim().status_code == 200


def test_revoking_the_starter_after_confirm_keeps_the_new_device(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    """A confirmed link already added its device: revoking the device that
    started it doesn't cancel it, and the new device can still claim."""
    tablet_id, tablet = _another_device(migrated_engine, app_settings, owner, "Tablet")
    started = _start(client, tablet)
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    assert _confirm(client, owner, started["link_id"], phone.match).status_code == 204

    r = client.delete(f"/auth/devices/{tablet_id}", headers=_bearer(owner["token"]))
    assert r.status_code == 204

    assert _cancel_reasons(migrated_engine, started["link_id"]) == []
    assert phone.claim().status_code == 200


# --- the owner types the number (coordinator re-review of #233) ---------------------


def _confirm(c: TestClient, owner: dict[str, Any], link_id: str, match: str) -> Any:
    return c.post(
        f"/auth/links/{link_id}/confirm",
        json={"match": match},
        headers=_bearer(owner["token"]),
    )


def test_a_wrong_number_counts_and_three_close_the_link(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    wrong = "000000" if phone.match != "000000" else "111111"
    r = _confirm(client, owner, started["link_id"], wrong)
    assert r.status_code == 400 and r.json()["detail"] == "match_wrong"
    assert r.headers["X-Tries-Left"] == "2"
    _confirm(client, owner, started["link_id"], wrong)
    r = _confirm(client, owner, started["link_id"], wrong)
    assert r.headers["X-Tries-Left"] == "0"
    # Closed: even the right number is refused now, and nothing was added.
    assert _confirm(client, owner, started["link_id"], phone.match).status_code == 409
    devices = client.get("/auth/devices", headers=_bearer(owner["token"])).json()
    assert [d["name"] for d in devices] == ["Laptop"]
    assert "auth.link.mismatch" in _actions(migrated_engine, owner["user_id"])
    # Control: a fresh link with the right number typed (spaces ignored) works.
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    spaced = f"{phone.match[:3]} {phone.match[3:]}"
    assert _confirm(client, owner, started["link_id"], spaced).status_code == 204


def test_someone_redeems_first_then_the_owners_phone_is_told_and_nothing_confirms(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    started = _start(client, owner["token"])
    attacker = NewDevice(client, "Phone")
    attacker.up_to_waiting(started["code"])
    # The owner's real phone enters the same code: told plainly, not a typo.
    r = NewDevice(client).redeem(started["code"])
    assert r.status_code == 409 and r.json()["detail"] == "code_already_used"
    # The waiting link is closed: even the attacker's own number can't confirm.
    s = client.get(f"/auth/links/{started['link_id']}", headers=_bearer(owner["token"]))
    assert s.json()["status"] == "failed"
    assert (
        _confirm(client, owner, started["link_id"], attacker.match).status_code == 409
    )
    assert attacker.claim().status_code == 410
    assert "auth.link.reuse" in _actions(migrated_engine, owner["user_id"])
    # Control: a wrong code is still the plain 401, not "already used".
    raw = normalise(started["code"])
    assert raw is not None
    wrong = raw[:4] + ("B" if raw[4] != "B" else "C") + raw[5:]
    assert NewDevice(client).redeem(wrong).status_code == 401


def test_concurrent_starts_leave_one_open_link(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime

    from jarvis_core.auth.service import Principal

    principal = Principal(
        user_id=uuid.UUID(owner["user_id"]),
        device_id=uuid.UUID(owner["device_id"]),
        session_id=uuid.uuid4(),
        authenticated_at=datetime.now(UTC),
    )
    settings = client.app.state.settings  # type: ignore[attr-defined]

    def one() -> None:
        with Session(migrated_engine) as db, db.begin():
            link.start(db, settings, principal)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in [pool.submit(one) for _ in range(4)]:
            future.result()
    with Session(migrated_engine) as db:
        open_ = db.scalars(
            select(DeviceLink).where(
                DeviceLink.owner_id == principal.user_id, DeviceLink.status == "open"
            )
        ).all()
    assert len(open_) == 1


def test_ended_links_are_purged_after_a_day(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    from sqlalchemy.orm import sessionmaker

    old = _start(client, owner["token"])
    fresh = _start(client, owner["token"])
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(DeviceLink)
            .where(DeviceLink.id == uuid.UUID(old["link_id"]))
            .values(expires_at=text("now() - interval '25 hours'"))
        )
    assert link.purge_ended(sessionmaker(migrated_engine)) >= 1
    with Session(migrated_engine) as db:
        assert db.get(DeviceLink, uuid.UUID(old["link_id"])) is None
        assert db.get(DeviceLink, uuid.UUID(fresh["link_id"])) is not None  # control


# Superscript two, Arabic-Indic and fullwidth digits (escaped: look-alikes).
@pytest.mark.parametrize(
    "typed",
    [
        chr(0xB2) * 6,
        "".join(map(chr, (0x664, 0x668, 0x662, 0x669, 0x661, 0x663))),
        "".join(chr(0xFF11 + i) for i in range(6)),
    ],
)
def test_non_ascii_digits_are_a_wrong_number_not_a_500(
    client: TestClient, owner: dict[str, Any], typed: str
) -> None:
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    r = _confirm(client, owner, started["link_id"], typed)
    assert r.status_code == 400 and r.json()["detail"] == "match_wrong"
    # Control: the right number still confirms.
    assert _confirm(client, owner, started["link_id"], phone.match).status_code == 204


# --- claim limits: per link, not per shared address (#239) -------------------------


def _small_limits(
    client: TestClient,
    n: int = 3,
    *,
    poll_global: int = 1000,
    ceiling: int = 1000,
    ceiling_global: int = 1000,
) -> None:
    """A fresh limiter whose claim budgets are ``n`` a minute, so the tests
    reach them quickly (the real ones are 40)."""
    limits = dict(LIMITS)
    limits[LINK_POLL] = Limit(per_ip=n, global_=poll_global, window_seconds=60)
    limits[LINK_CLAIM] = Limit(per_ip=n, global_=0, window_seconds=60)
    limits[LINK_CLAIM_CEILING] = Limit(
        per_ip=ceiling, global_=ceiling_global, window_seconds=60
    )
    client.app.state.rate_limiter = RateLimiter(limits)  # type: ignore[attr-defined]


def _stranger_claim(client: TestClient, link_id: str | None = None) -> int:
    """A claim from the same address for a link this client doesn't hold."""
    r = client.post(
        "/auth/link/claim",
        json={"link_id": link_id or str(uuid.uuid4())},
        headers={
            "DPoP": ClientKey().proof("POST", "http://testserver/auth/link/claim")
        },
    )
    return r.status_code


def test_a_flood_from_a_shared_address_does_not_block_a_waiting_claim(
    client: TestClient, owner: dict[str, Any]
) -> None:
    started = _start(client, owner["token"])
    phone = NewDevice(client)
    phone.up_to_waiting(started["code"])
    _small_limits(client)
    assert [_stranger_claim(client) for _ in range(3)] == [401] * 3
    assert _stranger_claim(client) == 429  # control: the address is spent
    assert phone.claim().status_code == 202  # the waiting device still polls


def test_each_link_has_its_own_claim_budget(
    client: TestClient, owner: dict[str, Any]
) -> None:
    first = NewDevice(client)
    first.up_to_waiting(_start(client, owner["token"])["code"])
    second = NewDevice(client, "Tablet")
    # Starting again cancels the first link; it still has its key and budget.
    second.up_to_waiting(_start(client, owner["token"])["code"])
    _small_limits(client)
    assert [first.claim().status_code for _ in range(3)] == [410] * 3
    assert first.claim().status_code == 429  # control: its own budget is spent
    assert second.claim().status_code == 202  # another link's isn't
    assert _stranger_claim(client) == 401  # nor is the address's


@pytest.mark.parametrize("how", ["another_key", "bad_proof"])
def test_a_live_link_without_its_key_counts_against_the_address(
    client: TestClient, owner: dict[str, Any], how: str
) -> None:
    """Knowing a link id isn't enough to use (or spend) its own budget."""
    phone = NewDevice(client)
    phone.up_to_waiting(_start(client, owner["token"])["code"])
    _small_limits(client)

    def attempt() -> int:
        if how == "another_key":
            return int(phone.claim(ClientKey()).status_code)
        r = client.post(
            "/auth/link/claim", json={"link_id": phone.link_id}, headers={"DPoP": "x"}
        )
        return r.status_code

    assert [attempt() for _ in range(3)] == [401] * 3
    assert attempt() == 429  # control: they spent the address's budget
    assert _stranger_claim(client) == 429
    assert phone.claim().status_code == 202  # not the link's


def test_the_poll_global_cap_does_not_block_a_waiting_claim(
    client: TestClient, owner: dict[str, Any]
) -> None:
    phone = NewDevice(client)
    phone.up_to_waiting(_start(client, owner["token"])["code"])
    _small_limits(client, poll_global=0)  # the address bucket's global is spent
    assert _stranger_claim(client) == 429  # control: it refuses everyone else
    assert phone.claim().status_code == 202


def test_an_expired_link_counts_against_the_address(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    phone = NewDevice(client)
    phone.up_to_waiting(_start(client, owner["token"])["code"])
    with migrated_engine.begin() as conn:
        conn.execute(
            update(DeviceLink)
            .where(DeviceLink.id == uuid.UUID(str(phone.link_id)))
            .values(expires_at=datetime(2000, 1, 1, tzinfo=UTC))
        )
    _small_limits(client)
    assert [phone.claim().status_code for _ in range(3)] == [410] * 3
    assert phone.claim().status_code == 429
    assert _stranger_claim(client) == 429  # control: it was the address's budget


def test_the_address_ceiling_refuses_before_any_lookup(
    client: TestClient, owner: dict[str, Any]
) -> None:
    phone = NewDevice(client)
    phone.up_to_waiting(_start(client, owner["token"])["code"])
    _small_limits(client, ceiling=2)
    assert phone.claim().status_code == 202
    assert _stranger_claim(client) == 401  # control: under the ceiling
    assert phone.claim().status_code == 429  # every claim from it counts
    assert _stranger_claim(client) == 429


def test_a_flood_of_unknown_ids_is_refused_before_any_database_read(
    client: TestClient,
) -> None:
    """Many addresses (here: the ceiling's global cap) sending random link
    ids: past the cap, a claim is refused without looking anything up."""
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    reads: list[str] = []

    def note(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        if "device_links" in statement:
            reads.append(statement)

    _small_limits(client, n=100, ceiling_global=2)
    event.listen(engine, "before_cursor_execute", note)
    try:
        assert [_stranger_claim(client) for _ in range(2)] == [401] * 2
        assert reads  # control: under the cap, the link is looked up
        reads.clear()
        assert [_stranger_claim(client) for _ in range(5)] == [429] * 5
        assert reads == []
    finally:
        event.remove(engine, "before_cursor_execute", note)


def test_a_link_that_expires_mid_window_drops_to_the_address(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    phone = NewDevice(client)
    phone.up_to_waiting(_start(client, owner["token"])["code"])
    _small_limits(client)
    assert [phone.claim().status_code for _ in range(2)] == [202] * 2  # per link
    assert _stranger_claim(client) == 401  # one of the address's three
    with migrated_engine.begin() as conn:
        conn.execute(
            update(DeviceLink)
            .where(DeviceLink.id == uuid.UUID(str(phone.link_id)))
            .values(expires_at=datetime(2000, 1, 1, tzinfo=UTC))
        )
    # Now its claims count against the address: two left there, not the
    # one left in the link's own budget.
    assert [phone.claim().status_code for _ in range(2)] == [410] * 2
    assert phone.claim().status_code == 429
    assert _stranger_claim(client) == 429


@pytest.mark.parametrize("cp", [0x2019, 0x2018, 0x02BC, 0x2013, 0x2014])
@pytest.mark.parametrize("where", ["leading", "trailing"])
def test_a_mapped_character_at_either_end_is_still_refused(
    client: TestClient, owner: dict[str, Any], cp: int, where: str
) -> None:
    """#528 review: mapping keeps the rule's anchors (a name starts with a
    letter or digit and ends with a letter, mark or digit)."""
    started = _start(client, owner["token"])
    mark = chr(cp)
    name = f"{mark}Phone" if where == "leading" else f"Phone{mark}"
    assert NewDevice(client, name).redeem(started["code"]).status_code == 422
    # Control: the same mark inside the name links.
    assert NewDevice(client, f"Ph{mark}one").redeem(started["code"]).status_code == 200
