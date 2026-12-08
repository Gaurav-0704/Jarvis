"""Every endpoint requires auth except the explicit public list (issue #6).

CLAUDE.md rule 13. The test walks every registered route (via the app's
OpenAPI schema, which is generated but never served), so a new endpoint that
forgets the session dependency fails CI. Routes must therefore never use
``include_in_schema=False``.
"""

from __future__ import annotations

import re

import pytest
from signing_client import SigningTestClient as TestClient

from jarvis_core.app import PUBLIC_ROUTES, create_app
from jarvis_core.settings import Settings

_METHODS = {"get", "post", "put", "patch", "delete"}


def _routes(settings: Settings) -> list[tuple[str, str]]:
    spec = create_app(settings).openapi()
    return [
        (method.upper(), path)
        for path, ops in spec["paths"].items()
        for method in ops
        if method in _METHODS
    ]


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000001", path)


def test_public_list_matches_app(app_settings: Settings) -> None:
    routes = set(_routes(app_settings))
    assert routes >= PUBLIC_ROUTES, f"stale public entries: {PUBLIC_ROUTES - routes}"


def test_every_non_public_route_returns_401(
    client: TestClient, app_settings: Settings
) -> None:
    checked = 0
    for method, path in _routes(app_settings):
        if (method, path) in PUBLIC_ROUTES:
            continue
        r = client.request(method, _concrete(path), json={})
        assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
        checked += 1
    assert checked >= 5


# OpenClaw advisory families (#450): forged identity headers from a "trusted"
# proxy, client-declared scopes, and loopback locality each let a caller in
# there. Here a caller's identity is its session token plus a proof from the
# key that session is bound to, nothing else.
_FORGED_HEADERS = {
    "X-Forwarded-User": "owner",
    "X-Remote-User": "owner",
    "Remote-User": "owner",
    "X-Auth-Request-Email": "owner@example.com",
    "Tailscale-User-Login": "owner@example.com",
    "X-Owner-Id": "00000000-0000-0000-0000-000000000001",
    "X-User-Id": "00000000-0000-0000-0000-000000000001",
    "Authorization": "Bearer x",
    "X-Scopes": "operator.admin",
    "X-Forwarded-For": "127.0.0.1",
    "X-Real-IP": "127.0.0.1",
    "Forwarded": "for=127.0.0.1",
    "Origin": "http://localhost:8081",
}
_FORGED_BODY = {
    "owner_id": "00000000-0000-0000-0000-000000000001",
    "scopes": ["operator.admin"],
    "role": "admin",
}


def test_forged_identity_scope_or_loopback_get_nothing(
    app_settings: Settings, clean_accounts: None
) -> None:
    app = create_app(app_settings)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        # Positive control: the loopback caller reaches the app at all.
        assert c.get("/health", headers=_FORGED_HEADERS).status_code == 200
        checked = 0
        for method, path in _routes(app_settings):
            if (method, path) in PUBLIC_ROUTES:
                continue
            r = c.request(
                method, _concrete(path), json=_FORGED_BODY, headers=_FORGED_HEADERS
            )
            assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
            checked += 1
        assert checked >= 5
    app.state.engine.dispose()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/auth/register/options"),
        ("POST", "/auth/register/verify"),
    ],
)
def test_bootstrap_routes_401_without_token(
    client: TestClient, method: str, path: str
) -> None:
    body = (
        {"display_name": "a", "device_name": "b"}
        if path.endswith("options")
        else {"challenge_id": "00000000-0000-0000-0000-000000000001", "credential": {}}
    )
    assert client.request(method, path, json=body).status_code == 401


def test_login_verify_401_with_garbage(client: TestClient) -> None:
    body = {"challenge_id": "00000000-0000-0000-0000-000000000001", "credential": {}}
    assert client.post("/auth/login/verify", json=body).status_code == 401


def test_login_options_reveals_no_account_data(client: TestClient) -> None:
    r = client.post("/auth/login/options")
    assert r.status_code == 200
    options = r.json()["options"]
    assert "allowCredentials" not in options or options["allowCredentials"] == []
