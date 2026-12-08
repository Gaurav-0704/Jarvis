"""App skeleton tests (issue #4)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient

from jarvis_core.app import create_app
from jarvis_core.settings import Environment, Settings
from jarvis_guardian.crypto import CryptoError, generate_key


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(environment=Environment.TEST)))


def test_health_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "worker": "off"}  # no worker here (#95)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_framework_docs_disabled(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_ENVIRONMENT", "staging")
    monkeypatch.setenv("JARVIS_LOG_LEVEL", "DEBUG")
    settings = Settings()
    assert settings.environment is Environment.STAGING
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize("env", [Environment.STAGING, Environment.PRODUCTION])
def test_deployed_env_requires_db_and_keys(env: Environment) -> None:
    with pytest.raises(RuntimeError, match=r"JARVIS_DATABASE_URL.*ENCRYPTION_KEYS"):
        create_app(Settings(environment=env))


def test_malformed_keyring_rejected_at_startup() -> None:
    settings = Settings(
        environment=Environment.TEST,
        encryption_keys=SecretStr("k1:tooshort"),
    )
    with pytest.raises(CryptoError):
        create_app(settings)


_PLANTED = generate_key()[:24]  # random, so it can't match by chance
_MALFORMED = [
    _PLANTED,  # a bare key, no "kid:" (the staging failure, #72)
    f"k1:{_PLANTED}",  # not 32 bytes
    "k1:***not base64***",
]
_KEY_FIELDS = {
    "JARVIS_ENCRYPTION_KEYS": "encryption_keys",
    "JARVIS_NAME_HASH_KEYS": "name_hash_keys",
}


@pytest.mark.parametrize("bad", _MALFORMED)
@pytest.mark.parametrize("variable", sorted(_KEY_FIELDS))
def test_a_malformed_keyring_names_its_variable_not_its_value(
    variable: str, bad: str
) -> None:
    good = {f: SecretStr(f"{f[0]}1:{generate_key()}") for f in _KEY_FIELDS.values()}
    good[_KEY_FIELDS[variable]] = SecretStr(bad)
    settings = Settings(environment=Environment.TEST, **good)  # type: ignore[arg-type]
    with pytest.raises(CryptoError) as caught:
        create_app(settings)
    message = str(caught.value)
    assert message.startswith(f"{variable}: ")
    assert _PLANTED not in message and bad not in message
    other = (set(_KEY_FIELDS) - {variable}).pop()
    assert other not in message


def test_migrate_names_the_malformed_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis_core import migrate

    monkeypatch.setenv("JARVIS_ENVIRONMENT", "test")
    monkeypatch.setenv("JARVIS_DATABASE_URL", "postgresql://u@127.0.0.1:1/none")
    monkeypatch.setenv("JARVIS_ENCRYPTION_KEYS", f"k1:{generate_key()}")
    monkeypatch.setenv("JARVIS_NAME_HASH_KEYS", _PLANTED)
    with pytest.raises(CryptoError, match=r"^JARVIS_NAME_HASH_KEYS: keyring entries"):
        migrate.main(["upgrade"])


def test_individual_keys_registered_as_secrets() -> None:
    k1, k2 = generate_key(), generate_key()
    settings = Settings(encryption_keys=SecretStr(f"a:{k1},b:{k2}"))
    assert {k1, k2} <= set(settings.secret_values())
    assert k1 not in repr(settings)


def test_invalid_environment_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_ENVIRONMENT", "nope")
    with pytest.raises(ValueError):
        Settings()


def test_empty_env_values_are_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "ENCRYPTION_KEYS", "BOOTSTRAP_TOKEN"):
        monkeypatch.setenv(f"JARVIS_{name}", "")
    settings = Settings()
    assert settings.database_url is None
    assert settings.encryption_keys is None
    assert settings.bootstrap_token is None


@pytest.mark.parametrize(
    ("rp_id", "origins"),
    [
        ("localhost", ["https://app.example.com"]),
        ("app.example.com", ["http://app.example.com"]),
        ("app.example.com", []),
    ],
)
def test_deployed_env_requires_real_passkey_domain(
    rp_id: str, origins: list[str]
) -> None:
    settings = Settings(
        environment=Environment.STAGING,
        database_url=SecretStr("postgresql://u:p@h/d"),
        encryption_keys=SecretStr(f"k1:{generate_key()}"),
        rp_id=rp_id,
        allowed_origins=origins,
    )
    with pytest.raises(RuntimeError, match="JARVIS_"):
        settings.validate_for_environment()


@pytest.mark.parametrize(
    ("environment", "starts"),
    [(Environment.STAGING, True), (Environment.PRODUCTION, False)],
)
def test_developer_tools_never_start_in_production(
    environment: Environment, starts: bool
) -> None:
    """#378: the verifier eval spends model budget; production refuses the flag."""
    settings = Settings(
        environment=environment,
        database_url=SecretStr("postgresql://u:p@h/d"),
        encryption_keys=SecretStr(f"k1:{generate_key()}"),
        name_hash_keys=SecretStr(f"k1:{generate_key()}"),
        rp_id="app.example.com",
        allowed_origins=["https://app.example.com"],
        client_ip_source="peer",
        developer_tools=True,
    )
    if starts:
        settings.validate_for_environment()  # control
    else:
        with pytest.raises(RuntimeError, match="JARVIS_DEVELOPER_TOOLS"):
            settings.validate_for_environment()


def test_railway_without_environment_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round-2 review B5: missing JARVIS_ENVIRONMENT on Railway must not fail open."""
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "staging")
    settings = Settings()
    assert settings.environment is Environment.LOCAL
    assert settings.is_deployed()
    with pytest.raises(RuntimeError, match="JARVIS_ENVIRONMENT"):
        settings.validate_for_environment()


def _preflight(client: TestClient, origin: str) -> Any:
    return client.options(
        "/auth/me",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )


def test_cors_allows_only_app_origins(client: TestClient) -> None:
    """ADR 0004: CORS mirrors the WebAuthn allowed origins, no wildcard."""
    ok = _preflight(client, "http://localhost:8081")
    assert ok.status_code == 200
    assert ok.headers["access-control-allow-origin"] == "http://localhost:8081"
    assert "access-control-allow-credentials" not in ok.headers

    bad = _preflight(client, "https://evil.example")
    assert "access-control-allow-origin" not in bad.headers


# --- Model settings (#48) -------------------------------------------------
# Key-shaped values are built at runtime so secret scanners don't flag them.
_FAKE_KEY = "sk-" + "ant-api03-" + "x" * 40


def test_model_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis_agents.roles import DEFAULT_MODELS, Role

    monkeypatch.setenv("JARVIS_MODEL_VERIFIER_HIGH_STAKES", "claude-sonnet-5-5")
    monkeypatch.setenv("JARVIS_MODEL_CEO", "")
    models = Settings().role_models()
    assert models.model_for(Role.VERIFIER_HIGH_STAKES) == "claude-sonnet-5-5"
    assert models.model_for(Role.CEO) == DEFAULT_MODELS[Role.CEO]


def test_unpriced_model_refused_at_startup() -> None:
    settings = Settings(environment=Environment.TEST, model_router="claude-unknown")
    with pytest.raises(ValueError, match="price table"):
        settings.validate_for_environment()


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("sk-" + "ant-admin01-" + "x" * 40, "admin key"),
        ("not-a-key-" + "x" * 40, "does not look like"),
        ("sk-" + "ant-api03-short", "does not look like"),
        (_FAKE_KEY + " ", "whitespace"),
    ],
)
def test_bad_anthropic_key_refused_without_echoing_it(value: str, reason: str) -> None:
    settings = Settings(
        environment=Environment.TEST, anthropic_api_key=SecretStr(value)
    )
    with pytest.raises(RuntimeError, match=reason) as exc:
        settings.validate_for_environment()
    assert value.strip() not in str(exc.value)


def test_anthropic_key_is_a_registered_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_ANTHROPIC_API_KEY", _FAKE_KEY)
    settings = Settings(environment=Environment.TEST)
    settings.validate_for_environment()
    assert _FAKE_KEY in settings.secret_values()
    assert _FAKE_KEY not in repr(settings)


def test_unprefixed_anthropic_key_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", _FAKE_KEY)
    assert Settings().anthropic_api_key is None


def test_ambient_anthropic_variables_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis_agents.anthropic_provider import AnthropicEnvironmentError

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://evil.example")
    settings = Settings(
        environment=Environment.TEST, anthropic_api_key=SecretStr(_FAKE_KEY)
    )
    with pytest.raises(AnthropicEnvironmentError, match="ANTHROPIC_BASE_URL") as exc:
        settings.validate_for_environment()
    assert "evil.example" not in str(exc.value)


def test_output_cap_override_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis_agents.roles import Role

    monkeypatch.setenv("JARVIS_MAX_TOKENS_CEO", "2048")
    assert Settings().role_models().max_tokens_for(Role.CEO) == 2048
    monkeypatch.setenv("JARVIS_MAX_TOKENS_CEO", "0")
    with pytest.raises(ValueError, match="max_tokens_ceo"):
        Settings()
