"""Kill switch (issue #11): when on, the policy gate denies everything."""

from __future__ import annotations

import uuid

from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from jarvis_core import gate
from jarvis_core.app import create_app
from jarvis_core.db.models import User, UserSettings
from jarvis_core.settings import Settings
from jarvis_guardian.policy import Decision

ACTIONS = [
    ("agent:jarvis", "proposal.create", "email.draft"),
    ("agent:jarvis", "email.read", "inbox"),
    ("user:x", "settings.update", "settings"),
    ("executor", "email.draft.create", "draft:1"),
]


def _owner_session(client: TestClient) -> tuple[str, uuid.UUID]:
    auth = SoftAuthenticator()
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
            "credential": auth.register(ceremony["options"]),
        },
        headers=headers,
    ).json()
    return body["token"], uuid.UUID(body["user_id"])


def _decisions(engine: Engine, owner: uuid.UUID) -> set[Decision]:
    with Session(engine) as db:
        return {
            gate.check(db, owner_id=owner, actor=a, action=act, target=t).decision
            for a, act, t in ACTIONS
        }


def test_kill_switch_endpoint_denies_everything(
    client: TestClient, migrated_engine: Engine
) -> None:
    token, owner = _owner_session(client)
    auth = {"Authorization": f"Bearer {token}"}
    assert client.get("/settings", headers=auth).json()["kill_switch"] is False
    assert Decision.ALLOW in _decisions(migrated_engine, owner)

    r = client.put("/settings/kill-switch", json={"enabled": True}, headers=auth)
    assert r.status_code == 200
    assert r.json()["kill_switch"] is True
    assert _decisions(migrated_engine, owner) == {Decision.DENY}

    # The owner can still turn it off (the toggle isn't gated).
    r = client.put("/settings/kill-switch", json={"enabled": False}, headers=auth)
    assert r.json()["kill_switch"] is False
    assert Decision.ALLOW in _decisions(migrated_engine, owner)


def test_kill_switch_toggles_are_audited(
    client: TestClient, migrated_engine: Engine
) -> None:
    token, owner = _owner_session(client)
    auth = {"Authorization": f"Bearer {token}"}
    client.put("/settings/kill-switch", json={"enabled": True}, headers=auth)
    client.put("/settings/kill-switch", json={"enabled": False}, headers=auth)
    with migrated_engine.connect() as conn:
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE owner_id = :o ORDER BY seq"),
                {"o": owner},
            )
            .scalars()
            .all()
        )
    assert actions[-2:] == ["settings.kill_switch.on", "settings.kill_switch.off"]


def test_kill_switch_requires_auth(client: TestClient) -> None:
    r = client.put("/settings/kill-switch", json={"enabled": False})
    assert r.status_code == 401


def test_kill_switch_is_per_owner(db: Session) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    for uid, kill in ((a, True), (b, False)):
        db.add(User(id=uid, owner_id=uid, display_name="o"))
        db.flush()
        db.add(UserSettings(owner_id=uid, kill_switch=kill))
    db.flush()
    va = gate.check(
        db, owner_id=a, actor="agent:j", action="proposal.create", target="x"
    )
    vb = gate.check(
        db, owner_id=b, actor="agent:j", action="proposal.create", target="x"
    )
    assert va.decision is Decision.DENY
    assert vb.decision is Decision.ALLOW


def test_missing_settings_row_fails_closed(db: Session) -> None:
    v = gate.check(
        db, owner_id=uuid.uuid4(), actor="agent:j", action="proposal.create", target="x"
    )
    assert v.decision is Decision.DENY
    assert "kill switch" in v.reason


def test_get_settings_without_row_reads_kill_switch_on(
    app_settings: Settings, clean_accounts: None, migrated_engine: Engine
) -> None:
    """Review finding 8: a read must not create a row that fails open."""
    app = create_app(app_settings)
    with TestClient(app) as client:
        token, owner = _owner_session(client)
        with migrated_engine.begin() as conn:
            conn.execute(text("DELETE FROM settings WHERE owner_id = :o"), {"o": owner})
        r = client.get("/settings", headers={"Authorization": f"Bearer {token}"})
    app.state.engine.dispose()
    assert r.json()["kill_switch"] is True
    with migrated_engine.connect() as conn:
        rows = conn.execute(
            text("SELECT count(*) FROM settings WHERE owner_id = :o"), {"o": owner}
        ).scalar()
    assert rows == 0
    assert _decisions(migrated_engine, owner) == {Decision.DENY}
