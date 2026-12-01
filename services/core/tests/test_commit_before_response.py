"""The request's commit lands before its response is sent (#96).

FastAPI 0.165 ends ``yield`` dependencies after the response by default
(``scope="request"``). ``get_db`` commits after its yield, so a client could
send its next request, and read, before the previous one's commit landed. The
local smoke test failed now and then on exactly that: a read straight after a
write. ``DbSession`` now uses ``scope="function"``.

These tests run the app under uvicorn on a real socket (``TestClient`` runs the
whole request, background work included, before it returns, so it can't show
the race) and inject a commit delay through a session event.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from typing import Annotated, Any

import httpx2 as httpx
import pytest
import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from softauthn import BOOTSTRAP_TOKEN, DPoPAuth, SoftAuthenticator
from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.auth.deps import DbSession
from jarvis_core.db.engine import get_db
from jarvis_core.settings import Settings

COMMIT_DELAY = 0.3  # seconds; far longer than a loopback round trip
BOOT = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}

# The old behaviour, kept only as this file's positive control.
RequestScopedDb = Annotated[Session, Depends(get_db)]


def _probe_router() -> APIRouter:
    """Write and read routes on a scratch table, one per dependency scope."""
    router = APIRouter(prefix="/_probe")

    @router.post("/request-scope/{n}")
    def write_old(n: int, db: RequestScopedDb) -> dict[str, int]:
        db.execute(text("INSERT INTO commit_probe (n) VALUES (:n)"), {"n": n})
        return {"n": n}

    @router.post("/function-scope/{n}")
    def write_new(n: int, db: DbSession) -> dict[str, int]:
        db.execute(text("INSERT INTO commit_probe (n) VALUES (:n)"), {"n": n})
        return {"n": n}

    @router.get("/{n}")
    def read(n: int, db: DbSession) -> dict[str, bool]:
        row = db.execute(
            text("SELECT 1 FROM commit_probe WHERE n = :n"), {"n": n}
        ).first()
        return {"found": row is not None}

    return router


def _serve(app: FastAPI) -> Iterator[str]:
    """Run ``app`` under uvicorn on a free loopback port; yield its base URL."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="on"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            msg = "uvicorn did not start"
            raise RuntimeError(msg)
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


@pytest.fixture
def slow_commit_server(
    app_settings: Settings, clean_accounts: None, migrated_engine: Engine
) -> Iterator[str]:
    """The real app (plus probe routes) whose every commit sleeps first."""
    with migrated_engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS commit_probe (n int)"))
        conn.execute(text("DELETE FROM commit_probe"))
    app = create_app(app_settings)
    app.include_router(_probe_router())

    def delay(session: Session) -> None:
        time.sleep(COMMIT_DELAY)

    event.listen(app.state.session_factory, "before_commit", delay)
    try:
        yield from _serve(app)
    finally:
        app.state.engine.dispose()
        with migrated_engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS commit_probe"))


def test_positive_control_request_scope_reads_before_commit(
    slow_commit_server: str,
) -> None:
    """Control: the old scope really loses the race over a real socket, so the
    tests below would catch a return to it."""
    with httpx.Client(base_url=slow_commit_server, timeout=10) as c:
        assert c.post("/_probe/request-scope/1").status_code == 200
        assert c.get("/_probe/1").json() == {"found": False}
        time.sleep(COMMIT_DELAY * 3)
        assert c.get("/_probe/1").json() == {"found": True}


def test_db_session_commits_before_response(slow_commit_server: str) -> None:
    with httpx.Client(base_url=slow_commit_server, timeout=10) as c:
        assert c.post("/_probe/function-scope/2").status_code == 200
        assert c.get("/_probe/2").json() == {"found": True}


def test_auth_flow_reads_right_after_writes(slow_commit_server: str) -> None:
    """The smoke test's failed checks: each read straight after its write."""
    auth = SoftAuthenticator()
    with httpx.Client(base_url=slow_commit_server, timeout=10, auth=DPoPAuth()) as c:
        r = c.post(
            "/auth/register/options",
            json={"display_name": "Owner", "device_name": "Laptop"},
            headers=BOOT,
        )
        assert r.status_code == 200, r.text
        ceremony = r.json()
        r = c.post(
            "/auth/register/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": auth.register(ceremony["options"]),
            },
            headers=BOOT,
        )
        assert r.status_code == 200, r.text  # the challenge was committed
        bearer = {"Authorization": f"Bearer {r.json()['token']}"}
        assert c.get("/auth/me", headers=bearer).status_code == 200

        ceremony = c.post("/auth/login/options").json()
        r = c.post(
            "/auth/login/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": auth.assert_(ceremony["options"]),
            },
        )
        assert r.status_code == 200, r.text  # 'passkey login 200' in #96
        login: dict[str, Any] = r.json()
        bearer = {"Authorization": f"Bearer {login['token']}"}

        r = c.patch("/settings", json={"assistant_name": "Friday"}, headers=bearer)
        assert r.status_code == 200, r.text
        assert c.get("/auth/me", headers=bearer).json()["assistant_name"] == "Friday"
