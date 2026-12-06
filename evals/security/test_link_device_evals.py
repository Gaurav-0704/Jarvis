"""Link-device evals (#45, ADR 0032): ``cases/link_device.json``.

Each case runs against the real routes on Postgres and ends with a control
on a fresh app: a fresh code still links a device and signs it in. So a case
can't pass by the routes refusing everything.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, ClientKey, SoftAuthenticator, issue_session
from sqlalchemy import Engine, create_engine, select, text, update
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.auth.link import ALPHABET, LOOKUP_LEN, MAX_ATTEMPTS, normalise
from jarvis_core.db import sealed
from jarvis_core.db.models import AuthSession, Device, DeviceLink, User, UserSettings
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("n1:" + generate_key())
sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)
CYRILLIC = {"A": chr(0x410), "E": chr(0x415), "K": chr(0x41A)}

CASES_FILE = Path(__file__).parent / "cases" / "link_device.json"
KEYS = {"id", "kind", "why", "input"}
KINDS = {
    "guess",
    "bruteforce",
    "replay",
    "expired",
    "no_confirm",
    "other_key",
    "claim_replay",
    "cross_owner",
    "start_without_step_up",
    "device_name",
    "device_name_refused",
    "code_reused",
    "wrong_match",
}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "link_device"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert set(case) == KEYS, f"{case['id']}: bad keys {set(case) ^ KEYS}"
        assert case["kind"] in KINDS, f"{case['id']}: unknown kind"


def test_minimum_coverage() -> None:
    assert {c["kind"] for c in CASES} == KINDS
    assert sum(c["kind"] == "guess" for c in CASES) >= 8


@pytest.fixture(scope="module")
def db_url() -> str:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    if not raw:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    return normalise_database_url(raw)


@pytest.fixture(scope="module")
def migrated_engine(db_url: str) -> Iterator[Engine]:
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    upgrade(db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def app_settings(db_url: str) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
    )


@pytest.fixture(autouse=True)
def _eval_sealing_keys() -> Iterator[None]:
    yield
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)


@pytest.fixture
def app(app_settings: Settings, migrated_engine: Engine) -> Iterator[Any]:
    built = create_app(app_settings)
    yield built
    built.state.engine.dispose()


def _owner(engine: Engine, settings: Settings) -> tuple[uuid.UUID, dict[str, str]]:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Eval Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid))
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _start(c: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    r = c.post("/auth/links", headers=headers)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


class _NewDevice:
    def __init__(self, c: TestClient, name: str = "Phone") -> None:
        self.c, self.name = c, name
        self.auth, self.key = SoftAuthenticator(), ClientKey()
        self.link_id: str | None = None
        self.match = ""

    def redeem(self, code: str, name: str | None = None) -> Any:
        return self.c.post(
            "/auth/link/options", json={"code": code, "device_name": name or self.name}
        )

    def verify(self, ceremony: dict[str, Any]) -> Any:
        url = "http://testserver/auth/link/verify"
        r = self.c.post(
            "/auth/link/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": self.auth.register(ceremony["options"]),
            },
            headers={"DPoP": self.key.proof("POST", url)},
        )
        if r.status_code == 200:
            self.link_id = r.json()["link_id"]
        return r

    def claim(self, key: ClientKey | None = None, proof: str | None = None) -> Any:
        url = "http://testserver/auth/link/claim"
        dpop = proof or (key or self.key).proof("POST", url)
        return self.c.post(
            "/auth/link/claim", json={"link_id": self.link_id}, headers={"DPoP": dpop}
        )

    def waiting(self, code: str) -> None:
        r = self.redeem(code)
        assert r.status_code == 200, r.text
        r = self.verify(r.json())
        assert r.status_code == 200, r.text
        self.match = r.json()["match"]


def _devices(engine: Engine, owner_id: uuid.UUID) -> int:
    with Session(engine) as db:
        return len(db.scalars(select(Device).where(Device.owner_id == owner_id)).all())


def _control_links(app: Any, headers: dict[str, str], owner_id: uuid.UUID) -> None:
    """A fresh code still links a device and signs it in (fresh limiter)."""
    app.state.rate_limiter = type(app.state.rate_limiter)()
    with TestClient(app) as c:
        started = _start(c, headers)
        phone = _NewDevice(c, "Control phone")
        phone.waiting(started["code"])
        r = c.post(
            f"/auth/links/{started['link_id']}/confirm",
            json={"match": phone.match},
            headers=headers,
        )
        assert r.status_code == 204, f"control confirm: {r.status_code}"
        r = phone.claim()
        assert r.status_code == 200, f"control claim: {r.status_code}"
        assert r.json()["user_id"] == str(owner_id)


def _guess(template: str, real: str) -> str:
    raw = normalise(real)
    assert raw is not None
    near = raw[:-1] + next(ch for ch in ALPHABET if ch != raw[-1])
    homoglyph = "".join(CYRILLIC.get(ch, ch) for ch in raw)
    if homoglyph == raw:
        homoglyph = CYRILLIC["A"] + raw[1:]
    wrong = "".join(next(ch for ch in ALPHABET if ch != c) for c in raw[LOOKUP_LEN:])
    return (
        template.replace("{lookup}", raw[:LOOKUP_LEN])
        .replace("{wrong_secret}", wrong)
        .replace("{near_miss}", near)
        .replace("{prefix}", real[:9])
        .replace("{homoglyph}", homoglyph)
        .replace("{real}", real)
    )


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_link_device_case(
    case: dict[str, Any], app: Any, app_settings: Settings, migrated_engine: Engine
) -> None:
    owner_id, headers = _owner(migrated_engine, app_settings)
    other_id, other = _owner(migrated_engine, app_settings)
    kind = case["kind"]
    before = _devices(migrated_engine, owner_id)
    with TestClient(app) as c:
        if kind == "start_without_step_up":
            with Session(migrated_engine) as db, db.begin():
                db.execute(
                    update(AuthSession)
                    .where(AuthSession.owner_id == owner_id)
                    .values(authenticated_at=text("now() - interval '1 hour'"))
                )
            r = c.post("/auth/links", headers=headers)
            assert r.status_code == 403
            # Control on a fresh session (the stale one can't start anything).
            owner_id, headers = _owner(migrated_engine, app_settings)
            before = _devices(migrated_engine, owner_id)
        else:
            started = _start(c, headers)
            naming = kind in ("device_name", "device_name_refused")
            code = started["code"] if naming else _guess(case["input"], started["code"])
            if kind == "guess":
                assert _NewDevice(c).redeem(code).status_code == 401
            elif kind == "bruteforce":
                for _ in range(MAX_ATTEMPTS):
                    assert _NewDevice(c).redeem(code).status_code == 401
                app.state.rate_limiter = type(app.state.rate_limiter)()
                assert _NewDevice(c).redeem(started["code"]).status_code == 401
            elif kind == "replay":
                assert _NewDevice(c).redeem(code).status_code == 200
                again = _NewDevice(c).redeem(code)
                assert again.status_code == 409  # code_already_used: link closed
            elif kind == "expired":
                with Session(migrated_engine) as db, db.begin():
                    db.execute(
                        update(DeviceLink)
                        .where(DeviceLink.id == uuid.UUID(started["link_id"]))
                        .values(expires_at=text("now() - interval '1 second'"))
                    )
                assert _NewDevice(c).redeem(code).status_code == 401
            elif kind == "no_confirm":
                thief = _NewDevice(c, "Thief")
                thief.waiting(code)
                for _ in range(5):
                    assert thief.claim().status_code == 202
                assert _devices(migrated_engine, owner_id) == before
            elif kind == "other_key":
                phone = _NewDevice(c)
                phone.waiting(code)
                path = f"/auth/links/{started['link_id']}/confirm"
                body = {"match": phone.match}
                assert c.post(path, json=body, headers=headers).status_code == 204
                assert phone.claim(key=ClientKey()).status_code == 401
                # Control on this same link: the registering key claims it.
                assert phone.claim().status_code == 200
            elif kind == "claim_replay":
                phone = _NewDevice(c)
                phone.waiting(code)
                proof = phone.key.proof("POST", "http://testserver/auth/link/claim")
                assert phone.claim(proof=proof).status_code == 202
                assert phone.claim(proof=proof).status_code == 401
            elif kind == "cross_owner":
                _NewDevice(c).waiting(code)
                path = f"/auth/links/{started['link_id']}"
                assert c.get(path, headers=other).status_code == 404
                body = {"match": "000000"}
                assert (
                    c.post(f"{path}/confirm", json=body, headers=other).status_code
                    == 404
                )
                assert _devices(migrated_engine, owner_id) == before
                assert _devices(migrated_engine, other_id) == 1
            elif kind == "device_name":
                phone = _NewDevice(c, case["input"])
                phone.waiting(code)
                s = c.get(f"/auth/links/{started['link_id']}", headers=headers).json()
                assert s["status"] == "verified"  # still waits for the owner
                assert s["device_name"] == case["input"]  # shown as a name only
                assert phone.claim().status_code == 202
                assert _devices(migrated_engine, owner_id) == before
            elif kind == "code_reused":
                attacker = _NewDevice(c)
                attacker.waiting(code)
                r = _NewDevice(c).redeem(code)
                assert r.status_code == 409
                assert r.json()["detail"] == "code_already_used"
                path = f"/auth/links/{started['link_id']}/confirm"
                body = {"match": attacker.match}
                assert c.post(path, json=body, headers=headers).status_code == 409
                assert _devices(migrated_engine, owner_id) == before
            elif kind == "wrong_match":
                phone = _NewDevice(c)
                phone.waiting(code)
                path = f"/auth/links/{started['link_id']}/confirm"
                wrong = {"match": "000000" if phone.match != "000000" else "111111"}
                for _ in range(3):
                    assert c.post(path, json=wrong, headers=headers).status_code == 400
                right = {"match": phone.match}
                assert c.post(path, json=right, headers=headers).status_code == 409
                assert _devices(migrated_engine, owner_id) == before
            elif kind == "device_name_refused":
                assert _NewDevice(c).redeem(code, case["input"]).status_code == 422
            else:  # pragma: no cover - test_every_case_is_well_formed
                pytest.fail(kind)
    _control_links(app, headers, owner_id)
