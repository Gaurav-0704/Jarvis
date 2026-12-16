"""The embedding sidecar's HTTP server (Phase 13.1b, ADR 0046).

* ``POST /embed`` ``{"texts": [...], "query": false}``
  -> ``{"model": "...", "dims": 384, "vectors": ["<base64>", ...]}``: one
  unit-length vector per text, in order, each as little-endian float32
  bytes in base64 (exact, and a third the size of JSON numbers). ``query``
  says the texts are questions rather than memories (e5 embeds the two
  differently).
* ``GET /health`` -> ``{"ok": true, "model": "...", "dims": 384}``

Every route needs ``Authorization: Bearer <token>`` (CLAUDE.md rule 13), the
token compared in constant time. The container sits on an internal Docker
network shared only with the core, with no route out and no published
port. Bodies and texts are capped; text is never logged (only method, path
and status). Standard library only, so the image holds nothing but the
model's runtime.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import threading
from collections.abc import Callable, Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import numpy as np
from numpy.typing import NDArray

logger = logging.getLogger("jarvis_embedder")

Embed = Callable[[Sequence[str], bool], NDArray[np.float32]]
# The core sends at most 32 texts of at most MAX_CHARS each; JSON escaping
# can grow non-Latin text six-fold. The cap leaves room.
MAX_BODY = 4 * 1024 * 1024
MAX_TEXTS = 64
# A memory is short; a longer text is cut to the model's length anyway
# (512 tokens), so more characters would only cost tokenizer time.
MAX_CHARS = 8000
SOCKET_TIMEOUT = 15
# Requests embedded at once; others wait up to BUSY_WAIT seconds, then get
# 503 (the core then queues the memory as pending, or searches by keyword).
MAX_CONCURRENT = 2
BUSY_WAIT = 10.0


def make_handler(
    token: str, embed: Embed, model: str, dims: int
) -> type[BaseHTTPRequestHandler]:
    """A request handler bound to ``token`` and the model's ``embed``."""
    if len(token) < 32:
        msg = "the embedder token must be at least 32 characters"
        raise ValueError(msg)
    expected = f"Bearer {token}".encode()
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    class Handler(BaseHTTPRequestHandler):
        server_version = "embedder"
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
            self._send(HTTPStatus.OK, {"ok": True, "model": model, "dims": dims})

        def do_POST(self) -> None:
            if not self._authorised():
                return
            if self.path != "/embed":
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
                query = body.get("query", False)
                if (
                    not isinstance(texts, list)
                    or not 1 <= len(texts) <= MAX_TEXTS
                    or not all(
                        isinstance(t, str) and len(t) <= MAX_CHARS for t in texts
                    )
                    or not isinstance(query, bool)
                ):
                    raise ValueError
            except (ValueError, KeyError, TypeError, AttributeError):
                self._send(HTTPStatus.BAD_REQUEST, {"error": "bad_request"})
                return
            if not slots.acquire(timeout=BUSY_WAIT):
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "busy"})
                return
            try:
                matrix = np.asarray(embed(texts, query), dtype="<f4")
            except Exception as exc:
                logger.error("embed failed", extra={"error": type(exc).__name__})
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "embed_failed"})
                return
            finally:
                slots.release()
            if matrix.shape != (len(texts), dims) or not np.isfinite(matrix).all():
                logger.error("embed failed", extra={"error": "shape"})
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "embed_failed"})
                return
            vectors = [base64.b64encode(row.tobytes()).decode() for row in matrix]
            self._send(
                HTTPStatus.OK, {"model": model, "dims": dims, "vectors": vectors}
            )

        def do_PUT(self) -> None:
            if self._authorised():
                self._send(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method"})

        do_DELETE = do_PATCH = do_PUT  # noqa: N815

    return Handler


def serve(
    host: str, port: int, token: str, embed: Embed, model: str, dims: int
) -> ThreadingHTTPServer:
    """A server ready to ``serve_forever()``."""
    return ThreadingHTTPServer((host, port), make_handler(token, embed, model, dims))
