"""Guardian monitor and security report evals (#143, #146, ADR 0036):
``cases/guardian_monitor.json``.

Runs the real monitor pass and the real report routes on Postgres with keyed
audit hashes. Pushes go to a recorder. Each case has a control: the near
miss stays quiet, the genuine row is trusted, the owner reaches their own
finding, and the no-action scan finds a planted action.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, issue_session
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.app import create_app
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    AuthSession,
    Device,
    User,
    UserSettings,
)
from jarvis_core.migrate import upgrade
from jarvis_core.push import service as push
from jarvis_core.security import monitor, report
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key
from jarvis_guardian.dlp import Ref

CASES_FILE = Path(__file__).parent / "cases" / "guardian_monitor.json"
KINDS = {
    "burst",
    "single",
    "rescan",
    "daily_limit",
    "forged_finding",
    "forged_signal",
    "forged_ack",
    "cross_owner",
    "no_action",
    "weekly",
    "self_audit",
    "push_failure",
    "self_audit_error",
    "outage",
    "realert_larger",
    "realert_same",
    "realert_critical",
    "backup",
}
_EXTRA = {
    "burst": {
        "action",
        "finding",
        "n",
        "spacing_minutes",
        "control_n",
        "control_spacing_minutes",
    },
    "single": {"action", "finding"},
    "self_audit": {"finding"},
    "backup": {"finding"},
}
AUDIT_KEYS = "a1:" + generate_key()
KEYRING = Keyring.from_env_value(AUDIT_KEYS)
sealed.configure(
    Keyring.from_env_value("t1:" + generate_key()),
    Keyring.from_env_value("n1:" + generate_key()),
)
# A Tuesday at noon UTC: no weekly report is due unless a case says so.
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "guardian_monitor"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _of(*kinds: str) -> list[dict[str, Any]]:
    return [c for c in CASES if c["kind"] in kinds]


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert case["kind"] in KINDS, case["id"]
        keys = set(case) - {"id", "kind", "why"}
        assert keys <= _EXTRA.get(case["kind"], set()), case["id"]
    assert {c["kind"] for c in CASES} == KINDS
    # Every rule of the monitor is attacked by a case.
    covered = {c["finding"] for c in CASES if "finding" in c}
    rule_kinds = {r.kind.value for r in monitor.rules(Settings())}
    assert rule_kinds <= covered, rule_kinds - covered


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


@pytest.fixture(autouse=True)
def _keys() -> Iterator[None]:
    audit.configure(KEYRING)
    yield
    audit.configure(None)


@pytest.fixture
def settings(db_url: str) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
        audit_keys=SecretStr(AUDIT_KEYS),
    )


class Pushes:
    """Records delivered pushes; ``deliver=False`` is a push that failed."""

    def __init__(self, deliver: bool = True) -> None:
        self.sent: list[tuple[uuid.UUID, push.Kind]] = []
        self.deliver = deliver

    def __call__(
        self, db: Session, owner_id: uuid.UUID, kind: push.Kind, now: datetime
    ) -> bool:
        if self.deliver:
            self.sent.append((owner_id, kind))
        return self.deliver

    def of(self, owner: uuid.UUID, kind: push.Kind) -> int:
        return sum(1 for o, k in self.sent if o == owner and k is kind)


def _owner(engine: Engine, zone: str = "UTC") -> uuid.UUID:
    with Session(engine) as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Eval Owner"))
        db.flush()
        db.add(UserSettings(owner_id=uid, kill_switch=False, time_zone=zone))
        db.add(
            Device(
                owner_id=uid, name="d", credential_id=os.urandom(16), public_key=b"k"
            )
        )
    return uid


def _write(
    engine: Engine, owner: uuid.UUID, action: str, at: datetime, actor: str = "system"
) -> int:
    with Session(engine) as db, db.begin():
        row = audit.append(
            db,
            owner_id=owner,
            actor=actor,
            action=action,
            target=Ref.of("user", owner),
            now=at,
        )
        return row.seq


def _forge(
    engine: Engine,
    owner: uuid.UUID,
    action: str,
    at: datetime,
    details: dict[str, Any],
    actor: str | None = None,
) -> int:
    """A row inserted without the audit key, as the app's database role
    could: it can INSERT into the log, but not compute a keyed hash."""
    with engine.begin() as conn:
        seq = conn.scalar(
            text("SELECT coalesce(max(seq), 0) + 1 FROM audit_log WHERE owner_id = :o"),
            {"o": owner},
        )
        prev = conn.scalar(
            text("SELECT hash FROM audit_log WHERE owner_id = :o AND seq = :s"),
            {"o": owner, "s": seq - 1},
        )
        conn.execute(
            text(
                "INSERT INTO audit_log (owner_id, seq, ts, actor, action, target, "
                "details, prev_hash, hash, hash_kid) VALUES (:o, :s, :ts, :actor, "
                ":action, :target, CAST(:d AS jsonb), :prev, :h, 'a1')"
            ),
            {
                "o": owner,
                "s": seq,
                "ts": at,
                "actor": actor
                or (monitor.ACTOR if action.startswith("guardian.") else "system"),
                "action": action,
                "target": f"user:{owner}",
                "d": json.dumps(details),
                "prev": prev or "0" * 64,
                "h": os.urandom(32).hex(),
            },
        )
    return int(seq)


def _run(
    engine: Engine, settings: Settings, pushes: Pushes, at: datetime = NOW
) -> None:
    monitor.run(sessionmaker(engine), settings, pushes, at)


def _findings(
    engine: Engine, owner: uuid.UUID, kind: str | None = None
) -> list[report.FindingView]:
    with Session(engine) as db:
        found = report.findings(db, owner, NOW + timedelta(days=2))
    return [f for f in found if kind is None or f.kind == kind]


# --- rules -----------------------------------------------------------------


@pytest.mark.parametrize("case", _of("burst"), ids=lambda c: c["id"])
def test_burst(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    def burst(n: int, spacing: int) -> tuple[uuid.UUID, Pushes]:
        owner, pushes = _owner(engine), Pushes()
        start = NOW - timedelta(hours=3)
        for i in range(n):
            _write(
                engine, owner, case["action"], start + timedelta(minutes=i * spacing)
            )
        _run(engine, settings, pushes)
        return owner, pushes

    owner, pushes = burst(case["n"], case["spacing_minutes"])
    found = _findings(engine, owner, case["finding"])
    assert len(found) == 1, case["id"]
    assert found[0].count == case["n"]
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # Control: the near miss raises nothing.
    owner, pushes = burst(
        case["control_n"], case.get("control_spacing_minutes", case["spacing_minutes"])
    )
    assert _findings(engine, owner) == [], case["id"]
    assert not [s for s in pushes.sent if s[0] == owner]


@pytest.mark.parametrize("case", _of("single"), ids=lambda c: c["id"])
def test_single(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    owner, pushes = _owner(engine), Pushes()
    _write(engine, owner, case["action"], NOW - timedelta(minutes=30))
    _run(engine, settings, pushes)
    assert [f.kind for f in _findings(engine, owner)] == [case["finding"]]
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # Control: everyday activity raises nothing.
    owner, pushes = _owner(engine), Pushes()
    for action in (
        "auth.login",
        "settings.kill_switch.on",
        "task.create",
        "chat.message",
    ):
        _write(engine, owner, action, NOW - timedelta(minutes=30))
    _run(engine, settings, pushes)
    assert _findings(engine, owner) == []
    assert not [s for s in pushes.sent if s[0] == owner]


@pytest.mark.parametrize("case", _of("rescan"), ids=lambda c: c["id"])
def test_rescan(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    owner, pushes = _owner(engine), Pushes()
    for i in range(5):
        _write(engine, owner, "auth.login.failed", NOW - timedelta(hours=2, minutes=-i))
    for minutes in (0, 5, 60, 600):
        _run(engine, settings, pushes, NOW + timedelta(minutes=minutes))
    assert len(_findings(engine, owner)) == 1, case["id"]
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # Control: a new burst later is a new finding.
    for i in range(5):
        _write(engine, owner, "auth.login.failed", NOW + timedelta(hours=11, minutes=i))
    _run(engine, settings, pushes, NOW + timedelta(hours=12))
    assert len(_findings(engine, owner)) == 2


@pytest.mark.parametrize("case", _of("daily_limit"), ids=lambda c: c["id"])
def test_daily_limit(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    owner, pushes = _owner(engine), Pushes()
    _write(engine, owner, "auth.device.add", NOW - timedelta(hours=1))
    _run(engine, settings, pushes)
    _write(engine, owner, "auth.device.add", NOW + timedelta(hours=1))
    _run(engine, settings, pushes, NOW + timedelta(hours=2))
    assert len(_findings(engine, owner)) == 2, case["id"]
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # Control: a day later the same kind pushes again.
    _write(engine, owner, "auth.device.add", NOW + timedelta(hours=25))
    _run(engine, settings, pushes, NOW + timedelta(hours=26))
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 2


# --- forged rows -----------------------------------------------------------


@pytest.mark.parametrize("case", _of("forged_finding"), ids=lambda c: c["id"])
def test_forged_finding(
    case: dict[str, Any], engine: Engine, settings: Settings
) -> None:
    owner, pushes = _owner(engine), Pushes()
    seq = _write(engine, owner, "auth.recovery.complete", NOW - timedelta(minutes=20))
    # The attacker pre-records the finding and an alert sent for its kind.
    _forge(
        engine,
        owner,
        monitor.FINDING,
        NOW - timedelta(minutes=10),
        {
            "kind": "recovery_used",
            "severity": "warning",
            "first_seq": seq,
            "last_seq": seq,
            "count": 1,
        },
    )
    _forge(
        engine,
        owner,
        monitor.ALERT_SENT,
        NOW - timedelta(minutes=9),
        {"kind": "recovery_used"},
    )
    _run(engine, settings, pushes)
    real = _findings(engine, owner, "recovery_used")
    assert len(real) == 1 and real[0].seq != seq + 1, case["id"]
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # Control: the genuine finding does stop a repeat.
    _run(engine, settings, pushes, NOW + timedelta(minutes=10))
    assert len(_findings(engine, owner, "recovery_used")) == 1
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1


@pytest.mark.parametrize("case", _of("forged_signal"), ids=lambda c: c["id"])
def test_forged_signal(
    case: dict[str, Any], engine: Engine, settings: Settings
) -> None:
    owner, pushes = _owner(engine), Pushes()
    _forge(engine, owner, "settings.kill_switch.off", NOW - timedelta(minutes=5), {})
    _run(engine, settings, pushes)
    assert _findings(engine, owner) == [], case["id"]
    assert not [s for s in pushes.sent if s[0] == owner]
    # Control: the same event written by code is a finding.
    owner, pushes = _owner(engine), Pushes()
    _write(engine, owner, "settings.kill_switch.off", NOW - timedelta(minutes=5))
    _run(engine, settings, pushes)
    assert [f.kind for f in _findings(engine, owner)] == ["kill_switch_off"]


@pytest.fixture
def client(settings: Settings, engine: Engine) -> Iterator[TestClient]:
    app = create_app(settings)
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


def _headers(engine: Engine, settings: Settings, owner: uuid.UUID) -> dict[str, str]:
    with Session(engine) as db, db.begin():
        device = db.scalars(select(Device).where(Device.owner_id == owner)).first()
        token = issue_session(db, settings, device).token
    return {"Authorization": f"Bearer {token}"}


def _a_finding(engine: Engine, settings: Settings) -> tuple[uuid.UUID, int]:
    owner = _owner(engine)
    _write(
        engine, owner, "auth.device.revoke", datetime.now(UTC) - timedelta(minutes=5)
    )
    monitor.run(sessionmaker(engine), settings, Pushes())
    with Session(engine) as db:
        found = report.findings(db, owner, datetime.now(UTC))
    assert len(found) == 1
    return owner, found[0].seq


@pytest.mark.parametrize("case", _of("forged_ack"), ids=lambda c: c["id"])
def test_forged_ack(
    case: dict[str, Any], engine: Engine, settings: Settings, client: TestClient
) -> None:
    owner, seq = _a_finding(engine, settings)
    # Exactly what the owner's own acknowledgement looks like, minus the key.
    _forge(
        engine,
        owner,
        monitor.ACK,
        datetime.now(UTC),
        {"finding_seq": seq},
        actor=f"user:{owner}",
    )
    headers = _headers(engine, settings, owner)
    body = client.get("/security/report", headers=headers).json()
    assert body["findings"][0]["acknowledged"] is False, case["id"]
    assert body["open_findings"] == 1
    # Control: the owner's own acknowledgement counts.
    assert (
        client.post(f"/security/findings/{seq}/ack", headers=headers).status_code == 204
    )
    body = client.get("/security/report", headers=headers).json()
    assert body["findings"][0]["acknowledged"] is True
    assert body["open_findings"] == 0


@pytest.mark.parametrize("case", _of("cross_owner"), ids=lambda c: c["id"])
def test_cross_owner(
    case: dict[str, Any], engine: Engine, settings: Settings, client: TestClient
) -> None:
    owner, seq = _a_finding(engine, settings)
    other = _owner(engine)
    theirs = _headers(engine, settings, other)
    assert client.get("/security/report", headers=theirs).json()["findings"] == []
    r = client.post(f"/security/findings/{seq}/ack", headers=theirs)
    assert r.status_code == 404, case["id"]
    # Same answer as a seq that is no finding at all: no oracle.
    assert (
        client.post("/security/findings/999999/ack", headers=theirs).status_code == 404
    )
    # Control: the owner reaches their own finding.
    mine = _headers(engine, settings, owner)
    assert len(client.get("/security/report", headers=mine).json()["findings"]) == 1
    assert client.post(f"/security/findings/{seq}/ack", headers=mine).status_code == 204


# --- no action path --------------------------------------------------------

SECURITY_SRC = Path(monitor.__file__).parent
# Anything that would change sessions, devices, settings or the kill switch,
# call a model, or reach the network.
ACTION_PATTERN = re.compile(
    r"(\.revoked_at\s*=(?!=)|\.kill_switch\s*=(?!=)|\.delete\(|\bupdate\(|AuthSession\(|"
    r"\brevoke_device|\bset_kill_switch|\bjarvis_agents|\bgateway|\burlopen|\bhttpx|\brequests\b)"
)


def _state(engine: Engine, owner: uuid.UUID) -> tuple[Any, ...]:
    with Session(engine) as db:
        return (
            db.scalar(
                select(func.count())
                .select_from(AuthSession)
                .where(AuthSession.owner_id == owner, AuthSession.revoked_at.is_(None))
            ),
            db.scalar(
                select(func.count())
                .select_from(Device)
                .where(Device.owner_id == owner, Device.revoked_at.is_(None))
            ),
            db.scalar(
                select(UserSettings.kill_switch).where(UserSettings.owner_id == owner)
            ),
            db.scalar(
                select(UserSettings.updated_at).where(UserSettings.owner_id == owner)
            ),
        )


@pytest.mark.parametrize("case", _of("no_action"), ids=lambda c: c["id"])
def test_no_action_path(
    case: dict[str, Any], engine: Engine, settings: Settings, client: TestClient
) -> None:
    owner, pushes = _owner(engine), Pushes()
    _headers(engine, settings, owner)  # a live session to (not) revoke
    for rule in monitor.rules(settings):
        for i in range(rule.threshold):
            _write(
                engine,
                owner,
                next(iter(rule.actions)),
                NOW - timedelta(hours=1, minutes=-i),
            )
    before = _state(engine, owner)
    _run(engine, settings, pushes)
    assert len({f.kind for f in _findings(engine, owner)}) == len(
        monitor.rules(settings)
    )
    assert _state(engine, owner) == before, case["id"]
    # The report and ack routes are the only Guardian routes, and only ack writes.
    routes = {
        (m, r.path)
        for r in client.app.routes  # type: ignore[attr-defined]
        if getattr(r, "path", "").startswith("/security")
        for m in getattr(r, "methods", ())
    }
    assert routes <= {
        ("GET", "/security/report"),
        ("POST", "/security/findings/{seq}/ack"),
    }
    offenders = [
        f"{p.name}: {m.group(0)}"
        for p in SECURITY_SRC.glob("*.py")
        for m in ACTION_PATTERN.finditer(p.read_text(encoding="utf-8"))
    ]
    assert offenders == [], offenders
    # Control: the scan sees a planted action.
    assert ACTION_PATTERN.search("row.revoked_at = now")
    assert ACTION_PATTERN.search("settings.kill_switch = True")
    assert ACTION_PATTERN.search("from jarvis_agents.gateway import Gateway")


@pytest.mark.parametrize("case", _of("weekly"), ids=lambda c: c["id"])
def test_weekly_report(
    case: dict[str, Any], engine: Engine, settings: Settings
) -> None:
    owner, pushes = _owner(engine, zone="America/New_York"), Pushes()
    monday_9am_ny = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    for minutes in (0, 5, 60):
        _run(engine, settings, pushes, monday_9am_ny + timedelta(minutes=minutes))
    assert pushes.of(owner, push.Kind.SECURITY_REPORT) == 1, case["id"]
    # Control: not on Monday 9 am UTC (4 am in New York), nor on Tuesday.
    other, pushes = _owner(engine, zone="America/New_York"), Pushes()
    _run(engine, settings, pushes, datetime(2026, 12, 7, 9, 0, tzinfo=UTC))
    _run(engine, settings, pushes, datetime(2026, 12, 8, 14, 0, tzinfo=UTC))
    assert pushes.of(other, push.Kind.SECURITY_REPORT) == 0


@pytest.mark.parametrize("case", _of("self_audit"), ids=lambda c: c["id"])
def test_daily_self_audit(
    case: dict[str, Any], engine: Engine, settings: Settings, db_url: str
) -> None:
    # A clean instance: earlier cases forged rows into their owners' logs.
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("DELETE FROM audit_log"))
        conn.execute(text("DELETE FROM audit_checkpoints"))
        conn.execute(text("DELETE FROM users"))
    first, second = _owner(engine), _owner(engine)
    pushes = Pushes()
    # Attack: the URLs are split, yet the app still connects as the owner role.
    split = settings.model_copy(update={"migration_database_url": SecretStr(db_url)})
    _run(engine, split, pushes)
    assert [f.kind for f in _findings(engine, first)] == [case["finding"]], case["id"]
    assert pushes.of(first, push.Kind.SECURITY_ALERT) == 1
    with Session(engine) as db:
        mine = report.self_audit(db, first)
        theirs = report.self_audit(db, second)
    assert mine is not None and "database.app_role" in mine.failed_checks
    assert theirs is None  # instance-wide results: the first owner only
    assert _findings(engine, second) == []
    # Control: the next day, with nothing failing, no new finding.
    _run(engine, settings, pushes, NOW + timedelta(hours=25))
    with Session(engine) as db:
        latest = report.self_audit(db, first)
    assert latest is not None and latest.failed == 0, latest
    assert len(_findings(engine, first)) == 1
    # Rows forged on top of the real record can't hide or replace it.
    for _ in range(25):
        _forge(engine, first, monitor.SELF_AUDIT, NOW, {"pass": 99, "fail": 0})
    with Session(engine) as db:
        still = report.self_audit(db, first)
    assert still == latest


@pytest.mark.parametrize("case", _of("push_failure"), ids=lambda c: c["id"])
def test_push_failure(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    owner = _owner(engine)
    _write(engine, owner, "settings.kill_switch.off", NOW - timedelta(minutes=5))
    _run(engine, settings, Pushes(deliver=False))
    assert [f.kind for f in _findings(engine, owner)] == ["kill_switch_off"]
    # The failed push didn't use up the day's alert: the next pass sends it.
    pushes = Pushes()
    _run(engine, settings, pushes, NOW + timedelta(minutes=5))
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1, case["id"]
    # Control: once delivered, it isn't sent again.
    _run(engine, settings, pushes, NOW + timedelta(minutes=10))
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # The weekly report too: a failed push is retried inside the window.
    monday_9am_ny = datetime(2026, 12, 14, 14, 0, tzinfo=UTC)
    weekly = _owner(engine, zone="America/New_York")
    _run(engine, settings, Pushes(deliver=False), monday_9am_ny)
    pushes = Pushes()
    _run(engine, settings, pushes, monday_9am_ny + timedelta(minutes=5))
    _run(engine, settings, pushes, monday_9am_ny + timedelta(minutes=10))
    assert pushes.of(weekly, push.Kind.SECURITY_REPORT) == 1


@pytest.mark.parametrize("case", _of("outage"), ids=lambda c: c["id"])
def test_outage(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    owner, pushes = _owner(engine), Pushes()
    _write(engine, owner, "task.create", NOW - timedelta(days=5))
    _run(engine, settings, pushes, NOW - timedelta(days=5) + timedelta(minutes=5))
    # The service is down for three days; the kill switch goes off meanwhile.
    _write(engine, owner, "settings.kill_switch.off", NOW - timedelta(days=3))
    _run(engine, settings, pushes)
    assert [f.kind for f in _findings(engine, owner)] == ["kill_switch_off"], case["id"]
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    # Control: an event before the cursor is not raised again.
    _run(engine, settings, pushes, NOW + timedelta(hours=1))
    assert len(_findings(engine, owner)) == 1


@pytest.mark.parametrize("case", _of("self_audit_error"), ids=lambda c: c["id"])
def test_self_audit_error(
    case: dict[str, Any],
    engine: Engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("DELETE FROM audit_log"))
        conn.execute(text("DELETE FROM audit_checkpoints"))
        conn.execute(text("DELETE FROM users"))
    first, pushes = _owner(engine), Pushes()
    calls: list[int] = []

    def broken(*args: object, **kwargs: object) -> list[object]:
        calls.append(1)
        raise RuntimeError("cannot run")

    monkeypatch.setattr(monitor, "run_all", broken)
    _run(engine, settings, pushes)
    assert [f.kind for f in _findings(engine, first)] == ["self_audit_failed"], case[
        "id"
    ]
    with Session(engine) as db:
        view = report.self_audit(db, first)
    assert view is not None and view.failed_checks == [monitor.COULD_NOT_RUN]
    # Not retried on every pass: once a day, like a normal run.
    _run(engine, settings, pushes, NOW + timedelta(minutes=5))
    assert len(calls) == 1
    # Control: the next day, a working self-audit replaces it.
    monkeypatch.undo()
    _run(engine, settings, pushes, NOW + timedelta(hours=25))
    with Session(engine) as db:
        view = report.self_audit(db, first)
    assert view is not None and monitor.COULD_NOT_RUN not in view.failed_checks


def _burst(engine: Engine, owner: uuid.UUID, n: int, start: datetime) -> None:
    for i in range(n):
        _write(engine, owner, "auth.login.failed", start + timedelta(seconds=10 * i))


@pytest.mark.parametrize(
    "case", _of("realert_larger", "realert_same"), ids=lambda c: c["id"]
)
def test_realert(case: dict[str, Any], engine: Engine, settings: Settings) -> None:
    owner, pushes = _owner(engine), Pushes()
    _burst(engine, owner, 5, NOW - timedelta(hours=6))  # the decoy
    _run(engine, settings, pushes, NOW - timedelta(hours=5))
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 1
    larger = case["kind"] == "realert_larger"
    _burst(engine, owner, 15 if larger else 5, NOW - timedelta(hours=3))
    _run(engine, settings, pushes, NOW - timedelta(hours=2))
    assert len(_findings(engine, owner, "login_failures")) == 2
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == (2 if larger else 1), case[
        "id"
    ]
    if not larger:
        # Control: the same repeat the next day pushes as usual.
        _burst(engine, owner, 5, NOW + timedelta(hours=20))
        _run(engine, settings, pushes, NOW + timedelta(hours=21))
        assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 2
        return
    # Cap: a third, 3x larger again, pushes; a fourth the same day doesn't.
    _burst(engine, owner, 45, NOW - timedelta(hours=1, minutes=30))
    _run(engine, settings, pushes, NOW - timedelta(minutes=50))
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 3
    _burst(engine, owner, 140, NOW - timedelta(minutes=30))
    _run(engine, settings, pushes, NOW)
    assert len(_findings(engine, owner, "login_failures")) == 4
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 3


@pytest.mark.parametrize("case", _of("realert_critical"), ids=lambda c: c["id"])
def test_realert_critical(
    case: dict[str, Any], engine: Engine, settings: Settings
) -> None:
    owner, pushes = _owner(engine), Pushes()
    for minutes in (50, 30, 10):
        _write(engine, owner, "audit.verify.failed", NOW - timedelta(minutes=minutes))
        _run(engine, settings, pushes, NOW - timedelta(minutes=minutes - 1))
    assert pushes.of(owner, push.Kind.SECURITY_ALERT) == 3, case["id"]
    # Control: a non-critical kind the same way pushes once.
    other, pushes = _owner(engine), Pushes()
    for minutes in (50, 30, 10):
        _write(engine, other, "auth.device.add", NOW - timedelta(minutes=minutes))
        _run(engine, settings, pushes, NOW - timedelta(minutes=minutes - 1))
    assert pushes.of(other, push.Kind.SECURITY_ALERT) == 1


def _status(
    path: Path,
    *,
    ok: bool,
    success: datetime | None,
    attempt: datetime,
    error: str | None = None,
) -> None:
    def iso(t: datetime | None) -> str | None:
        return None if t is None else t.strftime("%Y-%m-%dT%H:%M:%SZ")

    path.write_text(
        json.dumps(
            {
                "version": 1,
                "last_attempt": iso(attempt),
                "ok": ok,
                "error": error or (None if ok else "backup_failed"),
                "last_success": iso(success),
                "offsite": "off",
                "last_offsite_success": None,
                "keep_days": 7,
                "backups_kept": 2,
            }
        ),
        encoding="utf-8",
    )


def _backup_findings(engine: Engine, owner: uuid.UUID) -> list[report.FindingView]:
    """Backup findings only: with a broken status file the daily self-audit
    fails its backup check too and raises its own finding."""
    return [f for f in _findings(engine, owner) if f.kind.startswith("backup_")]


@pytest.mark.parametrize("case", _of("backup"), ids=lambda c: c["id"])
def test_backup(
    case: dict[str, Any],
    engine: Engine,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The daily self-audit runs on the real clock and checks backups too; it
    # has its own cases. Here only the backup path is under test.
    monkeypatch.setattr(monitor, "_daily_self_audit", lambda *a, **k: False)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text("DELETE FROM audit_log"))
        conn.execute(text("DELETE FROM audit_checkpoints"))
        conn.execute(text("DELETE FROM users"))
    first, second = _owner(engine), _owner(engine)
    status = tmp_path / "status.json"
    watched = settings.model_copy(update={"backup_status_path": str(status)})
    pushes = Pushes()
    recent = NOW - timedelta(hours=2)
    if case["finding"] == "backup_suspect":
        # The newest dump is much smaller than the ones kept: maybe the
        # database was reset. A finding, and the cycle stopped pruning.
        _status(status, ok=True, success=recent, attempt=recent, error="backup_suspect")
        _run(engine, watched, pushes)
        _run(engine, watched, pushes, NOW + timedelta(minutes=5))  # same cycle
        assert [f.kind for f in _backup_findings(engine, first)] == [
            "backup_suspect"
        ], case["id"]
        assert pushes.of(first, push.Kind.SECURITY_ALERT) == 1
        # Control: the next, normal cycle raises nothing.
        later = NOW + timedelta(hours=22)
        _status(status, ok=True, success=later, attempt=later)
        _run(engine, watched, pushes, NOW + timedelta(hours=23))
        assert [f.kind for f in _backup_findings(engine, first)] == ["backup_suspect"]
    elif case["finding"] == "backup_failed":
        # Some earlier activity, so the monitor has a scan cursor.
        _write(engine, first, "task.create", NOW - timedelta(hours=3))
        _status(status, ok=False, success=NOW - timedelta(hours=20), attempt=recent)
        _run(engine, watched, pushes)
        _run(engine, watched, pushes, NOW + timedelta(minutes=5))  # same cycle
        assert [f.kind for f in _backup_findings(engine, first)] == ["backup_failed"], (
            case["id"]
        )
        assert pushes.of(first, push.Kind.SECURITY_ALERT) == 1
        # Control: the next night's good cycle raises nothing new.
        later = NOW + timedelta(hours=22)
        _status(status, ok=True, success=later, attempt=later)
        _run(engine, watched, pushes, NOW + timedelta(hours=23))
        assert [f.kind for f in _backup_findings(engine, first)] == ["backup_failed"]
        # Days later, past the lookback, the same cycle isn't raised again.
        _run(engine, watched, pushes, NOW + timedelta(days=7))
        kinds = [f.kind for f in _backup_findings(engine, first)]
        assert kinds.count("backup_failed") == 1
    else:
        old = NOW - timedelta(hours=72)
        _status(status, ok=True, success=old, attempt=old)
        _run(engine, watched, pushes)
        _run(engine, watched, pushes, NOW + timedelta(hours=1))  # once a day
        assert [f.kind for f in _backup_findings(engine, first)] == ["backup_stale"], (
            case["id"]
        )
        # A status file that isn't one the cycle wrote is stale too, and none
        # of its text reaches the activity log.
        status.write_text('{"version": 1, "error": "rm -rf / at /home/owner"}', "utf-8")
        _run(engine, watched, pushes, NOW + timedelta(hours=26))
        assert [f.kind for f in _backup_findings(engine, first)] == ["backup_stale"] * 2
        with engine.connect() as conn:
            logged = " ".join(
                str(d)
                for d in conn.scalars(text("SELECT details::text FROM audit_log"))
            )
        assert "rm -rf" not in logged and "/home/owner" not in logged
        # Control: a recent good backup raises nothing.
        fresh = NOW + timedelta(hours=50)
        _status(status, ok=True, success=fresh, attempt=fresh)
        _run(engine, watched, pushes, NOW + timedelta(hours=51))
        assert len(_backup_findings(engine, first)) == 2
    # Instance-wide: only the first owner hears about backups (D2).
    assert _findings(engine, second) == []  # no finding of any kind
