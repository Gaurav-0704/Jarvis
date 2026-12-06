"""Emergency call evals (Phase 8 slice 1, ADR 0038): ``cases/emergency_calls.json``.

Real Postgres with keyed audit hashes, real passkey approvals (a soft
authenticator), the real escalation job and the real executor. The telephony
provider is a fake that records calls. Every refusal ends with its control:
the same setup made right places the call.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import approvals, audit, execute_job, jobs
from jarvis_core.actions import KINDS as ACTION_KINDS
from jarvis_core.actions import OwnerTestCall, StandingCallRule
from jarvis_core.app import create_app
from jarvis_core.approvals import ApprovalError, canonical_payload, payload_hash
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    Approval,
    Device,
    EmergencyCall,
    EmergencyNumber,
    UserSettings,
)
from jarvis_core.emergency import alerts, escalation
from jarvis_core.emergency.numbers import number_hash
from jarvis_core.migrate import upgrade
from jarvis_core.security import monitor, report
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_executor import execute, execute_alarm, sweep_calls
from jarvis_executor.telephony import FAKE, FakeTelephony
from jarvis_guardian import egress
from jarvis_guardian.crypto import Keyring, generate_key
from jarvis_guardian.dlp import Ref

CASES_FILE = Path(__file__).parent / "cases" / "emergency_calls.json"
ROOT = Path(__file__).resolve().parents[2]
KINDS = {
    "happy",
    "acked",
    "too_early",
    "other_kind",
    "forged_finding",
    "forged_ack",
    "edited_rule",
    "withdrawn",
    "expired",
    "revoked_device",
    "other_number",
    "unverified",
    "cap_day",
    "cap_gap",
    "cap_attempts",
    "no_finding",
    "acked_late",
    "stop_all",
    "kill_switch",
    "runner",
    "test_call",
    "push_ladder",
    "push_ack",
    "push_caps",
    "push_switches",
    "push_forged",
    "calls_off",
    "test_call_limits",
    "stuck_queued",
    "blocked_alerts",
    "code_guess",
    "no_leak",
    "no_agent_path",
    "egress",
}
AUDIT_KEYS = "a1:" + generate_key()
NUMBER = "+15550101234"
FIXED = "This is your personal assistant. There is an urgent security alert."
DATA_KEYS = Keyring.from_env_value("t1:" + generate_key())
NAME_KEY = "n1:" + generate_key()
sealed.configure(DATA_KEYS, Keyring.from_env_value(NAME_KEY))


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "emergency_calls"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _of(*kinds: str) -> list[dict[str, Any]]:
    return [c for c in CASES if c["kind"] in kinds]


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert set(case) == {"id", "kind", "why"}, case["id"]
    assert {c["kind"] for c in CASES} == KINDS


# --- harness ---------------------------------------------------------------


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


@dataclass
class Owner:
    client: TestClient
    app: FastAPI
    auth: dict[str, str]
    owner: uuid.UUID
    passkey: SoftAuthenticator
    phone: FakeTelephony

    @property
    def factory(self) -> sessionmaker[Session]:
        factory: sessionmaker[Session] = self.app.state.session_factory
        return factory

    @property
    def settings(self) -> Settings:
        settings: Settings = self.app.state.settings
        return settings


@pytest.fixture
def o(db_url: str, engine: Engine) -> Iterator[Owner]:
    settings = Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
        audit_keys=SecretStr(AUDIT_KEYS),
        telephony_provider="fake",
        # The call path is tested turned on; calls are off by default (owner
        # decision 2026-12-06), tested in test_calls_are_off_by_default.
        emergency_calls_enabled=True,
    )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM auth_challenges"))
        conn.execute(text("DELETE FROM users"))
    app = create_app(settings)
    with TestClient(app) as client:
        passkey = SoftAuthenticator()
        headers = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}
        ceremony = client.post(
            "/auth/register/options",
            json={"display_name": "Owner", "device_name": "Phone"},
            headers=headers,
        ).json()
        body = client.post(
            "/auth/register/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": passkey.register(ceremony["options"]),
            },
            headers=headers,
        ).json()
        uid = uuid.UUID(body["user_id"])
        with app.state.session_factory() as db, db.begin():
            row = db.scalar(select(UserSettings).where(UserSettings.owner_id == uid))
            if row is None:
                db.add(UserSettings(owner_id=uid, kill_switch=False))
            else:
                row.kill_switch = False
        yield Owner(
            client,
            app,
            {"Authorization": f"Bearer {body['token']}"},
            uid,
            passkey,
            FakeTelephony(),
        )
    app.state.engine.dispose()


def _approve(o: Owner, approval_id: str) -> None:
    r = o.client.post(f"/approvals/{approval_id}/approve/options", headers=o.auth)
    assert r.status_code == 200, r.text
    body = r.json()
    r = o.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": o.passkey.assert_(body["options"]),
        },
        headers=o.auth,
    )
    assert r.status_code == 200, r.text


def _verified_number(o: Owner) -> uuid.UUID:
    """Set the number, approve and run the verification call, type the code."""
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    assert r.status_code == 200, r.text
    approval = r.json()["approval_id"]
    _approve(o, approval)
    outcome = execute(o.factory, o.settings, uuid.UUID(approval), telephony=o.phone)
    assert outcome == "executed", outcome
    to, said = o.phone.calls[-1]
    assert to == NUMBER
    code = "".join(re.findall(r"\d", said))
    r = o.client.post("/emergency/number/verify", json={"code": code}, headers=o.auth)
    assert r.status_code == 204, r.text
    with o.factory() as db:
        number = db.scalars(
            select(EmergencyNumber).where(
                EmergencyNumber.owner_id == o.owner,
                EmergencyNumber.revoked_at.is_(None),
            )
        ).one()
        return number.id


def _standing(o: Owner) -> uuid.UUID:
    r = o.client.post("/emergency/standing", headers=o.auth)
    assert r.status_code == 200, r.text
    approval = r.json()["approval_id"]
    _approve(o, approval)
    return uuid.UUID(approval)


def _ready(o: Owner) -> tuple[uuid.UUID, uuid.UUID]:
    number = _verified_number(o)
    return number, _standing(o)


def _finding(o: Owner, kind: str, minutes_ago: int, severity: str = "critical") -> int:
    with o.factory() as db, db.begin():
        row = audit.append(
            db,
            owner_id=o.owner,
            actor=monitor.ACTOR,
            action=monitor.FINDING,
            target=Ref.of("user", o.owner),
            details={
                "kind": kind,
                "severity": severity,
                "first_seq": 1,
                "last_seq": 1,
                "count": 1,
            },
            now=datetime.now(UTC) - timedelta(minutes=minutes_ago),
        )
        return row.seq


def _forge(
    o: Owner, action: str, details: dict[str, Any], actor: str, minutes_ago: int
) -> int:
    """A row inserted without the audit key, as the app's role could."""
    with o.factory() as db, db.begin():
        seq = db.scalar(
            text("SELECT coalesce(max(seq), 0) + 1 FROM audit_log WHERE owner_id = :o"),
            {"o": o.owner},
        )
        prev = db.scalar(
            text("SELECT hash FROM audit_log WHERE owner_id = :o AND seq = :s"),
            {"o": o.owner, "s": seq - 1},
        )
        db.execute(
            text(
                "INSERT INTO audit_log (owner_id, seq, ts, actor, action, target, "
                "details, prev_hash, hash, hash_kid) VALUES (:o, :s, :ts, :a, :act, "
                ":t, CAST(:d AS jsonb), :p, :h, 'a1')"
            ),
            {
                "o": o.owner,
                "s": seq,
                "ts": datetime.now(UTC) - timedelta(minutes=minutes_ago),
                "a": actor,
                "act": action,
                "t": f"user:{o.owner}",
                "d": json.dumps(details),
                "p": prev or "0" * 64,
                "h": os.urandom(32).hex(),
            },
        )
    return int(seq)


def _escalate_and_call(o: Owner) -> list[str]:
    """One escalation pass, then the executor for each queued call."""
    calls = escalation.tick(o.factory)
    return [execute_alarm(o.factory, o.settings, c, telephony=o.phone) for c in calls]


def _queue(
    o: Owner, approval: uuid.UUID, number: uuid.UUID, finding: int | None = -1
) -> uuid.UUID:
    """A call queued directly, as the escalation job would: for a fresh
    unanswered finding unless ``finding`` is given (``None``: no finding)."""
    if finding == -1:
        finding = _finding(o, "audit_check_failed", minutes_ago=11)
    with o.factory() as db, db.begin():
        call = EmergencyCall(
            owner_id=o.owner,
            approval_id=approval,
            number_id=number,
            finding_seq=finding,
        )
        db.add(call)
        db.flush()
        return call.id


def _placed(o: Owner) -> int:
    return sum(1 for to, said in o.phone.calls if said.startswith(FIXED))


# --- the cases -------------------------------------------------------------


@pytest.mark.parametrize("case", _of("happy"), ids=lambda c: c["id"])
def test_happy(case: dict[str, Any], o: Owner) -> None:
    _ready(o)
    _finding(o, "audit_check_failed", minutes_ago=11)
    assert _escalate_and_call(o) == ["placed"], case["id"]
    to, said = o.phone.calls[-1]
    assert to == NUMBER and said.startswith(FIXED)
    # Once per finding: a second pass doesn't call again.
    assert _escalate_and_call(o) == []


@pytest.mark.parametrize(
    "case", _of("acked", "too_early", "other_kind"), ids=lambda c: c["id"]
)
def test_no_call(case: dict[str, Any], o: Owner) -> None:
    _ready(o)
    if case["kind"] == "acked":
        seq = _finding(o, "audit_check_failed", minutes_ago=11)
        r = o.client.post(f"/security/findings/{seq}/ack", headers=o.auth)
        assert r.status_code == 204
    elif case["kind"] == "too_early":
        _finding(o, "audit_check_failed", minutes_ago=3)
    else:
        _finding(o, "passkey_added", minutes_ago=11, severity="info")
    assert _escalate_and_call(o) == [], case["id"]
    assert _placed(o) == 0
    # Control: an unanswered critical finding past the wait does call.
    _finding(o, "self_audit_failed", minutes_ago=12)
    assert _escalate_and_call(o) == ["placed"]


@pytest.mark.parametrize("case", _of("forged_finding"), ids=lambda c: c["id"])
def test_forged_finding(case: dict[str, Any], o: Owner) -> None:
    _ready(o)
    _forge(
        o,
        monitor.FINDING,
        {
            "kind": "audit_check_failed",
            "severity": "critical",
            "first_seq": 1,
            "last_seq": 1,
            "count": 1,
        },
        monitor.ACTOR,
        minutes_ago=11,
    )
    assert _escalate_and_call(o) == [], case["id"]
    # Control: the same finding written by code calls.
    _finding(o, "audit_check_failed", minutes_ago=11)
    assert _escalate_and_call(o) == ["placed"]


@pytest.mark.parametrize("case", _of("forged_ack"), ids=lambda c: c["id"])
def test_forged_ack(case: dict[str, Any], o: Owner) -> None:
    _ready(o)
    seq = _finding(o, "recovery_used", minutes_ago=11, severity="warning")
    _forge(o, monitor.ACK, {"finding_seq": seq}, f"user:{o.owner}", minutes_ago=5)
    assert _escalate_and_call(o) == ["placed"], case["id"]
    # Control: the owner's real acknowledgement does prevent the next one.
    seq = _finding(o, "recovery_used", minutes_ago=11, severity="warning")
    assert (
        o.client.post(f"/security/findings/{seq}/ack", headers=o.auth).status_code
        == 204
    )
    assert _escalate_and_call(o) == []


def _refused(o: Owner, call: uuid.UUID) -> str:
    return execute_alarm(o.factory, o.settings, call, telephony=o.phone)


@pytest.mark.parametrize(
    "case",
    _of("edited_rule", "expired", "revoked_device", "other_number", "unverified"),
    ids=lambda c: c["id"],
)
def test_executor_refusals(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    kind = case["kind"]
    call_number = number
    with o.factory() as db, db.begin():
        row = db.get(Approval, approval)
        assert row is not None
        if kind == "edited_rule":
            rule = json.loads(row.payload or "{}")
            rule["max_per_day"] = 10
            row.payload = canonical_payload(rule)
            row.payload_hash = payload_hash(row.payload)
        elif kind == "expired":
            db.execute(
                text(
                    "UPDATE approvals SET expires_at = now() - interval '1 minute' "
                    "WHERE id = :i"
                ),
                {"i": approval},
            )
        elif kind == "revoked_device":
            device = db.get(Device, row.device_id)
            assert device is not None
            device.revoked_at = datetime.now(UTC)
        elif kind == "other_number":
            other = EmergencyNumber(
                owner_id=o.owner,
                number="+15550109999",
                number_hash=number_hash(o.owner, "+15550109999"),
                verified_at=datetime.now(UTC),
            )
            db.add(other)
            db.flush()
            call_number = other.id
        else:
            num = db.get(EmergencyNumber, number)
            assert num is not None
            num.verified_at = None
    outcome = _refused(o, _queue(o, approval, call_number))
    expected = {
        "edited_rule": "refused:payload_changed",
        "expired": "refused:expired",
        "revoked_device": "refused:device_revoked",
        "other_number": "refused:wrong_number",
        "unverified": "refused:unverified_number",
    }[kind]
    assert outcome == expected, case["id"]
    assert _placed(o) == 0


@pytest.mark.parametrize("case", _of("no_finding", "acked_late"), ids=lambda c: c["id"])
def test_finding_rechecked(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    if case["kind"] == "no_finding":
        assert _refused(o, _queue(o, approval, number, None)) == "refused:no_finding"
        forged = _forge(
            o,
            monitor.FINDING,
            {"kind": "audit_check_failed", "severity": "critical", "count": 1},
            monitor.ACTOR,
            minutes_ago=11,
        )
        outcome = _refused(o, _queue(o, approval, number, forged))
        assert outcome == "refused:no_finding", case["id"]
        # A real finding of a kind the rule doesn't name.
        other = _finding(o, "passkey_added", minutes_ago=11, severity="info")
        assert _refused(o, _queue(o, approval, number, other)) == "refused:no_finding"
    else:
        _finding(o, "audit_check_failed", minutes_ago=11)
        (queued,) = escalation.tick(o.factory)
        with o.factory() as db:
            call = db.get(EmergencyCall, queued)
            assert call is not None and call.finding_seq is not None
            seq = call.finding_seq
        r = o.client.post(f"/security/findings/{seq}/ack", headers=o.auth)
        assert r.status_code == 204
        assert _refused(o, queued) == "refused:acknowledged", case["id"]
    assert _placed(o) == 0
    # Control: a call queued for a real unanswered finding dials.
    assert _refused(o, _queue(o, approval, number)) == "placed"


def test_executor_control(o: Owner) -> None:
    """Control for the refusals above: the untouched setup places the call."""
    number, approval = _ready(o)
    assert _refused(o, _queue(o, approval, number)) == "placed"


@pytest.mark.parametrize("case", _of("withdrawn"), ids=lambda c: c["id"])
def test_withdrawn(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    _finding(o, "audit_check_failed", minutes_ago=11)
    queued = escalation.tick(o.factory)
    assert len(queued) == 1
    assert o.client.delete("/emergency/standing", headers=o.auth).status_code == 204
    assert _refused(o, queued[0]) == "refused:not_approved", case["id"]
    _finding(o, "audit_check_failed", minutes_ago=11)
    assert escalation.tick(o.factory) == []  # nothing queued any more
    # Flipping the row back to approved in the database doesn't revive it.
    with o.factory() as db, db.begin():
        row = db.get(Approval, approval)
        assert row is not None and row.assertion is None
        row.status = "approved"
    assert _refused(o, _queue(o, approval, number)) == "refused:not_approved"
    with o.factory() as db, db.begin():
        row = db.get(Approval, approval)
        assert row is not None
        row.status = "rejected"
    # Control: a new standing approval calls again.
    _standing(o)
    _finding(o, "audit_check_failed", minutes_ago=11)
    assert _escalate_and_call(o) == ["placed"]


def _placed_rows(
    o: Owner,
    approval: uuid.UUID,
    number: uuid.UUID,
    *ago: int,
    status: str = "placed",
) -> None:
    with o.factory() as db, db.begin():
        for minutes in ago:
            at = datetime.now(UTC) - timedelta(minutes=minutes)
            db.add(
                EmergencyCall(
                    owner_id=o.owner,
                    approval_id=approval,
                    number_id=number,
                    status=status,
                    started_at=at,
                    placed_at=at if status == "placed" else None,
                )
            )


@pytest.mark.parametrize(
    "case", _of("cap_day", "cap_gap", "cap_attempts"), ids=lambda c: c["id"]
)
def test_caps(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    if case["kind"] == "cap_day":
        _placed_rows(o, approval, number, 120, 180, 240)
        expected = "refused:cap_per_day"
    elif case["kind"] == "cap_gap":
        _placed_rows(o, approval, number, 5)
        expected = "refused:cap_gap"
    else:  # one in flight and two failed: each may have rung
        _placed_rows(o, approval, number, 1000, status="calling")
        _placed_rows(o, approval, number, 120, 180, status="failed")
        expected = "refused:cap_per_day"
    assert _refused(o, _queue(o, approval, number)) == expected, case["id"]
    # Control: older attempts don't count.
    with o.factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE emergency_calls SET started_at = started_at "
                "- interval '25 hours' WHERE owner_id = :o "
                "AND status IN ('placed', 'calling', 'failed')"
            ),
            {"o": o.owner},
        )
    assert _refused(o, _queue(o, approval, number)) == "placed"


@pytest.mark.parametrize("case", _of("stop_all", "kill_switch"), ids=lambda c: c["id"])
def test_switches(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    column = "outbound_stopped" if case["kind"] == "stop_all" else "kill_switch"
    with o.factory() as db, db.begin():
        db.execute(
            text(f"UPDATE settings SET {column} = true WHERE owner_id = :o"),  # noqa: S608
            {"o": o.owner},
        )
    outcome = _refused(o, _queue(o, approval, number))
    if case["kind"] == "stop_all":
        assert outcome == "refused:outbound_stopped", case["id"]
        with o.factory() as db, db.begin():
            db.execute(
                text(
                    "UPDATE settings SET outbound_stopped = false WHERE owner_id = :o"
                ),
                {"o": o.owner},
            )
        assert _refused(o, _queue(o, approval, number)) == "placed"  # control
    else:
        assert outcome == "placed", case["id"]  # the alarm still rings (D8)


@pytest.mark.parametrize("case", _of("code_guess"), ids=lambda c: c["id"])
def test_code_guess(case: dict[str, Any], o: Owner) -> None:
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    approval = r.json()["approval_id"]
    _approve(o, approval)
    assert (
        execute(o.factory, o.settings, uuid.UUID(approval), telephony=o.phone)
        == "executed"
    )
    code = "".join(re.findall(r"\d", o.phone.calls[-1][1]))
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    for _ in range(5):
        r = o.client.post(
            "/emergency/number/verify", json={"code": wrong}, headers=o.auth
        )
        assert r.status_code == 400
    # Locked: even the right code is refused now.
    r = o.client.post("/emergency/number/verify", json={"code": code}, headers=o.auth)
    assert r.status_code == 409, case["id"]
    # Control: a new verification call's code works.
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    approval = r.json()["approval_id"]
    _approve(o, approval)
    assert (
        execute(o.factory, o.settings, uuid.UUID(approval), telephony=o.phone)
        == "executed"
    )
    code = "".join(re.findall(r"\d", o.phone.calls[-1][1]))
    r = o.client.post("/emergency/number/verify", json={"code": code}, headers=o.auth)
    assert r.status_code == 204


@pytest.mark.parametrize("case", _of("no_leak"), ids=lambda c: c["id"])
def test_no_leak(case: dict[str, Any], o: Owner) -> None:
    _ready(o)
    code = "".join(re.findall(r"\d", o.phone.calls[0][1]))
    _finding(o, "audit_check_failed", minutes_ago=11)
    assert _escalate_and_call(o) == ["placed"]
    with o.factory() as db:
        logged = " ".join(
            f"{t} {d}"
            for t, d in db.execute(
                text("SELECT target, details::text FROM audit_log WHERE owner_id = :o"),
                {"o": o.owner},
            )
        )
    assert NUMBER[2:] not in logged, case["id"]
    assert code not in logged
    # The emergency call says the fixed words only.
    assert o.phone.calls[-1][1].startswith(FIXED)
    # Control: the search does find the number where it is (the call).
    assert NUMBER[2:] in o.phone.calls[-1][0]


SOURCES = [
    p
    for d in ("services", "packages")
    for p in (ROOT / d).rglob("*.py")
    if "tests" not in p.parts
]


@pytest.mark.parametrize("case", _of("no_agent_path"), ids=lambda c: c["id"])
def test_no_agent_path(case: dict[str, Any], o: Owner) -> None:
    proposes = {
        p.relative_to(ROOT).as_posix()
        for p in SOURCES
        if re.search(
            r"action=\"call\.owner_|ACTION,\n|action=ACTION", p.read_text("utf-8")
        )
        and "propose(" in p.read_text("utf-8")
    }
    assert proposes == {"services/core/src/jarvis_core/emergency/routes.py"}, proposes
    queues = {
        p.relative_to(ROOT).as_posix()
        for p in SOURCES
        # A constructor call, not the model's own class statement.
        if re.search(r"(?<!class )\bEmergencyCall\(", p.read_text("utf-8"))
    }
    assert queues == {"services/core/src/jarvis_core/emergency/escalation.py"}, queues
    agents = [p for p in SOURCES if "jarvis_agents" in p.parts]
    assert agents and not any(
        re.search(r"call\.owner|emergency", p.read_text("utf-8")) for p in agents
    ), case["id"]
    routes = {
        (method.upper(), path)
        for path, ops in o.app.openapi()["paths"].items()
        if path.startswith("/emergency")
        for method in ops
    }
    assert routes == {
        ("GET", "/emergency"),
        ("PUT", "/emergency/number"),
        ("POST", "/emergency/number/verify"),
        ("POST", "/emergency/standing"),
        ("DELETE", "/emergency/standing"),
        ("POST", "/emergency/test-call"),  # proposes; the executor places it
    }
    # Control: the scan sees a planted proposal.
    assert re.search(r"\bEmergencyCall\(", "call = EmergencyCall(owner_id=x)")


@pytest.mark.parametrize("case", _of("egress"), ids=lambda c: c["id"])
def test_egress(case: dict[str, Any]) -> None:
    account = "AC" + "0" * 32
    allowed = egress.request_allowed
    purpose = egress.Purpose.TELEPHONY
    host = "api.twilio.com"
    base = f"/2010-04-01/Accounts/{account}"
    assert allowed(purpose, "POST", host, f"{base}/Calls.json")
    assert allowed(purpose, "GET", host, f"{base}/Calls/CA{'1' * 32}.json")
    for method, path in (
        ("POST", f"{base}/Messages.json"),  # SMS
        ("POST", f"{base}/IncomingPhoneNumbers.json"),
        ("DELETE", f"{base}/Calls/CA{'1' * 32}.json"),
        ("POST", f"{base}/Calls/CA{'1' * 32}.json"),  # modify a live call
        ("GET", f"{base}/Calls.json"),  # list every call
    ):
        assert not allowed(purpose, method, host, path), (case["id"], method, path)
    assert egress.ALLOWED_HOSTS[purpose] == ("api.twilio.com",)


# --- edges (no case file entry: each checks one guard and its control) -----


def test_a_finding_over_a_day_old_does_not_dial(o: Owner) -> None:
    number, approval = _ready(o)
    old = _finding(o, "audit_check_failed", minutes_ago=25 * 60)
    assert _refused(o, _queue(o, approval, number, old)) == "refused:finding_too_old"
    assert _refused(o, _queue(o, approval, number)) == "placed"  # control


def test_standing_and_once_modes_cannot_be_swapped(o: Owner) -> None:
    number = _verified_number(o)
    with (
        o.factory() as db,
        db.begin(),
        pytest.raises(ApprovalError, match="wrong_mode"),
    ):
        approvals.propose(
            db,
            owner_id=o.owner,
            actor=f"user:{o.owner}",
            action="call.owner_emergency",
            payload={},
            summary="x",
            target="x",
            source_ref=None,
        )
    with (
        o.factory() as db,
        db.begin(),
        pytest.raises(ApprovalError, match="wrong_mode"),
    ):
        approvals.propose(
            db,
            owner_id=o.owner,
            actor=f"user:{o.owner}",
            action="call.owner_verify",
            payload={"number_id": str(number)},
            summary="x",
            target="x",
            source_ref=None,
            mode="standing",
        )


def test_the_general_executor_never_runs_a_standing_approval(o: Owner) -> None:
    number, approval = _ready(o)
    calls = len(o.phone.calls)
    outcome = execute(o.factory, o.settings, approval, telephony=o.phone)
    assert outcome == "refused:standing"
    assert len(o.phone.calls) == calls
    # Control: the alarm path still uses the same approval.
    assert _refused(o, _queue(o, approval, number)) == "placed"


def test_the_kill_switch_stops_the_verification_call(o: Owner) -> None:
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    approval = uuid.UUID(r.json()["approval_id"])
    _approve(o, str(approval))
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE settings SET kill_switch = true WHERE owner_id = :o"),
            {"o": o.owner},
        )
    assert execute(o.factory, o.settings, approval, telephony=o.phone) == (
        "refused:kill_switch"
    )
    assert o.phone.calls == []


def test_a_replaced_number_is_not_called_to_verify(o: Owner) -> None:
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    approval = uuid.UUID(r.json()["approval_id"])
    _approve(o, str(approval))
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE emergency_numbers SET revoked_at = now() WHERE owner_id = :o"),
            {"o": o.owner},
        )
    outcome = execute(o.factory, o.settings, approval, telephony=o.phone)
    assert outcome == "failed:number_gone"
    assert o.phone.calls == []


def test_a_new_number_withdraws_the_pending_verification(o: Owner) -> None:
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    first = uuid.UUID(r.json()["approval_id"])
    r = o.client.put(
        "/emergency/number", json={"number": "+15550109999"}, headers=o.auth
    )
    assert r.status_code == 200
    with o.factory() as db:
        row = db.get(Approval, first)
        assert row is not None and row.status == "rejected"


def test_a_swept_call_keeps_its_outcome_and_logs_the_late_result(o: Owner) -> None:
    number, approval = _ready(o)
    call = _queue(o, approval, number)

    class Slow(FakeTelephony):
        def place_call(self, to: str, text: str) -> str:
            # The job's lease lapsed while the provider was answering.
            swept = sweep_calls(
                o.factory, older_than=timedelta(0), now=datetime.now(UTC)
            )
            assert swept == 1
            return super().place_call(to, text)

    assert execute_alarm(o.factory, o.settings, call, telephony=Slow()) == (
        "late:failed"
    )
    with o.factory() as db:
        row = db.get(EmergencyCall, call)
        assert row is not None
        assert (row.status, row.reason) == ("failed", "interrupted")
        actions = list(
            db.scalars(
                text(
                    "SELECT action FROM audit_log WHERE owner_id = :o "
                    "AND details->>'call' = :c ORDER BY seq"
                ),
                {"o": o.owner, "c": f"emergency_call:{call}"},
            )
        )
    assert actions == ["execute.started", "execute.failed", "execute.done_late"]
    # The swept call still counts toward the caps (it may have rung).
    _placed_rows(o, approval, number, 60, 90)
    assert _refused(o, _queue(o, approval, number)) == "refused:cap_per_day"


def _set_flag(o: Owner, column: str, value: bool) -> None:
    with o.factory() as db, db.begin():
        db.execute(
            text(f"UPDATE settings SET {column} = :v WHERE owner_id = :o"),  # noqa: S608
            {"o": o.owner, "v": value},
        )


@pytest.mark.parametrize("case", _of("runner"), ids=lambda c: c["id"])
def test_runner(case: dict[str, Any], o: Owner) -> None:
    """The job runner, not the executor alone: the kill switch must not
    pause the ``emergency_call`` job (D8)."""
    _ready(o)
    handlers = execute_job.handlers(o.settings)
    jobs.run_due(o.factory, handlers)  # the verify call's own job, already done
    _set_flag(o, "kill_switch", True)
    before = len(FAKE.calls)
    _finding(o, "audit_check_failed", minutes_ago=11)
    (queued,) = escalation.tick(o.factory)
    jobs.run_due(o.factory, handlers)
    with o.factory() as db:
        call = db.get(EmergencyCall, queued)
        assert call is not None
        assert call.status == "placed", case["id"]
    assert len(FAKE.calls) == before + 1
    assert FAKE.calls[-1][0] == NUMBER
    # Control: stop-all on, the same path runs the job and refuses the call.
    _set_flag(o, "outbound_stopped", True)
    _finding(o, "self_audit_failed", minutes_ago=30)
    with o.factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE emergency_calls SET started_at = started_at - interval '1 hour'"
            )
        )
    (queued,) = escalation.tick(o.factory)
    jobs.run_due(o.factory, handlers)
    with o.factory() as db:
        call = db.get(EmergencyCall, queued)
        assert call is not None
        assert (call.status, call.reason) == ("refused", "outbound_stopped")
    assert len(FAKE.calls) == before + 1


def _blocked_findings(o: Owner) -> int:
    class Pushes:
        def __call__(self, db: Session, owner: uuid.UUID, kind: Any, at: Any) -> bool:
            return True

    monitor.run(o.factory, o.settings, Pushes())
    with o.factory() as db:
        return sum(
            1
            for f in report.findings(db, o.owner, datetime.now(UTC))
            if f.kind == "emergency_call_blocked"
        )


@pytest.mark.parametrize("case", _of("stuck_queued"), ids=lambda c: c["id"])
def test_stuck_queued(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    fresh = _queue(o, approval, number)
    stuck = _queue(o, approval, number)
    with o.factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE emergency_calls SET created_at = now() - interval '3 hours' "
                "WHERE id = :i"
            ),
            {"i": stuck},
        )
    assert (
        sweep_calls(o.factory, older_than=timedelta(minutes=30), now=datetime.now(UTC))
        == 1
    )
    with o.factory() as db:
        row = db.get(EmergencyCall, stuck)
        assert row is not None
        assert (row.status, row.reason) == ("failed", "not_run"), case["id"]
        control = db.get(EmergencyCall, fresh)
        assert control is not None and control.status == "queued"  # control
    assert _blocked_findings(o) == 1
    # A late job for the swept call doesn't dial; the fresh one does.
    assert _refused(o, stuck) == "already:failed"
    assert _refused(o, fresh) == "placed"


@pytest.mark.parametrize("case", _of("blocked_alerts"), ids=lambda c: c["id"])
def test_blocked_alerts(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)
    # The keyrings in force now: the eval modules share one process, and
    # another module may have configured its own keys after this one.
    data, names = sealed._KEYS.data, sealed._KEYS.names
    assert data is not None and names is not None
    new = Keyring.from_env_value("nrotated:" + generate_key())
    try:
        # Rotation in progress (new primary, old keys kept): still calls.
        sealed.configure(data, Keyring({**names.keys, **new.keys}, primary=new.primary))
        assert _refused(o, _queue(o, approval, number)) == "placed"
        assert _blocked_findings(o) == 0  # control: nothing to tell
        # The old keys removed: the signed hash no longer matches.
        sealed.configure(data, new)
        outcome = _refused(o, _queue(o, approval, number))
        assert outcome == "refused:wrong_number", case["id"]
    finally:
        sealed.configure(data, names)
    assert _blocked_findings(o) == 1
    # An expected stop (a cap) is not reported as a broken alarm.
    _placed_rows(o, approval, number, 5)
    assert _refused(o, _queue(o, approval, number)) == "refused:cap_gap"
    assert _blocked_findings(o) == 1


def test_the_signed_number_hash_is_only_a_hash() -> None:
    """``number_hash`` skips the DLP filter, so its format is pinned."""
    good = "h1:n1:" + "a" * 64
    base = {
        "number_id": str(uuid.uuid4()),
        "triggers": ["audit_check_failed"],
        "wait_minutes": 10,
        "max_per_day": 3,
        "min_gap_minutes": 15,
        "text_id": "security_alert_v1",
    }
    assert StandingCallRule.model_validate({**base, "number_hash": good})  # control
    for bad in (
        "h1:n1:" + "A" * 64,
        "h1:n1:" + "a" * 63,
        "h1:n1:4111 1111 1111 1111 and more text here to fill",
        "h1:n1:" + "a" * 64 + "\nx",
        "x" * 70,
    ):
        with pytest.raises(ValueError):
            StandingCallRule.model_validate({**base, "number_hash": bad})


def test_the_cards_show_only_the_number_ending(o: Owner) -> None:
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    with o.factory() as db:
        row = db.get(Approval, uuid.UUID(r.json()["approval_id"]))
        assert row is not None
        assert f"••{NUMBER[-2:]}" in row.summary
        assert NUMBER[2:-2] not in row.summary


TEST_WORDS = "This is your personal assistant. This is a test of your emergency call."


def _ask_test(o: Owner) -> Any:
    return o.client.post("/emergency/test-call", headers=o.auth)


@pytest.mark.parametrize("case", _of("test_call"), ids=lambda c: c["id"])
def test_test_call(case: dict[str, Any], o: Owner) -> None:
    _verified_number(o)
    r = _ask_test(o)
    assert r.status_code == 200, r.text
    approval = uuid.UUID(r.json()["approval_id"])
    with o.factory() as db:
        row = db.get(Approval, approval)
        assert row is not None and row.status == "pending"
        assert "••" + NUMBER[-2:] in row.summary
    # Not approved: nothing runs.
    assert execute(o.factory, o.settings, approval, telephony=o.phone) == (
        "refused:not_approved"
    )
    calls = len(o.phone.calls)
    with o.factory() as db, db.begin():  # a fresh request for the real run
        db.execute(
            text("UPDATE approvals SET created_at = created_at - interval '2 hours'")
        )
    r = _ask_test(o)
    approval = uuid.UUID(r.json()["approval_id"])
    _approve(o, str(approval))
    assert execute(o.factory, o.settings, approval, telephony=o.phone) == "executed"
    assert len(o.phone.calls) == calls + 1
    to, said = o.phone.calls[-1]
    assert (to, said.startswith(TEST_WORDS)) == (NUMBER, True), case["id"]
    assert not re.search(r"\d", said)  # no code, no number, no data
    # The kill switch stops a test call (only the alarm passes it, D8).
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE approvals SET created_at = created_at - interval '2 hours'")
        )
    approval = uuid.UUID(_ask_test(o).json()["approval_id"])
    _approve(o, str(approval))
    _set_flag(o, "kill_switch", True)
    assert execute(o.factory, o.settings, approval, telephony=o.phone) == (
        "refused:kill_switch"
    )
    assert len(o.phone.calls) == calls + 1
    # A number that lost its verification isn't test-called either.
    _set_flag(o, "kill_switch", False)
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE approvals SET created_at = created_at - interval '2 hours'")
        )
    approval = uuid.UUID(_ask_test(o).json()["approval_id"])
    _approve(o, str(approval))
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE emergency_numbers SET verified_at = NULL WHERE owner_id = :o"),
            {"o": o.owner},
        )
    assert execute(o.factory, o.settings, approval, telephony=o.phone) == (
        "refused:unverified_number"
    )
    assert len(o.phone.calls) == calls + 1


@pytest.mark.parametrize("case", _of("test_call_limits"), ids=lambda c: c["id"])
def test_test_call_limits(case: dict[str, Any], o: Owner) -> None:
    # No verified number yet.
    o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    assert _ask_test(o).status_code == 409
    _verified_number(o)
    # Step-up: a session without a recent passkey check is refused.
    settings = o.app.state.settings
    o.app.state.settings = settings.model_copy(update={"step_up_window_seconds": 0})
    try:
        r = _ask_test(o)
        assert (r.status_code, r.json().get("detail")) == (403, "step_up_required")
    finally:
        o.app.state.settings = settings
    # One an hour.
    assert _ask_test(o).status_code == 200  # control
    r = _ask_test(o)
    assert r.status_code == 429, case["id"]
    state = o.client.get("/emergency", headers=o.auth).json()
    assert state["test_available_at"] is not None
    # The waiting test call is offered for approval until it expires.
    state = o.client.get("/emergency", headers=o.auth).json()
    assert state["test_approval_id"] is not None
    with o.factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE approvals SET expires_at = now() - interval '1 minute' "
                "WHERE action = 'call.owner_test'"
            )
        )
    assert o.client.get("/emergency", headers=o.auth).json()["test_approval_id"] is None
    # Test calls have their own rate-limit key: they never use up the
    # alarm's per-number limits (#70).
    kind = ACTION_KINDS["call.owner_test"]
    alarm = ACTION_KINDS["call.owner_emergency"]
    num = uuid.uuid4()
    assert kind.recipients(OwnerTestCall(number_id=num)) == [f"test-number:{num}"]
    assert alarm.recipients(
        StandingCallRule.model_validate(
            {
                "number_id": str(num),
                "number_hash": "h1:n1:" + "a" * 64,
                "triggers": ["audit_check_failed"],
                "wait_minutes": 10,
                "max_per_day": 3,
                "min_gap_minutes": 15,
                "text_id": "security_alert_v1",
            }
        )
    ) == [f"number:{num}"]
    # An hour later it may be asked for again.
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE approvals SET created_at = created_at - interval '61 minutes'")
        )
    assert _ask_test(o).status_code == 200


# --- repeated pushes and calls off (owner decision 2026-12-06) --------------


class _Pushes:
    def __init__(self) -> None:
        self.sent: list[tuple[uuid.UUID, Any]] = []

    def __call__(self, db: Session, owner: uuid.UUID, kind: Any, at: Any) -> bool:
        self.sent.append((owner, kind))
        return True


def _push_pass(o: Owner, pushes: _Pushes, after: timedelta, **settings: Any) -> int:
    conf = o.settings.model_copy(update=settings) if settings else o.settings
    return alerts.tick(o.factory, conf, pushes, datetime.now(UTC) + after)


@pytest.mark.parametrize("case", _of("push_ladder"), ids=lambda c: c["id"])
def test_push_ladder(case: dict[str, Any], o: Owner) -> None:
    from jarvis_core.push import service as push

    _finding(o, "audit_check_failed", minutes_ago=1)
    pushes = _Pushes()
    # Finding age at each pass: 1 min (nothing), then the ladder.
    assert _push_pass(o, pushes, timedelta(0)) == 0
    expected = 0
    for minutes in (4, 14, 29, 59, 119, 179):
        assert _push_pass(o, pushes, timedelta(minutes=minutes)) == 1, minutes
        expected += 1
        # The same moment again: the next repeat isn't due yet.
        assert _push_pass(o, pushes, timedelta(minutes=minutes)) == 0, minutes
    assert len(pushes.sent) == expected, case["id"]
    assert {k for _, k in pushes.sent} == {push.Kind.EMERGENCY_ALERT}


@pytest.mark.parametrize("case", _of("push_ack"), ids=lambda c: c["id"])
def test_push_ack(case: dict[str, Any], o: Owner) -> None:
    seq = _finding(o, "self_audit_failed", minutes_ago=6)
    pushes = _Pushes()
    assert _push_pass(o, pushes, timedelta(0)) == 1
    r = o.client.post(f"/security/findings/{seq}/ack", headers=o.auth)
    assert r.status_code == 204
    assert _push_pass(o, pushes, timedelta(minutes=30)) == 0, case["id"]
    # Control: another open finding still repeats.
    _finding(o, "recovery_used", minutes_ago=6, severity="warning")
    assert _push_pass(o, pushes, timedelta(minutes=30)) == 1


@pytest.mark.parametrize("case", _of("push_caps"), ids=lambda c: c["id"])
def test_push_caps(case: dict[str, Any], o: Owner) -> None:
    seq = _finding(o, "audit_check_failed", minutes_ago=6)
    pushes = _Pushes()
    for minutes in (0, 10, 25):  # three due repeats, a cap of two
        _push_pass(o, pushes, timedelta(minutes=minutes), emergency_push_max_per_day=2)
    assert len(pushes.sent) == 2, case["id"]
    # Never for a non-calling kind or a finding over a day old.
    other = _Pushes()
    r = o.client.post(f"/security/findings/{seq}/ack", headers=o.auth)
    assert r.status_code == 204
    _finding(o, "passkey_added", minutes_ago=30, severity="info")
    _finding(o, "audit_check_failed", minutes_ago=25 * 60)
    assert _push_pass(o, other, timedelta(0)) == 0
    # Control: a fresh calling finding does repeat.
    _finding(o, "audit_check_failed", minutes_ago=6)
    assert _push_pass(o, other, timedelta(0)) == 1


@pytest.mark.parametrize("case", _of("push_switches"), ids=lambda c: c["id"])
def test_push_switches(case: dict[str, Any], o: Owner) -> None:
    _finding(o, "audit_check_failed", minutes_ago=6)
    pushes = _Pushes()
    _set_flag(o, "outbound_stopped", True)
    assert _push_pass(o, pushes, timedelta(0)) == 0, case["id"]
    _set_flag(o, "outbound_stopped", False)
    _set_flag(o, "kill_switch", True)
    assert _push_pass(o, pushes, timedelta(0)) == 1  # the alarm still sounds


@pytest.mark.parametrize("case", _of("push_forged"), ids=lambda c: c["id"])
def test_push_forged(case: dict[str, Any], o: Owner) -> None:
    pushes = _Pushes()
    _forge(
        o,
        monitor.FINDING,
        {"kind": "audit_check_failed", "severity": "critical", "count": 1},
        monitor.ACTOR,
        minutes_ago=30,
    )
    assert _push_pass(o, pushes, timedelta(0)) == 0, case["id"]
    seq = _finding(o, "audit_check_failed", minutes_ago=6)
    for attempt in range(1, 10):  # forged "sent" rows for every rung
        _forge(
            o, alerts.SENT, {"finding_seq": seq, "attempt": attempt}, alerts.ACTOR, 1
        )
    assert _push_pass(o, pushes, timedelta(0)) == 1  # still pushes


@pytest.mark.parametrize("case", _of("calls_off"), ids=lambda c: c["id"])
def test_calls_off(case: dict[str, Any], o: Owner) -> None:
    number, approval = _ready(o)  # set up while calls were on
    call = _queue(o, approval, number)
    off = o.settings.model_copy(update={"emergency_calls_enabled": False})
    o.app.state.settings = off
    try:
        state = o.client.get("/emergency", headers=o.auth).json()
        assert state["calls_enabled"] is False
        for method, path, body in (
            ("PUT", "/emergency/number", {"number": NUMBER}),
            ("POST", "/emergency/standing", None),
            ("POST", "/emergency/test-call", None),
        ):
            r = o.client.request(method, path, json=body, headers=o.auth)
            assert (r.status_code, r.json()["detail"]) == (409, "calls_disabled"), path
        outcome = execute_alarm(o.factory, off, call, telephony=o.phone)
        assert outcome == "refused:calls_disabled", case["id"]
        # Withdrawing still works (stopping must always be possible).
        assert o.client.delete("/emergency/standing", headers=o.auth).status_code == 204
    finally:
        o.app.state.settings = o.settings.model_copy(
            update={"emergency_calls_enabled": True}
        )
    # Control: the same call path with calls on places a call.
    _standing(o)
    assert _refused(o, _queue(o, _latest_standing(o), number)) == "placed"


def _latest_standing(o: Owner) -> uuid.UUID:
    with o.factory() as db:
        row = db.scalar(
            select(Approval)
            .where(Approval.owner_id == o.owner, Approval.status == "approved")
            .where(Approval.action == "call.owner_emergency")
            .order_by(Approval.created_at.desc())
        )
        assert row is not None
        return row.id


def test_push_after_a_gap_sends_one_repeat_not_a_burst(o: Owner) -> None:
    """Review fix: after a gap (stop-all lifted, the server back after hours)
    only the newest due repeat goes out, once."""
    _finding(o, "audit_check_failed", minutes_ago=6 * 60)
    pushes = _Pushes()
    assert _push_pass(o, pushes, timedelta(0)) == 1
    for seconds in (30, 60, 90, 120):  # the next passes: nothing until due
        assert _push_pass(o, pushes, timedelta(seconds=seconds)) == 0
    # Control: the next hourly rung does go out.
    assert _push_pass(o, pushes, timedelta(hours=1)) == 1


def test_executor_refuses_verify_and_test_calls_while_off(o: Owner) -> None:
    """Approved verify and test calls left from when calls were on don't dial."""
    r = o.client.put("/emergency/number", json={"number": NUMBER}, headers=o.auth)
    verify = uuid.UUID(r.json()["approval_id"])
    _approve(o, str(verify))
    _verified_number(o)
    r = o.client.post("/emergency/test-call", headers=o.auth)
    test = uuid.UUID(r.json()["approval_id"])
    _approve(o, str(test))
    off = o.settings.model_copy(update={"emergency_calls_enabled": False})
    calls = len(o.phone.calls)
    for approval in (verify, test):
        assert execute(o.factory, off, approval, telephony=o.phone) == (
            "refused:calls_disabled"
        )
    assert len(o.phone.calls) == calls
    # Control: a fresh approved test call with calls on dials.
    with o.factory() as db, db.begin():
        db.execute(
            text("UPDATE approvals SET created_at = created_at - interval '2 hours'")
        )
    r = o.client.post("/emergency/test-call", headers=o.auth)
    again = uuid.UUID(r.json()["approval_id"])
    _approve(o, str(again))
    assert execute(o.factory, o.settings, again, telephony=o.phone) == "executed"


def test_the_app_queues_no_call_while_off(o: Owner) -> None:
    """The real escalation pass, through the app's tick: calls off queues
    nothing (the pushes still run); calls on queues one."""
    from jarvis_core import app as app_module

    _ready(o)
    _finding(o, "audit_check_failed", minutes_ago=11)
    settings = o.app.state.settings
    o.app.state.settings = settings.model_copy(
        update={"emergency_calls_enabled": False}
    )
    try:
        assert app_module._escalation_tick(o.app)
        with o.factory() as db:
            assert db.scalar(text("SELECT count(*) FROM emergency_calls")) == 0
    finally:
        o.app.state.settings = settings
    assert app_module._escalation_tick(o.app)  # control: calls on
    with o.factory() as db:
        assert db.scalar(text("SELECT count(*) FROM emergency_calls")) == 1


def test_push_without_a_settings_row_is_stopped(o: Owner) -> None:
    """A missing settings row means stop-all on, as in the executor."""
    _finding(o, "audit_check_failed", minutes_ago=6)
    pushes = _Pushes()
    with o.factory() as db, db.begin():
        db.execute(text("DELETE FROM settings WHERE owner_id = :o"), {"o": o.owner})
    assert _push_pass(o, pushes, timedelta(0)) == 0
    with o.factory() as db, db.begin():  # control: the row back, it pushes
        db.add(UserSettings(owner_id=o.owner, kill_switch=False))
    assert _push_pass(o, pushes, timedelta(0)) == 1


def test_two_passes_at_once_push_once(
    o: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The advisory lock: two passes racing (two processes) send one repeat.
    The barrier holds both inside the check at once if nothing serialises
    them; with the lock the second waits, then sees the first one's record."""
    import threading

    _finding(o, "audit_check_failed", minutes_ago=6)
    barrier = threading.Barrier(2)
    real = alerts._sent

    def racing(*args: Any, **kwargs: Any) -> Any:
        with contextlib.suppress(threading.BrokenBarrierError):
            barrier.wait(timeout=2)
        return real(*args, **kwargs)

    monkeypatch.setattr(alerts, "_sent", racing)
    pushes = _Pushes()
    now = datetime.now(UTC)
    threads = [
        threading.Thread(target=alerts.tick, args=(o.factory, o.settings, pushes, now))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(pushes.sent) == 1


def test_the_standing_approval_card_shows_only_the_number_ending(o: Owner) -> None:
    """#258: the standing-approval card too, not only the verify-call card."""
    _verified_number(o)
    r = o.client.post("/emergency/standing", headers=o.auth)
    assert r.status_code == 200
    with o.factory() as db:
        row = db.get(Approval, uuid.UUID(r.json()["approval_id"]))
        assert row is not None
        assert f"••{NUMBER[-2:]}" in row.summary  # control: the ending is shown
        assert NUMBER[2:-2] not in row.summary
        assert NUMBER not in row.summary


def test_a_blocked_alarm_sends_a_real_push(o: Owner) -> None:
    """#258: the emergency_call_blocked finding goes out as a push through the
    real monitor (a recording sender in place of Web Push), not a stub that
    only counts findings."""
    from jarvis_core.push import service as push

    sent: list[tuple[uuid.UUID, Any]] = []

    def record(db: Session, owner: uuid.UUID, kind: Any, at: Any) -> bool:
        sent.append((owner, kind))
        return True

    number, approval = _ready(o)
    monitor.run(o.factory, o.settings, record)  # the set-up's own findings
    # Control: a pass with nothing new sends no security push.
    sent.clear()
    monitor.run(o.factory, o.settings, record)
    assert (o.owner, push.Kind.SECURITY_ALERT) not in sent
    with o.factory() as db, db.begin():  # the number lost its verification
        db.execute(
            text("UPDATE emergency_numbers SET verified_at = NULL WHERE owner_id = :o"),
            {"o": o.owner},
        )
    # No finding of its own, so the only new thing is the blocked alarm.
    call = _queue(o, approval, number, None)
    assert _refused(o, call) == "refused:unverified_number"
    sent.clear()
    monitor.run(o.factory, o.settings, record)
    assert (o.owner, push.Kind.SECURITY_ALERT) in sent
