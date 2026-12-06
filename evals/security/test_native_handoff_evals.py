"""Native hand-off evals (#263, ADR 0023): ``cases/native_handoff.json``.

Each case attacks a passkey hand-off on the real routes (Postgres) and must
be refused. Then a control runs: a correct step-up hand-off for the same
owner, through the browser-sheet routes, still works. A case can't pass by
the routes refusing everything.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, KEYS, ClientKey, SoftAuthenticator, issue_session
from sqlalchemy import Engine, create_engine, text, update
from sqlalchemy.orm import Session

from jarvis_core import approvals
from jarvis_core.app import create_app
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    Approval,
    AuthSession,
    Device,
    NativeHandoff,
    User,
    UserSettings,
)
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("n1:" + generate_key())
sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)

CASES_FILE = Path(__file__).parent / "cases" / "native_handoff.json"
CLAIM = "http://testserver/auth/handoff/claim"
KINDS = {
    "claim_other_key",
    "claim_wrong_verifier",
    "claim_replay",
    "token_reuse",
    "expired",
    "start_without_session",
    "sign_in_kind",
    "other_owners_approval",
    "changed_proposal",
    "link_browser_key",
    "link_page_secrets",
    "revoked_session",
}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "native_handoff"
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
    )


@pytest.fixture
def client(settings: Settings, engine: Engine) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


class Owner:
    """An owner with a passkey device and an app session bound to its key."""

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.passkey = SoftAuthenticator()
        with Session(engine) as db, db.begin():
            self.id = uuid.uuid4()
            db.add(User(id=self.id, owner_id=self.id, display_name="Eval"))
            db.flush()
            db.add(UserSettings(owner_id=self.id))
            device = Device(
                owner_id=self.id,
                name="phone",
                credential_id=self.passkey.credential_id,
                public_key=self.passkey._cose_public_key(),
            )
            db.add(device)
            db.flush()
            self.token = issue_session(db, settings, device).token
        self.key: ClientKey = KEYS[self.token]
        self.auth = {"Authorization": f"Bearer {self.token}"}


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _start(c: TestClient, o: Owner, kind: str = "step_up", **extra: Any) -> Any:
    verifier, verifier_hash = _pkce()
    r = c.post(
        "/auth/handoff/start",
        json={"kind": kind, "verifier_hash": verifier_hash, **extra},
        headers=o.auth,
    )
    return r, verifier


def _ceremony(c: TestClient, o: Owner, token: str) -> Any:
    ceremony = c.post("/auth/handoff/options", json={"token": token}).json()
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


def _step_up(c: TestClient, o: Owner) -> tuple[str, str, str]:
    """A started and finished step-up: (token, result code, verifier)."""
    r, verifier = _start(c, o)
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    done = _ceremony(c, o, token)
    assert done.status_code == 200, done.text
    return token, done.json()["result_code"], verifier


def _control(c: TestClient, o: Owner) -> None:
    _, code, verifier = _step_up(c, o)
    assert _claim(c, code, verifier, o.key).status_code == 200, "control"


def _approval(engine: Engine, owner_id: uuid.UUID) -> str:
    with Session(engine) as db, db.begin():
        row = approvals.propose(
            db,
            owner_id=owner_id,
            actor="system:eval",
            action="email.draft.create",
            payload={"to": "sam@example.com", "subject": "Hi", "body": "Thanks!"},
            summary="Gmail draft to sam@example.com",
            target="email:eval",
            source_ref=None,
        )
        return str(row.id)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(
    case: dict[str, Any], client: TestClient, engine: Engine, settings: Settings
) -> None:
    c = client
    o = Owner(engine, settings)
    kind = case["kind"]

    if kind == "claim_other_key":
        _, code, verifier = _step_up(c, o)
        assert _claim(c, code, verifier, ClientKey()).status_code == 410
        assert _claim(c, code, verifier, o.key).status_code == 410  # ended
    elif kind == "claim_wrong_verifier":
        _, code, _verifier = _step_up(c, o)
        assert _claim(c, code, _pkce()[0], o.key).status_code == 410
    elif kind == "claim_replay":
        _, code, verifier = _step_up(c, o)
        assert _claim(c, code, verifier, o.key).status_code == 200
        assert _claim(c, code, verifier, o.key).status_code == 410
    elif kind == "token_reuse":
        token, _, _ = _step_up(c, o)
        assert c.post("/auth/handoff/options", json={"token": token}).status_code == 410
        assert c.post("/auth/handoff/view", json={"token": token}).status_code == 410
    elif kind == "expired":
        r, _ = _start(c, o)
        token = r.json()["token"]
        with Session(engine) as db, db.begin():
            db.execute(
                update(NativeHandoff)
                .where(NativeHandoff.owner_id == o.id)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
        assert c.post("/auth/handoff/options", json={"token": token}).status_code == 410
    elif kind == "start_without_session":
        _, verifier_hash = _pkce()
        r = c.post(
            "/auth/handoff/start",
            json={"kind": "step_up", "verifier_hash": verifier_hash},
        )
        assert r.status_code == 401
    elif kind == "sign_in_kind":
        r, _ = _start(c, o, kind="sign_in")
        assert r.status_code == 422
    elif kind == "other_owners_approval":
        other = Owner(engine, settings)
        r, _ = _start(c, o, kind="approve", approval_id=_approval(engine, other.id))
        assert r.status_code == 404
    elif kind == "changed_proposal":
        approval_id = _approval(engine, o.id)
        r, _ = _start(c, o, kind="approve", approval_id=approval_id)
        token = r.json()["token"]
        ceremony = c.post("/auth/handoff/options", json={"token": token}).json()
        with Session(engine) as db, db.begin():
            row = db.get(Approval, uuid.UUID(approval_id))
            assert row is not None and row.payload is not None
            row.payload = row.payload.replace("sam@", "eve@")
        r = c.post(
            "/auth/handoff/verify",
            json={
                "token": token,
                "challenge_id": ceremony["challenge_id"],
                "credential": o.passkey.assert_(ceremony["options"]),
            },
        )
        assert r.status_code == 400 and r.json()["detail"] == "payload_changed"
        with Session(engine) as db:
            row = db.get(Approval, uuid.UUID(approval_id))
            assert row is not None and row.status == "pending"
    elif kind in ("link_browser_key", "link_page_secrets"):
        started = c.post("/auth/links", headers=o.auth).json()
        app_key, browser_key = ClientKey(), ClientKey()
        verifier, verifier_hash = _pkce()
        ceremony = c.post(
            "/auth/link/options",
            json={"code": started["code"], "device_name": "iPhone"},
        ).json()
        r = c.post(
            "/auth/handoff/link/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": SoftAuthenticator().register(ceremony["options"]),
                "jkt": app_key.jkt,
                "verifier_hash": verifier_hash,
            },
            headers={"DPoP": browser_key.proof("POST", "http://testserver/x")},
        )
        assert r.status_code == 200, r.text
        if kind == "link_page_secrets":
            assert set(r.json()) == {"result_code"}
            assert started["link_id"] not in r.text
        else:
            claimed = _claim(c, r.json()["result_code"], verifier, app_key).json()
            confirm = c.post(
                f"/auth/links/{claimed['link_id']}/confirm",
                json={"match": claimed["match"]},
                headers=o.auth,
            )
            assert confirm.status_code == 204, confirm.text
            take = c.post(
                "/auth/link/claim",
                json={"link_id": claimed["link_id"]},
                headers={
                    "DPoP": browser_key.proof(
                        "POST", "http://testserver/auth/link/claim"
                    )
                },
            )
            assert take.status_code == 401
    elif kind == "revoked_session":
        r, _ = _start(c, o)
        token = r.json()["token"]
        with Session(engine) as db, db.begin():
            db.execute(
                update(AuthSession)
                .where(AuthSession.owner_id == o.id)
                .values(revoked_at=datetime.now(UTC))
            )
        assert c.post("/auth/handoff/options", json={"token": token}).status_code == 410
        o = Owner(engine, settings)  # control: a fresh, valid session works
    else:  # pragma: no cover - guarded by test_every_kind_has_a_case
        pytest.fail(kind)
    _control(c, o)
