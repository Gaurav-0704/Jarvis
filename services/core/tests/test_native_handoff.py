"""Native passkey ceremonies in the browser sheet (#263, ADR 0023).

The app (a session bound to its device key) starts a step-up or an approval;
the page (no session, only the one-time token) runs the passkey ceremony;
the app claims with the result code, its verifier and a proof from its key.
A link hand-off binds the pending link to the app's key; the page never sees
the link id. Every refusal is uniform and ends the hand-off.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, KEYS, ClientKey, SoftAuthenticator
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from jarvis_core import approvals
from jarvis_core.db.models import (
    Approval,
    AuthSession,
    Device,
    NativeHandoff,
    User,
    UserSettings,
)
from jarvis_core.settings import Settings

BOOT = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}
CLAIM = "http://testserver/auth/handoff/claim"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


class Owner:
    def __init__(self, body: dict[str, Any], passkey: SoftAuthenticator) -> None:
        self.token: str = body["token"]
        self.user_id: str = body["user_id"]
        self.passkey = passkey
        self.key: ClientKey = KEYS[self.token]  # the "app's" device key


@pytest.fixture
def owner(client: TestClient) -> Owner:
    passkey = SoftAuthenticator()
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Phone"},
        headers=BOOT,
    ).json()
    r = client.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": passkey.register(ceremony["options"]),
        },
        headers=BOOT,
    )
    assert r.status_code == 200, r.text
    return Owner(r.json(), passkey)


def _actions(engine: Engine, owner_id: str) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text("SELECT action FROM audit_log WHERE owner_id = :o ORDER BY seq"),
                {"o": owner_id},
            ).scalars()
        )


def _start(c: TestClient, o: Owner, kind: str, **extra: Any) -> tuple[str, str]:
    verifier, verifier_hash = _pkce()
    r = c.post(
        "/auth/handoff/start",
        json={"kind": kind, "verifier_hash": verifier_hash, **extra},
        headers=_bearer(o.token),
    )
    assert r.status_code == 200, r.text
    token: str = r.json()["token"]
    return token, verifier


def _page_ceremony(c: TestClient, o: Owner, token: str) -> Any:
    """What the page in the browser sheet does: options, then the owner's
    passkey, then verify. Returns the verify response."""
    r = c.post("/auth/handoff/options", json={"token": token})
    assert r.status_code == 200, r.text
    ceremony = r.json()
    return c.post(
        "/auth/handoff/verify",
        json={
            "token": token,
            "challenge_id": ceremony["challenge_id"],
            "credential": o.passkey.assert_(ceremony["options"]),
        },
    )


def _claim(c: TestClient, code: str, verifier: str, key: ClientKey) -> Any:
    return c.post(
        "/auth/handoff/claim",
        json={"result_code": code, "verifier": verifier},
        headers={"DPoP": key.proof("POST", CLAIM)},
    )


def _approval(engine: Engine, owner_id: str) -> str:
    with Session(engine) as db, db.begin():
        row = approvals.propose(
            db,
            owner_id=uuid.UUID(owner_id),
            actor="system:test",
            action="email.draft.create",
            payload={"to": "sam@example.com", "subject": "Hi", "body": "Thanks!"},
            summary="Gmail draft to sam@example.com",
            target="email:test",
            source_ref=None,
        )
        return str(row.id)


# --- step-up ---------------------------------------------------------------


def test_step_up_through_the_browser_sheet(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(AuthSession).values(
                authenticated_at=datetime.now(UTC) - timedelta(hours=2)
            )
        )
    token, verifier = _start(client, owner, "step_up")
    assert client.post("/auth/handoff/view", json={"token": token}).json() == {
        "kind": "step_up",
        "action": None,
        "summary": None,
        "risk": None,
        "payload": None,
    }
    r = _page_ceremony(client, owner, token)
    assert r.status_code == 200, r.text
    code = r.json()["result_code"]
    claimed = _claim(client, code, verifier, owner.key)
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["kind"] == "step_up"
    with Session(migrated_engine) as db:
        fresh = db.scalar(select(AuthSession.authenticated_at))
        assert fresh is not None and fresh > datetime.now(UTC) - timedelta(minutes=1)
        # Nothing secret is stored: only hashes.
        row = db.scalars(select(NativeHandoff)).one()
        assert row.status == "claimed"
        assert token.encode() not in (row.token_hash or b"")
        assert verifier not in row.verifier_hash
    actions = _actions(migrated_engine, owner.user_id)
    for action in (
        "auth.handoff.start",
        "auth.step_up",
        "auth.handoff.done",
        "auth.handoff.claim",
    ):
        assert action in actions


def test_a_hand_off_works_once(client: TestClient, owner: Owner) -> None:
    token, verifier = _start(client, owner, "step_up")
    code = _page_ceremony(client, owner, token).json()["result_code"]
    assert _claim(client, code, verifier, owner.key).status_code == 200
    # The token is spent for the page, the code for the app.
    assert (
        client.post("/auth/handoff/options", json={"token": token}).status_code == 410
    )
    assert _claim(client, code, verifier, owner.key).status_code == 410


@pytest.mark.parametrize("wrong", ["key", "verifier"])
def test_a_caught_result_code_is_useless_and_ends_the_hand_off(
    client: TestClient, owner: Owner, migrated_engine: Engine, wrong: str
) -> None:
    """Another app catching the redirect has neither the verifier nor the key."""
    token, verifier = _start(client, owner, "step_up")
    code = _page_ceremony(client, owner, token).json()["result_code"]
    if wrong == "key":
        r = _claim(client, code, verifier, ClientKey())
    else:
        r = _claim(client, code, _pkce()[0], owner.key)
    assert r.status_code == 410
    assert r.json()["detail"] == "handoff_ended"
    # Even the real app can't claim it now (positive control: it could before).
    assert _claim(client, code, verifier, owner.key).status_code == 410
    assert "auth.handoff.refused" in _actions(migrated_engine, owner.user_id)


def test_a_replayed_claim_proof_ends_the_hand_off(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    """A proof already spent can't be used to claim; the hand-off ends rather
    than staying open for another try."""
    first, first_verifier = _start(client, owner, "step_up")
    first_code = _page_ceremony(client, owner, first).json()["result_code"]
    second, second_verifier = _start(client, owner, "step_up")
    second_code = _page_ceremony(client, owner, second).json()["result_code"]
    proof = owner.key.proof("POST", CLAIM)

    def claim_with(code: str, verifier: str, dpop: str) -> Any:
        return client.post(
            "/auth/handoff/claim",
            json={"result_code": code, "verifier": verifier},
            headers={"DPoP": dpop},
        )

    assert claim_with(first_code, first_verifier, proof).status_code == 200
    r = claim_with(second_code, second_verifier, proof)  # the same proof again
    assert r.status_code == 410
    # Ended: even a fresh proof from the real app can't claim it now.
    assert _claim(client, second_code, second_verifier, owner.key).status_code == 410
    with Session(migrated_engine) as db:
        status = db.scalar(
            select(NativeHandoff.status).where(
                NativeHandoff.result_hash
                == hashlib.sha256(second_code.encode()).digest()
            )
        )
    assert status == "failed"
    assert "auth.handoff.refused" in _actions(migrated_engine, owner.user_id)


def test_an_expired_hand_off_is_refused(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    token, _ = _start(client, owner, "step_up")
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(NativeHandoff).values(expires_at=datetime.now(UTC) - timedelta(1))
        )
    assert client.post("/auth/handoff/view", json={"token": token}).status_code == 410
    assert (
        client.post("/auth/handoff/options", json={"token": token}).status_code == 410
    )


def test_starting_needs_a_session(client: TestClient) -> None:
    _, verifier_hash = _pkce()
    r = client.post(
        "/auth/handoff/start", json={"kind": "step_up", "verifier_hash": verifier_hash}
    )
    assert r.status_code == 401


def test_there_is_no_sign_in_hand_off(client: TestClient, owner: Owner) -> None:
    """A sign-in started with an attacker's key and finished by the owner's
    passkey would give the attacker a session: the kind doesn't exist."""
    _, verifier_hash = _pkce()
    r = client.post(
        "/auth/handoff/start",
        json={"kind": "sign_in", "verifier_hash": verifier_hash},
        headers=_bearer(owner.token),
    )
    assert r.status_code == 422


def test_a_revoked_app_session_ends_the_hand_off(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    token, _ = _start(client, owner, "step_up")
    with Session(migrated_engine) as db, db.begin():
        db.execute(update(AuthSession).values(revoked_at=datetime.now(UTC)))
    assert (
        client.post("/auth/handoff/options", json={"token": token}).status_code == 410
    )


def test_a_wrong_passkey_fails_the_hand_off(client: TestClient, owner: Owner) -> None:
    token, _ = _start(client, owner, "step_up")
    ceremony = client.post("/auth/handoff/options", json={"token": token}).json()
    r = client.post(
        "/auth/handoff/verify",
        json={
            "token": token,
            "challenge_id": ceremony["challenge_id"],
            "credential": SoftAuthenticator().assert_(ceremony["options"]),
        },
    )
    assert r.status_code == 401
    # Single use: the hand-off is over.
    assert (
        client.post("/auth/handoff/options", json={"token": token}).status_code == 410
    )


# --- approve ---------------------------------------------------------------


def test_approve_through_the_browser_sheet(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    approval_id = _approval(migrated_engine, owner.user_id)
    token, verifier = _start(client, owner, "approve", approval_id=approval_id)
    view = client.post("/auth/handoff/view", json={"token": token}).json()
    assert view["kind"] == "approve" and view["action"] == "email.draft.create"
    assert view["payload"]["to"] == "sam@example.com"
    r = _page_ceremony(client, owner, token)
    assert r.status_code == 200, r.text
    claimed = _claim(client, r.json()["result_code"], verifier, owner.key)
    assert claimed.json() == {
        "kind": "approve",
        "link_id": None,
        "match": None,
        "approval_id": approval_id,
    }
    with Session(migrated_engine) as db:
        row = db.get(Approval, uuid.UUID(approval_id))
        assert row is not None and row.status == "approved"
        # The same signed format the executor checks (ADR 0022).
        assert row.assertion is not None


def test_a_changed_proposal_is_refused(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    approval_id = _approval(migrated_engine, owner.user_id)
    token, _ = _start(client, owner, "approve", approval_id=approval_id)
    ceremony = client.post("/auth/handoff/options", json={"token": token}).json()
    with Session(migrated_engine) as db, db.begin():
        row = db.get(Approval, uuid.UUID(approval_id))
        assert row is not None and row.payload is not None
        # Edited after the prompt opened (sealed column: set through the ORM).
        row.payload = row.payload.replace("sam@example.com", "eve@example.com")
    r = client.post(
        "/auth/handoff/verify",
        json={
            "token": token,
            "challenge_id": ceremony["challenge_id"],
            "credential": owner.passkey.assert_(ceremony["options"]),
        },
    )
    assert r.status_code == 400 and r.json()["detail"] == "payload_changed"
    with Session(migrated_engine) as db:
        row = db.get(Approval, uuid.UUID(approval_id))
        assert row is not None and row.status == "pending"


def test_another_owners_approval_cant_be_started(
    client: TestClient, owner: Owner, migrated_engine: Engine, app_settings: Settings
) -> None:
    with Session(migrated_engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Other"))
        db.flush()
        db.add(UserSettings(owner_id=uid))
        db.add(
            Device(
                owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
            )
        )
    other_approval = _approval(migrated_engine, str(uid))
    _, verifier_hash = _pkce()
    r = client.post(
        "/auth/handoff/start",
        json={
            "kind": "approve",
            "verifier_hash": verifier_hash,
            "approval_id": other_approval,
        },
        headers=_bearer(owner.token),
    )
    assert r.status_code == 404


# --- link ------------------------------------------------------------------


def test_linking_a_native_app_binds_the_apps_key(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    started = client.post("/auth/links", headers=_bearer(owner.token)).json()
    app_key = ClientKey()  # the new phone app's device key
    browser_key = ClientKey()  # the browser sheet has a key of its own
    passkey = SoftAuthenticator()
    verifier, verifier_hash = _pkce()
    # The page in the browser sheet: redeem, then the hand-off verify.
    ceremony = client.post(
        "/auth/link/options", json={"code": started["code"], "device_name": "iPhone"}
    ).json()
    r = client.post(
        "/auth/handoff/link/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": passkey.register(ceremony["options"]),
            "jkt": app_key.jkt,
            "verifier_hash": verifier_hash,
        },
        headers={"DPoP": browser_key.proof("POST", "http://testserver/x")},
    )
    assert r.status_code == 200, r.text
    # The page learns only the result code: no link id, no match number.
    assert set(r.json()) == {"result_code"}
    claimed = _claim(client, r.json()["result_code"], verifier, app_key)
    assert claimed.status_code == 200, claimed.text
    link_id, match = claimed.json()["link_id"], claimed.json()["match"]
    assert link_id == started["link_id"] and len(match) == 6
    # The owner types the number shown on the phone, on the signed-in device.
    r = client.post(
        f"/auth/links/{link_id}/confirm",
        json={"match": match},
        headers=_bearer(owner.token),
    )
    assert r.status_code == 204, r.text

    def link_claim(key: ClientKey) -> Any:
        return client.post(
            "/auth/link/claim",
            json={"link_id": link_id},
            headers={"DPoP": key.proof("POST", "http://testserver/auth/link/claim")},
        )

    # The browser's key can't take the session; the app's key can, once.
    assert link_claim(browser_key).status_code == 401
    session = link_claim(app_key)
    assert session.status_code == 200, session.text
    with Session(migrated_engine) as db:
        bound = db.scalar(
            select(AuthSession.jkt).where(
                AuthSession.token_hash.isnot(None), AuthSession.jkt == app_key.jkt
            )
        )
        assert bound == app_key.jkt


@pytest.mark.parametrize("wrong", ["key", "verifier"])
def test_a_caught_link_result_code_gives_no_link_and_ends_the_hand_off(
    client: TestClient, owner: Owner, migrated_engine: Engine, wrong: str
) -> None:
    """For a link the claim hands over the link id and match number, so a
    caught code without the app's verifier and key must get neither."""
    started = client.post("/auth/links", headers=_bearer(owner.token)).json()
    app_key = ClientKey()
    verifier, verifier_hash = _pkce()
    ceremony = client.post(
        "/auth/link/options", json={"code": started["code"], "device_name": "iPhone"}
    ).json()
    r = client.post(
        "/auth/handoff/link/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": SoftAuthenticator().register(ceremony["options"]),
            "jkt": app_key.jkt,
            "verifier_hash": verifier_hash,
        },
    )
    assert r.status_code == 200, r.text
    code = r.json()["result_code"]
    if wrong == "key":
        caught = _claim(client, code, verifier, ClientKey())
    else:
        caught = _claim(client, code, _pkce()[0], app_key)
    assert caught.status_code == 410
    assert set(caught.json()) == {"detail"}  # no link id, no match number
    # Ended: the real app can't claim it now (it could before, see above).
    assert _claim(client, code, verifier, app_key).status_code == 410
    assert "auth.handoff.refused" in _actions(migrated_engine, owner.user_id)


def test_a_link_hand_off_needs_a_real_key_thumbprint(
    client: TestClient, owner: Owner
) -> None:
    started = client.post("/auth/links", headers=_bearer(owner.token)).json()
    ceremony = client.post(
        "/auth/link/options", json={"code": started["code"], "device_name": "iPhone"}
    ).json()
    _, verifier_hash = _pkce()
    r = client.post(
        "/auth/handoff/link/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": SoftAuthenticator().register(ceremony["options"]),
            "jkt": "not a thumbprint",
            "verifier_hash": verifier_hash,
        },
    )
    assert r.status_code == 422


def test_hand_offs_are_purged_a_day_after_expiry(
    client: TestClient, owner: Owner, migrated_engine: Engine
) -> None:
    from sqlalchemy.orm import sessionmaker

    from jarvis_core.auth import handoff

    _start(client, owner, "step_up")
    with Session(migrated_engine) as db, db.begin():
        db.execute(
            update(NativeHandoff).values(
                expires_at=datetime.now(UTC) - timedelta(days=2)
            )
        )
    assert handoff.purge_ended(sessionmaker(bind=migrated_engine)) == 1
    with Session(migrated_engine) as db:
        assert db.scalar(select(NativeHandoff.id)) is None
