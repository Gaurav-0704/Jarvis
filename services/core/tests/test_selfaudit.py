"""Security self-audit command (#140). The attack cases are in
``evals/security/cases/self_audit.json``; these cover the plumbing."""

from __future__ import annotations

import json
from collections.abc import Mapping

import pytest
from pydantic import BaseModel, SecretStr
from sqlalchemy import Connection, Engine, func, select, text

from jarvis_core.app import api_routes, create_app
from jarvis_core.db.models import AuditLogEntry
from jarvis_core.selfaudit import database, default_url, exit_code, probe, render
from jarvis_core.selfaudit.__main__ import main
from jarvis_core.selfaudit.results import Result, Status, counts
from jarvis_core.settings import Environment, Settings
from jarvis_guardian import egress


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


class _ProbeBody(BaseModel):
    text: str = "x"


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, str], bytes | None]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> probe.Response:
        self.sent.append((method, dict(headers), body))
        return probe.Response(200 if url.endswith("/health") else 401, {})


def test_unsafe_methods_go_without_a_body_and_with_a_probe_content_type() -> None:
    fetch = _Recorder()
    routes = [
        ("GET", "/a"),
        ("POST", "/b"),
        ("PUT", "/c"),
        ("PATCH", "/d"),
        ("DELETE", "/e"),
    ]
    probe.run("http://h", routes, frozenset(), fetch)
    sent = {m: (h, b) for m, h, b in fetch.sent[1:6]}
    assert sent["GET"] == ({}, None)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert sent[method] == ({"content-type": probe.PROBE_CONTENT_TYPE}, None)


def test_an_open_route_with_a_body_fails_validation_instead_of_running() -> None:
    """The point of the probe's request shape: an open route is reported,
    and its code doesn't run."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    ran: list[str] = []
    app = FastAPI()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/open")
    def open_route(body: _ProbeBody) -> dict[str, str]:
        ran.append(body.text)
        return {}

    client = TestClient(app)

    def fetch(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> probe.Response:
        r = client.request(method, url, headers=dict(headers), content=body)
        return probe.Response(r.status_code, dict(r.headers))

    results = probe.run("http://testserver", [("POST", "/open")], frozenset(), fetch)
    auth = next(r for r in results if r.check == "exposure.auth_required")
    assert auth.status is Status.FAIL
    assert "POST /open (422)" in auth.reason
    assert ran == []
    # Control: the same route does run when sent the JSON body it expects.
    assert client.post("/open", json={}).status_code == 200
    assert ran == ["x"]


def test_no_routes_to_probe_is_a_skip() -> None:
    results = probe.run("http://h", [], frozenset(), _Recorder())
    auth = next(r for r in results if r.check == "exposure.auth_required")
    assert auth.status is Status.SKIP


def test_route_list_failure_is_a_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    import jarvis_core.app
    from jarvis_core.selfaudit import run_all

    def broken() -> list[tuple[str, str]]:
        raise RuntimeError("x")

    monkeypatch.setattr(jarvis_core.app, "api_routes", broken)
    results = run_all(
        Settings(environment=Environment.TEST),
        env={},
        url="http://h",
        fetch=_Recorder(),
    )
    probed = [r for r in results if r.check.startswith("exposure.")]
    assert len(probed) == len(probe.PROBE_CHECKS)
    assert {r.status for r in probed} == {Status.SKIP}


def test_probe_ignores_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP(S)_PROXY must not route the probe (or its proxy credentials)
    anywhere else: with a dead proxy set, the local server still answers."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
            monkeypatch.setenv(var, "http://user:pw@127.0.0.1:9")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        port = server.server_address[1]
        with egress.probing_self(f"http://127.0.0.1:{port}"):
            response = probe.http_fetch("GET", f"http://127.0.0.1:{port}/", {}, None)
        assert response.status == 200
        # Control: an opener that honours the environment goes to the dead proxy.
        import urllib.request

        default = urllib.request.build_opener()
        with pytest.raises(OSError):
            default.open(f"http://127.0.0.1:{port}/", timeout=5)
    finally:
        server.shutdown()


def test_the_expected_trigger_body_is_the_migrations() -> None:
    """``APPEND_ONLY_BODY`` must match what migration 0001 creates (#171)."""
    import importlib

    from jarvis_core.selfaudit.database import APPEND_ONLY_BODY, normalise_sql

    migration = importlib.import_module(
        "jarvis_core.migrations.versions.0001_base_tables"
    )
    body = migration.APPEND_ONLY_FN.split("$$")[1]
    assert normalise_sql(body) == normalise_sql(APPEND_ONLY_BODY)


@pytest.mark.parametrize(
    ("rp_id", "origins", "ok"),
    [
        ("app.example.com", ["https://app.example.com"], True),
        ("example.com", ["https://APP.Example.com.", "https://example.com:8443"], True),
        ("example.com", ["https://evilexample.com"], False),
        ("example.com", ["https://app.example.com@evil.com"], False),
        ("example.com", ["https://[::1]"], False),
        ("example.com", ["https://sub.localhost"], False),
        ("com", ["https://anything.com"], False),
        ("127.1", ["https://127.1"], False),
        ("10.0.0.5", ["https://10.0.0.5"], False),
        ("::1", ["https://[::1]"], False),
    ],
)
def test_deployed_origins_must_be_on_the_rp_domain(
    rp_id: str, origins: list[str], ok: bool
) -> None:
    from jarvis_core.selfaudit import config

    settings = Settings(
        environment=Environment.STAGING, rp_id=rp_id, allowed_origins=origins
    )
    result = config.check_origins(settings, {})
    assert (result.status is Status.PASS) is ok, result


def test_a_probe_url_without_a_host_is_skipped_not_a_crash() -> None:
    """#348 review: ``http://:8000`` passes the netloc check but has no host."""
    results = probe.run("http://:8000", [], frozenset())
    assert results and all(r.status.value == "skip" for r in results)


# --- checks from OpenClaw's audit catalogue (#449) ---------------------------------


def test_secret_checks_name_variables_never_values() -> None:
    from jarvis_core.selfaudit import config

    token = "change-me-" + "q" * 30
    settings = Settings(
        environment=Environment.STAGING,
        bootstrap_token=SecretStr(token),
        app_role_password=SecretStr(token),
    )
    for result in (
        config.check_secrets(settings, {}),
        config.check_key_reuse(settings, {}),
    ):
        assert result.status is Status.FAIL
        assert token not in result.reason and token not in (result.fix or "")
        assert "JARVIS_BOOTSTRAP_TOKEN" in result.reason


def test_a_placeholder_only_warns_on_a_local_install() -> None:
    from jarvis_core.selfaudit import config

    local = Settings(environment=Environment.LOCAL, bootstrap_token=SecretStr("null"))
    assert config.check_secrets(local, {}).status is Status.WARN
    assert (
        config.check_secrets(local, {"RAILWAY_PROJECT_ID": "p"}).status is Status.FAIL
    )


def test_key_reuse_skips_a_malformed_keyring() -> None:
    """A malformed keyring is its own check's failure, not a crash here."""
    from jarvis_core.selfaudit import config

    settings = Settings(encryption_keys=SecretStr("k1:not-base64"))
    assert config.check_key_reuse(settings, {}).status is Status.PASS
    assert config.check_encryption_keys(settings, {}).status is Status.FAIL  # control


@pytest.mark.parametrize("value", ["127.0.0.1", "10.0.0.5,127.0.0.1", ""])
def test_forwarded_ips_without_a_wildcard_pass(value: str) -> None:
    from jarvis_core.selfaudit import config

    settings = Settings(client_ip_source="proxy", trusted_proxies=["10.0.0.5"])
    env = {"FORWARDED_ALLOW_IPS": value}
    assert config.check_client_ip(settings, env).status is Status.PASS
    env = {"FORWARDED_ALLOW_IPS": value + ",*"}  # control
    assert config.check_client_ip(settings, env).status is Status.FAIL


def test_the_app_role_password_is_meant_to_match_the_database_url() -> None:
    """The app connects as the app role: equal by design, not reuse."""
    from jarvis_core.selfaudit import config

    password = "p" * 32
    app = f"postgresql://jarvis_app:{password}@db:5432/jarvis"
    settings = Settings(
        database_url=SecretStr(app),
        migration_database_url=SecretStr(f"postgresql://postgres:{'o' * 32}@db/jarvis"),
        app_role_password=SecretStr(password),
    )
    assert config.check_key_reuse(settings, {}).status is Status.PASS
    owner = SecretStr(f"postgresql://postgres:{password}@db/jarvis")  # control
    settings = settings.model_copy(update={"migration_database_url": owner})
    result = config.check_key_reuse(settings, {})
    assert result.status is Status.FAIL and password not in result.reason


@pytest.mark.parametrize("everyone", ["*", "0.0.0.0/0", "::/0", "10.0.0.5, 0.0.0.0/0"])
def test_trusting_every_address_fails_however_it_is_written(everyone: str) -> None:
    from jarvis_core.selfaudit import config

    settings = Settings(client_ip_source="peer")
    result = config.check_client_ip(settings, {"FORWARDED_ALLOW_IPS": everyone})
    assert result.status is Status.FAIL
    control = {"FORWARDED_ALLOW_IPS": "10.0.0.5, 10.0.0.6/32"}
    assert config.check_client_ip(settings, control).status is Status.PASS


def test_a_generated_secret_in_angle_brackets_is_not_a_placeholder() -> None:
    from jarvis_core.selfaudit import config

    generated = "<k9$Qz!" + "r" * 24 + "#>"
    settings = Settings(
        environment=Environment.STAGING, redactor_token=SecretStr(generated)
    )
    assert config.check_secrets(settings, {}).status is Status.PASS
    blank = SecretStr("<your redactor token>")  # control: a template's blank
    settings = settings.model_copy(update={"redactor_token": blank})
    assert config.check_secrets(settings, {}).status is Status.FAIL


def test_an_unparseable_database_url_does_not_hide_other_findings() -> None:
    from jarvis_core.selfaudit import config

    settings = Settings(
        database_url=SecretStr("postgresql://app:pa[ss@db/jarvis"),
        bootstrap_token=SecretStr("change-me"),
    )
    assert config.check_secrets(settings, {}).status is Status.WARN
    assert config.check_key_reuse(settings, {}).status is Status.PASS


@pytest.mark.parametrize(
    "network", ["10.0.0.0/8", "0.0.0.0/1", "100.64.0.0/10", "fd00::/8"]
)
def test_trusting_a_network_warns(network: str) -> None:
    """#469 review: any network lets clients in it set their own address."""
    from jarvis_core.selfaudit import config

    settings = Settings(client_ip_source="peer")
    env = {"FORWARDED_ALLOW_IPS": f"127.0.0.1,{network}"}
    assert config.check_client_ip(settings, env).status is Status.WARN
    exact = {"FORWARDED_ALLOW_IPS": "127.0.0.1,10.0.0.5/32,::1/128"}  # control
    assert config.check_client_ip(settings, exact).status is Status.PASS


@pytest.mark.parametrize("password", ["postgres", "Jarvis", "password", "admin"])
def test_a_default_database_password_is_flagged(password: str) -> None:
    from jarvis_core.selfaudit import config

    url = SecretStr(f"postgresql://jarvis_app:{password}@db:5432/jarvis")
    deployed = Settings(environment=Environment.STAGING, database_url=url)
    result = config.check_secrets(deployed, {})
    assert result.status is Status.FAIL
    assert f":{password}@" not in result.reason and f" {password}," not in result.reason
    assert "JARVIS_DATABASE_URL" in result.reason  # the variable, never the value
    local = Settings(environment=Environment.LOCAL, database_url=url)
    assert config.check_secrets(local, {}).status is Status.WARN


def test_a_short_database_password_warns() -> None:
    from jarvis_core.selfaudit import config

    short = SecretStr("postgresql://jarvis_app:k8Zq2mW9xR@db/jarvis")  # 10 characters
    settings = Settings(environment=Environment.STAGING, database_url=short)
    assert config.check_secrets(settings, {}).status is Status.WARN
    good = SecretStr("postgresql://jarvis_app:" + "k8Zq2mW9xRt4Lp7N" + "@db/jarvis")
    settings = settings.model_copy(update={"database_url": good})  # control: 16
    assert config.check_secrets(settings, {}).status is Status.PASS
