"""Serve the web app from the core, same origin as the API (#33, ADR 0005).

The exported Expo web bundle lives under ``/app/``. It's static and public
by design: it holds no data, secrets or environment values (checked at build
time by ``apps/mobile/scripts/check-bundle.mjs``). Every API route still
requires a session. API paths and app paths can't collide, because the app
is confined to ``/app/``.

Security headers (CSP and friends) go on **every** response, API included.

Compression (#383) is for the web app's files only: the build writes brotli
and gzip copies next to each text file of the export
(``apps/mobile/scripts/compress-web.mjs``), and :class:`SpaFiles` serves
the best one the browser accepts. Nothing is compressed on the fly, and API
responses never are: a compressed body holding a secret next to text an
attacker can influence (an email-derived proposal, a peer's message) leaks
the secret through its size (BREACH).
"""

from __future__ import annotations

import mimetypes
import os
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import Scope

APP_PREFIX = "/app"

# Expo names every exported asset (fonts, images) after its content hash:
# ``Ionicons.b4eb097d35f44ed943676fd56f6bdc51.ttf``, with an optional
# ``@2x`` density suffix. Such a name never changes content, so it is cached
# for a year (#381). An asset without the hash is revalidated like the shell.
_HASHED_ASSET = re.compile(
    r"assets/(?:[^/]+/)*[^/]+\.[0-9a-f]{32}(?:@\dx)?\.[A-Za-z0-9]+"
)
# Build output: a missing file here is a 404, never the app shell (which
# would then be cached under a file's URL).
_BUILD_DIRS = ("_expo/", "assets/")


def immutable(path: str) -> bool:
    """Whether ``path`` (relative to ``/app/``) names a file whose content
    can never change: a hashed bundle or a content-hashed asset."""
    return path.startswith("_expo/static/") or bool(_HASHED_ASSET.fullmatch(path))


# Public routes added only when the web app is mounted (rule 13 exception,
# ADR 0005): the redirect to the app. The static files are a mount, not routes.
WEB_PUBLIC_ROUTES: frozenset[tuple[str, str]] = frozenset({("GET", "/")})

# React Native Web writes inline styles, so style-src needs 'unsafe-inline'.
# Scripts are only ever loaded from our own origin; no inline script, no eval.
CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "worker-src 'self'",
        "manifest-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ]
)

# Precompressed copies, best first: (Accept-Encoding token, file suffix).
PRECOMPRESSED = (("br", ".br"), ("gzip", ".gz"))
_COPY_SUFFIXES = tuple(suffix for _, suffix in PRECOMPRESSED)

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": (
        "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    ),
}


class SecurityHeaders(BaseHTTPMiddleware):
    """Add security headers to every response (HSTS only over HTTPS)."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response


class SpaFiles(StaticFiles):
    """Static files with an ``index.html`` fallback for app routes.

    Only extension-less paths outside the build folders fall back
    (``/app/tasks``, ``/app/task/<id>``). A missing asset (``/app/x.js``,
    ``/app/_expo/static/x``, ``/app/assets/x``) stays a 404. Hashed bundles
    are cached for a year; the HTML shell, the service worker and the manifest are
    always revalidated so updates reach clients. Content-hashed assets (the
    icon font, images) are cached like the bundles (#381). A precompressed
    copy is served when the browser accepts it (:func:`accepted_encodings`).
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path.endswith(_COPY_SUFFIXES):
            # The copies are served in place of their file, never by name.
            raise StarletteHTTPException(status_code=404)
        served = path
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if (
                exc.status_code != 404
                or "." in Path(path).name
                or path.startswith(_BUILD_DIRS)
            ):
                raise
            served = "index.html"
            response = await super().get_response(served, scope)
        if isinstance(response, FileResponse):
            response = self._precompressed(response, scope)
        elif self._has_copy(served):
            # StaticFiles' own 304 (the plain file's ETag matched): a cache
            # must still key it on the encoding, like the 200 it stands for.
            response.headers["Vary"] = "Accept-Encoding"
        if immutable(path):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response

    def _precompressed(self, response: FileResponse, scope: Scope) -> Response:
        """Swap ``response`` for its ``.br``/``.gz`` copy if the client takes it.

        The copy sits next to the file StaticFiles already resolved, so it
        can't escape the directory. It keeps the original's content type.
        """
        request_headers = Headers(scope=scope)
        original = str(response.path)
        copies = [
            (token, original + suffix)
            for token, suffix in PRECOMPRESSED
            if os.path.isfile(original + suffix)
        ]
        if not copies:
            return response
        if "range" in request_headers:
            # A byte range of the plain file: no encoded ranges to reason
            # about. Still varies: without Range the same URL is encoded.
            response.headers["Vary"] = "Accept-Encoding"
            return response
        accepted = accepted_encodings(request_headers.get("accept-encoding", ""))
        for token, copy in copies:
            if token not in accepted:
                continue
            media_type = mimetypes.guess_type(original)[0] or "text/plain"
            served = FileResponse(
                copy, stat_result=os.stat(copy), media_type=media_type
            )
            served.headers["Content-Encoding"] = token
            served.headers["Vary"] = "Accept-Encoding"
            if self.is_not_modified(served.headers, request_headers):
                return NotModifiedResponse(served.headers)
            return served
        response.headers["Vary"] = "Accept-Encoding"
        return response

    def _has_copy(self, path: str) -> bool:
        """Whether the file ``path`` resolves to has a precompressed copy."""
        full, stat = self.lookup_path(path)
        if stat is not None and os.path.isdir(full):
            full = os.path.join(full, "index.html")
        return any(os.path.isfile(full + suffix) for _, suffix in PRECOMPRESSED)


def accepted_encodings(header: str) -> frozenset[str]:
    """The content codings ``header`` accepts (``q=0`` means refused)."""
    accepted = set()
    for item in header.split(","):
        token, *params = (part.strip() for part in item.split(";"))
        weight = 1.0
        for param in params:
            if param.lower().startswith("q="):
                try:
                    weight = float(param[2:])
                except ValueError:
                    weight = 0.0
        if token and weight > 0:
            accepted.add(token.lower())
    return frozenset(accepted)


def mount_web_app(app: FastAPI, web_dir: str | None) -> bool:
    """Serve ``web_dir`` at ``/app/`` and redirect ``/`` there. False if absent."""
    if not web_dir or not (Path(web_dir) / "index.html").is_file():
        return False
    app.mount(APP_PREFIX, SpaFiles(directory=web_dir, html=True), name="web")

    @app.get("/", include_in_schema=True)
    def root() -> RedirectResponse:
        """Public: send browsers to the web app. Reveals nothing."""
        return RedirectResponse(f"{APP_PREFIX}/", status_code=307)

    return True


def add_security_headers(app: FastAPI, **_: Any) -> None:
    """Install :class:`SecurityHeaders` on ``app``."""
    app.add_middleware(SecurityHeaders)
