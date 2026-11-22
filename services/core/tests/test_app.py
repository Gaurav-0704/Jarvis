"""App skeleton tests (issue #4)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from jarvis_core.app import create_app
from jarvis_core.settings import Environment, Settings
from jarvis_guardian.crypto import CryptoError, generate_key


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(Settings(environment=Environment.TEST)))


def test_health_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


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
