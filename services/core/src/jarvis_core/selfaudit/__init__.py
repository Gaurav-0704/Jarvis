"""Security self-audit (#140, ADR 0035): read-only checks of this instance.

    python -m jarvis_core.selfaudit [--json] [--url URL] [--no-probe]

Four groups: configuration, database, policy gate, exposure (an HTTP probe
of the running server). Each check reports pass, warn, fail or skip (could
not check) with a fixed reason and fix. The exit code is 1 if any check
fails. Nothing is written anywhere: the database checks run in a read-only
transaction, and the output holds no secret, token, text or owner id.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

from sqlalchemy import Engine

from jarvis_core.selfaudit import config, database, gate, probe
from jarvis_core.selfaudit.results import Result, Status, exit_code, render, skip
from jarvis_core.settings import Settings

__all__ = ["Result", "Status", "default_url", "exit_code", "render", "run_all"]


def default_url(env: Mapping[str, str]) -> str:
    """The local server: ``$PORT`` as Railway and the image set it, else 8000."""
    port = env.get("PORT", "").strip()
    return f"http://127.0.0.1:{port if port.isdigit() else '8000'}"


def _guarded(name: str, check: Callable[[], Result]) -> Result:
    """Run one check; an unexpected error is a skip, never a crash or a pass."""
    try:
        return check()
    except Exception:  # one check must not hide the rest
        return skip(name, "The check could not run.")


def run_all(
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    engine: Engine | None = None,
    url: str | None = None,
    fetch: probe.Fetch = probe.http_fetch,
) -> list[Result]:
    """Run every check. ``url=None`` skips the HTTP probe."""
    environ = dict(os.environ if env is None else env)
    results = [
        _guarded(
            "config." + check.__name__.removeprefix("check_"),
            lambda check=check: check(settings, environ),  # type: ignore[misc]
        )
        for check in config.CHECKS
    ]
    results += database.run(engine, settings)
    results.append(_guarded("gate.policy", gate.check_policy))
    if url is None:
        results += [skip(n, "The probe was turned off.") for n in probe.PROBE_CHECKS]
    else:
        results += _probe(url, fetch)
    return results


def _probe(url: str, fetch: probe.Fetch) -> list[Result]:
    """The HTTP probe; if the route list can't be built, every probe check
    is a skip (never a crash or a pass)."""
    try:
        # The app module is heavy (every router); import it only when run.
        from jarvis_core.app import PUBLIC_ROUTES, api_routes

        routes = api_routes()
    except Exception:  # one check must not hide the rest
        return [
            skip(n, "The route list could not be built.") for n in probe.PROBE_CHECKS
        ]
    return probe.run(url, routes, PUBLIC_ROUTES, fetch)
