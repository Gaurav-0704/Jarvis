"""Shared fixtures.

Database tests need ``JARVIS_TEST_DATABASE_URL`` (a disposable Postgres with
pgvector; its schema is dropped and recreated). Without it they are skipped,
unless ``JARVIS_REQUIRE_DB=1`` (set in CI), which turns the skip into a failure
so CI can never pass with the database tests silently missing.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from jarvis_core.migrate import upgrade
from jarvis_core.settings import normalise_database_url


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
