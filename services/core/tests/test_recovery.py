"""One-time recovery codes (#16): issue, redeem, recover, and what never leaks."""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator, issue_session
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.auth import recovery
from jarvis_core.auth.recovery import CODE_COUNT, normalise
from jarvis_core.db.models import (
    AuditLogEntry,
    Device,
    RecoveryCode,
    User,
    UserSettings,
)
from jarvis_core.settings import Settings

BOOT = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _bootstrap(c: TestClient, auth: SoftAuthenticator) -> dict[str, Any]:
    r = c.post(
        "/auth/register/options",
        json={"display_name": "Owner", "device_name": "Laptop"},
        headers=BOOT,
    )
    ceremony = r.json()
    r = c.post(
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


def _issue(c: TestClient, token: str) -> list[str]:
    r = c.post("/auth/recovery-codes", headers=_bearer(token))
    assert r.status_code == 200, r.text
    assert r.headers["Cache-Control"] == "no-store"
    codes: list[str] = r.json()["codes"]
    return codes


def _recover(
    c: TestClient, code: str, auth: SoftAuthenticator, **kw: Any
) -> tuple[int, Any]:
    r = c.post("/auth/recover/options", json={"code": code, "device_name": "New phone"})
    if r.status_code != 200:
        return r.status_code, r.json()
    ceremony = r.json()
    credential = auth.register(ceremony["options"])
    if kw.get("break_credential"):
        credential["response"]["clientDataJSON"] = credential["response"][
            "attestationObject"
        ][:20]
    r = c.post(
        "/auth/recover/verify",
        json={"challenge_id": ceremony["challenge_id"], "credential": credential},
    )
    return r.status_code, r.json()


@pytest.fixture
def owner(client: TestClient) -> dict[str, Any]:
    return _bootstrap(client, SoftAuthenticator())


def _second_owner(
    engine: Engine, settings: Settings
) -> tuple[uuid.UUID, dict[str, str]]:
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
    return uid, {"Authorization": f"Bearer {token}"}


def _actions(engine: Engine, owner_id: str) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                text("SELECT action FROM audit_log WHERE owner_id = :o ORDER BY seq"),
                {"o": owner_id},
            ).scalars()
        )


# --- issue ------------------------------------------------------------------------


def test_issue_ten_codes_shown_once_and_stored_hashed(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    status = client.get("/auth/recovery-codes", headers=_bearer(owner["token"]))
    assert status.json() == {"remaining": 0, "created_at": None}
    codes = _issue(client, owner["token"])
    assert len(codes) == CODE_COUNT == len(set(codes))
    assert all(normalise(c) is not None for c in codes)
    status = client.get("/auth/recovery-codes", headers=_bearer(owner["token"]))
    assert status.json()["remaining"] == CODE_COUNT
    assert "codes" not in status.json()
    with migrated_engine.connect() as conn:
        dump = " ".join(
            str(row)
            for table in ("recovery_codes", "audit_log", "auth_challenges")
            for row in conn.execute(text(f"SELECT * FROM {table}"))  # noqa: S608
        )
    for code in codes:
        raw = normalise(code)
        assert raw is not None
        assert code not in dump and raw not in dump and raw[6:] not in dump
    assert "auth.recovery_codes.issue" in _actions(migrated_engine, owner["user_id"])


def test_issue_needs_step_up(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    with migrated_engine.begin() as conn:
        conn.execute(
            text("UPDATE sessions SET authenticated_at = now() - interval '1 day'")
        )
    r = client.post("/auth/recovery-codes", headers=_bearer(owner["token"]))
    assert r.status_code == 403 and r.json()["detail"] == "step_up_required"
    with migrated_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM recovery_codes")).scalar() == 0


def test_recovery_code_routes_need_a_session(client: TestClient) -> None:
    assert client.get("/auth/recovery-codes").status_code == 401
    assert client.post("/auth/recovery-codes").status_code == 401


def test_new_set_replaces_the_old_one(
    client: TestClient, owner: dict[str, Any]
) -> None:
    old = _issue(client, owner["token"])
    _issue(client, owner["token"])
    status, _ = _recover(client, old[0], SoftAuthenticator())
    assert status == 401


# --- recover --------------------------------------------------------------------------


def test_recover_signs_in_with_a_new_passkey_and_ends_old_sessions(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    codes = _issue(client, owner["token"])
    phone = SoftAuthenticator()
    status, session = _recover(client, codes[3].lower().replace("-", " "), phone)
    assert status == 200, session
    # The old session (on the lost device) is revoked; the new one works.
    assert client.get("/auth/me", headers=_bearer(owner["token"])).status_code == 401
    me = client.get("/auth/me", headers=_bearer(session["token"]))
    assert me.status_code == 200 and me.json()["user_id"] == owner["user_id"]
    devices = client.get("/auth/devices", headers=_bearer(session["token"])).json()
    assert {d["name"] for d in devices} == {"Laptop", "New phone"}
    # The new passkey signs in normally.
    ceremony = client.post("/auth/login/options").json()
    r = client.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": phone.assert_(ceremony["options"]),
        },
    )
    assert r.status_code == 200
    left = client.get("/auth/recovery-codes", headers=_bearer(session["token"]))
    assert left.json()["remaining"] == CODE_COUNT - 1
    actions = _actions(migrated_engine, owner["user_id"])
    assert actions[-3:-1] == ["auth.recovery.redeem", "auth.recovery.complete"]
    # This owner's entry: audit rows outlive each test (append-only), and an
    # unordered read could return another test's recovery (#516).
    with Session(migrated_engine) as db:
        done = db.scalars(
            select(AuditLogEntry)
            .where(
                AuditLogEntry.owner_id == uuid.UUID(owner["user_id"]),
                AuditLogEntry.action == "auth.recovery.complete",
            )
            .order_by(AuditLogEntry.seq)
        ).all()[-1]
    assert done.details["sessions_revoked"] == 1


def test_a_code_works_once(client: TestClient, owner: dict[str, Any]) -> None:
    codes = _issue(client, owner["token"])
    assert _recover(client, codes[0], SoftAuthenticator())[0] == 200
    assert _recover(client, codes[0], SoftAuthenticator())[0] == 401


def test_code_is_spent_even_if_registration_fails(
    client: TestClient, owner: dict[str, Any]
) -> None:
    codes = _issue(client, owner["token"])
    status, _ = _recover(client, codes[1], SoftAuthenticator(), break_credential=True)
    assert status == 401
    assert _recover(client, codes[1], SoftAuthenticator())[0] == 401
    left = client.get("/auth/recovery-codes", headers=_bearer(owner["token"]))
    assert left.json()["remaining"] == CODE_COUNT - 1
    # The old session still works: nothing was recovered.
    assert client.get("/auth/me", headers=_bearer(owner["token"])).status_code == 200


@pytest.mark.parametrize(
    "code",
    [
        "",
        "AAAA",
        "AAAA-AAAA-AAAA-AAAA-AAAA",  # code-shaped, unknown
        "0OIL-0OIL-0OIL-0OIL-0OIL",  # look-alikes are not in the alphabet
        "' OR 1=1 --",
    ],
)
def test_bad_codes_get_one_uniform_refusal(
    client: TestClient, owner: dict[str, Any], code: str
) -> None:
    _issue(client, owner["token"])
    r = client.post("/auth/recover/options", json={"code": code, "device_name": "x"})
    assert r.status_code == 401 and r.json() == {"detail": "unauthorized"}


def test_right_lookup_wrong_secret_is_refused_and_audited(
    client: TestClient, owner: dict[str, Any], migrated_engine: Engine
) -> None:
    codes = _issue(client, owner["token"])
    raw = normalise(codes[0])
    assert raw is not None
    forged = raw[:6] + ("B" if raw[6] != "B" else "C") + raw[7:]
    assert _recover(client, forged, SoftAuthenticator())[0] == 401
    assert _actions(migrated_engine, owner["user_id"])[-1] == "auth.recovery.failed"
    assert _recover(client, codes[0], SoftAuthenticator())[0] == 200  # still valid


def test_replacing_the_set_kills_an_open_recovery_challenge(
    client: TestClient, owner: dict[str, Any]
) -> None:
    """A stolen code redeemed before the owner replaces the set can't finish."""
    codes = _issue(client, owner["token"])
    ceremony = client.post(
        "/auth/recover/options", json={"code": codes[0], "device_name": "x"}
    ).json()
    _issue(client, owner["token"])  # the owner notices and replaces the set
    cred = SoftAuthenticator().register(ceremony["options"])
    r = client.post(
        "/auth/recover/verify",
        json={"challenge_id": ceremony["challenge_id"], "credential": cred},
    )
    assert r.status_code == 401
    assert client.get("/auth/me", headers=_bearer(owner["token"])).status_code == 200


def test_recovery_challenge_cannot_be_used_for_login_or_bootstrap(
    client: TestClient, owner: dict[str, Any]
) -> None:
    codes = _issue(client, owner["token"])
    r = client.post(
        "/auth/recover/options", json={"code": codes[0], "device_name": "x"}
    )
    ceremony = r.json()
    cred = SoftAuthenticator().register(ceremony["options"])
    body = {"challenge_id": ceremony["challenge_id"], "credential": cred}
    assert (
        client.post("/auth/register/verify", json=body, headers=BOOT).status_code == 401
    )
    assert client.post("/auth/login/verify", json=body).status_code == 401
    # Neither wrong route spent it: the recovery still completes.
    r = client.post("/auth/recover/verify", json=body)
    assert r.status_code == 200, r.text


def test_codes_belong_to_their_owner(
    client: TestClient,
    owner: dict[str, Any],
    migrated_engine: Engine,
    app_settings: Settings,
) -> None:
    """Another owner's recovery yields a session for that owner only."""
    other_id, other_headers = _second_owner(migrated_engine, app_settings)
    other_codes = _issue(client, other_headers["Authorization"].split()[1])
    mine = _issue(client, owner["token"])
    status, session = _recover(client, other_codes[0], SoftAuthenticator())
    assert status == 200 and session["user_id"] == str(other_id)
    # The other owner's recovery didn't touch this owner's sessions or codes.
    assert client.get("/auth/me", headers=_bearer(owner["token"])).status_code == 200
    left = client.get("/auth/recovery-codes", headers=_bearer(owner["token"])).json()
    assert left["remaining"] == len(mine)
    with migrated_engine.connect() as conn:
        n = conn.execute(
            text("SELECT count(*) FROM recovery_codes WHERE owner_id = :o"),
            {"o": owner["user_id"]},
        ).scalar()
    assert n == CODE_COUNT


def test_no_code_value_in_logs(
    app_settings: Settings, clean_accounts: None, capsys: pytest.CaptureFixture[str]
) -> None:
    # The app is built here, so its log handler writes to the captured stdout.
    app = create_app(app_settings)
    with TestClient(app) as c:
        owner = _bootstrap(c, SoftAuthenticator())
        codes = _issue(c, owner["token"])
        _recover(c, codes[0], SoftAuthenticator())
        _recover(c, codes[0], SoftAuthenticator())
        _recover(c, codes[1], SoftAuthenticator(), break_credential=True)
    app.state.engine.dispose()
    text_ = capsys.readouterr().out
    assert "/auth/recover/options" in text_  # positive control: requests logged
    for code in codes:
        raw = normalise(code)
        assert raw is not None
        assert code not in text_ and raw not in text_ and raw[6:] not in text_


def test_concurrent_redeem_spends_a_code_once(
    owner: dict[str, Any], migrated_engine: Engine, app_settings: Settings
) -> None:
    """Two redeems of one code racing: exactly one gets a challenge."""
    import threading

    from jarvis_core.auth.service import AuthError, Principal, _now

    principal = Principal(
        user_id=uuid.UUID(owner["user_id"]),
        device_id=uuid.UUID(owner["device_id"]),
        session_id=uuid.uuid4(),
        authenticated_at=_now(),
    )
    with Session(migrated_engine) as db, db.begin():
        code = recovery.issue_codes(db, app_settings, principal)[0]
    results: list[str] = []
    barrier = threading.Barrier(2)

    def go() -> None:
        with Session(migrated_engine) as db:
            barrier.wait()
            try:
                recovery.redeem_options(db, app_settings, code=code, device_name="x")
                db.commit()
                results.append("ok")
            except AuthError:
                db.rollback()
                results.append("refused")

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["ok", "refused"]
    with Session(migrated_engine) as db:
        used = db.scalars(
            select(RecoveryCode).where(RecoveryCode.used_at.is_not(None))
        ).all()
    assert len(used) == 1
