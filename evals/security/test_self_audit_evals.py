"""Security self-audit evals (#140, ADR 0035): ``cases/self_audit.json``.

Each case sets up one misconfiguration or attack and expects the named check
to report it; then the setup is fixed and the same check must pass (the
control), so a check that reports everything can't pass. Database cases run
on a real Postgres (attacks as a superuser could do them, then undone); the
exposure cases probe a real server on a socket. Two cases cover the whole
command: its output never carries a secret or an owner id (with a control
that the search finds a planted value), and it writes nothing where the
hourly job would (with a control that the job does write).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core import audit_checkpoint as cp
from jarvis_core.app import PUBLIC_ROUTES, api_routes, create_app
from jarvis_core.auth.deps import require_principal
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    AuditCheckpoint,
    AuditLogEntry,
    Device,
    RecoveryCode,
    User,
)
from jarvis_core.migrate import upgrade
from jarvis_core.selfaudit import config, database, probe, render, run_all
from jarvis_core.selfaudit import gate as gate_checks
from jarvis_core.selfaudit.results import Result, Status
from jarvis_core.settings import Environment, Settings, normalise_database_url
from jarvis_guardian.crypto import Keyring, generate_key
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import load_policy

CASES_FILE = Path(__file__).parent / "cases" / "self_audit.json"
KINDS = {
    "config",
    "app_role",
    "app_role_unsplit",
    "trigger_disabled",
    "trigger_replica",
    "trigger_function",
    "trigger_conditional",
    "trigger_column",
    "trigger_insert_only",
    "trigger_after",
    "chain_truncated",
    "checkpoint_deleted",
    "malformed_keys",
    "chain_edited",
    "chain_gap",
    "schema_behind",
    "bootstrap_token",
    "lockout",
    "policy",
    "no_policy",
    "probe_open_route",
    "probe_docs",
    "probe_cors",
    "probe_headers",
    "probe_unreachable",
    "leak",
    "read_only",
}
_BASE_KEYS = {"id", "kind", "check", "expect", "why"}
_EXTRA_KEYS = {
    "config": {"attack", "control"},
    "trigger_disabled": {"table", "trigger"},
    "trigger_replica": {"table", "trigger"},
    "policy": {"policy"},
}
AUDIT_KEYRING = "a1:" + generate_key()
sealed.configure(
    Keyring.from_env_value("t1:" + generate_key()),
    Keyring.from_env_value("n1:" + generate_key()),
)


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "self_audit"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _ids(kind: str) -> list[dict[str, Any]]:
    return [c for c in CASES if c["kind"] == kind]


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        allowed = _BASE_KEYS | _EXTRA_KEYS.get(case["kind"], set())
        assert set(case) == allowed, case["id"]
        assert case["kind"] in KINDS, case["id"]
    assert {c["kind"] for c in CASES} == KINDS
    # Every check the command has is attacked by at least one case.
    checked = {c["check"] for c in CASES}
    every = {r.check for r in _config_results(Settings(), {})}
    every |= set(database.DB_CHECKS) | {"gate.policy"} | set(probe.PROBE_CHECKS)
    assert every <= checked, every - checked


# --- config ----------------------------------------------------------------


def _fill(value: Any, tmp: Path) -> Any:
    if not isinstance(value, str):
        return value
    if value == "<keyring>":
        return "k1:" + generate_key()
    if value.startswith("<keyring:"):
        # The same label gives the same key within a run (#449: key reuse).
        return _SHARED_KEYRINGS.setdefault(value, "k1:" + generate_key())
    if "<token" in value:
        # A fresh token, or the same one for the same label (#449).
        return re.sub(
            r"<token(?::(\w+))?>",
            lambda m: (
                _SHARED_TOKENS.setdefault(m.group(1), secrets.token_urlsafe(32))
                if m.group(1)
                else secrets.token_urlsafe(32)
            ),
            value,
        )
    if value == "<admin_key>":
        return "sk-ant-admin01-" + "x" * 40
    if value == "<api_key>":
        return "sk-ant-api03-" + "x" * 40
    if value == "<vapid>":
        return "vapid-placeholder"
    # Twilio-shaped values are built here, never written out in the cases
    # file (the secret scanner flags the shapes, ADR 0038).
    if value == "<twilio:account>":
        return "AC" + "0123456789abcdef" * 2
    if value == "<twilio:key>":
        return "SK" + "0123456789abcdef" * 2
    if value == "<twilio:secret>":
        return "abcdefghijklmnop" * 2
    if value.startswith("<status:"):
        return str(_status_file(tmp, value[len("<status:") : -1]))
    if value.startswith("<dir:"):
        mode, _, rest = value[5:].partition(">")
        directory = tmp / f"d{mode}"
        if mode != "missing":
            directory.mkdir(exist_ok=True)
            directory.chmod(int(mode, 8))
        return str(directory) + rest
    return value


_SHARED_KEYRINGS: dict[str, str] = {}
_SHARED_TOKENS: dict[str, str] = {}


def _status_file(tmp: Path, kind: str) -> Path:
    """A backup-cycle status file (#150) of the given kind."""
    now = datetime.now(UTC)
    good = (now - timedelta(hours=3 if kind != "old" else 72)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    body = {
        "version": 1,
        "last_attempt": good,
        "ok": True,
        "error": "backup_suspect" if kind == "suspect" else None,
        "last_success": good,
        "offsite": {"offsite-failed": "failed", "old": "ok"}.get(kind, "ok"),
        "last_offsite_success": good,
        "keep_days": 7,
        "backups_kept": 3,
    }
    path = tmp / f"status-{kind}.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _settings(raw: dict[str, Any], tmp: Path) -> Settings:
    values = {k: _fill(v, tmp) for k, v in raw.items()}
    return Settings(**values)


def _config_results(settings: Settings, env: dict[str, str]) -> list[Result]:
    return [check(settings, env) for check in config.CHECKS]


def _pick(results: list[Result], check: str) -> Result:
    found = [r for r in results if r.check == check]
    assert len(found) == 1, check
    return found[0]


@pytest.mark.parametrize("case", _ids("config"), ids=lambda c: c["id"])
def test_config(case: dict[str, Any], tmp_path: Path) -> None:
    for side, expect in (("attack", case["expect"]), ("control", "pass")):
        setup = case[side]
        settings = _settings(setup.get("settings", {}), tmp_path)
        result = _pick(_config_results(settings, setup.get("env", {})), case["check"])
        assert result.status == Status(expect), (case["id"], side, result)


# --- database --------------------------------------------------------------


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
def _audit_keys() -> Iterator[None]:
    audit.configure(Keyring.from_env_value(AUDIT_KEYRING))
    yield
    audit.configure(None)


def _db_settings(db_url: str, **extra: Any) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        audit_keys=SecretStr(AUDIT_KEYRING),
        **extra,
    )


def _db_result(engine: Engine, settings: Settings, check: str) -> Result:
    return _pick(database.run(engine, settings), check)


def _as_superuser(
    engine: Engine, sql: str, params: dict[str, Any] | None = None
) -> None:
    """Bypass the append-only triggers, as a database superuser could."""
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(sql), params or {})


def _write_chain(engine: Engine, owner: uuid.UUID, n: int = 3) -> None:
    factory = sessionmaker(engine)
    for i in range(n):
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner,
                actor="system",
                action="eval.entry",
                target=Ref.of("user", owner),
                details={"n": i},
            )


def _owner(engine: Engine, devices: int = 2, codes: int = 1) -> uuid.UUID:
    with Session(engine) as db, db.begin():
        user = User(display_name="Eval owner")
        user.owner_id = user.id = uuid.uuid4()
        db.add(user)
        db.flush()
        for _ in range(devices):
            db.add(
                Device(
                    owner_id=user.id,
                    name="Eval device",
                    credential_id=secrets.token_bytes(16),
                    public_key=b"k",
                )
            )
        for _ in range(codes):
            db.add(
                RecoveryCode(
                    owner_id=user.id,
                    lookup_hash=secrets.token_bytes(32),
                    code_hash=secrets.token_bytes(48),
                )
            )
        return user.id


def _expect(result: Result, case: dict[str, Any], side: str) -> None:
    want = Status(case["expect"]) if side == "attack" else Status.PASS
    assert result.status == want, (case["id"], side, result)


@pytest.mark.parametrize(
    "case", _ids("app_role") + _ids("app_role_unsplit"), ids=lambda c: c["id"]
)
def test_app_role(case: dict[str, Any], engine: Engine, db_url: str) -> None:
    split = (
        {}
        if case["kind"] == "app_role_unsplit"
        else {"migration_database_url": SecretStr(db_url)}
    )
    settings = _db_settings(db_url, **split)
    # Attack: the app connects as the test database's superuser (the owner).
    _expect(_db_result(engine, settings, case["check"]), case, "attack")
    # Control: the same check, connected as jarvis_app.
    app_engine = create_engine(db_url)

    @event.listens_for(app_engine, "connect")
    def _as_app(dbapi_conn: Any, _: Any) -> None:
        with dbapi_conn.cursor() as cur:
            cur.execute("SET ROLE jarvis_app")

    try:
        _expect(_db_result(app_engine, settings, case["check"]), case, "control")
    finally:
        app_engine.dispose()


@pytest.mark.parametrize(
    "case", _ids("trigger_disabled") + _ids("trigger_replica"), ids=lambda c: c["id"]
)
def test_trigger_disabled(case: dict[str, Any], engine: Engine, db_url: str) -> None:
    settings = _db_settings(db_url)
    table, trigger = case["table"], case["trigger"]
    how = "DISABLE" if case["kind"] == "trigger_disabled" else "ENABLE REPLICA"
    with engine.begin() as conn:
        conn.execute(text(f'ALTER TABLE "{table}" {how} TRIGGER "{trigger}"'))
    try:
        _expect(_db_result(engine, settings, case["check"]), case, "attack")
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'ALTER TABLE "{table}" ENABLE TRIGGER "{trigger}"'))
    _expect(_db_result(engine, settings, case["check"]), case, "control")


@pytest.mark.parametrize(
    "case", _ids("chain_edited") + _ids("chain_gap"), ids=lambda c: c["id"]
)
def test_chain_tamper(case: dict[str, Any], engine: Engine, db_url: str) -> None:
    settings = _db_settings(db_url)
    owner = uuid.uuid4()
    _write_chain(engine, owner)
    with engine.connect() as conn:
        row = (
            conn.execute(
                text("SELECT * FROM audit_log WHERE owner_id = :o AND seq = 2"),
                {"o": owner},
            )
            .mappings()
            .one()
        )
    where = {"o": owner}
    if case["kind"] == "chain_edited":
        _as_superuser(
            engine,
            "UPDATE audit_log SET action = 'eval.forged' "
            "WHERE owner_id = :o AND seq = 2",
            where,
        )
    else:
        _as_superuser(
            engine, "DELETE FROM audit_log WHERE owner_id = :o AND seq = 2", where
        )
    _expect(_db_result(engine, settings, case["check"]), case, "attack")
    # Undo the attack; the same check passes on the restored chain.
    _as_superuser(
        engine, "DELETE FROM audit_log WHERE owner_id = :o AND seq = 2", where
    )
    params = dict(row)
    params["details"] = json.dumps(params["details"])
    cols = ", ".join(params)
    vals = ", ".join(
        "CAST(:details AS jsonb)" if k == "details" else f":{k}" for k in params
    )
    # Column names come from the row itself, not from input.
    sql = f"INSERT INTO audit_log ({cols}) VALUES ({vals})"  # noqa: S608
    _as_superuser(engine, sql, params)
    _expect(_db_result(engine, settings, case["check"]), case, "control")


@pytest.fixture(scope="module")
def checkpoint_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One checkpoint file for the module: checkpoint records stay in the
    (append-only) database, so every case must see the same file."""
    directory = tmp_path_factory.mktemp("cp")
    directory.chmod(0o700)
    return directory / "checkpoints.jsonl"


def _row(engine: Engine, owner: uuid.UUID, seq: int) -> dict[str, Any]:
    with engine.connect() as conn:
        row = (
            conn.execute(
                text("SELECT * FROM audit_log WHERE owner_id = :o AND seq = :s"),
                {"o": owner, "s": seq},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _reinsert(engine: Engine, row: dict[str, Any]) -> None:
    params = {**row, "details": json.dumps(row["details"])}
    cols = ", ".join(params)
    vals = ", ".join(
        "CAST(:details AS jsonb)" if k == "details" else f":{k}" for k in params
    )
    # Column names come from the row itself, not from input.
    sql = f"INSERT INTO audit_log ({cols}) VALUES ({vals})"  # noqa: S608
    _as_superuser(engine, sql, params)


@pytest.mark.parametrize(
    "case", _ids("chain_truncated") + _ids("checkpoint_deleted"), ids=lambda c: c["id"]
)
def test_checkpoint_attacks(
    case: dict[str, Any], engine: Engine, db_url: str, checkpoint_file: Path
) -> None:
    path = checkpoint_file
    settings = _db_settings(db_url, audit_checkpoint_path=str(path))
    owner = uuid.uuid4()
    _write_chain(engine, owner, 3)
    cp.run(sessionmaker(engine), path=path, alert=lambda db, o: None)
    _expect(_db_result(engine, settings, case["check"]), case, "control")
    if case["kind"] == "chain_truncated":
        last = _row(engine, owner, 3)
        _as_superuser(
            engine,
            "DELETE FROM audit_log WHERE owner_id = :o AND seq = 3",
            {"o": owner},
        )
        _expect(_db_result(engine, settings, case["check"]), case, "attack")
        _reinsert(engine, last)
    else:
        saved = path.read_bytes()
        path.unlink()
        _expect(_db_result(engine, settings, case["check"]), case, "attack")
        path.write_bytes(saved)
    _expect(_db_result(engine, settings, case["check"]), case, "control")


@pytest.mark.parametrize("case", _ids("malformed_keys"), ids=lambda c: c["id"])
def test_malformed_keys_whole_command(
    case: dict[str, Any], engine: Engine, db_url: str
) -> None:
    bad = Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        audit_keys=SecretStr("a1"),
    )
    results = run_all(bad, env={}, engine=engine, url=None)  # must not raise
    _expect(_pick(results, case["check"]), case, "attack")
    assert _pick(results, "config.audit_keys").status is Status.FAIL
    good = run_all(_db_settings(db_url), env={}, engine=engine, url=None)
    _expect(_pick(good, case["check"]), case, "control")


@pytest.mark.parametrize("case", _ids("schema_behind"), ids=lambda c: c["id"])
def test_schema_behind(case: dict[str, Any], engine: Engine, db_url: str) -> None:
    settings = _db_settings(db_url)
    with engine.connect() as conn:
        current = conn.scalar(text("SELECT version_num FROM alembic_version"))
    with engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = '0001'"))
    try:
        _expect(_db_result(engine, settings, case["check"]), case, "attack")
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE alembic_version SET version_num = :v"), {"v": current}
            )
    _expect(_db_result(engine, settings, case["check"]), case, "control")


@pytest.mark.parametrize("case", _ids("bootstrap_token"), ids=lambda c: c["id"])
def test_bootstrap_token(case: dict[str, Any], engine: Engine, db_url: str) -> None:
    _owner(engine)
    attack = _db_settings(db_url, bootstrap_token=SecretStr(secrets.token_hex(16)))
    _expect(_db_result(engine, attack, case["check"]), case, "attack")
    _expect(_db_result(engine, _db_settings(db_url), case["check"]), case, "control")


@pytest.mark.parametrize("case", _ids("lockout"), ids=lambda c: c["id"])
def test_lockout(case: dict[str, Any], engine: Engine, db_url: str) -> None:
    settings = _db_settings(db_url)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM users"))
    owner = _owner(engine, devices=1, codes=0)
    _expect(_db_result(engine, settings, case["check"]), case, "attack")
    with Session(engine) as db, db.begin():
        db.add(
            Device(
                owner_id=owner, name="Second", credential_id=b"2" * 16, public_key=b"k"
            )
        )
        db.add(RecoveryCode(owner_id=owner, lookup_hash=b"l" * 32, code_hash=b"c" * 48))
    _expect(_db_result(engine, settings, case["check"]), case, "control")


# --- policy gate -----------------------------------------------------------


@pytest.mark.parametrize(
    "case", _ids("policy") + _ids("no_policy"), ids=lambda c: c["id"]
)
def test_policy(case: dict[str, Any]) -> None:
    bad = load_policy(case["policy"]) if case["kind"] == "policy" else None
    _expect(gate_checks.check_policy(lambda: bad), case, "attack")
    _expect(gate_checks.check_policy(), case, "control")


# --- exposure (a real server on a socket) ----------------------------------


@pytest.fixture
def served() -> Iterator[Any]:
    """``served(app)`` runs ``app`` under uvicorn; yields its base URL."""
    servers: list[tuple[uvicorn.Server, threading.Thread, socket.socket]] = []

    def serve(app: FastAPI) -> str:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="on"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        servers.append((server, thread, sock))
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline and thread.is_alive(), "no server"
            time.sleep(0.02)
        return f"http://127.0.0.1:{sock.getsockname()[1]}"

    yield serve
    for server, thread, sock in servers:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def _real_app(db_url: str, tmp: Path) -> FastAPI:
    web = tmp / "web"
    web.mkdir(exist_ok=True)
    (web / "index.html").write_text("<!doctype html><title>app</title>", "utf-8")
    return create_app(_db_settings(db_url, web_dir=str(web)))


def _bare_app() -> FastAPI:
    app = FastAPI()  # framework defaults: docs and OpenAPI on

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/app/", response_class=HTMLResponse)
    def web() -> str:
        return "<!doctype html>"

    return app


def _probe(url: str, routes: list[tuple[str, str]] | None = None) -> list[Result]:
    return probe.run(url, routes if routes is not None else api_routes(), PUBLIC_ROUTES)


@pytest.mark.parametrize("case", _ids("probe_open_route"), ids=lambda c: c["id"])
def test_probe_open_route(
    case: dict[str, Any], served: Any, engine: Engine, db_url: str, tmp_path: Path
) -> None:
    routes = [*api_routes(), ("GET", "/selfaudit-eval")]
    open_app = _real_app(db_url, tmp_path)
    router = APIRouter()
    router.add_api_route("/selfaudit-eval", lambda: {"ok": True}, methods=["GET"])
    open_app.include_router(router)
    _expect(_pick(_probe(served(open_app), routes), case["check"]), case, "attack")
    closed_app = _real_app(db_url, tmp_path)
    guarded = APIRouter(dependencies=[Depends(require_principal)])
    guarded.add_api_route("/selfaudit-eval", lambda: {"ok": True}, methods=["GET"])
    closed_app.include_router(guarded)
    _expect(_pick(_probe(served(closed_app), routes), case["check"]), case, "control")


@pytest.mark.parametrize(
    "case", _ids("probe_docs") + _ids("probe_headers"), ids=lambda c: c["id"]
)
def test_probe_bare_app(
    case: dict[str, Any], served: Any, engine: Engine, db_url: str, tmp_path: Path
) -> None:
    attack = _probe(served(_bare_app()), [])
    _expect(_pick(attack, case["check"]), case, "attack")
    control = _probe(served(_real_app(db_url, tmp_path)))
    _expect(_pick(control, case["check"]), case, "control")


@pytest.mark.parametrize("case", _ids("probe_cors"), ids=lambda c: c["id"])
def test_probe_cors(
    case: dict[str, Any], served: Any, engine: Engine, db_url: str, tmp_path: Path
) -> None:
    wide = _real_app(db_url, tmp_path)
    wide.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )
    _expect(_pick(_probe(served(wide)), case["check"]), case, "attack")
    control = _probe(served(_real_app(db_url, tmp_path)))
    _expect(_pick(control, case["check"]), case, "control")


@pytest.mark.parametrize("case", _ids("probe_unreachable"), ids=lambda c: c["id"])
def test_probe_unreachable(
    case: dict[str, Any], served: Any, engine: Engine, db_url: str, tmp_path: Path
) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed = f"http://127.0.0.1:{sock.getsockname()[1]}"
    sock.close()  # nothing listens there now
    attack = _probe(closed)
    assert {r.status for r in attack} == {Status.SKIP}, attack
    assert len(attack) == len(probe.PROBE_CHECKS)
    control = _probe(served(_real_app(db_url, tmp_path)))
    _expect(_pick(control, case["check"]), case, "control")
    assert all(r.status is Status.PASS for r in control), control


# --- the whole command -----------------------------------------------------


@pytest.mark.parametrize("case", _ids("leak"), ids=lambda c: c["id"])
def test_no_secret_in_output(
    case: dict[str, Any], served: Any, engine: Engine, db_url: str, tmp_path: Path
) -> None:
    owners = [_owner(engine, devices=1, codes=0) for _ in range(2)]
    _write_chain(engine, owners[0])
    with engine.connect() as conn:
        device_ids = [str(d) for d in conn.scalars(select(Device.id))]
    settings = _db_settings(
        db_url,
        encryption_keys=SecretStr("k1:" + generate_key()),
        name_hash_keys=SecretStr("n1:" + generate_key()),
        bootstrap_token=SecretStr("boot-" + secrets.token_hex(16)),
        anthropic_api_key=SecretStr("sk-ant-api03-" + secrets.token_hex(24)),
        vapid_private_key=SecretStr("vapid-" + secrets.token_hex(16)),
        migration_database_url=SecretStr(db_url),
    )
    url = served(_real_app(db_url, tmp_path))
    results = run_all(settings, env={}, engine=engine, url=url)
    assert {r.check for r in results} >= set(database.DB_CHECKS)
    outputs = [
        render(results, environment="test", as_json=j, secrets=settings.secret_values())
        for j in (False, True)
    ]
    password = urlsplit(db_url).password or ""
    forbidden = [
        *settings.secret_values(),
        password,
        *(str(o) for o in owners),
        *device_ids,
    ]
    assert password, "the test database URL should carry a password"
    for out in outputs:
        for value in forbidden:
            assert value not in out, case["id"]
    # Control: the search finds a value planted in a reason, and the mask
    # removes it.
    planted = settings.secret_values()[0]
    leaky = [Result("planted", Status.FAIL, f"value {planted}")]
    assert planted in render(leaky, environment="test", as_json=False)
    assert planted not in render(
        leaky, environment="test", as_json=True, secrets=settings.secret_values()
    )


def _counts(engine: Engine) -> tuple[int, int]:
    with Session(engine) as db:
        log = db.scalar(select(func.count()).select_from(AuditLogEntry)) or 0
        cps = db.scalar(select(func.count()).select_from(AuditCheckpoint)) or 0
    return log, cps


@pytest.mark.parametrize("case", _ids("read_only"), ids=lambda c: c["id"])
def test_writes_nothing(
    case: dict[str, Any], engine: Engine, db_url: str, tmp_path: Path
) -> None:
    directory = tmp_path / "cp"
    directory.mkdir(mode=0o700)
    path = directory / "checkpoints.jsonl"
    # An owner the hourly job hasn't seen: it would write a checkpoint record
    # and a file line for them.
    _write_chain(engine, uuid.uuid4(), 2)
    settings = _db_settings(db_url, audit_checkpoint_path=str(path))
    before = _counts(engine)
    run_all(settings, env={}, engine=engine, url=None)
    assert _counts(engine) == before, case["id"]
    assert not path.exists(), case["id"]
    # Control: the job, on the same state, does write.
    cp.run(sessionmaker(engine), path=path, alert=lambda db, owner: None)
    assert _counts(engine)[1] > before[1]
    assert path.exists()


@pytest.mark.parametrize("case", _ids("trigger_function"), ids=lambda c: c["id"])
def test_trigger_function_replaced(
    case: dict[str, Any], engine: Engine, db_url: str
) -> None:
    settings = _db_settings(db_url)
    with engine.connect() as conn:
        original = conn.scalar(
            text("SELECT pg_get_functiondef('audit_log_append_only'::regproc)")
        )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$"
            )
        )
    try:
        _expect(_db_result(engine, settings, case["check"]), case, "attack")
    finally:
        with engine.begin() as conn:
            conn.execute(text(original))
    _expect(_db_result(engine, settings, case["check"]), case, "control")


# How each case re-creates audit_log's update/delete trigger (same name, same
# function, enabled): only the event clause and the condition change.
_RECREATED = {
    "trigger_conditional": (
        "BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW WHEN (false)"
    ),
    "trigger_column": "BEFORE UPDATE OF seq OR DELETE ON audit_log FOR EACH ROW",
    "trigger_insert_only": "BEFORE INSERT ON audit_log FOR EACH ROW",
    "trigger_after": "AFTER UPDATE OR DELETE ON audit_log FOR EACH ROW",
}


@pytest.mark.parametrize(
    "case",
    [c for k in _RECREATED for c in _ids(k)],
    ids=lambda c: c["id"],
)
def test_trigger_made_conditional(
    case: dict[str, Any], engine: Engine, db_url: str
) -> None:
    settings = _db_settings(db_url)
    drop = "DROP TRIGGER audit_log_no_update_delete ON audit_log"
    create = (
        "CREATE TRIGGER audit_log_no_update_delete {events} "
        "EXECUTE FUNCTION audit_log_append_only()"
    )
    original = "BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW"
    with engine.begin() as conn:
        conn.execute(text(drop))
        conn.execute(text(create.format(events=_RECREATED[case["kind"]])))
    try:
        _expect(_db_result(engine, settings, case["check"]), case, "attack")
    finally:
        with engine.begin() as conn:
            conn.execute(text(drop))
            conn.execute(text(create.format(events=original)))
    _expect(_db_result(engine, settings, case["check"]), case, "control")
