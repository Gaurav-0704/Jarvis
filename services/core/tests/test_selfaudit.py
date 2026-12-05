"""Security self-audit command (#140). The attack cases are in
``evals/security/cases/self_audit.json``; these cover the plumbing."""

from __future__ import annotations

import json
from collections.abc import Mapping

import pytest
from pydantic import SecretStr
from sqlalchemy import Connection, Engine, func, select, text

from jarvis_core.app import api_routes, create_app
from jarvis_core.db.models import AuditLogEntry
from jarvis_core.selfaudit import database, default_url, exit_code, probe, render
from jarvis_core.selfaudit.__main__ import main
from jarvis_core.selfaudit.results import Result, Status, counts
from jarvis_core.settings import Environment, Settings


def test_default_url_uses_port() -> None:
    assert default_url({"PORT": "8080"}) == "http://127.0.0.1:8080"
    assert default_url({}) == "http://127.0.0.1:8000"
    assert default_url({"PORT": "x; rm"}) == "http://127.0.0.1:8000"


def test_exit_code_and_counts() -> None:
    ok = [Result("a", Status.PASS, "r"), Result("b", Status.WARN, "r", "f")]
    assert exit_code(ok) == 0
    assert exit_code([*ok, Result("c", Status.SKIP, "r")]) == 0
    assert exit_code([*ok, Result("d", Status.FAIL, "r", "f")]) == 1
    assert counts(ok) == {"pass": 1, "warn": 1, "fail": 0, "skip": 0}


def test_render_text_and_json() -> None:
    results = [
        Result("config.x", Status.FAIL, "Bad thing.", "Do this."),
        Result("config.y", Status.PASS, "Fine."),
    ]
    out = render(results, environment="test", as_json=False)
    assert "FAIL  config.x  Bad thing." in out
    assert "Fix: Do this." in out
    assert out.endswith("Summary: 1 pass, 0 warn, 1 fail, 0 skip")
    body = json.loads(render(results, environment="test", as_json=True))
    assert body["summary"]["fail"] == 1
    assert body["results"][0] == {
        "check": "config.x",
        "status": "fail",
        "reason": "Bad thing.",
        "fix": "Do this.",
    }


def test_render_masks_secrets_longest_first() -> None:
    results = [Result("c", Status.FAIL, "abc-secret and abc", "")]
    out = render(results, environment="t", as_json=False, secrets=["abc", "abc-secret"])
    assert "abc" not in out
    assert out.count("[redacted]") == 2


def test_api_routes_are_the_apps_routes(app_settings: Settings) -> None:
    """The probe's route list (a bare app) is every route the real app has."""
    methods = {"get", "post", "put", "patch", "delete"}
    spec = create_app(app_settings).openapi()
    real = {
        (m.upper(), p) for p, ops in spec["paths"].items() for m in ops if m in methods
    }
    assert set(api_routes()) == real


class _Fetch:
    def __init__(self, responses: Mapping[str, int], *, down: bool = False) -> None:
        self.responses = responses
        self.down = down
        self.calls: list[tuple[str, str]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> probe.Response:
        self.calls.append((method, url))
        assert "authorization" not in {h.lower() for h in headers}
        if self.down:
            raise ConnectionRefusedError
        path = "/" + url.split("/", 3)[3]
        return probe.Response(self.responses.get(path, 401), {})


def test_probe_unreachable_is_skip_never_pass() -> None:
    fetch = _Fetch({}, down=True)
    results = probe.run("http://127.0.0.1:1", [("GET", "/x")], frozenset(), fetch)
    assert [r.status for r in results] == [Status.SKIP] * len(probe.PROBE_CHECKS)


def test_probe_unhealthy_is_skip() -> None:
    fetch = _Fetch({"/health": 503})
    results = probe.run("http://127.0.0.1:1", [], frozenset(), fetch)
    assert {r.status for r in results} == {Status.SKIP}
    assert fetch.calls == [("GET", "http://127.0.0.1:1/health")]


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://h/", "127.0.0.1:80", ""])
def test_probe_refuses_other_schemes(url: str) -> None:
    fetch = _Fetch({"/health": 200})
    results = probe.run(url, [], frozenset(), fetch)
    assert {r.status for r in results} == {Status.SKIP}
    assert fetch.calls == []


def test_probe_ignores_path_and_query_in_url() -> None:
    fetch = _Fetch({"/health": 200, "/docs": 404, "/redoc": 404})
    probe.run("http://127.0.0.1:1/some/path?q=1", [], frozenset(), fetch)
    assert all(u.startswith("http://127.0.0.1:1/") for _, u in fetch.calls)
    assert ("GET", "http://127.0.0.1:1/health") in fetch.calls


def test_probe_fills_path_parameters_and_skips_public() -> None:
    fetch = _Fetch({"/health": 200})
    routes = [("GET", "/tasks/{task_id}"), ("POST", "/auth/login/options")]
    public = frozenset({("POST", "/auth/login/options")})
    results = probe.run("http://h", routes, public, fetch)
    auth = next(r for r in results if r.check == "exposure.auth_required")
    assert auth.status is Status.PASS
    assert ("GET", "http://h/tasks/00000000-0000-0000-0000-000000000001") in fetch.calls
    assert ("POST", "http://h/auth/login/options") not in fetch.calls


def test_cli_without_database_or_probe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("JARVIS_DATABASE_URL", raising=False)
    monkeypatch.setenv("JARVIS_ENVIRONMENT", "test")
    code = main(["--json", "--no-probe"])
    body = json.loads(capsys.readouterr().out)
    assert code == (1 if body["summary"]["fail"] else 0)
    statuses = {r["check"]: r["status"] for r in body["results"]}
    assert statuses["database.schema"] == "skip"
    assert statuses["exposure.reachable"] == "skip"
    assert statuses["gate.policy"] == "pass"


def test_cli_fails_on_a_failed_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("JARVIS_DATABASE_URL", raising=False)
    monkeypatch.setenv("JARVIS_ENVIRONMENT", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stray")
    assert main(["--no-probe"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  config.model_key" in out
    assert "stray" not in out


def test_database_checks_cannot_write(
    migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch, db_url: str
) -> None:
    """The transaction is read-only: a check that tried to write is refused
    (reported as skip) and nothing lands."""

    insert = text(
        "INSERT INTO audit_log (owner_id, seq, ts, actor, action, target, "
        "details, prev_hash, hash) VALUES (gen_random_uuid(), 1, now(), "
        "'x', 'x', 'user:x', '{}', 'x', 'x')"
    )
    # Positive control: the same insert works in an ordinary transaction.
    with migrated_engine.connect() as conn, conn.begin() as trans:
        conn.execute(insert)
        trans.rollback()

    def writer(conn: Connection, settings: Settings) -> Result:
        conn.execute(insert)
        return Result("database.schema", Status.PASS, "wrote")

    monkeypatch.setattr(
        database,
        "_CHECKS",
        (writer, *database._CHECKS[1:]),
    )
    with migrated_engine.connect() as conn:
        before = conn.scalar(select(func.count()).select_from(AuditLogEntry))
    settings = Settings(environment=Environment.TEST, database_url=SecretStr(db_url))
    results = database.run(migrated_engine, settings)
    assert results[0].status is Status.SKIP
    assert results[0].reason == "The database refused the query."
    with migrated_engine.connect() as conn:
        after = conn.scalar(select(func.count()).select_from(AuditLogEntry))
    assert after == before


def test_config_check_ids_match_function_names() -> None:
    """run_all names a crashed config check after its function."""
    from jarvis_core.selfaudit import config

    settings = Settings(environment=Environment.TEST)
    for check in config.CHECKS:
        assert check(settings, {}).check == "config." + check.__name__.removeprefix(
            "check_"
        )


def test_a_crashing_check_is_a_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis_core.selfaudit import config, run_all

    def boom(settings: Settings, env: Mapping[str, str]) -> Result:
        raise KeyError("x")

    boom.__name__ = "check_sessions"
    monkeypatch.setattr(config, "CHECKS", (boom,))
    results = run_all(Settings(environment=Environment.TEST), env={}, url=None)
    assert results[0] == Result(
        "config.sessions", Status.SKIP, "The check could not run."
    )


def test_identical_database_urls_warn() -> None:
    from jarvis_core.selfaudit import config

    url = SecretStr("postgresql://owner:pw@db/jarvis")
    same = Settings(
        environment=Environment.STAGING,
        database_url=url,
        migration_database_url=SecretStr("postgres://owner:pw@db/jarvis"),
    )
    assert config.check_database_roles(same, {}).status is Status.WARN
    split = same.model_copy(
        update={"database_url": SecretStr("postgresql://jarvis_app:pw@db/jarvis")}
    )
    assert config.check_database_roles(split, {}).status is Status.PASS
