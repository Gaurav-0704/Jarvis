"""Fail the run on unexpected test skips (loaded for every pytest run).

A skipped test checks nothing, so in CI (``JARVIS_STRICT_SKIPS=1``) every
skip must be listed in ``ALLOWED_SKIPS`` with the reason it is expected.
Locally, skips are allowed (a laptop may lack the database or git).
"""

from __future__ import annotations

import os

import pytest

# Test node id -> why skipping it in CI is expected. Keep this empty when
# possible: a test that can't run in CI should be fixed, not listed.
ALLOWED_SKIPS: dict[str, str] = {}

_SKIPPED: list[tuple[str, str]] = []


def strict() -> bool:
    """Whether unexpected skips fail the run (CI)."""
    return os.environ.get("JARVIS_STRICT_SKIPS") == "1"


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Record every skip, in setup (skipif, fixtures) or in the test body."""
    if report.skipped and report.nodeid not in ALLOWED_SKIPS:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else ""
        _SKIPPED.append((report.nodeid, str(reason)))


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """In strict mode, turn any unexpected skip into a failed run."""
    if strict() and _SKIPPED:
        lines = "\n".join(f"  {nodeid}: {reason}" for nodeid, reason in _SKIPPED)
        print(
            f"\nUnexpected skips (add to ALLOWED_SKIPS with a reason, or fix):\n{lines}"
        )
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
