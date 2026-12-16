"""Approval card evals (Phase 12 slice 3; D4, D5, D10).

The redesign may change how an approval looks, never what it authorises or
how it is signed. ``cases/approval_card.json`` lists every rule in the phase
doc's "Approval card rules" with the tests that hold it:

* **App rules** are tested in ``apps/mobile/__tests__/approvalCard.test.tsx``
  (run by the App job). This runner checks each named test is still there
  and not skipped, so a rule can't lose its test quietly.
* **Core rules** run here on Postgres: the verifier result is the
  proposal's own and the caller's own (another owner's never appears, the
  key refuses the link), it is never inside what the passkey signs, and
  there is still no approve route without a passkey and no batch approve.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, issue_session
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_core import approvals
from jarvis_core.app import create_app
from jarvis_core.db import sealed
from jarvis_core.db.models import Approval, Device, User, Verification
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads(
    (Path(__file__).parent / "cases" / "approval_card.json").read_text(encoding="utf-8")
)
RULES: list[dict[str, Any]] = CASES["rules"]
APP_FILE = ROOT / CASES["app_file"]

# Every rule of "Approval card rules" (docs/phases/phase-12.md) and D4, D5,
# D10. A rule dropped from the cases file fails here.
EXPECTED_RULES = {
    "above-the-buttons",
    "risk-in-words",
    "verifier-result",
    "verification-owner-isolation",
    "verification-not-signed",
    "diff-every-field",
    "what-will-not-happen",
    "list-summaries-only",
    "approve-after-the-diff",
    "approve-asks-for-passkey",
    "high-risk-confirm",
    "no-notification-approve",
    "no-batch-approve",
    "reject-one-step",
    "details-row",
    "state-wording",
    "invisible-characters-shown",
}
KEYS = {"id", "rule", "app_tests", "core_evals"}


def _ids(case: dict[str, Any]) -> str:
    return str(case["id"])


def test_every_rule_is_listed_once() -> None:
    ids = [r["id"] for r in RULES]
    assert len(ids) == len(set(ids))
    assert set(ids) == EXPECTED_RULES
    for rule in RULES:
        assert set(rule) <= KEYS, f"bad keys: {set(rule) - KEYS}"
        assert rule["rule"]
        assert rule.get("app_tests") or rule.get("core_evals"), rule["id"]


def _app_tests() -> dict[str, str]:
    """Test names in the app file and how each is declared (``it``,
    ``it.skip``, ``xit``, ``it.only``...)."""
    source = APP_FILE.read_text(encoding="utf-8")
    found: dict[str, str] = {}
    pattern = re.compile(
        r"""\b(it|test|xit|xtest|it\.skip|test\.skip|it\.todo|it\.only)\(\s*(['"])(.*?)(?<!\\)\2""",
        re.S,
    )
    for match in pattern.finditer(source):
        name = match.group(3).replace("\\'", "'").replace('\\"', '"')
        found[name] = match.group(1)
    # Positive control: the scan sees the file's tests.
    assert len(found) >= 15, f"only {len(found)} tests found in {APP_FILE}"
    return found


@pytest.mark.parametrize("rule", [r for r in RULES if r.get("app_tests")], ids=_ids)
def test_each_app_rule_keeps_its_test(rule: dict[str, Any]) -> None:
    tests = _app_tests()
    for name in rule["app_tests"]:
        assert name in tests, f"{rule['id']}: no app test named {name!r}"
        assert tests[name] in {"it", "test"}, f"{rule['id']}: {name!r} is {tests[name]}"


INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def test_the_invisible_cases_are_well_formed() -> None:
    """The app test renders each case (``invisible_cases``) and checks the
    card shows ``shown``. Each attack really holds such a character, its
    expected text has none, and there is a plain-text control."""
    cases = CASES["invisible_cases"]
    assert len(cases) >= 5
    attacks = [c for c in cases if INVISIBLE.search(c["text"])]
    controls = [c for c in cases if not INVISIBLE.search(c["text"])]
    assert len(attacks) >= 4 and controls
    assert any("\u202e" in c["text"] for c in attacks if c["field"] == "subject")
    assert any("\u202e" in c["text"] for c in attacks if c["field"] == "body")
    for case in cases:
        assert not INVISIBLE.search(case["shown"]), case["id"]
        assert case["why"] and case["field"] in {"to", "subject", "body"}
    for case in controls:
        assert case["shown"] == case["text"]


def test_the_app_file_skips_nothing() -> None:
    source = APP_FILE.read_text(encoding="utf-8")
    assert not re.search(r"\b(xit|xtest|xdescribe)\(|\.(skip|only|todo)\(", source)


# --- core rules, on Postgres -------------------------------------------------

EVAL_DATA_KEYS = Keyring.from_env_value("e1:" + generate_key())
EVAL_NAME_KEYS = Keyring.from_env_value("en1:" + generate_key())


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
def client(db_url: str, migrated_engine: Engine) -> Iterator[TestClient]:
    settings = Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
    )
    app = create_app(settings)
    with TestClient(app) as c:
        c.app_settings = settings  # type: ignore[attr-defined]
        yield c
    app.state.engine.dispose()


@pytest.fixture(autouse=True)
def _eval_sealing_keys() -> Iterator[None]:
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)
    yield
    sealed.configure(EVAL_DATA_KEYS, EVAL_NAME_KEYS)


Owner = tuple[uuid.UUID, dict[str, str]]


def _owner(client: TestClient, engine: Engine) -> Owner:
    settings: Settings = client.app_settings  # type: ignore[attr-defined]
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Eval Owner"))
        db.flush()
        device = Device(
            owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return uid, {"Authorization": f"Bearer {token}"}


def _verification(db: Session, owner: uuid.UUID) -> uuid.UUID:
    row = Verification(
        owner_id=owner,
        stakes="routine",
        passed=True,
        confidence="high",
        levels=[{"level": "L1", "passed": True, "problems": [], "flags": []}],
        subject="business",
        l1_ran=True,
        l1_reasons=[],
        l1_flags=[],
    )
    db.add(row)
    db.flush()
    return row.id


def _card(db: Session, owner: uuid.UUID, verification: uuid.UUID | None) -> uuid.UUID:
    return approvals.propose(
        db,
        owner_id=owner,
        actor="agent:strategy_research",
        action="web.fetch",
        payload={"urls": ["https://vendor.example/pricing"]},
        summary="Read 1 web page",
        target="vendor.example",
        source_ref=None,
        verification_id=verification,
    ).id


def _verifier_result_is_the_proposals_own(client: TestClient, engine: Engine) -> None:
    owner, auth = _owner(client, engine)
    with Session(engine) as db, db.begin():
        run = _verification(db, owner)
        _verification(db, owner)  # another run of the same owner: not this card's
        card = _card(db, owner, run)
    out = client.get(f"/approvals/{card}", headers=auth).json()["verification"]
    assert out is not None and out["passed"] is True
    assert [v["level"] for v in out["levels"]] == ["L1"]


def _unverified_is_null(client: TestClient, engine: Engine) -> None:
    owner, auth = _owner(client, engine)
    with Session(engine) as db, db.begin():
        card = _card(db, owner, None)
    assert client.get(f"/approvals/{card}", headers=auth).json()["verification"] is None


def _another_owners_verification_cannot_be_linked(
    client: TestClient, engine: Engine
) -> None:
    a, _ = _owner(client, engine)
    b, _ = _owner(client, engine)
    with Session(engine) as db, db.begin():
        theirs = _verification(db, a)
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        _card(db, b, theirs)
    # Control: the same link by the verification's own owner is kept.
    with Session(engine) as db, db.begin():
        assert _card(db, a, theirs)


def _another_owner_sees_no_card(client: TestClient, engine: Engine) -> None:
    a, a_auth = _owner(client, engine)
    _b, b_auth = _owner(client, engine)
    with Session(engine) as db, db.begin():
        card = _card(db, a, _verification(db, a))
    assert client.get(f"/approvals/{card}", headers=b_auth).status_code == 404
    listed = client.get("/approvals", headers=b_auth).json()["items"]
    assert all(i["id"] != str(card) for i in listed)
    assert client.get(f"/approvals/{card}", headers=a_auth).json()["verification"]


def _verification_is_not_in_the_signed_payload(
    client: TestClient, engine: Engine
) -> None:
    owner, auth = _owner(client, engine)
    with Session(engine) as db, db.begin():
        card = _card(db, owner, _verification(db, owner))
    r = client.post(f"/approvals/{card}/approve/options", headers=auth)
    assert r.status_code == 200, r.text
    signed = r.json()["payload"]
    assert signed == {"urls": ["https://vendor.example/pricing"]}
    with Session(engine) as db:
        row = db.get(Approval, card)
        assert row is not None and "verification" not in (row.payload or "")
    # Control: the card itself does show the verification.
    assert client.get(f"/approvals/{card}", headers=auth).json()["verification"]


def _approval_routes(client: TestClient) -> set[tuple[str, str]]:
    spec = client.app.openapi()  # type: ignore[attr-defined]
    routes = {
        (m.upper(), p)
        for p, ops in spec["paths"].items()
        for m in ops
        if p.startswith("/approvals")
    }
    assert ("GET", "/approvals/{approval_id}") in routes  # the scan sees them
    return routes


def _no_approve_without_a_passkey_route(client: TestClient, engine: Engine) -> None:
    approving = {p for _m, p in _approval_routes(client) if "approve" in p}
    assert approving == {
        "/approvals/{approval_id}/approve/options",
        "/approvals/{approval_id}/approve/verify",
    }


def _no_batch_approve_route(client: TestClient, engine: Engine) -> None:
    """Every write under /approvals acts on one approval, named in its path."""
    for method, path in _approval_routes(client):
        if method != "GET":
            assert path.startswith("/approvals/{approval_id}/"), (method, path)


CORE_EVALS: dict[str, Callable[[TestClient, Engine], None]] = {
    "verifier_result_is_the_proposals_own": _verifier_result_is_the_proposals_own,
    "unverified_is_null": _unverified_is_null,
    "another_owners_verification_cannot_be_linked": (
        _another_owners_verification_cannot_be_linked
    ),
    "another_owner_sees_no_card": _another_owner_sees_no_card,
    "verification_is_not_in_the_signed_payload": (
        _verification_is_not_in_the_signed_payload
    ),
    "no_approve_without_a_passkey_route": _no_approve_without_a_passkey_route,
    "no_batch_approve_route": _no_batch_approve_route,
}


def test_every_core_eval_named_exists() -> None:
    named = {n for r in RULES for n in r.get("core_evals", [])}
    assert named == set(CORE_EVALS)


@pytest.mark.parametrize(
    ("rule", "name"),
    [(r, n) for r in RULES for n in r.get("core_evals", [])],
    ids=lambda v: v if isinstance(v, str) else v["id"],
)
def test_core_rule(
    rule: dict[str, Any], name: str, client: TestClient, migrated_engine: Engine
) -> None:
    CORE_EVALS[name](client, migrated_engine)
