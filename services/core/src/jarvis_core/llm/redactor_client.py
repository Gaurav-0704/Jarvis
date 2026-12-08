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

import json
import re
from collections.abc import Sequence
from urllib.parse import urlsplit

import httpx2

# The sidecar scores about 1,000 words a second on the laptop's CPU
# (evals/dlp/long_text_eval.py), so a full batch (30,000 words) takes about 40 s. A
# text it can't finish in time is refused (fail closed), never sent.
TIMEOUT_SECONDS = 60.0
# Batches stay inside the sidecar's limits (its MAX_TEXTS and MAX_BODY) and
# its time, so a long conversation is sent in several requests rather than
# refused.
BATCH_TEXTS = 32
BATCH_BYTES = 256 * 1024
# Bytes alone don't bound the time: 256 KiB of a CSV or a log paste is far
# more words than of prose. The sidecar's words, counted the same way.
BATCH_WORDS = 30_000
_WORD = re.compile(r"\w+(?:[-_]\w+)*|\S")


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

    async def redact(
        self, texts: Sequence[str], *, scope: str | None = None
    ) -> list[tuple[str, list[str]]]:
        """Redacted texts and kinds, in order; raise on any failure.
        ``scope`` (the owner) partitions the sidecar's result cache (#280)."""
        out: list[tuple[str, list[str]]] = []
        for batch in _batches(list(texts)):
            out += await self._redact_batch(batch, scope)
        return out

    async def _redact_batch(
        self, texts: list[str], scope: str | None
    ) -> list[tuple[str, list[str]]]:
        # UTF-8 as is, not \u escapes: non-Latin text would grow up to 6x.
        # A lone surrogate (from a malformed email) has no UTF-8 form: it is
        # sent, and so reaches the model, as "?" rather than refusing every
        # call with that text for ever.
        request: dict[str, object] = {"texts": texts}
        if scope is not None:
            request["scope"] = scope
        payload = json.dumps(request, ensure_ascii=False).encode("utf-8", "replace")
        async with httpx2.AsyncClient(
            base_url=self._base,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            try:
                response = await client.post(
                    "/redact",
                    content=payload,
                    headers={**self._headers, "Content-Type": "application/json"},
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


def _batches(texts: list[str]) -> list[list[str]]:
    """``texts`` in order, in batches of at most BATCH_TEXTS texts and about
    BATCH_BYTES of UTF-8. One text over the byte limit raises (fail closed):
    no model takes a prompt that long."""
    batches: list[list[str]] = []
    current: list[str] = []
    size = words = 0
    for text in texts:
        n = len(text.encode("utf-8", "replace")) + 16
        w = sum(1 for _ in _WORD.finditer(text))
        if n > BATCH_BYTES or w > BATCH_WORDS:
            raise RedactorError("text too long")
        if current and (
            len(current) >= BATCH_TEXTS
            or size + n > BATCH_BYTES
            or words + w > BATCH_WORDS
        ):
            batches.append(current)
            current, size, words = [], 0, 0
        current.append(text)
        size += n
        words += w
    if current:
        batches.append(current)
    return batches
