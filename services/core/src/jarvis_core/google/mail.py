"""A Gmail ``format=full`` message to what the owner would see (#162).

The HTML and plain parts go through the #67 converter, so hidden text is
dropped before anything is stored and links stay data (#68). Attachments
are skipped (ADR 0014: no converter for them yet). Header values are
cleaned of control and invisible characters and capped. Nothing here
touches the network.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import Message
from email.utils import getaddresses
from typing import Any

from jarvis_core.google.client import GMAIL_ID, GoogleError, iter_parts
from jarvis_core.untrusted.visible_text import (
    MAX_HTML_CHARS,
    VisibleEmail,
    strip_invisible,
    visible_text,
)

MAX_BODY_CHARS = 20_000
MAX_SUBJECT_CHARS = 300
MAX_SENDER_CHARS = 200
# An RFC 5322 Message-ID as sent: <local@domain>, one line, bounded.
MESSAGE_ID = re.compile(r"<[^<>\s@]{1,250}@[^<>\s@]{1,250}>")
_HOST = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)
_SUSPICIOUS_LINK = frozenset(
    {
        "unsafe_scheme",
        "lookalike_host",
        "text_host_mismatch",
        "userinfo",
        "punycode_host",
        "mixed_script_host",
        "ip_host",
    }
)


@dataclass(frozen=True)
class ParsedEmail:
    """One email as stored: header values cleaned, body converted."""

    gmail_id: str
    thread_id: str
    received_at: datetime
    sender: str
    sender_domain: str
    subject: str
    body: str
    flags: tuple[str, ...]
    message_id: str | None = None
    # Gmail filed it under Promotions or Social (#350): stored, never read.
    not_read: bool = False


def _clean_line(value: str, limit: int) -> str:
    text, _ = strip_invisible(value)
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text[:limit]


def _headers(payload: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in payload.get("headers") or []:
        if isinstance(h, dict) and isinstance(h.get("name"), str):
            out.setdefault(h["name"].lower(), str(h.get("value", "")))
    return out


def _charset(part: dict[str, Any]) -> str:
    content_type = _headers(part).get("content-type", "")
    msg = Message()
    msg["content-type"] = content_type or "text/plain"
    charset = msg.get_content_charset() or "utf-8"
    try:
        "".encode(charset)
    except LookupError:
        return "utf-8"
    return charset


def _decode(part: dict[str, Any]) -> str | None:
    body = part.get("body") or {}
    data = body.get("data")
    if not isinstance(data, str) or body.get("attachmentId"):
        return None
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return None
    return raw[: MAX_HTML_CHARS * 2].decode(_charset(part), errors="replace")


def sender_domain(from_header: str) -> str:
    """The From address's domain, lower case, if it is a valid host name;
    otherwise ``"unknown"``. Code-extracted, never from a model."""
    addresses = getaddresses([from_header])
    address = addresses[0][1] if addresses else ""
    domain = address.rpartition("@")[2].strip().lower().rstrip(".")
    return domain if _HOST.fullmatch(domain) else "unknown"


def email_flags(view: VisibleEmail) -> tuple[str, ...]:
    """Flag codes from the converter (stored; agents see a fixed note)."""
    flags = []
    if view.hidden_text.count:
        flags.append("hidden_text")
    if view.suspect:
        flags.append("suspect")
    if view.plain_mismatch:
        flags.append("plain_mismatch")
    if view.external_styles:
        flags.append("external_styles")
    if any(_SUSPICIOUS_LINK.intersection(link.flags) for link in view.links):
        flags.append("suspicious_links")
    return tuple(flags)


# Gmail categories the reader never sends to the model (owner decision,
# #350). The mail is still synced and stored; its labelIds come with the
# message under the gmail.readonly scope.
UNREAD_CATEGORIES = frozenset({"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL"})


def parse(message: dict[str, Any]) -> ParsedEmail:
    """Parse one ``format=full`` message. Raises :class:`GoogleError` if it
    lacks the fields every message has."""
    gmail_id = message.get("id")
    thread_id = message.get("threadId")
    payload = message.get("payload")
    try:
        received = datetime.fromtimestamp(
            int(str(message.get("internalDate"))) / 1000, UTC
        )
    except (TypeError, ValueError, OverflowError):
        raise GoogleError("malformed message date") from None
    if (
        not isinstance(gmail_id, str)
        or not isinstance(thread_id, str)
        or not isinstance(payload, dict)
    ):
        raise GoogleError("malformed message")
    # The client checks the ids it lists, not the ones inside the message it
    # fetched; both go into String(32) columns (#187).
    if not GMAIL_ID.fullmatch(gmail_id) or not GMAIL_ID.fullmatch(thread_id):
        raise GoogleError("malformed message id")
    headers = _headers(payload)
    html: str | None = None
    plain: str | None = None
    for part in iter_parts(payload):
        mime = str(part.get("mimeType", "")).lower()
        if part.get("filename"):
            continue  # an attachment
        if mime == "text/html" and html is None:
            html = _decode(part)
        elif mime == "text/plain" and plain is None:
            plain = _decode(part)
    view = visible_text(html, plain, source_ref=None)
    return ParsedEmail(
        gmail_id=gmail_id,
        thread_id=thread_id,
        received_at=received,
        sender=_clean_line(headers.get("from", ""), MAX_SENDER_CHARS),
        sender_domain=sender_domain(headers.get("from", "")),
        subject=_clean_line(headers.get("subject", ""), MAX_SUBJECT_CHARS),
        body=view.text[:MAX_BODY_CHARS],
        flags=email_flags(view),
        message_id=_message_id(headers.get("message-id", "")),
        not_read=in_unread_category(message.get("labelIds")),
    )


def in_unread_category(labels: object) -> bool:
    """Whether Gmail's labels put the mail in Promotions or Social (#350)."""
    return isinstance(labels, list) and any(
        label in UNREAD_CATEGORIES for label in labels if isinstance(label, str)
    )


def _message_id(value: str) -> str | None:
    value = value.strip()
    return value if MESSAGE_ID.fullmatch(value) else None
