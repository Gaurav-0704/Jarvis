"""Shared fixtures.

Database tests need ``JARVIS_TEST_DATABASE_URL`` (a disposable Postgres with
pgvector; its schema is dropped and recreated). Without it they are skipped,
unless ``JARVIS_REQUIRE_DB=1`` (set in CI), which turns the skip into a failure
so CI can never pass with the database tests silently missing.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from softauthn import BOOTSTRAP_TOKEN
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from jarvis_core.app import create_app
from jarvis_core.migrate import upgrade
from jarvis_core.settings import Environment, Settings, normalise_database_url


def _test_db_url() -> str | None:
    raw = os.environ.get("JARVIS_TEST_DATABASE_URL")
    return normalise_database_url(raw) if raw else None


@pytest.fixture(scope="session")
def db_url() -> str:
    url = _test_db_url()
    if url is None:
        if os.environ.get("JARVIS_REQUIRE_DB") == "1":
            pytest.fail("JARVIS_REQUIRE_DB=1 but JARVIS_TEST_DATABASE_URL is unset")
        pytest.skip("JARVIS_TEST_DATABASE_URL not set")
    return url


def reset_schema(engine: Engine) -> None:
    """Drop and recreate the public schema (test database only)."""
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))


@pytest.fixture(scope="session")
def migrated_engine(db_url: str) -> Iterator[Engine]:
    engine = create_engine(db_url)
    reset_schema(engine)
    upgrade(db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def app_settings(db_url: str) -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=SecretStr(db_url),
        rp_id="localhost",
        allowed_origins=["http://localhost:8081"],
        bootstrap_token=SecretStr(BOOTSTRAP_TOKEN),
    )


@pytest.fixture
def clean_accounts(migrated_engine: Engine) -> None:
    """Remove accounts so bootstrap is open again. Audit rows stay (append-only)."""
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM auth_challenges"))
        conn.execute(text("DELETE FROM users"))  # cascades devices/sessions/settings


@pytest.fixture
def client(app_settings: Settings, clean_accounts: None) -> Iterator[TestClient]:
    app = create_app(app_settings)
    with TestClient(app) as c:
        yield c
    app.state.engine.dispose()


@pytest.fixture
def db(migrated_engine: Engine) -> Iterator[Session]:
    """A session inside a transaction that is rolled back after the test."""
    with migrated_engine.connect() as conn:
        outer = conn.begin()
        session = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            session.close()
            outer.rollback()


def _route_paths(app: Any) -> set[str]:
    """Every route path, including those inside included routers (FastAPI
    0.165 wraps them, so ``app.routes`` alone misses them)."""
    paths: set[str] = set()
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is not None:
            paths |= {c.path for c in contexts()}
        elif getattr(route, "path", None):
            paths.add(route.path)
    return paths


@pytest.fixture
def route_paths() -> Callable[[Any], set[str]]:
    """``route_paths(app)``: all route paths of an app."""
    return _route_paths
