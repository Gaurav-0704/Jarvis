"""The core's client for the redactor sidecar (#155, ADR 0033).

The second DLP layer after the regex filter: every text bound for a model
goes to ``POST <JARVIS_REDACTOR_URL>/redact`` with the shared token. Any
failure (refused, timed out, malformed, wrong count) raises, and the gateway
then refuses the model call (fail closed).

The URL is configuration, checked at startup: ``http://<name>:<port>`` with
no path, query or credentials. The sidecar sits on an internal Docker network
shared only with the core, so plain HTTP never leaves the laptop. No
redirects are followed and no proxy or environment settings are used.
"""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

import httpx2

TIMEOUT_SECONDS = 10.0


class RedactorError(RuntimeError):
    """The sidecar didn't give a usable answer (no text in the message)."""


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
        msg = "JARVIS_REDACTOR_URL must be http://<name>:<port>"
        raise ValueError(msg)
    return f"http://{parts.hostname}:{parts.port}"


class RedactorClient:
    """Calls the sidecar; implements the gateway's ``SecondLayer``."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = check_url(url)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._transport = transport

    async def redact(self, texts: Sequence[str]) -> list[tuple[str, list[str]]]:
        """Redacted texts and kinds, in order; raise on any failure."""
        async with httpx2.AsyncClient(
            base_url=self._base,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            try:
                response = await client.post(
                    "/redact", json={"texts": list(texts)}, headers=self._headers
                )
            except httpx2.HTTPError as exc:
                raise RedactorError(type(exc).__name__) from None
        if response.status_code != 200:
            raise RedactorError(f"status {response.status_code}")
        try:
            body = response.json()
            out_texts, out_kinds = body["texts"], body["kinds"]
        except (ValueError, KeyError, TypeError):
            raise RedactorError("malformed answer") from None
        if (
            not isinstance(out_texts, list)
            or not isinstance(out_kinds, list)
            or len(out_texts) != len(texts)
            or len(out_kinds) != len(texts)
            or not all(isinstance(t, str) for t in out_texts)
            or not all(
                isinstance(k, list) and all(isinstance(x, str) for x in k)
                for k in out_kinds
            )
        ):
            raise RedactorError("malformed answer")
        return list(zip(out_texts, out_kinds, strict=True))
