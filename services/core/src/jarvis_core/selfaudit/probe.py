"""Exposure checks over HTTP (#140): the running server, seen from outside.

Sends requests with no session to every non-public route, the framework's
docs routes, a cross-origin preflight and the web app. It never sends a
token and never follows a redirect. An unreachable server is ``skip``,
never ``pass``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from jarvis_core.selfaudit.results import Result, fail, passed, skip
from jarvis_guardian import egress

TIMEOUT_SECONDS = 5.0
FOREIGN_ORIGIN = "https://selfaudit.invalid"
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect")
PROBE_CHECKS = (
    "exposure.reachable",
    "exposure.auth_required",
    "exposure.docs_off",
    "exposure.cors",
    "exposure.headers",
)
_PLACEHOLDER = "00000000-0000-0000-0000-000000000001"
_SHOWN = 5  # routes named in a failure, at most
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Unsafe methods go with no body and a content type no route accepts, so a
# route that is open by mistake fails validation instead of running.
PROBE_CONTENT_TYPE = "application/x-jarvis-probe"


@dataclass(frozen=True)
class Response:
    """What the probe needs from a response."""

    status: int
    headers: Mapping[str, str]


Fetch = Callable[[str, str, Mapping[str, str], bytes | None], Response]


def http_fetch(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> Response:
    """One request through the egress ``self`` purpose (#185): only the
    origin :func:`run` fixed for the probe (``egress.probing_self``), no
    environment proxies; a 3xx is an answer, never followed. Any status is a
    response; a connection error or a block raises ``OSError``."""
    try:
        with egress.client(egress.Purpose.SELF, timeout=TIMEOUT_SECONDS) as http:
            r = http.request(method, url, headers=dict(headers), content=body)
            return Response(r.status_code, {k.lower(): v for k, v in r.headers.items()})
    except (egress.HTTPError, ValueError) as exc:  # unreachable, blocked, bad URL
        raise OSError(type(exc).__name__) from None


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", _PLACEHOLDER, path)


def check_auth_required(
    base: str,
    routes: Sequence[tuple[str, str]],
    public: frozenset[tuple[str, str]],
    fetch: Fetch,
) -> Result:
    """Every non-public route answers 401 with no session."""
    name = "exposure.auth_required"
    open_routes: list[str] = []
    checked = 0
    for method, path in routes:
        if (method, path) in public:
            continue
        headers = (
            {} if method in _SAFE_METHODS else {"content-type": PROBE_CONTENT_TYPE}
        )
        r = fetch(method, base + _concrete(path), headers, None)
        checked += 1
        if r.status != 401:
            open_routes.append(f"{method} {path} ({r.status})")
    if not checked:
        return skip(name, "There were no non-public routes to probe.")
    if open_routes:
        shown = ", ".join(open_routes[:_SHOWN])
        return fail(
            name,
            f"{len(open_routes)} route(s) answer without a session: {shown}.",
            "Mount the route behind the session dependency (CLAUDE.md rule 13).",
        )
    return passed(
        name, f"All {checked} non-public routes answer 401 without a session."
    )


def check_docs_off(base: str, fetch: Fetch) -> Result:
    """Framework docs and the OpenAPI schema are not served."""
    name = "exposure.docs_off"
    served = [p for p in DOCS_PATHS if fetch("GET", base + p, {}, None).status != 404]
    if served:
        return fail(
            name,
            f"Framework docs are served: {', '.join(served)}.",
            "Keep docs_url, redoc_url and openapi_url off.",
        )
    return passed(name, "Framework docs and OpenAPI are not served.")


def check_cors(base: str, fetch: Fetch) -> Result:
    """A foreign origin gets no CORS grant."""
    name = "exposure.cors"
    r = fetch(
        "OPTIONS",
        base + "/auth/me",
        {
            "origin": FOREIGN_ORIGIN,
            "access-control-request-method": "GET",
            "access-control-request-headers": "authorization, dpop",
        },
        None,
    )
    granted = r.headers.get("access-control-allow-origin", "")
    if granted in {"*", FOREIGN_ORIGIN}:
        return fail(
            name,
            "A foreign origin is allowed by CORS.",
            "Limit JARVIS_ALLOWED_ORIGINS to the app's own origins.",
        )
    return passed(name, "A foreign origin gets no CORS grant.")


def check_headers(base: str, fetch: Fetch) -> Result:
    """The web app is served with the CSP and security headers (ADR 0005)."""
    name = "exposure.headers"
    r = fetch("GET", base + "/app/", {}, None)
    if r.status == 404:
        return skip(name, "The web app is not served by this server.")
    csp = r.headers.get("content-security-policy", "")
    missing = [
        label
        for label, ok in (
            ("script-src 'self'", "script-src 'self'" in csp),
            ("frame-ancestors 'none'", "frame-ancestors 'none'" in csp),
            (
                "nosniff",
                r.headers.get("x-content-type-options", "").lower() == "nosniff",
            ),
        )
        if not ok
    ]
    if missing:
        return fail(
            name,
            f"The web app is missing security headers: {', '.join(missing)}.",
            "Restore the security headers middleware (jarvis_core.web).",
        )
    return passed(name, "The web app has its CSP and security headers.")


def run(
    base_url: str,
    routes: Sequence[tuple[str, str]],
    public: frozenset[tuple[str, str]],
    fetch: Fetch = http_fetch,
) -> list[Result]:
    """Probe the server at ``base_url``."""
    parts = urlsplit(base_url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return [
            skip(n, "The probe URL must be http(s)://host[:port].")
            for n in PROBE_CHECKS
        ]
    base = f"{parts.scheme}://{parts.netloc}"
    try:
        # The one origin the probe may reach, fixed here for the whole run
        # (not taken from each request's own URL).
        with egress.probing_self(base):
            return _run(base, routes, public, fetch)
    except ValueError:  # no host in the URL
        return [
            skip(n, "The probe URL must be http(s)://host[:port].")
            for n in PROBE_CHECKS
        ]


def _run(
    base: str,
    routes: Sequence[tuple[str, str]],
    public: frozenset[tuple[str, str]],
    fetch: Fetch,
) -> list[Result]:
    try:
        health = fetch("GET", base + "/health", {}, None)
    except OSError:
        return [skip(n, "The server could not be reached.") for n in PROBE_CHECKS]
    if health.status != 200:
        return [
            skip(n, f"The server answered /health with {health.status}.")
            for n in PROBE_CHECKS
        ]
    results = [passed("exposure.reachable", "The server answers /health.")]
    checks: list[tuple[str, Callable[[], Result]]] = [
        (
            "exposure.auth_required",
            lambda: check_auth_required(base, routes, public, fetch),
        ),
        ("exposure.docs_off", lambda: check_docs_off(base, fetch)),
        ("exposure.cors", lambda: check_cors(base, fetch)),
        ("exposure.headers", lambda: check_headers(base, fetch)),
    ]
    for name, check in checks:
        try:
            results.append(check())
        except OSError:
            results.append(skip(name, "The server stopped answering."))
        except Exception:  # one check must not hide the rest
            results.append(skip(name, "The check could not run."))
    return results
