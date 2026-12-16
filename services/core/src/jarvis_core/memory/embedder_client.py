"""The core's client for the embedding sidecar (Phase 13.1b, ADR 0046).

Implements :class:`jarvis_core.memory.vectors.Embedder` over
``POST <JARVIS_EMBEDDER_URL>/embed`` with the shared token. Any failure
(refused, timed out, malformed, wrong count or size) raises
:class:`~jarvis_core.memory.vectors.EmbedderError`
(:class:`~jarvis_core.memory.vectors.EmbedderUnavailableError` when the sidecar
can't be reached or is busy); memory then keeps the
memory as pending and searches by keyword (nothing is lost, and unlike the
redactor there is no privacy reason to fail closed).

The URL is configuration, checked at startup: ``http://<name>:<port>`` with
no path, query or credentials. The sidecar sits on an internal Docker network
shared only with the core, so plain HTTP never leaves the laptop. No
redirects are followed and no proxy or environment settings are used.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence
from urllib.parse import urlsplit

import httpx2
import numpy as np

from jarvis_core.memory.vectors import EmbedderError, EmbedderUnavailableError, Matrix

# A question waits at most this long before search falls back to keywords.
# A batch of 32 memories takes well under a second on the laptop (about 570
# texts a second); the cap keeps a hung sidecar from holding the job tick.
QUERY_TIMEOUT = 5.0
BATCH_TIMEOUT = 15.0
# Inside the sidecar's limits (MAX_TEXTS, MAX_CHARS).
MAX_TEXTS = 32
MAX_CHARS = 8000


def check_url(url: str) -> str:
    """``url`` normalised, or ValueError: http, a host name, a port, nothing else."""
    parts = urlsplit(url)
    if (
        parts.scheme != "http"
        or not parts.hostname
        or parts.port is None
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        msg = "JARVIS_EMBEDDER_URL must be http://<name>:<port>"
        raise ValueError(msg)
    return f"http://{parts.hostname}:{parts.port}"


class EmbedderClient:
    """Calls the sidecar. ``model`` and ``dims`` come from its answers (the
    first use asks ``/health``), so a model change on the sidecar starts a
    re-embed instead of mixing vectors."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._base = check_url(url)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._transport = transport
        self._model: str | None = None
        self._dims: int | None = None

    @property
    def model(self) -> str:
        """The sidecar's model id (name and weights hash)."""
        return self._model if self._model is not None else self._health()[0]

    @property
    def dims(self) -> int:
        """The sidecar's vector size."""
        return self._dims if self._dims is not None else self._health()[1]

    def refresh(self) -> None:
        """Ask the sidecar which model it runs now (the job does, once per
        tick), so a model switch there starts a re-embed here."""
        self._health()

    def embed(self, texts: Sequence[str], *, query: bool = False) -> Matrix:
        """One unit-length vector per text, in order; raise on any failure.
        Texts longer than the sidecar takes are cut (the model reads only
        its first 512 tokens anyway)."""
        out: list[Matrix] = []
        clipped = [t[:MAX_CHARS] for t in texts]
        for first in range(0, len(clipped), MAX_TEXTS):
            out.append(self._embed(clipped[first : first + MAX_TEXTS], query))
        if not out:
            return np.zeros((0, self.dims), dtype=np.float32)
        return np.concatenate(out)

    def _client(self, timeout: float) -> httpx2.Client:
        return httpx2.Client(
            base_url=self._base,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        )

    def _health(self) -> tuple[str, int]:
        with self._client(QUERY_TIMEOUT) as client:
            try:
                response = client.get("/health", headers=self._headers)
            except httpx2.HTTPError as exc:
                raise EmbedderUnavailableError(type(exc).__name__) from None
        body = self._json(response)
        return self._remember(body.get("model"), body.get("dims"))

    def _embed(self, texts: list[str], query: bool) -> Matrix:
        payload = json.dumps(
            {"texts": texts, "query": query}, ensure_ascii=False
        ).encode("utf-8", "replace")
        with self._client(QUERY_TIMEOUT if query else BATCH_TIMEOUT) as client:
            try:
                response = client.post(
                    "/embed",
                    content=payload,
                    headers={**self._headers, "Content-Type": "application/json"},
                )
            except httpx2.HTTPError as exc:
                raise EmbedderUnavailableError(type(exc).__name__) from None
        body = self._json(response)
        model, dims, rows = body.get("model"), body.get("dims"), body.get("vectors")
        dims = self._remember(model, dims)[1]
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise EmbedderError("malformed answer")
        matrix = np.zeros((len(texts), dims), dtype=np.float32)
        for i, row in enumerate(rows):
            if not isinstance(row, str):
                raise EmbedderError("malformed answer")
            try:
                raw = base64.b64decode(row, validate=True)
            except (binascii.Error, ValueError):
                raise EmbedderError("malformed answer") from None
            if len(raw) != 4 * dims:
                raise EmbedderError("malformed answer")
            matrix[i] = np.frombuffer(raw, dtype="<f4")
        if not np.isfinite(matrix).all():
            raise EmbedderError("malformed answer")
        return matrix

    @staticmethod
    def _json(response: httpx2.Response) -> dict[str, object]:
        if response.status_code == 503:
            raise EmbedderUnavailableError("status 503")
        if response.status_code != 200:
            raise EmbedderError(f"status {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise EmbedderError("malformed answer") from None
        if not isinstance(body, dict):
            raise EmbedderError("malformed answer")
        return body

    def _remember(self, model: object, dims: object) -> tuple[str, int]:
        if (
            not isinstance(model, str)
            or not 1 <= len(model) <= 100
            or not isinstance(dims, int)
            or isinstance(dims, bool)
            or not 1 <= dims <= 4096
        ):
            raise EmbedderError("malformed answer")
        self._model, self._dims = model, dims
        return model, dims
