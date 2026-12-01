"""Job worker visibility (#95): a start log line, and ok / stale / off on
public /health with no timestamps."""

from __future__ import annotations

import json
import time

import pytest
from signing_client import SigningTestClient as TestClient
from sqlalchemy import Engine

from jarvis_core import app as app_module
from jarvis_core import daily
from jarvis_core.app import create_app
from jarvis_core.settings import Settings
from jarvis_core.worker_health import STALE_AFTER_TICKS, WorkerHeartbeat


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_heartbeat_reads_off_stale_and_ok() -> None:
    clock = Clock()
    assert WorkerHeartbeat(False, 30, clock).status() == "off"
    beat = WorkerHeartbeat(True, 30, clock)
    assert beat.status() == "stale"  # no tick yet: not proven alive
    beat.beat()
    assert beat.status() == "ok"
    clock.now += STALE_AFTER_TICKS * 30  # exactly at the limit: still ok
    assert beat.status() == "ok"
    clock.now += 1
    assert beat.status() == "stale"
    beat.beat()
    assert beat.status() == "ok"


def _health(c: TestClient) -> dict[str, str]:
    r = c.get("/health")
    assert r.status_code == 200
    body: dict[str, str] = r.json()
    assert set(body) == {"status", "worker"}  # no timestamps, nothing else
    return body


def _wait_for(c: TestClient, worker: str, seconds: float = 10) -> dict[str, str]:
    deadline = time.monotonic() + seconds
    body = _health(c)
    while body["worker"] != worker and time.monotonic() < deadline:
        time.sleep(0.1)
        body = _health(c)
    return body


@pytest.fixture
def jobs_settings(app_settings: Settings, migrated_engine: Engine) -> Settings:
    return app_settings.model_copy(update={"run_jobs": True})


def test_a_running_worker_says_ok_and_logs_its_start(
    jobs_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(jobs_settings)
    with TestClient(app) as c:
        assert _wait_for(c, "ok") == {"status": "ok", "worker": "ok"}
    app.state.engine.dispose()
    lines = [
        json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")
    ]
    started = [x for x in lines if x.get("msg") == "job worker started"]
    assert len(started) == 1
    assert set(started[0]) <= {
        "ts",
        "level",
        "logger",
        "msg",
        "poll_seconds",
    }  # ids only


def test_a_worker_whose_ticks_fail_is_stale(
    jobs_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> int:
        raise RuntimeError("database gone")

    monkeypatch.setattr(daily, "tick", broken)
    app = create_app(jobs_settings)
    with TestClient(app) as c:
        time.sleep(0.5)  # the first tick runs (and fails) at start
        assert _health(c) == {"status": "ok", "worker": "stale"}
    app.state.engine.dispose()


def test_a_worker_that_stops_ticking_turns_stale(
    jobs_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "JOB_POLL_SECONDS", 0.2)
    app = create_app(jobs_settings)
    with TestClient(app) as c:
        assert _wait_for(c, "ok")["worker"] == "ok"  # control: it was alive
        monkeypatch.setattr(
            daily, "tick", lambda *a, **k: (_ for _ in ()).throw(RuntimeError())
        )
        assert _wait_for(c, "stale", seconds=5)["worker"] == "stale"
    app.state.engine.dispose()


def test_no_worker_reads_off(app_settings: Settings, migrated_engine: Engine) -> None:
    app = create_app(app_settings)  # tests run no worker unless asked
    with TestClient(app) as c:
        assert _health(c) == {"status": "ok", "worker": "off"}
    app.state.engine.dispose()
