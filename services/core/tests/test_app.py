"""App skeleton tests (issue #4)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from jarvis_core.app import create_app
from jarvis_core.settings import Environment, Settings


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


def test_invalid_environment_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_ENVIRONMENT", "nope")
    with pytest.raises(ValueError):
        Settings()
