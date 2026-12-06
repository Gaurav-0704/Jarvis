"""Fetch the pages of a signed ``web.fetch`` approval (Phase 5 slice 3,
ADR 0028). **Protected path.**

* Every request goes through the ``web_fetch`` egress purpose, which allows
  only the hosts of the approval being run (:func:`egress.fetching_from`),
  GET only, no query string, no credentials, no redirects, public addresses
  only. A new client per page, so no cookie carries from one page to the next.
* A page must answer 200 with ``text/html`` or ``text/plain`` and at most
  :data:`MAX_BYTES` (counted while reading, after decompression), within
  :data:`DEADLINE` seconds for the whole fetch.
* What is stored is the visible text (#67; hidden text is dropped and only
  counted), with links shown as data, never followed (#68), and the DLP
  filter applied, capped at :data:`MAX_TEXT` characters. One ``web_pages``
  row per page, a failed page included (an error code, no text).
* No model reads anything here. The quarantined web reader (ADR 0014) reads
  the stored text later, with no tools.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.actions import WebFetch
from jarvis_core.db.models import Approval, WebPage
from jarvis_core.untrusted.links import links_as_data
from jarvis_core.untrusted.visible_text import strip_invisible, visible_text
from jarvis_executor.google_write import WriteError
from jarvis_guardian import egress
from jarvis_guardian.dlp import redact_text

MAX_BYTES = 2_000_000
MAX_TEXT = 50_000
TIMEOUT = 15.0  # per read (the client's timeout)
DEADLINE = 30.0  # the whole fetch: a slow drip of bytes can't hold the run
HEADERS = {
    "Accept": "text/html, text/plain;q=0.9",
    "User-Agent": "personal-assistant-research/1 (owner-approved page fetch)",
}
_TYPES = {"text/html": "html", "text/plain": "text"}
_clock = time.monotonic  # tests replace this

Factory = Callable[[], Any]


class FetchError(RuntimeError):
    """One page could not be fetched. ``code`` is short (no response text)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code[:32]


@dataclass(frozen=True)
class Fetched:
    """A page's body as received: ``html`` or ``text``."""

    content_type: str
    body: str


def _default_factory() -> Any:
    return egress.client(egress.Purpose.WEB_FETCH, timeout=TIMEOUT)


class PageFetcher:
    """Fetches one page at a time through the ``web_fetch`` purpose."""

    def __init__(self, factory: Factory | None = None) -> None:
        self._factory = factory or _default_factory

    def fetch(self, url: str) -> Fetched:
        """GET ``url``; :class:`FetchError` for anything but a small 200
        HTML or plain-text answer."""
        started = _clock()
        try:
            with (
                self._factory() as client,
                client.stream("GET", url, headers=HEADERS) as response,
            ):
                if response.status_code != 200:
                    raise FetchError(f"http_{response.status_code}")
                media = response.headers.get("content-type", "").split(";")[0]
                kind = _TYPES.get(media.strip().lower())
                if kind is None:
                    raise FetchError("content_type")
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > MAX_BYTES:
                    raise FetchError("too_large")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FetchError("too_large")
                    if _clock() - started > DEADLINE:
                        raise FetchError("timeout")
                encoding = response.charset_encoding or "utf-8"
        except egress.EgressBlockedError:
            raise FetchError("blocked") from None
        except egress.HTTPError:
            raise FetchError("unreachable") from None
        try:
            # A declared charset can be unknown, or a codec that is not a
            # text encoding at all ("base64"): fall back to UTF-8.
            text = bytes(body).decode(encoding, "replace")
        except (LookupError, TypeError, ValueError):
            text = bytes(body).decode("utf-8", "replace")
        return Fetched(kind, text)


def page_text(fetched: Fetched, source_ref: str) -> tuple[str, list[str]]:
    """The text that is stored, and flag codes (never hidden content)."""
    flags: list[str] = []
    if fetched.content_type == "html":
        visible = visible_text(fetched.body, source_ref=source_ref)
        text = visible.text
        flags += [f"hidden:{r}" for r in sorted(visible.hidden_text.reasons)]
        if visible.suspect:
            flags.append("suspect")
    else:
        text, changed = strip_invisible(fetched.body)
        if changed:
            flags.append("hidden:invisible")
    text = redact_text(links_as_data(text))
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
        flags.append("truncated")
    return text, flags


def fetch_pages(
    factory: sessionmaker[Session],
    approval_id: uuid.UUID,
    owner_id: uuid.UUID,
    typed: WebFetch,
    fetcher: PageFetcher,
) -> str:
    """Fetch every page of the approval, storing a row for each. Returns
    ``pages:<fetched>/<total>``; :class:`WriteError` if none was fetched."""
    with factory() as db:
        task_id = db.scalar(select(Approval.task_id).where(Approval.id == approval_id))
    fetched_count = 0
    with egress.fetching_from(typed.hosts()):
        for position, url in enumerate(typed.urls):
            row = WebPage(
                owner_id=owner_id,
                approval_id=approval_id,
                task_id=task_id,
                position=position,
                url=url,
                status="failed",
                flags=[],
            )
            try:
                fetched = fetcher.fetch(url)
            except FetchError as exc:
                row.error = exc.code
            else:
                text, flags = page_text(fetched, f"web:{approval_id}:{position}")
                row.status = "fetched"
                row.content_type = fetched.content_type
                row.text = text
                row.chars = len(text)
                row.flags = flags
                fetched_count += 1
            with factory() as db, db.begin():
                done = db.scalar(
                    select(WebPage.id).where(
                        WebPage.approval_id == approval_id,
                        WebPage.position == position,
                    )
                )
                if done is None:
                    db.add(row)
    if fetched_count == 0:
        raise WriteError("no_page_fetched")
    return f"pages:{fetched_count}/{len(typed.urls)}"
