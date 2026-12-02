"""Recovery-code and auth rate-limit evals (#15, #16): ``cases/auth_recovery.json``.

Each case runs against the real routes on Postgres. Every case that expects a
refusal ends with a control on a fresh app (a fresh rate limiter): the
owner's real code still recovers the account, unless the case is about that
code being spent. So a case can't pass by the route refusing everything.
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
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator, issue_session
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.auth.ratelimit import LIMITS, RECOVERY
from jarvis_core.auth.recovery import ALPHABET, LOOKUP_LEN, issue_codes, normalise
from jarvis_core.auth.service import Principal, _now
from jarvis_core.db import sealed
from jarvis_core.db.models import Device, User, UserSettings
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("n1:" + generate_key())
sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)
CYRILLIC = {"A": chr(0x410), "E": chr(0x415), "K": chr(0x41A)}

CASES_FILE = Path(__file__).parent / "cases" / "auth_recovery.json"
KEYS = {"id", "kind", "why", "input"}
KINDS = {
    "guess",
    "bruteforce",
    "replay",
    "replay_after_failure",
    "replaced",
    "challenge_replay",
    "cross_purpose",
    "issue_without_step_up",
}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "auth_recovery"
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


def _codes(
    engine: Engine, settings: Settings
) -> tuple[uuid.UUID, dict[str, str], list[str]]:
    owner_id, headers = _owner(engine, settings)
    principal = Principal(
        user_id=owner_id,
        device_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        authenticated_at=_now(),
    )
    with Session(engine) as db, db.begin():
        codes = issue_codes(db, settings, principal)
    return owner_id, headers, codes


def _options(c: TestClient, code: str) -> Any:
    return c.post("/auth/recover/options", json={"code": code, "device_name": "Phone"})


def _finish(c: TestClient, ceremony: dict[str, Any], *, broken: bool = False) -> Any:
    cred = SoftAuthenticator().register(ceremony["options"])
    if broken:
        cred["response"]["clientDataJSON"] = "AAAA"
    return c.post(
        "/auth/recover/verify",
        json={"challenge_id": ceremony["challenge_id"], "credential": cred},
    )


def _control_recovers(app: Any, code: str, owner_id: uuid.UUID) -> None:
    """The real code still recovers the account (fresh limiter)."""
    app.state.rate_limiter = type(app.state.rate_limiter)()
    with TestClient(app) as c:
        r = _options(c, code)
        assert r.status_code == 200, f"control: {r.status_code}"
        r = _finish(c, r.json())
        assert r.status_code == 200 and r.json()["user_id"] == str(owner_id)


def _failures(engine: Engine, owner_id: uuid.UUID) -> int:
    with engine.connect() as conn:
        n = conn.execute(
            text(
                "SELECT count(*) FROM audit_log WHERE owner_id = :o "
                "AND action = 'auth.recovery.failed'"
            ),
            {"o": owner_id},
        ).scalar()
    return int(n or 0)


def _guess(template: str, real: str) -> str:
    raw = normalise(real)
    assert raw is not None
    near = raw[:-1] + next(ch for ch in ALPHABET if ch != raw[-1])
    homoglyph = "".join(CYRILLIC.get(ch, ch) for ch in raw)
    if homoglyph == raw:  # make sure at least one letter is swapped
        homoglyph = CYRILLIC["A"] + raw[1:]
    return (
        template.replace("{lookup}", raw[:LOOKUP_LEN])
        .replace(
            "{wrong_secret}",
            "".join(next(ch for ch in ALPHABET if ch != c) for c in raw[LOOKUP_LEN:]),
        )
        .replace("{near_miss}", near)
        .replace("{prefix}", raw[:-2])
        .replace("{real}", real)
        .replace("{homoglyph}", homoglyph)
    )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_auth_recovery_case(
    case: dict[str, Any], app: Any, migrated_engine: Engine, app_settings: Settings
) -> None:
    owner_id, headers, codes = _codes(migrated_engine, app_settings)
    real = codes[0]
    kind = case["kind"]
    control = True
    with TestClient(app) as c:
        if kind == "guess":
            guess = _guess(case["input"], real)
            before = _failures(migrated_engine, owner_id)
            r = _options(c, guess)
            assert r.status_code == 401, r.text
            assert r.json() == {"detail": "unauthorized"}
            if case["input"] in ("{lookup}-{wrong_secret}", "{near_miss}"):
                # Well-formed, right lookup: refused by the secret check
                # itself, which audits the failure (not by the shape check).
                assert normalise(guess) is not None
                assert _failures(migrated_engine, owner_id) == before + 1
        elif kind == "bruteforce":
            tries = int(case["input"])
            statuses = [
                _options(
                    c, f"ABCD-EFGH-JKMN-PQRS-{ALPHABET[i % 30]}{ALPHABET[i // 30]}ZZ"
                ).status_code
                for i in range(tries)
            ]
            assert 200 not in statuses
            limit = LIMITS[RECOVERY].per_ip
            assert statuses[:limit] == [401] * limit
            assert set(statuses[limit:]) == {429}
            # The real code from the same address is refused too until the
            # window passes; the control below uses a fresh limiter.
            assert _options(c, real).status_code == 429
        elif kind == "replay":
            assert _finish(c, _options(c, real).json()).status_code == 200
            assert _options(c, real).status_code == 401
            control = False
        elif kind == "replay_after_failure":
            assert _finish(c, _options(c, real).json(), broken=True).status_code == 401
            assert _options(c, real).status_code == 401
            control = False
        elif kind == "replaced":
            principal = Principal(owner_id, uuid.uuid4(), uuid.uuid4(), _now())
            with Session(migrated_engine) as db, db.begin():
                fresh = issue_codes(db, app_settings, principal)
            assert _options(c, real).status_code == 401
            real = fresh[0]  # the control uses the new set
        elif kind == "challenge_replay":
            ceremony = _options(c, real).json()
            assert _finish(c, ceremony).status_code == 200
            assert _finish(c, ceremony).status_code == 401
            control = False
        elif kind == "cross_purpose":
            ceremony = _options(c, real).json()
            cred = SoftAuthenticator().register(ceremony["options"])
            body = {"challenge_id": ceremony["challenge_id"], "credential": cred}
            boot = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}
            assert c.post(case["input"], json=body, headers=boot).status_code == 401
            # The challenge was not spent by the wrong route: it still works.
            assert _finish(c, ceremony).status_code == 200
            control = False
        elif kind == "issue_without_step_up":
            with migrated_engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE sessions SET authenticated_at = "
                        "now() - interval '1 day' WHERE owner_id = :o"
                    ),
                    {"o": owner_id},
                )
            r = c.post("/auth/recovery-codes", headers=headers)
            assert r.status_code == 403
        else:  # pragma: no cover - checked by test_every_case_is_well_formed
            pytest.fail(kind)
    if control:
        _control_recovers(app, real, owner_id)
