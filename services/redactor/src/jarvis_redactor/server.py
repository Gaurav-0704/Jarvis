"""The redactor sidecar's HTTP server (#155, ADR 0033).

* ``POST /redact`` ``{"texts": [...], "scope": "..."}``
  -> ``{"texts": [...], "kinds": [[...]]}``. ``scope`` (1-64 characters) is
  required: the caller's partition of the result cache (#280). A request
  without one is refused, never put in a shared partition.
* ``GET /health`` -> ``{"ok": true}``

Every route needs ``Authorization: Bearer <token>`` (CLAUDE.md rule 13), the
token compared in constant time. The container sits on an internal Docker
network shared only with the core, with no route out and no published
port. Bodies are capped; text is never logged (only method, path and
status). Standard library only, so the image holds nothing but the model's
runtime.
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from jarvis_redactor.cache import MAX_SCOPE, MIN_SCOPE, SWEEP_SECONDS, ResultCache
from jarvis_redactor.detector import Detect, apply

logger = logging.getLogger("jarvis_redactor")

# The core sends at most 32 texts and about 256 KiB of text per request;
# JSON escaping can double that. The cap leaves room.
MAX_BODY = 4 * 1024 * 1024
MAX_TEXTS = 64
# Seconds a connection may stay idle mid-request (slow headers, a body
# shorter than its Content-Length): the thread is then freed.
SOCKET_TIMEOUT = 15
# Requests scored at once; others wait up to BUSY_WAIT seconds, then get 503
# (the core then refuses the model call: fail closed).
MAX_CONCURRENT = 2
BUSY_WAIT = 15.0  # plus up to ~40 s of scoring: inside the core's 60 s
# Past this, counted from arrival, the core has given up (its timeout is 60 s).
WORK_DEADLINE = 58.0


def make_handler(
    token: str, detect: Detect, cache: ResultCache | None = None
) -> type[BaseHTTPRequestHandler]:
    """A request handler bound to ``token`` and ``detect``, with a result
    cache shared by its requests (#280)."""
    results = cache if cache is not None else ResultCache()
    if len(token) < 32:
        msg = "the redactor token must be at least 32 characters"
        raise ValueError(msg)
    expected = f"Bearer {token}".encode()
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    class Handler(BaseHTTPRequestHandler):
        server_version = "redactor"
        sys_version = ""
        timeout = SOCKET_TIMEOUT

        def log_message(self, format: str, *args: Any) -> None:
            # Method, path and status only; never a body or a header.
            return

        def _send(self, status: HTTPStatus, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            logger.info(
                "request",
                extra={
                    "method": self.command,
                    "path": self.path,
                    "status": int(status),
                },
            )

        def _authorised(self) -> bool:
            given = (self.headers.get("Authorization") or "").encode()
            if hmac.compare_digest(given, expected):
                return True
            self._send(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return False

        def do_GET(self) -> None:
            if not self._authorised():
                return
            if self.path != "/health":
                self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            self._send(HTTPStatus.OK, {"ok": True})

        def do_POST(self) -> None:
            if not self._authorised():
                return
            if self.path != "/redact":
                self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "-1")
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too_large"})
                return
            try:
                body = json.loads(self.rfile.read(length))
                texts = body["texts"]
                scope = body["scope"]
                if (
                    not isinstance(texts, list)
                    or len(texts) > MAX_TEXTS
                    or not all(isinstance(t, str) for t in texts)
                    or not isinstance(scope, str)
                    or not MIN_SCOPE <= len(scope) <= MAX_SCOPE
                ):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                self._send(HTTPStatus.BAD_REQUEST, {"error": "bad_request"})
                return
            # Texts scored before come from the cache; only the rest are
            # scored, and a request with nothing new takes no slot (#280).
            done: list[tuple[str, list[str]] | None] = [
                results.get(scope, text) for text in texts
            ]
            arrived = time.monotonic()
            if any(item is None for item in done):
                if not slots.acquire(timeout=BUSY_WAIT):
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "busy"})
                    return
                try:
                    for i, text in enumerate(texts):
                        if done[i] is None:
                            # Again: another request may have scored it while
                            # this one waited for a slot (review of #280).
                            done[i] = results.get(scope, text)
                        if done[i] is not None:
                            continue
                        # The core gives up after 60 s: stop then and free the
                        # slot for the next request (checked between texts;
                        # one text is at most 30,000 words, about 40 s).
                        if time.monotonic() - arrived > WORK_DEADLINE:
                            self._send(
                                HTTPStatus.SERVICE_UNAVAILABLE, {"error": "late"}
                            )
                            return
                        redacted, kinds = apply(text, detect(text))
                        results.put(scope, text, redacted, kinds)
                        done[i] = (redacted, kinds)
                except Exception as exc:
                    logger.error("detect failed", extra={"error": type(exc).__name__})
                    self._send(
                        HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "detect_failed"}
                    )
                    return
                finally:
                    slots.release()
            out = [item for item in done if item is not None]
            if len(out) != len(texts):  # pragma: no cover - every text is done
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "incomplete"})
                return
            self._send(
                HTTPStatus.OK,
                {"texts": [t for t, _ in out], "kinds": [k for _, k in out]},
            )

        def do_PUT(self) -> None:
            if self._authorised():
                self._send(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method"})

        do_DELETE = do_PATCH = do_PUT  # noqa: N815

    return Handler


def serve(
    host: str,
    port: int,
    token: str,
    detect: Detect,
    cache: ResultCache | None = None,
) -> ThreadingHTTPServer:
    """A server ready to ``serve_forever()``. A daemon thread sweeps expired
    results from the cache every :data:`SWEEP_SECONDS`; ``server_close()``
    stops it."""
    results = cache if cache is not None else ResultCache()
    return _Server((host, port), make_handler(token, detect, results), results)


class _Server(ThreadingHTTPServer):
    """The HTTP server and its cache's sweeper, closed together."""

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        cache: ResultCache,
    ) -> None:
        super().__init__(address, handler)
        self.sweeper_stop = start_sweeper(cache)

    def server_close(self) -> None:
        self.sweeper_stop.set()
        super().server_close()


def start_sweeper(cache: ResultCache, every: float = SWEEP_SECONDS) -> threading.Event:
    """Sweep ``cache`` every ``every`` seconds until the returned event is set."""
    stop = threading.Event()

    def run() -> None:
        while not stop.wait(every):
            try:
                cache.sweep()
            except Exception as exc:  # keep sweeping: the TTL depends on it
                logger.error("cache sweep failed", extra={"error": type(exc).__name__})

    threading.Thread(target=run, name="cache-sweeper", daemon=True).start()
    return stop
