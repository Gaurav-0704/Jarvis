"""Keep me signed in on this device (#397, ADR 0041).

A kept session has the kept idle limit (at most, and by default, the whole
7 days) instead of 48 hours; its expiry stays absolute, 7 days at most.
Sign-out, revoke, the kill switch, stop-all and recovery end it at once; the
token alone (without its key) is refused; approvals and
sensitive settings still need a passkey. Each refusal has a control.
"""

from __future__ import annotations

import uuid
from typing import Any

from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, ClientKey, SoftAuthenticator
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from jarvis_core import approvals

BOOT = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}


def _bootstrap(client: TestClient, auth: SoftAuthenticator) -> dict[str, Any]:
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    ).json()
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


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _add_phone(client: TestClient, laptop_token: str) -> SoftAuthenticator:
    phone = SoftAuthenticator()
    ceremony = client.post(
        "/auth/devices/options",
        json={"device_name": "iPhone"},
        headers=_bearer(laptop_token),
    ).json()
    r = client.post(
        "/auth/devices/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": phone.register(ceremony["options"]),
        },
        headers=_bearer(laptop_token),
    )
    assert r.status_code == 200, r.text
    return phone


def _login(client: TestClient, auth: SoftAuthenticator, *, keep: bool) -> Any:
    ceremony = client.post("/auth/login/options").json()
    r = client.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.assert_(ceremony["options"]),
            "keep": keep,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _me(client: TestClient, token: str) -> Any:
    return client.get("/auth/me", headers=_bearer(token))


def _two_sessions(client: TestClient) -> tuple[str, str, str]:
    """The laptop's (from setup), then the phone's kept and unkept ones."""
    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    phone = _add_phone(client, laptop)
    kept = _login(client, phone, keep=True)
    assert kept["kept"] is True
    plain = _login(client, phone, keep=False)
    assert plain["kept"] is False
    return laptop, kept["token"], plain["token"]


def test_keep_is_a_choice_and_me_says_so(client: TestClient) -> None:
    _, kept, plain = _two_sessions(client)
    assert _me(client, kept).json()["kept"] is True
    assert _me(client, plain).json()["kept"] is False


def test_setup_can_keep_and_the_audit_says_so(
    client: TestClient, migrated_engine: Engine
) -> None:
    auth = SoftAuthenticator()
    ceremony = client.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "iPhone"},
        headers=BOOT,
    ).json()
    r = client.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.register(ceremony["options"]),
            "keep": True,
        },
        headers=BOOT,
    )
    assert r.status_code == 200, r.text
    assert r.json()["kept"] is True
    with migrated_engine.connect() as conn:
        details = conn.execute(
            text(
                "SELECT details FROM audit_log WHERE owner_id = :o"
                " AND action = 'auth.owner.bootstrap'"
            ),
            {"o": r.json()["user_id"]},
        ).scalar_one()
    assert details == {"kept": True, "memory": True}  # D14: memory on (#662)


def test_a_kept_session_outlasts_the_idle_limit(
    client: TestClient, migrated_engine: Engine
) -> None:
    """Unused for 3 days: the kept session still works, the other doesn't."""
    _, kept, plain = _two_sessions(client)
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE sessions SET last_seen_at = now() - interval '72 hours'")
        )
    assert _me(client, kept).status_code == 200
    assert _me(client, plain).status_code == 401  # control: 48 hours idle


def test_a_kept_session_ends_at_7_days(
    client: TestClient, migrated_engine: Engine
) -> None:
    """Absolute: used every day, it still ends at its expiry."""
    _, kept, _ = _two_sessions(client)
    assert _me(client, kept).status_code == 200
    with migrated_engine.begin() as conn:
        expiry = conn.execute(
            text("SELECT expires_at - created_at FROM sessions WHERE kept")
        ).scalar_one()
        assert expiry.days == 7
        conn.execute(
            text(
                "UPDATE sessions SET expires_at = now() - interval '1 second',"
                " last_seen_at = now() WHERE kept"
            )
        )
    assert _me(client, kept).status_code == 401


def test_a_kept_session_is_never_extended_by_use(
    client: TestClient, migrated_engine: Engine
) -> None:
    _, kept, _ = _two_sessions(client)
    with migrated_engine.begin() as conn:
        before = conn.execute(
            text("SELECT expires_at FROM sessions WHERE kept")
        ).scalar_one()
    for _ in range(3):
        assert _me(client, kept).status_code == 200
    with migrated_engine.begin() as conn:
        after = conn.execute(
            text("SELECT expires_at FROM sessions WHERE kept")
        ).scalar_one()
    assert after == before


def test_revoking_the_device_ends_a_kept_session_at_once(client: TestClient) -> None:
    laptop, kept, _ = _two_sessions(client)
    assert _me(client, kept).status_code == 200
    phone_id = _me(client, kept).json()["device_id"]
    r = client.delete(f"/auth/devices/{phone_id}", headers=_bearer(laptop))
    assert r.status_code == 204
    assert _me(client, kept).status_code == 401
    assert _me(client, laptop).status_code == 200  # control


def test_sign_out_ends_a_kept_session(client: TestClient) -> None:
    _, kept, plain = _two_sessions(client)
    assert client.post("/auth/logout", headers=_bearer(kept)).status_code == 204
    assert _me(client, kept).status_code == 401
    assert _me(client, plain).status_code == 200  # control: only that session


def test_the_kill_switch_ends_kept_sessions_and_unkeeps_the_callers(
    client: TestClient, migrated_engine: Engine
) -> None:
    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    phone = _add_phone(client, laptop)
    phone_kept = _login(client, phone, keep=True)["token"]
    phone_plain = _login(client, phone, keep=False)["token"]
    caller = _login(client, phone, keep=True)["token"]
    r = client.put(
        "/settings/kill-switch", json={"enabled": True}, headers=_bearer(caller)
    )
    assert r.status_code == 200, r.text
    assert _me(client, phone_kept).status_code == 401
    me = _me(client, caller)
    assert me.status_code == 200 and me.json()["kept"] is False
    assert _me(client, phone_plain).status_code == 200  # control: not kept
    assert _me(client, laptop).status_code == 200
    owner_id = _me(client, laptop).json()["user_id"]
    with migrated_engine.begin() as conn:
        details = conn.execute(
            text(
                "SELECT details FROM audit_log WHERE owner_id = :o"
                " AND action = 'auth.sessions.revoked' ORDER BY seq DESC LIMIT 1"
            ),
            {"o": owner_id},
        ).scalar_one()
    assert details == {"reason": "kill_switch", "count": 1}


def test_a_kept_token_without_its_key_is_refused(client: TestClient) -> None:
    _, kept, _ = _two_sessions(client)
    url = "http://testserver/auth/me"
    thief = ClientKey().proof("GET", url, kept)
    r = client.get("/auth/me", headers={**_bearer(kept), "DPoP": thief})
    assert r.status_code == 401
    assert _me(client, kept).status_code == 200  # control: with its own key


def test_a_kept_session_still_steps_up_and_signs_each_approval(
    client: TestClient, migrated_engine: Engine
) -> None:
    """Being signed in isn't consent: sensitive settings need a recent
    passkey check, and an approval needs a passkey signature over it."""
    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    phone = _add_phone(client, laptop)
    session = _login(client, phone, keep=True)
    token = session["token"]
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE sessions SET authenticated_at = now() - interval '1 hour'")
        )
    r = client.put(
        "/settings/kill-switch", json={"enabled": False}, headers=_bearer(token)
    )
    assert (r.status_code, r.json()["detail"]) == (403, "step_up_required")

    with Session(migrated_engine) as db, db.begin():
        approval_id = approvals.propose(
            db,
            owner_id=uuid.UUID(session["user_id"]),
            actor="agent:jarvis",
            action="calendar.event.create",
            payload={
                "title": "Dentist",
                "start": "2026-12-08T15:00:00+00:00",
                "end": "2026-12-08T16:00:00+00:00",
                "time_zone": "UTC",
            },
            summary="Dentist",
            target="Assistant calendar",
            source_ref=None,
        ).id
    options = client.post(
        f"/approvals/{approval_id}/approve/options", headers=_bearer(token)
    )
    assert options.status_code == 200
    body = options.json()
    # No passkey assertion, no approval, even on a kept session.
    r = client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={"challenge_id": body["challenge_id"], "credential": {}},
        headers=_bearer(token),
    )
    assert r.status_code >= 400
    shown = client.get(f"/approvals/{approval_id}", headers=_bearer(token)).json()
    assert shown["status"] == "pending"
    # Control: the passkey signs it.
    fresh = client.post(
        f"/approvals/{approval_id}/approve/options", headers=_bearer(token)
    ).json()
    r = client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": fresh["challenge_id"],
            "credential": phone.assert_(fresh["options"]),
        },
        headers=_bearer(token),
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"


def test_recovery_never_keeps() -> None:
    """``keep`` is not read on recovery: its body model has no such field."""
    import inspect

    from jarvis_core.auth import routes

    assert "keep" in routes.KeepVerifyIn.model_fields
    params = inspect.signature(routes.recover_verify, eval_str=True).parameters
    assert "keep" not in params["body"].annotation.model_fields


# --- review follow-ups -------------------------------------------------------------


def _other_owners_kept_session(engine: Engine, settings: Any) -> uuid.UUID:
    """A kept session of a second owner (bootstrap works only once)."""
    import os

    from jarvis_core.auth.service import _issue_session
    from jarvis_core.db.models import Device, User

    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Other"))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        _issue_session(db, settings, device, jkt="other-key", kept=True)
    return uid


def _live_kept(engine: Engine, owner_id: uuid.UUID) -> int:
    with engine.begin() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT count(*) FROM sessions WHERE owner_id = :o"
                    " AND kept AND revoked_at IS NULL"
                ),
                {"o": owner_id},
            ).scalar_one()
        )


def _last_revoke_details(engine: Engine, owner_id: str) -> Any:
    with engine.begin() as conn:
        return conn.execute(
            text(
                "SELECT details FROM audit_log WHERE owner_id = :o"
                " AND action = 'auth.sessions.revoked' ORDER BY seq DESC LIMIT 1"
            ),
            {"o": owner_id},
        ).scalar_one()


def test_stop_all_outbound_ends_kept_sessions(
    client: TestClient, migrated_engine: Engine
) -> None:
    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    phone = _add_phone(client, laptop)
    phone_kept = _login(client, phone, keep=True)["token"]
    phone_plain = _login(client, phone, keep=False)["token"]
    other = _other_owners_kept_session(
        migrated_engine,
        client.app.state.settings,  # type: ignore[attr-defined]
    )
    r = client.put(
        "/settings/outbound", json={"stopped": True}, headers=_bearer(laptop)
    )
    assert r.status_code == 200, r.text
    assert _me(client, phone_kept).status_code == 401
    assert _me(client, phone_plain).status_code == 200  # control: not kept
    assert _me(client, laptop).status_code == 200
    assert _live_kept(migrated_engine, other) == 1  # control: another owner
    owner_id = _me(client, laptop).json()["user_id"]
    assert _last_revoke_details(migrated_engine, owner_id) == {
        "reason": "outbound_stopped",
        "count": 1,
    }


def test_the_kill_switch_spares_another_owners_kept_sessions(
    client: TestClient, migrated_engine: Engine
) -> None:
    laptop, kept, _ = _two_sessions(client)
    other = _other_owners_kept_session(
        migrated_engine,
        client.app.state.settings,  # type: ignore[attr-defined]
    )
    r = client.put(
        "/settings/kill-switch", json={"enabled": True}, headers=_bearer(laptop)
    )
    assert r.status_code == 200, r.text
    assert _me(client, kept).status_code == 401
    assert _live_kept(migrated_engine, other) == 1


def test_a_second_press_ends_sessions_kept_since_the_first(
    client: TestClient, migrated_engine: Engine
) -> None:
    """Pressing it again (it is already on) still ends kept sessions: a
    phone signed in after the first press is not spared."""
    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    phone = _add_phone(client, laptop)
    on = {"enabled": True}
    assert (
        client.put("/settings/kill-switch", json=on, headers=_bearer(laptop))
    ).status_code == 200
    later = _login(client, phone, keep=True)["token"]
    assert _me(client, later).status_code == 200
    assert (
        client.put("/settings/kill-switch", json=on, headers=_bearer(laptop))
    ).status_code == 200
    assert _me(client, later).status_code == 401
    assert _me(client, laptop).status_code == 200  # control: the caller


def test_a_kept_session_is_7_days_even_with_a_longer_ttl(
    client: TestClient, migrated_engine: Engine
) -> None:
    from jarvis_core.auth.service import _issue_session
    from jarvis_core.db.models import Device

    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    device_id = _me(client, laptop).json()["device_id"]
    long_ttl = client.app.state.settings.model_copy(  # type: ignore[attr-defined]
        update={"session_ttl_hours": 24 * 30}
    )
    with Session(migrated_engine) as db, db.begin():
        device = db.get(Device, uuid.UUID(device_id))
        assert device is not None
        kept = _issue_session(db, long_ttl, device, jkt="k1", kept=True)
        plain = _issue_session(db, long_ttl, device, jkt="k2", kept=False)
    assert (kept.expires_at - plain.expires_at).days < -20
    with migrated_engine.begin() as conn:
        span = conn.execute(
            text("SELECT expires_at - created_at FROM sessions WHERE kept")
        ).scalar_one()
    assert span.days == 7 and span.seconds < 60


def test_the_kept_idle_limit_is_at_most_7_days() -> None:
    import pytest
    from pydantic import ValidationError

    from jarvis_core.settings import Environment, Settings

    assert Settings(environment=Environment.TEST, session_kept_idle_hours=168)
    with pytest.raises(ValidationError):
        Settings(environment=Environment.TEST, session_kept_idle_hours=169)


def test_recovery_ignores_keep_and_ends_kept_sessions(
    client: TestClient,
) -> None:
    laptop = _bootstrap(client, SoftAuthenticator())["token"]
    phone = _add_phone(client, laptop)
    kept = _login(client, phone, keep=True)["token"]
    codes = client.post("/auth/recovery-codes", headers=_bearer(laptop))
    assert codes.status_code == 200, codes.text
    code = codes.json()["codes"][0]
    ceremony = client.post(
        "/auth/recover/options", json={"code": code, "device_name": "New phone"}
    ).json()
    r = client.post(
        "/auth/recover/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": SoftAuthenticator().register(ceremony["options"]),
            "keep": True,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["kept"] is False
    assert _me(client, r.json()["token"]).json()["kept"] is False
    assert _me(client, kept).status_code == 401
