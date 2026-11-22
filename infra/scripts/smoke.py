"""End-to-end smoke test against a running core (local Compose or staging).

    SMOKE_BASE_URL=http://127.0.0.1:8000 SMOKE_BOOTSTRAP_TOKEN=... \
        python infra/scripts/smoke.py

Exercises the Phase 0 main path: health, auth-required everywhere, first-owner
passkey bootstrap, passkey login, kill switch on and off, device list, logout.
Uses the test software authenticator, so run it only against an empty
deployment (it registers the first owner). It prints no secrets: session
tokens are never printed.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import httpx2 as httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services/core/tests/support"))

from softauthn import SoftAuthenticator  # noqa: E402

BASE = os.environ.get("SMOKE_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
BOOT = os.environ["SMOKE_BOOTSTRAP_TOKEN"]
ORIGIN = os.environ.get("SMOKE_ORIGIN", "http://localhost:8081")
RP_ID = os.environ.get("SMOKE_RP_ID", "localhost")

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Record one check."""
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def main() -> int:
    """Run the smoke test. Returns a process exit code."""
    c = httpx.Client(base_url=BASE, timeout=15)
    auth = SoftAuthenticator(rp_id=RP_ID, origin=ORIGIN)

    r = c.get("/health")
    check("GET /health 200", r.status_code == 200 and r.json() == {"status": "ok"})
    for method, path in [
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
    ]:
        r = c.request(method, path)
        check(f"{method} {path} 404", r.status_code == 404, str(r.status_code))
    for method, path in [
        ("GET", "/auth/me"),
        ("GET", "/auth/devices"),
        ("GET", "/settings"),
        ("PUT", "/settings/kill-switch"),
        ("POST", "/auth/logout"),
    ]:
        r = c.request(method, path, json={})
        check(
            f"{method} {path} 401 without auth",
            r.status_code == 401,
            str(r.status_code),
        )
    r = c.post(
        "/auth/register/options", json={"display_name": "Smoke", "device_name": "x"}
    )
    check("bootstrap without token 401", r.status_code == 401, str(r.status_code))

    headers = {"X-Bootstrap-Token": BOOT}
    r = c.post(
        "/auth/register/options",
        json={"display_name": "Smoke Owner", "device_name": "Smoke laptop"},
        headers=headers,
    )
    check("bootstrap options 200", r.status_code == 200, str(r.status_code))
    if r.status_code != 200:
        return _summary()
    ceremony: dict[str, Any] = r.json()
    r = c.post(
        "/auth/register/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.register(ceremony["options"]),
        },
        headers=headers,
    )
    check("bootstrap verify 200 (owner + passkey + session)", r.status_code == 200)
    if r.status_code != 200:
        return _summary()
    token = r.json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}

    r = c.get("/auth/me", headers=bearer)
    check(
        "GET /auth/me 200, default assistant name",
        r.status_code == 200 and r.json()["assistant_name"] == "Jarvis",
    )

    r = c.post(
        "/auth/register/options",
        json={"display_name": "Second", "device_name": "x"},
        headers=headers,
    )
    check(
        "bootstrap closed after first owner", r.status_code == 401, str(r.status_code)
    )

    ceremony = c.post("/auth/login/options").json()
    r = c.post(
        "/auth/login/verify",
        json={
            "challenge_id": ceremony["challenge_id"],
            "credential": auth.assert_(ceremony["options"]),
        },
    )
    check("passkey login 200", r.status_code == 200)
    login_token = r.json().get("token", "") if r.status_code == 200 else ""
    login_bearer = {"Authorization": f"Bearer {login_token}"}

    r = c.put("/settings/kill-switch", json={"enabled": True}, headers=bearer)
    check("kill switch on", r.status_code == 200 and r.json()["kill_switch"] is True)
    r = c.put("/settings/kill-switch", json={"enabled": False}, headers=bearer)
    check("kill switch off", r.status_code == 200 and r.json()["kill_switch"] is False)

    r = c.get("/auth/devices", headers=bearer)
    check("device list has 1 device", r.status_code == 200 and len(r.json()) == 1)

    r = c.post("/auth/logout", headers=login_bearer)
    check("logout 204", r.status_code == 204, str(r.status_code))
    r = c.get("/auth/me", headers=login_bearer)
    check("logged-out token rejected", r.status_code == 401, str(r.status_code))
    r = c.get("/auth/me", headers=bearer)
    check("other session still valid", r.status_code == 200)
    return _summary()


def _summary() -> int:
    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
