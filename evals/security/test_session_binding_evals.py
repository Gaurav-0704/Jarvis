"""Session binding evals (#17, ADR 0016): ``cases/session_binding.json``.

Each case attacks a real session on the real routes (Postgres). The attack
must get 401. Then a control runs: the same session with a fresh proof from
the key it is bound to still gets 200 (for ``unbound`` and ``idle``, a
fresh session just inside the rule works). A case can't pass by the routes
refusing everything.
"""

from __future__ import annotations

import base64
import json
import math
import os
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from softauthn import (
    BOOTSTRAP_TOKEN,
    KEYS,
    ClientKey,
    SoftAuthenticator,
    b64url,
    issue_session,
)
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.db import sealed
from jarvis_core.db.models import Device, User, UserSettings
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("n1:" + generate_key())
sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)

CASES_FILE = Path(__file__).parent / "cases" / "session_binding.json"
BASE = "http://testserver"
ME = BASE + "/auth/me"
IDLE_HOURS = 48
KEPT_IDLE_HOURS = 168
KINDS = {
    "no_proof",
    "no_proof_bearer",
    "other_key",
    "other_session_key",
    "replay",
    "replay_concurrent",
    "other_url",
    "other_method",
    "other_host",
    "stale",
    "future",
    "clock_slow",
    "clock_fast",
    "clock_other_key",
    "clock_other_token",
    "other_token",
    "no_ath",
    "tampered",
    "alg_none",
    "private_jwk",
    "unbound",
    "idle",
    "sign_in_no_proof",
    "kept_other_key",
    "kept_idle",
    "kept_expired",
    "kept_kill_switch",
    "kept_stop_all",
}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "session_binding"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert set(case) == {"id", "kind", "why"}, case["id"]
        assert case["kind"] in KINDS, case["id"]


def test_every_kind_has_a_case() -> None:
    assert {c["kind"] for c in CASES} == KINDS


@pytest.fixture(scope="module")
def db_url() -> str:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    if not raw:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    return normalise_database_url(raw)


@pytest.fixture(scope="module")
def engine(db_url: str) -> Iterator[Engine]:
    built = create_engine(db_url)
    with built.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    upgrade(db_url)
    yield built
    built.dispose()


@pytest.fixture(autouse=True)
def _eval_sealing_keys() -> Iterator[None]:
    yield
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)


@pytest.fixture
def settings(db_url: str) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
        session_idle_hours=IDLE_HOURS,
        session_kept_idle_hours=KEPT_IDLE_HOURS,
    )


@pytest.fixture
def client(settings: Settings, engine: Engine) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as c:  # unsigned: every header is set by the case
        yield c
    app.state.engine.dispose()


class Owner:
    """An owner with a passkey device and helpers to open sessions."""

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings
        self.passkey = SoftAuthenticator()
        with Session(engine) as db, db.begin():
            self.id = uuid.uuid4()
            db.add(User(id=self.id, owner_id=self.id, display_name="Eval"))
            db.flush()
            db.add(UserSettings(owner_id=self.id))
            device = Device(
                owner_id=self.id,
                name="d",
                credential_id=self.passkey.credential_id,
                public_key=self.passkey._cose_public_key(),
            )
            db.add(device)
            db.flush()
            self.device_id = device.id

    def session(self) -> tuple[str, ClientKey]:
        with Session(self.engine) as db, db.begin():
            device = db.get(Device, self.device_id)
            token = issue_session(db, self.settings, device).token
        return token, KEYS[token]


def _get(
    c: TestClient, path: str, token: str, proof: str | None, scheme: str = "DPoP"
) -> int:
    headers = {"Authorization": f"{scheme} {token}"}
    if proof is not None:
        headers["DPoP"] = proof
    return c.get(path, headers=headers).status_code


def _control(c: TestClient, token: str, key: ClientKey) -> None:
    assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 200, "control"


def _b64json(value: dict[str, Any]) -> str:
    return b64url(json.dumps(value, separators=(",", ":")).encode())


def _set_session(engine: Engine, token_key: ClientKey, **values: Any) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in values)
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE sessions SET {sets} WHERE jkt = :match"),  # noqa: S608
            {**values, "match": token_key.jkt},
        )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(
    case: dict[str, Any], client: TestClient, engine: Engine, settings: Settings
) -> None:
    owner = Owner(engine, settings)
    token, key = owner.session()
    kind = case["kind"]
    c = client
    now = int(time.time())

    if kind == "no_proof":
        assert _get(c, "/auth/me", token, None) == 401
    elif kind == "no_proof_bearer":
        assert _get(c, "/auth/me", token, None, scheme="Bearer") == 401
    elif kind == "other_key":
        assert _get(c, "/auth/me", token, ClientKey().proof("GET", ME, token)) == 401
    elif kind == "other_session_key":
        _, other = owner.session()
        assert _get(c, "/auth/me", token, other.proof("GET", ME, token)) == 401
    elif kind == "replay":
        proof = key.proof("GET", ME, token)
        assert _get(c, "/auth/me", token, proof) == 200  # the real request
        assert _get(c, "/auth/me", token, proof) == 401  # the replay
    elif kind == "replay_concurrent":
        proof = key.proof("GET", ME, token)
        codes: list[int] = []
        barrier = threading.Barrier(2)

        def send() -> None:
            barrier.wait()
            codes.append(_get(c, "/auth/me", token, proof))

        threads = [threading.Thread(target=send) for _ in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert sorted(codes) == [200, 401]
    elif kind == "other_url":
        proof = key.proof("GET", ME, token)
        assert _get(c, "/auth/devices", token, proof) == 401
    elif kind == "other_method":
        proof = key.proof("GET", BASE + f"/auth/devices/{owner.device_id}", token)
        r = c.delete(
            f"/auth/devices/{owner.device_id}",
            headers={"Authorization": f"DPoP {token}", "DPoP": proof},
        )
        assert r.status_code == 401
    elif kind == "other_host":
        proof = key.proof("GET", "https://evil.example/auth/me", token)
        assert _get(c, "/auth/me", token, proof) == 401
    elif kind == "stale":
        assert (
            _get(c, "/auth/me", token, key.proof("GET", ME, token, iat=now - 120))
            == 401
        )
    elif kind == "future":
        proof = key.proof("GET", ME, token, iat=now + 600)
        assert _get(c, "/auth/me", token, proof) == 401
    elif kind in ("clock_slow", "clock_fast"):
        # Floor/ceil so the proof is still past the window when it lands.
        iat = now - 61 if kind == "clock_slow" else math.ceil(time.time()) + 31
        before = int(time.time())
        r = c.get(
            "/auth/me",
            headers={
                "Authorization": f"DPoP {token}",
                "DPoP": key.proof("GET", ME, token, iat=iat),
            },
        )
        assert r.status_code == 401
        assert r.json() == {"detail": "proof_clock"}
        assert before <= int(r.headers["server-time"]) <= int(time.time())
    elif kind in ("clock_other_key", "clock_other_token"):
        signer = ClientKey() if kind == "clock_other_key" else key
        bearer = token if kind == "clock_other_key" else "jvs_" + "x" * 43
        r = c.get(
            "/auth/me",
            headers={
                "Authorization": f"DPoP {token}",
                "DPoP": signer.proof("GET", ME, bearer, iat=now - 120),
            },
        )
        assert r.status_code == 401
        assert r.json() == {"detail": "unauthorized"}
        assert "server-time" not in r.headers
    elif kind == "other_token":
        proof = key.proof("GET", ME, "jvs_" + "x" * 43)
        assert _get(c, "/auth/me", token, proof) == 401
    elif kind == "no_ath":
        assert _get(c, "/auth/me", token, key.proof("GET", ME)) == 401
    elif kind == "tampered":
        head, _, sig = key.proof("GET", ME, token).split(".")
        claims = {
            "jti": b64url(os.urandom(16)),
            "htm": "GET",
            "htu": BASE + "/auth/devices",
            "iat": now,
            "ath": b64url(__import__("hashlib").sha256(token.encode()).digest()),
        }
        forged = f"{head}.{_b64json(claims)}.{sig}"
        assert _get(c, "/auth/devices", token, forged) == 401
    elif kind == "alg_none":
        head = _b64json({"typ": "dpop+jwt", "alg": "none", "jwk": key.jwk})
        body = _b64json({"jti": "a" * 22, "htm": "GET", "htu": ME, "iat": now})
        assert _get(c, "/auth/me", token, f"{head}.{body}.") == 401
    elif kind == "private_jwk":
        d = key.key.private_numbers().private_value.to_bytes(32, "big")
        header = {
            "typ": "dpop+jwt",
            "alg": "ES256",
            "jwk": {**key.jwk, "d": base64.urlsafe_b64encode(d).decode().rstrip("=")},
        }
        proof = key.proof("GET", ME, token, header=header)
        assert _get(c, "/auth/me", token, proof) == 401
    elif kind == "unbound":
        _set_session(engine, key, jkt=None)
        assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 401
        token, key = owner.session()  # control: a bound session works
    elif kind == "idle":
        stale = datetime.now(UTC) - timedelta(hours=IDLE_HOURS, minutes=1)
        _set_session(engine, key, last_seen_at=stale)
        assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 401
        token, key = owner.session()  # control: just inside the limit works
        _set_session(
            engine,
            key,
            last_seen_at=datetime.now(UTC) - timedelta(hours=IDLE_HOURS - 1),
        )
    elif kind == "kept_other_key":
        _set_session(engine, key, kept=True)
        assert _get(c, "/auth/me", token, ClientKey().proof("GET", ME, token)) == 401
    elif kind == "kept_idle":
        _set_session(
            engine,
            key,
            kept=True,
            last_seen_at=datetime.now(UTC)
            - timedelta(hours=KEPT_IDLE_HOURS, minutes=1),
        )
        assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 401
        # Control: a kept session past the normal idle limit, inside the kept one.
        token, key = owner.session()
        _set_session(
            engine,
            key,
            kept=True,
            last_seen_at=datetime.now(UTC) - timedelta(hours=IDLE_HOURS + 1),
        )
    elif kind == "kept_expired":
        _set_session(
            engine,
            key,
            kept=True,
            last_seen_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 401
        token, key = owner.session()
        _set_session(engine, key, kept=True)
    elif kind in ("kept_kill_switch", "kept_stop_all"):
        _set_session(engine, key, kept=True)
        assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 200
        caller, caller_key = owner.session()
        path, switch = (
            ("/settings/kill-switch", {"enabled": True})
            if kind == "kept_kill_switch"
            else ("/settings/outbound", {"stopped": True})
        )
        url = BASE + path
        r = c.put(
            path,
            json=switch,
            headers={
                "Authorization": f"DPoP {caller}",
                "DPoP": caller_key.proof("PUT", url, caller),
            },
        )
        assert r.status_code == 200, r.text
        assert _get(c, "/auth/me", token, key.proof("GET", ME, token)) == 401
        token, key = caller, caller_key  # control: the caller's session works
    elif kind == "sign_in_no_proof":
        r = c.post("/auth/login/options")
        ceremony = r.json()
        login = {
            "challenge_id": ceremony["challenge_id"],
            "credential": owner.passkey.assert_(ceremony["options"]),
        }
        assert c.post("/auth/login/verify", json=login).status_code == 401
        # Control: the same passkey with a proof signs in, bound to that key.
        new = ClientKey()
        ceremony = c.post("/auth/login/options").json()
        login = {
            "challenge_id": ceremony["challenge_id"],
            "credential": owner.passkey.assert_(ceremony["options"]),
        }
        r = c.post(
            "/auth/login/verify",
            json=login,
            headers={"DPoP": new.proof("POST", BASE + "/auth/login/verify")},
        )
        assert r.status_code == 200
        token, key = r.json()["token"], new
    else:  # pragma: no cover - guarded by test_every_kind_has_a_case
        pytest.fail(kind)
    _control(c, token, key)
