"""Passkey auth, device-bound sessions, device revoke (issue #6)."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from sealed_check import is_envelope
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import Engine, text

from jarvis_core.app import create_app
from jarvis_core.settings import Settings

BOOT = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}


def _bootstrap(client: TestClient, auth: SoftAuthenticator) -> dict[str, Any]:
    r = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    )
    assert r.status_code == 200, r.text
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


def _login(client: TestClient, auth: SoftAuthenticator, **kw: Any) -> Any:
    ceremony = client.post("/auth/login/options").json()
    return client.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.assert_(ceremony["options"], **kw),
        },
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- bootstrap ----------------------------------------------------------------


def test_bootstrap_creates_owner_and_session(client: TestClient) -> None:
    session = _bootstrap(client, SoftAuthenticator())
    assert session["token"].startswith("jvs_")
    me = client.get("/auth/me", headers=_bearer(session["token"]))
    assert me.status_code == 200
    assert me.json()["display_name"] == "Owner"
    assert me.json()["assistant_name"] == "Jarvis"
    assert me.json()["device_id"] == session["device_id"]


def test_bootstrap_switches_memory_on_for_the_installs_owner(
    client: TestClient, migrated_engine: Engine
) -> None:
    """Owner decision D14 (Phase 13): memory is on for the account bootstrap
    makes, from that moment; every other account keeps the default (off)."""
    _bootstrap(client, SoftAuthenticator())
    with migrated_engine.connect() as conn:
        enabled, since = conn.execute(
            text(
                "SELECT s.enabled, s.enabled_at FROM memory_settings s "
                "JOIN users u ON u.id = s.owner_id"
            )
        ).one()
    assert enabled is True and since is not None


@pytest.mark.parametrize("headers", [{}, {"X-Bootstrap-Token": "wrong-token"}])
def test_bootstrap_requires_token(client: TestClient, headers: dict[str, str]) -> None:
    r = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=headers,
    )
    assert r.status_code == 401


def test_bootstrap_closed_after_first_owner(client: TestClient) -> None:
    _bootstrap(client, SoftAuthenticator())
    r = client.post(
        "/auth/register/options",
        json={"display_name": "Intruder", "device_name": "x"},
        headers=BOOT,
    )
    assert r.status_code == 401


def test_bootstrap_rejects_wrong_origin(client: TestClient) -> None:
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    ).json()
    cred = SoftAuthenticator().register(ceremony["options"], origin="https://evil.test")
    r = client.post(
        "/auth/register/verify",
        json={"challenge_id": ceremony["challenge_id"], "credential": cred},
        headers=BOOT,
    )
    assert r.status_code == 401


def test_bootstrap_requires_user_verification(client: TestClient) -> None:
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    ).json()
    cred = SoftAuthenticator(user_verified=False).register(ceremony["options"])
    r = client.post(
        "/auth/register/verify",
        json={"challenge_id": ceremony["challenge_id"], "credential": cred},
        headers=BOOT,
    )
    assert r.status_code == 401


def test_registration_challenge_single_use(client: TestClient) -> None:
    auth = SoftAuthenticator()
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    ).json()
    bad = SoftAuthenticator().register(ceremony["options"], origin="https://evil.test")
    body = {"challenge_id": ceremony["challenge_id"], "credential": bad}
    assert (
        client.post("/auth/register/verify", json=body, headers=BOOT).status_code == 401
    )
    # The failed attempt consumed the challenge; a valid response can't reuse it.
    body["credential"] = auth.register(ceremony["options"])
    assert (
        client.post("/auth/register/verify", json=body, headers=BOOT).status_code == 401
    )


# --- login --------------------------------------------------------------------


def test_login_with_passkey(client: TestClient) -> None:
    auth = SoftAuthenticator()
    first = _bootstrap(client, auth)
    r = _login(client, auth)
    assert r.status_code == 200, r.text
    second = r.json()
    assert second["token"] != first["token"]
    assert second["device_id"] == first["device_id"]
    assert client.get("/auth/me", headers=_bearer(second["token"])).status_code == 200


def test_login_unknown_credential(client: TestClient) -> None:
    _bootstrap(client, SoftAuthenticator())
    assert _login(client, SoftAuthenticator()).status_code == 401


def test_login_bad_signature(client: TestClient) -> None:
    auth = SoftAuthenticator()
    _bootstrap(client, auth)
    assert _login(client, auth, tamper_signature=True).status_code == 401


def test_login_wrong_origin(client: TestClient) -> None:
    auth = SoftAuthenticator()
    _bootstrap(client, auth)
    assert _login(client, auth, origin="https://phish.test").status_code == 401


def test_login_challenge_replay_rejected(client: TestClient) -> None:
    auth = SoftAuthenticator()
    _bootstrap(client, auth)
    ceremony = client.post("/auth/login/options").json()
    body = {
        "challenge_id": ceremony["challenge_id"],
        "credential": auth.assert_(ceremony["options"]),
    }
    assert client.post("/auth/login/verify", json=body).status_code == 200
    assert client.post("/auth/login/verify", json=body).status_code == 401


def test_login_sign_count_regression_rejected(client: TestClient) -> None:
    auth = SoftAuthenticator()
    _bootstrap(client, auth)
    assert _login(client, auth, bump=5).status_code == 200
    auth.sign_count = 1  # cloned authenticator replaying an old counter
    assert _login(client, auth).status_code == 401


def test_expired_challenge_rejected(
    client: TestClient, migrated_engine: Engine
) -> None:
    auth = SoftAuthenticator()
    _bootstrap(client, auth)
    ceremony = client.post("/auth/login/options").json()
    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE auth_challenges SET expires_at = now() - interval '1 second' "
                "WHERE id = :id"
            ),
            {"id": ceremony["challenge_id"]},
        )
    r = client.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.assert_(ceremony["options"]),
        },
    )
    assert r.status_code == 401


def test_failed_login_is_audited(client: TestClient, migrated_engine: Engine) -> None:
    auth = SoftAuthenticator()
    session = _bootstrap(client, auth)
    assert _login(client, auth, tamper_signature=True).status_code == 401
    with migrated_engine.connect() as conn:
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE owner_id = :o ORDER BY seq"),
                {"o": session["user_id"]},
            )
            .scalars()
            .all()
        )
    assert actions == ["auth.owner.bootstrap", "auth.login.failed"]


# --- sessions -----------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer jvs_not-a-real-token"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
)
def test_invalid_session_rejected(client: TestClient, headers: dict[str, str]) -> None:
    r = client.get("/auth/me", headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'DPoP algs="ES256"'


def test_logout_revokes_session(client: TestClient) -> None:
    token = _bootstrap(client, SoftAuthenticator())["token"]
    assert client.post("/auth/logout", headers=_bearer(token)).status_code == 204
    assert client.get("/auth/me", headers=_bearer(token)).status_code == 401


def test_expired_session_rejected(client: TestClient, migrated_engine: Engine) -> None:
    session = _bootstrap(client, SoftAuthenticator())
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE sessions SET expires_at = now() - interval '1 second'")
        )
    assert client.get("/auth/me", headers=_bearer(session["token"])).status_code == 401


def test_token_not_stored_in_plaintext(
    client: TestClient, migrated_engine: Engine
) -> None:
    token = _bootstrap(client, SoftAuthenticator())["token"]
    with migrated_engine.connect() as conn:
        dump = repr(conn.execute(text("SELECT * FROM sessions")).all())
        audit_dump = repr(conn.execute(text("SELECT * FROM audit_log")).all())
    # Positive control: the dumps hold the rows the token would be in.
    assert dump != "[]" and audit_dump != "[]"
    assert token not in dump
    assert token not in audit_dump


# --- devices ------------------------------------------------------------------


def _add_device(
    client: TestClient, token: str, auth: SoftAuthenticator, name: str = "Phone"
) -> Any:
    ceremony = client.post(
        "/auth/devices/options", json={"device_name": name}, headers=_bearer(token)
    ).json()
    return client.post(
        "/auth/devices/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.register(ceremony["options"]),
        },
        headers=_bearer(token),
    )


def test_add_and_list_devices(client: TestClient) -> None:
    token = _bootstrap(client, SoftAuthenticator())["token"]
    phone = SoftAuthenticator()
    r = _add_device(client, token, phone)
    assert r.status_code == 200, r.text
    devices = client.get("/auth/devices", headers=_bearer(token)).json()
    assert {d["name"] for d in devices} == {"Laptop", "Phone"}
    assert sum(d["current"] for d in devices) == 1
    assert _login(client, phone).status_code == 200


def test_same_credential_cannot_register_twice(client: TestClient) -> None:
    auth = SoftAuthenticator()
    token = _bootstrap(client, auth)["token"]
    assert _add_device(client, token, auth).status_code == 400


def test_revoke_device_ends_its_sessions(client: TestClient) -> None:
    laptop = SoftAuthenticator()
    laptop_token = _bootstrap(client, laptop)["token"]
    phone = SoftAuthenticator()
    phone_id = _add_device(client, laptop_token, phone).json()["id"]
    phone_token = _login(client, phone).json()["token"]
    assert client.get("/auth/me", headers=_bearer(phone_token)).status_code == 200

    r = client.delete(f"/auth/devices/{phone_id}", headers=_bearer(laptop_token))
    assert r.status_code == 204
    assert client.get("/auth/me", headers=_bearer(phone_token)).status_code == 401
    assert _login(client, phone).status_code == 401  # revoked device can't log in
    assert client.get("/auth/me", headers=_bearer(laptop_token)).status_code == 200


def test_revoke_current_device_signs_out(client: TestClient) -> None:
    session = _bootstrap(client, SoftAuthenticator())
    token = session["token"]
    _add_device(client, token, SoftAuthenticator())  # so it isn't the last one
    r = client.delete(f"/auth/devices/{session['device_id']}", headers=_bearer(token))
    assert r.status_code == 204
    assert client.get("/auth/me", headers=_bearer(token)).status_code == 401


def test_cannot_revoke_last_active_device(client: TestClient) -> None:
    session = _bootstrap(client, SoftAuthenticator())
    r = client.delete(
        f"/auth/devices/{session['device_id']}", headers=_bearer(session["token"])
    )
    assert r.status_code == 409
    assert r.json()["detail"] == "cannot_revoke_last_device"
    assert client.get("/auth/me", headers=_bearer(session["token"])).status_code == 200


# --- step-up --------------------------------------------------------------------


def _age_sessions(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE sessions SET authenticated_at = now() - interval '1 hour'")
        )


def _step_up(client: TestClient, token: str, auth: SoftAuthenticator, **kw: Any) -> Any:
    ceremony = client.post("/auth/step-up/options", headers=_bearer(token)).json()
    return client.post(
        "/auth/step-up/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.assert_(ceremony["options"], **kw),
        },
        headers=_bearer(token),
    )


def test_stale_session_needs_step_up_for_sensitive_actions(
    client: TestClient, migrated_engine: Engine
) -> None:
    laptop = SoftAuthenticator()
    session = _bootstrap(client, laptop)
    token = session["token"]
    phone_id = _add_device(client, token, SoftAuthenticator()).json()["id"]
    _age_sessions(migrated_engine)

    blocked = [
        client.post(
            "/auth/devices/options", json={"device_name": "x"}, headers=_bearer(token)
        ),
        client.delete(f"/auth/devices/{phone_id}", headers=_bearer(token)),
        client.put(
            "/settings/kill-switch", json={"enabled": False}, headers=_bearer(token)
        ),
    ]
    for r in blocked:
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == "step_up_required"
    # Turning the kill switch ON never needs step-up.
    r = client.put(
        "/settings/kill-switch", json={"enabled": True}, headers=_bearer(token)
    )
    assert r.status_code == 200

    assert _step_up(client, token, laptop).status_code == 204
    r = client.delete(f"/auth/devices/{phone_id}", headers=_bearer(token))
    assert r.status_code == 204
    r = client.put(
        "/settings/kill-switch", json={"enabled": False}, headers=_bearer(token)
    )
    assert r.status_code == 200


def test_step_up_rejects_another_owners_or_bad_assertion(
    client: TestClient, migrated_engine: Engine
) -> None:
    laptop = SoftAuthenticator()
    token = _bootstrap(client, laptop)["token"]
    _age_sessions(migrated_engine)
    assert _step_up(client, token, SoftAuthenticator()).status_code == 403
    assert _step_up(client, token, laptop, tamper_signature=True).status_code == 403
    r = client.post(
        "/auth/devices/options", json={"device_name": "x"}, headers=_bearer(token)
    )
    assert r.status_code == 403


def test_login_challenge_cap_evicts_instead_of_locking_out(
    app_settings: Settings, clean_accounts: None, migrated_engine: Engine
) -> None:
    """Round-2 review B1: a flood must not lock the owner out with 429s."""
    capped = app_settings.model_copy(update={"max_open_login_challenges": 10})
    app = create_app(capped)
    auth = SoftAuthenticator()
    with TestClient(app) as c:
        _bootstrap(c, auth)
        codes = [c.post("/auth/login/options").status_code for _ in range(25)]
        login = _login(c, auth)  # the owner can still log in after the flood
    app.state.engine.dispose()
    assert codes == [200] * 25
    assert login.status_code == 200
    with migrated_engine.connect() as conn:
        open_rows = conn.execute(
            text(
                "SELECT count(*) FROM auth_challenges "
                "WHERE owner_id IS NULL AND used_at IS NULL"
            )
        ).scalar()
    assert open_rows is not None and open_rows <= 10


def test_concurrent_revokes_cannot_remove_last_device(
    app_settings: Settings, clean_accounts: None
) -> None:
    """Round-2 review B6: two parallel revokes of a 2-device owner."""
    app = create_app(app_settings)
    with TestClient(app) as c:
        session = _bootstrap(c, SoftAuthenticator())
        token = session["token"]
        phone_id = _add_device(c, token, SoftAuthenticator()).json()["id"]
        targets = [session["device_id"], phone_id]
        results: list[int] = []
        barrier = threading.Barrier(2)

        def revoke(device_id: str) -> None:
            barrier.wait()
            r = c.delete(f"/auth/devices/{device_id}", headers=_bearer(token))
            results.append(r.status_code)

        threads = [threading.Thread(target=revoke, args=(d,)) for d in targets]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    app.state.engine.dispose()
    assert sorted(results) in ([204, 409], [401, 409], [204, 401])
    assert results.count(204) <= 1


def test_revoke_unknown_device_404(client: TestClient) -> None:
    token = _bootstrap(client, SoftAuthenticator())["token"]
    r = client.delete(
        "/auth/devices/00000000-0000-0000-0000-000000000001", headers=_bearer(token)
    )
    assert r.status_code == 404


def test_device_events_audited(client: TestClient, migrated_engine: Engine) -> None:
    laptop = SoftAuthenticator()
    session = _bootstrap(client, laptop)
    phone_id = _add_device(client, session["token"], SoftAuthenticator()).json()["id"]
    client.delete(f"/auth/devices/{phone_id}", headers=_bearer(session["token"]))
    with migrated_engine.connect() as conn:
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE owner_id = :o ORDER BY seq"),
                {"o": session["user_id"]},
            )
            .scalars()
            .all()
        )
    assert actions == ["auth.owner.bootstrap", "auth.device.add", "auth.device.revoke"]


def test_names_and_ceremony_state_are_sealed(
    client: TestClient, migrated_engine: Engine
) -> None:
    """ADR 0009: the owner's name, device names and the registration
    ceremony that holds them are ciphertext at rest, and the audit log
    names the device by id only."""
    r = client.post(
        "/auth/register/options",
        json={"display_name": "Plum Orchard", "device_name": "Plum Phone"},
        headers=BOOT,
    )
    assert r.status_code == 200, r.text
    with migrated_engine.connect() as conn:
        (pending,) = conn.execute(text("SELECT payload FROM auth_challenges")).scalars()
    assert is_envelope(pending)  # sealed, not plain (#511)
    auth = SoftAuthenticator()
    r = client.post(
        "/auth/register/verify",
        json={
            "challenge_id": r.json()["challenge_id"],
            "credential": auth.register(r.json()["options"]),
        },
        headers=BOOT,
    )
    assert r.status_code == 200, r.text
    assert (
        client.get("/auth/me", headers=_bearer(r.json()["token"])).json()[
            "display_name"
        ]
        == "Plum Orchard"
    )  # control: the app reads it back
    with migrated_engine.connect() as conn:
        name = conn.execute(text("SELECT display_name FROM users")).scalar_one()
        device = conn.execute(text("SELECT name FROM devices")).scalar_one()
        audit_dump = repr(
            conn.execute(text("SELECT target, details FROM audit_log")).all()
        )
    assert name.startswith("v1:") and device.startswith("v1:")
    assert "Plum" not in name + device + audit_dump
    assert "device:" in audit_dump  # control: the entry is there, by id
